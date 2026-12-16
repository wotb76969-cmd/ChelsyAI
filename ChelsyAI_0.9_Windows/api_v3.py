"""Chelsy Host 0.9.4. One connection per request, owner from session only."""

import base64
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import smtplib
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from email.message import EmailMessage
from http.cookies import SimpleCookie
from urllib.parse import urlsplit

import core
import ollama_client
from auth import accounts, sessions, vault
from auth.accounts import AuthError, get_user, _now
from auth.passwords import verify_password

VERSION = "0.9.4"
BASE = "/api/v3"
ID = r"([a-f0-9-]{36})"


class Problem(Exception):
    def __init__(self, status, code, message=""):
        self.status, self.code, self.message = status, code, message or code


def body(h, limit=70000):
    if h.headers.get_content_type() != "application/json":
        raise Problem(415, "json_required")
    sizes = h.headers.get_all("Content-Length", [])
    if h.headers.get("Transfer-Encoding") or len(sizes) != 1 or not re.fullmatch("[0-9]{1,9}", sizes[0]):
        raise Problem(411, "length_required")
    n = int(sizes[0])
    if not 2 <= n <= limit:
        raise Problem(413, "invalid_size")
    raw = h.rfile.read(n)
    if len(raw) != n:
        raise Problem(400, "incomplete")
    data = json.loads(raw.decode())
    json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
    if not isinstance(data, dict):
        raise Problem(400, "object_required")
    return data


EXPORT_LIMIT = 8 * 1024**2


def page(h, maximum):
    args = h.query()
    size, offset = args.get("limit", str(maximum)), args.get("offset", "0")
    if not all(re.fullmatch("[0-9]{1,9}", n) for n in (size, offset)) or not 1 <= int(size) <= maximum:
        raise Problem(400, "invalid_page")
    return int(size), int(offset)


def field(data, name, size=128, optional=False):
    v = data.get(name, "")
    if not isinstance(v, str) or len(v) > size or ("\0" in v) or (not optional and not v.strip()):
        raise Problem(400, "invalid_" + name)
    return v


def cookie(h, name):
    item = SimpleCookie(h.headers.get("Cookie", "")).get("chelsy_" + name)
    return item.value if item else ""


def check_browser(h):
    origin = h.headers.get("Origin")
    browser = bool(
        origin
        or h.headers.get("Cookie")
        or h.headers.get("Sec-Fetch-Site")
        or h.headers.get("X-Chelsy") == "cabinet"
    )
    if browser and h.command != "GET":
        expected = os.getenv("CHELSY_ORIGIN") or "https://" + h.headers.get("Host", "")
        if origin != expected or h.headers.get("X-Chelsy") != "cabinet":
            raise Problem(403, "csrf")
    return browser


def respond_session(h, browser, tokens, user):
    if browser:
        for name, path in [("access", "/"), ("refresh", BASE + "/auth")]:
            val = tokens.get(name + "_token", "")
            age = tokens.get(name + "_expires_in", 0)
            h.cookies.append(
                f"chelsy_{name}={val}; Path={path}; Max-Age={age}; Secure; HttpOnly; SameSite=Strict"
            )
        tokens = {}
    h.reply(200, {"user": user, **tokens})


def authenticate(h, c):
    token = h.token() or cookie(h, "access")
    s = sessions.resolve_access_token(c, token)
    user = get_user(c, s["user_id"]) if s else None
    if not user or user["status"] != "active":
        c.commit()
        raise Problem(401, "auth_required", "Войдите в аккаунт")
    vault.bind(c, token, s)
    user["session_id"] = s["session_id"]
    c.commit()  # release heartbeat write lock before invoking core/model
    return user


def handle(h, method, path):
    h.cookies = []
    try:
        browser = check_browser(h)
        with core.db() as c:
            dispatch(h, method, path[len(BASE) :], c, browser)
    except Problem as e:
        h.reply(e.status, {"error": e.code, "message": e.message})
    except AuthError as e:
        h.reply(400, {"error": "auth_error", "message": str(e)})
    except (ValueError, RecursionError, sqlite3.IntegrityError):
        h.reply(400, {"error": "invalid_request"})
    except PermissionError:
        h.reply(403, {"error": "forbidden"})
    finally:
        vault.current.set(None)


def dispatch(h, m, path, c, browser):
    post, get, delete = m == "POST", m == "GET", m == "DELETE"
    if get and path == "/health":
        return h.reply(
            200,
            dict(
                service="Chelsy AI Host",
                version=VERSION,
                ok=True,
                auth="own",
                mail=bool(os.getenv("CHELSY_MAIL_FROM")),
                registration=False,
            ),
        )
    if post and path == "/auth/register":
        raise Problem(403, "registration_disabled", "Учётную запись создаёт оператор Host.")
    if post and path == "/auth/login":
        d = body(h)
        password = field(d, "password")
        try:
            u = accounts.authenticate_user(c, field(d, "email", 254), password, source=h.client_address[0])
        except AuthError as e:
            raise Problem(429 if "много" in str(e) else 401, "auth_error", str(e))
        uid = u["id"]
        # Recheck credentials inside the write transaction if they changed during login.
        if not c.in_transaction:
            c.execute("BEGIN IMMEDIATE")
        verified = c.execute(
            "SELECT password_hash FROM auth_users WHERE id=? AND status='active'", (uid,)
        ).fetchone()
        if not verified or hashlib.sha256(verified[0].encode()).digest() != u.pop("_verified_hash"):
            raise Problem(401, "auth_required")
        key = vault.unlock(c, uid, password)
        tokens = sessions.create_session(
            c,
            uid,
            key=key,
            is_admin=u["is_admin"],
            device_label=field(d, "device_label", 120, True) or "client",
            user_agent=h.headers.get("User-Agent", "")[:240],
            source_ip=h.client_address[0],
        )
        c.commit()
        return respond_session(h, browser, tokens, get_user(c, uid))
    if post and path == "/auth/refresh":
        d = body(h)
        try:
            tokens = sessions.refresh_session(c, cookie(h, "refresh") if browser else d.get("refresh_token"))
        except ValueError:
            c.commit()  # persist replay/idle revocation
            raise Problem(401, "invalid_refresh")
        c.commit()
        return respond_session(h, browser, tokens, get_user(c, tokens.pop("user_id")))
    u = authenticate(h, c)
    uid, owner = u["id"], u["storage_key"]
    if post and path == "/auth/logout":
        sessions.revoke_session(c, u["session_id"], uid)
        c.commit()
        return respond_session(h, browser, {}, None)
    if get and path == "/me":
        return h.reply(200, dict(user=u, version=VERSION, mail=bool(os.getenv("CHELSY_MAIL_FROM"))))
    if post and path == "/me/password":
        d = body(h)
        accounts.change_password(c, uid, field(d, "current_password"), field(d, "new_password"))
        c.commit()
        return respond_session(h, browser, {}, None)
    if u["must_change"] and path != "/me/sessions":
        raise Problem(403, "password_change_required", "Смените временный пароль в кабинете.")
    if path.startswith("/admin/"):
        if not u["is_admin"] or (
            os.getenv("CHELSY_REMOTE_ADMIN") != "1"
            and (
                h.client_address[0] not in ("127.0.0.1", "::1")
                or browser
                or h.headers.get("X-Forwarded-For")
                or h.headers.get("X-Forwarded-Proto")
            )
        ):
            raise Problem(403, "forbidden")
        return admin(h, c, m, path, uid)
    if post and path == "/me":
        d = body(h)
        if not d or set(d) - {"display_name", "timezone", "locale", "memory_enabled"}:
            raise Problem(400, "invalid_profile")
        if "memory_enabled" in d and type(d["memory_enabled"]) is not bool:
            raise Problem(400, "invalid_profile")
        for k in d.keys() - {"memory_enabled"}:
            field(d, k, 80 if k == "display_name" else 64)
        if d.get("locale", "ru") not in ("ru", "en"):
            raise Problem(400, "invalid_locale")
        updated = accounts.update_profile(c, uid, **d)
        c.commit()
        return h.reply(200, {"user": updated})
    if path == "/me/avatar":
        if get:
            (blob,) = c.execute("SELECT avatar FROM auth_users WHERE id=?", (uid,)).fetchone()
            return h.reply(200, {"image": vault.read(owner, "avatar", blob) if blob else None})
        if post or delete:
            image = None
            if post:
                from PIL import Image

                raw = base64.b64decode(field(body(h, 1500000), "image", 1400000), validate=True)
                try:
                    with Image.open(io.BytesIO(raw), formats=["PNG", "JPEG", "WEBP"]) as img:
                        if img.width * img.height > 4000000 or getattr(img, "is_animated", False):
                            raise ValueError()
                        img.thumbnail((256, 256))
                        clean = Image.new("RGB", img.size)
                        clean.paste(img.convert("RGB"))
                        buf = io.BytesIO()
                        clean.save(buf, "PNG")
                        image = vault.seal(owner, "avatar", base64.b64encode(buf.getvalue()).decode())
                except (OSError, Image.DecompressionBombError):
                    raise Problem(400, "invalid_image")
            c.execute("UPDATE auth_users SET avatar=? WHERE id=?", (image, uid))
            c.commit()
            return h.reply(200, {"ok": True})
    if post and path == "/me/email":
        return email_change(h, c, uid)
    if path == "/me/sessions":
        if get:
            return h.reply(200, {"sessions": sessions.list_sessions(c, uid)})
        if delete:
            n = sessions.revoke_all_sessions(c, uid, except_id=u["session_id"])
            c.commit()
            return h.reply(200, {"revoked": n})
    if delete and re.fullmatch(r"/me/sessions/[\w-]{20,40}", path):
        ok = sessions.revoke_session(c, path.split("/")[-1], uid)
        c.commit()
        return h.reply(200 if ok else 404, {"revoked": ok})
    if get and path == "/cabinet/overview":
        (tasks,) = c.execute(
            "SELECT COUNT(*) FROM mind_tasks WHERE user_id=? AND status IN ('queued','running')", (uid,)
        ).fetchone()
        n, size = c.execute(
            "SELECT COUNT(*),coalesce(sum(size_bytes),0) FROM mind_artifacts WHERE user_id=?", (uid,)
        ).fetchone()
        return h.reply(
            200,
            dict(
                host=dict(
                    version=VERSION,
                    ollama=ollama_client.available(),
                    model=ollama_client.resolve_model() if ollama_client.available() else None,
                ),
                tasks_active=tasks,
                files_count=n,
                files_bytes=size,
                quota_mb_used=round(size / 1048576, 3),
                quota_mb_limit=u["quota_mb_limit"],
            ),
        )
    if get and path in ("/history", "/export"):
        rows = core.list_conversations(
            owner, h.query().get("q", ""), False, *page(h, 500 if path == "/export" else 60)
        )
        result = dict(conversations=rows)
        if path == "/export":
            result.update(profile=u, memory=core.personal_facts(owner))
            remaining = EXPORT_LIMIT - len(json.dumps(result).encode())
            for r in rows:
                messages = core.conversation_messages(owner, r["id"])
                remaining -= len(json.dumps(messages).encode()) + 16
                if remaining < 0:
                    raise Problem(413, "export_too_large", "Уменьшите limit и выгрузите данные по частям.")
                r["messages"] = messages
        return h.reply(200, result)
    match = re.fullmatch("/history/" + ID, path)
    if match:
        cid = match[1]
        if not core.owns_conversation(owner, cid):
            raise Problem(404, "not_found")
        if get:
            return h.reply(200, {"messages": core.conversation_messages(owner, cid, *page(h, 400))})
        if delete:
            core.delete_conversation(owner, cid)
            return h.reply(200, {"deleted": True})
        if post:
            core.set_favorite(owner, cid, body(h).get("favorite") is True)
            return h.reply(200, {"ok": True})
    if path == "/memory":
        if post:
            d = body(h)
            if d.get("delete") is True:
                core.delete_personal_fact(owner, field(d, "key"))
            else:
                core.store_personal_fact(owner, field(d, "key"), field(d, "value", 2000))
        if post or get:
            return h.reply(200, {"memory": core.personal_facts(owner)})
    if post and path == "/me/deletion":
        if u["is_admin"] or body(h).get("confirm") is not True:
            raise Problem(403, "confirmation_required")
        c.execute("UPDATE auth_users SET deletion_requested=? WHERE id=?", (_now(), uid))
        c.commit()
        return h.reply(202, {"requested": True})
    if path.startswith(("/tasks", "/artifacts", "/mind/")):
        from mind.jobs import handle

        return handle(h, c, m, path, u)
    raise Problem(404, "not_found")


def email_change(h, c, uid):
    sender = os.getenv("CHELSY_MAIL_FROM")
    if not sender:
        raise Problem(403, "mail_disabled", "Собственная почта не настроена.")
    d = body(h)
    new = field(d, "new_email", 254).strip().lower()
    password = field(d, "password")
    (old,) = c.execute("SELECT password_hash FROM auth_users WHERE id=?", (uid,)).fetchone()
    if not verify_password(old, password) or not accounts.EMAIL_RE.fullmatch(new):
        raise Problem(400, "invalid_request")
    if not d.get("code"):
        code = secrets.token_hex(12)
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = sender, new, "Chelsy · подтверждение нового адреса"
        msg.set_content("Код для смены адреса действует 10 минут. " + code)
        try:
            with smtplib.SMTP("127.0.0.1", timeout=6) as smtp:
                smtp.send_message(msg)
        except OSError:
            raise Problem(503, "mail_unavailable")
        c.execute(
            "INSERT OR REPLACE INTO email_challenges VALUES(?,?,?,?)",
            (uid, new, hashlib.sha256(code.encode()).hexdigest(), time.time() + 600),
        )
        c.commit()
        return h.reply(202, {"pending": True})
    c.execute("BEGIN IMMEDIATE")
    row = c.execute(
        "SELECT digest FROM email_challenges WHERE user_id=? AND address=? AND expires>?",
        (uid, new, time.time()),
    ).fetchone()
    if not row or not hmac.compare_digest(row[0], hashlib.sha256(field(d, "code").encode()).hexdigest()):
        raise Problem(400, "invalid_code")
    accounts.change_email(c, uid, password, new)
    c.execute("UPDATE auth_users SET email_verified=1 WHERE id=?", (uid,))
    c.execute("DELETE FROM email_challenges WHERE user_id=?", (uid,))
    sessions.revoke_all_sessions(c, uid)
    c.commit()
    respond_session(h, True, {}, None)


def admin(h, c, m, path, actor):
    import psutil
    from mind import jobs
    import shutil

    def audit(action, obj="", reason="read"):
        c.execute(
            "INSERT INTO auth_audit VALUES(?,?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), _now(), actor, action, "management", obj, "ok", reason),
        )
        c.commit()

    if m == "GET":
        if path == "/admin/users":
            users = accounts.list_users_admin(c)
            for u in users:
                u.pop("display_name", None)
                u["deletion_requested"] = c.execute(
                    "SELECT deletion_requested FROM auth_users WHERE id=?", (u["id"],)
                ).fetchone()[0]
            audit("users.list")
            return h.reply(200, {"users": users})
        if path == "/admin/errors":
            rows = c.execute(
                "SELECT at,code,module,request_id,category,message FROM host_error_log ORDER BY id DESC LIMIT 100"
            )
            errors = [
                dict(zip(("at", "code", "module", "request_id", "category", "message"), r)) for r in rows
            ]
            audit("errors.list")
            return h.reply(200, {"errors": errors})
        if path == "/admin/status":
            cutoff = datetime.fromtimestamp(time.time() - 60, timezone.utc).isoformat()
            active = [
                dict(id=r[0], devices=r[1], last_seen=r[2])
                for r in c.execute(
                    "SELECT user_id,count(*),max(last_seen) FROM auth_sessions WHERE revoked=0 AND access_expires>? AND last_seen>? GROUP BY user_id",
                    (time.time(), cutoff),
                )
            ]
            pending = [
                dict(id=r[0], status=r[1], progress=r[2])
                for r in c.execute(
                    "SELECT id,status,progress FROM mind_tasks WHERE status IN ('queued','running')"
                )
            ]
            audit("status.view")
            return h.reply(
                200,
                dict(
                    active_users=len(active),
                    active_sessions=sum(i["devices"] for i in active),
                    heartbeat_sec=60,
                    online=active,
                    queue_len=len(pending),
                    tasks=pending,
                    queue_limit=20,
                    maintenance=jobs.paused.is_set(),
                    cpu_percent=psutil.cpu_percent(interval=0.1),
                    ram_percent=psutil.virtual_memory().percent,
                    disk_free=shutil.disk_usage(core.DATA).free,
                    version=VERSION,
                    ollama=ollama_client.available(),
                    models=ollama_client.list_models(),
                ),
            )
    if m != "POST":
        raise Problem(404, "not_found")
    d = body(h)
    reason = field(d, "reason", 200, True) or "admin-panel"
    c.execute("BEGIN IMMEDIATE")
    if not accounts.is_admin(c, actor):
        raise Problem(403, "forbidden")
    if path == "/admin/users":
        u = accounts.create_user(c, field(d, "email", 254), field(d, "password"), created_by=actor)
        c.execute("UPDATE auth_users SET must_change=1 WHERE id=?", (u["id"],))
        audit("users.provision", u["id"], reason)
        return h.reply(201, {"user": u})
    if path == "/admin/stop":
        import threading

        audit("server.stop", reason=reason)
        jobs.paused.set()
        h.reply(202, {"stopping": True})
        threading.Thread(target=h.server.shutdown, daemon=True).start()
        return
    if path == "/admin/maintenance" and type(d.get("enabled")) is bool:
        audit("maintenance." + str(d["enabled"]), reason=reason)
        (jobs.paused.set if d["enabled"] else jobs.paused.clear)()
        return h.reply(200, {"ok": True})
    match = re.fullmatch("/admin/tasks/" + ID + "/cancel", path)
    if match:
        jobs.cancel(c, match[1])
        audit("task.cancel", match[1], reason)
        return h.reply(200, {"ok": True})
    match = re.fullmatch("/admin/users/" + ID + "/(status|revoke|quota|replace)", path)
    if not match:
        raise Problem(404, "not_found")
    uid, op = match.groups()
    target = get_user(c, uid)
    if not target:
        raise Problem(404, "not_found")
    if op == "replace":
        incoming = field(d, "incoming")
        new = get_user(c, incoming)
        if (
            not target["is_admin"]
            or not new
            or new["is_admin"]
            or new["must_change"]
            or new["status"] != "active"
        ):
            raise Problem(400, "invalid_pair")
        c.execute("DELETE FROM admin_votes WHERE expires<=?", (time.time(),))
        vote = c.execute(
            "SELECT actor FROM admin_votes WHERE outgoing=? AND incoming=?", (uid, incoming)
        ).fetchone()
        if not vote:
            c.execute("INSERT INTO admin_votes VALUES(?,?,?,?)", (uid, incoming, actor, time.time() + 900))
            audit("replace.propose", uid, reason)
            return h.reply(202, {"pending": True})
        if vote[0] == actor or not accounts.is_admin(c, vote[0]):
            raise Problem(403, "second_admin_required")
        c.execute("UPDATE auth_users SET role='user' WHERE id=?", (uid,))
        c.execute("UPDATE auth_users SET role='admin' WHERE id=?", (incoming,))
        c.execute("DELETE FROM admin_votes")
        sessions.revoke_all_sessions(c, uid)
        sessions.revoke_all_sessions(c, incoming)
    elif target["is_admin"]:
        raise Problem(403, "dual_control_required")
    elif op == "quota":
        quota = d.get("mb")
        if type(quota) is not int or not 1 <= quota <= 102400:
            raise Problem(400, "invalid_quota")
        c.execute("UPDATE auth_users SET quota_mb_limit=? WHERE id=?", (quota, uid))
    else:
        if op == "status":
            accounts.set_user_status(c, actor, uid, field(d, "status"), reason)
        if op == "revoke" or d.get("status") != "active":
            sessions.revoke_all_sessions(c, uid)
    audit("users." + op, uid, reason)
    h.reply(200, {"ok": True})
