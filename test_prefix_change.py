import io
import json
import sqlite3
import sys
from contextlib import closing, redirect_stderr, redirect_stdout
import os
from pathlib import Path
from unittest.mock import patch

import keeper as k
from test_keeper import EPOCH, NOW, SID, UPDATED, TickFixture


UUID = "abcd1234-1234-1234-1234-123456789abc"
ITEM = f"legacy:claude:{UUID.upper()}:turn"
START = 1_700_000_000_123_456_789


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
        self.write(self.mark)
        self.identify(ITEM)

    def identify(self, item):
        with self.db:
            self.db.execute(
                "update journal_items set item_id=? where kind='turn'", (item,)
            )

    def write(self, *rows):
        self.path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    def start(self):
        latest = k.turns(self.db, SID, EPOCH).fetchone()
        return k.prefix_start(latest, self.agent["worktreeId"], self.claude, NOW)


class Launch(PrefixFixture):
    def test_latest_visible_root_turn(self):
        for field, value in (
            ("session_id", "another"),
            ("epoch", "older"),
            ("hidden", 1),
            ("root", 0),
            ("turn_completed_at", None),
            ("kind", "message"),
            ("sequence", 1),
        ):
            with self.db:
                self.db.execute(
                    """insert into journal_items values
                    (?,?,'old','turn',null,1,0,?,'{}',?)""",
                    (SID, EPOCH, UPDATED, UPDATED + 1),
                )
                self.db.execute(
                    f"update journal_items set {field}=? where rowid=last_insert_rowid()",
                    (value,),
                )
        self.assertEqual(self.start(), (START, str(self.root), None, self.project))

    def test_legacy_and_bad_ids(self):
        self.path.unlink()
        self.identify("old")
        self.assertIsNone(self.start())
        for item in (
            None,
            "",
            1,
            "legacy:claude:",
            ITEM[:-4],
            ITEM[:-5],
            ITEM.replace("A", "/"),
            ITEM.replace("A", "１"),
            f"legacy:claude:../{UUID}:turn",
        ):
            with self.subTest(item=item):
                self.identify(item)
                self.assertEqual(self.start(), "prefix_unknown")

    def test_exactly_one_regular_file(self):
        other = self.project.parent / "other"
        other.mkdir()
        second = other / self.path.name
        second.write_bytes(self.path.read_bytes())
        self.assertEqual(self.start(), "prefix_unknown")
        second.unlink()
        second.symlink_to(self.path)
        self.assertEqual(self.start(), "prefix_unknown")
        second.unlink()
        self.project.rename(other / "nested")
        self.project.symlink_to(other / "nested")
        self.assertEqual(self.start(), "prefix_unknown")

    def test_restart_carries_memory_and_ignores_later_noise(self):
        memory = self.root / "elsewhere" / "MEMORY.md"
        initial = dict(
            self.mark,
            attachment=dict(
                type="instructions", files=[dict(type="AutoMem", path=str(memory))]
            ),
        )
        restart = dict(
            self.mark, attachment=dict(type="instructions", reason="session_start")
        )
        later = dict(restart, timestamp="2023-11-14T22:13:21Z")
        self.write(
            initial,
            restart,
            later,
            dict(restart, isSidechain=True),
            dict(restart, sessionId="other"),
            dict(self.mark, type="api-request-shape"),
            dict(initial, timestamp="2023-11-14T22:13:22Z"),
        )
        self.assertEqual(
            self.start(), (1700000001000000000, str(self.root), memory, self.project)
        )
        self.write(self.mark, initial)
        self.assertEqual(self.start(), (START, str(self.root), None, self.project))

    def test_invalid_latest_launch_or_transcript(self):
        for stamp in (
            "1970-01-01T00:00:00Z",
            "bad",
            None,
            "2023-11-15T07:13:20",
            "2033-05-18T03:33:20Z",
            "2100-01-01T00:00:00Z",
        ):
            self.write(
                self.mark,
                dict(
                    self.mark,
                    timestamp=stamp,
                    attachment=dict(type="instructions", reason="session_start"),
                ),
            )
            self.assertEqual(self.start(), "prefix_unknown")
        for cwd in ("relative", str(self.project), str(self.root / "missing")):
            self.write(dict(self.mark, cwd=cwd))
            self.assertEqual(self.start(), "prefix_unknown")
        self.write(dict(self.mark, type="api-request-shape"))
        self.assertEqual(self.start(), "prefix_unknown")
        for tail in (b"{", b"[]", b"\xff", b'{"invalid":NaN}'):
            self.write(self.mark)
            with self.path.open("ab") as stream:
                stream.write(tail)
            self.assertEqual(self.start(), "prefix_unknown")

    def test_replacement_during_read(self):
        original = json.loads

        def replace(line, **options):
            self.path.unlink()
            self.write(self.mark)
            return original(line, **options)

        with patch("json.loads", replace):
            self.assertEqual(self.start(), "prefix_unknown")


class Changes(PrefixFixture):
    def setUp(self):
        super().setUp()
        self.work = self.root / "work"
        self.work.mkdir()
        self.mark["cwd"] = str(self.work)
        self.agent["worktreeId"] = "example::" + str(self.work)
        self.write(self.mark)

    def check(self):
        return k.prefix_changes(self.start(), self.claude, self.user)

    def boundary(self, path):
        for offset, expected in ((-1, None), (0, None), (1, "prefix_changed")):
            with self.subTest(path=path.name, offset=offset):
                os.utime(path, ns=(START, START + offset), follow_symlinks=False)
                self.assertEqual(self.check(), expected)
        path.unlink()

    def test_files(self):
        self.assertIsNone(self.check())
        for base, names in (
            (self.claude, ["settings.json", "settings.local.json", "CLAUDE.md"]),
            (
                self.work,
                [
                    "CLAUDE.md",
                    "AGENTS.md",
                    ".claude/CLAUDE.md",
                    ".claude/settings.json",
                    ".claude/settings.local.json",
                    ".mcp.json",
                ],
            ),
            (self.project, ["memory/MEMORY.md"]),
        ):
            for name in names:
                path = base / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
                self.boundary(path)

    def test_skills_and_links(self):
        for base in (self.claude, self.work / ".claude"):
            skills = base / "skills"
            for name in ("demo/README.md", ".hidden/SKILL.md", "demo/nested/SKILL.md"):
                path = skills / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            self.assertIsNone(self.check())
            definition = skills / "demo/SKILL.md"
            definition.touch()
            self.boundary(definition)
            target = base / "elsewhere"
            target.mkdir()
            link = skills / "shared"
            link.symlink_to(target)
            self.boundary(link)
            link.symlink_to(target)
            os.utime(link, ns=(START, START), follow_symlinks=False)
            source = target / "SKILL.md"
            source.touch()
            self.boundary(source)
            definition.symlink_to(target / "file")
            (target / "file").touch()
            os.utime(definition, ns=(START, START), follow_symlinks=False)
            self.boundary(target / "file")
            self.assertEqual(self.check(), "prefix_unknown")
            definition.unlink()

    def test_explicit_memory_and_failures(self):
        memory = self.root / "separate/MEMORY.md"
        memory.parent.mkdir()
        self.mark["attachment"]["files"] = [dict(type="AutoMem", path=str(memory))]
        self.write(self.mark)
        self.assertEqual(self.check(), "prefix_unknown")
        memory.touch()
        self.boundary(memory)
        self.write(dict(self.mark, attachment=dict(type="instructions")))
        loop = self.work / "AGENTS.md"
        loop.symlink_to(loop)
        self.assertEqual(self.check(), "prefix_unknown")
        (self.claude / "settings.json").touch()
        self.assertEqual(self.check(), "prefix_changed")
        loop.unlink()
        (self.claude / "settings.json").unlink()
        (self.claude / "skills").mkdir()
        with patch.object(Path, "iterdir", side_effect=PermissionError):
            start = k.PrefixStart(START, str(self.work), None, self.project)
            self.assertEqual(
                k.prefix_changes(start, self.claude, self.user), "prefix_unknown"
            )

    def test_mcp_maps(self):
        servers = {"sample": {"command": "secret-value"}}
        for data in (
            {},
            {"mcpServers": {}},
            {"projects": {"other": {"mcpServers": servers}}},
        ):
            self.user.write_text(json.dumps(data))
            self.assertIsNone(self.check())
        for data in (
            [],
            {"projects": None},
            {"mcpServers": "bad"},
            {"projects": {str(self.work): {"mcpServers": []}}},
        ):
            self.user.write_text(json.dumps(data))
            self.assertEqual(self.check(), "prefix_unknown")
        self.user.write_text("broken")
        self.assertEqual(self.check(), "prefix_unknown")
        for data in (
            {"mcpServers": servers},
            {"projects": {str(self.work): {"mcpServers": servers}}},
        ):
            self.user.write_text(json.dumps(data))
            self.boundary(self.user)

    def test_mcp_uses_recorded_spelling_and_skips_unrelated_link(self):
        spelling = str(self.work) + "/"
        self.write(dict(self.mark, cwd=spelling))
        target = self.root / "settings"
        target.write_text("{}")
        self.user.symlink_to(target)
        self.assertIsNone(self.check())
        target.write_text(
            json.dumps({"projects": {spelling: {"mcpServers": {"sample": {}}}}})
        )
        self.assertEqual(self.check(), "prefix_changed")
        self.user.unlink()
        self.user.mkdir()
        self.assertEqual(self.check(), "prefix_unknown")

    def test_skill_disappears_while_scanning(self):
        skill = self.claude / "skills" / "demo"
        skill.mkdir(parents=True)
        original = Path.iterdir

        def entries(path):
            for child in original(path):
                if child == skill:
                    child.rmdir()
                yield child

        with patch.object(Path, "iterdir", entries):
            self.assertEqual(self.check(), "prefix_unknown")


ENABLED = dict(send=True, owner_log_ready=True, verified=["claude"])


class Patrol(PrefixFixture):
    def held(self, reason="prefix_changed", control=None):
        row = self.observations()[-1]
        for record in (row, self.rows()[-1]):
            self.assertEqual(
                (record["action"], record["reason"], record["result"]),
                ("none", reason, "observe"),
            )
        self.assertEqual(
            (row["control"], row["effective"], row["miss"]), (control, "none", False)
        )
        self.assertNotIn("send_ms", row)
        self.assertNotIn("send_c", row)
        self.assertFalse(self.rows("attempts"))
        self.assertFalse(self.rows("sends"))
        self.assertFalse(any(call[:2] == ("agent", "send") for call in self.calls))

    def test_size_and_modes(self):
        settings = self.claude / "settings.json"
        settings.touch()
        os.utime(settings, ns=(START, START + 1))
        for size in (100, 500000):
            with self.db:
                self.db.execute(
                    """update journal_items set payload_json=json_set(
                    payload_json,'$.body.contextUsage.used.usedTokens',?)""",
                    (size,),
                )
            for options in ({}, ENABLED):
                self.assertEqual(self.tick(**options), 0)
                self.held()
        self.path.unlink()
        for options in ({}, ENABLED):
            self.assertEqual(self.tick(**options), 0)
            self.held("prefix_unknown")

    def recheck(self, change):
        self.calls.clear()

        def cli(*args):
            if args == ("agent", "list") and args in self.calls:
                change()
            return TickFixture.cli(self, *args)

        self.cli = cli
        self.assertEqual(self.tick(**ENABLED), 0)

    def test_late_change_and_missing(self):
        settings = self.claude / "settings.json"
        self.recheck(settings.touch)
        self.held()
        settings.unlink()
        self.recheck(self.path.unlink)
        self.held("prefix_unknown")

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

    def test_controls_roles_and_safety(self):
        (self.claude / "settings.json").touch()
        self.bots = [dict(name="bot", paused=False)]
        for options in ({}, ENABLED):
            self.tick(**options)
            self.held()
            self.assertEqual(self.observations()[-1]["role"], "home")
        self.bots = []
        with self.org:
            self.org.execute("insert into runs values('run',?)", (SID,))
            self.org.execute(
                "insert into dispatch_contexts values('d','run','worker','dispatched',1)"
            )
        self.workers = [
            dict(
                dispatchId="d",
                runId="run",
                dispatchStatus="dispatched",
                projection=dict(liveness=dict(verdict="live"), outcome="in_progress"),
            )
        ]
        for options in ({}, ENABLED):
            self.tick(**options)
            self.held()
            self.assertEqual(self.observations()[-1]["role"], "waiting")
        with self.db:
            self.db.execute(
                """insert into journal_items values
                (?,?,'mark','status',null,1,0,null,?,?)""",
                (
                    SID,
                    EPOCH,
                    json.dumps(
                        dict(observedAt=UPDATED + 1, body=dict(compaction=True))
                    ),
                    NOW,
                ),
            )
        for options in ({}, ENABLED):
            self.tick(**options, always=[SID])
            self.held(control="always")
            self.assertTrue(self.observations()[-1]["compacted"])
        self.tick(**ENABLED, always=[SID], exclude=[SID])
        self.assertEqual(self.observations()[-1]["control"], "excluded")
        pulse = self.root / ".workbench/coordinate/pulse.state.json"
        pulse.parent.mkdir(parents=True)
        pulse.write_text(
            json.dumps(dict(pid=os.getpid(), status="running", run_id="run"))
        )
        self.tick(**ENABLED, always=[SID])
        self.assertEqual(self.observations()[-1]["control"], "coord_pulse")
        pulse.unlink()
        with self.db:
            self.db.execute(
                "update journal_items set turn_completed_at=? where kind='turn'",
                (NOW - 3600000,),
            )
        self.tick(**ENABLED, always=[SID])
        self.assertEqual(self.observations()[-1]["safety"], "unsafe_c")
        self.assertEqual(self.rows()[-1]["reason"], "compacted")
        self.assertFalse(self.rows("attempts"))

    def test_window_expires_during_second_read(self):
        original = json.loads
        reads = 0

        def slow(line, **options):
            nonlocal reads
            data = original(line, **options)
            if data == self.mark:
                reads += 1
                if reads == 2:
                    self.now = UPDATED + 59 * 60000
            return data

        with patch("json.loads", slow):
            self.assertEqual(self.tick(**ENABLED), 0)
        self.assertEqual(self.observations()[-1]["result"], "expired")
        self.assertEqual(self.observations()[-1]["send_ms"], UPDATED + 59 * 60000)
        self.assertFalse(self.rows("attempts"))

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
        settings.touch()
        os.utime(settings, ns=(START, START + 1))
        self.write(
            self.mark,
            dict(
                self.mark,
                timestamp="2023-11-14T22:13:21Z",
                attachment=dict(type="instructions", reason="session_start"),
            ),
        )
        self.cli = self.submit
        self.assertEqual(self.tick(), 0)
        self.assertEqual(self.rows()[-1]["reason"], "recent")
        self.assertEqual(self.tick(**ENABLED), 0)
        self.assertEqual(self.rows()[-1]["result"], "sent")
        self.assertEqual(self.tick(**ENABLED), 0)
        self.assertEqual(self.rows()[-1]["result"], "duplicate")
        self.assertEqual(len(self.rows("attempts")), 1)

    def test_late_hold_preserves_budget(self):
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
                (self.claude / "settings.json").touch()
            return self.submit(*args)

        self.cli = cli
        self.assertEqual(self.tick(**ENABLED), 0)
        self.assertEqual(self.rows()[0]["reason"], "prefix_changed")
        self.assertEqual(self.rows()[-1]["result"], "limit")
        self.assertEqual(len(self.rows("attempts")), 10)
        self.assertEqual(len(self.rows("sends")), 10)
        self.assertEqual(sum(c[:2] == ("agent", "send") for c in self.calls), 10)

    def test_legacy_bypasses_missing_source_in_both_modes(self):
        self.identify("old-format")
        self.path.unlink()
        self.cli = self.submit
        self.assertEqual(self.tick(), 0)
        self.assertEqual(self.rows()[-1]["reason"], "recent")
        self.assertEqual(self.tick(**ENABLED), 0)
        self.assertEqual(self.rows()[-1]["result"], "sent")

    def test_other_providers_and_unconfirmed(self):
        self.path.unlink()
        for provider in ("codex", "antigravity"):
            self.agent["agent"] = provider
            self.assertEqual(self.tick(**ENABLED), 0)
            self.assertEqual(self.rows()[-1]["reason"], "recent")
        self.agent["agent"] = "claude"
        with closing(k.ledger(self.state / "keeper.sqlite3")) as db, db:
            db.execute(
                "insert into attempts values(?,?,?,'unknown','req',null,null,null)",
                (SID, EPOCH, UPDATED),
            )
        self.cli = self.submit
        self.assertEqual(self.tick(**ENABLED, always=[SID]), 2)
        self.assertEqual(self.rows()[-1]["reason"], "receipt_unknown")
        self.assertIn(("agent", "wait", "req", "--timeout", "1"), self.calls)
        self.assertFalse(any(c[:2] == ("agent", "send") for c in self.calls))


class Command(PrefixFixture):
    def invoke(self, *args):
        output = io.StringIO()
        argv = [
            "keeper.py",
            "--orca-dir",
            str(self.root),
            "--state-dir",
            str(self.state),
            "--config",
            str(self.config),
            *map(str, args),
        ]
        mask = os.umask(0o077)
        try:
            with (
                patch.object(sys, "argv", argv),
                redirect_stdout(output),
                redirect_stderr(output),
                patch("time.time_ns", return_value=NOW * 1000000),
                patch.object(k, "orca", lambda *cmd, command: self.cli(*cmd)),
            ):
                try:
                    code = k.main()
                except SystemExit as exc:
                    code = exc.code
        finally:
            os.umask(mask)
        for secret in (UUID, str(self.root), "SECRET", "private-input"):
            self.assertNotIn(secret.lower(), output.getvalue().lower())
        return code

    def setUp(self):
        super().setUp()
        self.config = self.root / "config.json"
        self.config.write_text("{}")

    def test_independent_defaults_and_overrides(self):
        self.user.write_text('{"mcpServers":{"test":"private-input"}}')
        other = self.root / "private-input"
        missing = self.root / "absent"
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(self.rows()[-1]["reason"], "prefix_changed")
        self.assertEqual(self.invoke("--claude-json", missing), 0)
        self.assertEqual(self.rows()[-1]["reason"], "recent")
        self.assertEqual(self.invoke("--claude-dir", missing), 0)
        self.assertEqual(self.rows()[-1]["reason"], "prefix_unknown")
        self.claude.rename(other)
        self.assertEqual(self.invoke("--claude-dir", other), 0)
        self.assertEqual(self.rows()[-1]["reason"], "prefix_changed")
        self.assertEqual(
            self.invoke("--claude-dir", other, "--claude-json", missing), 0
        )
        self.assertEqual(self.rows()[-1]["reason"], "recent")
        for option in ("--claude-dir", "--claude-json"):
            self.assertEqual(self.invoke(option, "private-input"), 2)
        self.assertEqual(len(self.rows()), 5)

    def test_private_inputs_and_v1(self):
        self.config.write_text(json.dumps(ENABLED))
        self.write(
            self.mark, dict(type="message", sessionId=UUID, text="private-input")
        )
        user = self.root / "private-input"
        user.write_text('{"mcpServers":{"test":"SECRET"}}')
        inputs = (
            self.path,
            user,
            self.config,
            self.root / "agent-session-domain.db",
            self.root / "orchestration.db",
        )
        before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in inputs]
        self.assertEqual(self.invoke("--claude-json", user), 0)
        self.assertEqual(
            before, [(p.read_bytes(), p.stat().st_mtime_ns) for p in inputs]
        )
        self.assertEqual(self.rows()[-1]["reason"], "prefix_changed")
        self.assertEqual(
            set(self.observations()[-1]),
            set(
                "tick_ms at_ms hint in_window session_id epoch updated_ms state role provider a b c "
                "compacted mark_ms streak action reason control effective miss result warning safety".split()
            ),
        )
        with closing(sqlite3.connect(self.state / "keeper.sqlite3")) as db:
            self.assertEqual(db.execute("pragma user_version").fetchone(), (1,))
            for table, names, required, keys in (
                (
                    "decisions",
                    "at_ms session_id epoch updated_ms state age_min work_min action reason compact_allowed result",
                    0,
                    0,
                ),
                (
                    "attempts",
                    "session_id epoch updated_ms result request op delivery turn_id",
                    0,
                    3,
                ),
                ("sends", "session_id epoch message_id sent_ms kind", 1, 3),
            ):
                columns = db.execute(f"pragma table_info({table})").fetchall()
                self.assertEqual(
                    [(c[1], c[3], c[4], c[5]) for c in columns],
                    [
                        (name, required, None, i if i <= keys else 0)
                        for i, name in enumerate(names.split(), 1)
                    ],
                )
            output = (
                "\n".join(db.iterdump()) + (self.state / "stage1.jsonl").read_text()
            )
        for secret in (UUID, str(self.root), "SECRET", "private-input"):
            self.assertNotIn(secret.lower(), output.lower())
        self.assertEqual(self.rows("attempts"), [])
        self.assertEqual(self.rows("sends"), [])
