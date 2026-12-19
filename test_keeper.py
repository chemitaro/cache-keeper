import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import keeper as k


class Decisions(unittest.TestCase):
    def test_home_only_inside_window(self):
        for minutes, state, expected in [
            (52, "done", "none"),
            (53, "done", "wake"),
            (57.99, "done", "wake"),
            (58, "done", "wake"),
            (58.99, "done", "wake"),
            (59, "done", "miss"),
            (55, "working", "none"),
            (55, "blocked", "none"),
            (55, "waiting", "none"),
        ]:
            self.assertEqual(
                k.decide(k.Chat("a", state, minutes, home=True)).action, expected
            )

        self.assertEqual(
            k.decide(k.Chat("a", "done", 58, home=True), end=58).action, "miss"
        )

    def test_priority_and_missing_data(self):
        for fields, action, reason in [
            (dict(exclude=True, home=True), "wake", "home"),
            (dict(pulse=True, parent=True), "wake", "workers"),
            (dict(always=True), "none", "work_unknown"),
            (dict(parent=True, finished=True), "wake", "workers"),
            (dict(finished=True), "sleep", "finished"),
            (dict(), "none", "work_unknown"),
            (dict(work=179), "wake", "recent"),
            (dict(work=180), "sleep", "idle"),
            (dict(compacted=True, parent=True), "sleep", "compacted"),
            (dict(compacted=True, home=True), "sleep", "compacted"),
            (dict(compacted=True, work=10), "sleep", "compacted"),
        ]:
            self.assertEqual(
                k.decide(k.Chat("a", "done", 58, **fields), 54), (action, reason)
            )
        self.assertEqual(
            k.decide(k.Chat("a", "done", 55, work=180), idle=240).action,
            "wake",
        )


NOW = 2_000_000_000_000
UPDATED = NOW - 55 * 60000
SID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
EPOCH = "11111111-2222-3333-4444-555555555555"


class TickFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "state"
        self.agent = dict(
            kind="chat",
            agent="claude",
            state="done",
            updatedAt=UPDATED,
            orcaSessionId=SID,
            lastAssistantMessage="SECRET",
            worktreeId="repo::" + str(self.root),
        )
        self.agents = [self.agent]
        self.bots = []
        self.workers = []
        self.calls = []
        self.now = NOW
        self.db = sqlite3.connect(self.root / "agent-session-domain.db")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE journal_chat_state(session_id, epoch);
            CREATE TABLE journal_items(session_id, epoch, item_id, kind, message_role, root,
                hidden, turn_completed_at, payload_json, sequence);
            CREATE TABLE journal_submission_attempts(session_id,epoch,message_id,item_id,submitted_at,queued);
            CREATE TABLE journal_send_receipts(session_id,epoch,message_id,payload_json);
        """)
        self.db.execute("insert into journal_chat_state values (?,?)", (SID, EPOCH))
        self.turn("initial", UPDATED)
        self.org = sqlite3.connect(self.root / "orchestration.db")
        self.addCleanup(self.org.close)
        self.org.executescript("""
            CREATE TABLE runs(id,coordinator_orca_session_id);
            CREATE TABLE dispatch_contexts(id,run_id,assignee_orca_session_id,status,dispatched_at);
        """)

    def turn(self, key, completed, size=50000, human=False, user=None):
        body = {
            "contextUsage": {"used": {"usedTokens": size}},
            "outcome": "success",
            "userItemId": user or key,
            "secret": "SECRET",
        }
        if human:
            self.db.execute(
                "insert into journal_items values (?,?,?,'message','user',1,0,null,?,?)",
                (
                    SID,
                    EPOCH,
                    key,
                    json.dumps({"body": {"typedBy": {"by": "host"}}}),
                    completed - 1,
                ),
            )
        self.db.execute(
            "insert into journal_items values (?,?,?,'turn',null,1,0,?,?,?)",
            (
                SID,
                EPOCH,
                "turn:" + key,
                completed,
                json.dumps({"body": body}),
                completed,
            ),
        )
        self.db.commit()

    def cli(self, *args):
        self.calls.append(args)
        if args[:2] == ("agent", "read"):
            return dict(
                orcaSessionId=SID,
                entries=[dict(kind="message", role="user", text="/compact")],
            )
        if args == ("agent", "list"):
            return dict(agents=self.agents, truncated=False)
        if args == ("bot", "list"):
            return dict(bots=self.bots, unreachable=[])
        if args[:2] == ("bot", "chats"):
            return dict(chats=[dict(home=True, id=SID, closed=False)])
        if args[:2] == ("orchestration", "worker-list"):
            return dict(
                workers=self.workers,
                scope={"source": "all"},
                nextCursor=None,
                warnings=[],
            )
        self.fail("unexpected command " + str(args[:2]))

    def tick(self, **config):
        return k.tick(self.root, self.state, config, self.cli, lambda: self.now)

    def rows(self, table="decisions"):
        with sqlite3.connect(self.state / "keeper.sqlite3") as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute("select * from " + table)]

    def observations(self):
        return [
            json.loads(line)
            for line in (self.state / "stage1.jsonl").read_text().splitlines()
        ]


class Tick(TickFixture):
    def test_compaction_and_return(self):
        self.bots = [dict(name="sample-bot", paused=False)]
        self.db.execute("delete from journal_items")
        self.turn("work", NOW - 220 * 60000)
        self.db.execute(
            "insert into journal_items values (?,?,?,'message','user',1,0,null,?,?)",
            (
                SID,
                EPOCH,
                "cmd",
                json.dumps({"body": {"command": {"name": "compact"}}}),
                1,
            ),
        )
        self.db.execute(
            "insert into journal_items values (?,?,?,'status',null,1,0,null,?,?)",
            (
                SID,
                EPOCH,
                "mark",
                json.dumps({"observedAt": UPDATED - 1, "body": {"compaction": {}}}),
                2,
            ),
        )
        self.turn("summary", UPDATED, user="cmd")
        self.tick(always=[SID])
        self.assertEqual(self.rows()[-1]["reason"], "compacted")
        r = self.observations()[-1]
        self.assertEqual(
            (r["role"], r["provider"], r["a"], r["b"], r["c"]),
            ("home", "claude", 220, 55, 55),
        )
        self.assertEqual(
            (r["compacted"], r["control"], r["effective"]), (True, "always", "wake")
        )
        self.turn("returned", UPDATED + 1, size=10, human=True)
        self.tick(exclude=[SID], always=[SID])
        r = self.observations()[-1]
        self.assertEqual(
            (r["compacted"], r["action"], r["control"], r["effective"]),
            (False, "wake", "excluded", "none"),
        )
        self.assertNotIn("SECRET", (self.state / "stage1.jsonl").read_text())

    def test_observe_no_send(self):
        self.assertEqual(self.tick(), 0)
        self.assertEqual(self.rows()[0]["action"], "wake")
        self.assertEqual(self.rows()[0]["result"], "observe")
        self.assertFalse(self.rows()[0]["compact_allowed"])
        self.assertEqual(self.rows("sends"), [])
        self.now += 300000
        self.tick()
        self.tick()
        self.assertEqual(sum(r["action"] == "miss" for r in self.rows()), 0)
        self.assertNotIn(b"SECRET", (self.state / "keeper.sqlite3").read_bytes())

    def test_window_sample_and_hint(self):
        self.now = UPDATED + 52 * 60000
        self.tick()
        self.now = UPDATED + 59 * 60000
        self.tick()
        self.tick()
        early, late, repeat = self.observations()
        self.assertTrue(late["miss"])
        self.assertFalse(repeat["miss"])
        self.assertTrue(early["hint"])
        self.assertFalse(early["compacted"])
        self.assertFalse(early["in_window"])
        self.assertEqual(early["tick_ms"], self.now - 7 * 60000)

    def test_unavailable_hint_and_marker(self):
        def offline(*args):
            if args[:2] == ("agent", "read"):
                raise TimeoutError
            return Tick.cli(self, *args)

        self.cli = offline
        self.db.execute(
            "insert into journal_items values (?,?,?,'status',null,1,0,null,?,?)",
            (
                SID,
                EPOCH,
                "mark",
                json.dumps({"observedAt": NOW + 1, "body": {"compaction": {}}}),
                2,
            ),
        )
        self.db.commit()
        self.tick()
        r = self.observations()[-1]
        self.assertEqual((r["compacted"], r["hint"], r["action"]), (None, None, "wake"))
        self.bots = [dict(name="sample-bot", paused=True)]
        self.tick(always=[SID])
        self.assertEqual(self.observations()[-1]["reason"], "bot_inactive")
        self.assertIsNone(self.observations()[-1]["control"])

    def test_live_dispatch_and_coord_pulse(self):
        self.org.execute("insert into runs values('run',?)", (SID,))
        self.org.execute(
            "insert into dispatch_contexts values('d','run','worker','dispatched',1)"
        )
        self.org.commit()
        self.workers = [
            dict(
                dispatchId="d",
                runId="run",
                dispatchStatus="dispatched",
                projection=dict(liveness=dict(verdict="live"), outcome="in_progress"),
            )
        ]
        self.tick()
        self.assertEqual(self.rows()[-1]["reason"], "workers")
        path = self.root / ".workbench/coordinate/pulse.state.json"
        path.parent.mkdir(parents=True)
        import os

        path.write_text(
            json.dumps(dict(pid=os.getpid(), status="running", run_id="run"))
        )
        self.tick()
        self.assertEqual(self.rows()[-1]["reason"], "workers")
        self.assertEqual(self.observations()[-1]["control"], "coord_pulse")

    def test_long_streak_rechecks_worker(self):
        self.org.execute("insert into runs values('run',?)", (SID,))
        self.org.execute(
            "insert into dispatch_contexts values('d','run','worker','dispatched',1)"
        )
        self.org.commit()
        self.workers = [
            dict(
                dispatchId="d",
                runId="run",
                dispatchStatus="dispatched",
                projection=dict(liveness=dict(verdict="live"), outcome="in_progress"),
            )
        ]
        self.tick()
        self.db.execute("delete from journal_items")
        self.turn("job", NOW - 1500 * 60000)
        with sqlite3.connect(self.state / "keeper.sqlite3") as log:
            for i in range(26):
                self.turn(str(i), UPDATED - i * 3000000)
                log.execute(
                    "insert into attempts(session_id,epoch,updated_ms,result,turn_id) values(?,?,?,'sent',?)",
                    (SID, EPOCH, i, "turn:" + str(i)),
                )
        self.calls.clear()

        def gone(*args):
            if args[:2] == ("orchestration", "worker-list") and args in self.calls:
                self.workers[0]["projection"]["liveness"]["verdict"] = "exited"
            return Tick.cli(self, *args)

        self.cli = gone
        self.tick(send=True, owner_log_ready=True, verified=["claude"])
        row = self.observations()[-1]
        self.assertEqual(
            (row["streak"], row["warning"], row["action"]),
            (26, "no_live_worker", "sleep"),
        )
        self.assertEqual((row["a"], row["c"]), (1500, 55))
        self.turn("real", UPDATED + 10)
        self.tick()
        self.assertEqual(self.observations()[-1]["streak"], 0)

    def test_home_finished_and_human(self):
        self.bots = [dict(name="sample-bot", paused=False)]
        self.tick()
        self.assertEqual(self.rows()[-1]["reason"], "home")
        self.bots = []
        self.org.execute(
            "insert into dispatch_contexts values('d','run',?,'completed',1)", (SID,)
        )
        self.org.commit()
        self.tick()
        self.assertEqual(self.rows()[-1]["action"], "sleep")
        self.org.execute("delete from dispatch_contexts")
        self.org.commit()
        self.db.execute("delete from journal_items")
        self.turn("manual", NOW - 181 * 60000, human=True)
        self.turn("wake", UPDATED)
        with sqlite3.connect(self.state / "keeper.sqlite3") as log:
            log.execute("insert into attempts(session_id,epoch,updated_ms,result,turn_id) values(?,?,?,'sent','turn:wake')",
                        (SID, EPOCH, 1))
        self.tick()
        self.assertEqual(self.rows()[-1]["action"], "sleep")
        self.assertEqual(self.rows()[-1]["compact_allowed"], 0)

    def test_send_receipt_and_dedup(self):
        opts = dict(send=True, owner_log_ready=True, verified=["claude"])

        def submit(*args):
            if args[:2] == ("agent", "send"):
                self.calls.append(args)
                self.db.execute(
                    "insert into journal_submission_attempts values (?,?,?,?,?,0)",
                    (SID, EPOCH, "op", "orca:op", NOW),
                )
                self.db.execute(
                    "insert into journal_send_receipts values (?,?,?,?)",
                    (SID, EPOCH, "op", json.dumps(dict(providerItemId="provider:op"))),
                )
                self.db.execute(
                    "insert into journal_items values (?,?,?,'message','user',1,0,null,?,?)",
                    (SID, EPOCH, "orca:op", '{"body":{}}', NOW),
                )
                self.turn("ping", NOW + 1000, user="provider:op")
                return dict(
                    receipt=dict(
                        kind="chat",
                        orcaSessionId=SID,
                        requestId="req",
                        delivery="admitted_submitted",
                        chat=dict(sessionId=SID, epoch=EPOCH, operationId="op"),
                    )
                )
            if args[:3] == ("agent", "wait", "req"):
                return dict(
                    orcaSessionId=SID,
                    requestId="req",
                    status="done",
                    turn="own",
                    outcome="success",
                )
            return Tick.cli(self, *args)

        self.cli = submit
        self.tick(**opts)
        attempt, = self.rows("attempts")
        self.assertEqual((attempt["cost_ms"], attempt["cost_done_ms"], attempt["cost_anchor"]),
                         (NOW, NOW, "turn:initial"))
        self.assertFalse(self.rows("cost_weeks"))
        self.assertEqual(
            self.rows("sends"),
            [
                dict(
                    session_id=SID,
                    epoch=EPOCH,
                    message_id="orca:op",
                    sent_ms=NOW,
                    kind="wake",
                )
            ],
        )
        self.tick(**opts)
        self.assertEqual(sum(a[:2] == ("agent", "send") for a in self.calls), 1)
        self.agent["updatedAt"] = NOW + 1000
        self.now += 55 * 60000 + 1000
        self.tick()
        self.assertAlmostEqual(self.rows()[-1]["work_min"], 110 + 1 / 60)

    def test_completion_guard(self):
        opts = dict(send=True, owner_log_ready=True, verified=["claude"], always=[SID])
        for completed in (NOW - 60 * 60000, NOW + 1, None):
            self.db.execute(
                "update journal_items set turn_completed_at=?", (completed,)
            )
            self.db.commit()
            self.tick(**opts)
            self.assertEqual(self.observations()[-1]["safety"], "unsafe_c")
            self.assertEqual(self.rows("attempts"), [])
        self.db.execute("delete from journal_items")
        self.turn("fresh", NOW - 58 * 60000)

        def slow(*args):
            if args == ("agent", "list") and args in self.calls:
                self.now += 2 * 60000
            return Tick.cli(self, *args)

        self.calls.clear()
        self.cli = slow
        self.tick(**opts)
        self.assertEqual(self.observations()[-1]["result"], "unsafe_c")
        self.assertEqual(self.observations()[-1]["send_c"], 60)
        self.assertEqual(self.rows("attempts"), [])

    def test_recheck_and_gate(self):
        self.tick(send=True, verified=["claude"])
        self.tick(send=False, owner_log_ready=True)
        self.agent["agent"] = "codex"
        self.tick(send=True, owner_log_ready=True, verified=["codex"])
        self.assertEqual(self.observations()[-1]["action"], "cold")
        self.assertFalse(self.rows("attempts"))
        self.agent["agent"] = "antigravity"
        self.tick(send=True, owner_log_ready=False, verified=["antigravity"])
        self.agent["agent"] = "claude"
        count = 0

        def changed(*args):
            nonlocal count
            if args == ("agent", "list"):
                count += 1
                if count == 2:
                    return dict(
                        agents=[dict(self.agent, state="working")], truncated=False
                    )
            return Tick.cli(self, *args)

        self.cli = changed
        self.tick(send=True, owner_log_ready=True, verified=["claude"])
        self.assertEqual(self.rows()[-1]["result"], "changed")

    def test_unknown_never_resubmitted(self):
        def transport(*args):
            if args[:2] == ("agent", "send"):
                self.calls.append(args)
                raise TimeoutError
            return Tick.cli(self, *args)

        self.cli = transport
        for n in range(2):
            self.assertEqual(
                self.tick(send=True, owner_log_ready=True, verified=["claude"]), 2
            )
        self.assertEqual(sum(a[:2] == ("agent", "send") for a in self.calls), 1)
        self.assertEqual(self.rows()[-1]["result"], "unknown")

    def test_configured_end_and_last_safe_minute(self):
        path = self.root / "config.json"
        for end in [53, 60, True, 58.5]:
            path.write_text(json.dumps(dict(end=end)))
            with self.assertRaises(ValueError):
                k.load_config(path)
        path.write_text('{"end":58}')
        self.now = UPDATED + 58 * 60000
        self.tick(**k.load_config(path))
        self.assertEqual(self.rows()[-1]["reason"], "outside_window")

        def timeout(*args):
            if args[:2] == ("agent", "send"):
                self.calls.append(args)
                raise TimeoutError
            return Tick.cli(self, *args)

        self.cli = timeout
        self.tick(send=True, owner_log_ready=True, verified=["claude"])
        self.assertEqual(self.observations()[-1]["send_c"], 58)
        self.assertEqual(len(self.rows("attempts")), 1)

    def test_cli_invalid_config(self):
        import subprocess
        import sys

        config = self.root / "bad.json"
        config.write_text('{"send":"false","start":60,"message":"SECRET"}')
        p = subprocess.run(
            [sys.executable, "-B", k.__file__, "--config", str(config)],
            capture_output=True,
            env={"HOME": str(self.root / "isolated")},
        )
        self.assertEqual(p.returncode, 64)
        self.assertNotIn(b"SECRET", p.stderr + p.stdout)

    def test_full_worker_pages(self):
        self.org.execute("insert into runs values('run',?)", (SID,))
        self.org.execute(
            "insert into dispatch_contexts values('d','run','w','dispatched',1)"
        )
        self.org.commit()

        def pages(*args):
            if args[:2] == ("orchestration", "worker-list"):
                if args[-2:] == ("--cursor", "more"):
                    return dict(
                        scope=dict(source="all"),
                        page=dict(hasMore=False),
                        workers=[
                            dict(
                                dispatchId="d",
                                runId="run",
                                dispatchStatus="dispatched",
                                projection=dict(
                                    liveness=dict(verdict="live"), outcome="in_progress"
                                ),
                            )
                        ],
                    )
                return dict(
                    workers=[],
                    scope=dict(source="all"),
                    warnings=[
                        "Showing 100 of 101 Dispatches, newest first; more are on later pages. Follow page.nextCursor with --cursor."
                    ],
                    page=dict(nextCursor="more", hasMore=True),
                )
            return Tick.cli(self, *args)

        self.cli = pages
        self.tick()
        self.assertEqual(self.rows()[-1]["reason"], "workers")

    def test_unknown_child_blocks_home_and_live_parent(self):
        self.bots = [dict(name="sample-bot", paused=False)]
        self.org.execute("insert into runs values('run',?)", (SID,))
        self.org.execute(
            "insert into dispatch_contexts values('old','run','worker','dispatched',1)"
        )
        self.org.commit()
        self.tick()
        self.assertEqual(self.rows()[-1]["reason"], "worker_unknown")
        self.bots = []
        self.org.execute(
            "insert into dispatch_contexts values('new','run','second','dispatched',2)"
        )
        self.org.commit()
        self.workers = [
            dict(
                dispatchId="new",
                runId="run",
                dispatchStatus="dispatched",
                projection=dict(liveness=dict(verdict="live"), outcome="in_progress"),
            )
        ]
        self.tick(always=[SID])
        for row in (self.rows()[-1], self.observations()[-1]):
            self.assertEqual((row["action"], row["reason"], row["result"]),
                             ("none", "worker_unknown", "observe"))
        self.assertEqual(self.observations()[-1]["effective"], "none")

    def test_known_role_priority_and_idle(self):
        for status in ("completed", "failed"):
            with self.org:
                self.org.execute("delete from dispatch_contexts")
                self.org.execute("insert into dispatch_contexts values('d','r',?,?,1)", (SID, status))
            for home, parent, always, compacted, exclude, pulse, expected in [
                (False, False, False, False, False, False, "sleep"),
                (True, False, False, False, False, False, "wake"),
                (False, True, False, False, False, False, "wake"),
                (False, False, True, False, False, False, "wake"),
                (True, True, False, True, False, False, "sleep"),
                (True, True, True, True, False, False, "wake"),
                (True, True, True, False, True, False, "none"),
                (True, True, True, False, False, True, "none"),
            ]:
                chat = k.Chat(SID, "done", 55, home=home, parent=parent, always=always,
                              compacted=compacted, exclude=exclude, pulse=pulse)
                k.roles(self.org, {}, self.agent, chat)
                chat.pulse = pulse
                self.assertTrue(chat.finished)
                self.assertEqual(k.controls(chat, k.decide(chat), {})[1], expected)
        for role in ("open", "bot", "former", "chat"):
            for minutes, action in [(179.99, "wake"), (180, "sleep"), (180.01, "sleep")]:
                chat = k.Chat(SID, "done", 55, role=role, work=minutes)
                self.assertEqual(k.decide(chat).action, action)

    def test_child_projection_and_latest_dispatch(self):
        with self.org:
            self.org.execute("insert into runs values('r',?)", (SID,))
            self.org.executemany("insert into dispatch_contexts values(?,?,?,?,?)", [
                ("a", "r", "child", "dispatched", 1),
                ("b", "r", "other", "dispatched", 1),
                ("c", "outer", SID, "completed", 1),
                ("d", "outer", SID, "dispatched", 1),
            ])
        worker = dict(runId="r", dispatchStatus="dispatched", agent="codex")
        live = dict(liveness=dict(verdict="live"), outcome="in_progress")
        exited = dict(liveness=dict(verdict="exited"))
        for first, second, reason in [
            (live, {}, "worker_unknown"), (live, None, "worker_unknown"),
            (live, live, "workers"), (exited, live, "workers"), (exited, exited, "recent"),
        ]:
            self.workers = [dict(worker, dispatchId="a", projection=first),
                            dict(worker, dispatchId="b", projection=second)]
            self.tick()
            self.assertEqual(self.rows()[-1]["reason"], reason)
        self.assertEqual(self.observations()[-1]["role"], "open")
        with self.org:
            self.org.execute("insert into dispatch_contexts values('e','outer',?,'other',2)", (SID,))
        self.bots = [dict(name="sample", paused=False)]
        self.tick(always=[SID])
        self.assertEqual(self.rows()[-1]["reason"], "dispatch_unknown")

    def test_incomplete_role_inventory_aborts_tick(self):
        self.bots = [dict(name="sample", paused=False)]
        for command, changes in [
            ("worker-list", dict(truncated=True)),
            ("list", dict(page=dict(hasMore=True))),
            ("list", dict(bots=self.bots * 2)),
            ("list", dict(bots=[dict(name="sample", paused=1)])),
            ("chats", dict(unreachable=["sample"])),
            ("chats", dict(nextCursor="more")),
            ("chats", dict(chats=[dict(id=SID, home="false", closed=False)])),
            ("chats", dict(chats=[dict(id=SID, home=True, closed=None)])),
        ]:
            def incomplete(*args):
                page = self.cli(*args)
                if args[1] == command and args[0] != "agent":
                    page.update(changes)
                return page

            with self.subTest(changes=changes), self.assertRaises(ValueError):
                k.tick(self.root, self.state, ENABLED, incomplete, lambda: NOW)
        self.assertFalse(self.rows("attempts"))

    def test_seen_window_is_not_a_miss(self):
        self.db.execute("delete from journal_items")
        self.turn("tiny", UPDATED, 120)
        self.tick()
        self.assertEqual(self.rows()[-1]["action"], "wake")
        self.now += 300000
        self.tick()
        self.assertEqual(self.rows()[-1]["action"], "cold")

    def test_pending_request_only_waited_and_race_recorded(self):
        self.tick()
        with sqlite3.connect(self.state / "keeper.sqlite3") as db:
            db.execute(
                "insert into attempts(session_id,epoch,updated_ms,result,request,op,delivery) "
                "values(?,?,?,'pending','req','op','admitted_submitted')",
                (SID, EPOCH, UPDATED),
            )

        def wait(*args):
            if args[:3] == ("agent", "wait", "req"):
                self.calls.append(args)
                return dict(
                    orcaSessionId=SID,
                    requestId="req",
                    status="done",
                    turn="shared",
                    outcome="success",
                )
            return Tick.cli(self, *args)

        self.cli = wait
        self.db.execute(
            "insert into journal_submission_attempts values (?,?,?,?,?,1)",
            (SID, EPOCH, "op", "orca:op", NOW),
        )
        self.db.execute(
            "insert into journal_items values (?,?,?,'message','user',1,0,null,?,?)",
            (SID, EPOCH, "orca:op", '{"body":{}}', NOW),
        )
        self.db.commit()
        self.assertEqual(
            self.tick(send=True, owner_log_ready=True, verified=["claude"]), 2
        )
        self.assertEqual(self.rows("attempts")[-1]["result"], "race")
        self.assertIsNone(self.rows("attempts")[-1]["turn_id"])
        self.assertEqual(len(self.rows("sends")), 1)

    def test_missing_timestamp_and_clock_skew(self):
        self.agent["updatedAt"] = None
        self.tick()
        self.assertEqual(self.rows()[-1]["reason"], "time_unknown")
        self.agent["updatedAt"] = NOW + 1
        self.tick()
        self.assertEqual(self.rows()[-1]["reason"], "time_unknown")

    def test_invalid_head_never_falls_back_or_overrides_state(self):
        self.turn("invalid", UPDATED + 1)
        for stamp in (float("inf"), "bad", NOW + 1):
            with self.db:
                self.db.execute("update journal_items set turn_completed_at=? where item_id='turn:invalid'",
                                (stamp,))
            for state, reason in (("done", "time_unknown"), ("working", "not_done")):
                self.agent["state"] = state
                self.tick(**ENABLED, always=[SID])
                row = self.observations()[-1]
                self.assertEqual((row["reason"], row["effective"]), (reason, "none"))
                self.assertEqual(row["window_ms"], NOW + 1 if stamp == NOW + 1 else None)
                self.assertEqual(row["c"], -1 / 60000 if stamp == NOW + 1 else None)
                self.assertFalse(row["window_in_range"])
        self.assertFalse(self.rows("attempts"))

    def test_pending_is_not_real_work(self):
        self.tick()
        with sqlite3.connect(self.state / "keeper.sqlite3") as db:
            db.execute(
                "insert into attempts(session_id,epoch,updated_ms,result,request,op,delivery) "
                "values(?,?,?,'pending','req','op','admitted_submitted')",
                (SID, EPOCH, UPDATED),
            )
        self.agent["updatedAt"] = UPDATED + 1
        self.tick()
        self.assertEqual(self.rows()[-1]["reason"], "receipt_unknown")
        self.assertIsNone(self.rows()[-1]["work_min"])

    def test_no_history_fallback_to_old_epoch(self):
        self.db.execute("update journal_chat_state set epoch='new'")
        self.db.commit()
        self.tick()
        self.assertEqual(self.rows()[-1]["reason"], "time_unknown")

    def test_window_closes_before_send(self):
        def slow(*args):
            if args == ("agent", "list") and args in self.calls:
                self.now = UPDATED + 59 * 60000
            return Tick.cli(self, *args)

        self.cli = slow
        self.tick(send=True, owner_log_ready=True, verified=["claude"])
        self.assertEqual(self.rows()[-1]["result"], "expired")
        self.assertEqual(self.observations()[-1]["send_ms"], UPDATED + 59 * 60000)
        self.assertEqual(self.rows("attempts"), [])

    def test_unconfirmed_request_is_only_queried(self):
        def unconfirmed(*args):
            if args[:2] == ("agent", "send"):
                self.calls.append(args)
                return {"mutation": {"requestId": "req"}}
            if args[:2] == ("agent", "wait"):
                self.calls.append(args)
                return {"status": "unproven"}
            return Tick.cli(self, *args)

        self.cli = unconfirmed
        for _ in range(2):
            self.tick(send=True, owner_log_ready=True, verified=["claude"])
        self.assertEqual(
            [a[2] for a in self.calls if a[:2] == ("agent", "wait")], ["req"]
        )
        self.assertEqual(sum(a[:2] == ("agent", "send") for a in self.calls), 1)

    def test_template_defaults_and_cap(self):
        import plistlib

        folder = Path(k.__file__).parent
        cfg = k.load_config(folder / "config.example.json")
        self.assertFalse(cfg["send"])
        self.assertFalse(cfg["owner_log_ready"])
        self.assertNotIn("verified", cfg)
        job = plistlib.loads(
            (folder / "com.chemitaro.cache-keeper.plist.template").read_bytes()
        )
        self.assertIs(job["KeepAlive"], True)
        self.assertEqual(job["ProcessType"], "Standard")
        self.assertNotIn("StartInterval", job)
        self.assertNotIn("StartCalendarInterval", job)
        self.assertEqual(job["ProgramArguments"][-3:], ["--config", "__CONFIG__", "--daemon"])
        self.agents = []
        for i in range(11):
            sid = f"sample-{i}"
            self.agents.append(dict(self.agent, orcaSessionId=sid))
            self.db.execute("insert into journal_chat_state values (?,?)", (sid, EPOCH))
            self.db.execute(
                "insert into journal_items select ?,epoch,item_id,kind,message_role,root,hidden,turn_completed_at,payload_json,sequence from journal_items where session_id=?",
                (sid, SID),
            )
        self.db.commit()

        def lost(*args):
            if args[:2] == ("agent", "send"):
                self.calls.append(args)
                raise TimeoutError
            return Tick.cli(self, *args)

        self.cli = lost
        self.tick(
            send=True,
            owner_log_ready=True,
            verified=["claude"],
            always=[a["orcaSessionId"] for a in self.agents],
        )
        self.assertEqual(len(self.rows("attempts")), 10)
        self.assertEqual(self.rows()[-1]["result"], "limit")


ENABLED = dict(send=True, owner_log_ready=True, verified=["claude"])


class Reservation(TickFixture):
    def assert_hold(self, reason):
        for row in (self.rows()[-1], self.observations()[-1]):
            self.assertEqual((row["action"], row["reason"], row["result"]),
                             ("none", reason, "observe"))
        self.assertEqual(self.observations()[-1]["effective"], "none")
        for table in ("attempts", "window_attempts", "cost_weeks", "sends"):
            self.assertFalse(self.rows(table))

    def message(self, payload, seq=1, sid=SID, epoch=EPOCH):
        with self.db:
            self.db.execute("""insert into journal_items values
                (?,?,'input','message','user',0,1,null,?,?)""",
                (sid, epoch, payload, seq))

    def test_input_unknown_overrides_recent(self):
        body = dict(typedBy=dict(by="device"))
        self.message(json.dumps(dict(body=body, observedAt=NOW)), 999)
        for payload in [
            "{", "null", "[]", '{"body":false}', json.dumps(dict(body=body)),
            *[json.dumps(dict(body=dict(typedBy=t))) for t in
              (True, {}, "host", dict(by=None), dict(by=1), dict(by=""))],
            *[json.dumps(dict(body=body, observedAt=t)) for t in
              (True, False, None, -1, 0, "10", [], {}, NOW+1)],
            '{"body":{"typedBy":{"by":"host"}},"observedAt":1e999}',
        ]:
            with self.subTest(payload=payload):
                with self.db:
                    self.db.execute("delete from journal_items where sequence=1")
                self.message(payload)
                self.assertEqual(self.tick(**ENABLED), 0)
                self.assert_hold("input_unknown")

    def test_input_invalid_linked_message(self):
        self.message("{")
        with self.db:
            self.db.execute("update journal_items set item_id='initial' where kind='message'")
        self.assertEqual(self.tick(**ENABLED), 0)
        self.assert_hold("input_unknown")

    def test_input_scope_order_and_automatic_messages(self):
        recent = json.dumps(dict(body=dict(typedBy=dict(by="host")), observedAt=NOW))
        self.message(recent, sid="different")
        self.message(recent, epoch="different")
        for seq, body in enumerate(({}, dict(typedBy=None), dict(typedBy=dict(by="agent")))):
            self.message(json.dumps(dict(body=body)), seq)
        self.message(json.dumps(dict(body=dict(typedBy=dict(by="device")),
                                     observedAt=NOW-60001)), 1000)
        self.message(recent, -1)
        self.assertEqual(self.tick(**ENABLED), 0)
        self.assert_hold("recent_input")
        with self.db:
            self.db.execute("delete from journal_items where sequence=-1")

        def cli(*args):
            if args[1] == "send":
                self.calls.append(args)
                return {}
            return self.cli(*args)

        k.tick(self.root, self.state, ENABLED, cli, lambda: NOW)
        self.assertEqual(sum(c[1] == "send" for c in self.calls), 1)

    def test_input_clock_and_read_failure_at_reservation(self):
        for mode in ("reverse", "late", "failure"):
            times = iter([NOW] * 5)  # tick, selection, prefix, send_ms, week

            def clock():
                if next(times, None) is not None:
                    return NOW
                if mode == "failure":
                    with self.db:
                        self.db.execute("drop table journal_items")
                if mode == "late":
                    self.message(json.dumps(dict(body=dict(typedBy=dict(by="device")),
                                                 observedAt=NOW+1)))
                return NOW-1 if mode == "reverse" else NOW+1

            self.assertEqual(k.tick(self.root, self.state, ENABLED, self.cli, clock), 0)
            self.assert_hold("recent_input" if mode == "late" else "input_unknown")

    def test_input_boundaries(self):
        for by in ("host", "device"):
            for age in (0, 59999, 60000, 60001):
                self.state = self.root / (by + str(age))
                self.calls.clear()
                with self.db:
                    self.db.execute("delete from journal_items where kind='message'")

                def cli(*args):
                    if args == ("agent", "list") and args in self.calls:
                        self.message(json.dumps(dict(body=dict(typedBy=dict(by=by), secret="SECRET"),
                                                     observedAt=NOW-age)))
                    if args[1] == "send":
                        self.calls.append(args)
                        return {}
                    return self.cli(*args)

                code = k.tick(self.root, self.state, dict(ENABLED, always=[SID]), cli, lambda: NOW)
                sends = [c for c in self.calls if c[1] == "send"]
                if age <= 60000:
                    self.assertEqual(code, 0)
                    self.assert_hold("recent_input")
                    self.assertFalse(sends)
                    row = self.observations()[-1]
                    self.assertEqual((row["control"], row["send_ms"]), ("always", NOW))
                    for private in ("SECRET", "observedAt", "typedBy", by):
                        self.assertNotIn(private, json.dumps(row))
                else:
                    self.assertEqual(len(sends), 1)
                    self.assertNotIn("--now", sends[0])

    def test_bot_and_inventory_changes(self):
        self.bots = [dict(name="sample", paused=False)]
        for change, reason in [
            ("paused", "role_changed"), ("closed", "role_changed"),
            ("missing", "role_unknown"), ("truncated", "role_unknown"),
            ("failure", "role_unknown"), ("agent_failure", "role_unknown"),
            ("pulse", "role_changed"),
        ]:
            self.calls.clear()

            def cli(*args):
                repeat = args in self.calls
                page = self.cli(*args)
                if not repeat:
                    return page
                if args == ("bot", "list") and change == "paused":
                    return dict(bots=[dict(name="sample", paused=True)])
                if args[1] == "chats":
                    if change == "closed":
                        page["chats"][0]["closed"] = True
                    if change == "missing":
                        return dict(chats=[])
                if args[1] == "worker-list":
                    if change == "truncated":
                        page["truncated"] = True
                    if change == "failure":
                        raise OSError
                if args == ("agent", "list"):
                    if change == "agent_failure":
                        raise TimeoutError
                    if change == "pulse":
                        with self.org:
                            self.org.execute("insert into runs values('r',?)", (SID,))
                        path = self.root / ".workbench/coordinate/pulse.state.json"
                        path.parent.mkdir(parents=True)
                        path.write_text(json.dumps(dict(run_id="r", status="running", pid=os.getpid())))
                return page

            with self.subTest(change=change):
                self.assertEqual(k.tick(self.root, self.state, dict(ENABLED, always=[SID]),
                                        cli, lambda: NOW), 0)
                self.assert_hold(reason)
                row = self.observations()[-1]
                self.assertEqual((row["role"], row["control"]), ("home", "always"))

    def test_parent_rechecked_through_last_page(self):
        with self.org:
            self.org.execute("insert into runs values('r',?)", (SID,))
            self.org.execute("insert into dispatch_contexts values('a','r','child','dispatched',1)")
            self.org.execute("insert into dispatch_contexts values('b','outer',?,'failed',1)", (SID,))
        worker = dict(dispatchId="a", runId="r", dispatchStatus="dispatched",
                      projection=dict(liveness=dict(verdict="live"), outcome="in_progress"))
        self.workers = [worker]
        for verdict in ("missing", "exited", "live"):
            self.calls.clear()

            def cli(*args):
                if args[1] == "send":
                    self.calls.append(args)
                    return {}
                repeat = args in self.calls
                page = self.cli(*args)
                if args[1] == "worker-list":
                    if repeat:
                        page.update(nextCursor="more", workers=[])
                    elif args[-1] == "more":
                        page["workers"] = [] if verdict == "missing" else [
                            dict(worker, projection=dict(liveness=dict(verdict=verdict),
                                                         outcome="in_progress"))]
                return page

            code = k.tick(self.root, self.state, ENABLED, cli, lambda: NOW)
            self.assertEqual([a[1] for a in self.calls[:7]],
                             ["worker-list", "list", "list", "worker-list", "worker-list", "list", "list"])
            if verdict == "live":
                self.assertEqual(sum(c[1] == "send" for c in self.calls), 1)
            else:
                self.assertEqual(code, 0)
                self.assert_hold("worker_unknown" if verdict == "missing" else "role_changed")

    def test_finish_exceptions_and_final_idle_boundary(self):
        for mode in ("idle", "home", "always"):
            self.calls.clear()
            self.state = self.root / mode
            self.bots = [dict(name="sample", paused=False)] if mode == "home" else []
            with self.org:
                self.org.execute("delete from dispatch_contexts")

            def cli(*args):
                if args[1] == "send":
                    self.calls.append(args)
                    return {}
                if args == ("agent", "list") and args in self.calls:
                    if mode == "idle":
                        self.now = NOW + 60000
                    else:
                        with self.org:
                            self.org.execute("insert into dispatch_contexts values('d','r',?,'failed',1)",
                                             (SID,))
                return self.cli(*args)

            self.now = NOW
            config = dict(ENABLED, idle=56, always=[SID] if mode == "always" else [])
            k.tick(self.root, self.state, config, cli, lambda: self.now)
            if mode == "idle":
                self.assert_hold("role_changed")
            else:
                self.assertEqual(sum(c[1] == "send" for c in self.calls), 1)

    def test_completed_after_selection(self):
        def cli(*args):
            if args == ("agent", "list") and args in self.calls:
                with self.org:
                    self.org.execute("insert into dispatch_contexts values('d','r',?,'completed',1)",
                                     (SID,))
            return self.cli(*args)

        self.assertEqual(k.tick(self.root, self.state, ENABLED, cli, lambda: NOW), 0)
        self.assert_hold("role_changed")
        self.assertEqual(self.observations()[-1]["role"], "chat")


class DailyLimit(TickFixture):
    def setUp(self):
        super().setUp()
        self.state.mkdir(mode=0o700)
        self.path = self.state / "keeper.sqlite3"

    def cli(self, *args):
        if args[:2] == ("agent", "wait"):
            return {}
        return super().cli(*args)

    def legacy(self, count):
        with sqlite3.connect(self.path) as db:
            db.execute("""create table attempts(
                session_id text, epoch text, updated_ms integer, result text, request text,
                op text, delivery text, turn_id text, primary key(session_id,epoch,updated_ms))""")
            db.executemany("insert into attempts values(?, 'old', ?, ?, null,null,null,null)",
                           [(SID, i, ("sent", "pending", "unknown", "failed", "race")[i % 5])
                            for i in range(count)])

    def test_migration_and_old_writer_after_rollback(self):
        self.legacy(23)
        before = self.rows("attempts")
        self.tick(send=False)
        rows = self.rows("attempts")
        self.assertEqual([r.pop("quota_day") for r in rows], [23148] * 23)
        self.assertEqual([r.pop("orca_only") for r in rows], [0] * 23)
        for name in ("cost_ms", "cost_anchor", "cost_done_ms", "reply", "turn_started_ms", "turn_completed_ms"):
            self.assertEqual([r.pop(name) for r in rows], [None] * 23)
        self.assertEqual([r.pop("provider") for r in rows], ["claude"] * 23)
        self.assertEqual(rows, before)
        with sqlite3.connect(self.path) as db:
            db.execute("""insert into attempts(session_id,epoch,updated_ms,result)
                          values(?, 'old', 23, 'unknown')""", (SID,))
            db.execute("update attempts set result='failed' where updated_ms=23")
            self.assertEqual(db.execute("pragma user_version").fetchone(), (1,))
        self.assertIsNone(self.rows("attempts")[-1]["quota_day"])
        self.now += 86400000
        self.tick(send=False)
        self.assertEqual([r["quota_day"] for r in self.rows("attempts")], [23148] * 23 + [23149])

    def test_legacy_counts_and_interruption_at_cli_entry(self):
        def interrupt(*args):
            if args[:2] == ("agent", "send"):
                self.calls.append(args)
                row = self.rows("attempts")[-1]
                self.assertEqual((row["quota_day"], row["result"]), (23148, "unknown"))
                self.assertEqual(len(self.rows("window_attempts")), 1)
                raise SystemExit
            return self.cli(*args)

        for count in (23, 24, 25):
            with self.subTest(count=count):
                self.state = self.root / str(count)
                self.state.mkdir(mode=0o700)
                self.path = self.state / "keeper.sqlite3"
                self.legacy(count)
                self.calls.clear()
                if count == 23:
                    with self.assertRaises(SystemExit):
                        k.tick(self.root, self.state, ENABLED, interrupt, lambda: NOW)
                with sqlite3.connect(self.path) as db:
                    db.execute("update attempts set result='failed' where epoch=?", (EPOCH,))
                self.agent["updatedAt"] += 1
                self.turn(str(count), self.agent["updatedAt"])
                k.tick(self.root, self.state, ENABLED, interrupt, lambda: NOW)
                self.assertEqual(sum(c[:2] == ("agent", "send") for c in self.calls), int(count == 23))
                self.assertEqual(len(self.rows("window_attempts")), int(count == 23))
                self.assertEqual([r["quota_day"] for r in self.rows("attempts")],
                                 [23148] * max(24, count))

    def test_migration_retry_after_column_added(self):
        self.legacy(24)
        with sqlite3.connect(self.path) as db:
            db.executescript("""
                alter table attempts add column quota_day integer;
                create trigger stop before update on attempts when old.updated_ms=1
                begin select raise(abort,'migration'); end;
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "migration"):
            self.tick(**ENABLED)
        self.assertFalse(self.calls)
        self.assertEqual([r["quota_day"] for r in self.rows("attempts")], [None] * 24)
        with sqlite3.connect(self.path) as db:
            db.execute("drop trigger stop")
        self.tick(**ENABLED)
        self.assertEqual([r["quota_day"] for r in self.rows("attempts")], [23148] * 24)
        self.assertFalse(self.rows("window_attempts"))

    def test_window_insert_failure_rolls_back_both(self):
        self.tick()
        with sqlite3.connect(self.path) as db:
            db.execute("""create trigger stop before insert on window_attempts
                          begin select raise(abort,'window'); end""")
        self.assertEqual(self.tick(**ENABLED), 2)
        self.assertEqual(self.rows()[-1]["result"], "unknown")
        for table in ("attempts", "window_attempts"):
            self.assertFalse(self.rows(table))
        self.assertFalse(any(c[:2] == ("agent", "send") for c in self.calls))

    def test_duplicates_precede_full_day(self):
        self.legacy(23)
        with sqlite3.connect(self.path) as db:
            db.execute("insert into attempts values(?,?,?,'failed',null,null,null,null)",
                       (SID, EPOCH, UPDATED))
        self.tick(**ENABLED)
        self.assertEqual(self.rows()[-1]["result"], "duplicate")
        with sqlite3.connect(self.path) as db:
            db.execute("insert into window_attempts values(?,?,?)", (SID, EPOCH, UPDATED))
        self.agent["updatedAt"] += 1
        self.tick(**ENABLED)
        self.assertEqual(self.rows()[-1]["result"], "duplicate")
        self.assertEqual(len(self.rows("attempts")), 24)
        self.assertEqual(len(self.rows("window_attempts")), 1)

    def test_utc_boundary(self):
        self.legacy(24)
        midnight = 2_000_073_600_000
        for offset in (-1, 0, 1):
            self.now = midnight + offset
            self.agent["updatedAt"] = self.now - 55 * 60000
            self.turn(str(offset), self.agent["updatedAt"])

            def lost(*args):
                if args[:2] == ("agent", "send"):
                    self.calls.append(args)
                    raise TimeoutError
                return self.cli(*args)

            k.tick(self.root, self.state, ENABLED, lost, lambda: self.now)
            self.assertEqual([r["quota_day"] for r in self.rows("attempts")],
                             [23148] * 24 + [23149] * (offset + 1))
            self.assertEqual(sum(c[:2] == ("agent", "send") for c in self.calls), offset + 1)
            with sqlite3.connect(self.path) as db:
                db.execute("update attempts set result='failed' where epoch=?", (EPOCH,))


    def test_manual_and_scheduled_hold_preserve_control_and_checks(self):
        self.legacy(24)
        with sqlite3.connect(self.path) as db:
            db.execute("update attempts set result='sent'")
        for scheduled in (None, NOW):
            self.assertEqual(k.tick(self.root, self.state, dict(ENABLED, always=[SID]),
                                    self.cli, lambda: NOW, scheduled_ms=scheduled), 0)
            row = self.observations()[-1]
            for record in (row, self.rows()[-1]):
                self.assertEqual((record["action"], record["reason"], record["result"]),
                                 ("none", "daily_limit", "observe"))
            self.assertEqual((row["effective"], row["control"], row["send_ms"], row["send_c"]),
                             ("none", "always", NOW, 55))
        self.assertEqual(len(self.rows("attempts")), 24)
        self.assertFalse(self.rows("window_attempts"))

    def test_disabled_and_unresolved_precede_quota(self):
        self.legacy(24)
        with sqlite3.connect(self.path) as db:
            db.execute("update attempts set result='sent'")
        for override in (dict(send=False), dict(owner_log_ready=False)):
            self.assertEqual(self.tick(**{**ENABLED, **override}), 0)
            self.assertEqual(self.rows()[-1]["reason"], "recent")
        for provider in ("codex", "antigravity"):
            self.agent["agent"] = provider
            self.assertEqual(self.tick(**ENABLED), 0)
            self.assertEqual(self.rows()[-1]["reason"],
                             "outside_window" if provider == "codex" else "daily_limit")
        self.agent["agent"] = "claude"
        with sqlite3.connect(self.path) as db:
            db.execute("update attempts set epoch=?, result='unknown', request='req' "
                       "where updated_ms=0", (EPOCH,))
        waits = []

        def query(*args):
            if args[:2] == ("agent", "wait"):
                waits.append(args[2])
            return self.cli(*args)

        for enabled in (False, True):
            config = dict(ENABLED, send=enabled, always=[SID])
            self.assertEqual(k.tick(self.root, self.state, config, query, lambda: NOW), 2)
            self.assertEqual(self.rows()[-1]["reason"], "receipt_unknown")
        self.assertEqual(waits, ["req", "req"])
        self.assertEqual(len(self.rows("attempts")), 24)
        self.assertFalse(self.rows("window_attempts"))

    def test_midnight_during_recheck(self):
        self.legacy(24)
        midnight = 2_000_073_600_000
        self.now = midnight - 1
        self.agent["updatedAt"] = midnight - 55 * 60000
        self.turn("next", self.agent["updatedAt"])

        def cross(*args):
            if args == ("agent", "list") and args in self.calls:
                self.now = midnight
            if args[:2] == ("agent", "send"):
                self.calls.append(args)
                raise TimeoutError
            return self.cli(*args)

        k.tick(self.root, self.state, ENABLED, cross, lambda: self.now, scheduled_ms=self.now)
        row = self.observations()[-1]
        self.assertEqual((row["at_ms"], row["send_ms"]), (midnight - 1, midnight))
        self.assertEqual([r["quota_day"] for r in self.rows("attempts")], [23148] * 24 + [23149])
        self.assertEqual(sum(c[:2] == ("agent", "send") for c in self.calls), 1)


class Compatibility(TickFixture):
    def test_reservations_survive_interruption_and_both_kinds_of_duplicate(self):
        def interrupt(*args):
            if args[:2] == ("agent", "wait"):
                return {}
            if args[:2] == ("agent", "send"):
                self.calls.append(args)
                raise OSError
            return TickFixture.cli(self, *args)

        self.cli = interrupt
        self.assertEqual(self.tick(**ENABLED), 2)
        self.agent["updatedAt"] += 1
        for result in ("unknown", "pending", "failed", "race", "sent"):
            with sqlite3.connect(self.state / "keeper.sqlite3") as db:
                db.execute("update attempts set result=?", (result,))
            unresolved = result in ("unknown", "pending")
            self.assertEqual(self.tick(**ENABLED), 2 if unresolved else 0)
            self.assertEqual(self.rows()[-1]["result"], result if unresolved else "duplicate")
        self.assertEqual(len(self.rows("attempts")), 1)
        self.agent["updatedAt"] = UPDATED
        self.turn("next", UPDATED + 1)
        self.assertEqual(self.tick(**ENABLED), 0)
        self.assertEqual(self.rows()[-1]["result"], "duplicate")
        self.assertEqual(self.rows("window_attempts"), [
            dict(session_id=SID, epoch=EPOCH, completed_ms=UPDATED)
        ])
        self.agent["updatedAt"] += 1
        self.assertEqual(self.tick(**ENABLED), 2)
        with self.db:
            self.db.execute("update journal_chat_state set epoch='next'")
            self.db.execute("update journal_items set epoch='next'")
        self.assertEqual(self.tick(**ENABLED), 2)
        self.assertEqual(len(self.rows("window_attempts")), 3)
        self.assertEqual(len(self.rows("attempts")), 3)
        self.assertEqual(sum(c[:2] == ("agent", "send") for c in self.calls), 3)

    def test_window_milliseconds(self):
        for start, end in [(53, 59), (54, 58)]:
            for minute, offset, action in [
                (start, -1, "none"),
                (start, 0, "wake"),
                (end, -1, "wake"),
                (end, 0, "miss"),
            ]:
                with self.subTest(start=start, minute=minute, offset=offset):
                    age = minute + offset / 60000
                    chat = k.Chat("sample", "done", age, home=True)
                    self.assertEqual(
                        k.decide(chat, start=start, end=end).action, action
                    )

    def test_last_moment_changes(self):
        for change in ("epoch", "updatedAt"):
            self.calls.clear()

            def changed(*args):
                if args == ("agent", "list") and args in self.calls:
                    if change == "epoch":
                        self.db.execute("update journal_chat_state set epoch='next'")
                        self.db.commit()
                    else:
                        return dict(
                            agents=[dict(self.agent, updatedAt=UPDATED + 1)],
                            truncated=False,
                        )
                return Tick.cli(self, *args)

            self.cli = changed
            self.tick(**ENABLED, always=[SID])
            self.assertEqual(self.observations()[-1]["result"], "changed")
            self.assertEqual(self.rows("attempts"), [])
            self.db.execute("update journal_chat_state set epoch=?", (EPOCH,))
            self.db.commit()

    def test_unknown_dispatch(self):
        self.org.execute(
            "insert into dispatch_contexts values('d','run',?,'other',1)", (SID,)
        )
        self.org.commit()
        self.tick(**ENABLED)
        self.assertEqual(self.observations()[-1]["reason"], "dispatch_unknown")
        self.assertEqual(self.rows("attempts"), [])

    def test_compacted_at_zero_and_suppression(self):
        self.db.execute(
            "insert into journal_items values (?,?,?,'status',null,1,0,null,?,?)",
            (
                SID,
                EPOCH,
                "mark",
                json.dumps(dict(observedAt=NOW, body=dict(compaction={}))),
                1,
            ),
        )
        self.db.execute(
            "insert into journal_items values (?,?,?,'message','user',1,0,null,?,?)",
            (SID, EPOCH, "cmd", '{"body":{"command":{"name":"compact"}}}', 2),
        )
        self.turn("summary", NOW, user="cmd")
        self.tick(**ENABLED, always=[SID], exclude=[SID])
        self.assertEqual(self.observations()[-1]["control"], "excluded")
        self.org.execute("insert into runs values ('run',?)", (SID,))
        self.org.commit()
        import os

        pulse = self.root / ".workbench/coordinate/pulse.state.json"
        pulse.parent.mkdir(parents=True)
        pulse.write_text(
            json.dumps(dict(pid=os.getpid(), status="running", run_id="run"))
        )
        self.tick(**ENABLED, always=[SID])
        self.assertEqual(self.observations()[-1]["control"], "coord_pulse")
        pulse.unlink()
        self.tick(owner_log_ready=True, verified=["claude"], always=[SID])
        self.assertEqual(self.rows("attempts"), [])

        def timeout(*args):
            if args[:2] == ("agent", "send"):
                self.calls.append(args)
                raise TimeoutError
            return Tick.cli(self, *args)

        self.cli = timeout
        self.tick(**ENABLED, always=[SID])
        row = self.observations()[-1]
        self.assertEqual((row["reason"], row["c"]), ("early", 0))
        self.assertNotIn("send_c", row)
        self.agent["updatedAt"] = NOW
        self.now += 55 * 60000
        self.tick(**ENABLED, always=[SID])
        row = self.observations()[-1]
        self.assertEqual((row["reason"], row["send_c"]), ("compacted", 55))
        self.assertEqual(
            [a for a in self.calls if a[:2] == ("agent", "send")],
            [
                (
                    "agent",
                    "send",
                    "orca_session_id:" + SID,
                    "[見張り番] 定期連絡です。作業せず NO_REPLY だけで答えてください。",
                )
            ],
        )

    def test_storage_refusals(self):
        import fcntl

        self.state.mkdir(mode=0o700)
        self.state.chmod(0o755)
        with self.assertRaises(ValueError):
            self.tick(**ENABLED)
        self.state.chmod(0o700)
        with (self.state / "tick.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.tick(**ENABLED)
        with sqlite3.connect(self.state / "keeper.sqlite3") as db:
            db.execute("pragma user_version=2")
        with self.assertRaises(ValueError):
            self.tick(**ENABLED)
        self.assertEqual(self.calls, [])

    def test_continue_v1(self):
        self.state.mkdir(mode=0o700)
        path = self.state / "keeper.sqlite3"
        with sqlite3.connect(path) as db:
            db.executescript("""
                PRAGMA user_version=1;
                CREATE TABLE sends(
                    session_id TEXT NOT NULL, epoch TEXT NOT NULL, message_id TEXT NOT NULL,
                    sent_ms INTEGER NOT NULL, kind TEXT NOT NULL,
                    PRIMARY KEY(session_id,epoch,message_id));
                CREATE TABLE decisions(
                    at_ms INTEGER, session_id TEXT, epoch TEXT, updated_ms INTEGER,
                    state TEXT, age_min REAL, work_min REAL, action TEXT, reason TEXT,
                    compact_allowed INTEGER, result TEXT);
                CREATE TABLE attempts(
                    session_id TEXT,epoch TEXT,updated_ms INTEGER,result TEXT,request TEXT,
                    op TEXT,delivery TEXT,turn_id TEXT,PRIMARY KEY(session_id,epoch,updated_ms));
                INSERT INTO sends VALUES('old','v','input',123,'wake');
                INSERT INTO decisions VALUES(1,'old','v',2,'done',55,55,'wake','recent',0,'sent');
            """)
            db.execute(
                "insert into attempts values(?,?,?,'pending','req','op','admitted_submitted',null)",
                (SID, EPOCH, UPDATED),
            )
        log = self.state / "stage1.jsonl"
        prefix = b'{"result":"sent"}\n'
        log.write_bytes(prefix)
        config = self.root / "legacy.json"
        config.write_text(json.dumps(ENABLED))
        options = k.load_config(config)
        old_decision = self.rows()[0]

        def submission(epoch, op, item, stamp):
            self.db.execute(
                "insert into journal_submission_attempts values(?,?,?,?,?,0)",
                (SID, epoch, op, item, stamp),
            )
            self.db.execute(
                "insert into journal_items values(?,?,?,'message','user',1,0,null,'{}',?)",
                (SID, epoch, item, stamp),
            )
            self.db.commit()

        def respond(*args):
            if args[:2] == ("agent", "wait"):
                self.calls.append(args)
                return dict(
                    orcaSessionId=SID,
                    requestId=args[2],
                    status="done",
                    turn="own",
                    outcome="success",
                )
            if args[:2] == ("agent", "send"):
                self.calls.append(args)
                submission(EPOCH, "new-op", "new-input", self.now + 5)
                self.turn("response", self.now + 10, user="new-input")
                return dict(
                    receipt=dict(
                        kind="chat",
                        orcaSessionId=SID,
                        requestId="new-req",
                        delivery="admitted_submitted",
                        chat=dict(sessionId=SID, epoch=EPOCH, operationId="new-op"),
                    )
                )
            return Tick.cli(self, *args)

        self.cli = respond
        submission("other", "op", "wrong-epoch", NOW - 3)
        submission(EPOCH, "other", "wrong-op", NOW - 2)
        self.assertEqual(self.tick(**options), 2)
        self.assertEqual(len(self.rows("sends")), 1)
        self.assertEqual(self.observations()[-1]["reason"], "receipt_unknown")
        submission(EPOCH, "op", "input", NOW - 1)
        self.turn("reply", NOW, user="input")
        self.assertEqual(self.tick(), 0)
        with self.db:
            self.db.execute("update journal_items set hidden=1 where item_id='turn:reply'")
        self.assertEqual(self.tick(**options), 0)
        self.assertEqual(self.observations()[-1]["result"], "duplicate")
        self.assertEqual(self.rows("window_attempts"), [])
        with self.db:
            self.db.execute("update journal_items set hidden=0 where item_id='turn:reply'")
        self.agent["updatedAt"] = NOW
        self.now += 55 * 60000
        self.assertEqual(self.tick(**options), 0)
        self.assertEqual(
            [a[2] for a in self.calls if a[:2] == ("agent", "wait")], ["req", "new-req"]
        )
        self.assertEqual(sum(a[:2] == ("agent", "send") for a in self.calls), 1)
        self.assertEqual(self.rows()[0], old_decision)
        self.assertEqual([r["result"] for r in self.rows("attempts")], ["sent", "sent"])
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as reader:
            reader.execute("begin")
            self.assertEqual(reader.execute("pragma user_version").fetchone(), (1,))
            self.assertEqual(
                [r[1:] for r in reader.execute("pragma table_info(sends)")],
                [
                    ("session_id", "TEXT", 1, None, 1),
                    ("epoch", "TEXT", 1, None, 2),
                    ("message_id", "TEXT", 1, None, 3),
                    ("sent_ms", "INTEGER", 1, None, 0),
                    ("kind", "TEXT", 1, None, 0),
                ],
            )
            self.assertEqual(
                reader.execute(
                    "select session_id,epoch,message_id,sent_ms,kind from sends order by sent_ms"
                ).fetchall(),
                [
                    ("old", "v", "input", 123, "wake"),
                    (SID, EPOCH, "input", NOW - 1, "wake"),
                    (SID, EPOCH, "new-input", self.now + 5, "wake"),
                ],
            )
        self.assertTrue(log.read_bytes().startswith(prefix))
        self.assertEqual(
            [r["result"] for r in self.observations()],
            ["sent", "pending", "sent", "observe", "duplicate", "sent"],
        )
        self.assertEqual(
            self.observations()[-1],
            dict(
                tick_ms=self.now,
                at_ms=self.now,
                updated_ms=NOW,
                session_id=SID,
                epoch=EPOCH,
                state="done",
                provider="claude",
                role="chat",
                a=110,
                b=55,
                c=55,
                compacted=False,
                mark_ms=None,
                hint=None,
                streak=1,
                warning=None,
                action="wake",
                reason="recent",
                control=None,
                effective="wake",
                in_window=True,
                window_clock="completed",
                window_ms=NOW,
                window_in_range=True,
                miss=False,
                safety="ok",
                result="sent",
                send_ms=self.now,
                send_c=55, reply="unknown", turn_started_ms=None, turn_completed_ms=self.now + 10,
            ),
        )


class Main(TickFixture):
    default_cli = "/Applications/Orca.app/Contents/Resources/bin/orca"

    def setUp(self):
        super().setUp()
        self.home = self.root / "test home"
        self.default_db = self.home / "Library/Application Support/Orca"
        self.default_state = self.home / ".local/state/cache-keeper"
        self.config = self.home / ".config/cache-keeper/config.json"
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps(ENABLED))
        self.custom_cli = str(self.root / "custom cli")
        self.bots = [dict(name="sample-bot", paused=False)]

    def install_db(self, directory):
        directory.mkdir(parents=True)
        for name in ("agent-session-domain.db", "orchestration.db"):
            (directory / name).symlink_to(self.root / name)

    def invoke(self, *args, executable=default_cli, missing=False):
        def run(argv, **kwargs):
            self.assertEqual(argv[0], executable)
            self.assertEqual(argv[-3:], ["--json", "--environment", "local"])
            self.assertEqual(
                kwargs, dict(capture_output=True, timeout=15, stdin=subprocess.DEVNULL)
            )
            command = tuple(argv[1:-3])
            if missing:
                self.calls.append(command)
                raise FileNotFoundError
            if command[:2] == ("agent", "send"):
                self.calls.append(command)
                result = dict(mutation=dict(requestId="req"))
            elif command[:2] == ("agent", "wait"):
                self.calls.append(command)
                result = dict(status="pending")
            else:
                result = self.cli(*command)
            return subprocess.CompletedProcess(
                argv, 0, json.dumps(dict(ok=True, result=result)).encode()
            )

        mask = os.umask(0o077)
        try:
            with (
                patch.dict(os.environ, {"HOME": str(self.home)}, clear=True),
                patch.object(sys, "argv", ["keeper.py", *map(str, args)]),
                patch.object(sys, "stderr", io.StringIO()),
                patch("subprocess.run", side_effect=run),
                patch("time.time_ns", return_value=NOW * 1000000),
            ):
                return k.main()
        finally:
            os.umask(mask)

    def test_custom_cli(self):
        self.install_db(self.default_db)
        self.assertEqual(
            self.invoke("--orca-cli", self.custom_cli, executable=self.custom_cli), 0
        )
        self.assertIn(
            ("agent", "read", "orca_session_id:" + SID, "--limit", "1"), self.calls
        )

    def test_custom_database(self):
        database = self.home / "custom database"
        self.install_db(database)
        self.assertEqual(self.invoke("--orca-dir", database), 0)
        self.assertTrue((self.default_state / "keeper.sqlite3").is_file())
        self.assertFalse(self.default_db.exists())

    def test_custom_state(self):
        self.install_db(self.default_db)
        state = self.home / "custom state"
        self.assertEqual(self.invoke("--state-dir", state), 0)
        self.assertEqual(
            {p.name for p in state.iterdir()},
            {"keeper.sqlite3", "tick.lock", "codex.lock", "stage1.jsonl"},
        )
        self.assertFalse(self.default_state.exists())

    def test_manual_example_and_scheduled(self):
        self.install_db(self.default_db)
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(
            self.invoke("--config", Path(k.__file__).with_name("config.example.json")),
            0,
        )
        self.assertFalse(any(a[:2] == ("agent", "send") for a in self.calls))
        self.assertEqual(self.invoke("--config", self.config), 2)
        self.assertEqual(sum(a[:2] == ("agent", "send") for a in self.calls), 1)

    def test_combined_including_pending_lookup(self):
        args = (
            "--config",
            self.config,
            "--orca-cli",
            self.custom_cli,
            "--orca-dir",
            self.root,
            "--state-dir",
            self.state,
        )
        for _ in range(2):
            self.assertEqual(self.invoke(*args, executable=self.custom_cli), 2)
        self.assertEqual(sum(a[:2] == ("agent", "send") for a in self.calls), 1)
        self.assertIn(("agent", "wait", "req", "--timeout", "1"), self.calls)
        self.assertEqual(self.rows("attempts")[0]["request"], "req")
        self.assertFalse(self.default_state.exists())

    def test_no_fallback(self):
        self.install_db(self.default_db)
        bad = self.home / "invalid"
        bad.write_text("{")
        missing = self.home / "absent"
        for path in (missing, bad):
            self.assertEqual(self.invoke("--config", path), 64)
        self.assertEqual(self.invoke("--state-dir", bad), 1)
        self.assertFalse(self.default_state.exists())
        self.assertEqual(self.invoke("--orca-dir", missing), 1)
        self.assertFalse(missing.exists())
        self.assertEqual(self.calls, [])
        self.assertEqual(
            self.invoke("--orca-cli", missing, executable=str(missing), missing=True), 1
        )
        self.assertEqual(len(self.calls), 1)


FOLDER = Path(k.__file__).parent


class Distribution(unittest.TestCase):
    def generator(self):
        text = (FOLDER / "README.md").read_text(encoding="utf-8")
        start = text.index("python3 -I - <<'PY'\n") + len("python3 -I - <<'PY'\n")
        return text[start : text.index("\nPY\n", start) + 1]

    def test_readme_generates_observation_plist(self):
        import plistlib

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            config = home / ".config/cache-keeper/config.json"
            env = dict(os.environ, HOME=str(home))
            run = dict(
                input=self.generator(), cwd=FOLDER, env=env, text=True,
                capture_output=True,
            )
            missing = subprocess.run([sys.executable, "-I", "-"], **run)
            self.assertNotEqual(missing.returncode, 0)
            config.parent.mkdir(parents=True)
            config.write_bytes((FOLDER / "config.example.json").read_bytes())
            done = subprocess.run([sys.executable, "-I", "-"], **run)
            self.assertEqual(done.returncode, 0, done.stderr)
            out = home / ".config/cache-keeper/com.chemitaro.cache-keeper.plist"
            job = plistlib.loads(out.read_bytes())
            self.assertEqual(job["Label"], "com.chemitaro.cache-keeper")
            self.assertIs(job["KeepAlive"], True)
            self.assertEqual(job["ProcessType"], "Standard")
            self.assertNotIn("StartInterval", job)
            self.assertNotIn("StartCalendarInterval", job)
            self.assertEqual(
                job["ProgramArguments"],
                [
                    sys.executable,
                    "-IB",
                    str(FOLDER.resolve() / "keeper.py"),
                    "--config",
                    str(config),
                    "--daemon",
                ],
            )
            self.assertTrue(all(Path(a).is_absolute() for a in job["ProgramArguments"][::2]))
            self.assertNotIn(b"__", out.read_bytes())
            self.assertFalse(k.load_config(config)["send"])
            before = out.read_bytes()
            again = subprocess.run([sys.executable, "-I", "-"], **run)
            self.assertNotEqual(again.returncode, 0)
            self.assertEqual(out.read_bytes(), before)

    def test_readme_covers_operation(self):
        text = (FOLDER / "README.md").read_text(encoding="utf-8")
        for needle in (
            "MIT",
            "plutil -lint",
            "launchctl bootstrap",
            "launchctl bootout",
            "launchctl print",
            "--orca-cli",
            "--orca-dir",
            "--state-dir",
            "--config",
            "owner_log_ready",
            "verified",
            "stage1.jsonl",
            "keeper.sqlite3",
            "user_version",
            "python3 -B -m unittest discover -s . -p 'test_*.py'",
        ):
            self.assertIn(needle, text)
        for key in k.load_config(FOLDER / "config.example.json"):
            self.assertIn(f"`{key}`", text)
        for code in ("64", "75"):
            self.assertIn(f"`{code}`", text)

    def test_license_is_mit(self):
        text = (FOLDER / "LICENSE").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("MIT License\n\nCopyright (c) 2026 chemitaro\n"))
        for phrase in (
            "Permission is hereby granted, free of charge, to any person obtaining a copy",
            "The above copyright notice and this permission notice shall be included in all",
            'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND',
        ):
            self.assertIn(phrase, text)


OLD_MARK = """
    SELECT json_extract(payload_json,'$.observedAt')
    FROM journal_items WHERE session_id=? AND epoch=? AND hidden=0 AND root=1
      AND kind='status' AND json_extract(payload_json,'$.body.compaction') IS NOT NULL
    ORDER BY sequence DESC LIMIT 1"""


class MarkQueries:
    """Record the end of history, optionally answering from the original query."""

    def __init__(self, db, original):
        self.db = db
        self.original = original
        self.queries = []

    def execute(self, sql, args=()):
        if self.queries or "$.body.compaction" in sql:
            self.queries.append((sql, args))
            if self.original:
                cursor = self.db.execute(OLD_MARK, args)
                if "group by" in sql.lower():
                    # Adapt only the row shape, including a present but NULL time.
                    row = cursor.fetchone()
                    if row is None:
                        return self.db.execute("select 1, 1, null where 0")
                    return self.db.execute("select 1, 1, ?", row)
                return cursor
        return self.db.execute(sql, args)


def mark_payload(at):
    return json.dumps({"observedAt": at, "body": {"compaction": {}}})


class MarkQuery(TickFixture):
    def setUp(self):
        super().setUp()
        self.log = k.ledger(":memory:")
        self.addCleanup(self.log.close)
        self.db.executescript("""
            alter table journal_items add column sequence_index;
            alter table journal_items add column ordinal;
        """)

    def indexes(self):
        self.db.executescript("""
            create index position on journal_items
                (session_id, epoch, sequence, sequence_index, ordinal) where hidden=0;
            create index category on journal_items
                (session_id, epoch, kind, ordinal) where hidden=0;
        """)

    def status(self, seq, payload, secondary=0, ordinal=0, *,
               sid=SID, epoch=EPOCH, hidden=0, root=1, kind="status"):
        self.db.execute("""insert into journal_items
            (session_id, epoch, kind, root, hidden, payload_json, sequence, sequence_index, ordinal)
            values (?,?,?,?,?,?,?,?,?)""",
            (sid, epoch, kind, root, hidden, payload, seq, secondary, ordinal))

    def observe(self, source, provider="claude"):
        chat = k.Chat(SID, "done", 55)
        try:
            result = k.history(self.log, source, SID, EPOCH, NOW, chat, provider)
        except sqlite3.Error as error:
            if not source.queries:
                raise
            result = (type(error), getattr(error, "sqlite_errorcode", None))
        return (result, type(result), chat, type(chat.mark_ms), type(chat.completed),
                type(chat.work), type(chat.latest[1]) if chat.latest else None)

    def compare(self, provider="claude", early=False):
        old = MarkQueries(self.db, True)
        current = MarkQueries(self.db, False)
        expected = self.observe(old, provider)
        self.assertEqual(self.observe(current, provider), expected)
        for source in (old, current):
            self.assertEqual(bool(source.queries), not early)
            for _, args in source.queries:
                self.assertEqual(args, (SID, EPOCH))
        return expected[0]

    def test_mark_selection(self):
        valid = mark_payload(UPDATED + 1)
        for indexed in (False, True):
            if indexed:
                self.indexes()
            for excluded in (dict(sid="other"), dict(epoch="other"), dict(hidden=1),
                             dict(root=0), dict(kind="message")):
                self.status(8, valid, **excluded)
                self.status(9, "{", **excluded)
            self.compare()
            for payload in [
                "{}", '{"body":{"compaction":{}}}',
                *(json.dumps(dict(body=dict(compaction=value), observedAt=NOW))
                  for value in (None, False, 0, {})),
                *(mark_payload(at) for at in (None, "1", 1, UPDATED + 0.5, 0, -1,
                                              UPDATED - 1, UPDATED, UPDATED + 1, NOW, NOW + 1)),
            ]:
                with self.subTest(indexed=indexed, payload=payload):
                    self.status(2, payload)
                    self.compare()
                    self.db.execute("delete from journal_items where sequence=2")
            self.db.execute("delete from journal_items where kind!='turn'")

    def test_ties_and_damage(self):
        a, b, invalid = map(mark_payload, (NOW, UPDATED - 1, -1))
        for indexed in (False, True):
            if indexed:
                self.indexes()
            for rows in [
                [(1, a), (2, b)], [(1, a), (2, invalid)],
                [(2, a, 0, 0), (2, b, 1, 1)], [(2, a, 1, 0), (2, b, 0, 1)], [(2, invalid, 0, 1), (2, a, 1, 0)],
                [(1, a), (1, b), (2, invalid)], [(None, a)], [(None, a), (None, b)],
                [(None, a), (0, b)], [(1, "{"), (2, a)], [(1, a), (2, "{")],
                [(1, "{")], [(1, "{"), (2, a), (2, b)], [(1, None), (2, a)],
                [(1, None)], [(1, a), (2, None)],
            ]:
                with self.subTest(indexed=indexed, rows=rows):
                    for row in rows:
                        self.status(*row)
                    result = self.compare()
                    if rows == [(1, "{")]:
                        self.assertIs(result[0], sqlite3.OperationalError)
                    if indexed and sqlite3.sqlite_version == "3.46.0" and rows == [(1, "{"), (2, a)]:
                        self.assertEqual(result, UPDATED)
                    self.db.execute("delete from journal_items where kind='status'")

    def test_providers_and_missing_completion(self):
        for indexed in (False, True):
            if indexed:
                self.indexes()
            self.db.execute("update journal_items set turn_completed_at=?", (float(UPDATED),))
            self.status(1, mark_payload(NOW))
            for provider in ("claude", "codex", "antigravity"):
                self.compare(provider)
            self.db.execute("update journal_items set turn_completed_at=null")
            self.compare("codex", early=True)
            self.compare(early=True)
            self.db.execute("delete from journal_items where kind='status'")
            self.compare(early=True)

    def patrol(self, case, original):
        self.state = self.root / f"{case}-{original}"
        with self.db:
            self.db.execute("delete from journal_items where kind='status'")
            if case == "initial":
                self.status(1, mark_payload(NOW))
        lists = deliveries = 0

        def cli(*args):
            nonlocal lists, deliveries
            if args == ("agent", "list"):
                lists += 1
                if lists == 2 and case in ("added", "damaged"):
                    with self.db:
                        self.status(2, "{" if case == "damaged" else mark_payload(NOW))
            if args[:2] == ("agent", "send"):
                deliveries += 1
                return {}
            return self.cli(*args)

        history = k.history

        def inspect(log, db, *args):
            return history(log, MarkQueries(db, original), *args)

        with patch.object(k, "history", inspect):
            code = k.tick(self.root, self.state, ENABLED, cli, lambda: NOW)
        record = self.observations()[-1]
        return code, record, len(self.rows("attempts")), len(self.rows("window_attempts")), deliveries

    def test_patrol_and_recheck(self):
        self.indexes()
        for case in ("send", "initial", "added", "damaged"):
            with self.subTest(case=case):
                expected = self.patrol(case, True)
                self.assertEqual(self.patrol(case, False), expected)
                _, record, attempts, windows, deliveries = expected
                count = int(case == "send")
                self.assertEqual((attempts, windows, deliveries), (count, count, count))
                if case == "added":
                    self.assertEqual(record["reason"], "role_changed")
                if case == "damaged":
                    self.assertEqual(record["result"], "unknown")

    def test_mark_query_work(self):
        self.db.execute("delete from journal_items")
        self.indexes()
        for kind, size in (("message", 10000), ("status", 10)):
            for i in range(size):
                self.status(i, "{}", 0, i, kind=kind)
        current = MarkQueries(self.db, False)
        self.assertEqual(self.observe(current), self.observe(MarkQueries(self.db, True)))
        self.assertTrue(current.queries)

        def measure(queries):
            plans = []
            notifications = 0

            def progress():
                nonlocal notifications
                notifications += 1
                return 0

            for sql, args in queries:
                self.assertEqual(args, (SID, EPOCH))
                plans.extend(row[3] for row in self.db.execute("explain query plan " + sql, args))
            self.db.set_progress_handler(progress, 100)
            try:
                for sql, args in queries:
                    self.assertEqual(self.db.execute(sql, args).fetchall(), [])
            finally:
                self.db.set_progress_handler(None, 0)
            return plans, notifications

        old = measure([(OLD_MARK, (SID, EPOCH))])
        new = measure(current.queries)
        print("SQLite", sqlite3.sqlite_version, "original", old, "current", new)
        if sqlite3.sqlite_version == "3.46.0":
            self.assertLess(new[1], old[1])
            self.assertTrue(any("kind=?" in detail.lower().replace(" ", "") for detail in new[0]))
