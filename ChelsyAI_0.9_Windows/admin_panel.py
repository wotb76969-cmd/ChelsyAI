"""Chelsy Host Admin Panel 0.9.4 (ADM-02) — local Tk UI, no private user content.

Run: python admin_panel.py
Remote admin UI is OFF by default. Only loopback HTTP or HTTPS is allowed.
"""
from __future__ import annotations

import json
from transport import direct
import os
import subprocess
import sys
from pathlib import Path
import threading
import tkinter as tk
from tkinter import messagebox, ttk, simpledialog
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

_DEFAULT = 'http://127.0.0.1:8787'
HOST = os.environ.get('CHELSY_ADMIN_HOST', _DEFAULT).rstrip('/')


def _assert_safe_admin_host(url: str) -> None:
    """Refuse remote plaintext HTTP so admin passwords are not sent in cleartext."""
    parts = urlsplit(url)
    host = (parts.hostname or '').lower()
    if parts.username or parts.password or parts.query or parts.fragment or parts.path:
        raise ValueError('Нужен origin Host')
    if parts.scheme == 'https':
        return
    if parts.scheme == 'http' and host in ('127.0.0.1', 'localhost', '::1'):
        return
    raise ValueError(
        'Админ-панель: разрешён только http://127.0.0.1 (локально) или https://… '
        'Удалённый HTTP запрещён (SEC-02).'
    )


_assert_safe_admin_host(HOST)


class Api:
    def __init__(self):
        self.access = ''
        self.refresh = ''
        self.user = None

    def call(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode('utf-8')
        headers = {'Accept': 'application/json'}
        if data is not None:
            headers['Content-Type'] = 'application/json'
        if self.access:
            headers['Authorization'] = 'Bearer ' + self.access
        req = Request(HOST + path, data=data, headers=headers, method=method)
        with direct().open(req, timeout=20) as resp:
            return json.load(resp)

    def login(self, email, password):
        result = self.call('POST', '/api/v3/auth/login', {
            'email': email, 'password': password, 'device_label': 'admin-panel',
        })
        if not result.get('user', {}).get('is_admin'):
            raise PermissionError('Нужен административный аккаунт')
        self.access = result['access_token']
        self.refresh = result['refresh_token']
        self.user = result['user']
        return self.user


class AdminApp:
    def __init__(self, root):
        self.root = root
        self.api = Api()
        root.title('Chelsy AI · Панель Host 0.9.4')
        root.geometry('920x640')
        root.configure(bg='#0B0C20')
        self._login_ui()

    def start_host(self):
        if HOST != _DEFAULT:
            return messagebox.showwarning('Host','Запуск доступен только на локальном Host по умолчанию')
        if getattr(sys,'frozen',False):
            cmd = [str(Path(sys.executable).parent.parent / 'Host' / 'ChelsyHost.exe')]
        else:
            cmd = [sys.executable,str(Path(__file__).with_name('host_server.py'))]
        try:
            subprocess.Popen(cmd)
        except OSError:
            messagebox.showerror('Host','Не удалось запустить процесс Host')

    def stop_host(self,restart=False):
        if not messagebox.askyesno('Host','Остановить Host? Ожидающие задачи будут отменены.'):
            return
        def ok(_):
            self.api = Api()
            for item in self.root.winfo_children():
                item.destroy()
            self._login_ui()
            if restart:
                self.root.after(2000,self.start_host)
        self._bg(lambda:self.api.call('POST','/api/v3/admin/stop',{}),ok)

    def provision(self):
        email = simpledialog.askstring('Аккаунт','Email нового пользователя')
        if not email:
            return
        password = simpledialog.askstring('Аккаунт','Временный пароль от 15 символов',show='*')
        if password:
            self._bg(lambda:self.api.call('POST','/api/v3/admin/users',dict(email=email,password=password)),
                     lambda _:self.refresh_users())

    def manage(self,op):
        selected = self.users.selection()
        if not selected:
            return
        uid = self.users.item(selected[0],'values')[4]
        data = {}
        if op=='quota':
            data['mb'] = simpledialog.askinteger('Квота','Максимальный размер в МБ',minvalue=1,maxvalue=102400)
            if data['mb'] is None:
                return
        elif not messagebox.askyesno('Сеансы','Отозвать все сеансы пользователя?'):
            return
        self._bg(lambda:self.api.call('POST',f'/api/v3/admin/users/{uid}/{op}',data),lambda _:self.refresh_users())

    def _bg(self, work, on_ok, on_err=None):
        def runner():
            try:
                result = work()
            except Exception as exc:
                err = exc
                self.root.after(0, lambda: (on_err or (lambda e: messagebox.showerror('Ошибка', str(e))))(err))
                return
            self.root.after(0, lambda: on_ok(result))
        threading.Thread(target=runner, daemon=True).start()

    def _login_ui(self):
        frame = ttk.Frame(self.root, padding=24)
        frame.pack(expand=True)
        ttk.Button(frame,text='Запустить локальный Host',command=self.start_host).grid(row=5,column=1)
        ttk.Label(frame, text='Вход администратора').grid(row=0, column=0, columnspan=2, pady=8)
        ttk.Label(frame, text='Email').grid(row=1, column=0, sticky='e')
        ttk.Label(frame, text='Пароль').grid(row=2, column=0, sticky='e')
        self.email = tk.StringVar()
        self.password = tk.StringVar()
        ttk.Entry(frame, textvariable=self.email, width=40).grid(row=1, column=1, pady=4)
        ttk.Entry(frame, textvariable=self.password, show='*', width=40).grid(row=2, column=1, pady=4)
        ttk.Button(frame, text='Войти', command=self._do_login).grid(row=3, column=1, sticky='e', pady=12)
        ttk.Label(
            frame,
            text=f'Host: {HOST}\nАдминистратор не видит чаты и файлы пользователей.\n'
                 'Удалённый HTTP отключён; для удалённого доступа нужен HTTPS.',
            wraplength=420,
        ).grid(row=4, column=0, columnspan=2)

    def _do_login(self):
        email, password = self.email.get().strip(), self.password.get()

        def work():
            return self.api.login(email, password)

        def ok(_user):
            for w in self.root.winfo_children():
                w.destroy()
            self._main_ui()

        def err(exc):
            if isinstance(exc, PermissionError):
                messagebox.showerror('Отказ', str(exc))
            else:
                messagebox.showerror('Ошибка', f'Не удалось войти: {type(exc).__name__}')

        self._bg(work, ok, err)

    def _main_ui(self):
        nb = ttk.Notebook(self.root)
        nb.pack(fill='both', expand=True, padx=8, pady=8)
        self.status_tab = ttk.Frame(nb)
        self.users_tab = ttk.Frame(nb)
        self.errors_tab = ttk.Frame(nb)
        nb.add(self.status_tab, text='Сервер')
        nb.add(self.users_tab, text='Аккаунты')
        nb.add(self.errors_tab, text='Ошибки')
        ttk.Button(self.status_tab, text='Обновить статус', command=self.refresh_status).pack(anchor='w', padx=8, pady=8)
        bar = ttk.Frame(self.status_tab)
        bar.pack(fill='x')
        for label, fn in [('Остановить',self.stop_host),('Перезапустить',lambda:self.stop_host(True)),
                          ('Обслуживание',lambda:self.maintenance(True)),('Продолжить',lambda:self.maintenance(False))]:
            ttk.Button(bar,text=label,command=fn).pack(side='left',padx=4)
        self.status_text = tk.Text(self.status_tab, height=20, bg='#12132a', fg='#E8E6F5', insertbackground='#E8E6F5')
        self.status_text.pack(fill='both', expand=True, padx=8, pady=8)
        ttk.Button(self.users_tab, text='Обновить список', command=self.refresh_users).pack(anchor='w', padx=8, pady=8)
        cols = ('email', 'role', 'status', 'quota', 'id')
        self.users = ttk.Treeview(self.users_tab, columns=cols, show='headings')
        for c, t in zip(cols, ('Email', 'Роль', 'Статус', 'Квота МБ', 'ID')):
            self.users.heading(c, text=t)
            self.users.column(c, width=140 if c != 'id' else 220)
        self.users.pack(fill='both', expand=True, padx=8, pady=8)
        btns = ttk.Frame(self.users_tab)
        ttk.Button(btns,text='Создать',command=self.provision).pack(side='left')
        ttk.Button(btns,text='Квота',command=lambda:self.manage('quota')).pack(side='left')
        ttk.Button(btns,text='Отозвать сеансы',command=lambda:self.manage('revoke')).pack(side='left')
        btns.pack(fill='x', padx=8, pady=4)
        ttk.Button(btns, text='Заблокировать', command=lambda: self._set_status('blocked')).pack(side='left', padx=4)
        ttk.Button(btns, text='Разблокировать', command=lambda: self._set_status('active')).pack(side='left', padx=4)
        ttk.Label(self.users_tab, text='Названия личных документов и темы задач не показываются (SEC-04).').pack(anchor='w', padx=8)
        self.err_text = tk.Text(self.errors_tab, height=24, bg='#12132a', fg='#E8E6F5')
        self.err_text.pack(fill='both', expand=True, padx=8, pady=8)
        ttk.Button(self.errors_tab, text='Обновить', command=self.refresh_errors).pack(anchor='w', padx=8, pady=4)
        self.refresh_status()
        self.refresh_users()
        self.refresh_errors()

    def maintenance(self,enabled):
        self._bg(lambda:self.api.call('POST','/api/v3/admin/maintenance',{'enabled':enabled}),lambda _: self.refresh_status())

    def refresh_status(self):
        self._bg(
            lambda: self.api.call('GET', '/api/v3/admin/status'),
            lambda data: (self.status_text.delete('1.0', 'end'),
                          self.status_text.insert('end', json.dumps(data, ensure_ascii=False, indent=2))),
        )

    def refresh_users(self):
        def ok(data):
            for i in self.users.get_children():
                self.users.delete(i)
            for u in data.get('users', []):
                self.users.insert('', 'end', values=(
                    u['email'], u['role'], u['status'],
                    f"{u.get('quota_mb_used', 0)}/{u.get('quota_mb_limit', 512)}", u['id'],
                ))
        self._bg(lambda: self.api.call('GET', '/api/v3/admin/users'), ok)

    def _set_status(self, status):
        sel = self.users.selection()
        if not sel:
            return
        uid = self.users.item(sel[0], 'values')[4]
        self._bg(
            lambda: self.api.call('POST', f'/api/v3/admin/users/{uid}/status',
                                  {'status': status, 'reason': 'admin-panel'}),
            lambda _: self.refresh_users(),
            lambda exc: messagebox.showerror('Статус', f'{type(exc).__name__}: операция отклонена или ошибка'),
        )

    def refresh_errors(self):
        def ok(data):
            self.err_text.delete('1.0', 'end')
            for e in data.get('errors', []):
                self.err_text.insert('end', f"{e['at']} [{e['code']}] {e['module']} {e['message']}\n")
        self._bg(
            lambda: self.api.call('GET', '/api/v3/admin/errors'),
            ok,
            lambda exc: self.err_text.insert('end', f'Ошибка загрузки: {type(exc).__name__}\n'),
        )


def main():
    os.environ.setdefault('CHELSY_APPDATA', '1')
    root = tk.Tk()
    style = ttk.Style(root)
    try:
        style.theme_use('clam')
    except tk.TclError:
        pass
    AdminApp(root)
    root.mainloop()


if __name__ == '__main__':
    main()
