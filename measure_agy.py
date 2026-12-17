"""Read-only aggregate of Antigravity turn completion gaps in Orca."""

from contextlib import closing
import json
import os
import sqlite3
import stat


def reject_constant(_):
    raise ValueError


def targets(path, counts):
    selected, others = set(), set()
    with open(path, "rb", opener=lambda name, flags: os.open(
            name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError
        remaining = info.st_size
        while remaining:
            line = stream.readline(remaining)
            if not line:
                raise OSError
            remaining -= len(line)
            if not line.endswith(b"\n"):
                counts["unfinished"] += 1
                continue
            row = json.loads(line.decode("utf-8"), parse_constant=reject_constant)
            if not isinstance(row, dict):
                raise ValueError
            if "kind" in row or "type" in row:
                counts["unknown_stage"] += 1
                continue
            key = row.get("session_id"), row.get("epoch")
            target = row.get("provider") == "antigravity"
            if not all(isinstance(value, str) and value for value in key):
                counts["invalid_keys"] += int(target)
                continue
            (selected if target else others).add(key)
        if os.fstat(stream.fileno()).st_size < info.st_size:
            raise OSError
    counts["ambiguous"] = len(selected & others)
    return selected - others


VISIBLE = "session_id=? AND epoch=? AND root=1 AND hidden=0"
TURNS = f"""SELECT ordinal, turn_completed_at FROM journal_items
            WHERE {VISIBLE} AND kind='turn' ORDER BY ordinal"""


def fingerprint(db):
    info = db.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def has_wal(db):
    try:
        db.with_name(db.name + "-wal").stat()
    except FileNotFoundError:
        return False
    return True


def measure(home):
    counts = dict(unfinished=0, unknown_stage=0, invalid_keys=0, turns=0, unmatched=0)
    keys = targets(home / ".local/state/cache-keeper/stage1.jsonl", counts)
    counts.update(targets=len(keys), sessions=len({sid for sid, _ in keys}))
    db = home / "Library/Application Support/Orca/agent-session-domain.db"
    before = fingerprint(db)
    counts["wal"] = has_wal(db)
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA temp_store=MEMORY")
        if not keys:
            conn.execute(TURNS + " LIMIT 0", (None, None))
        for key in keys:
            rows = conn.execute(TURNS, key).fetchall()
            counts["turns"] += len(rows)
            if not rows:
                counts["unmatched"] += 1
    counts["wal"] |= has_wal(db)
    if fingerprint(db) != before:
        raise OSError
    return counts
