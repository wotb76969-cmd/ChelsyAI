"""Per-request keys, never serialized into public user records."""

import hashlib
import hmac
import json
from contextvars import ContextVar
from .crypto_keys import encrypt_bytes, decrypt_bytes, unwrap_user_key

current = ContextVar("vault", default=None)
PREFIX = "enc:1:"


def unlock(conn, uid, password):
    (wrapped,) = conn.execute("SELECT key_wrap_json FROM auth_users WHERE id=?", (uid,)).fetchone()
    return unwrap_user_key(json.loads(wrapped), password)


def envelope(token, sid, key=None, blob=None):
    # Domain separate from the SHA-256 token verifier stored alongside it.
    kek = hashlib.sha256(b"chelsy-session-v1\0" + token.encode()).digest()
    if blob is not None:
        return decrypt_bytes(kek, json.loads(blob), sid.encode())
    return json.dumps(encrypt_bytes(kek, key, sid.encode()))


def bind(conn, token, session):
    sid, uid = session["session_id"], session["user_id"]
    (blob,) = conn.execute(
        "SELECT access_wrap FROM auth_sessions WHERE id=? AND user_id=?", (sid, uid)
    ).fetchone()
    if not blob:
        raise PermissionError("Login required")
    current.set(("u:" + uid, envelope(token, sid, blob=blob)))


def key_for(owner):
    pair = current.get()
    if not pair or pair[0] != owner:
        raise PermissionError("Missing vault")
    return pair[1]


def seal(owner, scope, text):
    if not owner.startswith("u:"):
        return text
    return PREFIX + json.dumps(
        encrypt_bytes(key_for(owner), text.encode(), (owner + "/" + scope).encode())
    )


def read(owner, scope, text):
    if not owner.startswith("u:") or not text.startswith(PREFIX):
        return text  # readable legacy rows
    return decrypt_bytes(
        key_for(owner), json.loads(text[len(PREFIX) :]), (owner + "/" + scope).encode()
    ).decode()


def index(owner, name):
    return hmac.digest(key_for(owner), b"memory:" + name.encode(), "sha256").hex()
