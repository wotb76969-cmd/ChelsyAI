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
        browser = pw.chromium.launch(
            downloads_path=td, executable_path=os.environ.get("CHROMIUM"), args=["--no-sandbox"]
        )
        page = browser.new_page(ignore_https_errors=True, accept_downloads=True)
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
        from unittest.mock import patch
        from test_support094 import fixture
        import json

        page.emulate_media(reduced_motion="reduce")
        page.set_viewport_size(dict(width=640, height=460))

        def select(item):
            selector = "[data-panel=" + item + "]"
            page.focus(selector)
            page.keyboard.press("Enter")
            page.wait_for_selector("#panel-" + item + ":not([hidden])")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        for panel in ["overview", "profile", "security", "memory", "files", "tasks", "privacy", "settings"]:
            select(panel)
        print("keyboard panel activation and 640 CSS px reflow OK")
        select("tasks")
        with patch("mind.engine.local_generate", side_effect=fixture):
            page.fill("#prompt", "Создай TXT Проверка UI 027")
            page.click("#task-form button")
            page.get_by_text("К файлам", exact=True).click(timeout=15000)
        page.get_by_text("Просмотр", exact=True).click()
        page.wait_for_selector("#files-list h3")
        # Inspect the actual Blob passed to Chromium before disk I/O.
        page.evaluate("""() => {
            const create = URL.createObjectURL.bind(URL)
            URL.createObjectURL = blob => {
                window.lastDownload = blob
                return create(blob)
            }
        }""")

        def transfer(selector):
            page.evaluate("window.lastDownload=null")
            with page.expect_download() as downloaded:
                selector.click()
            assert downloaded.value.suggested_filename
            return page.evaluate("window.lastDownload.text()")

        assert "Проверка UI 027" in transfer(page.get_by_text("Скачать", exact=True))
        page.once("dialog", lambda dialog: dialog.accept())
        page.get_by_text("Удалить", exact=True).click()
        page.get_by_text("Файлов пока нет.").wait_for()
        print("synthetic model / real task, preview, download Blob and deletion OK")
        select("memory")
        page.fill("#fact-form [name=key]", "sample")
        page.fill("#fact-form [name=value]", "test-value")
        page.click("#fact-form button")
        page.wait_for_selector("#facts p")
        select("privacy")
        assert json.loads(transfer(page.locator("#export")))["memory"]["sample"] == "test-value"
        select("security")
        page.fill("[name=current_password]", "only-for-ui-testing")
        page.fill("[name=new_password]", "test-changed-private-483")
        page.click("#password-form button")
        page.wait_for_url("**/login.html")
        page.fill("#login-email", "ui@example.org")
        page.fill("#login-password", "test-changed-private-483")
        page.click("#login-form button[type=submit]")
        page.wait_for_selector("#cabinet-overview h3")
        select("memory")
        page.wait_for_selector("#facts p")
        assert "test-value" in page.inner_text("#facts")
        print("export, password change, login and private memory OK")
        browser.close()
    srv.shutdown()
    srv.server_close()
