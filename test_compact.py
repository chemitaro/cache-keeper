import json
from itertools import product
import unittest

import keeper as k
import test_keeper as fixture


def request(plain=0, short=0, long=0, read=0, output=0, model="claude-opus-5-5"):
    return dict(model=model, usage=dict(
        input_tokens=plain, cache_creation_input_tokens=short + long,
        cache_creation=dict(ephemeral_5m_input_tokens=short, ephemeral_1h_input_tokens=long),
        cache_read_input_tokens=read, output_tokens=output))


class Costs(unittest.TestCase):
    def test_strict_savings(self):
        for tokens, reason in [(7, None), (6, "not_cheaper"), (5, "not_cheaper")]:
            self.assertEqual(k.compact_costs([request(output=1)], [request(read=20)],
                                            [request(plain=tokens)]),
                             (2000, 400, tokens * 400, reason))
        mixed = [request(1, 2, 3, 4, 5), request(output=2, model="claude-sonnet-5-5")]
        self.assertEqual(k.compact_costs(mixed, [request()], [request()]),
                         (15880, 0, 0, "not_cheaper"))

    def test_invalid_group_discards_all_prices(self):
        mismatch = request(short=1)
        mismatch["usage"]["cache_creation_input_tokens"] = 0
        for bad in (None, [], {}, [None], [{}], [request(model="other")],
                    [request(model=[])], [request(output=-1)], [request(read=True)],
                    [request(), mismatch], [dict(model="bad", usage=[])]):
            for index in range(3):
                groups = [[request(1)], [request(2)], [request(4)]]
                groups[index] = bad
                self.assertEqual(k.compact_costs(*groups), (None, None, None, "cost_unknown"))


HOLDS = ("prefix_changed prefix_unknown api_expired api_unknown daily_limit cost_over "
         "cost_unknown_streak cost_clock role_changed role_unknown worker_unknown "
         "dispatch_unknown recent_input input_unknown work_unknown").split()


class Triggers(unittest.TestCase):
    def test_final_record(self):
        def trigger(action, reason="", effective="none", result="observe"):
            return k.compact_trigger(dict(action=action, reason=reason,
                                          effective=effective, result=result))

        self.assertEqual(trigger("miss", effective="wake", result="expired"), "miss")
        for reason in HOLDS:
            self.assertEqual(trigger("none", reason), reason)
            self.assertIsNone(trigger("none", reason, result="unknown"))
        for result in ("limit", "expired", "unsafe_c"):
            self.assertEqual(trigger("wake", effective="wake", result=result), result)
            self.assertIsNone(trigger("wake", result=result))
        self.assertEqual(trigger("sleep", "idle", "sleep"), "idle")
        self.assertIsNone(trigger("sleep", "idle", "none"))
        for result in ("observe", "sent", "pending", "unknown", "unmatched", "race",
                       "failed", "changed", "duplicate"):
            self.assertIsNone(trigger("wake", effective="wake", result=result))
        for action, reason in [("cold", "outside_window"), ("none", "early"),
                               ("none", "receipt_unknown"), ("sleep", "finished")]:
            self.assertIsNone(trigger(action, reason))


class InputAge(fixture.TickFixture):
    def put(self, source, observed, sid=fixture.SID, epoch=fixture.EPOCH):
        payload = dict(body=dict(typedBy=source), observedAt=observed)
        self.db.execute("insert into journal_items values (?,?,'x','message','user',0,1,null,?,0)",
                        (sid, epoch, json.dumps(payload)))

    def age(self, epoch=fixture.EPOCH):
        return k.compact_input_age(self.db, fixture.SID, epoch, self.now)

    def test_latest_human(self):
        self.put(None, self.now)
        self.put({"by": "agent"}, self.now)
        self.put({"by": "device"}, self.now, sid="other")
        self.put({"by": "host"}, self.now, epoch="old")
        self.assertIsNone(self.age())
        for source, age in product(("host", "device"), (899999, 900000, 900001)):
            self.put({"by": source}, self.now - age)
            self.put({"by": "host"}, self.now - 999999)
            self.assertEqual(self.age(), age)
            self.db.rollback()

    def test_any_invalid_is_unknown(self):
        self.put({"by": "host"}, self.now - 900000)
        self.db.commit()
        for value in (None, True, "1", 0, -1, self.now + 1, float("inf")):
            self.put({"by": "device"}, value)
            self.assertIsNone(self.age())
            self.db.rollback()
        for source in ({}, {"by": " "}, False):
            self.put(source, self.now)
            self.assertIsNone(self.age())
            self.db.rollback()
        self.db.execute("update journal_items set payload_json='{' where kind='message'")
        self.assertIsNone(self.age())
        self.db.close()
        self.assertIsNone(self.age())
        self.assertIsNone(self.age(None))


class Evaluation(unittest.TestCase):
    def evaluate(self, trigger="miss", epoch="known", problem=None, control=None,
                 age_ms=900000, typing=False, queued=False, lower=7, **changes):
        fields = dict(state="done", age=59, completed=61, compacted=False,
                      role="chat", work=0)
        chat = k.Chat("x", **(fields | changes))
        return k.compact_evaluation(trigger, chat, epoch, problem, control, {"idle": 30},
                                    age_ms, typing, queued, [request(output=1)],
                                    [request(read=20)], [request(lower)] if lower else None)

    def test_reasons_and_candidate(self):
        self.assertEqual(self.evaluate(), dict(
            trigger="miss", input_age_ms=900000, typing=False, queued=False,
            compact_cost=2000, next_upper=400, plain_lower=2800, reasons=[], candidate=True))
        for typing, queued in product((None, True, False), repeat=2):
            reasons = []
            if typing is not False:
                reasons.append("typing" if typing else "typing_unknown")
            if queued is not False:
                reasons.append("queued" if queued else "queue_unknown")
            result = self.evaluate(typing=typing, queued=queued)
            self.assertEqual(result["reasons"], reasons)
            self.assertEqual(result["candidate"], not reasons)
        self.assertEqual(self.evaluate(age_ms=899999)["reasons"], ["input_recent"])
        self.assertTrue(self.evaluate(age_ms=900001)["candidate"])
        self.assertEqual(self.evaluate(lower=6)["reasons"], ["not_cheaper"])
        self.assertEqual(self.evaluate(age_ms=None, typing=None, queued=True, lower=None,
                                       paused=True)["reasons"],
                         ["ineligible", "input_unknown", "typing_unknown", "queued", "cost_unknown"])

    def test_eligibility(self):
        for role in ("chat", "bot", "former", "open"):
            self.assertTrue(self.evaluate(role=role, work=29.99)["candidate"])
            self.assertFalse(self.evaluate(role=role, work=30)["candidate"])
        for fields in (dict(home=True), dict(parent=True), dict(home=True, parent=True)):
            self.assertTrue(self.evaluate(**fields, finished=True, work=None)["candidate"])
        for fields in (dict(finished=True), dict(work=None), dict(work=-1), dict(role="unknown"),
                       dict(epoch=None), dict(age=None), dict(age=-1), dict(completed=None),
                       dict(completed=-1), dict(exclude=True), dict(pulse=True), dict(paused=True),
                       dict(state="working"), dict(state="unknown"), dict(compacted=True),
                       dict(compacted=None), dict(problem="worker_unknown"), dict(work=30)):
            with self.subTest(fields=fields):
                self.assertEqual(self.evaluate(always=True, control="always", **fields)["reasons"],
                                 ["ineligible"])
        for trigger in HOLDS + ["unsafe_c", "limit", "expired"]:
            allowed = trigger in ("prefix_changed", "prefix_unknown", "api_expired", "api_unknown",
                                  "daily_limit", "cost_over", "cost_unknown_streak", "limit", "expired")
            self.assertEqual(self.evaluate(trigger, home=True)["candidate"], allowed, trigger)
