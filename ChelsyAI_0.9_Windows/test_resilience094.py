"""Real HTTP/SQLite and Argon2id. Explicit doubles for local model or I/O faults."""
import concurrent.futures
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
import uuid
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

import core
import host_server
import migrations
from auth import accounts, rate_limit, vault
from mind import jobs
from test_support094 import fixture

PW = 'only-in-test-fixture-48'


class HostTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.old = core.DATA,core.DB_PATH
        core.DATA = Path(cls.tmp.name)
        core.DB_PATH = core.DATA/'sandbox.db'
        cls.env = patch.dict(os.environ, CHELSY_AUTH_MODE='own',CHELSY_REMOTE_ADMIN='0',
                            CHELSY_ORIGIN='https://test.invalid')
        cls.env.start()
        rate_limit.reset_for_tests()
        with core.db() as c:
            cls.users = [accounts.create_user(c,f'u{i}@example.org',PW+str(i),role='admin' if i in (2,3) else 'user')
                         for i in range(12)]
        cls.host = host_server.make_server(0)
        cls.port = cls.host.server_port
        cls.worker = threading.Thread(target=cls.host.serve_forever,daemon=True)
        cls.worker.start()
        cls.tokens = [cls.login(i)['access_token'] for i in range(12)]

    @classmethod
    def tearDownClass(cls):
        cls.host.shutdown()
        cls.host.server_close()
        cls.worker.join()
        jobs.pool.submit(lambda:None).result(timeout=10)
        cls.env.stop()
        core.DATA,core.DB_PATH = cls.old
        cls.tmp.cleanup()

    @classmethod
    def req(cls,method,path,token='',data=None,headers=None):
        h = {'Content-Type':'application/json', **(headers or {})}
        if token:
            h['Authorization']='Bearer '+token
        client = HTTPConnection('127.0.0.1',cls.port,timeout=10)
        try:
            client.request(method,'/api/v3'+path,json.dumps(data) if data is not None else None,h)
            response = client.getresponse()
            raw = response.read()
            return response.status,json.loads(raw) if response.getheader('Content-Type','').startswith('application/json') else raw,response.headers
        finally:
            client.close()

    @classmethod
    def login(cls,i,password=None):
        status,d,_ = cls.req('POST','/auth/login',data=dict(email=f'u{i}@example.org',password=password or PW+str(i)))
        assert status==200,(status,d)
        return d

    def wait(self,tid,token):
        for _ in range(160):
            code,d,_ = self.req('GET','/tasks/'+tid,token)
            self.assertEqual(code,200,d)
            if d['status'] not in ('running','queued'):
                return d
            time.sleep(.05)
        self.fail('worker timeout')

    def test_download_isolation_replay_and_privacy(self):
        token = self.tokens[0]
        data = dict(message='Создай TXT Запуск-4389',idempotency_key='same')
        with patch('mind.engine.local_generate',side_effect=fixture):
            with concurrent.futures.ThreadPoolExecutor(10) as ex:
                results = list(ex.map(lambda _: self.req('POST','/tasks',token,data)[1],range(10)))
            self.assertEqual(len({r['task_id'] for r in results}),1)
            tid = results[0]['task_id']
            row = self.wait(tid,token)
            self.assertEqual(row['status'],'done',row)
        aid = row['artifact_id']
        path = '/artifacts/'+aid
        self.assertEqual(self.req('POST','/tasks',token,{**data,'message':'other'})[0],409)
        self.assertIn('Запуск-4389',self.req('GET',path+'/download',token)[1].decode())
        for t in self.tokens[1:4]:
            for verb,p in [('GET',path),('GET',path+'/preview'),('GET',path+'/download'),('DELETE',path),
                            ('GET','/tasks/'+tid),('POST','/tasks/'+tid+'/retry'),('DELETE','/tasks/'+tid)]:
                with self.subTest(p=p,verb=verb):
                    self.assertEqual(self.req(verb,p,t,{})[0],404)
        with core.db() as c:
            self.assertNotIn('Запуск-4389',''.join(c.iterdump()))
            c.execute("UPDATE mind_artifacts SET sha256='broken' WHERE id=?",(aid,))
        self.assertEqual(self.req('GET',path+'/download',token)[0],409)
        self.assertEqual(self.req('DELETE',path,token)[0],200)

    def test_queue_and_cancellation(self):
        jobs.generation.acquire()
        try:
            pending = []
            for token in self.tokens[:10]:
                for _ in range(2):
                    status,d,_ = self.req('POST','/tasks',token,dict(message='Проверка очереди'))
                    self.assertEqual(status,202,d)
                    pending.append((token,d['task_id']))
                self.assertEqual(self.req('POST','/tasks',token,dict(message='Проверка'))[0],429)
            self.assertEqual(self.req('POST','/tasks',self.tokens[10],dict(message='Проверка'))[0],429)
            for token,tid in pending:
                self.assertEqual(self.req('DELETE','/tasks/'+tid,token)[1]['status'],'cancelled')
        finally:
            jobs.generation.release()
        jobs.pool.submit(lambda:None).result(timeout=10)

    def test_model_disk_failure_restart(self):
        t = self.tokens[0]
        for target,exc in [('mind.engine.local_generate',TimeoutError()),('mind.render.subprocess.run',OSError(28,'full'))]:
            with patch('mind.engine.local_generate',side_effect=fixture),patch(target,side_effect=exc):
                task = self.req('POST','/tasks',t,dict(message='Сделай PDF памятку'))[1]
                self.assertEqual(self.wait(task['task_id'],t)['status'],'failed')
            self.assertEqual(self.req('GET','/health')[0],200)
        with core.db() as c:
            c.execute("INSERT INTO mind_tasks(id,user_id,kind,status,created,updated) VALUES('fault',?,'mind','running','','')",(self.users[0]['id'],))
        jobs.recover()
        with core.db() as c:
            self.assertEqual(c.execute("SELECT error FROM mind_tasks WHERE id='fault'").fetchone()[0],'interrupted')
            self.assertFalse(c.execute("SELECT 1 FROM mind_artifacts a JOIN mind_tasks t ON a.task_id=t.id WHERE t.status='failed'").fetchone())

    def test_rotation_and_idle(self):
        data = self.login(2)
        def rotate(r):
            return self.req('POST','/auth/refresh',data={'refresh_token':r['refresh_token']})
        first = rotate(data)[1]
        second = rotate(first)[1]
        self.assertEqual(rotate(data)[0],401)
        self.assertEqual(self.req('GET','/me',second['access_token'])[0],401)
        data = self.login(3)
        with core.db() as c:
            c.execute("UPDATE auth_sessions SET last_seen='2000-01-01T00:00:00+00:00' WHERE id=?",(data['session_id'],))
        self.assertEqual(rotate(data)[0],401)

    def test_admin_roles_and_privacy(self):
        for i in range(4):
            t = self.tokens[i]
            status,d,_ = self.req('GET','/admin/users',t)
            self.assertEqual(status,200 if i>=2 else 403)
            for forbidden in ('hash','wrap','messages','prompt','title','display_name'):
                self.assertNotIn(forbidden,str(d))
            self.assertEqual(self.req('POST','/me',t,{'role':'admin'})[0],400)
            self.assertEqual(self.req('POST','/admin/users/'+self.users[2]['id']+'/status',t,{'status':'blocked'})[0],403)

    def test_cookie_and_unsafe_input(self):
        headers={'Origin':'https://test.invalid','X-Chelsy':'cabinet'}
        code,d,h = self.req('POST','/auth/login',data=dict(email='u0@example.org',password=PW+'0'),headers=headers)
        self.assertEqual(code,200)
        self.assertNotIn('token',str(d))
        cookies = h.get_all('Set-Cookie')
        for s in cookies:
            for flag in ('Secure','HttpOnly','SameSite=Strict'):
                self.assertIn(flag,s)
        cookie = '; '.join(x.split(';')[0] for x in cookies)
        for i in range(100):
            with self.subTest(case=i):
                path = ['/me','/memory','/auth/logout','/me/password','/tasks'][i%5]
                hdr = dict(headers,Cookie=cookie,Origin=f'https://other{i}.invalid')
                self.assertEqual(self.req('POST',path,data={},headers=hdr)[0],403)
        self.assertEqual(self.req('GET','/me',headers={'Cookie':cookie})[0],200)
        for d in [None,42,[],{},True,'x'*8001,'\ud800']:
            self.assertEqual(self.req('POST','/tasks',self.tokens[1],{'message':d})[0],400)

    def test_password_rewrap_and_backup(self):
        t = self.tokens[11]
        secret = 'private-needle-4488'
        self.assertEqual(self.req('POST','/memory',t,{'key':'pet','value':secret})[0],200)
        self.assertNotIn(secret,str(self.req('GET','/memory',self.tokens[3])[1]))
        new = PW+'-changed'
        self.assertEqual(self.req('POST','/me/password',t,{'current_password':PW+'11','new_password':new})[0],200)
        self.assertEqual(self.req('GET','/memory',t)[0],401)
        t = self.login(11,new)['access_token']
        self.assertIn(secret,str(self.req('GET','/memory',t)[1]))
        backup = migrations.backup(core.DB_PATH)
        c = sqlite3.connect(backup)
        try:
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertEqual(set(r[0] for r in c.execute('SELECT id FROM auth_users')),{u['id'] for u in self.users})
            self.assertNotIn(secret,''.join(c.iterdump()))
            vault.unlock(c,self.users[11]['id'],new)
        finally:
            c.close()
