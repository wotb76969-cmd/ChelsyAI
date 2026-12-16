"""Run from the Host directory with Playwright, test Chromium and openssl.
The ephemeral TLS certificate is trusted only inside this isolated test context.
"""

from pathlib import Path
import tempfile, ssl, threading, os, sys, subprocess
from playwright.sync_api import sync_playwright

sys.path.insert(0, os.getcwd())
import host_server, core
from auth.accounts import create_user

root = Path("../ChelsyGroup_Web").resolve()


class H(host_server.Handler):
    def do_GET(self):
        if self.path.startswith("/api/"):
            return super().do_GET()
        path = root / self.path.split("?")[0][1:]
        if not path.resolve().is_relative_to(root) or not path.is_file():
            return self.reply(404, {})
        import mimetypes

        d = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Length", str(len(d)))
        self.send_header("Content-Type", mimetypes.guess_type(str(path))[0] or "text/plain")
        self.send_header(
            "Content-Security-Policy",
            (root / "_headers").read_text().split("Content-Security-Policy: ")[1].strip(),
        )
        self.end_headers()
        self.wfile.write(d)


with tempfile.TemporaryDirectory() as td:
    core.DATA = Path(td)
    core.DB_PATH = core.DATA / "test.db"
    with core.db() as c:
        create_user(c, "ui@example.org", "only-for-ui-testing")
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            td + "/k",
            "-out",
            td + "/c",
            "-subj",
            "/CN=localhost",
            "-days",
            "1",
        ],
        check=True,
        stderr=subprocess.DEVNULL,
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(td + "/c", td + "/k")
    srv = host_server.HostServer(("127.0.0.1", 0), H)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM"), args=["--no-sandbox"])
        page = browser.new_page(ignore_https_errors=True)
        page.set_default_timeout(4500)
        page.on("pageerror", lambda e: print("error", e))
        page.on("console", lambda e: print(e.type, e.text[:170]) if e.type == "error" else None)
        page.on("response", lambda r: print(r.status, r.url.split("/")[-1]) if r.status >= 400 else None)
        page.goto(f"https://127.0.0.1:{srv.server_port}/login.html")
        page.fill("#login-email", "ui@example.org")
        page.fill("#login-password", "only-for-ui-testing")
        page.click("#login-form button[type=submit]")
        page.wait_for_selector("#account-content:not([hidden])")
        page.wait_for_selector("#cabinet-overview h3")
        print("browser", browser.version)
        for width in [360, 390, 768, 1280, 1920]:
            page.set_viewport_size(dict(width=width, height=920))
            for name in [
                "overview",
                "profile",
                "security",
                "memory",
                "tasks",
                "files",
                "privacy",
                "settings",
            ]:
                page.click("[data-panel=" + name + "]")
                page.wait_for_selector("#panel-" + name + ":not([hidden])")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (width, name)
            print("width OK", width)
        page.click("[data-panel=profile]")
        page.fill("[name=display_name]", "<test>")
        page.click("#profile-form button")
        page.wait_for_selector("#profile-status:not(:empty)")
        page.reload()
        page.wait_for_selector("#cabinet-overview h3")
        assert page.inner_text("#account-name") == "<test>"
        page.click("[data-panel=memory]")
        page.fill("#fact-form [name=key]", "pet")
        page.fill("#fact-form [name=value]", "cat")
        page.click("#fact-form button")
        page.wait_for_selector("#facts p")
        page.click("#signout-button")
        page.wait_for_url("**/login.html")
        print("profile memory logout OK")
        browser.close()
    srv.shutdown()
    srv.server_close()
