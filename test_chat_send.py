"""Orca chat policy, independent of model and harness."""
import json
import sqlite3

import keeper as k
from test_keeper import EPOCH, NOW, SID, TickFixture


class ChatSend(TickFixture):
    def test_all_chats_ignore_legacy_gates(self):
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
        config.write_text(json.dumps(dict(send=True, owner_log_ready=True, verified=[],
                                          codex_send=False, prefix_recheck=True)))

        def lost(*args):
            if args[:2] == ("agent", "send"):
                self.calls.append(args)
                raise TimeoutError
            return TickFixture.cli(self, *args)

        self.cli = lost
        self.assertEqual(self.tick(**k.load_config(config)), 2)
        self.assertEqual([r["provider"] for r in self.rows("attempts")],
                         ["claude", "codex", "antigravity", "dsh", "future"])
        self.assertEqual([a[3:] for a in self.calls if a[1] == "send"], [(k.DEFAULT_MESSAGE,)] * 5)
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
            self.db.execute("insert into journal_submission_attempts values(?,?,?,?,?,0)",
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
            self.assertEqual((row["reply"], row["turn_started_ms"], row["turn_completed_ms"],
                              row["result"]), ("no_reply", NOW - 4000, NOW, "sent"))

    def test_legacy_stops_apply_to_other_harnesses_until_resumed(self):
        self.agent.update(agent="antigravity")
        self.tick()
        config = self.root / "config.json"
        path = self.state / "keeper.sqlite3"
        with sqlite3.connect(path) as log:
            log.execute("""insert into codex_wakes(session_id,epoch,updated_ms,seq,state,stop)
                           values('old','old',1,1,'miss','codex_cache_streak')""")
            log.execute("""insert into cost_weeks(provider,week,reservations,status,stop)
                           values('claude',0,1,'over','cost_over')""")
        self.tick(send=True, owner_log_ready=True)
        self.assertEqual(self.rows()[-1]["reason"], "codex_cache_streak")
        from types import SimpleNamespace
        args = SimpleNamespace(config=config, resume_codex_cache=1)
        config.write_text('{"send":true,"codex_send":false}')
        with self.assertRaises(ValueError):
            k.resume_codex(args, path)
        config.write_text('{"send":false}')
        self.assertEqual(k.resume_codex(args, path), 0)
        self.tick(send=True, owner_log_ready=True)
        self.assertEqual(self.rows()[-1]["reason"], "cost_over")
        self.assertFalse(self.rows("attempts"))

    def test_weekly_snapshot_excludes_new_reservations_in_same_chat(self):
        self.tick()
        week = k.week_start(NOW)
        with sqlite3.connect(self.state / "keeper.sqlite3") as log:
            log.execute("""insert into cost_weeks(provider,week,reservations,status)
                           values('claude',?,1,'open')""", (week,))
            for flag in (0, 1):
                log.execute("""insert into attempts(session_id,epoch,updated_ms,result,
                    provider,cost_ms,cost_done_ms,orca_only) values(?,?,?,'sent','claude',?,?,?)""",
                            (SID, EPOCH, NOW+flag, NOW+flag, NOW+flag, flag))
            self.assertEqual([r["updated_ms"] for r in k.cost_snapshot(log, week)[3]], [NOW])
