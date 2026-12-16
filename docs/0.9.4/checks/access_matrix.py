"""Private temporary SQLite and loopback Host only. No external SMTP or model."""

import json
import os
import sys
import re
from unittest.mock import patch
from collections import Counter

sys.path.insert(0, os.getcwd())
from test_resilience094 import HostTests as T, PW
from test_support094 import fixture
from auth import sessions, vault
from mind.artifacts.builder import safe_filename
import core

results = []


def check(group, case, value):
    if not value:
        raise AssertionError((group, case))
    results.append(dict(group=group, case=case, passed=True))


def run():
    token = T.tokens[0]
    owner = "u:" + T.users[0]["id"]
    marker = "owned-private-fixture-004"
    with core.db() as c:
        vault.bind(c, token, sessions.resolve_access_token(c, token))
    try:
        cid = core.create_conversation(owner, marker)
    finally:
        vault.current.set(None)
    assert T.req("POST", "/memory", token, dict(key="sample", value=marker))[0] == 200
    with patch("mind.engine.local_generate", side_effect=fixture):
        job = T.req("POST", "/tasks", token, dict(message="Создай TXT " + marker))[1]
        task = T().wait(job["task_id"], token)
    assert task["status"] == "done"
    doc = "/artifacts/" + task["artifact_id"]
    task_path = "/tasks/" + task["task_id"]
    chat = "/history/" + cid
    for idx, other in enumerate(T.tokens[1:9], start=1):
        role = ("admin" if idx in [2, 3] else "user") + str(idx)
        for method, url in [
            ("GET", doc),
            ("GET", doc + "/preview"),
            ("GET", doc + "/download"),
            ("DELETE", doc),
            ("GET", task_path),
            ("DELETE", task_path),
            ("POST", task_path + "/retry"),
            ("GET", chat),
            ("DELETE", chat),
            ("POST", chat),
        ]:
            label = (
                method
                + " "
                + url.replace(doc, "/artifacts/{id}")
                .replace(task_path, "/tasks/{id}")
                .replace(chat, "/history/{id}")
            )
            check("owner", role + " " + label, T.req(method, url, other, {"favorite": True})[0] == 404)
        for path in ["/memory", "/export", "/history", "/tasks", "/artifacts"]:
            status, details, _ = T.req("GET", path, other)
            check(
                "lists",
                role + " " + path,
                status == 200
                and all(k not in str(details) for k in [marker, cid, task["task_id"], task["artifact_id"]]),
            )
    for path in [doc + "/download", chat, task_path]:
        check("positive", path.split("/")[1], T.req("GET", path, token)[0] == 200)
    for endpoint in ["/tasks", "/artifacts", "/history", "/export", chat]:
        for arg in ["offset=-1", "limit=0", "limit=501", "limit=none"]:
            check(
                "pagination",
                endpoint.split("/")[1] + (" detail" if endpoint == chat else "") + " " + arg,
                T.req("GET", endpoint + "?" + arg, token)[0] == 400,
            )
    for name in [
        "CON",
        "COM1",
        "NUL",
        "lpt1",
        "PRN",
        "aux",
        "..",
        "/",
        "a:b",
        "a\\b",
        "a?b",
        "a|b",
        "a*b",
        "a\u202eb",
        "a\0b",
    ]:
        out = safe_filename(name, "txt")
        check(
            "filename",
            repr(name),
            out.endswith(".txt") and out != name + ".txt" and not re.search(r"[\\/:?*|\x00\u202e]", out),
        )
    mail_token = T.tokens[9]
    form = dict(password=PW + "9", new_email="recipient@example.org")
    with patch.dict(os.environ, CHELSY_MAIL_FROM=""):
        check("mail", "off", T.req("POST", "/me/email", mail_token, form)[0] == 403)
    with patch.dict(os.environ, CHELSY_MAIL_FROM="local@example.org"), patch("api_v3.smtplib.SMTP") as smtp:
        check("mail", "challenge", T.req("POST", "/me/email", mail_token, form)[0] == 202)
        msg = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        code = msg.get_content().split()[-1]
        check(
            "mail",
            "incorrect code",
            T.req("POST", "/me/email", mail_token, dict(form, code="invalid"))[0] == 400,
        )
        check("mail", "verification", T.req("POST", "/me/email", mail_token, dict(form, code=code))[0] == 200)
        check("mail", "revoked", T.req("GET", "/me", mail_token)[0] == 401)
        check(
            "mail",
            "new address",
            T.req("POST", "/auth/login", data=dict(email=form["new_email"], password=form["password"]))[0]
            == 200,
        )
    for index in (2, 3):
        for endpoint in ["/admin/errors", "/admin/status", "/admin/users"]:
            code, data, _ = T.req("GET", endpoint, T.tokens[index])
            check("management", str(index) + " " + endpoint, code == 200 and marker not in str(data))
    path = "/admin/users/" + T.users[2]["id"] + "/replace"
    for actor, expected in [(2, 202), (2, 403), (3, 200)]:
        check(
            "management",
            f"vote {actor} {expected}",
            T.req("POST", path, T.tokens[actor], dict(incoming=T.users[7]["id"]))[0] == expected,
        )
    with core.db() as c:
        admins = set(
            r[0] for r in c.execute("SELECT id FROM auth_users WHERE role='admin' AND status='active'")
        )
        check("management", "two after transfer", admins == {T.users[i]["id"] for i in [3, 7]})
    check("management", "outgoing revoked", T.req("GET", "/me", T.tokens[2])[0] == 401)
    check("management", "incoming revoked", T.req("GET", "/me", T.tokens[7])[0] == 401)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run with assertions enabled")
    T.setUpClass()
    try:
        run()
        print(
            json.dumps(
                dict(total=len(results), groups=Counter(x["group"] for x in results), cases=results), indent=2
            )
        )
    finally:
        T.tearDownClass()
