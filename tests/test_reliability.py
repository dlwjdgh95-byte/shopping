"""사이트나 텔레그램이 잠깐 실패해도 알림이 겹치거나 빠지지 않는지 확인(네트워크 없음)."""
import copy
import unittest
from unittest import mock

from pricewatch import __main__ as cli
from pricewatch import core, fetch, flea

CFG = {
    "rules": {"min_discount": 30}, "sizes": {"knit": ["L"]}, "types": {"Jumpers": "knit"},
    "shops": {"s": {"name": "샵", "url": "https://shop.example", "currency": "GBP"}},
    "watches": [{"shop": "s"}], "flea": [],
}
PRODUCT = {"title": "Beat", "handle": "beat", "vendor": "YMC", "product_type": "Jumpers",
           "options": [{"name": "Size"}],
           "variants": [{"option1": "L", "price": "50", "compare_at_price": "100", "available": True}]}
FLEA = [{"market": "paypay", "query": "YMC", "sizes": ["L"]}]


class ReliabilityTest(unittest.TestCase):
    def run_once(self, state, products, sent=True):
        """main()을 한 번 돌려 (보낸 메시지, 저장된 state)를 돌려준다."""
        saved = {}
        effect = products if isinstance(products, Exception) else None
        with mock.patch.object(core, "load_config", return_value=CFG), \
             mock.patch.object(core, "load_state", return_value=copy.deepcopy(state)), \
             mock.patch.object(core, "save_state", side_effect=saved.update) as save, \
             mock.patch.object(fetch, "shopify_products", return_value=products, side_effect=effect), \
             mock.patch.object(cli.notify, "telegram", return_value=sent) as tg, \
             mock.patch("builtins.print"):
            code = cli.main([])
        messages = tg.call_args[0][0] if tg.called else []
        return messages, saved if save.called else None, code

    def test_shop_failure_does_not_repeat_old_deal(self):
        _, state, _ = self.run_once({}, [PRODUCT])
        msgs, state, _ = self.run_once(state, fetch.Blocked("HTTP 503"))
        self.assertEqual(len(msgs), 1)  # 실패 사실만
        msgs, state, _ = self.run_once(state, [PRODUCT])
        self.assertFalse(any("Beat" in m for m in msgs))

    def test_failure_reported_once_until_recovered(self):
        down = fetch.Blocked("HTTP 503")
        first, state, _ = self.run_once({}, down)
        second, state, _ = self.run_once(state, down)
        self.assertEqual((len(first), len(second)), (1, 0))
        _, state, _ = self.run_once(state, [])
        again, _, _ = self.run_once(state, down)
        self.assertEqual(len(again), 1)

    def test_unsent_deal_is_not_recorded(self):
        msgs, state, code = self.run_once({}, [PRODUCT], sent=False)
        self.assertEqual(len(msgs), 1)
        self.assertIsNone(state)
        self.assertNotEqual(code, 0)

    def test_flea_failure_keeps_records(self):
        for error in (fetch.Blocked("HTTP 503"), KeyError("searchState")):
            state = {"flea:paypay:z1": {"price": 1, "size": "L"}}
            with mock.patch.object(flea, "search", side_effect=error):
                msgs, problems = flea.run({"flea": FLEA}, state)
            self.assertIn("flea:paypay:z1", state)
            self.assertEqual((len(msgs), len(problems)), (0, 1))


if __name__ == "__main__":
    unittest.main()
