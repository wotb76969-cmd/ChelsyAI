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

PW = "only-in-test-fixture-48"


class HostTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.old = core.DATA, core.DB_PATH
        core.DATA = Path(cls.tmp.name)
        core.DB_PATH = core.DATA / "sandbox.db"
        cls.env = patch.dict(
            os.environ,
            CHELSY_AUTH_MODE="own",
            CHELSY_REMOTE_ADMIN="0",
            CHELSY_ORIGIN="https://test.invalid",
        )
        cls.env.start()
        rate_limit.reset_for_tests()
        with core.db() as c:
            cls.users = [
                accounts.create_user(
                    c, f"u{i}@example.org", PW + str(i), role="admin" if i in (2, 3) else "user"
                )
                for i in range(12)
            ]
        cls.host = host_server.make_server(0)
        cls.port = cls.host.server_port
        cls.worker = threading.Thread(target=cls.host.serve_forever, daemon=True)
        cls.worker.start()
        cls.tokens = [cls.login(i)["access_token"] for i in range(12)]

    @classmethod
    def tearDownClass(cls):
        cls.host.shutdown()
        cls.host.server_close()
        cls.worker.join()
        jobs.pool.submit(lambda: None).result(timeout=10)
        cls.env.stop()
        core.DATA, core.DB_PATH = cls.old
        cls.tmp.cleanup()

    @classmethod
    def req(cls, method, path, token="", data=None, headers=None):
        h = {"Content-Type": "application/json", **(headers or {})}
        if token:
            h["Authorization"] = "Bearer " + token
        client = HTTPConnection("127.0.0.1", cls.port, timeout=10)
        try:
            client.request(method, "/api/v3" + path, json.dumps(data) if data is not None else None, h)
            response = client.getresponse()
            raw = response.read()
            return (
                response.status,
                (
                    json.loads(raw)
                    if response.getheader("Content-Type", "").startswith("application/json")
                    else raw
                ),
                response.headers,
            )
        finally:
            client.close()

    @classmethod
    def login(cls, i, password=None):
        status, d, _ = cls.req(
            "POST", "/auth/login", data=dict(email=f"u{i}@example.org", password=password or PW + str(i))
        )
        assert status == 200, (status, d)
        return d

    def wait(self, tid, token):
        for _ in range(160):
            code, d, _ = self.req("GET", "/tasks/" + tid, token)
            self.assertEqual(code, 200, d)
            if d["status"] not in ("running", "queued"):
                return d
            time.sleep(0.05)
        self.fail("worker timeout")

    def test_download_isolation_replay_and_privacy(self):
        token = self.tokens[0]
        data = dict(message="Создай TXT Запуск-4389", idempotency_key="same")
        with patch("mind.engine.local_generate", side_effect=fixture):
            with concurrent.futures.ThreadPoolExecutor(10) as ex:
                results = list(ex.map(lambda _: self.req("POST", "/tasks", token, data)[1], range(10)))
            self.assertEqual(len({r["task_id"] for r in results}), 1)
            tid = results[0]["task_id"]
            row = self.wait(tid, token)
            self.assertEqual(row["status"], "done", row)
        aid = row["artifact_id"]
        path = "/artifacts/" + aid
        self.assertEqual(self.req("POST", "/tasks", token, {**data, "message": "other"})[0], 409)
        self.assertIn("Запуск-4389", self.req("GET", path + "/download", token)[1].decode())
        for t in self.tokens[1:4]:
            for verb, p in [
                ("GET", path),
                ("GET", path + "/preview"),
                ("GET", path + "/download"),
                ("DELETE", path),
                ("GET", "/tasks/" + tid),
                ("POST", "/tasks/" + tid + "/retry"),
                ("DELETE", "/tasks/" + tid),
            ]:
                with self.subTest(p=p, verb=verb):
                    self.assertEqual(self.req(verb, p, t, {})[0], 404)
        with core.db() as c:
            self.assertNotIn("Запуск-4389", "".join(c.iterdump()))
            c.execute("UPDATE mind_artifacts SET sha256='broken' WHERE id=?", (aid,))
        self.assertEqual(self.req("GET", path + "/download", token)[0], 409)
        self.assertEqual(self.req("DELETE", path, token)[0], 200)

    def test_pages_and_bounded_export(self):
        token = self.tokens[10]
        for endpoint in ["/tasks", "/artifacts", "/history", "/export"]:
            self.assertEqual(self.req("GET", endpoint + "?offset=-1", token)[0], 400)
            self.assertEqual(self.req("GET", endpoint + "?limit=0", token)[0], 400)
            self.assertEqual(self.req("GET", endpoint + "?limit=1&offset=2", token)[0], 200)
        owner = "u:" + self.users[10]["id"]
        from auth import sessions

        with core.db() as c:
            vault.bind(c, token, sessions.resolve_access_token(c, token))
        try:
            for title in ("One", "Two"):
                core.create_conversation(owner, title)
        finally:
            vault.current.set(None)
        ids = [
            self.req("GET", f"/history?limit=1&offset={i}", token)[1]["conversations"][0]["id"]
            for i in range(2)
        ]
        self.assertNotEqual(*ids)
        with patch("api_v3.EXPORT_LIMIT", 1):
            self.assertEqual(self.req("GET", "/export", token)[0], 413)
        self.assertEqual(self.req("GET", "/me", token)[0], 200)

    def test_chat_busy_preserves_history_and_web_is_opt_in(self):
        from unittest.mock import Mock

        owner = "u:" + self.users[10]["id"]
        handler = Mock()
        with patch.dict(os.environ, CHELSY_ALLOW_WEB="0"), patch(
            "host_server.GENERATION_LOCK"
        ) as lock, patch("core.conversation_messages", return_value=[dict(id=1, role="user")]), patch(
            "core.truncate_from"
        ) as truncate:
            lock.acquire.return_value = False
            self.assertFalse(host_server.allow_web(owner))
            with patch("core.owns_conversation", return_value=True):
                host_server.Handler.v2_chat(
                    handler,
                    owner,
                    dict(message="changed", conversation_id=str(uuid.uuid4()), edit_message_id=1, web=True),
                )
            self.assertEqual(handler.reply.call_args.args[0], 503)
            truncate.assert_not_called()

    def test_queue_and_cancellation(self):
        jobs.generation.acquire()
        try:
            pending = []
            for token in self.tokens[:10]:
                for _ in range(2):
                    status, d, _ = self.req("POST", "/tasks", token, dict(message="Проверка очереди"))
                    self.assertEqual(status, 202, d)
                    pending.append((token, d["task_id"]))
                self.assertEqual(self.req("POST", "/tasks", token, dict(message="Проверка"))[0], 429)
            self.assertEqual(self.req("POST", "/tasks", self.tokens[10], dict(message="Проверка"))[0], 429)
            for token, tid in pending:
                self.assertEqual(self.req("DELETE", "/tasks/" + tid, token)[1]["status"], "cancelled")
        finally:
            jobs.generation.release()
        jobs.pool.submit(lambda: None).result(timeout=10)

    def test_model_disk_failure_restart(self):
        t = self.tokens[0]
        for target, exc in [
            ("mind.engine.local_generate", TimeoutError()),
            ("mind.render.subprocess.run", OSError(28, "full")),
        ]:
            with patch("mind.engine.local_generate", side_effect=fixture), patch(target, side_effect=exc):
                task = self.req("POST", "/tasks", t, dict(message="Сделай PDF памятку"))[1]
                self.assertEqual(self.wait(task["task_id"], t)["status"], "failed")
            self.assertEqual(self.req("GET", "/health")[0], 200)
        with core.db() as c:
            c.execute(
                "INSERT INTO mind_tasks(id,user_id,kind,status,created,updated) VALUES('fault',?,'mind','running','','')",
                (self.users[0]["id"],),
            )
        jobs.recover()
        with core.db() as c:
            self.assertEqual(
                c.execute("SELECT error FROM mind_tasks WHERE id='fault'").fetchone()[0], "interrupted"
            )
            self.assertFalse(
                c.execute(
                    "SELECT 1 FROM mind_artifacts a JOIN mind_tasks t ON a.task_id=t.id WHERE t.status='failed'"
                ).fetchone()
            )

    def test_rotation_and_idle(self):
        data = self.login(2)

        def rotate(r):
            return self.req("POST", "/auth/refresh", data={"refresh_token": r["refresh_token"]})

        first = rotate(data)[1]
        second = rotate(first)[1]
        self.assertEqual(rotate(data)[0], 401)
        self.assertEqual(self.req("GET", "/me", second["access_token"])[0], 401)
        data = self.login(3)
        with core.db() as c:
            c.execute(
                "UPDATE auth_sessions SET last_seen='2000-01-01T00:00:00+00:00' WHERE id=?",
                (data["session_id"],),
            )
        self.assertEqual(rotate(data)[0], 401)

    def test_admin_roles_and_privacy(self):
        for i in range(4):
            t = self.tokens[i]
            status, d, _ = self.req("GET", "/admin/users", t)
            self.assertEqual(status, 200 if i >= 2 else 403)
            for forbidden in ("hash", "wrap", "messages", "prompt", "title", "display_name"):
                self.assertNotIn(forbidden, str(d))
            self.assertEqual(self.req("POST", "/me", t, {"role": "admin"})[0], 400)
            self.assertEqual(
                self.req("POST", "/admin/users/" + self.users[2]["id"] + "/status", t, {"status": "blocked"})[
                    0
                ],
                403,
            )

    def test_cookie_and_unsafe_input(self):
        headers = {"Origin": "https://test.invalid", "X-Chelsy": "cabinet"}
        code, d, h = self.req(
            "POST", "/auth/login", data=dict(email="u0@example.org", password=PW + "0"), headers=headers
        )
        self.assertEqual(code, 200)
        self.assertNotIn("token", str(d))
        cookies = h.get_all("Set-Cookie")
        for s in cookies:
            for flag in ("Secure", "HttpOnly", "SameSite=Strict"):
                self.assertIn(flag, s)
        cookie = "; ".join(x.split(";")[0] for x in cookies)
        for i in range(100):
            with self.subTest(case=i):
                path = ["/me", "/memory", "/auth/logout", "/me/password", "/tasks"][i % 5]
                hdr = dict(headers, Cookie=cookie, Origin=f"https://other{i}.invalid")
                self.assertEqual(self.req("POST", path, data={}, headers=hdr)[0], 403)
        self.assertEqual(self.req("GET", "/me", headers={"Cookie": cookie})[0], 200)
        for d in [None, 42, [], {}, True, "x" * 8001, "\ud800"]:
            self.assertEqual(self.req("POST", "/tasks", self.tokens[1], {"message": d})[0], 400)

    def test_password_rewrap_and_backup(self):
        t = self.tokens[11]
        secret = "private-needle-4488"
        self.assertEqual(self.req("POST", "/memory", t, {"key": "pet", "value": secret})[0], 200)
        self.assertNotIn(secret, str(self.req("GET", "/memory", self.tokens[3])[1]))
        new = PW + "-changed"
        self.assertEqual(
            self.req("POST", "/me/password", t, {"current_password": PW + "11", "new_password": new})[0],
            200,
        )
        self.assertEqual(self.req("GET", "/memory", t)[0], 401)
        t = self.login(11, new)["access_token"]
        self.assertIn(secret, str(self.req("GET", "/memory", t)[1]))
        backup = migrations.backup(core.DB_PATH)
        c = sqlite3.connect(backup)
        try:
            self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(
                set(r[0] for r in c.execute("SELECT id FROM auth_users")), {u["id"] for u in self.users}
            )
            self.assertNotIn(secret, "".join(c.iterdump()))
            vault.unlock(c, self.users[11]["id"], new)
        finally:
            c.close()


class TransferTests(unittest.TestCase):
    def test_rehearsal_backup_restore_and_wrong_key(self):
        from offline_transfer import rehearse, transfer
        from cryptography.exceptions import InvalidTag

        with tempfile.TemporaryDirectory() as td:
            a, b, z, d = [Path(td) / x for x in ("a.db", "b.db", "backup.aes", "restored.db")]
            uid, cid, mid = (str(uuid.uuid4()) for _ in range(3))
            migrations.migrate(a, target=4)
            with sqlite3.connect(a) as c:
                c.execute("INSERT INTO conversations VALUES(?,?,'Title','t','t',1,0,0)", (cid, "sb:" + uid))
                c.execute(
                    "INSERT INTO messages(username,role,content,created,conversation_id,client_id) VALUES(?,'user','private','t',?,?)",
                    ("sb:" + uid, cid, mid),
                )
                c.execute("INSERT INTO personal_memory VALUES(?,'city','Samara','t','t')", ("sb:" + uid,))
            c.close()
            rehearse(a, b, uid, "person@example.org", PW)
            self.assertEqual(migrations.inspect(a)["version"], 4)
            counts = transfer(b, z, PW)
            with self.assertRaises(InvalidTag):
                transfer(z, d, PW + "bad", restore=True)
            self.assertFalse(d.exists())
            self.assertEqual(counts, transfer(z, d, PW, restore=True))
            with patch.object(core, "DATA", Path(td)), patch.object(core, "DB_PATH", d), core.db() as c:
                self.assertEqual(accounts.get_user(c, uid)["role"], "user")
                owner = "u:" + uid
                ctx = vault.current.set((owner, vault.unlock(c, uid, PW)))
                try:
                    self.assertEqual(core.conversation_messages(owner, cid)[0]["content"], "private")
                    self.assertEqual(core.personal_facts(owner), {"city": "Samara"})
                    self.assertTrue(core.list_conversations(owner)[0]["favorite"])
                finally:
                    vault.current.reset(ctx)


class BuilderBoundaries(unittest.TestCase):
    def test_formula_text_and_total(self):
        from openpyxl import load_workbook
        from mind.artifacts.builder import ArtifactSpec, build_artifact

        with tempfile.TemporaryDirectory() as td:
            a = build_artifact(
                ArtifactSpec(
                    "xlsx",
                    "Budget",
                    "en",
                    [],
                    tables=[
                        dict(
                            headers=["=1+1", "id", "Amount"],
                            rows=[["=1+2", "a", 5]],
                            allow_formulas=True,
                            add_total=True,
                        )
                    ],
                ),
                Path(td),
            )
            wb = load_workbook(a.path)
            self.assertEqual(wb.active["A1"].data_type, "s")
            self.assertEqual(wb.active["A2"].data_type, "s")
            self.assertEqual(wb.active["C3"].value, "=SUM(C2:C2)")
            wb.close()

    def test_incomplete_stream_rejected(self):
        import io, ollama_client

        with patch.object(
            ollama_client, "_post", return_value=io.BytesIO(b'{"message":{"content":"partial"}}\n')
        ):
            with self.assertRaises(ollama_client.OllamaError):
                list(ollama_client.stream_chat("local", []))

    def test_admin_setup_is_atomic(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "db"
            migrations.migrate(db)
            c = sqlite3.connect(db)
            with patch.dict(
                os.environ,
                CHELSY_ADMIN_EMAILS="a@example.org,b@example.org",
                CHELSY_ADMIN_PASSWORD_1=PW,
                CHELSY_ADMIN_PASSWORD_2=PW,
            ):
                with self.assertRaises(accounts.AuthError):
                    accounts.ensure_bootstrap_admins(c)
                self.assertEqual(c.execute("SELECT count(*) FROM auth_users").fetchone()[0], 0)
                os.environ["CHELSY_ADMIN_PASSWORD_2"] = PW + "2"
                self.assertEqual(len(accounts.ensure_bootstrap_admins(c)), 2)
                self.assertFalse(accounts.ensure_bootstrap_admins(c))
            c.close()


class RestartTest(unittest.TestCase):
    def test_kill_with_uncommitted_artifact_and_reconnect(self):
        """Terminate only a throwaway test process using its own DB and OS-assigned port."""
        import subprocess
        import sys

        script = """
import sys,threading,core,host_server
from pathlib import Path
from mind import jobs
core.DATA=Path(sys.argv[1])
core.DB_PATH=core.DATA/'crash.db'
jobs.recover()
s=host_server.make_server(0)
threading.Thread(target=s.serve_forever,daemon=True).start()
with core.db() as c:
    if sys.argv[2]=='first':
        c.execute("INSERT INTO mind_tasks(id,user_id,kind,status,created,updated) VALUES('t','u','test','running','','')")
        c.commit()
        c.execute("UPDATE mind_tasks SET status='done' WHERE id='t'")
        c.execute("INSERT INTO mind_artifacts(id,user_id,format,mime,filename,size_bytes,sha256,created,updated,storage_path) VALUES('a','u','txt','text/plain','bad',1,'x','','','')")
    print(s.server_port,flush=True)
    sys.stdin.readline()
"""
        with tempfile.TemporaryDirectory() as td:
            for stage in ("first", "second"):
                with subprocess.Popen(
                    [sys.executable, "-u", "-c", script, td, stage],
                    cwd=Path(__file__).parent,
                    stdout=subprocess.PIPE,
                    stdin=subprocess.PIPE,
                    text=True,
                ) as p:
                    try:
                        port = int(p.stdout.readline())
                        client = HTTPConnection("127.0.0.1", port, timeout=4)
                        client.request("GET", "/api/v3/health")
                        response = client.getresponse()
                        self.assertTrue(json.loads(response.read())["ok"])
                        client.close()
                    finally:
                        p.kill()
                        p.wait(timeout=5)
            db = sqlite3.connect(Path(td) / "crash.db")
            try:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(
                    db.execute("SELECT status,error FROM mind_tasks WHERE id='t'").fetchone(),
                    ("failed", "interrupted"),
                )
                self.assertEqual(db.execute("SELECT COUNT(*) FROM mind_artifacts").fetchone()[0], 0)
            finally:
                db.close()
