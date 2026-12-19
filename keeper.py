"""Local cache-keeper ticks. All timestamps are Unix milliseconds."""

import argparse
import fcntl
import hashlib
import json
import math
import os
import re
import signal
import sqlite3
import stat
import subprocess
import sys
import time
import threading
from copy import deepcopy
from bisect import bisect_right
from collections import Counter, defaultdict, OrderedDict
from contextlib import ExitStack, closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple


@dataclass
class Chat:
    sid: str
    state: str
    age: float | None
    home: bool = False
    exclude: bool = False
    always: bool = False
    pulse: bool = False
    parent: bool = False
    finished: bool = False
    role: str = "unknown"
    completed: float | None = None
    mark_ms: float | None = None
    streak: int = 0
    compacted: bool | None = None
    paused: bool = False
    work: float | None = None
    latest: tuple | None = None


class Decision(NamedTuple):
    action: str
    reason: str


def decide(chat, start=53, idle=180, end=59):
    if chat.paused:
        return Decision("none", "bot_inactive")
    if chat.state != "done":
        return Decision("none", "not_done")
    if chat.age is None or chat.age < 0:
        return Decision("none", "time_unknown")
    if chat.age < start:
        return Decision("none", "early")
    if chat.age >= end:
        return Decision("miss", "outside_window")
    if chat.compacted:
        return Decision("sleep", "compacted")
    if chat.home:
        return Decision("wake", "home")
    if chat.parent:
        return Decision("wake", "workers")
    if chat.finished:
        return Decision("sleep", "finished")
    if chat.work is None:
        return Decision("none", "work_unknown")
    if chat.work < idle:
        return Decision("wake", "recent")
    return Decision("sleep", "idle")


MINUTE = 60000
DAY_MS = 86400000
DAILY_LIMIT = 24


_patrol = ContextVar("patrol", default=None)


def _section_ns():
    return time.monotonic_ns()


def checked_ns(value, start=0):
    if type(value) is not int or value < start or value.bit_length() > 64:
        raise ValueError
    return value - start


@contextmanager
def measured(name, part=None):
    timing = _patrol.get()
    if name is None or timing is None or not timing.active:
        yield
        return
    try:
        if part is not None:
            name = getattr(name, part)
        start = checked_ns(_section_ns())
    except Exception:
        timing.active = False
    try:
        yield
    finally:
        if timing.active:
            try:
                timing.add(name, checked_ns(_section_ns(), start))
            except Exception:
                timing.active = False


class LedgerConnection(sqlite3.Connection):
    def __exit__(self, *exc):
        timing = _patrol.get()
        try:
            committing = exc[0] is None and timing is not None and timing.active and self.in_transaction
        except Exception:
            timing.active = False
            committing = False
        if committing:
            with measured("ledger_commit"):
                return super().__exit__(*exc)
        return super().__exit__(*exc)


def ledger(path):
    db = sqlite3.connect(path, factory=LedgerConnection)
    if db.execute("pragma user_version").fetchone()[0] not in (0, 1):
        db.close()
        raise ValueError("schema")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS decisions(
            at_ms INTEGER, session_id TEXT, epoch TEXT, updated_ms INTEGER,
            state TEXT, age_min REAL, work_min REAL, action TEXT, reason TEXT,
            compact_allowed INTEGER, result TEXT);
        CREATE INDEX IF NOT EXISTS events ON decisions(session_id,epoch,updated_ms);
        CREATE TABLE IF NOT EXISTS sends(
            session_id TEXT NOT NULL, epoch TEXT NOT NULL, message_id TEXT NOT NULL,
            sent_ms INTEGER NOT NULL, kind TEXT NOT NULL,
            PRIMARY KEY(session_id,epoch,message_id));
        CREATE TABLE IF NOT EXISTS attempts(
            session_id TEXT,epoch TEXT,updated_ms INTEGER,result TEXT,request TEXT,
            op TEXT,delivery TEXT,turn_id TEXT,quota_day INTEGER,PRIMARY KEY(session_id,epoch,updated_ms));
        CREATE TABLE IF NOT EXISTS window_attempts(
            session_id TEXT NOT NULL, epoch TEXT NOT NULL, completed_ms NUMERIC NOT NULL,
            PRIMARY KEY(session_id,epoch,completed_ms));
        PRAGMA user_version=1;
    """)
    columns = {column[1] for column in db.execute("pragma table_info(attempts)")}
    for name, kind in (("quota_day", "INTEGER"), ("cost_ms", "INTEGER"),
                       ("cost_anchor", "TEXT"), ("cost_done_ms", "INTEGER"),
                       ("provider", "TEXT NOT NULL DEFAULT 'claude'")):
        if name not in columns:
            db.execute(f"alter table attempts add column {name} {kind}")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS codex_wakes(
            session_id TEXT NOT NULL, epoch TEXT NOT NULL, updated_ms INTEGER NOT NULL,
            seq INTEGER UNIQUE NOT NULL, state TEXT NOT NULL, first_input INTEGER,
            first_cached INTEGER, input_sum INTEGER, cached_sum INTEGER,
            decided_ms INTEGER, stop TEXT, resumed_ms INTEGER,
            PRIMARY KEY(session_id,epoch,updated_ms));
        CREATE UNIQUE INDEX IF NOT EXISTS codex_single ON codex_wakes(state) WHERE state='pending';
        CREATE INDEX IF NOT EXISTS codex_attempts ON attempts(session_id,epoch,updated_ms)
            WHERE provider='codex';
        CREATE INDEX IF NOT EXISTS cost_time ON attempts(cost_ms);
        CREATE TABLE IF NOT EXISTS cost_weeks(
            provider TEXT NOT NULL, week INTEGER NOT NULL, reservations INTEGER NOT NULL,
            status TEXT NOT NULL, report TEXT, decided_ms INTEGER, resumed_ms INTEGER,
            stop TEXT, cost_late INTEGER, PRIMARY KEY(provider, week));
        CREATE INDEX IF NOT EXISTS cost_open ON cost_weeks(provider,week) WHERE status='open';
        CREATE INDEX IF NOT EXISTS cost_stopped ON cost_weeks(provider,week)
            WHERE stop IS NOT NULL AND resumed_ms IS NULL;
    """)
    return db


def readonly(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def turns(db, sid, epoch):
    return db.execute(
        """
        SELECT t.item_id, t.turn_completed_at,
               CASE WHEN json_valid(u.payload_json)
                    THEN json_extract(u.payload_json,'$.body.command.name')='compact' END
        FROM journal_items t LEFT JOIN journal_items u
          ON u.session_id=t.session_id AND u.epoch=t.epoch
          AND u.item_id=json_extract(t.payload_json,'$.body.userItemId')
          AND u.kind='message' AND u.message_role='user'
        WHERE t.session_id=? AND t.epoch=? AND t.root=1 AND t.hidden=0
          AND t.kind='turn' AND t.turn_completed_at IS NOT NULL
        ORDER BY t.turn_completed_at DESC, t.sequence DESC
    """,
        (sid, epoch),
    )


@measured("history")
def history(log, db, sid, epoch, now, chat, provider="claude"):
    if provider == "codex":
        with measured("codex_history"):
            recent = db.execute("""
            select item_id, turn_completed_at, sequence from journal_items
            where session_id=? and epoch=? and root=1 and hidden=0 and kind='turn'
            order by sequence desc limit 2""", (sid, epoch)).fetchall()
            if not recent:
                return
            item, end, seq = recent[0]
            # Orca's REAL column also returns whole Unix milliseconds as floats.
            whole_ms = type(end) is int or (type(end) is float and end.is_integer())
            if (not item or not whole_ms or not 0 < end <= now or seq is None
                    or len(recent) > 1 and recent[1][2] == seq
                    or db.execute("""select 1 from journal_items where session_id=? and epoch=?
                    and root=1 and hidden=0 and kind='turn' and item_id<>?
                    and turn_completed_at>=? limit 1""", (sid, epoch, item, end)).fetchone()):
                return
    sent = {
        r[0]
        for r in log.execute(
            "select turn_id from attempts where session_id=? and epoch=? and result='sent'",
            (sid, epoch),
        )
    }
    if provider == "codex":
        try:
            sent.update(recovered_codex(log, db, sid, epoch, now))
        except PREFIX_ERRORS + (Incomplete, sqlite3.Error, AttributeError):
            return
    work_ms = None
    with measured("turns"):
        for index, (turn, completed, compact) in enumerate(turns(db, sid, epoch)):
            if not isinstance(completed, (float, int)) or not math.isfinite(completed) or completed <= 0:
                return
            if index == 0:
                chat.latest = (turn, completed)
                chat.completed = (now - completed) / MINUTE
            if completed > now:
                return
            if turn in sent:
                chat.streak += 1
            elif not compact:
                work_ms = completed
                chat.work = (now - completed) / MINUTE
                break
    with measured("mark"):
        # Unary + lets SQLite filter by kind instead of walking every position.
        candidate = db.execute(
            """
        SELECT count(*), min(CASE WHEN json_valid(payload_json) THEN 1 ELSE 0 END),
               CASE WHEN count(*)=1 AND min(CASE WHEN json_valid(payload_json) THEN 1 ELSE 0 END)=1
                    THEN json_extract(payload_json,'$.observedAt') END
        FROM journal_items WHERE session_id=? AND epoch=? AND hidden=0 AND root=1
          AND kind='status'
          AND CASE WHEN json_valid(payload_json)
                   THEN json_extract(payload_json,'$.body.compaction') IS NOT NULL
                   ELSE 1 END
        GROUP BY +sequence
        ORDER BY min(CASE WHEN json_valid(payload_json) THEN 1 ELSE 0 END), +sequence DESC
        LIMIT 1""",
            (sid, epoch),
        ).fetchone()
        if candidate is None:
            mark = None
        elif candidate[0] == 1 and candidate[1]:
            mark = (candidate[2],)
        else:
            # Keep the original plan's tie winner and whether it reaches malformed JSON.
            mark = db.execute(
                """
            SELECT json_extract(payload_json,'$.observedAt')
            FROM journal_items WHERE session_id=? AND epoch=? AND hidden=0 AND root=1
              AND kind='status' AND json_extract(payload_json,'$.body.compaction') IS NOT NULL
            ORDER BY sequence DESC LIMIT 1""",
                (sid, epoch),
            ).fetchone()
    if not mark:
        chat.compacted = False if chat.completed is not None else None
    elif isinstance(mark[0], (int, float)) and 0 < mark[0] <= now:
        chat.mark_ms = mark[0]
        chat.compacted = work_ms is None or mark[0] > work_ms
    return work_ms


def safe(age):
    return age is not None and 0 <= age < 60


def controls(chat, choice, config):
    if chat.exclude:
        return "excluded", "none"
    if chat.pulse:
        return "coord_pulse", "none"
    if (
        chat.always
        and not chat.paused
        and chat.state == "done"
        and chat.age is not None
        and config.get("start", 53) <= chat.age < config.get("end", 59)
        and choice.reason not in ("epoch_unknown", "receipt_unknown")
    ):
        return "always", "wake"
    return None, choice.action


def compact_hint(cli, sid):
    try:
        reply = cli("agent", "read", "orca_session_id:" + sid, "--limit", "1")
        entries = reply["entries"]
        if (
            reply["orcaSessionId"] != sid
            or not isinstance(entries, list)
            or len(entries) != 1
        ):
            return None
        entry = entries[0]
        return entry["role"] == "user" and entry["text"].strip().split(maxsplit=1)[
            :1
        ] == ["/compact"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


class PrefixStart(NamedTuple):
    ns: int
    cwd: str


def timestamp_ns(value):
    if not isinstance(value, str):
        raise ValueError
    stamp = datetime.fromisoformat(
        value.removesuffix("Z") + "+00:00" if value.endswith("Z") else value
    )
    if stamp.tzinfo is None:
        raise ValueError
    delta = stamp - datetime(1970, 1, 1, tzinfo=timezone.utc)
    fraction = re.search(r"[.,]([0-9]+)", value)
    ns = int(fraction[1][:9].ljust(9, "0")) if fraction else 0
    return (delta.days * 86400 + delta.seconds) * 10**9 + ns


PREFIX_ERRORS = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    OverflowError,
    RecursionError,
)
CLAUDE_ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", re.I | re.ASCII)


def transcript(directory, uid):
    found = None
    for project in (directory / "projects").iterdir():
        if not stat.S_ISDIR(project.lstat().st_mode):
            continue
        path = project / (uid + ".jsonl")
        try:
            info = path.lstat()
        except FileNotFoundError:
            project.lstat()  # distinguish a vanished project from an absent session
            continue
        if found or not stat.S_ISREG(info.st_mode):
            raise ValueError
        found = path
    if not found:
        raise ValueError
    return found


def regular_reader(path, follow=False):
    flags = os.O_RDONLY | os.O_NONBLOCK
    if not follow:
        flags |= os.O_NOFOLLOW
    stream = os.fdopen(os.open(path, flags), encoding="utf-8")
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        stream.close()
        raise ValueError
    return stream


def fingerprint(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def reject_nonfinite(value):
    raise ValueError


def read_launch(path, uid):
    stamps = {}
    request = response = usage = None
    latest_ns = responses = 0
    valid_series = True
    increasing = False
    cwd = None
    before = fingerprint(path.lstat())
    with regular_reader(path) as stream:
        if fingerprint(os.fstat(stream.fileno())) != before:
            raise ValueError
        for line in stream:
            row = json.loads(line, parse_constant=reject_nonfinite)
            if not isinstance(row, dict):
                raise ValueError
            session = row.get("sessionId")
            if (
                not isinstance(session, str)
                or session.lower() != uid
                or row.get("isSidechain") is True
            ):
                continue
            if row.get("isSidechain", False) is not False:
                valid_series = False
            kind = row.get("type")
            if kind == "api-request":
                request = row.get("timestamp")
                response = usage = None
                responses = 0
                try:
                    ns = timestamp_ns(request)
                    increasing = ns > latest_ns
                    latest_ns = max(latest_ns, ns)
                except PREFIX_ERRORS:
                    valid_series = False
                continue
            if kind == "assistant":
                responses += 1
                message = row.get("message")
                usage = message.get("usage") if isinstance(message, dict) else None
                response = row.get("timestamp") if isinstance(usage, dict) and usage else None
                continue
            if kind == "attachment":
                attachment = row.get("attachment")
                if (
                    not isinstance(attachment, dict)
                    or attachment.get("type") != "instructions"
                ):
                    continue
                cwd = row.get("cwd")
            elif kind != "api-request-shape":
                continue
            stamps[kind] = row.get("timestamp")
        if fingerprint(path.lstat()) != before or "attachment" not in stamps:
            raise ValueError
    times = [timestamp_ns(stamp) for stamp in stamps.values()]
    if min(times) <= 0:
        raise ValueError
    try:
        api = (timestamp_ns(request), timestamp_ns(response))
    except PREFIX_ERRORS:
        api = (None, None)
    if not valid_series or not increasing or responses != 1:
        usage = None
    return PrefixStart(max(times), cwd), api, usage


def launch_evidence(latest, worktree, directory, now):
    """Legacy turns have no API record. A malformed pair is distinct from legacy."""
    item = latest[0] if latest else None
    if not isinstance(item, str) or not item:
        return "prefix_unknown", None, None
    if not item.startswith("legacy:claude:"):
        return None, None, None
    uid, _, suffix = item.removeprefix("legacy:claude:").partition(":")
    if not CLAUDE_ID.fullmatch(uid) or not suffix:
        return "prefix_unknown", None, None
    try:
        completed = latest[1]
        if type(completed) not in (int, float) or not math.isfinite(completed):
            raise ValueError
        path = transcript(directory, uid.lower())
        start, api, usage = read_launch(path, uid.lower())
        if start.ns > min(completed, now) * 1_000_000:
            raise ValueError
        location = Path(start.cwd)
        if not location.is_absolute() or not stat.S_ISDIR(location.stat().st_mode):
            raise ValueError
        if isinstance(worktree, str) and "::" in worktree:
            expected = Path(worktree.partition("::")[2])
            if expected.is_absolute() and not location.samefile(expected):
                raise ValueError
        return start, api, usage
    except PREFIX_ERRORS:
        return "prefix_unknown", None, None


def prefix_start(latest, worktree, directory, now):
    return launch_evidence(latest, worktree, directory, now)[0]


def mapping(data):
    if not isinstance(data, dict):
        raise ValueError
    return data


def has_mcp(path, cwd):
    with regular_reader(path, follow=True) as stream:
        data = mapping(json.load(stream, parse_constant=reject_nonfinite))
    projects = mapping(data.get("projects", {}))
    local = mapping(projects.get(cwd, {}))
    global_servers = mapping(data.get("mcpServers", {}))
    local_servers = mapping(local.get("mcpServers", {}))
    return bool(global_servers or local_servers)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).digest()


def unique_object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


def canonical(value):
    # JSON arrays and number lexemes (tuples) must never collide.
    if isinstance(value, list):
        return ["array", [canonical(x) for x in value]]
    if isinstance(value, dict):
        return {key: canonical(x) for key, x in value.items()}
    return value


def settings_digest(path, before):
    def number(token):
        return ("number", token)

    with regular_reader(path) as stream:
        if fingerprint(os.fstat(stream.fileno())) != before:
            raise ValueError
        data = mapping(json.load(stream, object_pairs_hook=unique_object,
                                 parse_int=number, parse_float=number,
                                 parse_constant=reject_nonfinite))
        if fingerprint(os.fstat(stream.fileno())) != before or fingerprint(path.lstat()) != before:
            raise ValueError
    if type(data.get("spinnerTipsEnabled")) is bool:
        del data["spinnerTipsEnabled"]
    data.pop("hooks", None)
    return digest(canonical(data))


class Setting(NamedTuple):
    content: bytes | None
    mtime: int
    changed: int
    linked: bool = False
    blocked: bool = False


class SettingsHistory(OrderedDict):
    def entry(self, key):
        if key not in self:
            self[key] = [None] * 4
            if len(self) > 256:
                self.popitem(last=False)
        self.move_to_end(key)
        return self[key]


class PrefixScan:
    def __init__(self, start):
        self.start = start
        self.changed = False
        self.unknown = False

    def inspect(self, path, directory=False, required=False, mcp=False):
        try:
            try:
                info = path.lstat()
            except FileNotFoundError:
                if required:
                    self.unknown = True
                return False
            link = stat.S_ISLNK(info.st_mode)
            target = path.stat() if link else info
            valid = stat.S_ISDIR if directory else stat.S_ISREG
            if not valid(target.st_mode):
                raise ValueError
            if mcp and not has_mcp(path, self.start.cwd):
                return True
            if link and info.st_mtime_ns > self.start.ns:
                self.changed = True
            if not directory and target.st_mtime_ns > self.start.ns:
                self.changed = True
            return True
        except PREFIX_ERRORS:
            self.unknown = True
            return False


def optional_stat(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def observe_setting(old, content, mtime, linked, start, now):
    if old is None:
        return Setting(content, mtime, mtime, linked)
    blocked = old.blocked or old.linked != linked or (old.content is not None and content is None)
    changed = old.changed
    if content != old.content:
        changed = max(changed, mtime)
        if mtime <= old.mtime or mtime <= start:
            changed = max(changed, now * 1_000_000, start + 1)
    return Setting(content, mtime, changed, linked, blocked)


def prefix_changes(start, directory, user, entries=None, now=None, reread_ns=0):
    if not isinstance(start, PrefixStart):
        return start
    scan = PrefixScan(start)
    cwd = Path(start.cwd)
    pending = []
    scan.inspect(user, mcp=True)
    for index, base in enumerate((directory, cwd / ".claude")):
        present = scan.inspect(base, directory=True)
        for offset, name in enumerate(("settings.json", "settings.local.json")):
            path = base / name
            if entries is None:
                if present:
                    scan.inspect(path)
                continue
            try:
                parents = (base,) if index == 0 else (cwd, base)
                infos = [optional_stat(parent) for parent in parents]
                if present != (infos[-1] is not None):
                    raise ValueError
                info = optional_stat(path)
                linked = any(x and stat.S_ISLNK(x.st_mode) for x in [*infos, info])
                before = fingerprint(info) if info else None
                if linked:
                    if info and not scan.inspect(path):
                        continue
                    content = None
                else:
                    if info and not stat.S_ISREG(info.st_mode):
                        raise ValueError
                    content = settings_digest(path, before) if info else None
                slot = 2 * index + offset
                new = observe_setting(entries[slot], content, info.st_mtime_ns if info else 0,
                                      linked, start.ns, now)
                pending.append((slot, path, before, parents, infos, new))
            except PREFIX_ERRORS:
                scan.unknown = True
        if present:
            scan.inspect(base, directory=True, required=True)
    scan.inspect(cwd / ".mcp.json")
    scan.inspect(cwd, directory=True, required=True)
    for slot, path, before, parents, infos, new in pending:
        try:
            after = optional_stat(path)
            if (fingerprint(after) if after else None) != before:
                raise ValueError
            for parent, info in zip(parents, infos):
                current = optional_stat(parent)
                if (current is None) != (info is None) or (
                    info and not os.path.samestat(info, current)
                ):
                    raise ValueError
            entries[slot] = new
            if new.blocked or (not new.linked and new.changed > max(start.ns, reread_ns - 1)):
                scan.changed = True
        except PREFIX_ERRORS:
            scan.unknown = True
    if scan.changed:
        return "prefix_changed"
    if scan.unknown:
        return "prefix_unknown"
    return None


def sufficient_read(usage):
    if not isinstance(usage, dict):
        return False
    counts = (usage.get("cache_read_input_tokens"), usage.get("cache_creation_input_tokens"),
              usage.get("input_tokens"))
    if not all(type(x) is int and x >= 0 for x in counts):
        return False
    read, write, tokens = counts
    return read > 0 and read >= 9 * (write + tokens)


class PrefixProof(NamedTuple):
    start: PrefixStart
    contents: tuple
    reread: tuple | None


@measured("prefix")
def check_prefix(latest, worktree, now, claude_dir, claude_json,
                 settings_history=None, scope=None, previous=None):
    directory = claude_dir or Path.home() / ".claude"
    user = claude_json or Path.home() / ".claude.json"
    start, api, usage = launch_evidence(latest, worktree, directory, now)
    entries = None
    reread_ns = 0
    if settings_history is not None and isinstance(start, PrefixStart):
        uid = latest[0].split(":")[2].lower()
        entries = settings_history.entry(digest([scope, str(directory), str(user), uid, start]))
        if sufficient_read(usage) and not api_hold(api, latest[1], now, None, {}):
            reread_ns = api[0]
    hold = prefix_changes(start, directory, user, entries, now, reread_ns)
    if hold or entries is None:
        return hold, api, None
    contents = tuple((item.linked, item.content) for item in entries)
    reread = None
    if any(not item.linked and item.changed > start.ns for item in entries):
        reread = (api, digest(usage))
    proof = PrefixProof(start, contents, reread)
    if previous is not None:
        if previous.start != start or previous.contents != contents:
            return "prefix_changed", api, None
        if previous.reread != reread:
            return "prefix_unknown", api, None
    return None, api, proof


def api_hold(api, completed, now, updated, config):
    if api is None:
        age = (now - updated) / MINUTE
        return None if config.get("start", 53) <= age < config.get("end", 59) else "api_unknown"
    request, response = api
    if request is None or not 0 < request <= response <= completed * 1_000_000 <= now * 1_000_000:
        return "api_unknown"
    if now * 1_000_000 - request >= 3600 * 10**9:
        return "api_expired"
    return None


INSERT_DECISION = "insert into decisions values(?,?,?,?,?,?,?,?,?,?,?)"


_stage_lock = threading.Lock()


class Decisions:
    def __init__(self, log, records):
        self.log = log
        self.records = records
        self.pending = {}

    def flush(self):
        if not self.pending:
            return
        # Detach before writing so cleanup never replays a failed batch.
        batch, self.pending = self.pending, {}
        with self.log:
            self.log.executemany(INSERT_DECISION, (row for row, _ in batch.values()))
        for _, line in batch.values():
            with measured("stage1_flush"), _stage_lock:
                print(line, file=self.records, flush=True)


def private_state(state):
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    if (
        state.is_symlink()
        or state.stat().st_uid != os.getuid()
        or state.stat().st_mode & 0o077
    ):
        raise ValueError("private directory required")


OPEN_SQL = """select week,cost_late from cost_weeks
    where provider=? and status='open' order by week limit 1"""
STOP_SQL = """select week,stop from cost_weeks where provider=?
    and stop is not null and resumed_ms is null order by week limit 1"""


# Keep the original standalone queries available for index diagnostics.
OPEN_WEEK = OPEN_SQL.replace("provider=?", "provider='claude'")
STOP_WEEK = STOP_SQL.replace("provider=?", "provider='claude'")


def stop_reason(log, week, status, provider="claude"):
    if status == "over":
        return "cost_over"
    if status == "unknown" and log.execute("""select 1 from cost_weeks
            where provider=? and week=? and status='unknown'""", (provider, week-WEEK)).fetchone():
        return "cost_unknown_streak"


def cost_hold(log, now, provider="claude"):
    stopped = log.execute(STOP_SQL, (provider,)).fetchone()
    if stopped:
        return stopped[1]
    if log.execute("""select 1 from cost_weeks where provider=?
                      and status='open' and week>? limit 1""", (provider, week_start(now))).fetchone():
        return "cost_clock"


def detect_late(log, now, provider="claude"):
    row = log.execute(OPEN_SQL, (provider,)).fetchone()
    if row and row[1] is None and now >= row[0] + WEEK + DAY_MS:
        with log:
            changed = log.execute("""update cost_weeks set cost_late=? where provider=?
                and week=? and status='open' and cost_late is null""", (now, provider, row[0])).rowcount
        if changed:
            print("cache-keeper: cost_late", file=sys.stderr)


COMPACT_UNSAFE = {
    "role_changed", "role_unknown", "worker_unknown", "dispatch_unknown",
    "work_unknown", "recent_input", "input_unknown", "cost_clock", "unsafe_c",
}
COMPACT_HOLDS = (COMPACT_UNSAFE - {"unsafe_c"}) | {
    "prefix_changed", "prefix_unknown", "api_expired", "api_unknown",
    "daily_limit", "cost_over", "cost_unknown_streak",
}


def compact_trigger(record):
    action, reason = record["action"], record["reason"]
    effective, result = record["effective"], record["result"]
    if action == "miss":
        return "miss"
    if action == "none" and result == "observe" and reason in COMPACT_HOLDS:
        return reason
    if effective == "wake" and result in ("limit", "expired", "unsafe_c"):
        return result
    if action == effective == "sleep" and reason == "idle":
        return "idle"
    return None


def compact_evaluation(trigger, chat, epoch, problem, control, config, input_age_ms,
                       typing=None, queued=None, compact=None, upper=None, lower=None):
    reasons = []
    recent = (chat.role in ("chat", "bot", "former", "open") and not chat.finished
              and chat.work is not None and 0 <= chat.work < config.get("idle", 180))
    eligible = (
        trigger not in COMPACT_UNSAFE and not problem and epoch
        and chat.state == "done" and not chat.paused and not chat.exclude and not chat.pulse
        and control not in ("excluded", "coord_pulse") and chat.compacted is False
        and chat.age is not None and 0 <= chat.age < math.inf
        and chat.completed is not None and 0 <= chat.completed < math.inf
        and (chat.home or chat.parent or recent)
    )
    if not eligible:
        reasons.append("ineligible")
    if input_age_ms is None:
        reasons.append("input_unknown")
    elif input_age_ms < 900000:
        reasons.append("input_recent")
    if typing is not False:
        reasons.append("typing" if typing is True else "typing_unknown")
    if queued is not False:
        reasons.append("queued" if queued is True else "queue_unknown")
    cost, next_upper, plain_lower, reason = compact_costs(compact, upper, lower)
    if reason:
        reasons.append(reason)
    return dict(trigger=trigger, input_age_ms=input_age_ms, typing=typing, queued=queued,
                compact_cost=cost, next_upper=next_upper, plain_lower=plain_lower,
                reasons=reasons, candidate=not reasons)


def tick(root, state, config, cli, clock, claude_dir=None, claude_json=None, *,
         scheduled_ms=None, tick_ms=None, settings_history=None, codex_dir=None, batch=None):
    if settings_history is None:
        settings_history = SettingsHistory()
    if not config.get("prefix_recheck", True):
        settings_history.clear()
        settings_history = None
    if tick_ms is None:
        tick_ms = clock()
    private_state(state)
    with ExitStack() as stack:
        lock = stack.enter_context((state / "tick.lock").open("a"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if batch is None:
            stack.enter_context(codex_lock(state))
        log = stack.enter_context(closing(ledger(state / "keeper.sqlite3")))
        detect_late(log, tick_ms)
        detect_late(log, tick_ms, "codex")
        # Charge undated reservations from older versions once, even on observation ticks.
        if log.execute("select 1 from attempts where quota_day is null limit 1").fetchone():
            with log:
                log.execute("update attempts set quota_day=? where quota_day is null",
                            (clock() // DAY_MS,))
        db = stack.enter_context(closing(readonly(root / "agent-session-domain.db")))
        org = stack.enter_context(closing(readonly(root / "orchestration.db")))
        records = stack.enter_context(
            (state / "stage1.jsonl").open("a", encoding="utf-8")
        )
        decisions = Decisions(log, records)
        stack.callback(decisions.flush)
        active = workers(cli)
        bots = bot_chats(cli)
        agents = cli("agent", "list")
        if agents["truncated"]:
            raise ValueError("incomplete")
        budget = 10
        exit_code = 0
        pending = log.execute("""select session_id,epoch,updated_ms,request,op,delivery from attempts
            where (result='pending' or (result='unknown' and request is not null))
            and (? or provider<>'codex')""", (batch is None or not batch.busy,)).fetchall()
        for args in pending:
            try:
                if args[4] is None:
                    cli("agent", "wait", args[3], "--timeout", "1")
                    exit_code = 2
                elif settle(log, db, cli, *args, clock) != "sent":
                    exit_code = 2
            except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, AttributeError):
                exit_code = 2
        codex_dir = codex_dir or Path.home() / ".codex"
        files = CodexFiles(codex_dir)
        if log.execute("select 1 from codex_wakes where state='pending'").fetchone():
            if batch is None:
                resolve_codex(log, db, codex_dir, clock(), files)
            elif not batch.busy:
                batch.resolve = True
        if batch is not None:
            batch.config = deepcopy(config)
            counts = Counter(a.get("orcaSessionId") for a in agents["agents"])
        for a in agents["agents"]:
            if a["kind"] != "chat" or a["agent"] not in (
                "claude",
                "codex",
                "antigravity",
            ):
                continue
            a = dict(a)
            sid = a["orcaSessionId"]
            if sid in decisions.pending:
                decisions.flush()
            updated = a.get("updatedAt")
            now = clock()
            if batch and a["agent"] == "codex":
                observed_ns = time.monotonic_ns()
            valid = type(updated) is int and 0 < updated <= now
            if not valid:
                updated = None
            status = a.get("state")
            if status not in ("working", "blocked", "waiting", "done"):
                status = "unknown"
            chat = Chat(sid, status, (now - updated) / MINUTE if valid else None)
            generation = db.execute(
                "select epoch from journal_chat_state where session_id=?", (sid,)
            ).fetchone()
            epoch = generation[0] if generation else None
            chat.home, chat.paused = bots.get(sid, (False, False))
            chat.exclude = sid in config.get("exclude", [])
            chat.always = sid in config.get("always", [])
            if epoch:
                history(log, db, sid, epoch, now, chat, a["agent"])
            claude = a["agent"] == "claude"
            completed_clock = a["agent"] in ("claude", "codex")
            policy = dict(config, start=18, end=24) if a["agent"] == "codex" else config
            window_ms, age = updated, chat.age
            if completed_clock:
                window_ms = chat.latest[1] if chat.latest else None
                age = chat.completed if valid else None
            in_range = age is not None and policy.get("start", 53) <= age < policy.get("end", 59)
            warning = None
            inventory = active
            if chat.streak >= 26 and status == "done" and in_range:
                try:
                    inventory = workers(cli)
                    warning = "rechecked"
                except (OSError, ValueError, TypeError, KeyError):
                    warning = "unavailable"
                    inventory = {}
            if a["agent"] == "codex" and (
                    not isinstance(a.get("worktreeId"), str) or not a["worktreeId"]):
                problem = "role_unknown"
            else:
                problem = roles(org, inventory, a, chat)
            if completed_clock and warning == "unavailable" and not problem:
                problem = "worker_unknown"
            if warning == "rechecked":
                warning = (
                    "live_worker"
                    if chat.parent
                    else ("unavailable" if problem else "no_live_worker")
                )
            if chat.home:
                chat.role = "home"
            elif sid in bots and chat.role == "chat":
                chat.role = "bot"
            window = replace(chat, age=age)
            if not valid:
                choice = Decision("none", "time_unknown")
            elif not epoch:
                choice = Decision("none", "epoch_unknown")
            else:
                choice = decide(
                    window,
                    policy.get("start", 53),
                    config.get("idle", 180),
                    policy.get("end", 59),
                )
                if problem and choice.reason in (
                    "recent",
                    "idle",
                    "finished",
                    "work_unknown",
                ):
                    choice = Decision("none", problem)
            if choice.action == "miss":
                seen = log.execute(
                    """select reason from decisions where session_id=? and epoch=?
                    and updated_ms=? order by rowid desc limit 1""",
                    (sid, epoch, updated),
                ).fetchone()
                if not seen or seen[0] != "early":
                    choice = Decision("cold", "outside_window")
            result = "observe"
            unresolved = log.execute(
                """select result from attempts where session_id=? and epoch=?
                and result in ('pending','unknown') limit 1""",
                (sid, epoch),
            ).fetchone()
            if unresolved:
                chat.work = None
                choice = Decision("none", "receipt_unknown")
                result = unresolved[0]
                exit_code = 2
            control, effective = controls(window, choice, policy)
            if completed_clock and problem and effective == "wake":
                choice = Decision("none", problem)
                effective = "none"
            safety = "ok" if safe(chat.completed) else "unsafe_c"
            if warning == "unavailable":
                safety = "worker_unknown"
            check = {}
            sending = defer = False
            api = proof = None
            codex = a["agent"] == "codex"
            if effective == "wake" and safety == "ok" and a["agent"] == "claude":
                hold, api, proof = check_prefix(
                    chat.latest, a.get("worktreeId"), now, claude_dir, claude_json,
                    settings_history, (str(root), sid, epoch),
                )
                hold = hold or api_hold(api, chat.latest[1], now, updated, config)
                if hold:
                    choice = Decision("none", hold)
                    effective = "none"
            if (
                effective == "wake"
                and safety == "ok"
                and config.get("send") is True
                and config.get("owner_log_ready") is True
                and (claude or codex and config.get("codex_send") is True)
                and a["agent"] in config.get("verified", [])
            ):
                hold = cost_hold(log, now, a["agent"])
                if codex and batch is not None:
                    hold = hold or codex_hold(log)
                    if not hold or hold == "codex_pending":
                        if counts[sid] != 1:
                            hold = "codex_evidence"
                        elif batch.busy:
                            hold = "codex_busy"
                        else:
                            hold = None
                            defer = True
                elif codex:
                    hold = codex_hold(log) or hold
                    if not hold and budget:
                        try:
                            proof = codex_anchor(db, files, sid, epoch, chat.latest, now,
                                                 sections=CANDIDATE), now
                        except PREFIX_ERRORS + (Incomplete, sqlite3.Error, AttributeError):
                            hold = "codex_evidence"
                if hold:
                    choice = Decision("none", hold)
                    effective = "none"
                elif defer:
                    pass
                elif budget == 0:
                    result = "limit"
                else:
                    decisions.flush()
                    sending = True
                    try:
                        for retry in range(2):
                            result = send(
                                log,
                                db,
                                cli,
                                a,
                                epoch,
                                policy,
                                clock,
                                check,
                                org, sid in bots, chat.latest,
                                claude_dir,
                                claude_json,
                                api, settings_history, (str(root), sid, epoch), proof, files,
                            )
                            if codex or result != "cost_clock":
                                break
                    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, AttributeError):
                        result = "unknown"
                    reserved = check.pop("reserved", False)
                    if codex and reserved:
                        files.loaded.clear()
                        resolve_codex(log, db, codex_dir, clock(), files)
                    if result in ("unknown", "pending", "unmatched", "race", "failed"):
                        exit_code = 2
                    if result in ("prefix_changed", "prefix_unknown", "api_unknown",
                                  "api_expired", "daily_limit", "cost_over",
                                  "cost_unknown_streak", "cost_clock", "role_changed",
                                  "role_unknown", "worker_unknown", "dispatch_unknown",
                                  "recent_input", "input_unknown", "codex_pending",
                                  "codex_evidence", "codex_cache_streak"):
                        choice = Decision("none", result)
                        effective = "none"
                        result = "observe"
                    elif (reserved if codex else result not in ("changed", "duplicate", "expired", "unsafe_c")):
                        budget -= 1
            row = (now, sid, epoch, updated, chat.state, chat.age, chat.work,
                   *choice, False, result)
            if scheduled_ms is None:
                with log:
                    log.execute(INSERT_DECISION, row)
            hint = (
                compact_hint(cli, sid)
                if not codex and not config.get("send") and chat.state == "done" and not chat.paused
                else None
            )
            record = dict(
                tick_ms=tick_ms,
                at_ms=now,
                hint=hint,
                in_window=valid
                and config.get("start", 53) <= chat.age < config.get("end", 59),
                session_id=sid,
                epoch=epoch,
                updated_ms=updated,
                state=chat.state,
                role=chat.role,
                provider=a["agent"],
                a=chat.work,
                window_clock="completed" if completed_clock else "updated",
                window_ms=window_ms,
                window_in_range=in_range,
                b=chat.age,
                c=chat.completed,
                compacted=chat.compacted,
                mark_ms=chat.mark_ms,
                streak=chat.streak,
                action=choice.action,
                reason=choice.reason,
                control=control,
                effective=effective,
                miss=choice.action == "miss",
                result=result,
                warning=warning,
                safety=safety,
                **check,
            )
            if scheduled_ms is not None:
                record["scheduled_ms"] = scheduled_ms
            if claude and config.get("compact_observe") is True:
                trigger = compact_trigger(record)
                if trigger:
                    record["compact"] = compact_evaluation(
                        trigger, chat, epoch, problem, control, config,
                        compact_input_age(db, sid, epoch, now),
                    )
            if defer:
                decisions.flush()
                batch.observe(log, row, record, a, sid in bots, chat.latest, observed_ns)
                continue
            line = json.dumps(record, allow_nan=False)
            if scheduled_ms is None:
                print(line, file=records, flush=True)
            else:
                decisions.pending[sid] = (row, line)
                if sending or len(decisions.pending) == 32:
                    decisions.flush()
        if batch is not None:
            batch.budget = budget
        return exit_code


def workers(cli):
    base = (
        "orchestration",
        "worker-list",
        "--full",
        "--limit",
        "100",
        "--terminal-state",
        "active",
    )
    args = base
    found = {}
    cursors = set()
    while True:
        page = cli(*args)
        info = page.get("page", page)
        cursor = info.get("nextCursor")
        if (
            page["scope"]["source"] != "all"
            or page.get("truncated") or info.get("truncated") or page.get("unreachable")
            or (info.get("hasMore") and not cursor)
            or any(
                not cursor or not w.endswith("Follow page.nextCursor with --cursor.")
                for w in page.get("warnings", [])
            )
        ):
            raise ValueError("incomplete workers")
        for w in page["workers"]:
            if w["dispatchId"] in found:
                raise ValueError("duplicate dispatch")
            found[w["dispatchId"]] = w
        if not cursor:
            return found
        if cursor in cursors:
            raise ValueError("cursor loop")
        cursors.add(cursor)
        args = base + ("--cursor", cursor)


def pulse(agent, runs):
    if not runs:
        return False
    folder = agent["worktreeId"].partition("::")[2]
    if not folder:
        return False
    path = Path(folder) / ".workbench/coordinate/pulse.state.json"
    try:
        data = json.loads(path.read_text())
        if data["run_id"] not in runs or data["status"] != "running":
            return False
        pid = data["pid"]
        if type(pid) is not int or pid <= 0:
            raise ValueError("pid")
        os.kill(pid, 0)
        return True
    except (FileNotFoundError, ProcessLookupError):
        return False


@measured("roles")
def roles(org, active, a, chat):
    runs = {
        r[0]
        for r in org.execute(
            "select id from runs where coordinator_orca_session_id=?", (chat.sid,)
        )
    }
    chat.pulse = pulse(a, runs)
    chat.role = "former" if runs else "chat"
    problem = None
    for dispatch, run in org.execute(
        """select d.id,d.run_id from dispatch_contexts d
        join runs r on r.id=d.run_id where r.coordinator_orca_session_id=? and d.status='dispatched'""",
        (chat.sid,),
    ):
        w = active.get(dispatch)
        if not w or w.get("runId") != run or w.get("dispatchStatus") != "dispatched":
            problem = "worker_unknown"
            continue
        projection = w.get("projection")
        liveness = projection.get("liveness") if isinstance(projection, dict) else None
        verdict = liveness.get("verdict") if isinstance(liveness, dict) else None
        if verdict == "exited":
            continue
        if verdict != "live" or projection.get("outcome") != "in_progress":
            problem = "worker_unknown"
            continue
        chat.parent = True
        chat.role = "waiting"
    job = org.execute(
        """select status from dispatch_contexts where assignee_orca_session_id=?
        order by dispatched_at desc,id desc limit 1""",
        (chat.sid,),
    ).fetchone()
    if job:
        if job[0] not in ("completed", "failed", "dispatched"):
            return "dispatch_unknown"
        chat.finished = job[0] in ("completed", "failed")
        if not chat.parent:
            chat.role = "finished" if chat.finished else "open"
    return problem


def bot_inventory(page, key):
    if any(part.get(field) for part in (page, page.get("page", {}))
           for field in ("unreachable", "truncated", "hasMore", "nextCursor")):
        raise ValueError("incomplete bot inventory")
    if not isinstance(page[key], list):
        raise ValueError("invalid bot inventory")
    return page[key]


def bot_chats(cli):
    names = set()
    result = {}
    for bot in bot_inventory(cli("bot", "list"), "bots"):
        name = bot["name"]
        if not isinstance(name, str) or not name or name in names or type(bot["paused"]) is not bool:
            raise ValueError("invalid bot")
        names.add(name)
        for c in bot_inventory(cli("bot", "chats", "--bot", name), "chats"):
            if (not isinstance(c["id"], str) or not c["id"] or c["id"] in result
                    or type(c["home"]) is not bool or type(c["closed"]) is not bool):
                raise ValueError("invalid bot chat")
            result[c["id"]] = (c["home"], c["closed"] or bot["paused"])
    return result


DEFAULT_MESSAGE = "[見張り番] 定期連絡です。作業せず NO_REPLY だけで答えてください。"


def settle(log, db, cli, sid, epoch, updated, request, op, delivery, clock):
    key = (sid, epoch, updated)
    row = db.execute(
        """select j.item_id,j.submitted_at,j.queued
        from journal_submission_attempts j join journal_items i
        on i.session_id=j.session_id and i.epoch=j.epoch and i.item_id=j.item_id
        where j.session_id=? and j.epoch=? and j.message_id=? and i.root=1
        and i.message_role='user' and i.kind='message'
        and json_extract(i.payload_json,'$.body.typedBy') is null
        and json_extract(i.payload_json,'$.body.from') is null""",
        (sid, epoch, op),
    ).fetchall()
    if len(row) != 1:
        return "unmatched"
    item, sent, queued = row[0]
    with log:
        log.execute(
            "insert or ignore into sends values(?,?,?,?,?)",
            (sid, epoch, item, sent, "wake"),
        )
    reply = cli("agent", "wait", request, "--timeout", "1")
    if (
        reply.get("requestId") != request
        or reply.get("orcaSessionId") != sid
        or reply.get("status") != "done"
    ):
        return "pending"
    result = (
        "race"
        if queued or delivery != "admitted_submitted" or reply.get("turn") != "own"
        else "sent"
    )
    if reply.get("outcome") != "success":
        result = "failed"
    turns = db.execute(
        """select t.item_id from journal_items t
        left join journal_send_receipts r on r.session_id=t.session_id and r.epoch=t.epoch and r.message_id=?
        where t.session_id=? and t.epoch=? and t.kind='turn' and t.root=1 and t.hidden=0
        and t.turn_completed_at is not null and json_extract(t.payload_json,'$.body.userItemId')
            in (?,json_extract(r.payload_json,'$.providerItemId'))""",
        (op, sid, epoch, item),
    ).fetchall()
    if result == "sent" and len(turns) != 1:
        return "unmatched"
    with log:
        log.execute(
            """update attempts set result=?,turn_id=?,cost_done_ms=? where session_id=? and epoch=? and updated_ms=?""",
            (result, turns[0][0] if result == "sent" else None, clock(), *key),
        )
    return result


def week_start(ms):
    return ms - (ms - 4 * DAY_MS) % WEEK


# Return only a classification and numeric timestamps, never message contents.
INPUT_SOURCES = """
        SELECT CASE
            WHEN NOT json_valid(payload_json) THEN 'unknown'
            WHEN json_type(payload_json) IS NOT 'object'
              OR coalesce(json_type(payload_json, '$.body'), 'object') != 'object' THEN 'unknown'
            WHEN coalesce(json_type(payload_json, '$.body.typedBy'), 'null') = 'null' THEN 'auto'
            WHEN json_type(payload_json, '$.body.typedBy.by') IS NOT 'text'
              OR trim(json_extract(payload_json, '$.body.typedBy.by')) = '' THEN 'unknown'
            WHEN json_extract(payload_json, '$.body.typedBy.by') IN ('host','device') THEN 'human'
            ELSE 'other' END,
            CASE WHEN json_valid(payload_json) THEN
                CASE WHEN json_type(payload_json, '$.observedAt') IN ('integer','real')
                     THEN json_extract(payload_json, '$.observedAt') END
            END
        FROM journal_items WHERE session_id=? AND epoch=?
          AND kind='message' AND message_role='user'"""


def compact_input_age(db, sid, epoch, now):
    if not epoch:
        return None
    latest = None
    try:
        with closing(db.execute(INPUT_SOURCES, (sid, epoch))) as rows:
            for source, observed in rows:
                if source == "unknown":
                    return None
                if source == "human":
                    if observed is None or not math.isfinite(observed) or not 0 < observed <= now:
                        return None
                    if latest is None or observed > latest:
                        latest = observed
    except sqlite3.Error:
        return None
    return now - latest if latest is not None else None


def input_hold(db, sid, epoch, now, send_ms):
    if now < send_ms:
        return "input_unknown"
    hold = None
    try:
        with closing(db.execute(INPUT_SOURCES, (sid, epoch))) as rows:
            for source, observed in rows:
                if source == "unknown":
                    return "input_unknown"
                if source == "human":
                    if observed is None or not math.isfinite(observed) or not 0 < observed <= now:
                        return "input_unknown"
                    if now - observed <= MINUTE:
                        hold = "recent_input"
    except sqlite3.Error:
        return "input_unknown"
    return hold


@contextmanager
def codex_lock(state, wait=False):
    with (state / "codex.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield


class SendGuard:
    def __init__(self, path, config, root, state, clock, scheduled, judged, completed,
                 stopping, expired, deadline=None, identity=None):
        self.path, self.config, self.state = path, config, state
        self.database = root / "agent-session-domain.db"
        self.identity = identity or self.database.stat()
        self.reversed = False
        self.clock, self.stopping, self.expired = clock, stopping, expired
        self.judged = self.last = judged
        self.until = min(scheduled + INTERVAL_MS, completed + 24*MINUTE)
        self.deadline = deadline if deadline is not None else (
            time.monotonic_ns() + (self.until - judged)*1_000_000)

    def read_clock(self):
        now = self.clock()
        self.reversed |= now < self.last or now // DAY_MS != self.judged // DAY_MS
        self.last = now
        return now

    def hold(self):
        now = self.read_clock()
        if self.reversed:
            return "cost_clock"
        if self.stopping():
            return "codex_cancelled"
        if self.expired() or now >= self.until or time.monotonic_ns() >= self.deadline:
            return "codex_late"

    def version(self, db):
        if db.in_transaction or not os.path.samestat(self.identity, self.database.stat()):
            raise ValueError
        with closing(db.execute("pragma data_version")) as cursor:
            [(value,)] = cursor.fetchall()
        if type(value) is not int:
            raise ValueError
        return value

    def validate(self, db):
        if load_config(self.path) != self.config or self.version(db) != self.before:
            return "codex_evidence"
        return self.hold()

    def attempt(self, log, db, org, cli, agent, epoch, bot, latest, directory, check):
        sid = agent["orcaSessionId"]
        try:
            hold = self.hold()
            if hold:
                return hold
            proof = codex_anchor(db, CodexFiles(directory), sid, epoch, latest,
                                 self.last, sections=CANDIDATE)
            hold = self.hold()
            if hold:
                return hold
            files = CodexFiles(directory)
            self.before = self.version(db)
            if (codex_anchor(db, files, sid, epoch, latest, self.last, sections=PRE_SEND) != proof
                    or self.version(db) != self.before):
                return "codex_evidence"
        except PREFIX_ERRORS + (Incomplete, sqlite3.Error, AttributeError):
            return "codex_evidence"
        with ExitStack() as stack:
            try:
                stack.enter_context(codex_lock(self.state))
            except BlockingIOError:
                return "codex_busy"
            hold = self.hold()
            if hold:
                return hold
            return send(log, db, cli, agent, epoch, dict(self.config, start=18, end=24),
                        self.read_clock, check, org, bot, latest, previous_proof=(proof, self.judged),
                        files=files, guard=self)


def send(
    log,
    db,
    cli,
    a,
    epoch,
    config,
    clock,
    check,
    org,
    was_bot,
    previous,
    claude_dir=None,
    claude_json=None,
    previous_api=None,
    settings_history=None,
    scope=None,
    previous_proof=None,
    files=None,
    guard=None,
):
    provider = a["agent"]
    codex = provider == "codex"
    worktree = a.get("worktreeId")
    sid = a["orcaSessionId"]
    try:
        active = workers(cli)
        bots = bot_chats(cli)
        fresh = cli("agent", "list")
        matches = [v for v in fresh["agents"] if v.get("orcaSessionId") == sid]
        truncated = fresh["truncated"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "role_unknown"
    if guard and (hold := guard.hold()):
        return hold
    generation = db.execute(
        "select epoch from journal_chat_state where session_id=?", (sid,)
    ).fetchone()
    if (
        truncated is not False
        or len(matches) != 1
        or generation != (epoch,)
        or type(matches[0].get("updatedAt")) is not int
        or matches[0].get("worktreeId") != worktree
        or any(
            matches[0].get(field) != a[field]
            for field in ("kind", "agent", "updatedAt", "state")
        )
        or matches[0]["state"] != "done"
    ):
        return "changed"
    key = (sid, epoch, a["updatedAt"])
    start = config.get("start", 53)
    if was_bot and sid not in bots:
        return "role_unknown"
    chat = Chat(sid, "done", None)
    chat.home, chat.paused = bots.get(sid, (False, False))
    chat.always = sid in config.get("always", [])
    chat.exclude = sid in config.get("exclude", [])
    try:
        problem = roles(org, active, matches[0], chat)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error):
        return "role_unknown"
    inspected = clock()
    work_ms = history(log, db, sid, epoch, inspected, chat, a["agent"])
    latest = chat.latest
    if not latest or latest != previous:
        return "changed"
    if a["agent"] == "claude":
        hold, api, _ = check_prefix(
            latest, worktree, inspected, claude_dir, claude_json,
            settings_history, scope, previous_proof,
        )
        if hold:
            return hold
    if codex:
        try:
            previous_proof, judged = previous_proof
            if guard is None and codex_anchor(
                    db, files, sid, epoch, previous, clock(), sections=PRE_SEND) != previous_proof:
                return "codex_evidence"
        except PREFIX_ERRORS + (Incomplete, sqlite3.Error, AttributeError):
            return "codex_evidence"
    if guard and (hold := guard.hold()):
        return hold
    now = guard.last if guard else clock()
    completed = latest[1] if latest else None
    check["send_ms"] = now
    check["send_c"] = (
        (now - completed) / MINUTE
        if isinstance(completed, (float, int)) and completed > 0
        else None
    )
    if not safe(check["send_c"]):
        return "unsafe_c"
    if a["updatedAt"] > now:
        return "changed"
    age = check["send_c"]
    if not start <= age < config.get("end", 59):
        return "expired"
    if a["agent"] == "claude":
        hold = api_hold(api, completed, now, a["updatedAt"], config)
        if hold:
            return hold
        if api != previous_api:
            return "api_unknown"
    if problem:
        return problem
    chat.age = age
    chat.work = (now - work_ms) / MINUTE if work_ms is not None else None
    choice = decide(chat, start, config.get("idle", 180), config.get("end", 59))
    if controls(chat, choice, config)[1] != "wake":
        return "role_changed"
    if isinstance(cli, Cli):
        cli.available()
    day = now // DAY_MS
    with log:
        log.execute("begin immediate")
        if guard and (hold := guard.hold()):
            return hold
        locked = guard.last if guard else clock()
        if week_start(locked) != week_start(now):
            return "cost_clock"
        if codex:
            if locked // DAY_MS != day or day != judged // DAY_MS or not judged <= now <= locked:
                return "cost_clock"
            now = locked
            check.update(send_ms=now, send_c=(now-completed)/MINUTE)
            if not start <= check["send_c"] < config["end"]:
                return "expired"
            chat.age = check["send_c"]
            chat.work = (now-work_ms)/MINUTE if work_ms is not None else None
            choice = decide(chat, start, config.get("idle", 180), config["end"])
            if controls(chat, choice, config)[1] != "wake":
                return "role_changed"
            hold = codex_hold(log)
            if hold:
                return hold
        if guard and log.execute("""select 1 from attempts where session_id=? and epoch=?
                and result in ('pending','unknown') limit 1""", (sid, epoch)).fetchone():
            return "receipt_unknown"
        hold = cost_hold(log, now, provider)
        if hold:
            return hold
        if log.execute(
            """select 1 from attempts where session_id=? and epoch=? and updated_ms=?
               union all
               select 1 from window_attempts where session_id=? and epoch=? and completed_ms=?""",
            (*key, sid, epoch, completed),
        ).fetchone():
            return "duplicate"
        used = log.execute(
            "select count(*) from attempts where session_id=? and quota_day=?", (sid, day)
        ).fetchone()[0]
        if used >= DAILY_LIMIT:
            return "daily_limit"
        hold = input_hold(db, sid, epoch, clock(), now)
        if hold:
            return hold
        if codex:
            try:
                files.read(previous_proof[0], now)
            except PREFIX_ERRORS:
                return "codex_evidence"
            if guard and (hold := guard.hold()):
                return hold
            final = guard.last if guard else clock()
            if final < now or final // DAY_MS != day or final-completed >= config["end"]*MINUTE:
                return "cost_clock"
            if guard:
                try:
                    hold = guard.validate(db)
                    if hold:
                        return hold
                except PREFIX_ERRORS + (sqlite3.Error,):
                    return "codex_evidence"
            seq = reserve_codex(log, key)
        log.execute(
            """insert into attempts(session_id,epoch,updated_ms,result,quota_day,cost_ms,cost_anchor,provider)
               values(?,?,?,'unknown',?,?,?,?)""", (*key, day, now, latest[0], provider),
        )
        log.execute(
            """insert into cost_weeks(provider,week,reservations,status) values(?,?,1,'open')
               on conflict(provider,week) do update set reservations=reservations+1""",
            (provider, week_start(now)),
        )
        log.execute("insert into window_attempts values(?,?,?)", (sid, epoch, completed))
    if codex:
        check["reserved"] = True
        if guard:
            try:
                files.read(previous_proof[0], now)
                if isinstance(cli, Cli):
                    cli.available()
                hold = guard.validate(db)
            except Exception:
                hold = "codex_evidence"
            if hold:
                try:
                    confirm_not_sent(log, key, seq, clock())
                except Exception as error:
                    raise RuntimeError("reservation unavailable") from error
                return "not_sent"
    reply = cli(
        "agent",
        "send",
        "orca_session_id:" + sid,
        DEFAULT_MESSAGE if codex else config.get("message", DEFAULT_MESSAGE),
    )
    r = reply.get("receipt") or {}
    request = r.get("requestId") or (reply.get("mutation") or {}).get("requestId")
    if not isinstance(request, str) or not request:
        return "unknown"
    with log:
        log.execute(
            "update attempts set request=? where session_id=? and epoch=? and updated_ms=?",
            (request, *key),
        )
    if not r:
        return "unknown"
    chat = r["chat"]
    if (
        r["kind"] != "chat"
        or r["orcaSessionId"] != sid
        or chat["sessionId"] != sid
        or chat["epoch"] != epoch
    ):
        return "unknown"
    request, op, delivery = r["requestId"], chat["operationId"], r["delivery"]
    if codex and not all(isinstance(v, str) and v for v in (request, op, delivery)):
        return "unknown"
    with log:
        log.execute(
            """update attempts set request=?,op=?,delivery=?,result='pending'
            where session_id=? and epoch=? and updated_ms=?""",
            (request, op, delivery, *key),
        )
    return settle(log, db, cli, *key, request, op, delivery, clock)


def load_config(path):
    config = json.loads(path.read_text(), object_pairs_hook=unique_object) if path else {}
    if not isinstance(config, dict) or set(config) - {
        "send",
        "codex_send",
        "prefix_recheck",
        "compact_observe",
        "owner_log_ready",
        "verified",
        "start",
        "idle",
        "end",
        "message",
        "always",
        "exclude",
    }:
        raise ValueError
    for key in ("send", "codex_send", "owner_log_ready", "prefix_recheck", "compact_observe"):
        if type(config.get(key, False)) is not bool:
            raise ValueError
    for key in ("verified", "always", "exclude"):
        value = config.get(key, [])
        if not isinstance(value, list) or not all(
            isinstance(x, str) and x for x in value
        ):
            raise ValueError
    if set(config.get("verified", [])) - {"claude", "codex"}:
        raise ValueError
    message = config.get("message", DEFAULT_MESSAGE)
    if (
        not isinstance(message, str)
        or not message.startswith("[見張り番] ")
        or len(message) > 160
        or not message.isprintable()
        or not message.removeprefix("[見張り番] ").strip()
    ):
        raise ValueError
    if (
        type(config.get("start", 53)) is not int
        or config.get("start", 53) not in (53, 54)
        or type(config.get("end", 59)) is not int
        or not config.get("start", 53) < config.get("end", 59) <= 59
        or type(config.get("idle", 180)) is not int
        or config.get("idle", 180) < 1
    ):
        raise ValueError
    return config


DEFAULT_CLI = "/Applications/Orca.app/Contents/Resources/bin/orca"


class BudgetExhausted(Exception):
    pass


class Cli:
    READS = {
        ("orchestration", "worker-list"), ("bot", "list"), ("bot", "chats"),
        ("agent", "list"), ("agent", "read"), ("agent", "wait"),
    }

    def __init__(self, command=DEFAULT_CLI):
        self.command = command
        self.calls = self.retries = self.elapsed_ns = 0
        self.exhausted = False

    def available(self):
        remaining = 180_000_000_000 - self.elapsed_ns
        if self.calls >= 256 or remaining <= 0:
            self.exhausted = True
            raise BudgetExhausted
        return min(15, remaining / 1_000_000_000)

    def __call__(self, *args):
        for retry in (False, True):
            timeout = self.available()
            self.calls += 1
            self.retries += retry
            start = time.monotonic_ns()
            try:
                p = subprocess.run(
                    [self.command, *args, "--json", "--environment", "local"],
                    capture_output=True,
                    timeout=timeout,
                    stdin=subprocess.DEVNULL,
                )
            except subprocess.TimeoutExpired:
                if retry or args[:2] not in self.READS:
                    raise TimeoutError from None
                continue
            finally:
                self.elapsed_ns += time.monotonic_ns() - start
            return response(p, args)


def response(p, args):
    data = json.loads(p.stdout)
    if p.returncode or data.get("ok") is not True:
        if args[:2] == ("agent", "send"):
            error = data.get("error") or {}
            return {
                "mutation": {
                    "requestId": error.get("requestId")
                    or (data.get("mutation") or {}).get("requestId")
                }
            }
        if args[:2] == ("agent", "wait"):
            return {}
        raise OSError("orca")
    return data["result"]


INTERVAL_MS = 300_000


def schedule(clock, sleep, run, skip, stopping):
    due = (clock() // INTERVAL_MS + 1) * INTERVAL_MS
    while not stopping():
        now = clock()
        if now < due:
            sleep(min(1, (due - now) / 1000))
            continue
        delayed = (now - due) // INTERVAL_MS
        if delayed:
            skip(due, delayed, "delayed")
            due += delayed * INTERVAL_MS
            continue
        if stopping():
            break
        end = run(due, now)
        due += INTERVAL_MS
        if end > due:
            count = (end - due - 1) // INTERVAL_MS + 1
            skip(due, count, "overrun")
            due += count * INTERVAL_MS


def absolute_path(value):
    path = Path(value)
    if not path.is_absolute():
        raise argparse.ArgumentTypeError("absolute path required")
    return path


class CodexSections(NamedTuple):
    owners: str
    journal: str
    paths: str
    events: str


def codex_sections(stage):
    return CodexSections(*(f"codex_{stage}_{part}" for part in CodexSections._fields))


CANDIDATE = codex_sections("candidate")
PRE_SEND = codex_sections("pre_send")
RESOLVE = codex_sections("resolve")


class PatrolTiming:
    sections = ("history", "turns", "mark", "roles", "prefix", "codex_history",
                "codex_recovery", "codex_anchor", "codex_resolve", "ledger_commit", "stage1_flush",
                *CANDIDATE, *PRE_SEND, *RESOLVE)

    def __init__(self):
        self.cpu_start = checked_ns(time.process_time_ns())
        self.active = True
        self.stats = {name: (0, 0, 0) for name in self.sections}

    def add(self, name, elapsed):
        count, total, longest = self.stats[name]
        self.stats[name] = count + 1, total + elapsed, max(longest, elapsed)

    def finish(self):
        result = dict(cpu_ms=checked_ns(time.process_time_ns(), self.cpu_start) // 1_000_000)
        for name, (count, total, longest) in self.stats.items():
            result[name] = dict(count=count, total_ms=total // 1_000_000, max_ms=longest // 1_000_000)
        return result


@dataclass
class CodexCandidate:
    rowid: int
    record: dict
    agent: dict
    bot: bool
    latest: tuple
    deadline: int

    def finish(self, log, stream, result, check=None):
        r = self.record
        if check:
            r.update(check)
        if result == "not_sent":
            r.update(action="none", effective="none", reason="codex_not_sent")
        elif result not in ("sent", "pending", "unknown", "failed", "race", "unmatched",
                            "duplicate", "changed", "expired", "unsafe_c", "limit"):
            r.update(action="none", effective="none", reason=result)
            result = "observe"
        r["result"] = result
        line = json.dumps(r, allow_nan=False)
        with log:
            changed = log.execute("""update decisions set action=?,reason=?,result=?
                where rowid=? and at_ms=? and session_id=? and epoch=? and updated_ms=?
                and reason='codex_checking'""", (r["action"], r["reason"], result, self.rowid,
                r["at_ms"], r["session_id"], r["epoch"], r["updated_ms"]))
            if changed.rowcount != 1:
                raise RuntimeError("observation changed")
        with measured("stage1_flush"), _stage_lock:
            print(line, file=stream, flush=True)


class CodexBatch:
    def __init__(self, owner, scheduled_ms, tick_ms, busy):
        self.owner, self.busy = owner, busy
        self.scheduled, self.tick = scheduled_ms, tick_ms
        self.items = []
        self.resolve = False
        self.expired = threading.Event()
        self.result = None
        self.failed = False

    def observe(self, log, row, record, agent, bot, latest, observed_ns):
        until = min(self.scheduled + INTERVAL_MS, latest[1] + 24*MINUTE)
        deadline = observed_ns + int(until - record["at_ms"])*1_000_000
        with log:
            rowid = log.execute(INSERT_DECISION, (*row[:7], "none", "codex_checking",
                                                 False, "observe")).lastrowid
        self.items.append(CodexCandidate(rowid, record, deepcopy(agent), bot, latest, deadline))

    @contextmanager
    def storage(self):
        state = self.owner.state
        path = state / "keeper.sqlite3"
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=rw", uri=True,
                                     factory=LedgerConnection)) as log, (
                state / "stage1.jsonl").open("a", encoding="utf-8") as stream:
            yield log, stream

    def cancel(self, worker=False):
        if self.items:
            with self.storage() as (log, stream), ExitStack() as stack:
                if worker:
                    stack.enter_context(codex_lock(self.owner.state, wait=True))
                while self.items:
                    self.items.pop(0).finish(log, stream, "codex_cancelled")

    def process(self, cli):
        owner = self.owner
        args, state, clock = owner.args, owner.state, owner.clock
        root = args.orca_dir or Path.home() / "Library/Application Support/Orca"
        directory = args.codex_dir or Path.home() / ".codex"
        path = root / "agent-session-domain.db"
        identity = path.stat()
        code = 0
        with self.storage() as (log, stream), closing(readonly(path)) as db, closing(
                readonly(root / "orchestration.db")) as org:
            if self.resolve:
                resolve_codex(log, db, directory, clock(), state_dir=state)
            while self.items:
                item = self.items[0]
                r = item.record
                guard = SendGuard(args.config, self.config, root, state, clock, self.scheduled,
                                  r["at_ms"], item.latest[1], owner.stopping, self.expired.is_set,
                                  item.deadline, identity)
                check = {}
                result = guard.hold() or codex_hold(log)
                if not result and not self.budget:
                    result = "limit"
                if not result:
                    try:
                        result = guard.attempt(log, db, org, cli, item.agent, r["epoch"],
                                               item.bot, item.latest, directory, check)
                    except BudgetExhausted:
                        result = "unknown" if check.get("reserved") else "codex_cancelled"
                    except PREFIX_ERRORS + (sqlite3.Error, AttributeError):
                        result = "unknown" if check.get("reserved") else "codex_evidence"
                    except BaseException:
                        if check.pop("reserved", False):
                            with codex_lock(state, wait=True):
                                self.items.pop(0).finish(log, stream, "unknown", check)
                        raise
                reserved = check.pop("reserved", False)
                if reserved:
                    self.budget -= 1
                if result in ("unknown", "pending", "unmatched", "race", "failed"):
                    code = 2
                with codex_lock(state, wait=True):
                    self.items.pop(0).finish(log, stream, result, check)
                if reserved and result != "not_sent":
                    resolve_codex(log, db, directory, clock(), state_dir=state)
                if cli.exhausted:
                    return 1
        return code

    def run(self):
        try:
            self.measure()
        except BaseException:
            self.failed = True
        finally:
            try:
                self.cancel(worker=True)
            except BaseException:
                self.failed = True

    def measure(self):
        start = time.monotonic_ns()
        cli = Cli(self.owner.args.orca_cli)
        cli.calls, cli.elapsed_ns = self.used
        try:
            timing = PatrolTiming()
            token = _patrol.set(timing)
        except Exception:
            token = timing = None
        try:
            code = self.process(cli)
        finally:
            if token is not None:
                try:
                    _patrol.reset(token)
                except Exception:
                    timing = None
        self.result = dict(scheduled_ms=self.scheduled, tick_ms=self.tick, exit_code=code,
                           duration_ms=(time.monotonic_ns()-start)//1_000_000,
                           cli_calls=cli.calls-self.used[0], retries=cli.retries,
                           cli_ms=(cli.elapsed_ns-self.used[1])//1_000_000,
                           budget_exhausted=int(cli.exhausted))
        if timing is not None and timing.active:
            try:
                self.result["timing"] = timing.finish()
            except Exception:
                pass


class CodexOffpath:
    def __init__(self, args, state, clock, stopping):
        self.args, self.state, self.clock, self.stopping = args, state, clock, stopping
        self.thread = self.current = None

    def should_stop(self):
        return self.stopping() or (self.current is not None and self.current.failed)

    def begin(self, scheduled_ms, tick_ms, extra):
        if self.current:
            self.current.expired.set()
            if self.thread is None or not self.thread.is_alive():
                if self.current.failed:
                    raise RuntimeError("codex unavailable")
                extra["codex_offpath"] = self.current.result
                self.thread = self.current = None
        return CodexBatch(self, scheduled_ms, tick_ms, self.current is not None)

    def submit(self, batch, cli):
        batch.used = cli.calls, cli.elapsed_ns
        try:
            thread = threading.Thread(target=batch.run)
            thread.start()
        except (RuntimeError, OSError):
            batch.cancel()
            batch.result = dict(scheduled_ms=batch.scheduled, tick_ms=batch.tick, exit_code=1,
                                duration_ms=0, cli_calls=0, cli_ms=0, retries=0, budget_exhausted=0)
            thread = None
        self.current, self.thread = batch, thread

    def close(self):
        if self.current:
            self.current.expired.set()
            if self.thread is not None:
                self.thread.join()
            if self.current.failed:
                raise RuntimeError("codex unavailable")


class ScheduleLog:
    def __init__(self, args, state, clock, offpath=None):
        self.offpath = offpath
        self.settings_history = SettingsHistory()
        self.args = args
        self.state = state
        self.clock = clock

    def write(self, event, **fields):
        with (self.state / "schedule.jsonl").open("a", encoding="utf-8") as stream:
            print(json.dumps(dict(event=event, **fields)), file=stream, flush=True)

    def skip(self, scheduled_ms, count, reason):
        self.write("skip", scheduled_ms=scheduled_ms, count=count, reason=reason)

    def run(self, scheduled_ms, tick_ms):
        extra = {}
        batch = self.offpath.begin(scheduled_ms, tick_ms, extra) if self.offpath else None
        try:
            end, cli = self.patrol(scheduled_ms, tick_ms, batch, extra)
            if batch and "codex_submitted" in extra and not self.offpath.stopping():
                self.offpath.submit(batch, cli)
                batch = None
            return end
        finally:
            if batch:
                batch.cancel()

    def patrol(self, scheduled_ms, tick_ms, batch, extra):
        start = time.monotonic_ns()
        try:
            timing = PatrolTiming()
        except Exception:
            timing = None
        times = dict(scheduled_ms=scheduled_ms, tick_ms=tick_ms)
        self.write("start", **times)
        cli = Cli(self.args.orca_cli)
        try:
            token = _patrol.set(timing)
        except Exception:
            token = timing = None
        try:
            code = run_once(self.args, self.state, cli, self.clock,
                            settings_history=self.settings_history, **times,
                            **({"batch": batch} if batch else {}))
        finally:
            if token is not None:
                try:
                    _patrol.reset(token)
                except Exception:
                    if timing is not None:
                        timing.active = False
        end = self.clock()
        duration = time.monotonic_ns() - start
        if batch and code in (0, 2) and (batch.items or batch.resolve) and not self.offpath.stopping():
            extra["codex_submitted"] = len(batch.items)
        if timing is not None and timing.active:
            try:
                extra["timing"] = timing.finish()
            except Exception:
                pass
        self.write(
            "finish", **times, **extra, duration_ms=duration // 1_000_000, exit_code=code,
            cli_calls=cli.calls, cli_ms=cli.elapsed_ns // 1_000_000,
            retries=cli.retries, budget_exhausted=cli.exhausted,
        )
        return end, cli


def run_once(args, state, cli, clock, **times):
    try:
        config = load_config(args.config)
    except (ValueError, OSError):
        print("invalid configuration", file=sys.stderr)
        return 64
    home = Path.home()
    try:
        return tick(
            args.orca_dir or home / "Library/Application Support/Orca",
            state,
            config,
            cli,
            clock,
            args.claude_dir,
            args.claude_json,
            codex_dir=getattr(args, "codex_dir", None),
            **times,
        )
    except BlockingIOError:
        return 75
    except (
        BudgetExhausted,
        ValueError,
        OSError,
        sqlite3.Error,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
    ):
        print("cache-keeper: source or storage unavailable", file=sys.stderr)
        return 1


def wall_ms():
    return time.time_ns() // 1_000_000


def daemon(args, state):
    stopping = False

    def stop(signum, frame):
        nonlocal stopping
        stopping = True

    private_state(state)
    with (state / "daemon.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 75
        previous = signal.signal(signal.SIGTERM, stop)
        try:
            offpath = CodexOffpath(args, state, wall_ms, lambda: stopping)
            events = ScheduleLog(args, state, wall_ms, offpath)
            try:
                schedule(wall_ms, time.sleep, events.run, events.skip, offpath.should_stop)
            finally:
                stopping = True
                offpath.close()
        finally:
            signal.signal(signal.SIGTERM, previous)
    return 0


COST_PRICES = {
    "claude-opus-5-5": (400, 500, 800, 20, 2000),
    "claude-sonnet-5-5": (200, 250, 400, 10, 1000),
    "claude-sonnet-4-6": (300, 375, 600, 30, 1500),
    **{"claude-opus-" + v: (500, 625, 1000, 50, 2500) for v in ("5", "4-8", "4-7", "4-6")},
}


class CostRequest(NamedTuple):
    ns: int
    model: str
    tokens: tuple

    @property
    def price(self):
        return sum(n * rate for n, rate in zip(self.tokens, COST_PRICES[self.model]))


def cost_request(ns, message):
    usage = message["usage"]
    total = usage["cache_creation_input_tokens"]
    creation = usage.get("cache_creation", dict(ephemeral_5m_input_tokens=0,
                                                ephemeral_1h_input_tokens=0))
    request = CostRequest(ns, message["model"], (
        usage["input_tokens"], creation["ephemeral_5m_input_tokens"],
        creation["ephemeral_1h_input_tokens"], usage["cache_read_input_tokens"],
        usage["output_tokens"],
    ))

    if (any(type(n) is not int or n < 0 for n in (*request.tokens, total))
            or sum(request.tokens[1:3]) != total or request.model not in COST_PRICES):
        raise ValueError
    return request


HOUR_NS = 3600 * 10**9


def compact_costs(compact, upper, lower):
    def price(group):
        if not isinstance(group, (list, tuple)) or not group:
            raise ValueError
        return sum(cost_request(0, message).price for message in group)

    try:
        cost, next_upper, plain_lower = map(price, (compact, upper, lower))
    except (KeyError, TypeError, ValueError):
        return None, None, None, "cost_unknown"
    cheaper = cost + next_upper < plain_lower
    return cost, next_upper, plain_lower, None if cheaper else "not_cheaper"


def benefit(chain):
    first, last = chain[0], chain[-1]
    if last.ns - first.ns < HOUR_NS:
        return 0, 0
    count = sum(first.tokens[1:4])
    for prev, current in zip(chain, chain[1:]):
        if current.model != first.model or not 0 < current.ns - prev.ns < HOUR_NS:
            return 0, 0
        count = min(count, current.tokens[3])
    rates = COST_PRICES[last.model]
    return count, count * (rates[0] - rates[3])


WEEK = 7 * DAY_MS
NS = 10**6


def selected_journal(db, query, keys):
    for key in keys:
        yield from db.execute("select * from (" + query + ") where session_id=? and epoch=?", key)


def cost_journal(db, keys):
    groups = {key: ([], [], []) for key in keys}
    for i, query in enumerate((
        "select session_id,epoch,item_id,kind,message_role,root,hidden,turn_completed_at,"
        "payload_json,sequence from journal_items where kind='turn' or "
        "(root=1 and (kind='status' or (kind='message' and message_role='user'))) order by sequence",
        "select session_id,epoch,message_id,item_id,submitted_at,queued from journal_submission_attempts",
        "select session_id,epoch,message_id,payload_json from journal_send_receipts",
    )):
        # Do not fetch payloads for other providers or generations.
        for sid, epoch, *row in selected_journal(db, query, keys):
            if (sid, epoch) in groups:
                if i == 0:
                    try:
                        payload = json.loads(row[6], object_pairs_hook=unique_object)
                        body = payload.get("body") or {}
                        if not isinstance(body, dict):
                            raise ValueError
                    except PREFIX_ERRORS + (AttributeError,):
                        row[6] = None
                        groups[sid, epoch][i].append(row)
                        continue
                    row[6] = {name: body.get(name) for name in
                              ("userItemId", "typedBy", "from", "compaction", "command")}
                groups[sid, epoch][i].append(row)
    return groups


def cost_uid(tid):
    prefix, _, suffix = tid.removeprefix("legacy:claude:").partition(":")
    if not suffix or not tid.startswith("legacy:claude:") or not CLAUDE_ID.fullmatch(prefix):
        raise ValueError
    return prefix.lower()


def finite_number(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError
    return number


def cost_events(path, uid):
    events = []
    before = fingerprint(path.lstat())
    with regular_reader(path) as stream:
        if fingerprint(os.fstat(stream.fileno())) != before:
            raise ValueError
        for line in stream:
            row = json.loads(line, object_pairs_hook=unique_object, parse_constant=reject_nonfinite,
                             parse_float=finite_number)
            kind = row.get("type")
            if row.get("isSidechain") is True or kind not in ("user", "api-request", "assistant"):
                continue
            if kind == "user" and row.get("sourceToolAssistantUUID"):
                continue
            if row.get("isSidechain", False) is not False or row["sessionId"].lower() != uid:
                raise ValueError
            msg = row.get("message")
            if kind == "assistant" and isinstance(msg, dict):
                msg = {key: msg.get(key) for key in ("id", "model", "usage")}
            else:
                msg = None
            events.append((timestamp_ns(row["timestamp"]), kind, msg))
        if fingerprint(path.lstat()) != before:
            raise ValueError
    return events


def interval_requests(events, seen):
    if not events or events[0][1] != "user":
        raise ValueError
    requests = []
    start = mid = None
    last = events[0][0]
    for ns, kind, msg in events[1:]:
        if ns < last or kind == "user":
            raise ValueError
        if kind == "api-request":
            if start is not None and (mid is None or ns <= last):
                raise ValueError
            start, mid = ns, None
        else:
            if start is None or not isinstance(msg["id"], str) or not msg["id"]:
                raise ValueError
            request = cost_request(start, msg)
            if mid is None:
                mid = msg["id"]
                if mid in seen:
                    raise ValueError
                seen.add(mid)
                requests.append(request)
            elif mid != msg["id"] or requests[-1] != request:
                raise ValueError
        last = ns
    if mid is None:
        raise Incomplete
    return requests


class Incomplete(Exception):
    pass


def in_week(a, end):
    return a["cost_ms"] is not None and end - WEEK <= a["cost_ms"] < end


def cost_paths(directory, uids):
    paths = {}
    for project in (directory / "projects").iterdir():
        if stat.S_ISDIR(project.lstat().st_mode):
            for path in project.iterdir():
                if path.suffix == ".jsonl" and path.stem in uids:
                    if path.stem in paths or not stat.S_ISREG(path.lstat().st_mode):
                        paths[path.stem] = None
                    else:
                        paths[path.stem] = path
    return paths


def observation_limit(rows, journal, end):
    # The first completion after the last booked wake closes the old week's
    # attribution, whether that completion was ordinary use or another wake.
    targets = [a for a in rows if in_week(a, end)]
    if not targets or any(a["result"] != "sent" for a in targets):
        return None
    wanted = {a["turn_id"] for a in targets}
    turns = [row for row in journal[0] if row[1] == "turn" and row[3]]
    indices = [i for i, turn in enumerate(turns) if turn[0] in wanted]
    if len(indices) == len(targets) and indices[-1]+1 < len(turns):
        return turns[indices[-1]+1][5]


def journal_evidence(journal, bound):
    if bound is None:
        return journal
    items, submissions, receipts = journal
    last = next((r[7] for r in items if r[1] == "turn" and r[5] == bound), None)
    if last is None:
        return journal
    scope = [r for r in items if r[7] <= last]
    ids = {r[0] for r in scope}
    refs = {r[6].get("userItemId") for r in scope if r[1] == "turn" and r[6]}
    for row in items:
        if row[7] > last and (row[0] in ids or
                              (row[1] == "turn" and row[6] and row[6].get("userItemId") in refs)):
            scope.append(row)
    submissions = [r for r in submissions if r[1] in ids or r[2] is None or r[2] <= bound]
    ops = {r[0] for r in submissions}
    return scope, submissions, [r for r in receipts if r[0] in ops]


def relevant_attempts(attempts, end, limits):
    for a in attempts:
        bound = limits.get((a["session_id"], a["epoch"]))
        if (bound is None or a["cost_ms"] is None or a["cost_ms"] < end
                or a["cost_ms"] <= bound):
            yield a


def measure_cost(attempts, db, directory, end, now, limits=None):
    groups = defaultdict(list)
    for a in attempts:
        if a["cost_ms"] is None or a["cost_ms"] <= now:
            groups[a["session_id"], a["epoch"]].append(a)
    with db:
        db.execute("begin")
        version = db.execute("pragma data_version").fetchone()
        journal = cost_journal(db, groups)
    if limits is None:
        limits = {}
    uids = {}
    for key, rows in groups.items():
        limits[key] = observation_limit(rows, journal[key], end)
        groups[key] = list(relevant_attempts(rows, end, limits))
        for a in rows:
            if in_week(a, end):
                try:
                    uids[key] = cost_uid(a["cost_anchor"])
                except (AttributeError, ValueError):
                    pass
                break
    owners = Counter(uids.values())
    try:
        paths = cost_paths(directory, owners) if owners else {}
    except OSError:
        paths = {}
    result = dict(wake=0, saved=0, chains=0, undelivered=0, measured=0,
                  waiting=False, reasons=Counter(), unknown=0, tokens={}, saved_tokens=0, crossing=0)
    for key, rows in groups.items():
        count = sum(in_week(a, end) for a in rows)
        if not count:
            continue
        try:
            if any(a["result"] in ("pending", "unknown") for a in rows):
                raise Incomplete
            uid = uids[key]
            if owners[uid] != 1 or paths[uid] is None:
                raise ValueError
            partial = dict(result, tokens={}, measured=0, undelivered=0)
            measure_group(rows, journal[key], paths[uid], end, now, partial)
            for model, counts in partial["tokens"].items():
                totals = result["tokens"].setdefault(model, [0]*5)
                for j, n in enumerate(counts):
                    totals[j] += n
            for field in ("measured", "undelivered"):
                result[field] += partial[field]
            for field in ("chains", "wake", "saved", "saved_tokens", "crossing"):
                result[field] = partial[field]
        except (Incomplete, OSError, KeyError, json.JSONDecodeError):
            result["waiting"] |= now < end + DAY_MS
            result["reasons"]["incomplete"] += count
        except PREFIX_ERRORS + (AttributeError,):
            result["reasons"]["invalid"] += count
        else:
            continue
        result["unknown"] += count
    if db.execute("pragma data_version").fetchone() != version:
        with db:
            db.execute("begin")
            fresh = cost_journal(db, groups)
            if any(journal_evidence(journal[key], limits[key]) != journal_evidence(fresh[key], limits[key])
                   for key in groups):
                raise BlockingIOError
    if result["unknown"]:
        for field in ("wake", "saved", "chains", "tokens", "saved_tokens", "crossing"):
            result[field] = None
    return result


def deliveries(items, submissions, receipts, rows, end, now):
    users, turns, references, operations, aliases = (defaultdict(list) for _ in range(5))
    timeline, marks = [], []
    for item, kind, role, root, hidden, completed, body, seq in items:
        if kind == "message" and role == "user" and root:
            users[item].append((seq, hidden, body))
        elif kind == "status" and root and not hidden and (body or {}).get("compaction") is not None:
            marks.append(seq)
        elif kind == "turn":
            ref = (body or {}).get("userItemId")
            references[ref].append(item)
            if root:
                turns[item].append(len(timeline))
                timeline.append((item, completed, ref, seq, hidden))
    submitted_items = Counter(row[1] for row in submissions)
    for op, item, submitted, queued in submissions:
        operations[op].append((item, submitted, queued))
    for op, payload in receipts:
        alias = json.loads(payload, object_pairs_hook=unique_object).get("providerItemId")
        if alias:
            aliases[op].append(alias)
    original_users = {item: tuple(entries) for item, entries in users.items()}
    for op, entries in operations.items():
        if len(aliases[op]) > 1:
            raise ValueError
        for item, _, _ in entries:
            for alias in aliases[op]:
                if alias != item:
                    users[alias].extend(original_users.get(item, ()))
    # Follow the chain backwards from the week's anchors. An unrelated earlier
    # chain may have been unmeasurable without affecting this one.
    by_turn = defaultdict(list)
    for a in rows:
        if a["cost_ms"] is None:
            continue
        if a["turn_id"]:
            by_turn[a["turn_id"]].append(a)
        elif a["op"] and len(operations[a["op"]]) == 1:
            item = operations[a["op"]][0][0]
            for ref in {item, *aliases[a["op"]]}:
                if len(references[ref]) == 1:
                    by_turn[references[ref][0]].append(a)
    frontier = [a["cost_anchor"] for a in rows if in_week(a, end)]
    needed = set()
    while frontier:
        tid = frontier.pop()
        if tid not in needed:
            needed.add(tid)
            frontier.extend(a["cost_anchor"] for a in by_turn[tid])
    wakes, absent, ignored = {}, [], set()
    for a in rows:
        if a["cost_ms"] is None:
            if a["result"] in ("pending", "unknown"):
                raise Incomplete
            continue
        if a["cost_ms"] < end-WEEK and a["cost_anchor"] not in needed:
            continue
        op = a["op"]
        if not operations[op] or not turns[a["cost_anchor"]] or a["cost_done_ms"] is None:
            raise Incomplete
        (item, submitted, queued), = operations[op]
        if submitted_items[item] != 1:
            raise ValueError
        if not users[item]:
            raise Incomplete
        (seq, hidden, body), = users[item]
        if body is None:
            raise Incomplete
        if (not op or hidden or body.get("typedBy") is not None or body.get("from") is not None
                or queued not in (0, 1) or len(aliases[op]) > 1
                or not 0 < a["cost_ms"] <= submitted <= a["cost_done_ms"] <= now):
            raise ValueError
        anchor, = turns[a["cost_anchor"]]
        if timeline[anchor][1] > a["cost_ms"] or seq <= timeline[anchor][3]:
            raise ValueError
        matches = [t for ref in {item, *aliases[op]} for t in references[ref]]
        if a["result"] == "sent":
            if not matches:
                raise Incomplete
            if queued or a["delivery"] != "admitted_submitted" or matches != [a["turn_id"]]:
                raise ValueError
        elif a["result"] not in ("failed", "race"):
            raise ValueError
        if not matches:
            if queued:
                raise Incomplete
            if item in ignored:
                raise ValueError
            ignored.add(item)
            absent.append((anchor, a))
            continue
        tid, = matches
        index, = turns[tid]
        if index <= anchor or tid in wakes or (index != anchor + 1 and a["result"] == "sent"):
            raise ValueError
        wakes[tid] = (a, submitted)
    inputs = sorted(seq for item, entries in original_users.items() if item not in ignored
                    for seq, _, _ in entries)
    return timeline, users, inputs, wakes, absent, marks


def measure_group(rows, journal, path, end, now, result):
    timeline, users, inputs, wakes, absent, marks = deliveries(*journal, rows, end, now)
    uid = cost_uid(next(a["cost_anchor"] for a in rows if in_week(a, end)))
    events = cost_events(path, uid)
    seen = set()
    pos = 0
    chain = []
    stops = {}
    owner = None
    baseline = False
    targets = {a["cost_anchor"] for a in rows if in_week(a, end)}
    targets.update(t for t, (a, _) in wakes.items() if in_week(a, end))
    first = next(i for i, t in enumerate(timeline) if t[0] in targets)
    while first and timeline[first][0] in wakes:
        first -= 1
    last = max(i for i, t in enumerate(timeline) if t[0] in targets)
    previous = timeline[first-1][1] if first else 0
    while pos < len(events) and events[pos][0] <= previous * NS:
        pos += 1
    for i in range(first, len(timeline)):
        tid, completed, ref, seq, hidden = timeline[i]
        if i > last and not absent:
            if not owner or (pos < len(events) and events[pos][0] >= chain[-1].ns + HOUR_NS):
                break
        if completed is None or completed > now or not users[ref]:
            raise Incomplete
        (user_seq, user_hidden, body), = users[ref]
        if body is None:
            raise Incomplete
        before = timeline[i-1][3] if i else -1
        if inputs[bisect_right(inputs, before):bisect_right(inputs, seq)] != [user_seq]:
            raise ValueError
        if (hidden or user_hidden or user_seq >= seq or cost_uid(tid) != uid
                or not previous < completed <= now):
            raise ValueError
        stop = pos
        while stop < len(events) and events[stop][0] <= completed * NS:
            stop += 1
        if stop == pos:
            raise Incomplete
        requests = interval_requests(events[pos:stop], seen)
        stops[i] = stop
        compact = (body.get("command") or {}).get("name") == "compact"
        if compact or (i and bisect_right(marks, seq) != bisect_right(marks, timeline[i-1][3])):
            chain = []
            baseline = False
        if tid in wakes:
            a, submitted = wakes[tid]
            if events[pos][0] < submitted * NS or compact:
                raise ValueError
            current = in_week(a, end)
            if current:
                if not owner:
                    result["chains"] += 1
                result["measured"] += 1
                for q in requests:
                    result["wake"] += q.price
                    totals = result["tokens"].setdefault(q.model, [0]*5)
                    for j, n in enumerate(q.tokens):
                        totals[j] += n
            if owner and not current:
                result["crossing"] += 1
            owner = current
            chain.extend(requests)
        else:
            if owner:
                if requests[0].ns >= end * NS:
                    result["crossing"] += 1
                if baseline:
                    count, saved = benefit(chain + requests[:1])
                    result["saved_tokens"] += count
                    result["saved"] += saved
            owner = False
            baseline = not compact
            chain = [] if compact else requests[-1:]
        pos, previous = stop, completed
    for anchor, a in absent:
        if not in_week(a, end):
            continue
        stop = stops[anchor]
        if stop < len(events) and events[stop][0] <= a["cost_done_ms"] * NS:
            raise ValueError
        result["undelivered"] += 1
    if absent and (pos < len(events) or inputs[-1] > timeline[-1][3]):
        raise Incomplete
    if owner:
        expiry = chain[-1].ns + HOUR_NS
        orphan = inputs[-1] > timeline[-1][3] and pos == len(events)
        if orphan or now * NS < expiry or (pos < len(events) and events[pos][0] < expiry):
            raise Incomplete


# Keep the standalone -IB entry point independent of the measurement CLI.
UUID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
ROLLOUT = re.compile(r"rollout-[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}-[0-9]{2}-[0-9]{2}-("
                     + UUID + r")\.jsonl")


def rollouts(directory, depth=0):
    with os.scandir(directory) as entries:
        for entry in entries:
            if depth < 3:
                if (re.fullmatch(r"[0-9]{4}" if depth == 0 else r"[0-9]{2}", entry.name)
                        and entry.is_dir(follow_symlinks=False)):
                    yield from rollouts(entry.path, depth + 1)
            elif match := ROLLOUT.fullmatch(entry.name):
                info = entry.stat(follow_symlinks=False)
                yield match[1], Path(entry.path)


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



START = re.compile(rb',"turn_attribution":{"turn_id":"([a-zA-Z0-9_-]+)"(?=[,}])')
FINISH = re.compile(rb',"root_turn_id":"([a-zA-Z0-9_-]+)","turn_id":"\1"(?=[,}])')


class CodexRequest(NamedTuple):
    ms: int
    i: int
    c: int
    w: int
    o: int


def codex_events(stream, now):
    result = {}
    active = previous = None
    end = 0
    for line in stream:
        if not line.endswith(b"\n"):
            raise Incomplete
        head = HEADER.match(line)
        if not head:
            raise ValueError
        if head[2] != b"event_msg":
            continue
        event = EVENT.match(line, head.end())
        if not event or event[1] == b"turn_aborted":
            raise ValueError
        kind = event[1]
        if kind not in (b"task_started", b"task_complete", b"token_count"):
            continue
        ms = timestamp_ns(head[1].decode("ascii")) // NS
        if not 0 < ms <= now:
            raise ValueError
        if kind == b"task_started":
            match = START.match(line, event.end())
            if active or not match or ms < end:
                raise ValueError
            active = match[1].decode("ascii")
            if active in result:
                raise ValueError
            start, requests = ms, []
        elif kind == b"task_complete":
            match = FINISH.match(line, event.end())
            if not match or match[1].decode("ascii") != active or not requests or ms < requests[-1].ms:
                raise ValueError
            result[active] = (start, ms, tuple(requests))
            end, active = ms, None
        else:
            usage = TOKEN.match(line, event.end())
            if not usage:
                raise ValueError
            values = tuple(map(int, usage.groups()))
            total, last = values[:6], values[6:]
            for i, c, w, o, q, t in (total, last):
                if not i or c+w > i or q > o or t != i+o or t >= 2**63:
                    raise ValueError
            if previous and previous[1:] == (total, last):
                continue
            prior = previous[1] if previous else (0,)*6
            if (not active or ms < start or previous and ms <= previous[0]
                    or tuple(x-y for x, y in zip(total, prior)) != last):
                raise ValueError
            requests.append(CodexRequest(ms, *last[:4]))
            previous = ms, total, last
    if active:
        raise Incomplete
    return result


def codex_journal(db, key):
    items = db.execute("""
        select item_id,kind,message_role,root,hidden,turn_completed_at,
          json_extract(payload_json,'$.body.userItemId'),
          json_type(payload_json,'$.body.typedBy') not in ('null'),
          json_type(payload_json,'$.body.from') not in ('null'),
          json_extract(payload_json,'$.body.command.name')='compact',
          json_type(payload_json,'$.body.compaction') not in ('null'),sequence,provider_turn_id
        from journal_items where session_id=? and epoch=? and
        (kind='turn' or (root=1 and (kind='status' or (kind='message' and message_role='user'))))
        order by sequence""", key).fetchall()
    messages = db.execute("""select distinct turn_item_id,codex_thread_id,codex_turn_id
        from journal_items where session_id=? and epoch=? and root=1 and hidden=0
        and kind='message' and (codex_thread_id is not null or codex_turn_id is not null)""",
                          key).fetchall()
    submissions = db.execute("""select message_id,item_id,submitted_at,queued from
        journal_submission_attempts where session_id=? and epoch=?""", key).fetchall()
    receipts = db.execute("""select message_id,json_object('providerItemId',
        json_extract(payload_json,'$.providerItemId')) from journal_send_receipts
        where session_id=? and epoch=?""", key).fetchall()
    return items, messages, submissions, receipts


class CodexFiles:
    def __init__(self, directory):
        self.directory = directory
        self.paths = None
        self.loaded = {}

    def read(self, uid, now, *, sections=None):
        if self.paths is None:
            root = self.directory / "sessions"
            if not stat.S_ISDIR(root.lstat().st_mode):
                raise ValueError
            self.paths = defaultdict(list)
            with measured(sections, "paths"):
                for thread, path in rollouts(root):
                    self.paths[thread].append(path)
        if not self.paths[uid]:
            raise Incomplete
        path, = self.paths[uid]
        if uid not in self.loaded:
            before = path.lstat()
            if before.st_nlink != 1 or not stat.S_ISREG(before.st_mode):
                raise ValueError
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
                if fingerprint(before) != fingerprint(os.fstat(stream.fileno())):
                    raise BlockingIOError
                with measured(sections, "events"):
                    events = codex_events(stream, now)
            self.loaded[uid] = fingerprint(before), events
        stamp, events = self.loaded[uid]
        if fingerprint(path.lstat()) != stamp:
            raise BlockingIOError
        return stamp, events


class CodexSeries:
    def __init__(self, db, files, key, now, *, sections=None):
        self.db, self.files, self.key, self.now = db, files, key, now
        self.sections = sections
        with measured(sections, "journal"):
            self.source = codex_journal(db, key)
        items, messages, submissions, receipts = self.source
        self.mapping = defaultdict(set)
        self.provider = {}
        self.threads = set()
        for item, thread, turn in messages:
            self.mapping[item].add((thread, turn))
        projected = []
        for item, kind, role, root, hidden, done, ref, typed, origin, cmd, mark, seq, turn in items:
            body = dict(userItemId=ref, typedBy=typed or None, **{"from": origin or None},
                        command={"name": "compact" if cmd else None}, compaction=mark or None)
            projected.append((item, kind, role, root, hidden, done, body, seq))
            if kind == "turn" and root and not hidden:
                if item in self.provider:
                    raise ValueError
                self.provider[item] = turn, done
        self.journal = projected, submissions, receipts

    def read(self, item):
        if not self.mapping[item]:
            raise Incomplete
        (uid, turn), = self.mapping[item]
        provider, done = self.provider[item]
        if (not turn or turn != provider or not re.fullmatch(UUID, uid)
                or any(other != item and (uid, turn) in pairs for other, pairs in self.mapping.items())):
            raise ValueError
        self.threads.add(uid)
        stamp, events = self.files.read(uid, self.now, sections=self.sections)
        start, end, requests = events[turn]
        if not done or not end <= done <= self.now:
            raise Incomplete
        return uid, turn, stamp, start, requests

    def verify(self):
        with measured(self.sections, "journal"):
            source = codex_journal(self.db, self.key)
        if self.source != source:
            raise BlockingIOError
        for uid in self.threads:
            with measured(self.sections, "owners"):
                owners = self.db.execute("""select distinct session_id,epoch from journal_items
                where kind='message' and root=1 and hidden=0 and codex_thread_id=?""", (uid,))
                rows = owners.fetchall()
            if rows != [self.key]:
                raise ValueError
            self.files.read(uid, self.now, sections=self.sections)


@measured("codex_recovery")
def recovered_codex(log, db, sid, epoch, now):
    cursor = log.execute("""select a.*,w.state from attempts a left join codex_wakes w
        using(session_id,epoch,updated_ms) where a.session_id=? and a.epoch=?
        and a.provider='codex' and a.result in ('race','failed')""", (sid, epoch))
    names = [column[0] for column in cursor.description]
    attempts = [dict(zip(names, row)) for row in cursor]
    if not attempts:
        return set()
    series = CodexSeries(db, None, (sid, epoch), now)
    found = set()
    for a in attempts:
        timeline, users, inputs, wakes, absent, _ = deliveries(
            *series.journal, [a], a["cost_ms"]+1, now)
        if absent:
            if a["state"] != "undelivered":
                raise Incomplete
            continue
        tid, = wakes
        if tid in found or a["state"] == "undelivered":
            raise ValueError
        dedicated_turn(timeline, users, inputs, tid)
        found.add(tid)
    return found


def dedicated_turn(timeline, users, inputs, tid):
    index, = [i for i, row in enumerate(timeline) if row[0] == tid]
    _, completed, ref, seq, hidden = timeline[index]
    (user_seq, _, body), = users[ref]
    if (not completed or hidden or not index or body["command"]["name"] == "compact"
            or [v for v in inputs if timeline[index-1][3] < v <= seq] != [user_seq]):
        raise ValueError


@measured("codex_anchor")
def codex_anchor(db, files, sid, epoch, latest, now, *, sections=None):
    series = CodexSeries(db, files, (sid, epoch), now, sections=sections)
    item, completed = latest
    uid, turn, stamp, _, requests = series.read(item)
    if (series.provider[item][1] != completed
            or next(reversed(files.read(uid, now, sections=sections)[1])) != turn):
        raise ValueError
    series.verify()
    return uid, turn, stamp, requests[-1], series.source


def confirm_absence(series, timeline, users, inputs, index, a):
    # A later, independently accounted turn is compatible with non-delivery.
    uid, anchor, _, _, _ = series.read(a["cost_anchor"])
    events = series.files.read(uid, series.now, sections=series.sections)[1]
    order = list(events)
    following = order[order.index(anchor)+1:]
    if len(following) != len(timeline)-index-1 or inputs and inputs[-1] > timeline[-1][3]:
        raise Incomplete
    for expected, row in zip(following, timeline[index+1:]):
        item = row[0]
        dedicated_turn(timeline, users, inputs, item)
        thread, turn, _, start, _ = series.read(item)
        if uid != thread or expected != turn or start <= a["cost_done_ms"]:
            raise Incomplete


def codex_delivery(db, directory, a, now, files=None, *, sections=None):
    series = CodexSeries(db, files or CodexFiles(directory), (a["session_id"], a["epoch"]), now,
                         sections=sections)
    timeline, users, inputs, wakes, absent, marks = deliveries(
        *series.journal, [a], a["cost_ms"]+1, now)
    uid, anchor, _, _, _ = series.read(a["cost_anchor"])
    if absent:
        confirm_absence(series, timeline, users, inputs, absent[0][0], a)
        requests = ()
    else:
        tid, = wakes
        dedicated_turn(timeline, users, inputs, tid)
        thread, turn_id, _, start, requests = series.read(tid)
        order = list(series.files.read(uid, now, sections=sections)[1])
        if thread != uid or start < wakes[tid][1]:
            raise ValueError
        expected = order[order.index(anchor):order.index(turn_id)+1]
        ids = [row[0] for row in timeline]
        observed = ids[ids.index(a["cost_anchor"]):ids.index(tid)+1]
        if len(expected) != len(observed):
            raise Incomplete
        for item, event in zip(observed, expected):
            if series.read(item)[:2] != (uid, event):
                raise ValueError
    series.verify()
    return requests


def reserve_codex(log, key):
    log.execute("""insert into codex_wakes(session_id,epoch,updated_ms,seq,state)
        select ?,?,?,coalesce(max(seq),0)+1,'pending' from codex_wakes""", key)
    return log.execute("select seq from codex_wakes where state='pending'").fetchone()[0]


def confirm_not_sent(log, key, seq, now):
    with log:
        log.execute("begin immediate")
        attempt = log.execute("""update attempts set result='not_sent'
            where session_id=? and epoch=? and updated_ms=? and provider='codex'
            and result='unknown' and request is null and op is null and delivery is null
            and turn_id is null""", key)
        wake = log.execute("""update codex_wakes set state='undelivered',decided_ms=?,
            first_input=null,first_cached=null,input_sum=null,cached_sum=null,stop=null
            where session_id=? and epoch=? and updated_ms=? and seq=? and state='pending'""",
                           (now, *key, seq))
        if attempt.rowcount != 1 or wake.rowcount != 1:
            raise RuntimeError("reservation changed")


def codex_hold(log):
    if log.execute("select 1 from codex_wakes where stop is not null and resumed_ms is null").fetchone():
        return "codex_cache_streak"
    if log.execute("""select 1 from attempts a left join codex_wakes w
            using(session_id,epoch,updated_ms) where a.provider='codex' and w.seq is null
            union all select 1 from codex_wakes where state='pending' limit 1""").fetchone():
        return "codex_pending"


@measured("codex_resolve")
def resolve_codex(log, db, directory, now, files=None, *, state_dir=None):
    pending = """select a.*,w.seq from codex_wakes w join attempts a
        using(session_id,epoch,updated_ms) where w.state='pending' and a.provider='codex'"""
    with closing(log.execute(pending)) as cursor:
        row = cursor.fetchone()
        if not row:
            return
        a = dict(zip((c[0] for c in cursor.description), row))
    amounts = (None,)*4
    try:
        if a["result"] not in ("sent", "failed", "race"):
            raise Incomplete
        requests = codex_delivery(db, directory, a, now, files, sections=RESOLVE)
        state = "undelivered"
        if requests:
            first = requests[0]
            amounts = first.i, first.c, sum(q.i for q in requests), sum(q.c for q in requests)
            state = "hit" if first.c else "miss"
    except PREFIX_ERRORS + (Incomplete, sqlite3.Error, AttributeError):
        if now < a["cost_ms"] + 10*MINUTE:
            return
        state = "unknown"
    with ExitStack() as stack:
        if state_dir is not None:
            try:
                stack.enter_context(codex_lock(state_dir))
            except BlockingIOError:
                return
        stack.enter_context(log)
        log.execute("begin immediate")
        if log.execute(pending).fetchone() != row:
            return
        previous = log.execute("""select state from codex_wakes where seq<?
            and seq>(select coalesce(max(seq),0) from codex_wakes where resumed_ms is not null)
            and state<>'undelivered' order by seq desc limit 1""", (a["seq"],)).fetchone()
        stop = None
        failures = ("miss", "unknown")
        if state in failures and previous and previous[0] in failures:
            stop = "codex_cache_streak"
        changed = log.execute("""update codex_wakes set state=?,first_input=?,first_cached=?,
            input_sum=?,cached_sum=?,decided_ms=?,stop=? where seq=? and state='pending'""",
                              (state, *amounts, now, stop, a["seq"])).rowcount
    if changed and stop:
        print("cache-keeper: codex_cache_streak", file=sys.stderr)


def resume_codex(args, path):
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=rw", uri=True, timeout=0)) as log, log:
        log.execute("begin immediate")
        if (load_config(args.config).get("codex_send") is not False
                or log.execute("select 1 from codex_wakes where state='pending'").fetchone()
                or log.execute("""select seq from codex_wakes where stop='codex_cache_streak'
                    and resumed_ms is null""").fetchall() != [(args.resume_codex_cache,)]):
            raise ValueError
        log.execute("update codex_wakes set resumed_ms=? where seq=?", (wall_ms(), args.resume_codex_cache))
    return 0


def codex_prices(size):
    return (800, 40, 1000, 4000) if size <= 272000 else (1600, 80, 2000, 6000)


def codex_saving(chain, use):
    prior = chain[0]
    if use.ms - prior.ms < 30*MINUTE:
        return 0, 0
    if any(not 0 < b.ms-a.ms < 30*MINUTE for a, b in zip(chain, chain[1:]+[use])):
        return 0, 0
    n = min(prior.i, use.c, *(q.c for q in chain[1:]))
    normal, read, _, _ = codex_prices(use.i)
    return n, n*(normal-read)


def measure_codex_group(series, rows, end, now):
    timeline, users, inputs, wakes, absent, marks = deliveries(*series.journal, rows, end, now)
    result = Counter()
    tokens = {}
    targets = {a["cost_anchor"] for a in rows if in_week(a, end)}
    targets.update(t for t, (a, _) in wakes.items() if in_week(a, end))
    indices = [i for i, t in enumerate(timeline) if t[0] in targets]
    if not indices:
        raise Incomplete
    first = indices[0]
    while first and timeline[first][0] in wakes:
        first -= 1
    chain = []
    owner = False
    previous = None
    for index in range(first, len(timeline)):
        if index > indices[-1] and not owner:
            break
        if index > indices[-1] and owner:
            events = series.files.read(uid, now)[1]
            after = list(events)[list(events).index(turn)+1:]
            if after and events[after[0]][0] >= requests[-1].ms+30*MINUTE:
                owner = False
                break
        item, completed, ref, seq, hidden = timeline[index]
        before = timeline[index-1][3] if index else -1
        if not completed or not users[ref]:
            raise Incomplete
        (user_seq, user_hidden, body), = users[ref]
        if (hidden or user_hidden or not before < user_seq < seq or
                inputs[bisect_right(inputs, before):bisect_right(inputs, seq)] != [user_seq]
                or index and completed <= timeline[index-1][1]):
            raise ValueError
        uid, turn, _, start, requests = series.read(item)
        compact = body["command"]["name"] == "compact"
        if previous:
            thread, prior = previous
            if uid == thread:
                events = list(series.files.read(uid, now)[1])
                if events.index(turn) != events.index(prior)+1:
                    raise ValueError
            if uid != thread or bisect_right(marks, seq) != bisect_right(marks, before):
                chain = []
        if compact:
            chain = []
        if item in wakes:
            a, submitted = wakes[item]
            if start < submitted or compact or not previous:
                raise ValueError
            current = in_week(a, end)
            if current:
                result["chains"] += not owner
                result["measured"] += 1
                for q in requests:
                    normal, read, write, output = codex_prices(q.i)
                    result["wake"] += (q.i-q.c-q.w)*normal + q.c*read + q.w*write + q.o*output
                    totals = tokens.setdefault("standard" if q.i <= 272000 else "long", [0]*4)
                    for j, n in enumerate(q[1:]):
                        totals[j] += n
            if owner and not current:
                result["crossing"] += 1
            owner = current
            if chain:
                chain.extend(requests)
        else:
            if owner:
                result["crossing"] += requests[0].ms >= end
                if chain:
                    n, saved = codex_saving(chain, requests[0])
                    result["saved_tokens"] += n
                    result["saved"] += saved
            owner = False
            chain = [] if compact else [requests[-1]]
        previous = uid, turn
    if owner:
        events = series.files.read(uid, now)[1]
        if (now < requests[-1].ms+30*MINUTE or next(reversed(events)) != turn
                or inputs and inputs[-1] > seq):
            raise Incomplete
    for index, a in absent:
        if in_week(a, end):
            confirm_absence(series, timeline, users, inputs, index, a)
            result["undelivered"] += 1
    series.verify()
    return result, tokens


def measure_codex_cost(attempts, db, directory, end, now):
    files = CodexFiles(directory)
    groups = defaultdict(list)
    for a in attempts:
        groups[a["session_id"], a["epoch"]].append(a)
    result = dict(wake=0, saved=0, chains=0, undelivered=0, measured=0, waiting=False,
                  reasons=Counter(), unknown=0, tokens={}, saved_tokens=0, crossing=0)
    checked = []
    for key, rows in groups.items():
        count = sum(in_week(a, end) for a in rows)
        try:
            series = CodexSeries(db, files, key, now)
            values, tokens = measure_codex_group(series, rows, end, now)
            if values["measured"] + values["undelivered"] != count:
                raise Incomplete
            checked.append(series)
        except BlockingIOError:
            raise
        except (Incomplete, KeyError, OSError):
            result["waiting"] |= now < end + DAY_MS
            result["reasons"]["incomplete"] += count
        except PREFIX_ERRORS + (AttributeError,):
            result["reasons"]["invalid"] += count
        else:
            for field, value in values.items():
                result[field] += value
            for band, counts in tokens.items():
                totals = result["tokens"].setdefault(band, [0]*4)
                for j, n in enumerate(counts):
                    totals[j] += n
            continue
        result["unknown"] += count
    for series in checked:
        series.verify()
    if result["unknown"]:
        for field in ("wake", "saved", "chains", "tokens", "saved_tokens", "crossing"):
            result[field] = None
    return result


def report_base(week, provider="claude"):
    return dict(provider=provider, week=week, end=week+WEEK,
                rule="codex-astra-30m-v1" if provider == "codex" else "claude-2026-12-18",
                unit="1e-8 USD", partial=False, reservations=0, measured=0, undelivered=0,
                unknown=0, chains=0, tokens={}, saved_tokens=0, crossing=0, wake=0, saved=0,
                status="empty", reasons={}, decided_ms=None, cost_late=None, stop=None,
                resumed_ms=None, manual=False)


def cost_snapshot(log, week, limits=None, provider="claude"):
    count, = log.execute("""select reservations from cost_weeks where provider=?
                           and week=? and status='open'""", (provider, week)).fetchone()
    previous = log.execute("""select status from cost_weeks
        where provider=? and week=?""", (provider, week-WEEK)).fetchone()
    first, = log.execute("select min(week) from cost_weeks where provider=?", (provider,)).fetchone()
    cursor = log.execute("""
        with targets as (
            select session_id,epoch,max(cost_done_ms) as terminal
            from attempts where provider=? and cost_ms>=? and cost_ms<? group by session_id,epoch
        )
        select a.session_id,a.epoch,a.updated_ms,a.result,a.request,a.op,a.delivery,a.turn_id,
               a.cost_ms,a.cost_anchor,a.cost_done_ms from targets t join attempts a
            on a.session_id=t.session_id and a.epoch=t.epoch
        where a.provider=? and (a.cost_ms is null or a.cost_ms < ? or a.cost_ms <= t.terminal+3600000)
        order by a.session_id,a.epoch,a.updated_ms""", (provider, week, week+WEEK, provider, week+WEEK))
    names = [c[0] for c in cursor.description]
    rows = list(relevant_attempts((dict(zip(names, row)) for row in cursor), week+WEEK, limits or {}))
    if count != sum(in_week(a, week+WEEK) for a in rows):
        raise ValueError
    if provider == "codex":
        for row in rows:
            if row["result"] != "not_sent":
                continue
            state = log.execute("""select state from codex_wakes where session_id=:session_id
                and epoch=:epoch and updated_ms=:updated_ms""", row).fetchone()
            if state != ("undelivered",) or any(row[field] is not None
                    for field in ("request", "op", "delivery", "turn_id")):
                raise ValueError
    return count, previous, first == week, rows


def weekly_cost(args, path, now, provider="claude"):
    with closing(readonly(path)) as log, log:
        log.execute("pragma busy_timeout=0")
        log.execute("begin")
        candidate = log.execute(OPEN_SQL, (provider,)).fetchone()
        latest = week_start(now)-WEEK
        if not candidate or candidate[0] > latest:
            existing = log.execute("""select report from cost_weeks
                where provider=? and week=?""", (provider, latest)).fetchone()
            return json.loads(existing[0]) if existing else report_base(latest, provider)
        week = candidate[0]
        if now < week + WEEK + 65*MINUTE:
            raise Incomplete
        snapshot = cost_snapshot(log, week, provider=provider)
    count, previous, partial, attempts = snapshot
    remaining = attempts
    skipped = 0
    if provider == "codex":
        remaining = [a for a in attempts if a["result"] != "not_sent"]
        skipped = count - sum(in_week(a, week+WEEK) for a in remaining)
    limits = {}
    root = args.orca_dir or Path.home() / "Library/Application Support/Orca"
    directory = args.claude_dir or Path.home() / ".claude"
    try:
        with ExitStack() as stack:
            if skipped == count and provider == "codex":
                values = measure_codex_cost([], None, directory, week+WEEK, now)
            else:
                db = stack.enter_context(closing(readonly(root / "agent-session-domain.db")))
                db.execute("pragma busy_timeout=0")
            if provider == "codex" and skipped < count:
                directory = args.codex_dir or Path.home() / ".codex"
                values = measure_codex_cost(remaining, db, directory, week+WEEK, now)
            elif provider == "claude":
                values = measure_cost(attempts, db, directory, week+WEEK, now, limits)
    except sqlite3.Error as error:
        if database_busy(error):
            raise BlockingIOError from error
        values = dict(waiting=now < week+WEEK+DAY_MS, wake=None, saved=None, unknown=count-skipped,
                      reasons={"source": count-skipped}, tokens=None, saved_tokens=None, crossing=None,
                      chains=None)
    if skipped:
        values["undelivered"] = values.get("undelivered", 0) + skipped
    snapshot = count, previous, partial, list(relevant_attempts(attempts, week+WEEK, limits))
    if values.pop("waiting"):
        raise Incomplete
    a, b = values["wake"], values["saved"]
    status = "unknown" if a is None else "over" if a > b else "under" if a < b else "equal"
    report = report_base(week, provider)
    report.update(values, reservations=count, partial=partial, status=status, manual=status=="equal")
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=rw", uri=True, timeout=0)) as log, log:
        log.execute("begin immediate")
        current = log.execute(OPEN_SQL, (provider,)).fetchone()
        if not current or current[0] != week or snapshot != cost_snapshot(log, week, limits, provider):
            raise BlockingIOError
        report.update(stop=stop_reason(log, week, status, provider), decided_ms=wall_ms(), cost_late=current[1])
        log.execute("""update cost_weeks set status=?, report=?, decided_ms=?, stop=?
            where provider=? and week=?""",
            (status, json.dumps(report), report["decided_ms"], report["stop"], provider, week))
    return report


def resume_cost(args, path):
    if not args.config or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", args.resume_cost):
        raise ValueError
    date = datetime.strptime(args.resume_cost, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    week = int(date.timestamp()) * 1000
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=rw", uri=True, timeout=0)) as log, log:
        log.execute("begin immediate")
        provider = args.cost_provider or "claude"
        flag = "codex_send" if provider == "codex" else "send"
        stopped = log.execute(STOP_SQL, (provider,)).fetchone()
        if not stopped or stopped[0] != week or load_config(args.config).get(flag) is not False:
            raise ValueError
        now = wall_ms()
        log.execute("""update cost_weeks set resumed_ms=?,report=json_set(report,'$.resumed_ms',?)
            where provider=? and week=?""", (now, now, provider, week))
    return 0


def database_busy(error):
    return getattr(error, "sqlite_errorcode", 0) & 255 in (5, 6) or "locked" in str(error)


def provider_report(args, path, now, provider):
    try:
        report = weekly_cost(args, path, now, provider)
        return report, 2 if report["status"] in ("over", "unknown") else 0
    except (BlockingIOError, Incomplete):
        code = 75
    except sqlite3.Error as error:
        code = 75 if database_busy(error) else 1
    except PREFIX_ERRORS + (AttributeError,):
        code = 1
    return dict(provider=provider, status="pending" if code == 75 else "error"), code


def cost_command(args, state):
    try:
        load_config(args.config)
    except (ValueError, OSError):
        if args.weekly_cost:
            return 64
        return 1
    try:
        path = state / "keeper.sqlite3"
        if not path.is_file():
            raise ValueError
        private_state(state)
        resume = args.resume_cost is not None or args.resume_codex_cache is not None
        with (state / ("tick.lock" if resume else "cost.lock")).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if resume:
                with codex_lock(state):
                    if args.resume_codex_cache is not None:
                        return resume_codex(args, path)
                    return resume_cost(args, path)
            now = wall_ms()
            with closing(readonly(path)) as log:
                mixed = log.execute("select 1 from cost_weeks where provider='codex' limit 1").fetchone()
            if mixed:
                report, left = provider_report(args, path, now, "claude")
                report["codex"], right = provider_report(args, path, now, "codex")
                print(json.dumps(report), flush=True)
                return next(code for code in (1, 2, 75, 0) if code in (left, right))
            report = weekly_cost(args, path, now)
        print(json.dumps(report), flush=True)
        return 2 if report["status"] in ("over", "unknown") else 0
    except (BlockingIOError, Incomplete):
        print("cache-keeper: cost pending", file=sys.stderr)
        return 75
    except sqlite3.Error as error:
        if database_busy(error):
            print("cache-keeper: cost busy", file=sys.stderr)
            return 75
    except PREFIX_ERRORS + (AttributeError,):
        pass
    print("cache-keeper: cost unavailable", file=sys.stderr)
    return 1


class KeeperParser(argparse.ArgumentParser):
    def error(self, message):
        if any(arg.split("=")[0] in ("--weekly-cost", "--resume-cost") for arg in sys.argv):
            message = "invalid cost arguments"
        super().error(message)


def main():
    os.umask(0o077)
    parser = KeeperParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--daemon", action="store_true")
    mode.add_argument("--weekly-cost", action="store_true")
    mode.add_argument("--resume-cost")
    mode.add_argument("--resume-codex-cache", type=int)
    parser.add_argument("--codex-dir", type=absolute_path)
    parser.add_argument("--cost-provider", choices=("claude", "codex"))
    parser.add_argument("--config", type=Path)
    parser.add_argument("--orca-cli", default=DEFAULT_CLI)
    parser.add_argument("--orca-dir", type=Path)
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--claude-dir", type=absolute_path)
    parser.add_argument("--claude-json", type=absolute_path)
    args = parser.parse_args()
    if args.cost_provider and args.resume_cost is None:
        return 64
    state = args.state_dir or Path.home() / ".local/state/cache-keeper"
    if args.weekly_cost or args.resume_cost is not None or args.resume_codex_cache is not None:
        return cost_command(args, state)
    if args.daemon:
        try:
            return daemon(args, state)
        except Exception:
            print("cache-keeper: daemon unavailable", file=sys.stderr)
            return 1
    return run_once(args, state, Cli(args.orca_cli), wall_ms)


if __name__ == "__main__":
    sys.exit(main())
