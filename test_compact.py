import unittest

import keeper as k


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
