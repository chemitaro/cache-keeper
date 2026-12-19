import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

FOLDER = Path(__file__).resolve().parent
MINUTE = 60000
ORIGIN = 100 * MINUTE
HOLDS = ("prefix_changed", "prefix_unknown", "api_unknown", "api_expired", "daily_limit",
         "worker_unknown", "dispatch_unknown", "role_unknown", "role_changed",
         "recent_input", "input_unknown")


def block(path, opener, closer):
    text = (FOLDER / path).read_text(encoding="utf-8")
    start = text.index(opener) + len(opener)
    return text[start : text.index(closer, start)]


def section(text, heading):
    start = text.index(heading)
    end = text.find("\n## ", start + len(heading))
    return text[start : end if end >= 0 else len(text)]


SCRIPTS = {
    "weekly": ("python3 -IB - \"${1:-$HOME/.local/state/cache-keeper/stage1.jsonl}\" <<'PY'\n",
               "\nPY\n", ""),
    "compare": ("<<'EVAL'\n", "\nEVAL\n", "[共通] "),
}


def row(sid, minutes, origin=ORIGIN, updated_ms=None, **extra):
    """A done row seen `minutes` after `origin`, the completion by default."""
    at = origin + int(minutes * MINUTE)
    updated_ms = origin if updated_ms is None else updated_ms
    window_ms = extra.pop("window_ms", origin)
    record = dict(
        tick_ms=at, at_ms=at, session_id=sid, epoch="e", updated_ms=updated_ms,
        state="done", role="home", provider="claude", a=None,
        window_clock="completed", window_ms=window_ms, window_in_range=False,
        b=(at - updated_ms) / MINUTE, c=minutes, compacted=None, mark_ms=None, hint=None,
        streak=0, action="none", reason="early", control=None, effective="none",
        in_window=False, miss=False, result="observe", warning=None, safety="ok",
    )
    record.update(extra)
    return record


def old(record):
    return {k: v for k, v in record.items()
            if k not in ("window_clock", "window_ms", "window_in_range")}


# The update moves 14 minutes after the completion, so the update clock never
# leaves "before the window" while the completion clock passes through it.
CROSSING = [
    row("a", 50),
    row("a", 55, updated_ms=ORIGIN + 14 * MINUTE, reason="home", action="wake",
        effective="wake", window_in_range=True),
    row("a", 61, updated_ms=ORIGIN + 14 * MINUTE, reason="outside_window", action="miss"),
]
SKIPPED = [row("b", 50), row("b", 61, reason="outside_window", action="miss")]


class EvaluationScripts(unittest.TestCase):
    def run_script(self, name, rows, *, raw=()):
        opener, closer, _ = SCRIPTS[name]
        script = block("docs/evaluation.md", opener, closer)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "stage1.jsonl")
            lines = [json.dumps(r, allow_nan=False) for r in sorted(rows, key=lambda r: r["at_ms"])]
            path.write_text("".join(line + "\n" for line in [*lines, *raw]), encoding="utf-8")
            done = subprocess.run([sys.executable, "-IB", "-", str(path)], input=script,
                                  capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def expect(self, rows, misses, total=None, held=0, legacy=0, broken=0, **kwargs):
        for name, (_, _, prefix) in SCRIPTS.items():
            with self.subTest(script=name):
                out = self.run_script(name, rows, **kwargs)
                if total is None:
                    self.assertIn(prefix + "実効窓の見逃し 評価不能\n", out)
                else:
                    self.assertIn(f"{prefix}実効窓の見逃し / 通過 {misses} / {total}"
                                  f" 窓内の保留だけ {held}\n", out)
                self.assertIn(f"{prefix}実効窓の対象外 旧行 {legacy} 欠測・不正 {broken}\n", out)

    def test_completion_window_counts_spells_across_updates(self):
        self.expect(CROSSING + SKIPPED, 1, 2)

    def test_codex_window_and_hold(self):
        rows = [row("example", age, provider="codex", reason="codex_pending")
                for age in (17, 18, 24)]
        self.expect(rows, 0, 1, held=1)

    def test_delayed_codex_holds(self):
        for reason in ("codex_busy", "codex_late", "codex_cancelled", "codex_not_sent"):
            with self.subTest(reason=reason):
                rows = [row(sid, age, provider="codex", reason=reason)
                        for sid in ("held", "mixed", "missing") for age in (17, 18, 24)
                        if age != 18 or sid != "missing"]
                rows += [row("mixed", 20, provider="codex", reason="recent"), old(row("old", 55))]
                self.expect(rows, 1, 3, held=1, legacy=1)

    def test_only_old_rows_cannot_be_evaluated(self):
        rows = [old(r) for r in CROSSING + SKIPPED]
        self.expect(rows, None, legacy=5)

    def test_mixed_and_missing_rows_are_counted_apart(self):
        broken = [
            row("c", 50, window_ms=None),
            row("c", 61, window_ms="1"),
            row("c", 55, window_ms=True),
            row("c", 55, window_ms=ORIGIN + 999 * MINUTE),
            row("c", 55, window_clock="wall"),
            row("c", 55, epoch=None),
            row("c", 55, b=None),
        ]
        ignored = [row("d", 55, state="working"), row("d", 61, reason="bot_inactive")]
        legacy = [old(row("e", 50)), old(row("e", 61))]
        self.expect(CROSSING + SKIPPED + broken + ignored + legacy, 1, 2,
                    legacy=2, broken=7)

    def test_hold_inside_window_is_not_a_miss(self):
        held = [row("f", 50), row("f", 56, reason="api_unknown"), row("f", 62)]
        codex = [
            row("g", 52, provider="codex", window_clock="updated"),
            row("g", 57, provider="codex", window_clock="updated", reason="home"),
            row("g", 63, provider="codex", window_clock="updated"),
        ]
        self.expect(CROSSING + SKIPPED + held + codex, 1, 4, held=1)

    def test_same_session_and_clock_split_by_origin_and_provider(self):
        later = ORIGIN + 120 * MINUTE
        rows = CROSSING + [row("a", 50, origin=later), row("a", 61, origin=later)]
        rows += [row("a", 50, provider="codex", window_clock="updated"),
                 row("a", 61, provider="codex", window_clock="updated")]
        self.expect(rows, 2, 3)

    def test_holds_cover_every_hold_reason(self):
        for reason in HOLDS:
            with self.subTest(reason=reason):
                rows = [row("h", 50), row("h", 54, reason=reason, control="always"), row("h", 60)]
                self.expect(rows, 0, 1, held=1)
                self.assertIn(f"'{reason}': 1", self.run_script("weekly", rows))


class Readme(unittest.TestCase):
    text = (FOLDER / "README.md").read_text(encoding="utf-8")

    def test_reservation_holds(self):
        guide = (FOLDER / "docs/evaluation.md").read_text(encoding="utf-8")
        for text in (self.text, guide):
            for reason in HOLDS:
                self.assertIn(f"`{reason}`", text)
            for term in ("60,000", "下書き", "待ち行列", "--now"):
                self.assertIn(term, text)

    def test_daily_queries(self):
        sql = block("README.md", "sqlite3 -readonly keeper.sqlite3 <<'SQL'\n", "\nSQL\n")
        with sqlite3.connect(":memory:") as db:
            db.executescript("""
                create table attempts(session_id, quota_day);
                insert into attempts values('sample',1),('sample',1),('sample',2),('other',1);
                create table decisions(session_id, at_ms, reason);
                insert into decisions values('sample',3,'daily_limit'),('sample',4,'early'),
                                            ('other',5,'daily_limit');
            """)
            queries = [q for q in sql.split(";") if q.strip()]
            self.assertEqual([db.execute(q).fetchall() for q in queries],
                             [[(1, 2), (2, 1)], [(3, "daily_limit")]])

    def test_decision_order(self):
        rules = section(self.text, "## 動き")
        order = ["`time_unknown`", "`epoch_unknown`", "`bot_inactive`", "`not_done`",
                 "`early`", "`outside_window`", "`receipt_unknown`", "`always`",
                 "`unsafe_c`", "`prefix_changed`", "`api_unknown`", "`api_expired`"]
        positions = [rules.index(token) for token in order]
        self.assertEqual(positions, sorted(positions))
        for phrase in ("最新の完了ターン", "Codex は c の18分以上24分未満", "Antigravity は b"):
            self.assertIn(phrase, rules)

    def test_settings_name_the_clock(self):
        settings = section(self.text, "## 設定")
        for key in ("`start`", "`end`"):
            line = next(l for l in settings.splitlines() if l.startswith("| " + key))
            self.assertIn("Claude は完了", line)

    def test_records_and_ledger(self):
        records = section(self.text, "## 記録")
        for needle in ("`window_clock`", "`window_ms`", "`window_in_range`", "`window_attempts`",
                       "`completed`", "`updated`", "`in_window`", "`miss`"):
            self.assertIn(needle, records)
        guide = (FOLDER / "docs/evaluation.md").read_text(encoding="utf-8")
        for needle in ("`window_clock`", "`window_ms`", "`window_in_range`", "`api_unknown`",
                       "`api_expired`", "実効窓"):
            self.assertIn(needle, guide)

    def test_hold_reasons_and_limits(self):
        api = section(self.text, "### Claude の呼び出しの確認")
        for needle in ("`api-request`", "`assistant`", "`usage`", "`api_unknown`",
                       "`api_expired`", "60分", "従来の形"):
            self.assertIn(needle, api)
        self.assertIn("#### 従来の形の限界", api)

    def test_resume_cost(self):
        cost = section(self.text, "## 費用")
        for needle in ("再開", "定型文", "キャッシュ"):
            self.assertIn(needle, cost)

    def test_switch_and_rollback(self):
        switch = section(self.text, "## 完了時計の版への切替と戻し")
        for needle in ("`send`", "60分", "`window_attempts`", "未確定", "取り消せません",
                       "pending", "旧版"):
            self.assertIn(needle, switch)


if __name__ == "__main__":
    unittest.main()
