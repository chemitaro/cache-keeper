"""Local cache-keeper ticks. All timestamps are Unix milliseconds."""

import argparse
import fcntl
import json
import math
import os
import signal
import sqlite3
import subprocess
import sys
import time
import threading
from contextlib import ExitStack, closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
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
SETTLE_TIMEOUT_MS = 30 * MINUTE
DAY_MS = 86400000
DAILY_LIMIT = 24
DEFAULT_WINDOW = (53, 59)
WINDOWS = {"codex": (18, 24)}
DEFAULT_EXPIRY = 60 * MINUTE
EXPIRIES = {"codex": 30 * MINUTE}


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
    for name, kind in (("attempted_ms", "INTEGER"), ("previous_completed_ms", "INTEGER"), ("timing", "TEXT"),
                       ("arrived_ms", "INTEGER"), ("arrival_source", "TEXT"),
                       ("reply", "TEXT"), ("turn_started_ms", "INTEGER"),
                       ("turn_completed_ms", "INTEGER"), ("orca_only", "INTEGER NOT NULL DEFAULT 0"),
                       ("quota_day", "INTEGER"), ("cost_ms", "INTEGER"),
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
        SELECT t.item_id, t.turn_completed_at, t.sequence,
               CASE WHEN json_valid(u.payload_json)
                    THEN json_extract(u.payload_json,'$.body.command.name')='compact' END
        FROM journal_items t LEFT JOIN journal_items u
          ON u.session_id=t.session_id AND u.epoch=t.epoch
          AND u.item_id=json_extract(t.payload_json,'$.body.userItemId')
          AND u.kind='message' AND u.message_role='user'
        WHERE t.session_id=? AND t.epoch=? AND t.root=1 AND t.hidden=0
          AND t.kind='turn'
        ORDER BY t.sequence DESC
    """,
        (sid, epoch),
    )


def window_start(db, sid, epoch, turn, completed, provider):
    if provider in WINDOWS:
        return completed
    try:
        row = db.execute("""
            SELECT CASE WHEN json_valid(payload_json) THEN
                     CASE WHEN json_type(payload_json,'$.observedAt') IN ('integer','real')
                          THEN json_extract(payload_json,'$.observedAt') END END
            FROM journal_items WHERE session_id=? AND epoch=? AND turn_item_id=?
              AND root=1 AND hidden=0 AND kind='message' AND message_role='assistant'
            ORDER BY ordinal DESC LIMIT 1""", (sid, epoch, turn)).fetchone()
    except sqlite3.OperationalError as error:
        if "no such column" not in str(error):
            raise
        return completed
    return min(completed, timestamp(row[0]) or completed) if row else completed


@measured("history")
def history(log, db, sid, epoch, now, chat, provider=None):
    sent = {
        r[0]
        for r in log.execute(
            "select turn_id from attempts where session_id=? and epoch=? and result='sent'",
            (sid, epoch),
        )
    }
    work_ms = None
    with measured("turns"):
        for index, (turn, completed, sequence, compact) in enumerate(turns(db, sid, epoch)):
            if not isinstance(completed, (float, int)) or not math.isfinite(completed) or completed <= 0:
                return
            if index == 0:
                if not turn or sequence is None or int(completed) != completed:
                    return
                if db.execute("""select 1 from journal_items
                        where session_id=? and epoch=? and root=1 and hidden=0 and kind='turn'
                        and item_id<>? and (turn_completed_at>=? or sequence=?) limit 1""",
                        (sid, epoch, turn, completed, sequence)).fetchone():
                    return
                anchor = window_start(db, sid, epoch, turn, completed, provider) if completed <= now else completed
                chat.latest = (turn, completed, anchor)
                chat.completed = (now - anchor) / MINUTE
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


PROVIDERS = ("codex", "claude", "antigravity")


def policy(provider, config):
    options = config.get("providers", {}).get(provider, {})
    start, end = WINDOWS.get(provider, DEFAULT_WINDOW)
    return (options.get("enabled", True), options.get("interval_minutes", 5),
            options.get("start_minutes", start), options.get("end_minutes", end))


def due(provider, config, scheduled_ms):
    return scheduled_ms % (policy(provider, config)[1] * MINUTE) == 0


def controls(chat, choice, bounds):
    start, end = bounds
    if chat.exclude:
        return "excluded", "none"
    if chat.pulse:
        return "coord_pulse", "none"
    if (
        chat.always
        and not chat.paused
        and chat.state == "done"
        and chat.age is not None
        and start <= chat.age < end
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


def unique_object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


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


COMPACT_UNSAFE = {
    "role_changed", "role_unknown", "worker_unknown", "dispatch_unknown",
    "work_unknown", "recent_input", "input_unknown", "day_changed", "unsafe_c",
}
COMPACT_HOLDS = (COMPACT_UNSAFE - {"unsafe_c"}) | {
    "prefix_changed", "prefix_unknown", "api_expired", "api_unknown",
    "daily_limit",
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


def tick(root, state, config, cli, clock, *, scheduled_ms=None, tick_ms=None):
    if tick_ms is None:
        tick_ms = clock()
    private_state(state)
    with ExitStack() as stack:
        lock = stack.enter_context((state / "tick.lock").open("a"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        log = stack.enter_context(closing(ledger(state / "keeper.sqlite3")))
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
        pending = log.execute("""select session_id,epoch,updated_ms,request,op,delivery,attempted_ms
            from attempts where result in ('pending','unknown')""").fetchall()
        for sid, epoch, updated, request, op, delivery, attempted in pending:
            key = (sid, epoch, updated)
            if attempted is None:
                # Older ledgers only timestamped the decision made on the sending tick.
                attempted = log.execute(
                    """select min(at_ms) from decisions where session_id=? and epoch=? and updated_ms=?
                       and result in ('pending','unknown','unmatched') and reason != 'receipt_unknown'""",
                    key,
                ).fetchone()[0] or tick_ms
                with log:
                    log.execute("update attempts set attempted_ms=? where session_id=? and epoch=? and updated_ms=?",
                                (attempted, *key))
            result = "unknown"
            try:
                if op:
                    result = settle(log, db, cli, *key, request, op, delivery, clock, records=records)
                elif request:
                    cli("agent", "wait", request, "--timeout", "1")
            except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, AttributeError):
                pass
            if result in ("unknown", "pending", "unmatched") and (
                tick_ms - attempted >= SETTLE_TIMEOUT_MS or db.execute(
                    """select 1 from journal_items where session_id=? and epoch=? and kind='turn'
                       and root=1 and hidden=0 and turn_completed_at > ? and turn_completed_at <= ? limit 1""",
                    (sid, epoch, attempted, tick_ms),
                ).fetchone()
            ):
                with log:
                    log.execute("update attempts set result='unconfirmed' where session_id=? and epoch=? and updated_ms=?",
                                key)
            elif request and result != "sent":
                exit_code = 2
        try:
            reconcile_arrivals(log, db, tick_ms)
        except sqlite3.Error:
            print(json.dumps(dict(kind="reconcile_skipped", tick_ms=tick_ms)), file=records, flush=True)
        for a in agents["agents"]:
            if a["kind"] != "chat" or not isinstance(a.get("agent"), str) or not a["agent"]:
                continue
            if scheduled_ms is not None and config.get("providers") and not due(
                    a["agent"], config, scheduled_ms):
                continue
            a = dict(a)
            sid = a["orcaSessionId"]
            if sid in decisions.pending:
                decisions.flush()
            updated = a.get("updatedAt")
            now = clock()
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
            enabled, _, start, end = policy(a["agent"], config)
            window_ms = chat.latest[2] if chat.latest else None
            age = chat.completed if valid else None
            in_range = age is not None and start <= age < end
            warning = None
            inventory = active
            if chat.streak >= 26 and status == "done" and in_range:
                try:
                    inventory = workers(cli)
                    warning = "rechecked"
                except (OSError, ValueError, TypeError, KeyError):
                    warning = "unavailable"
                    inventory = {}
            problem = roles(org, inventory, a, chat)
            if warning == "unavailable" and not problem:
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
                choice = decide(window, start, config.get("idle", 180), end)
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
            control, effective = controls(window, choice, (start, end))
            if effective == "wake" and not enabled:
                control, effective = "provider_disabled", "none"
            if problem and effective == "wake":
                choice = Decision("none", problem)
                effective = "none"
            safety = "ok" if safe(chat.completed) else "unsafe_c"
            if warning == "unavailable":
                safety = "worker_unknown"
            check = {}
            sending = False
            if effective == "wake" and safety == "ok" and config.get("send") is True:
                if budget == 0:
                    result = "limit"
                else:
                    decisions.flush()
                    sending = True
                    try:
                        for retry in range(2):
                            result = send(log, db, cli, a, epoch, config, clock, check,
                                          org, sid in bots, chat.latest)
                            if result != "day_changed":
                                break
                    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, AttributeError):
                        result = "unknown"
                    if result in ("unknown", "pending", "unmatched", "race", "failed"):
                        exit_code = 2
                    if result in ("daily_limit", "day_changed", "role_changed",
                                  "role_unknown", "worker_unknown", "dispatch_unknown",
                                  "recent_input", "input_unknown"):
                        choice = Decision("none", result)
                        effective = "none"
                        result = "observe"
                    elif result not in ("changed", "duplicate", "expired", "unsafe_c"):
                        budget -= 1
            row = (now, sid, epoch, updated, chat.state, chat.age, chat.work,
                   *choice, False, result)
            if scheduled_ms is None:
                with log:
                    log.execute(INSERT_DECISION, row)
            hint = (
                compact_hint(cli, sid)
                if not config.get("send") and chat.state == "done" and not chat.paused
                else None
            )
            record = dict(
                tick_ms=tick_ms,
                at_ms=now,
                hint=hint,
                in_window=valid and start <= chat.age < end,
                session_id=sid,
                epoch=epoch,
                updated_ms=updated,
                state=chat.state,
                role=chat.role,
                provider=a["agent"],
                a=chat.work,
                window_clock="completed",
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
            if config.get("compact_observe") is True:
                trigger = compact_trigger(record)
                if trigger:
                    record["compact"] = compact_evaluation(
                        trigger, chat, epoch, problem, control, config,
                        compact_input_age(db, sid, epoch, now),
                    )
            line = json.dumps(record, allow_nan=False)
            if scheduled_ms is None:
                print(line, file=records, flush=True)
            else:
                decisions.pending[sid] = (row, line)
                if sending or len(decisions.pending) == 32:
                    decisions.flush()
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


def reply_class(db, sid, epoch, turn):
    # Return a category only, even when the assistant ignored the instruction.
    try:
        row = db.execute("""select case
                when json_array_length(payload_json,'$.body.blocks')=1
                 and json_extract(payload_json,'$.body.blocks[0].type')='text'
                 and trim(json_extract(payload_json,'$.body.blocks[0].text'),
                          char(9,10,13,32))='NO_REPLY' then 'no_reply' else 'other' end
            from journal_items where session_id=? and epoch=? and turn_item_id=?
              and root=1 and hidden=0 and kind='message' and message_role='assistant'
            order by sequence desc limit 1""", (sid, epoch, turn)).fetchone()
        return row[0] if row else "unknown"
    except sqlite3.Error:
        return "unknown"


def timestamp(value):
    return value if type(value) in (int, float) and math.isfinite(value) and value > 0 else None


def arrival_timing(provider, previous, started):
    if timestamp(previous) is None or started is None or started < previous:
        return "unknown"
    return "on_time" if started - previous <= EXPIRIES.get(provider, DEFAULT_EXPIRY) else "late"


@measured("reconcile")
def reconcile_arrivals(log, db, now):
    rows = log.execute("""select session_id,epoch,updated_ms,op,attempted_ms,provider,previous_completed_ms
        from attempts where result in ('failed','unconfirmed') and arrived_ms is null and op is not null
        and attempted_ms > ? and attempted_ms <= ?""", (now - DAY_MS, now)).fetchall()
    for sid, epoch, updated, op, attempted, provider, previous in rows:
        # A queued card can be submitted under a new operation ID. Only follow
        # one-to-one changes in the same event, never proximity in time.
        turns = db.execute("""
            with operations(id) as (
                select :op
                union
                select j.message_id from journal_events e join journal_submission_attempts j
                  on j.session_id=e.session_id and j.epoch=e.epoch
                 and j.message_id=json_extract(e.changes_json,'$.submissions[0]')
                where e.session_id=:sid and e.epoch=:epoch and e.saved_at>=:attempted
                  and json_valid(e.changes_json)
                  and json_array_length(e.changes_json,'$.cards')=1
                  and json_extract(e.changes_json,'$.cards[0]')=:op
                  and json_array_length(e.changes_json,'$.submissions')=1
                  and j.dispatch_state='accepted'
            )
            select json_extract(payload_json,'$.body.startedAt') from journal_items
            where session_id=:sid and epoch=:epoch and kind='turn' and root=1 and hidden=0
              and json_valid(payload_json) and json_extract(payload_json,'$.body.userItemId') in (
                select 'orca:' || id from operations
                union all
                select item_id from journal_submission_attempts
                where session_id=:sid and epoch=:epoch and message_id in operations
                union all
                select json_extract(payload_json,'$.providerItemId') from journal_send_receipts
                where session_id=:sid and epoch=:epoch and message_id in operations and json_valid(payload_json))
            limit 2""", dict(sid=sid, epoch=epoch, op=op, attempted=attempted)).fetchall()
        arrived = timestamp(turns[0][0]) if len(turns) == 1 else None
        if arrived is None or not attempted <= arrived <= now:
            continue
        with log:
            log.execute("""update attempts set arrived_ms=?,arrival_source='journal',timing=?
                where session_id=? and epoch=? and updated_ms=?""",
                (arrived, arrival_timing(provider, previous, arrived), sid, epoch, updated))


def settle(log, db, cli, sid, epoch, updated, request, op, delivery, clock, *, check=None, records=None):
    key = (sid, epoch, updated)
    dispatch = db.execute(
        """select dispatch_state from journal_submission_attempts
           where session_id=? and epoch=? and message_id=?""", (sid, epoch, op)
    ).fetchone()
    if dispatch and dispatch[0] == "rejected":
        with log:
            log.execute("update attempts set result='failed' where session_id=? and epoch=? and updated_ms=?", key)
        return "failed"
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
    turns = db.execute(
        """select t.item_id,json_extract(t.payload_json,'$.body.startedAt'),t.turn_completed_at
        from journal_items t left join journal_send_receipts r on r.session_id=t.session_id and r.epoch=t.epoch and r.message_id=?
        where t.session_id=? and t.epoch=? and t.kind='turn' and t.root=1 and t.hidden=0
        and t.turn_completed_at is not null and json_extract(t.payload_json,'$.body.userItemId')
            in (?,json_extract(r.payload_json,'$.providerItemId'))""",
        (op, sid, epoch, item),
    ).fetchall()
    try:
        reply = cli("agent", "wait", request, "--timeout", "1")
    except (OSError, ValueError, KeyError):
        reply = {}
    done = (reply.get("requestId") == request and reply.get("orcaSessionId") == sid
            and reply.get("status") == "done")
    if not done and not (dispatch[0] == "accepted" and len(turns) == 1):
        return "pending"
    race = queued or delivery != "admitted_submitted" or (done and reply.get("turn") != "own")
    result = "race" if race else "sent"
    if done and reply.get("outcome") != "success":
        result = "failed"
    if result == "sent" and len(turns) != 1:
        return "unmatched"
    turn, started, completed = turns[0] if len(turns) == 1 else (None, None, None)
    category = reply_class(db, sid, epoch, turn) if result == "sent" else "unknown"
    provider, previous = log.execute(
        "select provider,previous_completed_ms from attempts where session_id=? and epoch=? and updated_ms=?",
        key,
    ).fetchone()
    started = timestamp(started)
    timing = arrival_timing(provider, previous, started)
    details = dict(reply=category, timing=timing, turn_started_ms=started,
                   turn_completed_ms=timestamp(completed))
    done = clock()
    with log:
        log.execute(
            """update attempts set result=?,turn_id=?,reply=?,turn_started_ms=?,
               turn_completed_ms=?,timing=? where session_id=? and epoch=? and updated_ms=?""",
            (result, turn if result == "sent" else None, category, details["turn_started_ms"],
             details["turn_completed_ms"], timing, *key),
        )
    if check is not None:
        check.update(details)
    if records is not None:
        print(json.dumps(dict(kind="reply", at_ms=done, session_id=sid, epoch=epoch,
                              updated_ms=updated, provider=provider, result=result, **details)),
              file=records, flush=True)
    return result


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


def send(log, db, cli, a, epoch, config, clock, check, org, was_bot, previous):
    provider = a["agent"]
    enabled, _, start, end = policy(provider, config)
    if not enabled:
        return "changed"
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
    now = clock()
    _, completed, anchor = latest
    check["send_ms"] = now
    check["send_c"] = (now - anchor) / MINUTE
    if not safe(check["send_c"]):
        return "unsafe_c"
    if a["updatedAt"] > now:
        return "changed"
    age = check["send_c"]
    if not start <= age < end:
        return "expired"
    if problem:
        return problem
    chat.age = age
    chat.work = (now - work_ms) / MINUTE if work_ms is not None else None
    choice = decide(chat, start, config.get("idle", 180), end)
    if controls(chat, choice, (start, end))[1] != "wake":
        return "role_changed"
    if isinstance(cli, Cli):
        cli.available()
    day = now // DAY_MS
    with log:
        log.execute("begin immediate")
        locked = clock()
        if locked // DAY_MS != day:
            return "day_changed"
        if locked < now or locked - anchor >= end * MINUTE:
            return "expired"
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
        log.execute(
            """insert into attempts(session_id,epoch,updated_ms,result,quota_day,provider,orca_only,
                                    previous_completed_ms,timing,attempted_ms)
               values(?,?,?,'unknown',?,?,1,?,'unknown',?)""", (*key, day, provider, anchor, locked),
        )
        log.execute("insert into window_attempts values(?,?,?)", (sid, epoch, completed))
    reply = cli(
        "agent",
        "send",
        "orca_session_id:" + sid,
        config.get("message", DEFAULT_MESSAGE),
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
    if not all(isinstance(v, str) and v for v in (request, op, delivery)):
        return "unknown"
    with log:
        log.execute(
            """update attempts set request=?,op=?,delivery=?,result='pending'
            where session_id=? and epoch=? and updated_ms=?""",
            (request, op, delivery, *key),
        )
    return settle(log, db, cli, *key, request, op, delivery, clock, check=check)


def load_config(path):
    config = json.loads(path.read_text(), object_pairs_hook=unique_object) if path else {}
    if not isinstance(config, dict):
        raise ValueError
    for key in ("owner_log_ready", "codex_send", "prefix_recheck", "verified", "start", "end"):
        config.pop(key, None)
    if set(config) - {
        "send",
        "providers",
        "compact_observe",
        "idle",
        "message",
        "always",
        "exclude",
    }:
        raise ValueError
    providers = config.get("providers", {})
    if not isinstance(providers, dict) or set(providers) - set(PROVIDERS):
        raise ValueError
    for name, options in providers.items():
        if not isinstance(options, dict) or set(options) - {
            "enabled", "interval_minutes", "start_minutes", "end_minutes",
        }:
            raise ValueError
        enabled, interval, start, end = policy(name, config)
        if (type(enabled) is not bool or any(type(v) is not int for v in (interval, start, end))
                or not 1 <= start < end <= 60 or not 1 <= interval <= end - start):
            raise ValueError
    for key in ("send", "compact_observe"):
        if type(config.get(key, False)) is not bool:
            raise ValueError
    for key in ("always", "exclude"):
        value = config.get(key, [])
        if not isinstance(value, list) or not all(
            isinstance(x, str) and x for x in value
        ):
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
    if type(config.get("idle", 180)) is not int or config.get("idle", 180) < 1:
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


def schedule(clock, sleep, run, skip, stopping, step=INTERVAL_MS):
    due = (clock() // step + 1) * step
    while not stopping():
        now = clock()
        if now < due:
            sleep(min(1, (due - now) / 1000))
            continue
        delayed = (now - due) // step
        if delayed:
            skip(due, delayed, "delayed")
            due += delayed * step
            continue
        if stopping():
            break
        end = run(due, now)
        due += step
        if end > due:
            count = (end - due - 1) // step + 1
            skip(due, count, "overrun")
            due += count * step


def absolute_path(value):
    path = Path(value)
    if not path.is_absolute():
        raise argparse.ArgumentTypeError("absolute path required")
    return path


class PatrolTiming:
    sections = ("history", "turns", "mark", "roles", "ledger_commit", "stage1_flush", "reconcile")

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


class ScheduleLog:
    def __init__(self, args, state, clock):
        self.args = args
        self.state = state
        self.clock = clock
        self.last_config = None

    def poll(self, scheduled_ms, tick_ms):
        # One snapshot for scheduling, candidate selection and reservation.
        try:
            config = load_config(self.args.config)
        except (ValueError, OSError, RecursionError):
            if self.last_config and self.last_config.get("providers"):
                self.write("config_error", scheduled_ms=scheduled_ms, using_previous=True)
                config = self.last_config
            else:
                if scheduled_ms % INTERVAL_MS:
                    return self.clock()
                return self.run(scheduled_ms, tick_ms, config=None)
        self.last_config = config
        if scheduled_ms % INTERVAL_MS and not any(
                due(name, config, scheduled_ms) for name in config.get("providers", {})):
            return self.clock()
        return self.run(scheduled_ms, tick_ms, config=config)

    def skipped_minutes(self, scheduled_ms, count, reason):
        if self.last_config and self.last_config.get("providers"):
            self.write("skip", scheduled_ms=scheduled_ms, count=count, reason=reason, unit="minute")
            return
        first = (-scheduled_ms % INTERVAL_MS) // MINUTE
        if first < count:
            self.skip(scheduled_ms + first * MINUTE, 1 + (count - first - 1) // 5, reason)

    def write(self, event, **fields):
        with (self.state / "schedule.jsonl").open("a", encoding="utf-8") as stream:
            print(json.dumps(dict(event=event, **fields)), file=stream, flush=True)

    def skip(self, scheduled_ms, count, reason):
        self.write("skip", scheduled_ms=scheduled_ms, count=count, reason=reason)

    def run(self, scheduled_ms, tick_ms, **snapshot):
        extra = {}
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
            code = run_once(self.args, self.state, cli, self.clock, **snapshot, **times)
        finally:
            if token is not None:
                try:
                    _patrol.reset(token)
                except Exception:
                    if timing is not None:
                        timing.active = False
        end = self.clock()
        duration = time.monotonic_ns() - start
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
        return end


def run_once(args, state, cli, clock, *, config=..., **times):
    if config is ...:
        try:
            config = load_config(args.config)
        except (ValueError, OSError, RecursionError):
            config = None
    if config is None:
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
            events = ScheduleLog(args, state, wall_ms)
            schedule(wall_ms, time.sleep, events.poll, events.skipped_minutes, lambda: stopping, MINUTE)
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


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument("--codex-dir", type=absolute_path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--orca-cli", default=DEFAULT_CLI)
    parser.add_argument("--orca-dir", type=Path)
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--claude-dir", type=absolute_path)
    parser.add_argument("--claude-json", type=absolute_path)
    args = parser.parse_args()
    state = args.state_dir or Path.home() / ".local/state/cache-keeper"
    if args.daemon:
        try:
            return daemon(args, state)
        except Exception:
            print("cache-keeper: daemon unavailable", file=sys.stderr)
            return 1
    return run_once(args, state, Cli(args.orca_cli), wall_ms)


if __name__ == "__main__":
    sys.exit(main())
