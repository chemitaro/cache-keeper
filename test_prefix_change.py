import json
import os
from pathlib import Path
import unittest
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
        for tail in (b"{", b"[]", b"\xff"):
            self.write(self.mark)
            with self.path.open("ab") as stream:
                stream.write(tail)
            self.assertEqual(self.start(), "prefix_unknown")

    def test_replacement_during_read(self):
        original = json.loads

        def replace(line):
            self.path.unlink()
            self.write(self.mark)
            return original(line)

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
