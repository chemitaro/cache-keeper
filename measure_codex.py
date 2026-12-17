"""Read-only aggregate of local Codex usage notifications."""

from bisect import bisect_right
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys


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
        if os.fstat(source.fileno()).st_size < info.st_size:
            raise OSError


def reject_constant(_):
    raise ValueError


def targets(path, counts):
    selected, others = set(), set()
    for line in lines(path, counts):
        row = json.loads(line, parse_constant=reject_constant)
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


# Match only the required prefixes, leaving the rest of each line opaque.
MILLISECOND = timedelta(milliseconds=1)
SKIPPED_TYPE = object()
HEADER = re.compile(
    rb'{"timestamp":"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z)",'
    rb'(?:"ordinal":-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?,)?'
    rb'"type":"([^"\\\x00-\x1f]+)"(?=[,}])')
EVENT = re.compile(rb',"payload":{"type":"([a-zA-Z0-9_]+)"(?=[,}])')
USAGE = b"{" + b",".join(
    b'"' + name + rb'":(0|[1-9][0-9]{0,18})' for name in
    (b"input_tokens", b"cached_input_tokens", b"cache_write_input_tokens",
     b"output_tokens", b"reasoning_output_tokens", b"total_tokens")) + b"}"
TOKEN = re.compile(rb',"info":{"total_token_usage":' + USAGE
                   + rb',"last_token_usage":' + USAGE + rb'(?=[,}])')


def project(line):
    header = HEADER.match(line)
    if not header:
        raise ValueError
    if header[2] in (b"response_item", b"turn_context", b"session_meta", b"compacted"):
        return None
    if header[2] != b"event_msg":
        return SKIPPED_TYPE
    event = EVENT.match(line, header.end())
    if not event:
        raise ValueError
    if event[1] != b"token_count":
        return None
    usage = TOKEN.match(line, event.end())
    if not usage:
        raise ValueError
    timestamp = datetime.fromisoformat(header[1][:-1].decode("ascii"))
    ms = (timestamp - datetime.min) // MILLISECOND
    values = tuple(map(int, usage.groups()))
    if max(values) >= 2**63:
        raise ValueError
    for i, c, w, o, q, t in (values[:6], values[6:]):
        if not i or c + w > i or q > o or t != i + o:
            raise ValueError
    return ms, values[:6], values[6:]


def pairs(rows, counts):
    previous = None
    for row in rows:
        try:
            current = project(row)
        except ValueError:
            counts["missing"] = counts.get("missing", 0) + 1
            previous = None
            continue
        if current is SKIPPED_TYPE:
            counts["skipped_types"] = counts.get("skipped_types", 0) + 1
            continue
        if current is None:
            continue
        now, total, last = current
        if previous:
            then, baseline, prior = previous
            if total == baseline and last == prior:
                counts["repeated"] = counts.get("repeated", 0) + 1
                continue
            if now > then and all(a - b == c for a, b, c in zip(total, baseline, last)):
                yield now - then, prior[0], last
            else:
                counts["breaks"] = counts.get("breaks", 0) + 1
        previous = current


MINUTES = (0, 1, 5, 10, 15, 20, 25, 28, 29, 30, 31, 32, 35, 40, 45,
           50, 53, 59, 60, 65, 90, 120, 360, 720, 1440)


def empty_costs():
    return {duration: {key: 0 for key in ("natural", "wake", "failed", "reread", "hit",
                                          "difference", "additional")}
            for duration in ("30m", "12h")}


def summarize(observations):
    tables = {size: [dict(minutes=m, n=0, sessions=set(), zero=0, partial=0, full=0,
                          input=0, cached=0, written=0, costs=empty_costs()) for m in MINUTES]
              for size in ("below_1024", "at_least_1024")}
    for session, ms, prior, last in observations:
        i, c, w = last[:3]
        size = "below_1024" if min(prior, i) < 1024 else "at_least_1024"
        row = tables[size][bisect_right(MINUTES, ms // 60000) - 1]
        row["n"] += 1
        row["sessions"].add(session)
        row["input"] += i
        row["cached"] += c
        row["written"] += w
        for duration, amounts in row["costs"].items():
            for name, amount in costs(prior, i, c, w, duration).items():
                amounts[name] += amount
        row["zero" if not c else "full" if c == i else "partial"] += 1

    for rows in tables.values():
        for row in rows:
            row["sessions"] = len(row["sessions"])
            n = row["n"]
            for amounts in row["costs"].values():
                for name, total in amounts.items():
                    amounts[name] = dict(total=total, average=[total, n] if n else None)
            row["zero_rate"] = [row["zero"], n] if n else None
            row["read_share"] = [row["cached"], row["input"]] if n else None

    markers = dict(first_zero=None, half_zero=None, last_read=None)
    for row in tables["at_least_1024"]:
        if not row["n"]:
            continue
        point = {key: row[key] for key in ("minutes", "n", "sessions")}
        if row["zero"] and not markers["first_zero"]:
            markers["first_zero"] = point
        if row["zero"] * 2 >= row["n"] and not markers["half_zero"]:
            markers["half_zero"] = point
        if row["zero"] < row["n"]:
            markers["last_read"] = point
    return tables, markers


def prices(size, retention):
    if size <= 272000:
        return 80, 4, {"30m": 100, "12h": 200}[retention], 400
    return 160, 8, {"30m": 200, "12h": 400}[retention], 600


def costs(prior, i, c, w, retention):
    normal, read, write, _ = prices(i, retention)
    _, wake_read, wake_write, output = prices(prior + 32, retention)
    common = min(prior, i)
    k = prior * c // i
    return dict(natural=(i - c - w) * normal + c * read + w * write,
                wake=k * wake_read + (prior - k + 32) * wake_write + 32 * output,
                failed=(prior + 32) * wake_write + 32 * output,
                reread=common * write, hit=common * read,
                difference=common * (write - read),
                additional=(common - min(common, c)) * (write - read))


def report(home):
    files, counts = select_inputs(home)
    counts.update(missing=0, skipped_types=0, repeated=0, breaks=0, pairs=0)

    def observations():
        for path, session in files.items():
            for ms, prior, last in pairs(lines(path, counts), counts):
                counts["pairs"] += 1
                yield session, ms, prior, last

    tables, markers = summarize(observations())
    assumptions = dict(send=False, checkpoint_only=True, price_model="GPT-6.3 Astra Standard",
                       units_per_usd=10_000_000, extra_input=32, output=32,
                       retention=["30m", "12h"])
    reason = next(("no_" + key for key in ("targets", "files", "pairs")
                   if not counts[key]), None)
    return dict(counts=counts, assumptions=assumptions, tables=tables, markers=markers,
                insufficient=reason)


def main():
    if len(sys.argv) != 1:
        print("usage: python3 -B measure_codex.py", file=sys.stderr)
        return 2
    try:
        print(json.dumps(report(Path.home())))
    except Exception:
        print("measurement failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
