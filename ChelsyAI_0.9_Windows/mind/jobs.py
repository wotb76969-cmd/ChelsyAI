"""One Host process per database. Admission and publication are SQLite transactions."""

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from urllib.parse import quote

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import core
from api_v3 import Problem, body, field, ID, page
from auth import vault
from auth.accounts import _now
from .artifacts.builder import MIME, safe_filename
from .engine import MindEngine
from .render import render
from .policy import PER_USER_PENDING, QUEUE_LIMIT

pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mind")
paused = threading.Event()
generation = threading.Lock()
admission = threading.Lock()
# Canceled work still waiting for the executor also counts against the bound.
slots = threading.BoundedSemaphore(QUEUE_LIMIT)


def recover():
    with core.db() as c:
        c.execute(
            """UPDATE mind_tasks SET status='failed',error='interrupted',updated=?
            WHERE status IN ('queued','running')""",
            (_now(),),
        )


def shutdown():
    paused.set()
    with core.db() as c:
        c.execute(
            """UPDATE mind_tasks SET cancel_requested=1,status='cancelled',updated=?
            WHERE status IN ('queued','running')""",
            (_now(),),
        )
    pool.shutdown(wait=True, cancel_futures=True)


def cancel(c, tid, uid=None):
    if not c.execute(
        """UPDATE mind_tasks SET cancel_requested=1,status='cancelled',updated=?
          WHERE id=? AND (? IS NULL OR user_id=?) AND status IN ('queued','running')""",
        (_now(), tid, uid, uid),
    ).rowcount:
        raise Problem(404, "no_active_task")


def admit(c, u, text, idem):
    uid, owner = u["id"], u["storage_key"]
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", idem):
        raise Problem(400, "invalid_key")
    with admission:
        c.execute("BEGIN IMMEDIATE")
        old = c.execute(
            "SELECT id,params_json FROM mind_tasks WHERE user_id=? AND idempotency_key=?", (uid, idem)
        ).fetchone()
        if old:
            c.commit()
            if vault.read(owner, "request/" + old[0], old[1]) != text:
                raise Problem(409, "key_conflict")
            return old[0]
        if paused.is_set():
            raise Problem(503, "maintenance")
        total, own = c.execute(
            "SELECT count(*),sum(user_id=?) FROM mind_tasks WHERE status IN ('queued','running')", (uid,)
        ).fetchone()
        if total >= QUEUE_LIMIT or (own or 0) >= PER_USER_PENDING:
            raise Problem(429, "busy", "Очередь заполнена. Повторите позднее.")
        tid = str(uuid.uuid4())
        c.execute(
            """INSERT INTO mind_tasks(id,user_id,kind,status,created,updated,params_json,idempotency_key)
            VALUES(?,?,'mind','queued',?,?,?,?)""",
            (tid, uid, _now(), _now(), vault.seal(owner, "request/" + tid, text), idem),
        )
        if not slots.acquire(False):
            raise Problem(429, "busy")
        try:
            c.commit()
            future = pool.submit(run, tid, uid, u["session_id"], vault.key_for(owner))
            future.add_done_callback(lambda _: slots.release())
        except Exception:
            slots.release()
            raise
        return tid


def eligible(c, tid, uid, sid):
    return c.execute(
        """SELECT 1 FROM mind_tasks t JOIN auth_users u ON u.id=t.user_id
        JOIN auth_sessions s ON s.user_id=u.id WHERE t.id=? AND t.user_id=? AND s.id=?
        AND t.status IN ('queued','running') AND t.cancel_requested=0 AND u.status='active'
        AND s.revoked=0 AND s.refresh_expires>?""",
        (tid, uid, sid, time.time()),
    ).fetchone()


def run(tid, uid, sid, key):
    owner = "u:" + uid
    context = vault.current.set((owner, key))
    try:
        with generation:
            with core.db() as c:
                if not eligible(c, tid, uid, sid):
                    raise PermissionError()
                c.execute(
                    "UPDATE mind_tasks SET status='running',progress=.1,updated=? WHERE id=? AND status='queued'",
                    (_now(), tid),
                )
                (params,) = c.execute("SELECT params_json FROM mind_tasks WHERE id=?", (tid,)).fetchone()
                (enabled,) = c.execute("SELECT memory_enabled FROM auth_users WHERE id=?", (uid,)).fetchone()
            text = vault.read(owner, "request/" + tid, params)
            result = MindEngine().handle(text, core.personal_facts(owner) if enabled else None)
            with core.db() as c:
                if not eligible(c, tid, uid, sid):
                    raise PermissionError()
                c.execute("UPDATE mind_tasks SET progress=.7,updated=? WHERE id=?", (_now(), tid))
            raw = render(result.spec) if result.spec else None
            with core.db() as c:
                c.execute("BEGIN IMMEDIATE")
                if not eligible(c, tid, uid, sid):
                    raise PermissionError()
                output = dict(
                    route=result.route, stages=result.stages, answer=result.answer, artifact_id=None
                )
                if result.spec:
                    aid = publish(c, uid, tid, key, result.spec, raw)
                    output.update(
                        artifact_id=aid,
                        answer="Документ готов" if result.spec.language == "ru" else "Document ready",
                    )
                c.execute(
                    """UPDATE mind_tasks SET status='done',progress=1,result_json=?,updated=? WHERE id=?""",
                    (
                        vault.seal(owner, "result/" + tid, json.dumps(output, ensure_ascii=False)),
                        _now(),
                        tid,
                    ),
                )
    except Exception as exc:
        code = (
            "quota"
            if isinstance(exc, OverflowError)
            else (
                "storage"
                if isinstance(exc, (sqlite3.Error, OSError))
                else (
                    "invalid_output"
                    if isinstance(exc, ValueError)
                    else "session_closed" if isinstance(exc, PermissionError) else "generation_failed"
                )
            )
        )
        with core.db() as c:
            c.execute(
                """UPDATE mind_tasks SET status='failed',error=?,updated=? WHERE id=? AND status IN ('queued','running')""",
                (code, _now(), tid),
            )
            c.execute(
                "INSERT INTO host_error_log(at,code,module,request_id,category,message) VALUES (?,?,?,?,?,?)",
                (_now(), code, "mind", tid, type(exc).__name__, "Задача прервана"),
            )
    finally:
        vault.current.reset(context)


def publish(c, uid, tid, key, spec, raw):
    owner = "u:" + uid
    (size,) = c.execute(
        "SELECT coalesce(sum(size_bytes),0) FROM mind_artifacts WHERE user_id=?", (uid,)
    ).fetchone()
    (quota,) = c.execute("SELECT quota_mb_limit FROM auth_users WHERE id=?", (uid,)).fetchone()
    if not raw or len(raw) > 25 * 1024**2 or size + len(raw) > quota * 1024**2:
        raise OverflowError()
    aid = str(uuid.uuid4())
    fmt = spec.format
    nonce = os.urandom(12)
    payload = nonce + AESGCM(key).encrypt(nonce, raw, (uid + "/" + aid + "/" + fmt).encode())
    preview = vault.seal(owner, "preview/" + aid, json.dumps(asdict(spec), ensure_ascii=False))
    title = vault.seal(owner, "title/" + aid, spec.title)
    c.execute(
        """INSERT INTO mind_artifacts(id,user_id,task_id,format,mime,title,filename,size_bytes,sha256,
              status,created,updated,storage_path,meta_json,payload) VALUES(?,?,?,?,?,?,?,?,?,'ready',?,?,'',?,?)""",
        (
            aid,
            uid,
            tid,
            fmt,
            MIME[fmt],
            title,
            aid + "." + fmt,
            len(raw),
            hashlib.sha256(raw).hexdigest(),
            _now(),
            _now(),
            preview,
            payload,
        ),
    )
    c.execute("UPDATE auth_users SET quota_mb_used=? WHERE id=?", ((size + len(raw)) / 1048576, uid))
    return aid


def tasks(c, uid, tid=None, limit=50, offset=0):
    rows = c.execute(
        """SELECT id,status,progress,error,created,updated,result_json FROM mind_tasks
           WHERE user_id=? AND (? IS NULL OR id=?) ORDER BY created DESC,id DESC LIMIT ? OFFSET ?""",
        (uid, tid, tid, limit, offset),
    )
    result = []
    for i, status, progress, error, created, updated, value in rows:
        item = dict(
            task_id=i, status=status, progress=progress, error=error, created=created, updated=updated
        )
        if status == "done" and value.startswith(vault.PREFIX):
            item.update(json.loads(vault.read("u:" + uid, "result/" + i, value)))
        result.append(item)
    if tid and not result:
        raise Problem(404, "not_found")
    return result


def files(c, uid, aid=None, limit=100, offset=0):
    rows = c.execute(
        """SELECT id,task_id,format,title,size_bytes,sha256,version,created,status FROM mind_artifacts
         WHERE user_id=? AND (? IS NULL OR id=?) ORDER BY created DESC,id DESC LIMIT ? OFFSET ?""",
        (uid, aid, aid, limit, offset),
    )
    out = []
    for i, tid, fmt, title, size, sha, version, created, status in rows:
        title = vault.read("u:" + uid, "title/" + i, title)
        out.append(
            dict(
                id=i,
                task_id=tid,
                format=fmt,
                title=title,
                size_bytes=size,
                sha256=sha,
                version=version,
                filename=safe_filename(title, fmt),
                mime=MIME[fmt],
                created=created,
                status=status,
            )
        )
    if aid and not out:
        raise Problem(404, "not_found")
    return out


def download(c, uid, item):
    aid, fmt = item["id"], item["format"]
    row = c.execute(
        "SELECT payload,storage_path FROM mind_artifacts WHERE id=? AND user_id=? AND status='ready'",
        (aid, uid),
    ).fetchone()
    if not row:
        raise Problem(404, "not_found")
    payload, path = row
    if payload is not None:
        raw = AESGCM(vault.key_for("u:" + uid)).decrypt(
            payload[:12], payload[12:], (uid + "/" + aid + "/" + fmt).encode()
        )
    else:
        p = Path(path).resolve()
        root = (Path(core.DATA) / "artifacts" / uid).resolve()
        if not p.is_relative_to(root) or not p.is_file() or p.stat().st_size > 25 * 1024**2:
            raise Problem(410, "missing_file")
        raw = p.read_bytes()
    if len(raw) != item["size_bytes"] or hashlib.sha256(raw).hexdigest() != item["sha256"]:
        raise Problem(409, "integrity_failed")
    return raw


def handle(h, c, m, path, u):
    uid = u["id"]
    match = re.fullmatch("/tasks/" + ID + "(?:/(retry))?", path)
    if path == "/tasks" and m == "GET":
        return h.reply(200, {"tasks": tasks(c, uid, None, *page(h, 50))})
    if path in ("/tasks", "/mind/run") and m == "POST" or match and match[2] and m == "POST":
        d = body(h)
        if match:
            old = c.execute(
                "SELECT params_json FROM mind_tasks WHERE id=? AND user_id=?", (match[1], uid)
            ).fetchone()
            if not old or not old[0].startswith(vault.PREFIX):
                raise Problem(404, "not_found")
            text = vault.read("u:" + uid, "request/" + match[1], old[0])
        else:
            text = field(d, "message" if "message" in d else "text", 8000)
        idem = h.headers.get("Idempotency-Key") or field(d, "idempotency_key", 128, True) or str(uuid.uuid4())
        tid = admit(c, u, text, idem)
        row = tasks(c, uid, tid)[0]
        return h.reply(202 if row["status"] in ("queued", "running") else 200, row)
    if match and not match[2]:
        if m == "DELETE":
            cancel(c, match[1], uid)
            c.commit()
        if m in ("DELETE", "GET"):
            return h.reply(200, tasks(c, uid, match[1])[0])
    if path == "/artifacts" and m == "GET":
        return h.reply(200, {"artifacts": files(c, uid, None, *page(h, 100))})
    match = re.fullmatch("/artifacts/" + ID + "(?:/(download|preview))?", path)
    if match:
        aid, action = match.groups()
        item = files(c, uid, aid)[0]
        if m == "DELETE" and not action:
            c.execute("DELETE FROM mind_artifacts WHERE id=? AND user_id=?", (aid, uid))
            c.execute(
                "UPDATE auth_users SET quota_mb_used=(SELECT coalesce(sum(size_bytes),0)/1048576.0 FROM mind_artifacts WHERE user_id=?) WHERE id=?",
                (uid, uid),
            )
            c.execute(
                "UPDATE mind_tasks SET result_json='{}',status='deleted' WHERE id=? AND user_id=?",
                (item["task_id"], uid),
            )
            c.commit()
            return h.reply(200, {"deleted": True})
        if m == "GET" and action == "download":
            raw = download(c, uid, item)
            h.send_response(200)
            h.send_header("Content-Type", item["mime"])
            h.send_header(
                "Content-Disposition", "attachment; filename*=UTF-8''" + quote(item["filename"], safe="")
            )
            h.send_header("Content-Length", str(len(raw)))
            h.send_header("X-Content-Type-Options", "nosniff")
            h.send_header("Cache-Control", "no-store")
            h.end_headers()
            return h.wfile.write(raw)
        if m == "GET" and action == "preview":
            (meta,) = c.execute(
                "SELECT meta_json FROM mind_artifacts WHERE id=? AND user_id=?", (aid, uid)
            ).fetchone()
            if not meta.startswith(vault.PREFIX):
                raise Problem(404, "no_preview")
            return h.reply(200, json.loads(vault.read("u:" + uid, "preview/" + aid, meta)))
        if m == "GET":
            return h.reply(200, {"artifact": item})
    raise Problem(404, "not_found")
