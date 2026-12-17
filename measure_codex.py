"""Read-only aggregate of local Codex usage notifications."""

from collections import defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import stat


UUID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
ROLLOUT = re.compile(r"rollout-[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}-[0-9]{2}-[0-9]{2}-("
                     + UUID + r")\.jsonl")


def lines(path, counts):
    with open(path, "rb", opener=lambda name, flags: os.open(
            name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError
        remaining = info.st_size
        while remaining:
            line = source.readline(remaining)
            if not line:
                raise OSError
            remaining -= len(line)
            if line.endswith(b"\n"):
                yield line
            else:
                counts["unfinished"] += 1


def targets(path, counts):
    selected, others = set(), set()
    for line in lines(path, counts):
        row = json.loads(line)
        session, epoch = row.get("session_id"), row.get("epoch")
        if row.get("provider") == "codex":
            if not isinstance(session, str) or not session:
                raise ValueError
            if not isinstance(epoch, str) or not epoch:
                counts["unknown_epoch"] += 1
                continue
            selected.add((session, epoch))
        elif isinstance(session, str) and isinstance(epoch, str):
            others.add((session, epoch))
    counts["ambiguous_pairs"] = len(selected & others)
    selected -= others
    counts["targets"] = len(selected)
    return selected


def fingerprint(db):
    info = db.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def ownership(db, counts):
    before = fingerprint(db)
    try:
        db.with_name(db.name + "-wal").stat()
        counts["wal"] = True
    except FileNotFoundError:
        counts["wal"] = False
    owners = defaultdict(set)
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA temp_store=MEMORY")
        for thread, session, epoch in conn.execute("""
                SELECT codex_thread_id, session_id, epoch FROM journal_items
                WHERE kind='message' AND root=1 AND hidden=0
                AND codex_thread_id IS NOT NULL AND session_id IS NOT NULL
                AND epoch IS NOT NULL"""):
            owners[thread].add((session, epoch))
    if fingerprint(db) != before:
        raise OSError
    return owners


def rollouts(directory, depth=0):
    with os.scandir(directory) as entries:
        for entry in entries:
            if depth < 3:
                if (re.fullmatch(r"[0-9]{4}" if depth == 0 else r"[0-9]{2}", entry.name)
                        and entry.is_dir(follow_symlinks=False)):
                    yield from rollouts(entry.path, depth + 1)
            elif match := ROLLOUT.fullmatch(entry.name):
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISREG(info.st_mode):
                    yield match[1], Path(entry.path), info.st_nlink


def select_inputs(home):
    counts = dict(unknown_epoch=0, unfinished=0)
    selected = targets(home / ".local/state/cache-keeper/stage1.jsonl", counts)
    db = home / "Library/Application Support/Orca/agent-session-domain.db"
    counts.update(ambiguous_threads=0, invalid_threads=0, duplicate_files=0, missing_files=0)
    threads = {}
    mapped = set()
    for thread, pairs in ownership(db.resolve(strict=True), counts).items():
        if not pairs & selected:
            continue
        if not isinstance(thread, str) or not re.fullmatch(UUID, thread):
            counts["invalid_threads"] += 1
        elif len(pairs) != 1:
            counts["ambiguous_threads"] += 1
        else:
            pair, = pairs
            mapped.add(pair)
            threads[thread] = pair[0]
    counts["unmapped"] = len(selected - mapped)
    matches = defaultdict(list)
    for key, path, links in rollouts((home / ".codex/sessions").resolve(strict=True)):
        if key in threads:
            matches[key].append((path, links))
    files = {}
    for key, session in threads.items():
        paths = matches[key]
        if not paths:
            counts["missing_files"] += 1
        elif len(paths) > 1 or paths[0][1] != 1:
            counts["duplicate_files"] += 1
        else:
            files[paths[0][0]] = session
    counts["files"] = len(files)
    return files, counts
