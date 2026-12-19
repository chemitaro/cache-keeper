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
from test_keeper import EPOCH, NOW, SID, UPDATED, TickFixture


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
        self.assertEqual(self.start(), (START, str(self.root)))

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

    def test_last_of_each_kind_in_file_order(self):
        later = dict(self.mark, timestamp="2023-11-14T22:13:23Z")
        other_reason = dict(
            later, attachment=dict(type="instructions", reason="refresh")
        )
        older_shape = dict(self.shape, timestamp=self.mark["timestamp"], cwd="bad")
        for rows, ns in (
            (
                [
                    dict(self.mark, timestamp=None),
                    dict(self.shape, timestamp="bad"),
                    self.mark,
                    older_shape,
                ],
                START,
            ),
            ([self.mark, later], 1_700_000_003_000_000_000),
            ([self.mark, other_reason, self.shape], 1_700_000_003_000_000_000),
            ([self.shape, self.mark], 1_700_000_002_000_000_000),
            ([later, self.shape, self.mark, older_shape], START),
            ([older_shape, self.mark, self.shape], 1_700_000_002_000_000_000),
        ):
            with self.subTest(rows=rows):
                self.write(
                    *rows,
                    dict(later, isSidechain=True, cwd="bad"),
                    dict(later, sessionId="other", cwd="bad"),
                    dict(self.shape, isSidechain=True, timestamp="bad"),
                    dict(self.shape, sessionId="other", timestamp="bad"),
                )
                self.assertEqual(self.start(), (ns, str(self.root)))

    def test_invalid_latest_launch_or_transcript(self):
        for row in (self.mark, self.shape):
            for stamp in (
                "1970-01-01T00:00:00Z",
                "bad",
                None,
                "2023-11-15T07:13:20",
                "2033-05-18T03:33:20Z",
                "2100-01-01T00:00:00Z",
            ):
                with self.subTest(kind=row["type"], stamp=stamp):
                    last = dict(row)
                    if stamp is None:
                        del last["timestamp"]
                    else:
                        last["timestamp"] = stamp
                    self.write(self.mark, self.shape, last)
                    self.assertEqual(self.start(), "prefix_unknown")
        for cwd in (None, "relative", str(self.project), str(self.root / "missing")):
            self.write(self.mark, dict(self.mark, cwd=cwd), self.shape)
            self.assertEqual(self.start(), "prefix_unknown")
        self.write(self.shape)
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
        for path in (
            self.claude / "settings.json",
            self.claude / "settings.local.json",
            self.work / ".claude/settings.json",
            self.work / ".claude/settings.local.json",
            self.work / ".mcp.json",
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}")
            self.boundary(path)

    def test_excluded_files(self):
        memory = self.root / "separate/MEMORY.md"
        self.mark["attachment"]["files"] = [dict(type="AutoMem", path=str(memory))]
        self.write(self.mark)
        for path in (
            self.claude / "skills/demo/SKILL.md",
            self.work / ".claude/skills/demo/SKILL.md",
            self.claude / "CLAUDE.md",
            self.work / "CLAUDE.md",
            self.work / ".claude/CLAUDE.md",
            self.work / "AGENTS.md",
            self.project / "memory/MEMORY.md",
            memory,
        ):
            with self.subTest(path=path):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
                os.utime(path, ns=(START, START + 1))
                self.assertIsNone(self.check())
                path.unlink()
                self.assertIsNone(self.check())
                path.symlink_to(self.root / "absent")
                self.assertIsNone(self.check())
                path.unlink()
        self.write(dict(self.mark, attachment=dict(type="instructions")))
        default = self.project / "memory/MEMORY.md"
        default.touch()
        self.assertIsNone(self.check())
        default.unlink()
        default.symlink_to(self.root / "absent")
        self.assertIsNone(self.check())
        for files in (None, [dict(type="AutoMem")], [dict(type="AutoMem", path=1)]):
            self.mark["attachment"]["files"] = files
            self.write(self.mark)
            self.assertIsNone(self.check())

    def test_settings_links_and_failures(self):
        target = self.root / "source"
        target.mkdir()
        parent = self.work / ".claude"
        parent.symlink_to(target)
        self.boundary(parent)
        parent.symlink_to(target)
        os.utime(parent, ns=(START, START), follow_symlinks=False)
        link = target / "settings.json"
        source = self.root / "file"
        source.write_text("{}")
        os.utime(source, ns=(START, START))
        link.symlink_to(source)
        self.boundary(link)
        link.symlink_to(source)
        os.utime(link, ns=(START, START), follow_symlinks=False)
        self.boundary(source)
        self.assertEqual(self.check(), "prefix_unknown")
        link.unlink()
        link.symlink_to(link)
        self.assertEqual(self.check(), "prefix_unknown")
        (self.claude / "settings.json").write_text("{}")
        self.assertEqual(self.check(), "prefix_changed")

    def test_shape_advances_time_but_last_instructions_select_directory(self):
        self.write(
            dict(self.mark, cwd=str(self.root)),
            self.mark,
            dict(self.shape, cwd=str(self.root)),
        )
        path = self.work / ".mcp.json"
        path.touch()
        os.utime(path, ns=(START, START + 1))
        self.assertIsNone(self.check())
        os.utime(path, ns=(START, 1_700_000_002_000_000_001))
        self.assertEqual(self.check(), "prefix_changed")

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

    def test_settings_parent_disappears_during_scan(self):
        parent = self.work / ".claude"
        parent.mkdir()
        original = Path.lstat

        def vanish(path):
            if path == parent / "settings.json":
                parent.rmdir()
            return original(path)

        with patch.object(Path, "lstat", vanish):
            self.assertEqual(self.check(), "prefix_unknown")

    def test_settings_unreadable_or_vanish_while_scanning(self):
        self.user.write_text("{}")
        for error in (PermissionError, FileNotFoundError):
            with patch("os.open", side_effect=error):
                start = k.PrefixStart(START, str(self.work))
                self.assertEqual(
                    k.prefix_changes(start, self.claude, self.user), "prefix_unknown"
                )


ENABLED = dict(send=True, owner_log_ready=True, verified=["claude"])


class Settings(PrefixFixture):
    def setUp(self):
        super().setUp()
        self.work = self.root / "work"
        self.work.mkdir()
        self.mark["cwd"] = str(self.work)
        self.agent["worktreeId"] = "example::" + str(self.work)
        self.cache = k.SettingsHistory()
        self.file = self.claude / "settings.json"
        self.write(self.mark, self.request, self.answer)

    def inspect_settings(self, epoch=EPOCH):
        return k.check_prefix((ITEM, UPDATED), self.agent["worktreeId"], NOW,
                              self.claude, self.user, self.cache, ("root", SID, epoch))[0]

    def save(self, data, ns=START):
        self.file.write_text(data)
        os.utime(self.file, ns=(ns, ns))

    def test_hook_edits_at_four_positions(self):
        for base in (self.claude, self.work / ".claude"):
            base.mkdir(exist_ok=True)
            for name in ("settings.json", "settings.local.json"):
                self.file = base / name
                with self.subTest(path=self.file.relative_to(self.root)):
                    self.cache.clear()
                    self.save('{}')
                    self.assertIsNone(self.inspect_settings())
                    command = {"type": "command", "command": "echo example", "async": True}
                    data = {"hooks": {"UserPromptSubmit": [{"hooks": [command]}]}}
                    self.save(json.dumps(data), START + 1)
                    self.assertIsNone(self.inspect_settings())
                    del command["async"]
                    self.save(json.dumps(data), START + 2)
                    self.assertIsNone(self.inspect_settings())
                    self.save('{}', START + 3)
                    self.assertIsNone(self.inspect_settings())
                    data = {"hooks": False, "spinnerTipsEnabled": True}
                    self.save(json.dumps(data), START + 4)
                    self.assertIsNone(self.inspect_settings())
                self.file.unlink()

    def test_hook_edits_preserve_permission_changes_at_four_positions(self):
        for base in (self.claude, self.work / ".claude"):
            base.mkdir(exist_ok=True)
            for name in ("settings.json", "settings.local.json"):
                self.file = base / name
                with self.subTest(path=self.file.relative_to(self.root)):
                    self.cache.clear()
                    self.save('{"permissions":{"deny":[]}}')
                    self.assertIsNone(self.inspect_settings())
                    self.save('{"permissions":{"deny":["Read"]},"hooks":{}}', START + 1)
                    self.assertEqual(self.inspect_settings(), "prefix_changed")
                    self.save('{"permissions":{"deny":["Read"]}}', START + 2)
                    self.assertEqual(self.inspect_settings(), "prefix_changed")
                self.file.unlink()

    def test_hook_edits_do_not_hide_other_differences(self):
        for extra in ({"x": {"hooks": {}}}, {"Hooks": {}}, {"spinnerTipsEnabled": 1}):
            with self.subTest(extra=extra):
                self.cache.clear()
                self.save('{"x":{}}' if "x" in extra else '{}')
                self.assertIsNone(self.inspect_settings())
                self.save(json.dumps(dict(extra, hooks={})), START + 1)
                self.assertEqual(self.inspect_settings(), "prefix_changed")

    def test_hooks_do_not_hide_another_file_change(self):
        other = self.claude / "settings.local.json"
        self.save('{}')
        other.write_text('{}')
        os.utime(other, ns=(START, START))
        self.assertIsNone(self.inspect_settings())
        self.save('{"hooks":{}}', START + 1)
        other.write_text('{"tools":[]}')
        os.utime(other, ns=(START + 1, START + 1))
        self.assertEqual(self.inspect_settings(), "prefix_changed")

    def test_hooks_still_require_valid_json(self):
        for value in ('{"a":1,"a":2}', 'NaN', 'Infinity'):
            with self.subTest(value=value):
                self.cache.clear()
                self.save('{}')
                self.assertIsNone(self.inspect_settings())
                self.save('{"hooks":' + value + '}', START + 1)
                self.assertEqual(self.inspect_settings(), "prefix_unknown")

    def test_hooks_only_first_seen(self):
        self.save('{"hooks":{}}', START + 1)
        self.assertEqual(self.inspect_settings(), "prefix_changed")

    def test_hooks_only_file_removed(self):
        self.save('{"hooks":{}}')
        self.assertIsNone(self.inspect_settings())
        self.file.unlink()
        self.assertEqual(self.inspect_settings(), "prefix_changed")

    def test_four_positions_and_sticky_changes(self):
        for base in (self.claude, self.work / ".claude"):
            base.mkdir(exist_ok=True)
            for name in ("settings.json", "settings.local.json"):
                self.file = base / name
                for data in ('{"permissions":{}}', '{"tools":[]}', '{"mcpServers":{}}',
                             '{"spinnerTipsEnabled":1}', '{"x":[2,1]}', '{"x":[true,2]}',
                             '{"x":[1.0,2]}', '{"x":[1.00000000000000001,2]}', '{}'):
                    with self.subTest(path=name, data=data):
                        self.cache.clear()
                        self.save('{"x":[1,2]}')
                        self.assertIsNone(self.inspect_settings())
                        self.save('{"spinnerTipsEnabled":true,"x":[1,2]}', START + 1)
                        self.assertIsNone(self.inspect_settings())
                        self.save(data, START + 1)
                        self.assertEqual(self.inspect_settings(), "prefix_changed")
                        self.save(data, START - 1)
                        self.assertEqual(self.inspect_settings(), "prefix_changed")
                self.file.unlink()
                self.assertEqual(self.inspect_settings(), "prefix_changed")
                self.save('{}')
                self.assertEqual(self.inspect_settings(), "prefix_changed")
                self.file.unlink()

    def test_invalid_or_replaced_does_not_erase_history(self):
        self.save('{}')
        self.assertIsNone(self.inspect_settings())
        for data in ('', '{', '[]', '{"x":{"a":1,"a":2}}', '{"x":NaN}', '{"x":Infinity}'):
            self.save(data)
            self.assertEqual(self.inspect_settings(), "prefix_unknown")
        self.save('{}', START + 2)
        original = json.load

        def replace(stream, **options):
            data = original(stream, **options)
            self.file.unlink()
            self.save('{"new":1}', START + 2)
            return data

        with patch("json.load", replace):
            self.assertEqual(self.inspect_settings(), "prefix_unknown")
        self.save('{}', START + 3)
        self.assertIsNone(self.inspect_settings())
        other = self.claude / "settings.local.json"
        other.write_text("bad")
        self.save('{"new":1}')
        self.assertEqual(self.inspect_settings(), "prefix_changed")
        other.unlink()
        self.assertEqual(self.inspect_settings(), "prefix_changed")

    def test_link_switch_and_parent_removal(self):
        target = self.root / "target"
        target.write_text("{}")
        os.utime(target, ns=(START, START))
        self.save("{}")
        self.assertIsNone(self.inspect_settings())
        self.file.unlink()
        self.file.symlink_to(target)
        os.utime(self.file, ns=(START, START), follow_symlinks=False)
        self.assertEqual(self.inspect_settings(), "prefix_changed")
        self.assertIsNone(self.inspect_settings("fresh"))
        self.file.unlink()
        self.save("{}")
        self.assertEqual(self.inspect_settings("fresh"), "prefix_changed")
        parent = self.work / ".claude"
        parent.mkdir()
        self.file = parent / "settings.json"
        self.save("{}")
        self.assertIsNone(self.inspect_settings("parent"))
        self.file.unlink()
        parent.rmdir()
        self.assertEqual(self.inspect_settings("parent"), "prefix_changed")

    def test_recent_epochs_and_eviction(self):
        self.save('{}')
        self.assertIsNone(self.inspect_settings())
        self.save('{}', START + 1)
        for epoch in range(255):
            self.assertEqual(self.inspect_settings(epoch), "prefix_changed")
        self.assertIsNone(self.inspect_settings())
        for epoch in range(255, 511):
            self.assertEqual(self.inspect_settings(epoch), "prefix_changed")
        self.assertEqual(self.inspect_settings(), "prefix_changed")


class Patrol(PrefixFixture):
    def held(self, reason="prefix_changed", control=None, checked_at=None):
        row = self.observations()[-1]
        for record in (row, self.rows()[-1]):
            self.assertEqual(
                (record["action"], record["reason"], record["result"]),
                ("none", reason, "observe"),
            )
        self.assertEqual(
            (row["control"], row["effective"], row["miss"]), (control, "none", False)
        )
        if checked_at is None:
            self.assertNotIn("send_ms", row)
            self.assertNotIn("send_c", row)
        else:
            self.assertEqual(row["send_ms"], checked_at)
            self.assertEqual(row["send_c"], (checked_at - UPDATED) / 60000)
        self.assertFalse(self.rows("window_attempts"))
        self.assertFalse(self.rows("attempts"))
        self.assertFalse(self.rows("sends"))
        self.assertFalse(any(call[:2] == ("agent", "send") for call in self.calls))

    def reread(self, read=90, write=9, tokens=1):
        return dict(self.answer, message={"usage": dict(
            cache_read_input_tokens=read, cache_creation_input_tokens=write,
            input_tokens=tokens)})

    def change_settings(self, ns=START + 1):
        path = self.claude / "settings.json"
        path.write_text('{"idleCompaction":true}')
        os.utime(path, ns=(ns, ns))
        return path

    def test_reread_threshold(self):
        self.change_settings()
        for read, write, tokens, action in (
            (90, 9, 1, "wake"), (89, 9, 1, "none"), (0, 0, 0, "none"),
            (1, 0, 0, "wake"), (90, -1, 1, "none"), (True, 0, 0, "none"),
            (90, False, 1, "none"), (90, 9, None, "none"), (90, 9, 1.0, "none"),
        ):
            self.write(self.mark, self.request, self.reread(read, write, tokens))
            self.assertEqual(self.tick(always=[SID]), 0)
            self.assertEqual(self.rows()[-1]["action"], action)
            if action == "none":
                self.held(control="always")
        self.write(self.mark, self.request, self.reread())
        self.tick(prefix_recheck=False)
        self.held()

    def test_latest_reread_only(self):
        self.change_settings()
        good = self.reread()
        newer = dict(self.request, timestamp=stamp(UPDATED - 500))
        weak = self.reread(89)
        cache = k.SettingsHistory()

        def patrol():
            self.assertEqual(k.tick(self.root, self.state, {}, self.cli, lambda: NOW,
                                    settings_history=cache), 0)

        self.write(self.mark, self.request, good)
        patrol()
        self.assertEqual(self.rows()[-1]["action"], "wake")
        with self.path.open("a") as stream:
            for row in (weak, newer, weak):
                print(json.dumps(row), file=stream)
        patrol()
        self.held()
        for rows in (
            (self.request, good, good), (self.request, weak, good),
            (self.request, good, newer), (self.request, good, self.request, good),
            (newer, weak, self.request, good), (self.request, dict(good, isSidechain=0)),
            (dict(self.request, isSidechain="false"), good),
            (self.request, dict(good, sessionId="other")),
            (self.request, dict(good, isSidechain=True)),
            (self.request, dict(good, timestamp=stamp(UPDATED + 1))),
            (self.request, dict(good, timestamp=stamp(UPDATED - 1001))),
            (self.request, self.answer),
        ):
            with self.subTest(rows=rows):
                self.write(self.mark, *rows)
                patrol()
                self.held()
        self.write(self.mark, self.request, weak, newer, good,
                   dict(weak, sessionId="other"), dict(weak, isSidechain=True))
        patrol()
        self.assertEqual(self.rows()[-1]["action"], "wake")

    def test_reread_rechecked_before_reservation(self):
        settings = self.change_settings()
        self.write(self.mark, self.request, self.reread())
        self.recheck(lambda: self.write(self.mark, self.request, self.reread(91)))
        self.held("prefix_unknown")
        self.recheck(lambda: self.write(self.mark, self.request, self.reread(89)))
        self.held()
        self.write(self.mark, self.request, self.reread())
        self.recheck(lambda: self.write(self.mark, self.shape, self.request, self.reread()))
        self.held("prefix_changed")
        self.write(self.mark, self.request, self.reread())

        def change():
            settings.write_text('{"tools":[]}')
            os.utime(settings, ns=(START, START + 2))

        self.recheck(change)
        self.held()

    def test_four_conversations(self):
        def ms(day, time):
            return k.timestamp_ns(f"2033-05-{day}T{time}Z") // 1_000_000

        for index, (day, time, first, read, write) in enumerate((
            (17, "20:02", 70000, 84000, 3200),
            (17, "14:05", 96000, 111000, 2400),
            (17, "20:24", 121000, 142000, 1800),
            (18, "03:20", 144000, 163000, 3000),
        )):
            mark = dict(self.mark, timestamp=stamp(ms(day, time)))
            earlier = []
            if index == 3:
                earlier = [dict(self.request, timestamp=stamp(ms(18, "08:46:00"))),
                           dict(self.reread(96000, 1000, 100), timestamp=stamp(ms(18, "08:46:10")))]
            series = [mark, *earlier]
            for time, hits, writes, expected in (
                ("08:55:00", 13383, first, "none"), ("08:55:30", read, write, "wake")
            ):
                request = ms(18, time)
                completed = request + 10000
                series.extend([dict(self.request, timestamp=stamp(request)),
                               dict(self.reread(hits, writes, 100), timestamp=stamp(completed))])
                self.write(*series)
                self.agent["updatedAt"] = completed
                with self.db:
                    self.db.execute("update journal_items set turn_completed_at=?", (completed,))
                for known in (False, True):
                    with self.subTest(index=index, known=known, time=time):
                        history = k.SettingsHistory()

                        def run(at):
                            code = k.tick(self.root, self.state, {}, self.cli, lambda: ms(18, at),
                                          settings_history=history)
                            self.assertEqual(code, 0)
                            return self.rows()[-1]["action"]

                        if known:
                            path = self.claude / "settings.json"
                            path.write_text('{"idleCompaction":false}')
                            os.utime(path, ns=(START, START))
                            self.assertEqual(run("09:50"), "wake")
                        self.change_settings(ms(18, "08:40:38") * 1_000_000)
                        self.assertEqual(run("09:50"), expected)
                        if expected == "none":
                            self.held()
                        history.clear()
                        with patch.object(self, "state", self.root / f"late-{index}-{writes}-{known}"):
                            self.assertEqual(run("10:20"), "cold")
                            self.assertEqual(self.rows()[-1]["reason"], "outside_window")
                            self.assertFalse(self.rows("attempts"))

    def test_reread_time_and_other_holds(self):
        self.write(self.mark, self.request, self.reread())
        ns = (UPDATED - 1000) * 1_000_000
        for offset, action in ((1, "none"), (0, "none"), (-1, "wake")):
            self.change_settings(ns + offset)
            self.tick()
            self.assertEqual(self.rows()[-1]["action"], action)
        self.change_settings()
        boundary = NOW - 60 * 60000
        self.write(self.mark, dict(self.request, timestamp=stamp(boundary)), self.reread())
        self.tick()
        self.held()
        self.write(self.mark, dict(self.request, timestamp=stamp(boundary + 1)), self.reread())
        self.tick()
        self.assertEqual(self.rows()[-1]["action"], "wake")
        other = self.claude / "settings.local.json"
        other.write_text("bad")
        mcp = self.root / ".mcp.json"
        mcp.write_text("{}")
        self.tick(**ENABLED)
        self.held()
        mcp.unlink()
        self.tick(**ENABLED)
        self.held("prefix_unknown")
        other.unlink()
        self.user.write_text('{"mcpServers":{"demo":{}}}')
        self.tick(**ENABLED)
        self.held()

    def test_reread_send_and_duplicate(self):
        self.change_settings()
        self.write(self.mark, self.request, self.reread())
        self.cli = self.submit
        self.assertEqual(self.tick(**ENABLED), 0)
        self.assertEqual(self.rows()[-1]["result"], "sent")
        with self.db:
            self.db.execute("update journal_items set hidden=1 where item_id='ping'")
        self.assertEqual(self.tick(**ENABLED), 0)
        self.assertEqual(self.rows()[-1]["result"], "duplicate")
        for table in ("attempts", "window_attempts", "sends"):
            self.assertEqual(len(self.rows(table)), 1)

    def test_late_reread_hold_preserves_budget(self):
        self.change_settings()
        self.write(self.mark, self.request, self.reread())
        self.check_budget(lambda: self.write(self.mark, self.request, self.reread(91)),
                          "prefix_unknown")

    def test_redraw_after_settings_before_skill_update(self):
        initial = dict(
            self.mark, attachment=dict(type="instructions", reason="session_start")
        )
        settings = self.claude / "settings.json"
        settings.write_text("{}")
        os.utime(settings, ns=(START, START + 1))
        self.write(
            initial, dict(self.mark, timestamp="2023-11-14T22:13:21Z"), self.shape,
            self.request, self.answer
        )
        skill = self.claude / "skills/demo/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.touch()
        os.utime(skill, ns=(START, START + 3_000_000_000))
        self.cli = self.submit
        for options, result, count in (({}, "observe", 0), (ENABLED, "sent", 1)):
            self.assertEqual(self.tick(**options), 0)
            for record in (self.observations()[-1], self.rows()[-1]):
                self.assertEqual(
                    (record["action"], record["reason"], record["result"]),
                    ("wake", "recent", result),
                )
            self.assertEqual(len(self.rows("attempts")), count)
            self.assertEqual(len(self.rows("sends")), count)
            self.assertEqual(sum(c[:2] == ("agent", "send") for c in self.calls), count)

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
                             ("updated", self.agent["updatedAt"], "wake"))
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

    def test_legacy_update_can_expire_independently(self):
        self.identify("old")
        self.agent["updatedAt"] = NOW - 59 * 60000 + 1
        self.recheck(lambda: setattr(self, "now", NOW + 1))
        self.held("api_unknown", checked_at=NOW + 1)
        self.tick(**ENABLED)
        self.held("api_unknown")

    def test_latest_api_evidence(self):
        pair = (self.request, self.answer)
        for rows in (
            (), (self.answer,), (self.request,), (*pair, self.request),
            (dict(self.request, sessionId="other"), self.answer),
            (self.request, dict(self.answer, isSidechain=True)),
            (*pair, dict(self.request, timestamp="bad"), self.answer),
            (*pair, dict(self.answer, timestamp=None)),
            (*pair, dict(self.answer, timestamp=stamp(UPDATED + 1))),
            (*pair, dict(self.answer, timestamp=stamp(UPDATED - 2000))),
            (*pair, dict(self.answer, message={"usage": {}})),
            (*pair, dict(self.answer, message={"usage": [1]})),
            (*pair, dict(self.answer, message=None)),
            (dict(self.request, timestamp=stamp(0)), self.answer),
        ):
            with self.subTest(rows=rows):
                self.write(self.mark, self.shape, *rows)
                self.assertEqual(self.tick(always=[SID]), 0)
                self.held("api_unknown", "always")
        self.write(self.mark, dict(self.request, timestamp="bad"), *pair,
                   dict(self.request, isSidechain=True), dict(self.answer, sessionId="other"))
        self.tick()
        self.assertEqual(self.rows()[-1]["action"], "wake")

    def test_api_age_and_recheck(self):
        boundary = NOW - 60 * 60000
        expired = dict(self.request, timestamp=stamp(boundary))
        self.write(self.mark, expired, self.answer)
        self.tick()
        self.held("api_expired")
        fresh = dict(self.request, timestamp=stamp(boundary + 1))
        for rows, reason in (
            ((self.request, self.answer), "api_unknown"),
            ((fresh, dict(self.answer, timestamp=stamp(UPDATED - 1))), "api_unknown"),
            ((fresh,), "api_unknown"),
            ((expired, self.answer), "api_expired"),
        ):
            self.write(self.mark, fresh, self.answer)
            self.recheck(lambda: self.write(self.mark, *rows))
            self.held(reason, checked_at=NOW)
        self.write(self.mark, fresh, self.answer)
        self.recheck(lambda: setattr(self, "now", NOW + 1))
        self.held("api_expired", checked_at=NOW + 1)

    def test_size_and_modes(self):
        self.write(self.mark, self.shape)
        settings = self.claude / "settings.json"
        settings.write_text("{}")
        os.utime(settings, ns=(START, 1_700_000_002_000_000_001))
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

    def test_hooks_when_recheck_disabled(self):
        path = self.claude / "settings.json"
        path.write_text('{}')
        os.utime(path, ns=(START, START))
        self.assertEqual(self.tick(prefix_recheck=False), 0)
        self.assertEqual(self.rows()[-1]["action"], "wake")
        path.write_text('{"hooks":{}}')
        os.utime(path, ns=(START + 1, START + 1))
        self.assertEqual(self.tick(prefix_recheck=False), 0)
        self.held()

    def test_hooks_before_reservation(self):
        path = self.claude / "settings.json"
        for permissions in (True, False):
            with self.subTest(permissions=permissions), patch.object(
                self, "state", self.root / f"late-hooks-{permissions}"
            ):
                path.write_text('{}')
                os.utime(path, ns=(START, START))

                def update():
                    data = {"hooks": {}}
                    if permissions:
                        data["permissions"] = {"deny": ["Read"]}
                    path.write_text(json.dumps(data))
                    os.utime(path, ns=(START + 1, START + 1))

                self.recheck(update, allow_send=True)
                self.assertEqual(self.calls.count(("agent", "list")), 2)
                if permissions:
                    self.held()
                else:
                    for row in (self.observations()[-1], self.rows()[-1]):
                        self.assertEqual((row["action"], row["result"]), ("wake", "sent"))
                    self.assertEqual(sum(c[:2] == ("agent", "send") for c in self.calls), 1)
                    for table in ("attempts", "window_attempts", "sends"):
                        self.assertEqual(len(self.rows(table)), 1)

    def test_late_change_and_missing(self):
        settings = self.claude / "settings.json"
        self.write(self.mark, self.shape, self.request, self.answer)
        settings.write_text("{}")
        os.utime(settings, ns=(START, START + 1))

        def update():
            settings.write_text('{"tools":[]}')
            os.utime(settings, ns=(START, 1_700_000_002_000_000_001))

        self.recheck(update)
        self.assertEqual(self.calls.count(("agent", "list")), 2)
        self.held()
        settings.unlink()
        self.recheck(self.path.unlink)
        self.held("prefix_unknown")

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

    def test_controls_roles_and_safety(self):
        self.agent["updatedAt"] += 14 * 60000
        (self.claude / "settings.json").write_text("{}")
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
        self.assertEqual(self.rows()[-1]["reason"], "outside_window")
        self.assertFalse(self.rows("attempts"))

    def test_window_expires_during_second_read(self):
        self.agent["updatedAt"] += 14 * 60000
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

    def test_late_hold_preserves_budget(self):
        self.check_budget(lambda: (self.claude / "settings.json").write_text("{}"), "prefix_changed")

    def test_late_api_hold_preserves_budget(self):
        self.check_budget(lambda: self.write(self.mark, self.request), "api_unknown")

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

    def test_legacy_requires_update_in_range(self):
        for minutes, expected in ((53, None), (55, None), (59, "api_unknown"),
                                  (41, "api_unknown")):
            self.assertEqual(k.api_hold(None, UPDATED, NOW, NOW - minutes * 60000, {}),
                             expected)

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
            self.assertEqual(self.rows()[-1]["reason"],
                             "outside_window" if provider == "codex" else "recent")
            self.assertFalse(self.rows("attempts"))
        self.agent["agent"] = "claude"
        with closing(k.ledger(self.state / "keeper.sqlite3")) as db, db:
            db.execute(
                "insert into attempts(session_id,epoch,updated_ms,result,request) values(?,?,?,'unknown','req')",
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
                patch.object(k.Cli, "__call__", lambda _, *cmd: self.cli(*cmd)),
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

    def test_daemon_resaves_and_switch(self):
        args = k.argparse.Namespace(config=self.config, orca_dir=self.root, orca_cli="fake",
                                    claude_dir=None, claude_json=None)
        events = k.ScheduleLog(args, self.state, lambda: NOW)
        settings = self.claude / "settings.json"
        settings.write_text('{"x":1,"y":[true,2]}')
        os.utime(settings, ns=(START, START))
        self.state.mkdir(mode=0o700)
        with patch.object(k.Cli, "__call__", lambda _, *cmd: self.cli(*cmd)):
            events.run(NOW, NOW)
            self.assertEqual(self.rows()[-1]["action"], "wake")
            settings.write_text('{"y": [true,2], "spinnerTipsEnabled":false, "x":1}')
            events.run(NOW, NOW)
            self.assertEqual(self.rows()[-1]["action"], "wake")
            self.assertEqual(self.invoke(), 0)
            self.assertEqual(self.rows()[-1]["reason"], "prefix_changed")
            self.config.write_text('{"prefix_recheck":false}')
            events.run(NOW, NOW)
            self.config.write_text("{}")
            events.run(NOW, NOW)
            self.assertEqual([r["reason"] for r in self.rows()[-2:]], ["prefix_changed"] * 2)
            self.assertEqual(len(self.rows()), 5)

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

    def test_prefix_recheck_config_and_private_outputs(self):
        example = k.load_config(Path(k.__file__).with_name("config.example.json"))
        self.assertIs(example.get("prefix_recheck"), True)
        self.assertIs(example["send"], False)
        for invalid in (0, 1, "true", None):
            self.config.write_text(json.dumps({"prefix_recheck": invalid}))
            self.assertEqual(self.invoke(), 64)
        settings = self.claude / "settings.json"
        settings.write_text('{"env":{"sample":"private-input"}}')
        os.utime(settings, ns=(START, START + 1))
        self.answer["message"]["usage"].update(cache_read_input_tokens=90,
                                                cache_creation_input_tokens=9)
        self.write(self.mark, self.request, self.answer)
        for config, reason in (({}, "recent"), ({"prefix_recheck": False}, "prefix_changed")):
            self.config.write_text(json.dumps(config))
            self.assertEqual(self.invoke(), 0)
            self.assertEqual(self.rows()[-1]["reason"], reason)
        self.assertEqual({p.name for p in self.state.iterdir()},
                         {"keeper.sqlite3", "tick.lock", "codex.lock", "stage1.jsonl"})
        with closing(sqlite3.connect(self.state / "keeper.sqlite3")) as db:
            dump = str(list(db.iterdump())) + (self.state / "stage1.jsonl").read_text()
        for secret in (UUID, str(self.root), "private-input", "cache_read_input_tokens"):
            self.assertNotIn(secret.lower(), dump.lower())

    def test_private_inputs_and_v1(self):
        self.config.write_text(json.dumps(ENABLED))
        self.write(
            self.mark,
            dict(self.shape, shape={"tools": "private-input"}),
            dict(type="message", sessionId=UUID, text="private-input"),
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
                "window_clock window_ms window_in_range "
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
                    "session_id epoch updated_ms result request op delivery turn_id quota_day cost_ms cost_anchor cost_done_ms",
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
                    ] + ([("provider", 1, "'claude'", 0)] if table == "attempts" else []),
                )
            output = (
                "\n".join(db.iterdump()) + (self.state / "stage1.jsonl").read_text()
            )
        for secret in (UUID, str(self.root), "SECRET", "private-input"):
            self.assertNotIn(secret.lower(), output.lower())
        self.assertEqual(self.rows("attempts"), [])
        self.assertEqual(self.rows("sends"), [])
