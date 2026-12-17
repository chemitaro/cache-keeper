"""Read-only aggregate of Antigravity turn completion gaps in Orca."""

from bisect import bisect_right
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys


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
OTHER_ITEMS = f"""
    SELECT count(*), count(CASE WHEN kind IN (
        'message', 'tool-call', 'bot-item-note', 'status', 'diff', 'agent-start',
        'automation-saved', 'approval', 'question') THEN 1 END)
    FROM journal_items WHERE {VISIBLE} AND kind IS NOT 'turn'"""
MINUTES = (0, 1, 5, 10, 15, 30, 45, 53, 59, 60, 90, 120, 360, 720, 1440)
EDGES = tuple(m * 60000 for m in MINUTES)


def gaps(rows, counts):
    for i, (ordinal, _) in enumerate(rows):
        if not isinstance(ordinal, int) or (i and ordinal == rows[i - 1][0]):
            counts["invalid_order"] += 1
            return
    previous = None
    for _, time in rows:
        if isinstance(time, float) and time.is_integer():
            time = int(time)
        if not isinstance(time, int) or not 0 < time < 2**53:
            counts["invalid_time"] += 1
            previous = None
            continue
        if previous is not None:
            if time > previous:
                yield time - previous
            else:
                counts["non_increasing"] += 1
        previous = time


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
    counts.update(known_items=0, unknown_items=0, invalid_order=0, invalid_time=0,
                  non_increasing=0, pairs=0)
    bands = [dict(minutes=m, pairs=0) for m in MINUTES]
    sessions = [set() for _ in MINUTES]
    keys = targets(home / ".local/state/cache-keeper/stage1.jsonl", counts)
    counts.update(targets=len(keys), sessions=len({sid for sid, _ in keys}))
    db = home / "Library/Application Support/Orca/agent-session-domain.db"
    before = fingerprint(db)
    counts["wal"] = has_wal(db)
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        # Only numeric values are usable. Even malformed TEXT counts as invalid.
        conn.text_factory = bytes
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA temp_store=MEMORY")
        if not keys:
            conn.execute(TURNS + " LIMIT 0", (None, None))
        for key in keys:
            total, known = conn.execute(OTHER_ITEMS, key).fetchone()
            counts["known_items"] += known
            counts["unknown_items"] += total - known
            rows = conn.execute(TURNS, key).fetchall()
            counts["turns"] += len(rows)
            if not rows:
                counts["unmatched"] += 1
            for gap in gaps(rows, counts):
                index = bisect_right(EDGES, gap) - 1
                bands[index]["pairs"] += 1
                sessions[index].add(key[0])
    counts["wal"] |= has_wal(db)
    if fingerprint(db) != before:
        raise OSError
    for band, ids in reversed(list(zip(bands, sessions))):
        counts["pairs"] += band["pairs"]
        band.update(sessions=len(ids), at_least=counts["pairs"])
    counts["bands"] = bands
    return counts


def main():
    if len(sys.argv) != 1:
        print("usage: python3 -B measure_agy.py", file=sys.stderr)
        return 2
    try:
        result = measure(Path.home())
    except (OSError, ValueError, sqlite3.Error, OverflowError, RuntimeError):
        print("measure_agy: input unavailable", file=sys.stderr)
        return 1
    result.update(clock="turn_completed_at", usage_status="unavailable", send_enabled=False,
                  api_gap=None, input_tokens=None, cached_tokens=None, lifetime=None,
                  wake_cost=None, reread_cost=None, savings=None, benefit=None,
                  recommended_window=None)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
