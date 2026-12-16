"""Offline 903 rehearsal and authenticated backups. Never replace a live database."""

import argparse
import getpass
import json
import os
import sqlite3
import tempfile
import uuid
from contextlib import closing
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

import migrations
from auth import accounts, vault

HEADER = b"ChelsySQLite-v1\0"
CHUNK = 1024 * 1024


def check(db):
    result = db.execute("PRAGMA integrity_check").fetchall()
    if result != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Database integrity check failed")
    return {
        t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
        for t in ("auth_users", "conversations", "messages", "personal_memory", "mind_artifacts")
        if t in migrations.tables(db)
    }


def copy_db(src, dst):
    if not src.is_file() or dst.exists():
        raise ValueError("Existing input and new output required")
    with closing(sqlite3.connect(src.resolve().as_uri() + "?mode=ro", uri=True)) as original, closing(
        sqlite3.connect(dst)
    ) as copy:
        original.backup(copy)
        copy.execute("PRAGMA journal_mode=DELETE")
        return check(copy)


def derive(secret, salt):
    if len(secret) < 20:
        raise ValueError("Use a separate backup passphrase of at least 20 characters")
    return Scrypt(salt=salt, length=32, n=2**16, r=8, p=1).derive(secret.encode())


def transfer(src, dst, secret, *, restore=False):
    if not src.is_file() or dst.exists():
        raise ValueError("Existing input and new output required")
    with tempfile.TemporaryDirectory(dir=dst.parent) as tmp:
        path = Path(tmp) / "snapshot.db"
        if restore:
            with src.open("rb") as f, path.open("xb") as out:
                if f.read(len(HEADER)) != HEADER:
                    raise ValueError("Unknown format")
                salt, iv = f.read(16), f.read(12)
                start = f.tell()
                n = f.seek(-16, 2) - start
                if n <= 0:
                    raise ValueError("Invalid size")
                dec = Cipher(algorithms.AES(derive(secret, salt)), modes.GCM(iv, f.read(16))).decryptor()
                dec.authenticate_additional_data(HEADER)
                f.seek(start)
                while n:
                    block = f.read(min(n, CHUNK))
                    if not block:
                        raise ValueError("Incomplete backup")
                    out.write(dec.update(block))
                    n -= len(block)
                out.write(dec.finalize())
            with closing(sqlite3.connect(path)) as c:
                stats = check(c)
                if "auth_sessions" in migrations.tables(c):
                    c.execute("UPDATE auth_sessions SET revoked=1")
                    c.commit()
            result = path
        else:
            stats = copy_db(src, path)
            result = Path(tmp) / "backup.aes"
            salt, iv = os.urandom(16), os.urandom(12)
            enc = Cipher(algorithms.AES(derive(secret, salt)), modes.GCM(iv)).encryptor()
            enc.authenticate_additional_data(HEADER)
            with path.open("rb") as f, result.open("xb") as out:
                out.write(HEADER + salt + iv)
                for block in iter(lambda: f.read(CHUNK), b""):
                    out.write(enc.update(block))
                out.write(enc.finalize() + enc.tag)
        os.link(result, dst)
        return stats


def rehearse(src, dst, uid, email, password):
    """Run offline with the verified email holder. Input already includes synced history."""
    uid = str(uuid.UUID(uid))
    old, owner = "sb:" + uid, "u:" + uid
    if dst.exists():
        raise FileExistsError(dst)
    with tempfile.TemporaryDirectory(dir=dst.parent) as tmp:
        copy = Path(tmp) / "rehearsal.db"
        before = copy_db(src, copy)
        migrations.migrate(copy)
        with closing(sqlite3.connect(copy)) as c, c:
            c.execute("BEGIN IMMEDIATE")
            if c.execute(
                "SELECT 1 FROM auth_users WHERE id=? OR email=?", (uid, email.lower())
            ).fetchone():
                raise ValueError("Existing mapping requires manual reconciliation")
            if any(
                c.execute(f"SELECT 1 FROM {table} WHERE username=?", (owner,)).fetchone()
                for table in ("conversations", "messages", "personal_memory")
            ):
                raise ValueError("Existing target data")
            u = accounts.create_user(c, email, password, created_by="verified-offline", legacy_uuid=uid)
            c.execute("INSERT INTO auth_legacy_map VALUES(?,?,?)", (old, u["id"], "offline"))
            ctx = vault.current.set((owner, vault.unlock(c, uid, password)))
            try:
                for cid, title in c.execute(
                    "SELECT id,title FROM conversations WHERE username=?", (old,)
                ).fetchall():
                    c.execute(
                        "UPDATE conversations SET username=?,title=? WHERE id=?",
                        (owner, vault.seal(owner, "title/" + cid, title), cid),
                    )
                for mid, cid, client, role, content, meta in c.execute(
                    "SELECT id,conversation_id,client_id,role,content,meta FROM messages WHERE username=?",
                    (old,),
                ).fetchall():
                    if not c.execute(
                        "SELECT 1 FROM conversations WHERE username=? AND id=?", (owner, cid)
                    ).fetchone():
                        raise ValueError("Conversation owner mismatch")
                    scope = f"{cid}/{client}/{role}"
                    c.execute(
                        "UPDATE messages SET username=?,content=?,meta=? WHERE id=?",
                        (
                            owner,
                            vault.seal(owner, scope, content),
                            vault.seal(owner, "meta/" + scope, meta or "{}"),
                            mid,
                        ),
                    )
                for k, v in c.execute(
                    "SELECT memory_key,value FROM personal_memory WHERE username=?", (old,)
                ).fetchall():
                    idx = vault.index(owner, k)
                    c.execute(
                        "UPDATE personal_memory SET username=?,memory_key=?,value=? WHERE username=? AND memory_key=?",
                        (owner, idx, vault.seal(owner, "fact/" + idx, json.dumps([k, v])), old, k),
                    )
                c.execute("UPDATE user_settings SET username=? WHERE username=?", (owner, old))
                after = check(c)
                if any(before[t] != after[t] for t in before if t != "auth_users"):
                    raise ValueError("Unexpected row count")
            finally:
                vault.current.reset(ctx)
        os.link(copy, dst)
        return dict(before=before, after=after)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["backup", "restore", "rehearse"])
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    secret = getpass.getpass("Секрет резервной копии либо новый пароль при переносе: ")
    if args.action == "rehearse":
        print(
            rehearse(args.source, args.destination, input("UUID: "), input("Проверенный email: "), secret)
        )
    else:
        print(transfer(args.source, args.destination, secret, restore=args.action == "restore"))
