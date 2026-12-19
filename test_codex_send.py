import json
import sqlite3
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
            self.tick(always=[SID], send=False, verified=["codex"], owner_log_ready=True)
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


class Weekly(EvidenceFixture):
    def setUp(self):
        super().setUp()
        self.state.mkdir(mode=0o700)
        self.log = k.ledger(self.state / "keeper.sqlite3")
        self.addCleanup(self.log.close)
        self.week = k.week_start(NOW)
        self.now = self.week+k.WEEK+65*k.MINUTE
        self.config = self.root / "config.json"
        self.config.write_text('{"send":false}')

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

    def test_not_sent_excluded_across_weeks(self):
        self.add_turn("q", NOW, [9000])
        self.add_turn("u", NOW+1200000, [8000])
        a = self.attempt()
        self.book(a)
        for n, when in enumerate((NOW-1, self.week+k.WEEK)):
            self.book(dict(a, result="not_sent", op=None, delivery=None, turn_id=None,
                           cost_done_ms=None, cost_ms=when, updated_ms=n))
            with self.log:
                self.log.execute("""insert into codex_wakes(session_id,epoch,updated_ms,seq,state)
                    values(?,?,?,?,'undelivered')""", (SID, EPOCH, n, n+1))
        current = self.command()[1]["codex"]
        self.assertEqual([current[x] for x in ("reservations", "measured", "undelivered", "unknown",
                                               "wake", "saved")], [2, 1, 1, 0, 1360000, 6080000])
        self.now += k.WEEK
        self.path.unlink()
        following = self.command()[1]["codex"]
        self.assertEqual([following[x] for x in ("reservations", "measured", "undelivered",
                                                 "unknown", "wake", "saved")], [1, 0, 1, 0, 0, 0])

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
        self.assertIsNone(self.log.execute(k.STOP_SQL, ("codex",)).fetchone())
        self.assertEqual(k.legacy_hold(self.log, self.now), "cost_over")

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
                   message=k.DEFAULT_MESSAGE)

    def patrol(self, **changes):
        return k.tick(self.root, self.state, {**self.options, **changes}, self.cli,
                      lambda: self.now)

    def cli(self, *args):
        if args[:2] == ("agent", "send"):
            self.calls.append(args)
            self.assertEqual(args[3:], (k.DEFAULT_MESSAGE,))
            self.assertFalse(self.rows("codex_wakes"))
            self.add_turn("q", self.now, [9000])
            self.attempt()
            self.now += 200
            return dict(receipt=dict(requestId="req", kind="chat", orcaSessionId=SID,
                                     delivery="admitted_submitted",
                                     chat=dict(sessionId=SID, epoch=EPOCH, operationId="op")))
        if args[:2] == ("agent", "wait"):
            return dict(requestId="req", orcaSessionId=SID, status="done", turn="own", outcome="success")
        return super().cli(*args)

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
        for change in (dict(send=False),
                       dict(owner_log_ready=False), dict(exclude=[SID], always=[SID])):
            self.patrol(**change)
            self.assertFalse(self.rows("attempts"))
        self.assertEqual(self.patrol(), 0)
        self.assertEqual([a["result"] for a in self.rows("attempts")], ["sent"])
        self.assertFalse(self.rows("codex_wakes"))
        self.assertFalse(self.rows("cost_weeks"))
        self.patrol(send=False)
        self.assertEqual(len(self.rows("attempts")), 1)

    def test_input_and_mixed_quota(self):
        self.patrol(send=False)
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
        self.assertFalse(self.rows("codex_wakes"))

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
        self.assertEqual(self.rows("attempts")[0]["quota_day"], self.now // k.DAY_MS)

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
        self.patrol(send=False)
        with sqlite3.connect(self.state/"keeper.sqlite3") as log:
            log.execute("""insert into cost_weeks(provider,week,reservations,status,stop)
                values('codex',?,1,'over','cost_over')""", (k.week_start(NOW)-k.WEEK,))
            log.execute("""insert into codex_wakes(session_id,epoch,updated_ms,seq,state,stop)
                values('old','old',1,1,'miss','codex_cache_streak')""")
        self.patrol(always=[SID])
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

    def test_observation_does_not_read_rollout(self):
        with patch.object(k, "codex_events", side_effect=AssertionError):
            self.patrol(send=False)
        self.assertFalse(self.rows("attempts"))


class Guide(TickFixture):
    def test_configuration_and_first_week_sql(self):
        from pathlib import Path
        root = Path(k.__file__).parent
        self.assertNotIn("codex_send", k.load_config(root/"config.example.json"))
        sample = (root/"README.md").read_text().split("## 全 chat の有効化")[1]
        config = self.root/"config.json"
        config.write_text(sample.split("```json\n")[1].split("```")[0])
        options = k.load_config(config)
        self.assertTrue(options["send"])
        self.assertTrue(options["owner_log_ready"])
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
