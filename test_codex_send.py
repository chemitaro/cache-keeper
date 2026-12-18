import io
import json
import sqlite3
import warnings
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from unittest.mock import patch
from types import SimpleNamespace
import unittest

import keeper as k
from test_keeper import TickFixture, NOW, SID, EPOCH


class Window(TickFixture):
    def test_fixed_completion_window(self):
        self.agent.update(agent="codex", updatedAt=NOW - 1)
        for age, expected in [(1079999, False), (1080000, True), (1080001, True),
                              (1439999, True), (1440000, False), (1440001, False)]:
            self.db.execute("update journal_items set turn_completed_at=?", (NOW-age,))
            self.db.commit()
            self.tick(always=[SID], send=True, verified=["codex"], owner_log_ready=True)
            row = self.observations()[-1]
            self.assertEqual((row["window_clock"], row["window_ms"], row["window_in_range"],
                              row["effective"] == "wake", row["b"], row["c"]),
                             ("completed", NOW-age, expected, expected, 1/60000, age/60000))
        self.assertFalse(self.rows("attempts"))

    def test_fractional_milliseconds_are_not_rounded(self):
        self.agent.update(agent="codex")
        with self.db:
            self.db.execute("update journal_items set turn_completed_at=?", (NOW-1200000.5,))
        self.tick(always=[SID])
        self.assertEqual(self.observations()[-1]["reason"], "time_unknown")

    def test_uncertain_latest_even_always(self):
        self.agent.update(agent="codex")
        self.turn("recent", NOW-1200000)
        self.turn("later", NOW-1200000)
        for value in (NOW-1200000, None, NOW+1, 0, "bad"):
            self.db.execute("update journal_items set turn_completed_at=? where item_id='turn:later'",
                            (value,))
            self.db.commit()
            self.tick(always=[SID])
            self.assertNotEqual(self.observations()[-1]["effective"], "wake")


THREAD = "00000000-0000-4000-8000-000000000001"
FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
          "output_tokens", "reasoning_output_tokens", "total_tokens")


class EvidenceFixture(TickFixture):
    def setUp(self):
        super().setUp()
        self.agent.update(agent="codex", updatedAt=NOW-1200000)
        self.db.execute("delete from journal_items")
        for name in ("provider_turn_id", "turn_item_id", "codex_thread_id", "codex_turn_id"):
            self.db.execute("alter table journal_items add column " + name)
        self.path = self.root / "sessions/2033/05/18" / f"rollout-2033-05-18T00-00-00-{THREAD}.jsonl"
        self.path.parent.mkdir(parents=True)
        self.total = [0]*6
        self.add_turn("p", NOW-1200000, [8000])

    def event(self, ms, kind, **fields):
        stamp = datetime.fromtimestamp(ms/1000, timezone.utc).isoformat(timespec="milliseconds")
        with self.path.open("a") as stream:
            print(json.dumps(dict(timestamp=stamp[:-6]+"Z", type="event_msg",
                                  payload=dict(type=kind, **fields)), separators=(",", ":")), file=stream)

    def user(self, name, ms):
        self.db.execute("""insert into journal_items values
            (?,?,?,'message','user',1,0,null,'{"body":{}}',?,null,null,null,null)""",
                        (SID, EPOCH, name, ms-1))

    def add_turn(self, name, ms, cached, size=10000):
        self.user(name, ms)
        self.db.execute("""insert into journal_items values
            (?,?,?,'turn',null,1,0,?,?,?, ?,null,null,null)""",
                        (SID, EPOCH, "t"+name, ms+100, json.dumps(dict(body=dict(userItemId=name))),
                         ms, name))
        self.db.execute("""insert into journal_items values
            (?,?,?,'message','assistant',1,0,null,'{}',?,null,?,?,?)""",
                        (SID, EPOCH, "a"+name, ms+1, "t"+name, THREAD, name))
        self.db.commit()
        self.event(ms, "task_started", turn_attribution=dict(turn_id=name))
        for index, c in enumerate(cached):
            last = [size, c, 800, 10, 5, size+10]
            self.total = [x+y for x, y in zip(self.total, last)]
            usage = dict(total_token_usage=dict(zip(FIELDS, self.total)),
                         last_token_usage=dict(zip(FIELDS, last)))
            self.event(ms+index+1, "token_count", info=usage)
            self.event(ms+index+1, "token_count", info=usage)
        self.event(ms+99, "task_complete", root_turn_id=name, turn_id=name)

    def attempt(self, result="sent"):
        self.db.execute("insert into journal_submission_attempts values (?,?,?,?,?,0)",
                        (SID, EPOCH, "op", "q", NOW))
        self.db.commit()
        return dict(session_id=SID, epoch=EPOCH, updated_ms=NOW-1200000, result=result,
                    op="op", delivery="admitted_submitted", cost_ms=NOW, cost_done_ms=NOW+200,
                    cost_anchor="tp", turn_id="tq" if result == "sent" else None)


class Evidence(EvidenceFixture):
    def test_multiple_requests_and_notification_replay(self):
        self.add_turn("q", NOW, [0, 9000])
        a = self.attempt()
        for result in ("sent", "race", "failed"):
            a.update(result=result, turn_id="tq" if result == "sent" else None)
            qs = k.codex_delivery(self.db, self.root, a, NOW+200)
            self.assertEqual([(q.i, q.c) for q in qs], [(10000, 0), (10000, 9000)])

    def test_invalid_or_changing_evidence(self):
        self.add_turn("q", NOW, [9000])
        a = self.attempt()
        original = self.path.read_bytes()
        for changed in (original[:-1], original+original, original.replace(b'20000', b'20001'),
                        original.replace(b'"root_turn_id":"q"', b'"root_turn_id":"x"'),
                        original.replace(b'"turn_attribution"', b'"other"')):
            self.path.write_bytes(changed)
            with self.assertRaises((ValueError, k.Incomplete)):
                k.codex_delivery(self.db, self.root, a, NOW+200)
        self.path.write_bytes(original)
        duplicate = self.path.with_name(self.path.name.replace("T00", "T01"))
        duplicate.symlink_to(self.path)
        with self.assertRaises(ValueError):
            k.codex_delivery(self.db, self.root, a, NOW+200)
        duplicate.unlink()
        self.db.execute("update journal_items set epoch='other' where item_id='aq'")
        with self.assertRaises((ValueError, k.Incomplete)):
            k.codex_delivery(self.db, self.root, a, NOW+200)

    def test_absence_needs_terminal_proof(self):
        self.user("q", NOW)
        a = self.attempt("failed")
        self.assertEqual(k.codex_delivery(self.db, self.root, a, NOW+200), ())
        self.db.execute("update journal_submission_attempts set queued=1")
        with self.assertRaises(k.Incomplete):
            k.codex_delivery(self.db, self.root, a, NOW+200)

    def test_unrelated_later_use_does_not_erase_absence(self):
        self.user("q", NOW)
        a = self.attempt("failed")
        self.add_turn("u", NOW+1000, [8000])
        self.assertEqual(k.codex_delivery(self.db, self.root, a, NOW+1200), ())
        with self.db:
            self.db.execute("update journal_submission_attempts set queued=1")
        with self.assertRaises(k.Incomplete):
            k.codex_delivery(self.db, self.root, a, NOW+1200)

    def test_race_does_not_skip_an_unmapped_interval(self):
        self.add_turn("orphan", NOW-1000, [5000])
        with self.db:
            self.db.execute("delete from journal_items where item_id like '%orphan'")
        self.add_turn("q", NOW, [9000])
        with self.assertRaises((ValueError, k.Incomplete)):
            k.codex_delivery(self.db, self.root, self.attempt("race"), NOW+200)

    def test_append_during_read(self):
        self.add_turn("q", NOW, [9000])
        a = self.attempt()
        original = k.codex_events

        def append(stream, now):
            result = original(stream, now)
            self.event(now, "task_started", turn_attribution=dict(turn_id="other"))
            return result

        with patch.object(k, "codex_events", append), self.assertRaises(BlockingIOError):
            k.codex_delivery(self.db, self.root, a, NOW+200)


class Safety(EvidenceFixture):
    def setUp(self):
        super().setUp()
        self.state.mkdir(mode=0o700)
        self.log = k.ledger(self.state / "keeper.sqlite3")
        self.addCleanup(self.log.close)

    def reserve(self, a):
        with self.log:
            self.log.execute("""insert into attempts(session_id,epoch,updated_ms,result,op,
                delivery,cost_ms,cost_done_ms,cost_anchor,turn_id,provider) values
                (:session_id,:epoch,:updated_ms,:result,:op,:delivery,:cost_ms,:cost_done_ms,
                 :cost_anchor,:turn_id,'codex')""", a)
            k.reserve_codex(self.log, (SID, EPOCH, a["updated_ms"]))

    def test_first_miss_then_timeout_and_resume(self):
        self.add_turn("q", NOW, [0, 9000])
        a = self.attempt()
        self.reserve(a)
        k.resolve_codex(self.log, self.db, self.root, NOW+200)
        row = self.rows("codex_wakes")[0]
        self.assertEqual((row["state"], row["first_cached"], row["input_sum"], row["cached_sum"]),
                         ("miss", 0, 20000, 9000))
        self.reserve(dict(a, result="unknown", updated_ms=NOW, cost_ms=NOW+1000))
        k.resolve_codex(self.log, self.db, self.root, NOW+600999)
        self.assertEqual(k.codex_hold(self.log), "codex_pending")
        k.resolve_codex(self.log, self.db, self.root, NOW+601000)
        self.assertEqual(k.codex_hold(self.log), "codex_cache_streak")
        self.assertEqual(self.rows("codex_wakes")[1]["state"], "unknown")
        config = self.root / "config.json"
        for flag, number, expected in [({}, 2, 1), ({"codex_send": False}, 1, 1),
                                       ({"codex_send": False}, 2, 0), ({"codex_send": False}, 2, 1)]:
            config.write_text(json.dumps(flag))
            with patch("sys.argv", ["keeper.py", "--state-dir", str(self.state), "--config",
                                    str(config), "--resume-codex-cache", str(number)]), \
                    patch.object(k, "wall_ms", return_value=NOW+602000):
                self.assertEqual(k.main(), expected)
        self.assertIsNone(k.codex_hold(self.log))

    def test_late_hit_does_not_replace_timeout_and_new_hit_resets_streak(self):
        self.add_turn("q", NOW, [9000])
        a = self.attempt()
        self.reserve(dict(a, updated_ms=1, result="unknown", cost_ms=NOW-700000))
        k.resolve_codex(self.log, self.db, self.root, NOW)
        with self.log:
            self.log.execute("update attempts set result='sent' where updated_ms=1")
        self.reserve(a)
        k.resolve_codex(self.log, self.db, self.root, NOW+200)
        self.reserve(dict(a, updated_ms=2, result="unknown", cost_ms=NOW+1000))
        k.resolve_codex(self.log, self.db, self.root, NOW+601000)
        self.assertEqual([r["state"] for r in self.rows("codex_wakes")], ["unknown", "hit", "unknown"])
        self.assertIsNone(k.codex_hold(self.log))


class Weekly(EvidenceFixture):
    def setUp(self):
        super().setUp()
        self.state.mkdir(mode=0o700)
        self.log = k.ledger(self.state / "keeper.sqlite3")
        self.addCleanup(self.log.close)
        self.week = k.week_start(NOW)
        self.now = self.week+k.WEEK+65*k.MINUTE
        self.config = self.root / "config.json"
        self.config.write_text('{"codex_send":false}')

    def book(self, a):
        with self.log:
            self.log.execute("""insert into attempts(session_id,epoch,updated_ms,result,op,
                delivery,cost_ms,cost_done_ms,cost_anchor,turn_id,provider) values
                (:session_id,:epoch,:updated_ms,:result,:op,:delivery,:cost_ms,:cost_done_ms,
                 :cost_anchor,:turn_id,'codex')""", a)
            self.log.execute("""insert into cost_weeks(provider,week,reservations,status)
                values('codex',?,1,'open') on conflict(provider,week) do update set
                reservations=reservations+1""", (k.week_start(a["cost_ms"]),))

    def command(self, *args):
        import io
        argv = ["keeper.py", "--state-dir", str(self.state), "--orca-dir", str(self.root),
                "--codex-dir", str(self.root), "--config", str(self.config), *(args or ["--weekly-cost"])]
        with patch("sys.argv", argv), patch.object(k, "wall_ms", return_value=self.now), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            code = k.main()
        return code, json.loads(out.getvalue() or "null")

    def test_example_and_repeat(self):
        self.add_turn("q", NOW, [9000])
        self.add_turn("u", NOW+1200000, [8000])
        self.book(self.attempt())
        code, report = self.command()
        self.assertEqual((code, report["status"]), (0, "empty"))
        data = report["codex"]
        self.assertEqual((data["wake"], data["saved"], data["status"], data["saved_tokens"]),
                         (1360000, 6080000, "under", 8000))
        self.assertEqual(self.command(), (code, report))

    def test_pricing_boundaries_and_independent_stop(self):
        self.add_turn("q", NOW, [9000], 272000)
        self.add_turn("u", NOW+9*k.MINUTE, [8000])
        self.book(self.attempt())
        with self.log:
            self.log.execute("""insert into cost_weeks(provider,week,status,reservations,stop,report)
                values('claude',?,'over',1,'cost_over','{"status":"over"}')""", (self.week,))
        code, report = self.command()
        data = report["codex"]
        self.assertEqual((code, data["wake"], data["saved"], data["stop"]),
                         (2, 210960000, 0, "cost_over"))
        date = datetime.fromtimestamp(self.week/1000, timezone.utc).date().isoformat()
        self.assertEqual(self.command("--resume-cost", date, "--cost-provider", "codex")[0], 0)
        self.assertIsNone(k.cost_hold(self.log, self.now, "codex"))
        self.assertEqual(k.cost_hold(self.log, self.now), "cost_over")

    def test_undelivered_before_next_use_is_equal(self):
        self.user("q", NOW)
        self.book(self.attempt("failed"))
        self.add_turn("u", NOW+1000, [8000])
        code, report = self.command()
        data = report["codex"]
        self.assertEqual((code, data["status"], data["undelivered"], data["manual"]),
                         (0, "equal", 1, True))

    def test_deadline_and_two_unknown_weeks(self):
        a = self.attempt("unknown")
        self.book(dict(a, cost_done_ms=None))
        self.assertEqual(self.command()[0], 75)
        self.now = self.week+k.WEEK+k.DAY_MS
        self.assertIsNone(self.command()[1]["codex"]["stop"])
        self.book(dict(a, updated_ms=NOW, cost_ms=NOW+k.WEEK, cost_done_ms=None))
        self.now += k.WEEK
        code, data = self.command()
        self.assertEqual((code, data["codex"]["stop"]), (2, "cost_unknown_streak"))

    def test_high_band(self):
        self.add_turn("q", NOW, [9000], 272001)
        self.book(self.attempt())
        data = self.command()[1]["codex"]
        self.assertEqual(data["wake"], 421901600)
        self.assertEqual(data["tokens"]["long"], [272001, 9000, 800, 10])

    def test_cross_week(self):
        boundary = self.week+k.WEEK
        self.add_turn("prior", boundary-1800000, [8000])
        self.add_turn("q", boundary-600000, [9000])
        self.add_turn("r", boundary+600000, [9000])
        self.add_turn("u", boundary+1800000, [8000])
        a = self.attempt()
        with self.db:
            self.db.execute("update journal_submission_attempts set submitted_at=?", (boundary-600000,))
            self.db.execute("insert into journal_submission_attempts values (?,?,?,?,?,0)",
                            (SID, EPOCH, "op2", "r", boundary+600000))
        self.book(dict(a, cost_anchor="tprior", cost_ms=boundary-600000, cost_done_ms=boundary-599800))
        self.book(dict(a, cost_ms=boundary+600000, cost_done_ms=boundary+600200,
                       updated_ms=boundary, op="op2", cost_anchor="tq", turn_id="tr"))
        data = self.command()[1]["codex"]
        self.assertEqual((data["wake"], data["saved"], data["crossing"]), (1360000, 0, 1))
        self.now += k.WEEK
        data = self.command()[1]["codex"]
        self.assertEqual((data["wake"], data["saved"]), (1360000, 6080000))

    def test_bad_config(self):
        self.config.write_text('{"codex_send":1}')
        self.assertEqual(self.command()[0], 64)

    def test_concurrent_change_keeps_week_open(self):
        self.add_turn("q", NOW, [9000])
        self.book(self.attempt())
        original = k.codex_events

        def change(stream, now):
            with self.log:
                self.log.execute("update attempts set result='race'")
            return original(stream, now)

        with patch.object(k, "codex_events", change):
            self.assertEqual(self.command()[0], 75)
        self.assertEqual(self.rows("cost_weeks")[0]["status"], "open")


class Patrol(EvidenceFixture):
    options = dict(send=True, owner_log_ready=True, verified=["codex"], codex_send=True,
                   message="[見張り番] test")

    def patrol(self, *, scheduled_ms=None, **changes):
        return k.tick(self.root, self.state, {**self.options, **changes}, self.cli,
                      lambda: self.now, codex_dir=self.root, scheduled_ms=scheduled_ms)

    def cli(self, *args):
        if args[:2] == ("agent", "send"):
            self.calls.append(args)
            self.assertEqual(args[3:], (k.DEFAULT_MESSAGE,))
            self.assertEqual(self.rows("codex_wakes")[-1]["state"], "pending")
            self.add_turn("q", self.now, [9000])
            self.attempt()
            self.now += 200
            return dict(receipt=dict(requestId="req", kind="chat", orcaSessionId=SID,
                                     delivery="admitted_submitted",
                                     chat=dict(sessionId=SID, epoch=EPOCH, operationId="op")))
        if args[:2] == ("agent", "wait"):
            return dict(requestId="req", orcaSessionId=SID, status="done", turn="own", outcome="success")
        return super().cli(*args)

    def test_patrol_timing(self):
        events = []
        log = k.ScheduleLog(SimpleNamespace(orca_cli="fake"), self.state, lambda: NOW)
        clock = iter(range(0, 10**12, 1_000_000))
        def scheduled(*args, **kwargs):
            return k.tick(self.root, self.state, self.options, self.cli, lambda: self.now,
                          codex_dir=self.root, scheduled_ms=NOW)

        with patch.object(log, "write", lambda event, **data: events.append(data)), \
                patch.object(k, "run_once", scheduled), \
                patch("time.monotonic_ns", clock.__next__):
            log.run(NOW, NOW)
            self.assertEqual(events[-1]["exit_code"], 0)
            self.assertEqual([row["result"] for row in self.rows("attempts")], ["sent"])
            timing = events[-1]["timing"]
            for stage, counts in (("candidate", (1, 2, 1, 1)), ("pre_send", (1, 2, 0, 0)),
                                  ("resolve", (1, 2, 0, 1))):
                for part, count in zip(("owners", "journal", "paths", "events"), counts):
                    key = f"codex_{stage}_{part}"
                    self.assertEqual(timing[key], dict(count=count, total_ms=count, max_ms=int(count > 0)), key)
            self.assertEqual(timing["codex_anchor"], dict(count=2, total_ms=18, max_ms=11))
            for key in ("codex_history", "codex_recovery", "turns", "mark", "roles"):
                self.assertEqual(timing[key], dict(count=2, total_ms=2, max_ms=1), key)
            self.assertEqual(timing["history"], dict(count=2, total_ms=18, max_ms=9))
            self.assertEqual(timing["codex_resolve"], dict(count=1, total_ms=11, max_ms=11))
            self.assertEqual(timing["stage1_flush"], dict(count=1, total_ms=1, max_ms=1))
            self.assertEqual(timing["ledger_commit"], dict(count=7, total_ms=7, max_ms=1))
            self.assertEqual(timing["prefix"]["count"], 0)
            with sqlite3.connect(self.state / "keeper.sqlite3") as db:
                db.execute("update codex_wakes set state='pending'")
            log.run(NOW, NOW)
            for part in ("resolve", "resolve_paths", "resolve_events", "resolve_owners"):
                self.assertEqual(events[-1]["timing"]["codex_"+part]["count"], 1)
            self.assertEqual(len(self.rows("attempts")), 1)
            with self.db:
                self.db.execute("delete from journal_items")
            log.run(NOW, NOW)
            timing = events[-1]["timing"]
            self.assertEqual(timing["codex_history"]["count"], 1)
            for key in ("turns", "mark", "codex_recovery", "codex_anchor", "codex_resolve"):
                self.assertEqual(timing[key]["count"], 0, key)

    def scheduled_patrol(self, **changes):
        self.state.mkdir(mode=0o700, exist_ok=True)
        log = k.ScheduleLog(SimpleNamespace(orca_cli="fake"), self.state, lambda: self.now)
        with patch.object(k, "run_once", lambda *a, **kw: self.patrol(scheduled_ms=NOW, **changes)):
            log.run(NOW, NOW)
        finish = json.loads((self.state / "schedule.jsonl").read_text().splitlines()[-1])
        self.assertEqual((finish["event"], finish["exit_code"]), ("finish", 0))
        for secret in ("SECRET", SID, THREAD, str(self.root), "journal_items", "cache-keeper-warmup"):
            self.assertNotIn(secret, json.dumps(finish))
        return finish

    def test_owners_rechecked_before_reservation(self):
        original = self.cli

        def changed(*args):
            if args == ("agent", "list") and args in self.calls:
                with self.db:
                    self.db.execute("""update journal_items set hidden=0 where session_id='other'""")
            return original(*args)

        with self.db:
            self.db.execute("""insert into journal_items
                (rowid,session_id,epoch,kind,root,hidden,codex_thread_id)
                values (-1,'other','old','message',1,1,?)""", (THREAD,))
        self.cli = changed
        timing = self.scheduled_patrol()["timing"]
        for stage in ("candidate", "pre_send"):
            self.assertEqual(timing[f"codex_{stage}_owners"]["count"], 1)
        self.assertEqual(self.rows()[-1]["reason"], "codex_evidence")
        self.assertFalse(self.rows("attempts"))
        self.assertFalse(any(c[:2] == ("agent", "send") for c in self.calls))

    def test_warmup_scope(self):
        queries = []

        class Connection(sqlite3.Connection):
            def execute(db, sql, params=()):
                if "select distinct session_id,epoch from journal_items" in sql:
                    queries.append((sql, params))
                return super().execute(sql, params)

        with patch.object(k, "readonly", lambda p: Connection(p.as_uri()+"?mode=ro", uri=True)):
            self.scheduled_patrol()
            self.assertEqual([args for _, args in queries], [(THREAD,)]*3)
            sql = queries[0][0]
            queries.clear()
            self.agents.clear()
            self.patrol()
            for disabled in (dict(send=False), dict(owner_log_ready=False),
                             dict(codex_send=False), dict(verified=["claude"])):
                self.scheduled_patrol(**disabled)
            self.assertEqual(queries, [])
            for count in (1, 2):
                self.scheduled_patrol()
                self.assertEqual(queries, [(sql, ("cache-keeper-warmup",))]*count)

    def test_warmup_after_flush(self):
        self.agent["state"] = "working"
        observed = []
        fixture = self

        class Connection(sqlite3.Connection):
            def execute(db, sql, params=()):
                if params == ("cache-keeper-warmup",):
                    observed.append((len(fixture.rows()),
                                     len((fixture.state/"stage1.jsonl").read_text().splitlines())))
                return super().execute(sql, params)

        with patch.object(k, "readonly", lambda p: Connection(p.as_uri()+"?mode=ro", uri=True)):
            self.scheduled_patrol()
            self.assertEqual(observed, [(1, 1)])
            self.assertEqual(len(self.rows()), 1)
            with patch.object(k.Decisions, "flush", side_effect=OSError):
                with self.assertRaises(OSError):
                    self.patrol(scheduled_ms=NOW)
            self.assertEqual(observed, [(1, 1)])

    def test_warmup_cursor_and_failures(self):
        with self.db:
            self.db.executemany("""insert into journal_items
                (session_id,epoch,kind,root,hidden,codex_thread_id)
                values (?,1,'message',1,0,'cache-keeper-warmup')""", [("x",), ("y",)])
        self.agent["state"] = "working"

        def step(name):
            nonlocal ns
            trace.append(name)
            ns += 1_900_000
            if failure == name:
                raise sqlite3.OperationalError("SECRET")

        class Cursor(sqlite3.Cursor):
            def __iter__(cursor):
                for row in iter(cursor.fetchone, None):
                    step("row")
                    yield row

            def close(cursor):
                super().close()
                step("close")

        class Connection(sqlite3.Connection):
            def execute(db, sql, params=()):
                if params != ("cache-keeper-warmup",):
                    return super().execute(sql, params)
                step("execute")
                return db.cursor(Cursor).execute(sql, params)

        @contextmanager
        def diagnostics():
            # GC can report unrelated SQLite connections during either patrol.
            with warnings.catch_warnings(), patch("sys.stderr", io.StringIO()) as stream:
                warnings.filterwarnings("ignore", r"unclosed database in <", ResourceWarning)
                yield stream

        def outcome():
            with closing(sqlite3.connect(self.state/"keeper.sqlite3")) as log:
                self.assertEqual(log.execute("pragma user_version").fetchone(), (1,))
                return (list(log.iterdump()), self.observations(), list(self.calls), errors.getvalue())

        with patch.object(k, "warm_codex_owners", return_value=None), diagnostics() as errors:
            self.scheduled_patrol()
            control = outcome()
        self.assertEqual(errors.getvalue(), "")

        with patch.object(k, "readonly", lambda p: Connection(p.as_uri()+"?mode=ro", uri=True)), \
                patch.object(k, "_section_ns", lambda: ns):
            for failure, expected in (("execute", ["execute"]), ("row", ["execute", "row", "close"]),
                                      ("close", ["execute", "row", "row", "close"]),
                                      (None, ["execute", "row", "row", "close"])):
                trace, ns = [], 0
                self.state = self.root/("state-" + (failure or "success"))
                self.calls.clear()
                with diagnostics() as errors:
                    timing = self.scheduled_patrol()["timing"]
                self.assertEqual(outcome(), control)
                self.assertEqual(trace, expected)
                ms = ns // 1_000_000
                self.assertEqual(timing["codex_owner_warmup"], dict(count=1, total_ms=ms, max_ms=ms))
                for key in ("stage1_flush", "codex_anchor", "codex_resolve"):
                    self.assertEqual(timing[key]["total_ms"], 0)
                self.assertFalse(self.rows("attempts"))
                self.assertFalse(self.rows("codex_wakes"))

    def test_delivery_rechecks_multiple_owners(self):
        self.scheduled_patrol()
        with sqlite3.connect(self.state/"keeper.sqlite3") as log:
            log.execute("update codex_wakes set state='pending'")
        with self.db:
            self.db.execute("""insert into journal_items
                (session_id,epoch,kind,root,hidden,codex_thread_id)
                values ('other',1,'message',1,0,?)""", (THREAD,))
        self.agents.clear()
        for minutes, expected in ((1, "pending"), (10, "unknown")):
            self.now = NOW + minutes*k.MINUTE
            timing = self.scheduled_patrol(codex_send=minutes == 1)["timing"]
            self.assertEqual(timing["codex_resolve_owners"]["count"], 1)
            self.assertEqual(timing["codex_owner_warmup"]["count"], 0)
            self.assertEqual(self.rows("codex_wakes")[0]["state"], expected)
        self.assertEqual(len(self.rows("attempts")), 1)

    def test_owner_sets_after_edits(self):
        a, b, newer = (SID, EPOCH), ("other", EPOCH), (SID, "new")
        insert = """insert into journal_items
            (rowid,session_id,epoch,kind,root,hidden,codex_thread_id)
            values (-1,?,?,'message',1,0,?)"""
        reference = """SELECT DISTINCT session_id, epoch FROM journal_items
            WHERE kind='message' AND root=1 AND hidden=0 AND codex_thread_id=?"""

        def check(*expected):
            self.assertEqual(set(self.db.execute(reference, (THREAD,))), set(expected))
            self.assertEqual(set(self.db.execute(k.CODEX_OWNERS, (THREAD,))), set(expected))

        self.db.execute(insert, (*a, THREAD))
        check(a)
        self.db.execute("update journal_items set epoch='new' where rowid=-1")
        check(a, newer)
        self.db.execute("delete from journal_items where rowid=-1")
        self.db.execute(insert, (*newer, THREAD))
        check(a, newer)
        self.db.execute("delete from journal_items where rowid=-1")
        self.db.execute(insert, (*b, THREAD))
        check(a, b)
        for excluded, restored in (("hidden=1", "hidden=0"), ("root=0", "root=1"),
                                   ("kind='status'", "kind='message'"),
                                   ("codex_thread_id='x'", "codex_thread_id=?")):
            with self.subTest(excluded=excluded):
                self.db.execute("update journal_items set "+excluded+" where rowid=-1")
                check(a)
                self.db.execute("update journal_items set "+restored+" where rowid=-1",
                                (THREAD,) if "?" in restored else ())
                check(a, b)
        self.db.execute("delete from journal_items where rowid=-1")
        check(a)
        for edit, expected in (("delete from journal_items", []),
                               ("update journal_items set hidden=1", []),
                               ("update journal_items set root=0", []),
                               ("update journal_items set codex_thread_id='x'", []),
                               ("update journal_items set session_id='other'", [b])):
            self.db.execute("savepoint original")
            self.db.execute(edit+" where item_id='ap'")
            check(*expected)
            self.db.execute("rollback to original")
            self.db.execute("release original")

    def test_owner_row_reuse_and_database_replacement(self):
        path = self.root/"agent-session-domain.db"
        with self.db:
            self.db.execute("""insert into journal_items
                (rowid,session_id,epoch,kind,root,hidden,codex_thread_id)
                values (-1,'other',1,'message',1,0,'unrelated')""")
        timing = self.scheduled_patrol(exclude=[SID])["timing"]
        self.assertEqual(timing["codex_owner_warmup"]["count"], 1)
        maximum = self.db.execute("select max(rowid) from journal_items").fetchone()
        for replace in (False, True):
            if replace:
                self.db.close()
                path.unlink()
                path.write_bytes(snapshot)
                self.db = sqlite3.connect(path)
                self.addCleanup(self.db.close)
            else:
                snapshot = path.read_bytes()
            with self.db:
                self.db.execute("delete from journal_items where rowid=-1")
                self.db.execute("""insert into journal_items
                    (rowid,session_id,epoch,kind,root,hidden,codex_thread_id)
                    values (-1,'other',1,'message',1,0,?)""", (THREAD,))
            self.assertEqual(self.db.execute("select max(rowid) from journal_items").fetchone(), maximum)
            timing = self.scheduled_patrol()["timing"]
            self.assertEqual(timing["codex_candidate_owners"]["count"], 1)
            self.assertEqual(self.rows()[-1]["reason"], "codex_evidence")
            self.assertFalse(self.rows("attempts"))

    def test_warmup_with_broken_timing(self):
        self.agents.clear()
        queries = []
        readonly = k.readonly

        def traced(path):
            db = readonly(path)
            db.set_trace_callback(queries.append)
            return db

        with patch.object(k, "readonly", traced), patch.object(k, "_section_ns", side_effect=ValueError):
            self.assertNotIn("timing", self.scheduled_patrol())
            self.agents.append(self.agent)
            self.assertNotIn("timing", self.scheduled_patrol())
        self.assertEqual(sum("cache-keeper-warmup" in q for q in queries), 1)
        self.assertEqual(self.rows("codex_wakes")[0]["state"], "hit")

    def test_owner_sql_errors_do_not_trigger_warmup(self):
        queries = []

        class Connection(sqlite3.Connection):
            def execute(db, sql, params=()):
                if sql == k.CODEX_OWNERS:
                    queries.append(params)
                    if len(queries) == fail_at:
                        raise sqlite3.OperationalError("SECRET")
                return super().execute(sql, params)

        with patch.object(k, "readonly", lambda p: Connection(p.as_uri()+"?mode=ro", uri=True)):
            fail_at = 2
            self.scheduled_patrol()
            self.assertEqual(queries, [(THREAD,)]*2)
            self.assertFalse(self.rows("attempts"))
            self.assertEqual(self.rows()[-1]["reason"], "codex_evidence")
            queries.clear()
            fail_at = 3
            self.scheduled_patrol()
            self.assertEqual(queries, [(THREAD,)]*3)
            self.assertEqual(self.rows("codex_wakes")[0]["state"], "pending")
            self.agents.clear()
            self.now += 10*k.MINUTE
            queries.clear()
            fail_at = 1
            self.scheduled_patrol()
            self.assertEqual(queries, [(THREAD,)])
            self.assertEqual(self.rows("codex_wakes")[0]["state"], "unknown")
            self.assertEqual(len(self.rows("attempts")), 1)

    def test_candidate_boundaries_and_short_circuit(self):
        ns = 0
        failure = None
        journal, rollouts, events = k.codex_journal, k.rollouts, k.codex_events

        class Connection(sqlite3.Connection):
            def execute(db, sql, *args):
                nonlocal ns
                if "select distinct session_id,epoch from journal_items" not in sql:
                    return super().execute(sql, *args)
                ns += 2_000_000
                if failure == "execute":
                    raise sqlite3.DatabaseError("SECRET")
                cursor = super().execute(sql, *args)

                def fetchall():
                    nonlocal ns
                    ns += 3_000_000
                    if failure == "fetch":
                        raise sqlite3.DatabaseError("SECRET")
                    return cursor.fetchall()

                return SimpleNamespace(fetchall=fetchall)

        def scan(root, depth=0):
            nonlocal ns
            yield from rollouts(root, depth)
            if depth == 0:
                ns += 7_000_000
                if failure == "scan":
                    raise OSError("SECRET")

        def parse(stream, now):
            nonlocal ns
            ns += 11_000_000
            if failure == "parse":
                stream.readline()
                raise ValueError("SECRET")
            return events(stream, now)

        def query(db, key):
            nonlocal ns
            ns += next(delays)
            return journal(db, key)

        # Another owner makes the final comparison fail even when all reads succeed.
        with self.db:
            self.db.execute("""insert into journal_items values
                ('other',?,'extra','message','assistant',1,0,null,'{}',1,null,null,?,?)""",
                            (EPOCH, THREAD, "p"))
        with patch.object(k, "readonly", lambda path: Connection(path.as_uri()+"?mode=ro", uri=True)), \
                patch.object(k, "_section_ns", lambda: ns), patch.object(k, "rollouts", scan), \
                patch.object(k, "codex_events", parse), patch.object(k, "codex_journal", query):
            for failure, elapsed in (("scan", 0), ("parse", 0), ("execute", 2), ("fetch", 5), (None, 5)):
                delays = iter((800_000, 700_000))
                timing = self.scheduled_patrol()["timing"]
                self.assertEqual(self.rows()[-1]["reason"], "codex_evidence")
                self.assertFalse(self.rows("attempts"))
                parsed = int(failure != "scan")
                verified = int(elapsed > 0)
                self.assertEqual(timing["codex_owner_warmup"]["count"], 1-verified)
                for part, count, total, longest in (
                        ("paths", 1, 7, 7), ("events", parsed, 11*parsed, 11*parsed),
                        ("journal", 1+verified, verified, 0),
                        ("owners", verified, elapsed, elapsed)):
                    self.assertEqual(timing["codex_candidate_"+part],
                                     dict(count=count, total_ms=total, max_ms=longest), (failure, part))
                    for stage in ("pre_send", "resolve"):
                        self.assertEqual(timing[f"codex_{stage}_{part}"]["count"], 0)

    def test_two_candidates_share_scan_and_parse_but_check_owners_twice(self):
        self.agents.append(dict(self.agent, orcaSessionId="second"))
        with self.db:
            self.db.execute("insert into journal_chat_state values ('second',?)", (EPOCH,))
            self.db.execute("""insert into journal_items select 'second',epoch,item_id,kind,
                message_role,root,hidden,turn_completed_at,payload_json,sequence,provider_turn_id,
                turn_item_id,codex_thread_id,codex_turn_id from journal_items""")
        timing = self.scheduled_patrol()["timing"]
        self.assertEqual([row["reason"] for row in self.rows()], ["codex_evidence"]*2)
        self.assertFalse(self.rows("attempts"))
        self.assertEqual(timing["codex_owner_warmup"]["count"], 0)
        for part, count in (("owners", 2), ("journal", 4), ("paths", 1), ("events", 1)):
            self.assertEqual(timing["codex_candidate_"+part]["count"], count)

    def test_failed_measurement_preserves_send_and_pending_deadline(self):
        add = k.PatrolTiming.add

        def broken(timing, name, elapsed):
            if name.endswith("_events"):
                raise RuntimeError("SECRET")
            add(timing, name, elapsed)

        with patch.object(k.PatrolTiming, "add", broken):
            self.assertNotIn("timing", self.scheduled_patrol())
            self.assertEqual(self.rows("codex_wakes")[0]["state"], "hit")
            with sqlite3.connect(self.state / "keeper.sqlite3") as db:
                db.execute("update codex_wakes set state='pending'")
            with patch.object(k, "codex_events", side_effect=ValueError("SECRET")):
                for minutes, state in ((1, "pending"), (10, "unknown")):
                    self.now = NOW + minutes*k.MINUTE
                    self.assertNotIn("timing", self.scheduled_patrol())
                    self.assertEqual(self.rows("codex_wakes")[0]["state"], state)
        self.assertIn("timing", self.scheduled_patrol())
        self.assertEqual([row["result"] for row in self.rows("attempts")], ["sent"])
        self.assertEqual(sum(call[:2] == ("agent", "send") for call in self.calls), 1)

    def test_event_clock_failure_preserves_business_exception(self):
        rollouts = k.rollouts
        error = RuntimeError("SECRET")

        def scan(root, depth=0):
            nonlocal remaining
            yield from rollouts(root, depth)
            if not depth:
                remaining = until_failure

        def clock():
            nonlocal remaining
            remaining -= 1
            if remaining == 0:
                raise OSError("SECRET")
            return 0

        with patch.object(k, "rollouts", scan), patch.object(k, "_section_ns", clock):
            # The paths end is followed by the events start and end.
            for until_failure in (2, 3):
                remaining = 0
                with patch.object(k, "codex_events", side_effect=error):
                    with self.assertRaises(RuntimeError) as raised:
                        self.scheduled_patrol()
                    self.assertIs(raised.exception, error)
                    self.assertEqual(remaining, 0)
                    line = (self.state / "schedule.jsonl").read_text().splitlines()[-1]
                    self.assertEqual(json.loads(line)["event"], "start")
                with patch.object(k, "codex_events", side_effect=ValueError("SECRET")):
                    self.assertNotIn("timing", self.scheduled_patrol())
                    self.assertEqual(self.rows()[-1]["reason"], "codex_evidence")
                    self.assertFalse(self.rows("attempts"))
            self.assertNotIn("timing", self.scheduled_patrol())
            self.assertEqual([row["result"] for row in self.rows("attempts")], ["sent"])
        self.assertIn("timing", self.scheduled_patrol())

    def test_real_completion_clock(self):
        # Orca stores Unix milliseconds in a REAL column.
        with self.db:
            self.db.execute("update journal_items set turn_completed_at=cast(turn_completed_at as real)")
        self.patrol()
        row = self.observations()[-1]
        self.assertEqual((row["window_ms"], row["c"], row["window_in_range"]),
                         (NOW-1200000+100, (1200000-100)/60000, True))
        self.assertEqual([a["result"] for a in self.rows("attempts")], ["sent"])

    def test_enable_and_settle_once(self):
        for change in (dict(codex_send=False), dict(send=False), dict(verified=[]),
                       dict(owner_log_ready=False), dict(exclude=[SID], always=[SID])):
            self.patrol(**change)
            self.assertFalse(self.rows("attempts"))
        self.assertEqual(self.patrol(), 0)
        self.assertEqual([a["result"] for a in self.rows("attempts")], ["sent"])
        self.assertEqual(self.rows("codex_wakes")[0]["state"], "hit")
        self.assertEqual(self.rows("cost_weeks")[0]["provider"], "codex")
        self.patrol(codex_send=False)
        self.assertEqual(len(self.rows("attempts")), 1)

    def test_changed_evidence_on_last_list(self):
        original = self.cli

        def changed(*args):
            if args == ("agent", "list") and args in self.calls:
                self.path.write_bytes(self.path.read_bytes()+b"{")
            return original(*args)

        self.cli = changed
        self.patrol()
        self.assertFalse(self.rows("attempts"))

    def test_input_and_mixed_quota(self):
        self.patrol(codex_send=False)
        with sqlite3.connect(self.state/"keeper.sqlite3") as log:
            log.executemany("""insert into attempts(session_id,epoch,updated_ms,result,quota_day)
                values(?,'older',?,'failed',?)""", [(SID, n, NOW//k.DAY_MS) for n in range(23)])
        for age in (60000, 60001):
            with self.db:
                self.db.execute("update journal_items set payload_json=? where item_id='p'",
                                (json.dumps(dict(body=dict(typedBy=dict(by="device")),
                                                 observedAt=NOW-age)),))
            self.patrol(always=[SID])
            self.assertEqual(len(self.rows("attempts")), 23+(age > 60000))
        self.now += 1200000
        self.agent["updatedAt"] = NOW+200
        self.patrol(always=[SID])
        self.assertEqual(self.rows()[-1]["reason"], "daily_limit")

    def test_invalid_response_no_retry(self):
        original = self.cli

        def broken(*args):
            if args[:2] == ("agent", "send"):
                self.calls.append(args)
                return {"receipt": "invalid"}
            return original(*args)

        self.cli = broken
        self.assertEqual(self.patrol(), 2)
        self.agent["updatedAt"] += 1
        self.patrol(always=[SID])
        self.assertEqual(len(self.rows("attempts")), 1)
        self.assertEqual(len([a for a in self.calls if a[:2] == ("agent", "send")]), 1)
        self.assertEqual(self.rows("codex_wakes")[0]["state"], "pending")

    def test_race_turn_is_not_work(self):
        original = self.cli

        def race(*args):
            result = original(*args)
            if args[:2] == ("agent", "wait"):
                result["turn"] = "shared"
            return result

        self.cli = race
        self.patrol()
        self.now = NOW+1200000
        self.agent["updatedAt"] = NOW+200
        timing = self.scheduled_patrol(codex_send=False)["timing"]
        self.assertGreater(timing["codex_recovery"]["count"], 0)
        for stage in ("candidate", "pre_send", "resolve"):
            self.assertEqual(timing[f"codex_{stage}_journal"]["count"], 0)
        row = self.observations()[-1]
        self.assertEqual((row["streak"], row["a"]), (1, (2400000-100)/60000))

    def test_finished_and_unknown(self):
        with self.org:
            self.org.execute("insert into dispatch_contexts values('d','run',?,'completed',1)", (SID,))
        self.patrol()
        self.assertEqual(self.rows()[-1]["reason"], "finished")
        with self.org:
            self.org.execute("update dispatch_contexts set status='other'")
        self.patrol(always=[SID])
        self.assertFalse(self.rows("attempts"))
        with self.org:
            self.org.execute("update dispatch_contexts set status='failed'")
        self.bots = [dict(name="bot", paused=False)]
        self.patrol()
        self.assertEqual(self.rows()[-1]["reason"], "home")
        self.assertEqual(len(self.rows("attempts")), 1)

    def test_mixed_ten_including_cli_errors(self):
        with self.db:
            for n in range(10):
                sid = f"example-{n}"
                self.agents.append(dict(self.agent, agent="claude", orcaSessionId=sid,
                                        updatedAt=NOW-55*k.MINUTE))
                self.db.execute("insert into journal_chat_state values (?,?)", (sid, EPOCH))
                self.db.execute("""insert into journal_items values
                    (?,?,'old','turn',null,1,0,?,'{"body":{}}',1,null,null,null,null)""",
                                (sid, EPOCH, NOW-55*k.MINUTE))
        original = self.cli

        def fail(*args):
            if args[:2] == ("agent", "send"):
                raise TimeoutError
            return original(*args)

        self.cli = fail
        self.patrol(verified=["claude", "codex"])
        self.assertEqual([r["provider"] for r in self.rows("attempts")], ["codex"]+["claude"]*9)
        self.assertEqual(self.rows()[-1]["result"], "limit")

    def test_last_list_change_and_no_promotion(self):
        original = self.cli

        def change(*args):
            if args == ("agent", "list") and args in self.calls:
                return dict(agents=[dict(self.agent, state="working")], truncated=False)
            return original(*args)

        self.cli = change
        self.patrol(always=[SID])
        self.assertFalse(self.rows("attempts"))
        self.agent.update(state="blocked")
        self.calls.clear()
        self.patrol(always=[SID])
        self.assertEqual(self.calls.count(("agent", "list")), 1)

    def test_day_boundary_during_recheck(self):
        self.now = (NOW//k.DAY_MS+1)*k.DAY_MS-1
        self.add_turn("edge", self.now-1200000, [8000])
        self.agent["updatedAt"] = self.now-1200000
        original = self.cli

        def change(*args):
            if args == ("agent", "list") and args in self.calls:
                self.now += 1
            return original(*args)

        self.cli = change
        self.patrol()
        self.assertFalse(self.rows("attempts"))

    def test_live_worker_pulse_and_pause(self):
        import os
        with self.org:
            self.org.execute("insert into runs values('run',?)", (SID,))
            self.org.execute("insert into dispatch_contexts values('d','run','child','dispatched',1)")
            self.org.execute("insert into dispatch_contexts values('f','other',?,'completed',2)", (SID,))
        self.patrol(always=[SID])
        self.assertEqual(self.rows()[-1]["reason"], "worker_unknown")
        self.workers = [dict(dispatchId="d", runId="run", dispatchStatus="dispatched",
                             projection=dict(liveness=dict(verdict="live"), outcome="in_progress"))]
        pulse = self.root / ".workbench/coordinate/pulse.state.json"
        pulse.parent.mkdir(parents=True)
        pulse.write_text(json.dumps(dict(pid=os.getpid(), status="running", run_id="run")))
        self.patrol(always=[SID])
        self.assertEqual(self.observations()[-1]["control"], "coord_pulse")
        pulse.unlink()
        self.bots = [dict(name="example", paused=True)]
        self.patrol(always=[SID])
        self.assertFalse(self.rows("attempts"))
        self.bots.clear()
        self.patrol()
        self.assertEqual(self.rows()[-1]["reason"], "workers")
        self.assertEqual(len(self.rows("attempts")), 1)

    def test_stops_and_duplicate(self):
        self.patrol(codex_send=False)
        with sqlite3.connect(self.state/"keeper.sqlite3") as log:
            log.execute("""insert into cost_weeks(provider,week,reservations,status,stop)
                values('codex',?,1,'over','cost_over')""", (k.week_start(NOW)-k.WEEK,))
            log.execute("""insert into codex_wakes(session_id,epoch,updated_ms,seq,state,stop)
                values('old','old',1,1,'miss','codex_cache_streak')""")
        timing = self.scheduled_patrol(always=[SID])["timing"]
        self.assertEqual(timing["codex_owner_warmup"]["count"], 1)
        self.assertEqual(self.rows()[-1]["reason"], "codex_cache_streak")
        with sqlite3.connect(self.state/"keeper.sqlite3") as log:
            log.execute("update codex_wakes set resumed_ms=?", (NOW,))
        self.patrol(always=[SID])
        self.assertEqual(self.rows()[-1]["reason"], "cost_over")
        with sqlite3.connect(self.state/"keeper.sqlite3") as log:
            log.execute("update cost_weeks set resumed_ms=?", (NOW,))
            log.execute("insert into window_attempts values (?,?,?)", (SID, EPOCH, NOW-1199900))
        self.agent["updatedAt"] += 1
        self.patrol(always=[SID])
        self.assertEqual(self.rows()[-1]["result"], "duplicate")
        self.assertFalse(self.rows("attempts"))

    def test_observation_does_not_read_text_or_rollout(self):
        with patch.object(k, "codex_events", side_effect=AssertionError):
            self.patrol(send=False)
        self.assertFalse(any(call[:2] == ("agent", "read") for call in self.calls))


class Guide(TickFixture):
    def test_configuration_and_first_week_sql(self):
        from pathlib import Path
        root = Path(k.__file__).parent
        self.assertIs(k.load_config(root/"config.example.json")["codex_send"], False)
        sample = (root/"README.md").read_text().split("## Codex の有効化")[1]
        config = self.root/"config.json"
        config.write_text(sample.split("```json\n")[1].split("```")[0])
        options = k.load_config(config)
        self.assertTrue(options["codex_send"])
        self.assertIn("codex", options["verified"])
        section = (root/"docs/evaluation.md").read_text().split("## Codex の初週報告")[1]
        sql = section.split("```sql\n")[1].split("```")[0]
        db = k.ledger(self.root/"example.db")
        self.addCleanup(db.close)
        for n, state in enumerate(("hit", "miss", "pending", "unknown")):
            db.execute("""insert into attempts(session_id,epoch,updated_ms,cost_ms,provider)
                values(?,?,?,?,'codex')""", (SID, EPOCH, n, NOW+n*k.DAY_MS))
            db.execute("""insert into codex_wakes(session_id,epoch,updated_ms,seq,state)
                values(?,?,?,?,?)""", (SID, EPOCH, n, n+1, state))
        for days, expected in [(0, (0, None)), (1, (1, 1)), (2, (2, 0.5)), (8, (4, 0.5))]:
            params = dict(start_ms=NOW, as_of=NOW+days*k.DAY_MS)
            details, summary, weeks = [db.execute(q, params).fetchall() for q in sql.split(";") if q.strip()]
            self.assertEqual((len(details), summary[0][-1]), expected)
            self.assertEqual(weeks, [])
