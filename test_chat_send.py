"""Orca chat policy, independent of model and harness."""
import json
import sqlite3
import subprocess
import sys

import keeper as k
from test_keeper import EPOCH, NOW, SID, TickFixture


class ChatSend(TickFixture):
    def assistant_clock(self, completed, observed):
        with self.db:
            self.db.execute("alter table journal_items add column turn_item_id")
            self.db.execute("alter table journal_items add column ordinal")
            self.db.execute("update journal_items set turn_completed_at=?", (completed,))
            for ordinal, root, hidden, value in [(1, 1, 0, NOW - 70 * 60000), (2, 1, 0, observed),
                                                  (3, 0, 0, NOW), (4, 1, 1, NOW)]:
                payload = {} if value is None else dict(observedAt=value)
                self.db.execute("""insert into journal_items values
                    (?,?,?,'message','assistant',?,?,null,?,1,'turn:initial',?)""",
                    (SID, EPOCH, str(ordinal), root, hidden, json.dumps(payload), ordinal))

    def check_hook(self, seconds):
        observed = NOW - 55 * 60000
        completed = observed + seconds * 1000
        self.assistant_clock(completed, observed)

        def lost(*args):
            if args[:2] == ("agent", "send"):
                raise TimeoutError
            return TickFixture.cli(self, *args)

        self.cli = lost
        self.tick(send=True)
        row, = self.observations()
        self.assertEqual(row["window_ms"], observed)
        self.assertEqual((row["c"], row["send_c"]), (55, 55))
        self.assertEqual(self.rows("attempts")[0]["previous_completed_ms"], observed)
        self.assertEqual(self.rows("window_attempts")[0]["completed_ms"], completed)

    def test_long_end_hook(self):
        self.check_hook(600)

    def test_shorter_end_hook(self):
        self.check_hook(371)

    def test_missing_last_observation(self):
        self.assistant_clock(NOW - 55 * 60000, None)
        self.tick()
        self.assertEqual(self.observations()[-1]["c"], 55)

    def test_window_policy(self):
        self.assistant_clock(NOW - 20 * 60000, NOW - 55 * 60000)
        for provider, age in (("codex", 20), ("antigravity", 55), ("future", 55)):
            self.agent["agent"] = provider
            self.tick()
            self.assertEqual(self.observations()[-1]["c"], age)
        with self.db:
            self.db.execute("update journal_items set payload_json=? where ordinal=2",
                            (json.dumps(dict(observedAt=NOW)),))
        self.tick()
        self.assertEqual(self.observations()[-1]["c"], 20)

    def test_reconcile_error_allows_send(self):
        self.tick()
        with sqlite3.connect(self.state / "keeper.sqlite3") as log:
            log.execute("""insert into attempts(session_id,epoch,updated_ms,result,op,attempted_ms)
                values(?,?,1,'failed','op',?)""", (SID, EPOCH, NOW - 1000))
        with self.db:
            self.db.execute("drop table journal_events")

        def lost(*args):
            if args[:2] == ("agent", "send"):
                self.calls.append(args)
                raise TimeoutError
            return TickFixture.cli(self, *args)

        self.cli = lost
        self.tick(send=True)
        self.assertTrue(any(args[:2] == ("agent", "send") for args in self.calls))
        self.assertEqual(self.observations()[-2]["kind"], "reconcile_skipped")

    def test_retired_commands_are_rejected(self):
        for option in ("--weekly-cost", "--resume-cost=2030-01-07", "--resume-codex-cache=1",
                       "--cost-provider=codex"):
            with self.subTest(option=option):
                result = subprocess.run(
                    [sys.executable, "-IB", k.__file__, "--state-dir", str(self.state),
                     "--orca-dir", str(self.root), option], capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertIn("unrecognized arguments", result.stderr)

    def test_codex_wake_switch(self):
        self.assistant_clock(NOW - 20 * k.MINUTE, NOW - 55 * k.MINUTE)
        self.agent["agent"] = "codex"
        self.bots = [dict(name="sample", paused=False)]
        path = self.root / "config.json"

        def lost(*args):
            if args[:2] == ("agent", "send"):
                self.calls.append(args)
                raise TimeoutError
            return TickFixture.cli(self, *args)

        self.cli = lost
        for enabled in (False, True):
            path.write_text(json.dumps(dict(send=True, providers={"codex": {"enabled": enabled}},
                                            codex_send=not enabled, always=[SID])))
            self.tick(**k.load_config(path))
            if not enabled:
                row = self.observations()[-1]
                self.assertEqual((row["control"], row["effective"]), ("provider_disabled", "none"))
                self.assertFalse(self.rows("attempts"))
                self.assertFalse(self.rows("window_attempts"))
                self.assertFalse(any(a[:2] == ("agent", "send") for a in self.calls))
        self.assertEqual([r["provider"] for r in self.rows("attempts")], ["codex"])

    def test_switch_to_codex_before_reservation(self):
        self.assistant_clock(NOW - 20 * k.MINUTE, NOW - 55 * k.MINUTE)

        def switch(*args):
            if args == ("agent", "list") and args in self.calls:
                self.agent["agent"] = "codex"
            return TickFixture.cli(self, *args)

        self.cli = switch
        self.tick(send=True, providers={"codex": {"enabled": False}})
        self.assertEqual(self.observations()[-1]["result"], "changed")
        self.assertFalse(self.rows("attempts"))

    def test_codex_switch_requires_boolean(self):
        path = self.root / "config.json"
        for value in (0, 1, None, "false"):
            path.write_text(json.dumps(dict(providers={"codex": {"enabled": value}})))
            with self.assertRaises(ValueError):
                k.load_config(path)

    def test_provider_validation(self):
        path = self.root / "config.json"
        for bad in ([], {"codez": {}}, {"codex": None}, {"claude": {"start": 1}},
                    *({"codex": opts} for opts in (
                        dict(interval_minutes=0), dict(interval_minutes=True),
                        dict(interval_minutes=7), dict(start_minutes=0),
                        dict(start_minutes=18.5), dict(end_minutes="24"),
                        dict(end_minutes=61), dict(end_minutes=18)))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                path.write_text(json.dumps(dict(providers=bad)))
                k.load_config(path)

    def test_short_window_at_both_checks(self):
        self.assistant_clock(NOW - k.MINUTE, NOW - k.MINUTE)
        self.agent["agent"] = "codex"
        options = dict(interval_minutes=1, start_minutes=1, end_minutes=2)

        def lost(*args):
            if args[:2] == ("agent", "send"):
                raise TimeoutError
            return TickFixture.cli(self, *args)

        self.cli = lost
        self.tick(send=True, providers={"codex": options})
        self.assertEqual(len(self.rows("attempts")), 1)
        self.now += k.MINUTE
        self.tick(providers={"codex": options})
        self.assertFalse(self.observations()[-1]["in_window"])

    def test_codex_disabled_mixed_chats(self):
        self.check_chats(dict(providers={"codex": {"enabled": False}}), ["claude", "antigravity", "dsh", "future"])

    def test_all_chats_ignore_legacy_gates(self):
        self.check_chats({}, ["claude", "codex", "antigravity", "dsh", "future"])

    def check_chats(self, options, expected):
        self.agents.clear()
        for provider, age in (("claude", 55), ("codex", 20), ("antigravity", 55), ("dsh", 55),
                              ("future", 55), ("terminal", 55)):
            self.agents.append(dict(self.agent, agent=provider, orcaSessionId=provider,
                                    kind="terminal" if provider == "terminal" else "chat",
                                    updatedAt=NOW - 1))
            with self.db:
                self.db.execute("insert into journal_chat_state values (?,?)", (provider, EPOCH))
                self.db.execute("""insert into journal_items select ?,epoch,item_id,kind,message_role,
                    root,hidden,?,payload_json,sequence from journal_items where session_id=?""",
                                (provider, NOW - age * 60000, SID))
        config = self.root / "config.json"
        config.write_text(json.dumps(dict(send=True, owner_log_ready=False, verified=None, start=1, end=2,
                                          codex_send=1, prefix_recheck="old", **options)))

        def lost(*args):
            if args[:2] == ("agent", "send"):
                self.calls.append(args)
                raise TimeoutError
            return TickFixture.cli(self, *args)

        self.cli = lost
        self.assertEqual(self.tick(**k.load_config(config)), 2)
        self.assertEqual([r["provider"] for r in self.rows("attempts")], expected)
        self.assertEqual([a[3:] for a in self.calls if a[1] == "send"], [(k.DEFAULT_MESSAGE,)] * len(expected))
        self.assertEqual([r["timing"] for r in self.rows("attempts")], ["unknown"] * len(expected))
        self.assertFalse(self.rows("cost_weeks"))
        self.assertFalse(self.rows("codex_wakes"))
        self.assertTrue(all(r["window_clock"] == "completed" for r in self.observations()))

    def test_delayed_reply_is_classified_without_saving_text(self):
        self.agent.update(agent="antigravity")
        self.tick()
        with sqlite3.connect(self.state / "keeper.sqlite3") as log:
            log.execute("""insert into attempts(session_id,epoch,updated_ms,request,op,delivery,
                provider,result,orca_only) values(?,?,?,'req','op','admitted_submitted',
                'antigravity','pending',1)""", (SID, EPOCH, NOW - 5000))
        with self.db:
            self.db.execute("alter table journal_items add column turn_item_id")
            self.db.execute("insert into journal_submission_attempts values(?,?,?,?,?,0,null)",
                            (SID, EPOCH, "op", "message", NOW - 5000))
            for item, kind, role, end, body in [
                ("message", "message", "user", None, {}),
                ("turn", "turn", None, NOW, dict(userItemId="message", startedAt=NOW - 4000)),
                ("response", "message", "assistant", None,
                 dict(blocks=[dict(type="text", text=" NO_REPLY ")])),
            ]:
                self.db.execute("insert into journal_items values(?,?,?,?,?,1,0,?,?,?,'turn')",
                                (SID, EPOCH, item, kind, role, end, json.dumps(dict(body=body)), NOW))

        def wait(*args):
            if args[:2] == ("agent", "wait"):
                return dict(requestId="req", orcaSessionId=SID, status="done",
                            turn="own", outcome="success")
            return TickFixture.cli(self, *args)

        self.cli = wait
        self.assertEqual(self.tick(), 0)
        event, = [r for r in self.observations() if r.get("kind") == "reply"]
        for row in (event, self.rows("attempts")[0]):
            self.assertEqual(row["timing"], "unknown")
            self.assertEqual((row["reply"], row["turn_started_ms"], row["turn_completed_ms"],
                              row["result"]), ("no_reply", NOW - 4000, NOW, "sent"))

    def test_legacy_stops_are_preserved_and_ignored(self):
        self.agent.update(agent="antigravity")
        self.tick()
        path = self.state / "keeper.sqlite3"
        with sqlite3.connect(path) as log:
            log.execute("""insert into codex_wakes(session_id,epoch,updated_ms,seq,state,stop)
                           values('old','old',1,1,'miss','codex_cache_streak')""")
            log.execute("""insert into cost_weeks(provider,week,reservations,status,stop)
                           values('claude',0,1,'over','cost_over')""")
            log.execute("""insert into cost_weeks(provider,week,reservations,status)
                           values('codex',0,1,'open')""")
        before = self.rows("cost_weeks"), self.rows("codex_wakes")

        def lost(*args):
            if args[:2] == ("agent", "send"):
                raise TimeoutError
            return TickFixture.cli(self, *args)

        self.cli = lost
        self.assertEqual(self.tick(send=True), 2)
        self.assertEqual(len(self.rows("attempts")), 1)
        self.assertEqual((self.rows("cost_weeks"), self.rows("codex_wakes")), before)


class Settlement(TickFixture):
    def cli(self, *args):
        if args[:2] == ("agent", "send"):
            self.calls.append(args)
            if not self.delivery or len(self.rows("attempts")) > 1:
                return {}
            return dict(receipt=dict(kind="chat", orcaSessionId=SID, requestId="req",
                                     delivery=self.delivery,
                                     chat=dict(sessionId=SID, epoch=EPOCH, operationId="op")))
        if args[:2] == ("agent", "wait"):
            return dict(status="pending")
        return super().cli(*args)

    delivery = "admitted_submitted"

    def check_next_window(self, completed):
        self.assertEqual(sum(a[1] == "send" for a in self.calls), 1)
        self.agent["updatedAt"] = completed
        self.now = completed + 55 * k.MINUTE
        self.tick(send=True, always=[SID])
        self.agent["updatedAt"] += 1
        self.tick(send=True, always=[SID])
        self.assertEqual(sum(a[1] == "send" for a in self.calls), 2)

    def test_rejected_without_item(self):
        self.tick(send=True)
        with self.db:
            self.db.execute("insert into journal_submission_attempts values(?,?, 'op',null,?,0,'rejected')",
                            (SID, EPOCH, NOW))
        self.agent["updatedAt"] += 1
        self.tick(send=True)
        self.assertEqual(self.rows("attempts")[0]["result"], "failed")
        self.assertEqual(self.rows()[-1]["result"], "duplicate")
        self.turn("later", NOW + 1)
        self.check_next_window(NOW + 1)

    def test_accepted_turn_before_wait_finishes(self):
        self.tick(send=True)
        with self.db:
            self.db.execute("insert into journal_submission_attempts values(?,?,'op','input',?,0,'accepted')",
                            (SID, EPOCH, NOW))
            self.db.execute("insert into journal_items values(?,?,'input','message','user',1,0,null,'{}',?)",
                            (SID, EPOCH, NOW))
        self.turn("reply", NOW + 1, user="input")
        self.check_next_window(NOW + 1)
        self.assertEqual(self.rows("attempts")[0]["result"], "sent")

    def test_missing_queue_entry_expires(self):
        self.delivery = "admitted_queued"
        self.tick(send=True)
        self.now += 30 * k.MINUTE - 1
        self.tick()
        self.assertEqual(self.rows()[-1]["reason"], "receipt_unknown")
        self.now += 1
        self.tick()
        self.assertEqual(self.rows("attempts")[0]["result"], "unconfirmed")
        self.turn("later", self.now)
        self.check_next_window(self.now)

    def test_unknown_without_request_superseded(self):
        self.delivery = None
        self.tick(send=True)
        self.assertEqual(self.rows("attempts")[0]["result"], "unknown")
        self.now += 1
        self.turn("later", self.now)
        self.tick()
        self.assertEqual(self.rows("attempts")[0]["result"], "unconfirmed")
        self.check_next_window(self.now)

    def test_old_pending_uses_original_decision_on_first_tick(self):
        self.delivery = "admitted_queued"
        self.tick(send=True)
        with sqlite3.connect(self.state / "keeper.sqlite3") as log:
            log.execute("update attempts set attempted_ms=null")
        self.now += 12 * 60 * k.MINUTE
        self.assertEqual(self.tick(), 0)
        self.assertEqual(self.rows("attempts")[0]["result"], "unconfirmed")

    def test_rejected_resubmitted_before_normal_wake(self):
        self.tick(send=True)
        with self.db:
            self.db.execute("insert into journal_submission_attempts values(?,?,'op',null,?,0,'rejected')",
                            (SID, EPOCH, NOW))
        self.tick()
        arrived = NOW + 4 * 60 * k.MINUTE
        self.now = arrived + 1000
        self.resubmit(arrived)
        self.tick()
        row, = self.rows("attempts")
        self.assertEqual((row["result"], row["arrived_ms"], row["arrival_source"], row["timing"]),
                         ("failed", arrived, "journal", "late"))
        self.assertEqual(self.rows("sends"), [])
        original = self.cli

        def normal_send(*args):
            if args[:2] == ("agent", "send"):
                self.calls.append(args)
                with self.db:
                    self.db.execute("insert into journal_submission_attempts values(?,?,'next','msg',?,0,'accepted')",
                                    (SID, EPOCH, self.now))
                    self.db.execute("insert into journal_items values(?,?,'msg','message','user',1,0,null,'{}',?)",
                                    (SID, EPOCH, self.now))
                self.turn("normal", self.now, user="msg")
                return dict(receipt=dict(kind="chat", orcaSessionId=SID, requestId="next",
                                         delivery=self.delivery,
                                         chat=dict(sessionId=SID, epoch=EPOCH, operationId="next")))
            return original(*args)

        self.cli = normal_send
        self.check_next_window(self.now)
        self.assertEqual([r["result"] for r in self.rows("attempts")], ["failed", "sent"])
        self.assertEqual(len(self.rows("window_attempts")), 2)
        self.assertEqual(len(self.rows("sends")), 1)

    def resubmit(self, arrived, cards=("op",), state="accepted"):
        with self.db:
            self.db.execute("insert into journal_events values(?,?,2,?,?)",
                            (SID, EPOCH, arrived, json.dumps(dict(cards=cards, submissions=["new"]))))
            self.db.execute("insert into journal_submission_attempts values(?,?,'new','orca:new',?,0,?)",
                            (SID, EPOCH, arrived, state))
            self.db.execute("insert into journal_send_receipts values(?,?,'new',?)",
                            (SID, EPOCH, json.dumps(dict(providerItemId="provider:new"))))
            self.turn("reply", arrived + 1000, user="provider:new")
            self.db.execute("""update journal_items set payload_json=json_set(payload_json,'$.body.startedAt',?)
                               where item_id='turn:reply'""", (arrived,))

    def test_queued_draft_resubmitted(self):
        self.delivery = "admitted_queued"
        self.tick(send=True)
        self.now += 31 * k.MINUTE
        self.resubmit(NOW + 1000)
        self.tick()
        row, = self.rows("attempts")
        self.assertEqual((row["result"], row["arrived_ms"], row["arrival_source"], row["timing"]),
                         ("unconfirmed", NOW + 1000, "journal", "on_time"))

    def test_multiple_cards_do_not_identify_the_submission(self):
        self.tick(send=True)
        self.now += 31 * k.MINUTE
        self.resubmit(NOW + 1000, cards=["op", "other"])
        self.tick()
        self.assertIsNone(self.rows("attempts")[0]["arrived_ms"])

    def test_rejected_resubmission_is_not_arrival(self):
        self.tick(send=True)
        self.now += 31 * k.MINUTE
        self.resubmit(NOW + 1000, state="rejected")
        self.tick()
        self.assertIsNone(self.rows("attempts")[0]["arrived_ms"])

    def test_journal_arrival_expires_at_one_day(self):
        self.tick(send=True)
        self.now += k.DAY_MS
        self.turn("old", self.now, user="orca:op")
        with self.db:
            self.db.execute("""update journal_items set payload_json=json_set(payload_json,'$.body.startedAt',?)
                               where item_id='turn:old'""", (NOW + 1000,))
        self.tick()
        self.assertIsNone(self.rows("attempts")[0]["arrived_ms"])

    def test_unconfirmed_late_turn_without_submission(self):
        self.tick(send=True)
        self.now += 30 * k.MINUTE
        self.tick()
        self.now += 60 * k.MINUTE
        self.turn("late", self.now, user="orca:op")
        with self.db:
            self.db.execute("""update journal_items set payload_json=json_set(payload_json,'$.body.startedAt',?)
                               where item_id='turn:late'""", (self.now - 1000,))
        self.tick()
        row, = self.rows("attempts")
        self.assertEqual((row["result"], row["arrived_ms"], row["timing"]),
                         ("unconfirmed", self.now - 1000, "late"))
