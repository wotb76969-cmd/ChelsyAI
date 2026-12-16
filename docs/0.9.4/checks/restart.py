"""Start real disposable Host processes. Only model responses are synthetic."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.client import HTTPConnection
from pathlib import Path
import tempfile, json, os, sys, threading, secrets, subprocess, time, sqlite3, hashlib
from contextlib import closing, contextmanager

sys.path.insert(0, os.getcwd())
from test_support094 import fixture

started = threading.Event()
release = threading.Event()


class Model(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, obj):
        raw = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.respond({"models": [{"name": "synthetic"}]})

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not started.is_set():
            started.set()
            release.wait(25)
            return
        self.respond(dict(done=True, message=dict(content=fixture(data["messages"][-1]["content"]))))


CHILD = """
import sys,os,json
from pathlib import Path
import core,host_server
from auth import ensure_bootstrap_admins
core.DATA=Path(sys.argv[1])
core.DB_PATH=core.DATA/'test.db'
secret=json.loads(sys.stdin.readline())
os.environ.update(CHELSY_ADMIN_EMAILS='test1@example.org,test2@example.org',CHELSY_ADMIN_PASSWORD_1=secret[0],CHELSY_ADMIN_PASSWORD_2=secret[1])
with core.db() as c:
    ensure_bootstrap_admins(c)
for i in ('1','2'):os.environ.pop('CHELSY_ADMIN_PASSWORD_'+i)
original=host_server.make_server
def bind(*args):
    server=original(0)
    (core.DATA/'ready').write_text(str(server.server_port))
    return server
host_server.make_server=bind
host_server.serve()
"""


def wait_for(check):
    for _ in range(250):
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise TimeoutError()


@contextmanager
def boot(root, model_port, keys):
    ready = root / "ready"
    ready.unlink(missing_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("CHELSY_")}
    env.update(
        CHELSY_OLLAMA_URL=f"http://127.0.0.1:{model_port}",
        CHELSY_AUTH_MODE="own",
        CHELSY_HOST_BIND="127.0.0.1",
    )
    with subprocess.Popen(
        [sys.executable, "-c", CHILD, str(root)],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        env=env,
        text=True,
    ) as host:
        try:
            host.stdin.write(json.dumps(keys) + "\n")
            host.stdin.close()
            port = int(wait_for(lambda: ready.read_text() if ready.exists() else None))

            def req(path, body=None, token="", expected=200):
                conn = HTTPConnection("127.0.0.1", port, timeout=8)
                try:
                    headers = {"Content-Type": "application/json"}
                    if token:
                        headers["Authorization"] = "Bearer " + token
                    conn.request(
                        "GET" if body is None else "POST",
                        "/api/v3" + path,
                        None if body is None else json.dumps(body),
                        headers,
                    )
                    resp = conn.getresponse()
                    raw = resp.read()
                    assert resp.status == expected, (path, resp.status)
                    return raw if path.endswith("/download") else json.loads(raw)
                finally:
                    conn.close()

            assert req("/health")["ok"]
            token = req("/auth/login", dict(email="test1@example.org", password=keys[0]))["access_token"]
            yield host, lambda path, body=None, expected=200: req(path, body, token, expected)
        finally:
            if host.poll() is None:
                host.kill()
            host.wait(timeout=8)


def main():
    if not __debug__:
        raise RuntimeError("Enable assertions")
    keys = [secrets.token_urlsafe(27) for _ in range(2)]
    with tempfile.TemporaryDirectory() as td, ThreadingHTTPServer(("127.0.0.1", 0), Model) as model:
        threading.Thread(target=model.serve_forever, daemon=True).start()
        params = Path(td), model.server_port, keys
        with boot(*params) as (p, req):
            req("/memory", dict(key="name", value="Test"))
            tid = req("/tasks", dict(message="Создай TXT Проверка 29", idempotency_key="one"), 202)["task_id"]
            assert started.wait(10)
            p.kill()
            p.wait(timeout=8)
            release.set()
        with boot(*params) as (p, req):
            assert req("/memory")["memory"]["name"] == "Test"
            assert req("/tasks/" + tid)["error"] == "interrupted"
            assert req("/artifacts")["artifacts"] == []
            assert (
                req("/tasks", dict(message="Создай TXT Проверка 29", idempotency_key="one"))["task_id"] == tid
            )
            retry = req("/tasks/" + tid + "/retry", dict(idempotency_key="two"), 202)["task_id"]
            result = wait_for(
                lambda: (x if (x := req("/tasks/" + retry))["status"] in ["failed", "done"] else None)
            )
            file = "/artifacts/" + result["artifact_id"]
            raw = req(file + "/download")
            assert "Проверка 29" in raw.decode()
            assert req(file)["artifact"]["sha256"] == hashlib.sha256(raw).hexdigest()
            req("/admin/maintenance", dict(enabled=True))
            req("/tasks", dict(message="Проверка"), 503)
            req("/admin/stop", {}, 202)
            assert p.wait(timeout=8) == 0
        with boot(*params) as (p, req):
            assert req(file + "/download") == raw
            req("/admin/stop", {}, 202)
            assert p.wait(timeout=8) == 0
        model.shutdown()
        with closing(sqlite3.connect(Path(td) / "test.db")) as c:
            assert c.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            assert c.execute("PRAGMA foreign_key_check").fetchall() == []
            assert c.execute("SELECT COUNT(*) FROM mind_artifacts").fetchone() == (1,)
    print(
        json.dumps(
            dict(
                host_starts=3,
                forced_exit_during_model_request=1,
                graceful_exits=2,
                model="loopback fixture",
                verified_files_after_restart=1,
                integrity="ok",
                maintenance_status=503,
            )
        )
    )


if __name__ == "__main__":
    main()
