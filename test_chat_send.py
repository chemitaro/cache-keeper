"""Orca chat policy, independent of model and harness."""
import json
import sqlite3
import subprocess
import sys

import keeper as k
from test_keeper import EPOCH, NOW, SID, TickFixture


class ChatSend(TickFixture):
    def test_retired_commands_are_rejected(self):
        for option in ("--weekly-cost", "--resume-cost=2030-01-07", "--resume-codex-cache=1",
                       "--cost-provider=codex"):
            with self.subTest(option=option):
                result = subprocess.run(
                    [sys.executable, "-IB", k.__file__, "--state-dir", str(self.state),
                     "--orca-dir", str(self.root), option], capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertIn("unrecognized arguments", result.stderr)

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
        config.write_text(json.dumps(dict(send=True, owner_log_ready=False, verified=None, start=1, end=2,
                                          codex_send=1, prefix_recheck="old")))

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
        self.assertEqual([r["timing"] for r in self.rows("attempts")], ["unknown"] * 5)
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
