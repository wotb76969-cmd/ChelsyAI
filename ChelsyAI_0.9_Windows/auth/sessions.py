"""Opaque access/refresh sessions stored on Host (SEC-02)."""

from __future__ import annotations

import os
import hashlib
from .vault import envelope
import json
import sqlite3
import time
from datetime import datetime, timezone

from .passwords import new_token

ACCESS_TTL_SEC = int(os.getenv("CHELSY_ACCESS_SEC", "600"))  # 10 minutes
REFRESH_TTL_SEC = min(2592000, int(os.getenv("CHELSY_REFRESH_SEC", "2592000")))  # 30 days
ADMIN_IDLE_TTL_SEC = int(os.getenv("CHELSY_ADMIN_IDLE_SEC", "900"))  # 15 minutes idle for admin sessions


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(
    conn: sqlite3.Connection,
    user_id: str,
    *,
    is_admin: bool = False,
    device_label: str = "",
    user_agent: str = "",
    source_ip: str = "",
    key=None,
) -> dict:
    access = new_token(24)
    refresh = new_token(32)
    now = time.time()
    access_exp = now + ACCESS_TTL_SEC
    refresh_exp = now + REFRESH_TTL_SEC
    sid = new_token(16)
    conn.execute(
        """INSERT INTO auth_sessions(
            id, user_id, access_hash, refresh_hash, access_expires, refresh_expires,
            created, last_seen, device_label, user_agent, source_ip, is_admin, revoked
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0)""",
        (
            sid,
            user_id,
            _hash(access),
            _hash(refresh),
            access_exp,
            refresh_exp,
            _now(),
            _now(),
            device_label[:120],
            user_agent[:240],
            source_ip[:64],
            1 if is_admin else 0,
        ),
    )
    if key is not None:
        _store_wraps(conn, sid, access, refresh, key)
    return {
        "session_id": sid,
        "access_token": access,
        "refresh_token": refresh,
        "access_expires_in": ACCESS_TTL_SEC,
        "refresh_expires_in": REFRESH_TTL_SEC,
        "token_type": "Bearer",
    }


def resolve_access_token(conn: sqlite3.Connection, token: str) -> dict | None:
    if not token or len(token) < 20 or len(token) > 200:
        return None
    row = conn.execute(
        """SELECT id, user_id, access_expires, last_seen, is_admin, revoked
           FROM auth_sessions WHERE access_hash=?""",
        (_hash(token),),
    ).fetchone()
    if not row:
        return None
    sid, user_id, access_exp, last_seen, is_admin, revoked = row
    if revoked:
        return None
    now = time.time()
    if now > float(access_exp):
        return None
    if is_admin:
        # idle timeout for admin sessions
        try:
            last = datetime.fromisoformat(last_seen).timestamp()
        except ValueError:
            last = 0
        if now - last > ADMIN_IDLE_TTL_SEC:
            conn.execute("UPDATE auth_sessions SET revoked=1 WHERE id=?", (sid,))
            return None
    if not conn.execute(
        "UPDATE auth_sessions SET last_seen=? WHERE id=? AND revoked=0 AND access_hash=?",
        (_now(), sid, _hash(token)),
    ).rowcount:
        return None
    return {"session_id": sid, "user_id": user_id, "is_admin": bool(is_admin)}


def _store_wraps(conn, sid, access, refresh, key):
    conn.execute(
        "UPDATE auth_sessions SET access_wrap=?, refresh_wrap=? WHERE id=?",
        (envelope(access, sid, key), envelope(refresh, sid, key), sid),
    )


def refresh_session(conn: sqlite3.Connection, refresh_token: str) -> dict:
    if not isinstance(refresh_token, str) or not 20 <= len(refresh_token) <= 200:
        raise ValueError("invalid_refresh")
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    h, now = _hash(refresh_token), time.time()
    conn.execute("DELETE FROM spent_refresh WHERE expires<=?", (now,))
    previous = conn.execute("SELECT session_id FROM spent_refresh WHERE hash=?", (h,)).fetchone()
    if previous:
        conn.execute("UPDATE auth_sessions SET revoked=1 WHERE id=?", previous)
        raise ValueError("refresh_reuse")
    row = conn.execute(
        """SELECT s.id,s.user_id,s.refresh_expires,s.last_seen,s.is_admin,s.refresh_wrap
        FROM auth_sessions s JOIN auth_users u ON u.id=s.user_id
        WHERE refresh_hash=? AND revoked=0 AND refresh_expires>? AND u.status='active'""",
        (h, now),
    ).fetchone()
    if not row:
        raise ValueError("invalid_refresh")
    sid, uid, exp, last, admin, blob = row
    if admin and now - datetime.fromisoformat(last).timestamp() > ADMIN_IDLE_TTL_SEC:
        revoke_session(conn, sid, uid)
        raise ValueError("invalid_refresh")
    access, refresh = new_token(24), new_token(32)
    if blob:
        key = envelope(refresh_token, sid, blob=blob)
        _store_wraps(conn, sid, access, refresh, key)
    conn.execute("INSERT INTO spent_refresh VALUES(?,?,?)", (h, sid, exp))
    lifetime = min(ACCESS_TTL_SEC, int(exp - now))
    conn.execute(
        """UPDATE auth_sessions SET access_hash=?, refresh_hash=?, access_expires=?,
                    last_seen=? WHERE id=?""",
        (_hash(access), _hash(refresh), now + lifetime, _now(), sid),
    )
    return dict(
        session_id=sid,
        user_id=uid,
        access_token=access,
        refresh_token=refresh,
        access_expires_in=lifetime,
        refresh_expires_in=int(exp - now),
        token_type="Bearer",
        is_admin=bool(admin),
    )


def revoke_session(conn: sqlite3.Connection, session_id: str, user_id: str) -> bool:
    cur = conn.execute(
        "UPDATE auth_sessions SET revoked=1 WHERE id=? AND user_id=?",
        (session_id, user_id),
    )
    return cur.rowcount > 0


def revoke_all_sessions(conn: sqlite3.Connection, user_id: str, *, except_id: str | None = None) -> int:
    if except_id:
        cur = conn.execute(
            "UPDATE auth_sessions SET revoked=1 WHERE user_id=? AND id!=?",
            (user_id, except_id),
        )
    else:
        cur = conn.execute("UPDATE auth_sessions SET revoked=1 WHERE user_id=?", (user_id,))
    return cur.rowcount


def list_sessions(conn: sqlite3.Connection, user_id: str) -> list[dict]:
    rows = conn.execute(
        """SELECT id, created, last_seen, device_label, user_agent, source_ip, revoked, is_admin
           FROM auth_sessions WHERE user_id=? ORDER BY last_seen DESC LIMIT 50""",
        (user_id,),
    ).fetchall()
    return [
        {
            "id": r[0],
            "created": r[1],
            "last_seen": r[2],
            "device_label": r[3],
            "user_agent": r[4],
            "source_ip": r[5],
            "revoked": bool(r[6]),
            "is_admin": bool(r[7]),
        }
        for r in rows
    ]


def purge_expired(conn: sqlite3.Connection) -> int:
    now = time.time()
    cur = conn.execute(
        "DELETE FROM auth_sessions WHERE (revoked=1 AND refresh_expires < ?) OR refresh_expires < ?",
        (now - 7 * 86400, now - 7 * 86400),
    )
    return cur.rowcount
