import fcntl
import io
import json
import os
import signal
import sqlite3
import subprocess
import plistlib
import sys
import tempfile
import unittest
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import keeper as k
from test_keeper import ENABLED, EPOCH, NOW, SID, UPDATED, TickFixture

FOLDER = Path(__file__).resolve().parent
RUN = subprocess.run


def block(path, opener, closer="\n", nth=0):
    text = (FOLDER / path).read_text(encoding="utf-8")
    start = -1
    for _ in range(nth + 1):
        start = text.index(opener, start + 1)
    start += len(opener)
    return text[start : text.index(closer, start)]


def evaluate(*paths, env=None):
    script = block("docs/evaluation.md", "<<'EVAL'\n", "\nEVAL\n")
    return RUN([sys.executable, "-IB", "-", *map(str, paths)], input=script,
               capture_output=True, text=True, env=env)


class Fixture(TickFixture):
    def use(self, context):
        self.addCleanup(context.stop)
        return context.start()


class Budget(Fixture):
    def setUp(self):
        super().setUp()
        self.ns = 0
        self.use(patch("time.monotonic_ns", lambda: self.ns))
        self.run_cli = self.use(patch("subprocess.run"))
        self.use(patch.dict(os.environ, HOME=str(self.root)))

    def test_read_timeout_retry_only_once(self):
        for command in (("orchestration", "worker-list"), ("bot", "list"),
                        ("bot", "chats"), ("agent", "list"), ("agent", "read"),
                        ("agent", "wait")):
            cli = k.Cli()
            timeout = subprocess.TimeoutExpired(command, 15)
            self.run_cli.side_effect = [timeout, self.response({}), timeout, timeout]
            self.assertEqual(cli(*command), {})
            with self.assertRaises(TimeoutError):
                cli(*command)
            self.assertEqual((cli.calls, cli.retries), (4, 2))
            self.assertEqual(self.run_cli.call_args_list[-1], self.run_cli.call_args_list[-2])

    @staticmethod
    def response(result):
        return subprocess.CompletedProcess([], 0, json.dumps(dict(ok=True, result=result)))

    def test_limits_include_failed_calls_and_retry(self):
        cli = k.Cli()
        self.run_cli.return_value = self.response({})
        for _ in range(255):
            cli("bot", "list")
        self.run_cli.side_effect = subprocess.TimeoutExpired([], 15)
        with self.assertRaises(k.BudgetExhausted):
            cli("bot", "list")
        self.assertEqual((self.run_cli.call_count, cli.retries), (256, 0))

        def slow(*args, timeout, **kwargs):
            self.ns += 14_000_000_000
            return self.response({})

        self.run_cli.side_effect = slow
        cli = k.Cli()
        for _ in range(13):
            cli("agent", "read")
        self.assertEqual(self.run_cli.call_args.kwargs["timeout"], 12)
        with self.assertRaises(k.BudgetExhausted):
            cli("agent", "list")
        self.assertEqual((cli.calls, cli.elapsed_ns), (13, 182_000_000_000))

    def test_send_preflight_and_wait_recovery(self):
        pages = 251

        def run(argv, **kwargs):
            nonlocal pages
            args = tuple(argv[1:-3])
            if args[1] == "worker-list":
                pages = max(0, pages - 1)
                return self.response(dict(workers=[], scope=dict(source="all"),
                                          nextCursor=str(pages) if pages else None))
            if args[1] == "send":
                self.calls.append(args)
                self.assertEqual(self.rows("attempts")[0]["result"], "unknown")
                self.db.execute("insert into journal_submission_attempts values (?,?,?,?,?,0,null)",
                                (SID, EPOCH, "op", "item", NOW))
                self.db.execute("""insert into journal_items values
                    (?,?,'item','message','user',1,0,null,'{}',1)""", (SID, EPOCH))
                self.turn("reply", NOW, user="item")
                return self.response(dict(receipt=dict(
                    kind="chat", orcaSessionId=SID, requestId="req", delivery="admitted_submitted",
                    chat=dict(sessionId=SID, epoch=EPOCH, operationId="op"))))
            if args[1] == "wait":
                self.calls.append(args)
                return self.response(dict(requestId="req", orcaSessionId=SID,
                                          status="done", turn="own", outcome="success"))
            return self.response(self.cli(*args))

        self.run_cli.side_effect = run
        for pages in (251, 250):  # two more reads before the final agent list
            with self.assertRaises(k.BudgetExhausted):
                k.tick(self.root, self.state, ENABLED, k.Cli(), lambda: NOW)
            if not self.rows("sends"):
                self.assertEqual(self.rows("attempts"), [])
        self.assertEqual(self.rows("attempts")[0]["result"], "pending")
        self.assertEqual(len(self.rows("sends")), 1)
        pages = 1
        self.assertEqual(k.tick(self.root, self.state, ENABLED, k.Cli(), lambda: NOW), 0)
        self.assertEqual(self.rows("attempts")[0]["result"], "sent")
        self.assertEqual([a[1] for a in self.calls if a[1] in ("send", "wait")], ["send", "wait"])

    def test_no_retry_on_bad_data_pending_or_send(self):
        cli = k.Cli()
        self.run_cli.side_effect = [
            subprocess.CompletedProcess([], 0, "{"),
            subprocess.CompletedProcess([], 1, '{"ok":false}'),
            self.response({"status": "pending"}),
            subprocess.TimeoutExpired([], 15),
        ]
        with self.assertRaises(ValueError):
            cli("bot", "list")
        with self.assertRaises(OSError):
            cli("agent", "list")
        self.assertEqual(cli("agent", "wait"), {"status": "pending"})
        with self.assertRaises(TimeoutError):
            cli("agent", "send")
        self.assertEqual(self.run_cli.call_count, 4)

    def test_shared_time_includes_timeout_pages_bots_and_hint(self):
        self.bots = [dict(name="sample", paused=False)]
        commands = []

        def run(argv, **kwargs):
            args = tuple(argv[1:-3])
            commands.append(args[1])
            self.ns += 30_000_000_000
            if len(commands) == 1:
                raise subprocess.TimeoutExpired(argv, 15)
            result = self.cli(*args)
            if len(commands) == 2:
                result["nextCursor"] = "more"
            return self.response(result)

        self.run_cli.side_effect = run
        with self.assertRaises(k.BudgetExhausted):
            k.tick(self.root, self.state, {}, k.Cli(), lambda: NOW)
        self.assertEqual(commands, ["worker-list"] * 3 + ["list", "chats", "list"])
        self.assertEqual(self.observations(), [])

    def test_worker_recheck_uses_same_budget(self):
        self.tick()
        self.db.execute("delete from journal_items")
        self.turn("job", NOW - 1500 * 60000)
        with sqlite3.connect(self.state / "keeper.sqlite3") as log:
            for i in range(26):
                self.turn(str(i), UPDATED - i * 3000000)
                log.execute("insert into attempts(session_id,epoch,updated_ms,result,turn_id) values(?,?,?,'sent',?)",
                            (SID, EPOCH, i, "turn:" + str(i)))

        def run(argv, **kwargs):
            self.ns += 60_000_000_000
            return self.response(self.cli(*argv[1:-3]))

        self.run_cli.side_effect = run
        with self.assertRaises(k.BudgetExhausted):
            k.tick(self.root, self.state, ENABLED, k.Cli(), lambda: NOW)
        self.assertEqual(self.run_cli.call_count, 3)


class Batch(Fixture):
    def periodic(self, config=None, cli=None, clock=lambda: NOW):
        return k.tick(self.root, self.state, config or {}, cli or self.cli, clock,
                      scheduled_ms=NOW)

    def test_two_hundred_in_order(self):
        self.agents = [dict(self.agent, orcaSessionId=str(i)) for i in range(200)]
        statements = []
        ledger = k.ledger

        def trace(path):
            db = ledger(path)
            db.set_trace_callback(statements.append)
            return db

        with patch.object(k, "ledger", trace):
            self.assertEqual(self.periodic(), 0)
        self.assertEqual(statements.count("COMMIT"), 7)
        for rows in (self.rows(), self.observations()):
            self.assertEqual([r["session_id"] for r in rows], list(map(str, range(200))))

    def test_repeated_chat_sees_early_before_miss(self):
        self.agent["updatedAt"] += 14 * 60000
        self.agents *= 3
        times = iter([NOW, UPDATED + 52 * 60000, UPDATED + 59 * 60000, UPDATED + 60 * 60000])
        self.periodic(clock=times.__next__)
        self.assertEqual([r["action"] for r in self.observations()], ["none", "miss", "cold"])
        self.assertEqual([r["miss"] for r in self.observations()], [False, True, False])

    def test_interruption_at_last_check_creates_no_reservation(self):
        def interrupt(*args):
            if args == ("agent", "list") and args in self.calls:
                raise KeyboardInterrupt
            return self.cli(*args)

        with self.assertRaises(KeyboardInterrupt):
            self.periodic(ENABLED, interrupt)
        self.assertEqual(self.rows("attempts"), [])
        self.assertFalse(any(args[1] == "send" for args in self.calls))

    def test_interrupt_after_reservation_and_no_replay(self):
        self.agents.insert(0, dict(self.agent, orcaSessionId="other"))

        def interrupt(*args):
            if args[1] == "send":
                self.assertEqual(len(self.rows()), 1)
                self.assertEqual(len(self.observations()), 1)
                self.assertEqual(self.rows("attempts")[0]["result"], "unknown")
                raise KeyboardInterrupt
            return self.cli(*args)

        with self.assertRaises(KeyboardInterrupt):
            self.periodic(ENABLED, interrupt)
        self.assertEqual(self.periodic(ENABLED), 2)
        self.assertEqual(len(self.rows("attempts")), 1)

    def test_send_limit_and_immediate_decisions(self):
        for i in range(10):
            sid = str(i)
            self.agents.append(dict(self.agent, orcaSessionId=sid))
            self.db.execute("insert into journal_chat_state values (?,?)", (sid, EPOCH))
            self.db.execute("""insert into journal_items select ?,epoch,item_id,kind,
                message_role,root,hidden,turn_completed_at,payload_json,sequence
                from journal_items where session_id=?""", (sid, SID))
        self.db.commit()
        sent = []

        def submit(*args):
            if args[1] == "send":
                self.assertEqual(len(self.rows()), len(sent))
                sent.append(args)
                raise TimeoutError
            return self.cli(*args)

        self.assertEqual(self.periodic(ENABLED, submit), 2)
        self.assertEqual(len(sent), 10)
        self.assertEqual([r["result"] for r in self.observations()], ["unknown"] * 10 + ["limit"])

    def test_holds_leave_ten_slots_for_later_candidates(self):
        for i in range(12):
            sid = str(i)
            self.agents.append(dict(self.agent, orcaSessionId=sid))
            self.db.execute("insert into journal_chat_state values (?,?)", (sid, EPOCH))
            self.db.execute("""insert into journal_items select ?,epoch,item_id,kind,
                message_role,root,hidden,turn_completed_at,payload_json,sequence
                from journal_items where session_id=?""", (sid, SID))
        for sid, payload in [(SID, "{"), ("0", json.dumps(
                dict(body=dict(typedBy=dict(by="host")), observedAt=NOW)))]:
            self.db.execute("""insert into journal_items values
                (?,?,'input','message','user',1,0,null,?,1)""", (sid, EPOCH, payload))
        self.db.commit()

        def submit(*args):
            if args[1] == "send":
                self.calls.append(args)
                raise TimeoutError
            if args[1] == "worker-list" and sum(c[1] == "worker-list" for c in self.calls) == 3:
                self.calls.append(args)
                raise OSError
            return self.cli(*args)

        self.assertEqual(self.periodic(ENABLED, submit), 2)
        self.assertEqual([r["reason"] for r in self.rows()[:3]],
                         ["input_unknown", "recent_input", "role_unknown"])
        self.assertEqual([r["session_id"] for r in self.rows("attempts")], list(map(str, range(2, 12))))
        self.assertFalse(self.rows("cost_weeks"))
        self.assertEqual(sum(c[1] == "send" for c in self.calls), 10)

    def test_partial_batch_on_budget_and_no_transaction_during_read(self):
        self.agents.append(dict(self.agent, orcaSessionId="second"))

        def read(*args):
            if args[1] == "read" and "second" in args[2]:
                with sqlite3.connect(self.state / "keeper.sqlite3", timeout=0) as other:
                    other.execute("begin immediate")
                raise k.BudgetExhausted
            return self.cli(*args)

        with self.assertRaises(k.BudgetExhausted):
            self.periodic(cli=read)
        self.assertEqual([r["session_id"] for r in self.observations()], [SID])
        self.assertEqual(len(self.rows()), 1)

    def test_failed_batch_is_not_replayed(self):
        self.agents = [dict(self.agent, orcaSessionId=str(i)) for i in range(40)]
        self.state.mkdir(mode=0o700)
        with k.ledger(self.state / "keeper.sqlite3") as log:
            log.execute("""create trigger stop before insert on decisions
                when new.session_id='12' begin select raise(abort,'stop'); end""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.periodic()
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.observations(), [])
        self.assertEqual(sum(args[1] == "read" for args in self.calls), 32)


class Clock(unittest.TestCase):
    def exercise(self, start, durations, jumps=None, skip_cost=0):
        self.wall = start
        starts, skips, ends = [], [], []
        jumps = iter(jumps or [])

        def sleep(seconds):
            self.assertTrue(0 < seconds <= 1)
            self.wall += round(seconds * 1000)
            if self.wall % 300000 == 0:
                self.wall += next(jumps, 0)

        def run(due, actual):
            starts.append((due, actual))
            self.wall += durations[len(starts) - 1]
            ends.append(self.wall)
            return self.wall

        def skip(due, count, reason):
            skips.append((due, count, reason))
            self.wall += skip_cost

        k.schedule(lambda: self.wall, sleep, run, skip, lambda: len(starts) == len(durations))
        return starts, skips, ends

    def test_strict_start_end_and_restart(self):
        for start, first in ((299999, 300000), (300000, 600000), (300001, 600000)):
            starts, skips, _ = self.exercise(start, [300000, 299999, 0])
            self.assertEqual(starts, [(t, t) for t in (first, first + 300000, first + 600000)])
            self.assertFalse(skips)

    def test_overrun_boundaries(self):
        for elapsed, count in ((300001, 1), (471000, 1), (600000, 1), (601000, 2)):
            starts, skips, _ = self.exercise(0, [elapsed, 0])
            self.assertEqual(skips, [(600000, count, "overrun")])
            resume = 600000 + count * 300000
            self.assertEqual(starts, [(300000, 300000), (resume, resume)])

    def test_delayed_recording_rechecks_wall_and_reversal(self):
        starts, skips, _ = self.exercise(299999, [0, -400000, 0], [899999], 2)
        self.assertEqual(skips, [(300000, 2, "delayed"), (900000, 1, "delayed")])
        self.assertEqual(starts, [(1200000, 1200003), (1500000, 1500000), (1800000, 1800000)])

    def test_twelve_windows(self):
        starts, skips, judgments = self.exercise(
            0, [5000, 45000] * 6, [0, 5000] * 6
        )
        self.assertFalse(skips)
        self.assertEqual(starts, [(i * 300000, i * 300000 + (0 if i % 2 else 5000))
                                  for i in range(1, 13)])
        for left, right in zip(judgments, judgments[1:]):
            self.assertLess(right - left, 360000)
            # The latest possible next observation is still before the open end.
            self.assertTrue(left + 1 <= right < left + 1 + 360000)
        for age, expected in ((53, "wake"), (59, "miss")):
            self.assertEqual(k.decide(k.Chat(SID, "done", age, work=1)).action, expected)


SECTIONS = ("history", "turns", "mark", "roles", "ledger_commit", "stage1_flush", "reconcile")


def expected_timing(cpu_ms, **values):
    result = dict(cpu_ms=cpu_ms)
    for name in SECTIONS:
        count, total, longest = values.get(name, (0, 0, 0))
        result[name] = dict(count=count, total_ms=total, max_ms=longest)
    return result


class Events(Fixture):
    def setUp(self):
        super().setUp()
        self.state.mkdir(mode=0o700)
        self.use(patch.dict(os.environ, HOME=str(self.root)))
        self.use(patch("sys.stderr", io.StringIO()))
        self.args = SimpleNamespace(config=None, orca_cli="fake", orca_dir=self.root,
                                    claude_dir=None, claude_json=None)
        self.ns = 0
        self.use(patch("time.monotonic_ns", lambda: self.ns))
        self.run_cli = self.use(patch("subprocess.run", side_effect=self.run_command))

    def run_command(self, argv, **kwargs):
        self.ns += 1_900_000
        return Budget.response(self.cli(*argv[1:-3]))

    def events(self):
        return [json.loads(line) for line in (self.state / "schedule.jsonl").read_text().splitlines()]

    def test_empty_and_failed_read(self):
        log = k.ScheduleLog(self.args, self.state, lambda: 350000)
        self.agents = []
        with patch("time.process_time_ns", side_effect=[100, 3_999_999]):
            self.assertEqual(log.run(300000, 301000), 350000)
        self.assertEqual(self.events(), [
            dict(event="start", scheduled_ms=300000, tick_ms=301000),
            dict(event="finish", timing=expected_timing(3, reconcile=(1, 0, 0)), scheduled_ms=300000, tick_ms=301000, duration_ms=5,
                 exit_code=0, cli_calls=3, cli_ms=5, retries=0, budget_exhausted=False),
        ])
        self.run_cli.side_effect = subprocess.TimeoutExpired(["SECRET"], 15)
        log.run(600000, 600000)
        finish = self.events()[-1]
        self.assertEqual((finish["exit_code"], finish["cli_calls"], finish["retries"]), (1, 2, 1))
        self.assertNotIn("SECRET", str(self.events()) + sys.stderr.getvalue())

    def timed_run(self, code=0, step=1_000_000):
        clock = iter(range(0, 10**12, step))
        with patch("time.monotonic_ns", clock.__next__), patch("time.process_time_ns", return_value=0):
            k.ScheduleLog(self.args, self.state, lambda: NOW).run(NOW, NOW)
        finish = self.events()[-1]
        self.assertEqual(finish["exit_code"], code)
        timing = finish["timing"]
        self.assertEqual(set(timing), {"cpu_ms", *SECTIONS})
        self.assertEqual(timing["cpu_ms"], 0)
        self.assertIs(type(timing["cpu_ms"]), int)
        for name in SECTIONS:
            self.assertEqual(set(timing[name]), {"count", "total_ms", "max_ms"})
            for value in timing[name].values():
                self.assertIs(type(value), int)
                self.assertGreaterEqual(value, 0)
        return timing

    def test_history_and_recheck(self):
        def timeout(argv, **kwargs):
            if argv[2] == "send":
                raise subprocess.TimeoutExpired(argv, 15)
            return self.run_command(argv)

        self.run_cli.side_effect = timeout
        with patch.object(k, "load_config", return_value=ENABLED):
            timing = self.timed_run(2)
        self.assertEqual(timing["reconcile"], dict(count=1, total_ms=1, max_ms=1))
        self.assertEqual(len(self.rows("attempts")), 1)
        for key in ("roles", "turns", "mark", "history"):
            elapsed = 5 if key == "history" else 1
            self.assertEqual(timing[key], dict(count=2, total_ms=2*elapsed, max_ms=elapsed), key)

    def test_batch_totals_and_rounding(self):
        self.agents = [dict(self.agent, orcaSessionId=f"SECRET-{i}") for i in range(33)]
        statements = []
        ledger = k.ledger

        def trace(path):
            db = ledger(path)
            db.set_trace_callback(statements.append)
            return db

        with patch.object(k, "ledger", trace):
            timing = self.timed_run(step=800_000)
        self.assertEqual(statements.count("COMMIT"), 2)
        self.assertEqual(len(self.observations()), 33)
        self.assertEqual(timing, expected_timing(0, reconcile=(1, 0, 0), ledger_commit=(2, 1, 0),
                                                 roles=(33, 26, 0), stage1_flush=(33, 26, 0)))
        self.assertNotIn("SECRET", str(self.events()))

    def test_timing_failure_drops_only_optional_fields(self):
        log = k.ScheduleLog(self.args, self.state, lambda: NOW)
        self.timed_run()
        error = RuntimeError("SECRET")
        for target, effect in [
            ("keeper.PatrolTiming", error), ("keeper._section_ns", error),
            ("keeper._section_ns", [1, error]), ("keeper._section_ns", [2, 1]),
            ("keeper._section_ns", [False, 1]), ("keeper.PatrolTiming.add", error),
            ("time.process_time_ns", error), ("time.process_time_ns", [0, error]),
            ("time.process_time_ns", [3, 2]), ("time.process_time_ns", [0, 1.5]),
            ("keeper.PatrolTiming.finish", error),
        ]:
            with self.subTest(target=target, effect=effect):
                before = len(self.observations())
                with patch(target, side_effect=effect):
                    self.assertEqual(log.run(NOW, NOW), NOW)
                finish = self.events()[-1]
                self.assertEqual(finish["exit_code"], 0)
                self.assertNotIn("timing", finish)
                self.assertEqual(len(self.observations()), before + 1)
                self.assertEqual(self.timed_run()["history"]["count"], 1)
        self.assertNotIn("SECRET", str(self.events()) + sys.stderr.getvalue())

    def test_timing_failure_preserves_sql_and_diagnostics(self):
        log = k.ScheduleLog(self.args, self.state, lambda: NOW)
        ledger = k.ledger
        readonly = k.readonly

        def trace(open_db):
            def connect(path):
                db = open_db(path)
                db.set_trace_callback(statements.append)
                return db
            return connect

        with self.db:
            self.db.execute("""insert into journal_items values
                (?,?,'SECRET','status',null,1,0,null,'{',2)""", (SID, EPOCH))
        baseline = None
        for failure in (None, "keeper.PatrolTiming", "keeper._section_ns",
                        "keeper.PatrolTiming.add", "time.process_time_ns", "keeper.PatrolTiming.finish"):
            statements = []
            with patch.object(k, "ledger", trace(ledger)), patch.object(k, "readonly", trace(readonly)), \
                    patch("sys.stderr", io.StringIO()) as errors:
                if failure:
                    with patch(failure, side_effect=RuntimeError("SECRET")):
                        log.run(NOW, NOW)
                else:
                    log.run(NOW, NOW)
            finish = self.events()[-1]
            self.assertEqual(finish["exit_code"], 1)
            self.assertEqual(errors.getvalue(), "cache-keeper: source or storage unavailable\n")
            if not failure:
                self.assertEqual(finish.pop("timing")["mark"]["count"], 1)
                baseline = statements, finish
            else:
                self.assertEqual((statements, finish), baseline, failure)

    def test_transaction_probe_failure_preserves_commit(self):
        log = k.ScheduleLog(self.args, self.state, lambda: NOW)
        with patch.object(k.LedgerConnection, "in_transaction",
                          property(lambda db: 1 / 0)):
            log.run(NOW, NOW)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(len(self.observations()), 1)
        self.assertNotIn("timing", self.events()[-1])

    def test_early_return_and_mark_retry(self):
        with self.db:
            self.db.execute("update journal_items set turn_completed_at=?", (NOW + 1,))
        timing = self.timed_run()
        self.assertEqual(timing["history"], dict(count=1, total_ms=3, max_ms=3))
        self.assertEqual(timing["mark"]["count"], 0)
        with self.db:
            self.db.execute("update journal_items set turn_completed_at=?", (UPDATED,))
            self.db.execute("""insert into journal_items values
                (?,?,'SECRET','status',null,1,0,null,'{',2)""", (SID, EPOCH))
        timing = self.timed_run(1)
        self.assertEqual(timing["mark"], dict(count=1, total_ms=1, max_ms=1))
        self.assertEqual(timing["history"]["count"], 1)
        self.assertNotIn("SECRET", str(self.events()) + sys.stderr.getvalue())

    def test_sql_rollback_and_commit_failure(self):
        ledger = k.ledger
        for operation in ("INSERT", "COMMIT"):
            denied = []

            def authorize(action, name, *args):
                if (operation == "COMMIT" and action == sqlite3.SQLITE_TRANSACTION and name == "COMMIT"
                        or operation == "INSERT" and action == sqlite3.SQLITE_INSERT and name == "decisions"):
                    denied.append(name)
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            def connect(path):
                db = ledger(path)
                db.set_authorizer(authorize)
                return db

            with patch.object(k, "ledger", connect):
                timing = self.timed_run(1)
            self.assertEqual(len(denied), 1)
            self.assertEqual(timing["ledger_commit"]["count"], int(operation == "COMMIT"))
            self.assertEqual(timing["stage1_flush"]["count"], 0)
            self.assertEqual(self.rows(), [])
            self.assertEqual(self.observations(), [])

    def test_failed_output_is_not_replayed(self):
        output = print
        attempts = []

        def write(*args, file, **kw):
            if getattr(file, "name", "").endswith("stage1.jsonl"):
                attempts.append(kw["flush"])
                raise OSError("SECRET")
            output(*args, file=file, **kw)

        with patch("builtins.print", write):
            timing = self.timed_run(1)
        self.assertEqual(attempts, [True])
        self.assertEqual(timing["stage1_flush"]["count"], 1)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.observations(), [])
        self.assertEqual(sys.stderr.getvalue(), "cache-keeper: source or storage unavailable\n")

    def test_original_exception_and_context_cleanup(self):
        log = k.ScheduleLog(self.args, self.state, lambda: NOW)
        original = RuntimeError("original")
        for failure in ("set", "reset"):
            context = Mock(wraps=ContextVar("test", default=None))
            getattr(context, failure).side_effect = ValueError("SECRET")
            with patch.object(k, "_patrol", context):
                log.run(NOW, NOW)
                self.assertNotIn("timing", self.events()[-1])
                with patch.object(k, "_section_ns") as clock:
                    self.tick()
                    clock.assert_not_called()
                with patch.object(k, "turns", side_effect=original), \
                        patch.object(k, "_section_ns", side_effect=ValueError("SECRET")):
                    with self.assertRaises(RuntimeError) as caught:
                        log.run(NOW, NOW)
                self.assertIs(caught.exception, original)
                self.assertEqual(self.events()[-1]["event"], "start")
            self.assertEqual(self.timed_run()["history"]["count"], 1)

    def test_clock_and_body_fail_together(self):
        log = k.ScheduleLog(self.args, self.state, lambda: NOW)
        error = RuntimeError("original")
        with patch.object(k, "turns", side_effect=error), \
                patch.object(k, "_section_ns", side_effect=[0, 1, ValueError("SECRET")]):
            with self.assertRaises(RuntimeError) as caught:
                log.run(NOW, NOW)
        self.assertIs(caught.exception, error)
        self.assertEqual([event["event"] for event in self.events()], ["start"])
        self.assertEqual(self.timed_run()["history"]["count"], 1)

    def test_duplicate_flush_and_variable_durations(self):
        self.agents *= 2
        # Advance only during each stage1 print.
        output = print
        delays = iter([1_900_000, 3_200_000])

        def write(*args, file, **kw):
            if getattr(file, "name", "").endswith("stage1.jsonl"):
                self.ns += next(delays)
            output(*args, file=file, **kw)

        with patch("builtins.print", write):
            k.ScheduleLog(self.args, self.state, lambda: NOW).run(NOW, NOW)
        timing = self.events()[-1]["timing"]
        self.assertEqual(timing["ledger_commit"]["count"], 2)
        self.assertEqual(timing["stage1_flush"], dict(count=2, total_ms=5, max_ms=3))
        self.assertEqual(len(self.observations()), 2)

    def test_finish_write_failure_is_not_retried(self):
        log = k.ScheduleLog(self.args, self.state, lambda: NOW)
        with patch.object(log, "write", side_effect=[None, OSError("SECRET")]) as write:
            with self.assertRaises(OSError):
                log.run(NOW, NOW)
        self.assertEqual([call.args[0] for call in write.call_args_list], ["start", "finish"])
        self.assertEqual(len(self.rows()), 1)

    def test_mixed_decisions_and_skip(self):
        self.tick()
        log = k.ScheduleLog(self.args, self.state, lambda: NOW + 99)
        log.run(NOW - 200000, NOW)
        old, new = self.observations()
        self.assertEqual(new.pop("scheduled_ms"), NOW - 200000)
        self.assertEqual(new.pop("at_ms"), NOW + 99)
        self.assertEqual(new["tick_ms"], NOW)
        self.assertEqual(new.keys(), old.keys() - {"at_ms"})
        log.skip(NOW + 100000, 2, "overrun")
        self.assertEqual(self.events()[-1], dict(event="skip", scheduled_ms=NOW + 100000,
                                                count=2, reason="overrun"))

    def test_start_survives_interruption(self):
        log = k.ScheduleLog(self.args, self.state, lambda: NOW)
        self.run_cli.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            log.run(NOW - 200000, NOW)
        self.assertEqual(self.events(), [dict(event="start", scheduled_ms=NOW - 200000, tick_ms=NOW)])

    def test_budget_exhaustion_and_config_failure(self):
        log = k.ScheduleLog(self.args, self.state, lambda: NOW)

        def slow(argv, **kwargs):
            self.ns += 180_000_000_000
            return self.run_command(argv)

        self.run_cli.side_effect = slow
        log.run(300000, 300000)
        finish = self.events()[-1]
        self.assertEqual((finish["exit_code"], finish["cli_calls"], finish["cli_ms"]), (1, 1, 180001))
        self.assertIs(finish["budget_exhausted"], True)
        self.args.config = self.root / "SECRET"
        log.run(600000, 600000)
        self.assertEqual([r.get("exit_code") for r in self.events()], [None, 1, None, 64])
        self.assertEqual([r["timing"]["history"]["count"] for r in self.events()
                          if r["event"] == "finish"], [0, 0])
        self.assertNotIn("SECRET", str(self.events()) + sys.stderr.getvalue())


class Daemon(Fixture):
    def setUp(self):
        super().setUp()
        self.first = NOW - 200000
        self.wall = self.first - 1
        self.config = self.root / "config.json"
        self.config.write_text("{}")
        self.path = self.state / "schedule.jsonl"
        self.use(patch.dict(os.environ, HOME=str(self.root)))
        self.use(patch("sys.stderr", io.StringIO()))
        self.use(patch("time.time_ns", lambda: self.wall * 1_000_000))
        self.use(patch("time.monotonic_ns", lambda: self.wall * 1_000_000))
        self.use(patch("subprocess.run", side_effect=self.command))
        self.addCleanup(os.umask, os.umask(0o077))

    def command(self, argv, **kwargs):
        args = tuple(argv[1:-3])
        if args[1] == "send":
            self.calls.append(args)
            raise subprocess.TimeoutExpired(argv, 15)
        return Budget.response(self.cli(*args))

    def invoke(self, sleep, *options):
        argv = ["keeper.py", "--daemon", "--state-dir", str(self.state),
                "--orca-dir", str(self.root), *options]
        with patch.object(sys, "argv", argv), patch("time.sleep", sleep):
            return k.main()

    def events(self):
        return [json.loads(line) for line in self.path.read_text().splitlines()]

    def stop(self):
        handler = signal.getsignal(signal.SIGTERM)
        self.assertTrue(callable(handler))
        handler(signal.SIGTERM, None)

    def test_disabled_survives_bad_file_then_one_reservation(self):
        self.agent.update(agent="codex", updatedAt=self.first - 20*k.MINUTE)
        with self.db:
            self.db.execute("update journal_items set turn_completed_at=?", (self.agent["updatedAt"],))
        settings = dict(send=True, always=[SID], providers={"codex": dict(
            enabled=False, interval_minutes=1, start_minutes=18, end_minutes=30)})
        steps = iter(range(6))

        def wait(seconds):
            minute = next(steps, None)
            if minute is None:
                self.stop()
                return
            self.wall = self.first + minute*k.MINUTE
            if minute == 1:
                self.config.write_text('{"send":true,"providers":')
            elif minute == 2:
                self.config.unlink()
            else:
                settings["providers"]["codex"]["enabled"] = minute >= 3
                self.config.write_text(json.dumps(settings))

        self.assertEqual(self.invoke(wait, "--config", str(self.config)), 0)
        self.assertEqual([r["control"] for r in self.observations()[:3]], ["provider_disabled"]*3)
        self.assertEqual([r["attempted_ms"] for r in self.rows("attempts")],
                         [self.first + 3*k.MINUTE])
        self.assertEqual(len(self.rows("window_attempts")), 1)
        self.assertEqual(sum(a[1] == "send" for a in self.calls), 1)

    def test_provider_minutes_and_reload(self):
        self.first -= self.first % (10 * k.MINUTE)
        self.wall = self.first - 1
        self.agents = [dict(self.agent, agent=name, orcaSessionId=name)
                       for name in ("codex", "claude", "antigravity")]
        config = dict(providers={"codex": dict(enabled=False, interval_minutes=2),
                                 "claude": dict(interval_minutes=3)})
        self.config.write_text(json.dumps(config))
        steps = iter(range(7))

        def wait(seconds):
            minute = next(steps, None)
            if minute is None:
                self.stop()
                return
            if minute == 2:
                self.config.write_text("{")
            if minute == 3:
                self.config.unlink()
            if minute == 4:
                config["providers"]["codex"].update(enabled=True, interval_minutes=1)
                self.config.write_text(json.dumps(config))
            self.wall = self.first + minute * k.MINUTE

        self.assertEqual(self.invoke(wait, "--config", str(self.config)), 0)
        rows = self.observations()
        for name, interval in (("claude", 3), ("antigravity", 5), ("codex", 2)):
            self.assertEqual([r["scheduled_ms"] for r in rows if r["provider"] == name],
                             [t for t in range(self.first, self.first + 7*k.MINUTE, k.MINUTE)
                              if t % (interval*k.MINUTE) == 0 or
                              (name == "codex" and t >= self.first + 4*k.MINUTE)])
        self.assertEqual(sum(e["event"] == "config_error" for e in self.events()), 2)
        self.assertEqual(sum(a == ("agent", "list") for a in self.calls),
                         len({r["scheduled_ms"] for r in rows}))

    def test_wait_stop_and_release(self):
        previous = signal.getsignal(signal.SIGTERM)

        def wait(seconds):
            self.assertEqual(seconds, 0.001)
            self.stop()

        self.assertEqual(self.invoke(wait), 0)
        self.assertIs(signal.getsignal(signal.SIGTERM), previous)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.calls, [])
        with (self.state / "daemon.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.invoke(wait), 75)

    def test_reload_and_recovery(self):
        self.agent["updatedAt"] = self.first - 55 * 60000
        with self.db:
            self.db.execute("update journal_items set turn_completed_at=?", (self.agent["updatedAt"],))
        configs = iter([json.dumps(ENABLED), '{"send":false}', 'SECRET', '{}'])

        def wait(seconds):
            value = next(configs, None)
            if value is None:
                self.stop()
                return
            self.config.write_text(value)
            self.wall += 1 if self.wall < self.first else 300000
            self.agent["updatedAt"] = self.wall - 55 * 60000
            with (self.state / "tick.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        self.assertEqual(self.invoke(wait, "--config", str(self.config)), 0)
        events = self.events()
        self.assertEqual([e["exit_code"] for e in events[1::2]], [2, 2, 64, 2])
        self.assertEqual([e["cli_calls"] for e in events[1::2]], [7, 4, 0, 4])
        self.assertEqual(sum(a[1] == "send" for a in self.calls), 1)
        self.assertEqual([r["hint"] for r in self.observations()], [None, True, True])
        self.assertNotIn("SECRET", str(events) + sys.stderr.getvalue())

    def test_lock_source_failure_then_observe_and_overrun(self):
        self.state.mkdir(mode=0o700)
        self.config.write_text(json.dumps(ENABLED))
        waits = iter([1, 300000, 300000])
        lock = (self.state / "tick.lock").open("a")
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def wait(seconds):
            self.wall += next(waits)
            if self.wall > self.first:
                lock.close()

        def command(argv, **kwargs):
            if self.wall == self.first + 300000:
                raise OSError("SECRET")
            if argv[2] == "read":
                self.wall += 471000
                self.stop()
            return self.command(argv, **kwargs)

        with patch("subprocess.run", side_effect=command):
            self.assertEqual(self.invoke(wait), 0)
        events = self.events()
        self.assertEqual([e["exit_code"] for e in events if e["event"] == "finish"], [75, 1, 0])
        self.assertEqual([e["timing"]["history"]["count"] for e in events
                          if e["event"] == "finish"], [0, 0, 1])
        self.assertEqual(events[-2]["duration_ms"], 471000)
        self.assertEqual(events[-1], dict(event="skip", reason="overrun", count=1,
                                         scheduled_ms=self.first + 900000))
        self.assertNotIn("SECRET", sys.stderr.getvalue())

    def test_record_failure_or_unexpected_error_is_fatal(self):
        self.path.mkdir(parents=True)
        self.state.chmod(0o700)

        def wait(seconds):
            self.wall += 1

        self.assertEqual(self.invoke(wait), 1)
        self.assertEqual(self.calls, [])
        self.path.rmdir()
        self.wall = self.first - 1
        with patch("subprocess.run", side_effect=RuntimeError("SECRET")):
            self.assertEqual(self.invoke(wait), 1)
        self.assertEqual([r["event"] for r in self.events()], ["start"])
        self.assertEqual(sys.stderr.getvalue(), "cache-keeper: daemon unavailable\n" * 2)

    def test_twelve_real_ticks_share_actual_start_and_keep_window(self):
        self.agent["updatedAt"] = self.first - 52 * 60000
        starts = []

        def wait(seconds):
            self.wall += round(seconds * 1000)
            if self.wall % 300000 == 0 and len(starts) % 2:
                self.wall += 5000

        def command(argv, **kwargs):
            if argv[2] == "worker-list":
                starts.append(self.wall)
                self.wall += 5000 if len(starts) % 2 else 45000
                if len(starts) == 12:
                    self.stop()
            return self.command(argv, **kwargs)

        with patch("subprocess.run", side_effect=command):
            self.assertEqual(self.invoke(wait), 0)
        rows = self.observations()
        self.assertEqual([r["scheduled_ms"] for r in rows], [self.first + i * 300000 for i in range(12)])
        self.assertEqual([r["tick_ms"] for r in rows], starts)
        self.assertEqual([e["tick_ms"] for e in self.events()[::2]], starts)
        self.assertEqual([e["duration_ms"] for e in self.events()[1::2]], [5000, 45000] * 6)
        self.assertEqual([r["in_window"] for r in rows], [False, True] + [False] * 10)
        self.assertTrue(all(b["at_ms"] - a["at_ms"] < 360000 for a, b in zip(rows, rows[1:])))

    def test_guide_summarizes_daemon_records(self):
        self.test_twelve_real_ticks_share_actual_start_and_keep_window()
        done = evaluate(self.state / "stage1.jsonl", self.path)
        self.assertEqual(done.returncode, 0, done.stderr)
        for line in (
            "[共通] 判断のある巡回 12 壊れた行 0",
            "[共通] 360秒以上の判断間隔 0",
            "[新規] 予定 12 開始 12 壊れた行 0",
            "[新規] 実開始の遅れ 中央値 2.5秒 最大 5.0秒",
            "[新規] 所要時間（全試行） 中央値 25.0秒 最大 45.0秒",
            "[新規] 終了値 {0: 12}",
            "[新規] 飛ばし overrun 0 delayed 0",
            "[新規] 対応しない開始 0 対応しない終了 0 予定の空白 0 逆行 0",
        ):
            self.assertIn(line + "\n", done.stdout)
        self.assertNotIn("満たない", done.stdout)


class Guide(unittest.TestCase):
    def test_evaluation_sample_matches_documented_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for nth, name in enumerate(("schedule", "stage1")):
                body = block("docs/evaluation.md", "<<'JSONL'\n", "\nJSONL\n", nth)
                (folder / f"{name}.sample.jsonl").write_text(body + "\n", encoding="utf-8")
            stage1 = folder / "stage1.sample.jsonl"
            done = evaluate(stage1, folder / "schedule.sample.jsonl")
            self.assertEqual(done.returncode, 0, done.stderr)
            expected = block("docs/evaluation.md", "出力：\n\n```text\n", "```\n")
            self.assertEqual(done.stdout, expected)
            path = folder / "schedule.sample.jsonl"
            sample = path.read_text().splitlines()
            for versions in ("OOOO", "NNNN", "ON"):
                upgraded = sample.copy()
                for index, version in zip((1, 3, 6, 9), versions):
                    timing = expected_timing(5)
                    if version == "O":
                        timing = {key: timing[key] for key in ("cpu_ms", *SECTIONS[:11])}
                    upgraded[index] = json.dumps(dict(json.loads(sample[index]), timing=timing))
                path.write_text("\n".join(upgraded) + "\n")
                result = evaluate(stage1, path)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, expected)
            old = evaluate(stage1)
            self.assertEqual(old.returncode, 0, old.stderr)
            common = [line for line in expected.splitlines(True) if line.startswith("[共通]")]
            self.assertEqual(old.stdout, "".join(common) + "[新規] schedule.jsonl がない（旧版）\n")
            ranged = evaluate(stage1, env=dict(os.environ, FROM_MS="600000", TO_MS="1300000"))
            self.assertIn("[共通] 判断のある巡回 2 壊れた行 1\n", ranged.stdout)
            stage1.write_text(block("docs/evaluation.md", "<<'JSONL'\n", "\nJSONL\n", 1)
                              .splitlines()[-2] + "\n", encoding="utf-8")
            self.assertIn("[共通] 窓の見逃し 評価不能\n", evaluate(stage1).stdout)

    def test_readme_migration_carries_individual_arguments(self):
        script = block("README.md", "<<'ARGS'\n", "\nARGS\n")
        base = ["/usr/bin/python3", "-IB", "/repo/keeper.py", "--config", "/home/config.json"]
        with tempfile.TemporaryDirectory() as tmp:
            old, new = Path(tmp, "old.plist"), Path(tmp, "new.plist")

            def carry(previous):
                old.write_bytes(plistlib.dumps(dict(ProgramArguments=previous, StartInterval=300)))
                new.write_bytes(plistlib.dumps(dict(
                    ProgramArguments=[*base, "--daemon"], KeepAlive=True)))
                done = RUN([sys.executable, "-I", "-", str(old), str(new)], input=script,
                           capture_output=True, text=True)
                return done.returncode, plistlib.loads(new.read_bytes())

            extra = ["--state-dir", "/state", "--claude-dir", "/claude"]
            code, job = carry([*base, *extra])
            self.assertEqual(code, 0)
            self.assertEqual(job, dict(ProgramArguments=[*base, "--daemon", *extra], KeepAlive=True))
            self.assertEqual(carry(base)[1]["ProgramArguments"], [*base, "--daemon"])
            for previous in ([*base, "--daemon"], [*base[:4], "/other.json"], base[:4]):
                code, job = carry(previous)
                self.assertNotEqual(code, 0)
                self.assertEqual(job["ProgramArguments"], [*base, "--daemon"])
