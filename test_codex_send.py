import json
import sqlite3
from datetime import datetime, timezone
from unittest.mock import patch
import unittest

import keeper as k
from test_keeper import TickFixture, NOW, SID, EPOCH


class Window(TickFixture):
    def test_fixed_completion_window(self):
        self.agent.update(agent="codex", updatedAt=NOW - 1)
        for age, expected in [(1079999, False), (1080000, True), (1080001, True),
                              (1439999, True), (1440000, False), (1440001, False)]:
            self.db.execute("update journal_items set turn_completed_at=?", (NOW-age,))
            self.db.commit()
            self.tick(always=[SID], send=True, verified=["codex"], owner_log_ready=True)
            row = self.observations()[-1]
            self.assertEqual((row["window_clock"], row["window_ms"], row["window_in_range"],
                              row["effective"] == "wake", row["b"], row["c"]),
                             ("completed", NOW-age, expected, expected, 1/60000, age/60000))
        self.assertFalse(self.rows("attempts"))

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


THREAD = "00000000-0000-4000-8000-000000000001"
FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
          "output_tokens", "reasoning_output_tokens", "total_tokens")


class EvidenceFixture(TickFixture):
    def setUp(self):
        super().setUp()
        self.agent.update(agent="codex", updatedAt=NOW-1200000)
        self.db.execute("delete from journal_items")
        for name in ("provider_turn_id", "turn_item_id", "codex_thread_id", "codex_turn_id"):
            self.db.execute("alter table journal_items add column " + name)
        self.path = self.root / "sessions/2033/05/18" / f"rollout-2033-05-18T00-00-00-{THREAD}.jsonl"
        self.path.parent.mkdir(parents=True)
        self.total = [0]*6
        self.add_turn("p", NOW-1200000, [8000])

    def event(self, ms, kind, **fields):
        stamp = datetime.fromtimestamp(ms/1000, timezone.utc).isoformat(timespec="milliseconds")
        with self.path.open("a") as stream:
            print(json.dumps(dict(timestamp=stamp[:-6]+"Z", type="event_msg",
                                  payload=dict(type=kind, **fields)), separators=(",", ":")), file=stream)

    def user(self, name, ms):
        self.db.execute("""insert into journal_items values
            (?,?,?,'message','user',1,0,null,'{"body":{}}',?,null,null,null,null)""",
                        (SID, EPOCH, name, ms-1))

    def add_turn(self, name, ms, cached, size=10000):
        self.user(name, ms)
        self.db.execute("""insert into journal_items values
            (?,?,?,'turn',null,1,0,?,?,?, ?,null,null,null)""",
                        (SID, EPOCH, "t"+name, ms+100, json.dumps(dict(body=dict(userItemId=name))),
                         ms, name))
        self.db.execute("""insert into journal_items values
            (?,?,?,'message','assistant',1,0,null,'{}',?,null,?,?,?)""",
                        (SID, EPOCH, "a"+name, ms+1, "t"+name, THREAD, name))
        self.db.commit()
        self.event(ms, "task_started", turn_attribution=dict(turn_id=name))
        for index, c in enumerate(cached):
            last = [size, c, 800, 10, 5, size+10]
            self.total = [x+y for x, y in zip(self.total, last)]
            usage = dict(total_token_usage=dict(zip(FIELDS, self.total)),
                         last_token_usage=dict(zip(FIELDS, last)))
            self.event(ms+index+1, "token_count", info=usage)
            self.event(ms+index+1, "token_count", info=usage)
        self.event(ms+99, "task_complete", root_turn_id=name, turn_id=name)

    def attempt(self, result="sent"):
        self.db.execute("insert into journal_submission_attempts values (?,?,?,?,?,0)",
                        (SID, EPOCH, "op", "q", NOW))
        self.db.commit()
        return dict(session_id=SID, epoch=EPOCH, updated_ms=NOW-1200000, result=result,
                    op="op", delivery="admitted_submitted", cost_ms=NOW, cost_done_ms=NOW+200,
                    cost_anchor="tp", turn_id="tq" if result == "sent" else None)


class Evidence(EvidenceFixture):
    def test_multiple_requests_and_notification_replay(self):
        self.add_turn("q", NOW, [0, 9000])
        a = self.attempt()
        for result in ("sent", "race", "failed"):
            a.update(result=result, turn_id="tq" if result == "sent" else None)
            qs = k.codex_delivery(self.db, self.root, a, NOW+200)
            self.assertEqual([(q.i, q.c) for q in qs], [(10000, 0), (10000, 9000)])

    def test_invalid_or_changing_evidence(self):
        self.add_turn("q", NOW, [9000])
        a = self.attempt()
        original = self.path.read_bytes()
        for changed in (original[:-1], original+original, original.replace(b'20000', b'20001'),
                        original.replace(b'"root_turn_id":"q"', b'"root_turn_id":"x"'),
                        original.replace(b'"turn_attribution"', b'"other"')):
            self.path.write_bytes(changed)
            with self.assertRaises((ValueError, k.Incomplete)):
                k.codex_delivery(self.db, self.root, a, NOW+200)
        self.path.write_bytes(original)
        duplicate = self.path.with_name(self.path.name.replace("T00", "T01"))
        duplicate.symlink_to(self.path)
        with self.assertRaises(ValueError):
            k.codex_delivery(self.db, self.root, a, NOW+200)
        duplicate.unlink()
        self.db.execute("update journal_items set epoch='other' where item_id='aq'")
        with self.assertRaises((ValueError, k.Incomplete)):
            k.codex_delivery(self.db, self.root, a, NOW+200)

    def test_absence_needs_terminal_proof(self):
        self.user("q", NOW)
        a = self.attempt("failed")
        self.assertEqual(k.codex_delivery(self.db, self.root, a, NOW+200), ())
        self.db.execute("update journal_submission_attempts set queued=1")
        with self.assertRaises(k.Incomplete):
            k.codex_delivery(self.db, self.root, a, NOW+200)

    def test_append_during_read(self):
        self.add_turn("q", NOW, [9000])
        a = self.attempt()
        original = k.codex_events

        def append(stream, now):
            result = original(stream, now)
            self.event(now, "task_started", turn_attribution=dict(turn_id="other"))
            return result

        with patch.object(k, "codex_events", append), self.assertRaises(BlockingIOError):
            k.codex_delivery(self.db, self.root, a, NOW+200)


class Safety(EvidenceFixture):
    def setUp(self):
        super().setUp()
        self.state.mkdir(mode=0o700)
        self.log = k.ledger(self.state / "keeper.sqlite3")
        self.addCleanup(self.log.close)

    def reserve(self, a):
        with self.log:
            self.log.execute("""insert into attempts(session_id,epoch,updated_ms,result,op,
                delivery,cost_ms,cost_done_ms,cost_anchor,turn_id,provider) values
                (:session_id,:epoch,:updated_ms,:result,:op,:delivery,:cost_ms,:cost_done_ms,
                 :cost_anchor,:turn_id,'codex')""", a)
            k.reserve_codex(self.log, (SID, EPOCH, a["updated_ms"]))

    def test_first_miss_then_timeout_and_resume(self):
        self.add_turn("q", NOW, [0, 9000])
        a = self.attempt()
        self.reserve(a)
        k.resolve_codex(self.log, self.db, self.root, NOW+200)
        row = self.rows("codex_wakes")[0]
        self.assertEqual((row["state"], row["first_cached"], row["input_sum"], row["cached_sum"]),
                         ("miss", 0, 20000, 9000))
        self.reserve(dict(a, result="unknown", updated_ms=NOW, cost_ms=NOW+1000))
        k.resolve_codex(self.log, self.db, self.root, NOW+600999)
        self.assertEqual(k.codex_hold(self.log), "codex_pending")
        k.resolve_codex(self.log, self.db, self.root, NOW+601000)
        self.assertEqual(k.codex_hold(self.log), "codex_cache_streak")
        self.assertEqual(self.rows("codex_wakes")[1]["state"], "unknown")
        config = self.root / "config.json"
        for flag, number, expected in [({}, 2, 1), ({"codex_send": False}, 1, 1),
                                       ({"codex_send": False}, 2, 0), ({"codex_send": False}, 2, 1)]:
            config.write_text(json.dumps(flag))
            with patch("sys.argv", ["keeper.py", "--state-dir", str(self.state), "--config",
                                    str(config), "--resume-codex-cache", str(number)]), \
                    patch.object(k, "wall_ms", return_value=NOW+602000):
                self.assertEqual(k.main(), expected)
        self.assertIsNone(k.codex_hold(self.log))

    def test_late_hit_does_not_replace_timeout_and_new_hit_resets_streak(self):
        self.add_turn("q", NOW, [9000])
        a = self.attempt()
        self.reserve(dict(a, updated_ms=1, result="unknown", cost_ms=NOW-700000))
        k.resolve_codex(self.log, self.db, self.root, NOW)
        with self.log:
            self.log.execute("update attempts set result='sent' where updated_ms=1")
        self.reserve(a)
        k.resolve_codex(self.log, self.db, self.root, NOW+200)
        self.reserve(dict(a, updated_ms=2, result="unknown", cost_ms=NOW+1000))
        k.resolve_codex(self.log, self.db, self.root, NOW+601000)
        self.assertEqual([r["state"] for r in self.rows("codex_wakes")], ["unknown", "hit", "unknown"])
        self.assertIsNone(k.codex_hold(self.log))
