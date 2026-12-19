from datetime import datetime, timezone
import io
import json
import sqlite3
import sys
from contextlib import closing, redirect_stderr, redirect_stdout
import os
from pathlib import Path
from unittest.mock import patch

import keeper as k
from test_keeper import ENABLED, EPOCH, NOW, SID, UPDATED, TickFixture


UUID = "abcd1234-1234-1234-1234-123456789abc"
ITEM = f"legacy:claude:{UUID.upper()}:turn"
START = 1_700_000_000_123_456_789


def stamp(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()


class PrefixFixture(TickFixture):
    def setUp(self):
        super().setUp()
        home = patch.dict(os.environ, HOME=str(self.root))
        home.start()
        self.addCleanup(home.stop)
        self.claude = self.root / ".claude"
        self.user = self.root / ".claude.json"
        self.project = self.claude / "projects" / "example"
        self.project.mkdir(parents=True)
        self.path = self.project / (UUID + ".jsonl")
        self.mark = dict(
            type="attachment",
            sessionId=UUID,
            cwd=str(self.root),
            timestamp="2023-11-15T07:13:20.123456789+09:00",
            attachment=dict(type="instructions"),
        )
        self.shape = dict(
            type="api-request-shape",
            sessionId=UUID.upper(),
            timestamp="2023-11-14T22:13:22Z",
        )
        self.request = dict(type="api-request", sessionId=UUID.upper(),
                            timestamp=stamp(UPDATED - 1000))
        self.answer = dict(type="assistant", sessionId=UUID, timestamp=stamp(UPDATED),
                           message={"usage": {"input_tokens": 1}})
        self.write(self.mark, self.request, self.answer)
        self.identify(ITEM)

    def identify(self, item):
        with self.db:
            self.db.execute(
                "update journal_items set item_id=? where kind='turn'", (item,)
            )

    def write(self, *rows):
        self.path.write_text("".join(json.dumps(row) + "\n" for row in rows))


class Patrol(PrefixFixture):
    def test_completion_window_in_both_modes(self):
        self.agent["updatedAt"] = UPDATED + 14 * 60000
        self.bots = [dict(name="bot", paused=False)]
        self.cli = self.submit
        self.assertEqual(self.tick(), 0)
        self.assertEqual(self.rows()[-1]["action"], "wake")
        self.assertEqual(k.tick(self.root, self.state, ENABLED, self.cli,
                                lambda: NOW, scheduled_ms=NOW), 0)
        self.assertEqual([r["result"] for r in self.rows()], ["observe", "sent"])
        for row, decision in zip(self.observations(), self.rows()):
            self.assertEqual((row["b"], row["c"], decision["age_min"]), (41, 55, 41))
            self.assertEqual((row["window_clock"], row["window_ms"], row["window_in_range"]),
                             ("completed", UPDATED, True))
            self.assertFalse(row["in_window"])
            self.assertEqual(row["reason"], "home")
            self.assertNotIn(UUID, json.dumps(row).lower())
            self.assertNotIn(str(self.root), json.dumps(row))
        self.assertEqual(sum(c[:2] == ("agent", "send") for c in self.calls), 1)

    def test_completion_boundaries_and_reverse_skew(self):
        for start, end in ((53, 59), (54, 58)):
            for minute in (start, end):
                for offset in (-1, 0, 1):
                    elapsed = minute * 60000 + offset
                    self.now = UPDATED + elapsed
                    self.agent["updatedAt"] = self.now - 41 * 60000
                    self.tick(start=start, end=end, always=[SID])
                    row = self.observations()[-1]
                    inside = start * 60000 <= elapsed < end * 60000
                    self.assertEqual(row["window_in_range"], inside)
                    outside = "none" if elapsed < start * 60000 else "cold"
                    self.assertEqual(row["effective"], "wake" if inside else outside)
                    self.assertEqual(row["control"], "always" if inside else None)
        self.now = UPDATED + 41 * 60000
        self.agent["updatedAt"] = self.now - 55 * 60000
        self.tick(**ENABLED, always=[SID])
        self.assertEqual(self.rows()[-1]["reason"], "early")
        for provider in ("codex", "antigravity"):
            self.agent["agent"] = provider
            self.tick(**ENABLED)
            row = self.observations()[-1]
            self.assertEqual((row["window_clock"], row["window_ms"], row["effective"]),
                             ("completed", UPDATED, "miss") if provider == "codex" else
                             ("completed", UPDATED, "none"))
        self.assertFalse(self.rows("attempts"))

    def test_streak_recheck_uses_completion(self):
        self.agent["updatedAt"] += 14 * 60000
        self.tick()
        for i in range(26):
            item = ITEM if i == 0 else "turn:" + str(i)
            if i:
                self.turn(str(i), UPDATED - i * 3000000)
            with sqlite3.connect(self.state / "keeper.sqlite3") as db:
                db.execute("insert into attempts(session_id,epoch,updated_ms,result,turn_id) values(?,?,?,'sent',?)",
                           (SID, EPOCH, i, item))
            if i == 24:
                self.calls.clear()
                self.tick(always=[SID])
                self.assertEqual(self.observations()[-1]["streak"], 25)
                self.assertEqual(self.observations()[-1]["effective"], "wake")
                self.assertEqual(sum(c[1] == "worker-list" for c in self.calls), 1)

        def unavailable(*args):
            if args[1] == "worker-list" and args in self.calls:
                raise OSError
            return TickFixture.cli(self, *args)

        self.calls.clear()
        self.cli = unavailable
        self.tick(**ENABLED, always=[SID])
        row = self.observations()[-1]
        self.assertEqual((row["streak"], row["warning"], row["safety"]),
                         (26, "unavailable", "worker_unknown"))
        self.assertEqual((row["reason"], row["effective"]), ("worker_unknown", "none"))
        self.assertFalse(self.rows("window_attempts"))

    def recheck(self, change, *, allow_send=False):
        self.calls.clear()

        def cli(*args):
            if args == ("agent", "list") and args in self.calls:
                change()
            if allow_send:
                return self.submit(*args)
            return TickFixture.cli(self, *args)

        self.cli = cli
        self.assertEqual(self.tick(**ENABLED), 0)

    def test_clock_reversal_cannot_make_update_future_at_send(self):
        self.agent["updatedAt"] = NOW
        self.recheck(lambda: setattr(self, "now", NOW - 1))
        self.assertEqual(self.rows()[-1]["result"], "changed")
        self.assertFalse(self.rows("attempts"))

    def test_invalid_fresh_listing(self):
        for change in ({"updatedAt": float(UPDATED)}, {"updatedAt": UPDATED + 1},
                       {"kind": "other"}, {"agent": "codex"}, {"state": "working"}):
            self.recheck(lambda: setattr(self, "agents", [dict(self.agent, **change)]))
            self.assertEqual(self.rows()[-1]["result"], "changed")
            self.agents = [self.agent]
        self.assertFalse(self.rows("attempts"))

    def test_new_turn_completion_worktree_or_epoch(self):
        for field, value in (
            ("item_id", "old"),
            ("turn_completed_at", UPDATED + 1),
            ("worktreeId", "other"),
            ("epoch", "new"),
        ):

            def change():
                if field == "worktreeId":
                    self.agents = [dict(self.agent, worktreeId=value)]
                else:
                    table = (
                        "journal_chat_state" if field == "epoch" else "journal_items"
                    )
                    with self.db:
                        self.db.execute(f"update {table} set {field}=?", (value,))

            self.recheck(change)
            self.assertEqual(self.rows()[-1]["result"], "changed")
            self.assertEqual(self.rows("attempts"), [])
            self.agents = [self.agent]
            with self.db:
                self.db.execute(
                    "update journal_items set item_id=?,turn_completed_at=?",
                    (ITEM, UPDATED),
                )

    def submit(self, *args):
        if args[:2] == ("agent", "send"):
            self.calls.append(args)
            sid = args[2].split(":")[1]
            with self.db:
                self.db.execute(
                    "insert into journal_submission_attempts values (?,?,?,?,?,0)",
                    (sid, EPOCH, "op", "msg", NOW),
                )
                self.db.execute(
                    """insert into journal_items values
                    (?,?,'msg','message','user',1,0,null,'{}',?)""",
                    (sid, EPOCH, NOW),
                )
                self.db.execute(
                    """insert into journal_items values
                    (?,?,'ping','turn',null,1,0,?,'{"body":{"userItemId":"msg"}}',?)""",
                    (sid, EPOCH, NOW, NOW),
                )
            return dict(
                receipt=dict(
                    kind="chat",
                    orcaSessionId=sid,
                    requestId=sid,
                    delivery="admitted_submitted",
                    chat=dict(sessionId=sid, epoch=EPOCH, operationId="op"),
                )
            )
        if args[:2] == ("agent", "wait"):
            self.calls.append(args)
            return dict(
                orcaSessionId=args[2],
                requestId=args[2],
                status="done",
                turn="own",
                outcome="success",
            )
        return TickFixture.cli(self, *args)

    def test_restart_and_duplicate(self):
        settings = self.claude / "settings.json"
        settings.write_text("{}")
        os.utime(settings, ns=(START, START + 1))
        self.write(
            self.mark,
            dict(
                self.mark,
                timestamp="2023-11-14T22:13:21Z",
                attachment=dict(type="instructions", reason="session_start"),
            ),
            self.request, self.answer,
        )
        self.cli = self.submit
        self.assertEqual(self.tick(), 0)
        self.assertEqual(self.rows()[-1]["reason"], "recent")
        self.assertEqual(self.tick(**ENABLED), 0)
        self.assertEqual(self.rows()[-1]["result"], "sent")
        with self.db:
            self.db.execute("update journal_items set hidden=1 where item_id='ping'")
        self.assertEqual(self.tick(**ENABLED), 0)
        self.assertEqual(self.rows()[-1]["result"], "duplicate")
        self.assertEqual(len(self.rows("attempts")), 1)

    def test_daily_hold_preserves_budget(self):
        self.check_budget(lambda: None, "daily_limit")

    def check_budget(self, change, reason):
        self.state.mkdir(mode=0o700)
        with closing(k.ledger(self.state / "keeper.sqlite3")) as db, db:
            db.executemany(
                "insert into attempts(session_id,epoch,updated_ms,result,quota_day) "
                "values(?,'old',?,'sent',23148)",
                [(sid, i) for sid in (SID, "sample-10") for i in range(24)],
            )
        for i in range(11):
            sid = f"sample-{i}"
            self.agents.append(dict(self.agent, orcaSessionId=sid))
            with self.db:
                self.db.execute(
                    "insert into journal_chat_state values (?,?)", (sid, EPOCH)
                )
                self.db.execute(
                    """insert into journal_items select ?,epoch,'old',kind,message_role,
                    root,hidden,turn_completed_at,payload_json,sequence from journal_items
                    where session_id=?""",
                    (sid, SID),
                )

        def cli(*args):
            if args == ("agent", "list") and args in self.calls:
                change()
            return self.submit(*args)

        self.cli = cli
        self.assertEqual(self.tick(**ENABLED), 0)
        self.assertEqual(self.rows()[0]["reason"], reason)
        self.assertEqual(self.rows()[-1]["result"], "limit")
        self.assertEqual(len(self.rows("attempts")), 48 + 10)
        self.assertEqual([r["session_id"] for r in self.rows("window_attempts")],
                         [f"sample-{i}" for i in range(10)])
        self.assertEqual(len(self.rows("sends")), 10)
        self.assertEqual(sum(c[:2] == ("agent", "send") for c in self.calls), 10)
