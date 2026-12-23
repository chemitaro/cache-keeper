import json
import sqlite3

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


class EvidenceFixture(TickFixture):
    def setUp(self):
        super().setUp()
        self.agent.update(agent="codex", updatedAt=NOW-1200000)
        self.db.execute("delete from journal_items")
        self.db.execute("alter table journal_items add column turn_item_id")
        self.add_turn("p", NOW-1200000)

    def add_turn(self, name, ms):
        with self.db:
            self.db.execute("""insert into journal_items values
                (?,?,?,'message','user',1,0,null,'{"body":{}}',?,null)""",
                            (SID, EPOCH, name, ms-1))
            self.db.execute("""insert into journal_items values
                (?,?,?,'turn',null,1,0,?,?,?,null)""",
                            (SID, EPOCH, "t"+name, ms+100,
                             json.dumps(dict(body=dict(userItemId=name))), ms))
            self.db.execute("""insert into journal_items values
                (?,?,?,'message','assistant',1,0,null,?,?,?)""",
                            (SID, EPOCH, "a"+name, json.dumps(dict(body=dict(
                                blocks=[dict(type="text", text="NO_REPLY")]))), ms+1, "t"+name))


class Patrol(EvidenceFixture):
    options = dict(send=True)

    def check_unseen_chat(self, name):
        self.agent.update(agent=name, updatedAt=NOW-55*k.MINUTE)
        with self.db:
            self.db.execute("update journal_items set turn_completed_at=? where kind='turn'",
                            (NOW-55*k.MINUTE,))
        self.assertEqual(self.patrol(), 0)
        decision, = self.observations()
        self.assertEqual((decision["effective"], decision["window_in_range"]), ("wake", True))
        self.assertEqual(sum(a[:2] == ("agent", "send") for a in self.calls), 1)
        attempt, = self.rows("attempts")
        for row in (decision, attempt):
            self.assertEqual((row["provider"], row["result"], row["reply"]),
                             (name, "sent", "no_reply"))

    def test_opencode(self):
        self.check_unseen_chat("opencode")

    def test_pi(self):
        self.check_unseen_chat("pi")

    def patrol(self, **changes):
        return k.tick(self.root, self.state, {**self.options, **changes}, self.cli,
                      lambda: self.now)

    def cli(self, *args):
        if args[:2] == ("agent", "send"):
            self.calls.append(args)
            self.assertEqual(args[3:], (k.DEFAULT_MESSAGE,))
            self.assertFalse(self.rows("codex_wakes"))
            self.add_turn("q", self.now)
            with self.db:
                self.db.execute("insert into journal_submission_attempts values (?,?,?,?,?,0,null)",
                                (SID, EPOCH, "op", "q", self.now))
            self.now += 200
            return dict(receipt=dict(requestId="req", kind="chat", orcaSessionId=SID,
                                     delivery="admitted_submitted",
                                     chat=dict(sessionId=SID, epoch=EPOCH, operationId="op")))
        if args[:2] == ("agent", "wait"):
            return dict(requestId="req", orcaSessionId=SID, status="done", turn="own", outcome="success")
        return super().cli(*args)

    def check_timing(self, provider, age, elapsed, expected):
        previous = NOW - age * k.MINUTE
        self.agent.update(agent=provider, updatedAt=NOW - 1)
        with self.db:
            self.db.execute("update journal_items set turn_completed_at=? where kind='turn'",
                            (previous,))
        cli = self.cli

        def pending(*args):
            if args[:2] == ("agent", "wait"):
                return dict(status="pending")
            return cli(*args)

        self.cli = pending
        self.assertEqual(self.patrol(), 2)
        self.cli = cli
        started = previous + elapsed
        self.now = started + 5000
        with self.db:
            self.db.execute("""update journal_items set turn_completed_at=?,
                payload_json=json_set(payload_json,'$.body.startedAt',?) where item_id='tq'""",
                            (self.now, started))
        self.assertEqual(self.patrol(send=False), 0)
        event, = [r for r in self.observations() if r.get("kind") == "reply"]
        for row in (event, self.rows("attempts")[0]):
            self.assertEqual((row["result"], row["timing"]), ("sent", expected))

    def test_timing_claude_at_expiry(self):
        self.check_timing("claude", 55, 3600000, "on_time")

    def test_timing_codex_after_expiry(self):
        self.check_timing("codex", 20, 1800001, "late")

    def test_timing_unlisted_harness(self):
        self.check_timing("future", 55, 3599999, "on_time")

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
                       dict(exclude=[SID], always=[SID])):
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
                    (?,?,'old','turn',null,1,0,?,'{"body":{}}',1,null)""",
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
        self.add_turn("edge", self.now-1200000)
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

    def test_duplicate(self):
        self.patrol(send=False)
        with sqlite3.connect(self.state/"keeper.sqlite3") as log:
            log.execute("insert into window_attempts values (?,?,?)", (SID, EPOCH, NOW-1199900))
        self.agent["updatedAt"] += 1
        self.patrol(always=[SID])
        self.assertEqual(self.rows()[-1]["result"], "duplicate")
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
        self.assertEqual(options, {"send": True})
