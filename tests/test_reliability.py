"""사이트나 텔레그램이 잠깐 실패해도 알림이 겹치거나 빠지지 않는지 확인(네트워크 없음)."""
import copy
import http.client
import io
import json
import os
import unittest
import urllib.error
from unittest import mock

from pricewatch import __main__ as cli
from pricewatch import core, fetch, flea, notify

CFG = {
    "rules": {"min_discount": 30}, "sizes": {"knit": ["L"]}, "types": {"Jumpers": "knit"},
    "shops": {"s": {"name": "샵", "url": "https://shop.example", "currency": "GBP"}},
    "watches": [{"shop": "s"}], "flea": [],
}
DAY1, DAY2 = "2026-12-01", "2026-12-02"


def product(name="Beat", price=50):
    return {"title": name, "handle": name.lower(), "vendor": "YMC", "product_type": "Jumpers",
            "options": [{"name": "Size"}],
            "variants": [{"option1": "L", "price": str(price), "compare_at_price": "100", "available": True}]}


class ShopTest(unittest.TestCase):
    def run_once(self, state, products, sent=None):
        """main()을 한 번 돌려 (보내려 한 메시지, 저장된 state, 종료 코드)를 돌려준다. sent는 전송된 개수(기본 전부)."""
        saved = {}
        effect = products if isinstance(products, Exception) else None
        with mock.patch.object(core, "load_config", return_value=CFG), \
             mock.patch.object(core, "load_state", return_value=copy.deepcopy(state)), \
             mock.patch.object(core, "save_state", side_effect=saved.update), \
             mock.patch.object(fetch, "shopify_products", return_value=products, side_effect=effect), \
             mock.patch.object(notify, "telegram",
                               side_effect=lambda m: len(m) if sent is None else sent) as tg, \
             mock.patch("builtins.print"):
            code = cli.main([])
        return (tg.call_args[0][0] if tg.called else []), saved, code

    def test_shop_failure_does_not_repeat_old_deal(self):
        for error in (fetch.Blocked("HTTP 503"), http.client.IncompleteRead(b"")):
            _, state, _ = self.run_once({}, [product()])
            msgs, state, code = self.run_once(state, error)
            self.assertEqual((len(msgs), code), (1, 0))  # 실패 사실만
            msgs, state, _ = self.run_once(state, [product()])
            self.assertEqual(msgs, [])

    def test_failure_reported_once_until_recovered(self):
        down = fetch.Blocked("HTTP 503")
        first, state, _ = self.run_once({}, down)
        second, state, _ = self.run_once(state, down)
        self.assertEqual((len(first), len(second)), (1, 0))
        _, state, _ = self.run_once(state, [])
        again, _, _ = self.run_once(state, down)
        self.assertEqual(len(again), 1)

    def test_partly_sent_repeats_only_the_unsent(self):
        msgs, state, code = self.run_once({}, [product("Aa"), product("Bb")], sent=1)
        self.assertEqual((len(msgs), code), (2, 1))
        msgs, _, code = self.run_once(state, [product("Aa"), product("Bb")])
        self.assertEqual((len(msgs), code), (1, 0))
        self.assertIn("Bb", msgs[0])

    def test_price_back_to_alerted_level_is_quiet(self):
        _, state, _ = self.run_once({}, [product(price=50)])
        _, state, _ = self.run_once(state, [product(price=60)])
        self.assertEqual(self.run_once(state, [product(price=50)])[0], [])
        self.assertEqual(len(self.run_once(state, [product(price=45)])[0]), 1)

    def test_broken_product_does_not_stop_others(self):
        msgs, _, _ = self.run_once({}, [{"product_type": "Jumpers", "variants": 3}, product()])
        self.assertTrue(any("Beat" in m for m in msgs))
        self.assertTrue(any("상품 형식" in m for m in msgs))

    def test_broken_product_does_not_freeze_ended_sales(self):
        broken = {"handle": "x", "product_type": "Jumpers", "variants": 3}
        _, state, _ = self.run_once({}, [broken, product()])
        _, state, _ = self.run_once(state, [broken])  # Beat 세일 끝
        msgs, _, _ = self.run_once(state, [broken, product()])
        self.assertTrue(any("Beat" in m for m in msgs))

    def test_empty_catalogue_is_a_failure(self):
        with mock.patch.object(fetch, "allowed", return_value=True), \
             mock.patch.object(fetch, "_get", return_value=b'{"products": []}'), \
             self.assertRaises(fetch.Blocked):
            fetch.shopify_products("https://shop.example")

    def test_full_last_page_is_reported(self):
        msgs, _, _ = self.run_once({}, [product(f"P{i}", 99) for i in range(750)])
        self.assertTrue(any("max_pages" in m for m in msgs))


class FleaRunTest(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(fetch, "DELAY", 0), mock.patch("builtins.print")):
            p.start()
            self.addCleanup(p.stop)

    def run_once(self, state, listings, size="L", sizes=("L",), today=DAY1):
        def give(v):
            return dict(side_effect=v) if isinstance(v, Exception) else dict(return_value=v)
        cfg = {"flea": [{"market": "paypay", "query": "YMC", "sizes": list(sizes), "exclude": ["GU"]}]}
        with mock.patch.object(flea, "search", **give(listings)), \
             mock.patch.object(flea, "detail_size", **give(size)) as self.detail:
            return flea.run(cfg, state, today)

    def item(self, i=1, price=100, title="YMC"):
        return flea.Listing("paypay", f"z{i}", title, "", price, "u")

    def test_search_failure_keeps_records(self):
        for error in (fetch.Blocked("HTTP 503"), KeyError("searchState"), AttributeError("get")):
            state = {}
            self.run_once(state, [self.item()])
            items, problems = self.run_once(state, error, today="2027-02-01")
            self.assertEqual((len(state), len(items), len(problems)), (1, 0, 1))

    def test_item_page_failure_is_reported_and_limited(self):
        items, problems = self.run_once({}, [self.item(i) for i in range(50)], size=KeyError("x"))
        self.assertEqual(items, [])
        self.assertEqual(self.detail.call_count, flea.MAX_DETAIL_FAILS)
        self.assertTrue(problems)

    def test_unreadable_listings_do_not_block_others(self):
        state, bad = {}, [self.item(i) for i in range(3)]
        self.run_once(state, bad, size=KeyError("x"))
        self.assertEqual(len(self.run_once(state, bad + [self.item(9)])[0]), 1)
        self.assertEqual(len(self.run_once(state, bad, today=DAY2)[0]), 3)  # 다음 날 다시 읽는다

    def test_title_size(self):
        self.assertEqual([flea.size_from_title(t) for t in ("YMC MEN'S ニット", "YMC S/S シャツ", "YMC ニット L")],
                         [None, None, "L"])

    def test_short_absence_and_price_bounce_are_quiet(self):
        state = {}
        self.assertEqual(len(self.run_once(state, [self.item()])[0]), 1)
        self.run_once(state, [])
        self.run_once(state, [self.item(price=120)])
        self.assertEqual(self.run_once(state, [self.item()], today=DAY2)[0], [])
        self.assertEqual(len(self.run_once(state, [self.item(price=90)])[0]), 1)
        self.run_once(state, [], today="2027-01-01")
        self.assertEqual(state, {})

    def test_widened_size_alerts_known_listing(self):
        state = {}
        self.assertEqual(self.run_once(state, [self.item()], size="M")[0], [])
        self.assertEqual(len(self.run_once(state, [self.item()], sizes=("L", "M"))[0]), 1)

    def test_exclude_word_boundary(self):
        self.assertEqual(len(self.run_once({}, [self.item(title="Regular Collar")])[0]), 1)
        self.assertEqual(self.run_once({}, [self.item(title="GU コラボ")])[0], [])

    def test_rakuma_unreadable_page_is_a_failure(self):
        with self.assertRaises(fetch.Blocked):
            flea.parse_rakuma_search("<html>Just a moment...</html>")

    def test_size_in_description(self):
        def size(desc):
            m = flea.SIZE_IN_TEXT.search(desc)
            return m and m.group(1)
        self.assertEqual([size("サイズ：M"), size("【サイズ】\nL 着丈"), size("サイズ 26.5cm")], ["M", "L", "26.5cm"])
        self.assertEqual([size("サイズ：Medium"), size("サイズ\n1. 着丈 70"), size("サイズ：着丈70"),
                          size("サイズ：38(M)"), size("サイズ 70cm 着丈")], [None] * 5)


class TelegramTest(unittest.TestCase):
    def send(self, results):
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "SECRET", "TELEGRAM_CHAT_ID": "1"}), \
             mock.patch("urllib.request.urlopen", side_effect=results), \
             mock.patch("time.sleep"), mock.patch("builtins.print") as out:
            return notify.telegram(["a" * 3000, "b" * 3000]), str(out.call_args_list)

    def error(self, code, body=b"{}"):
        return urllib.error.HTTPError("https://x/botSECRET", code, "no", {}, io.BytesIO(body))

    def test_waits_and_retries_on_429(self):
        busy = self.error(429, json.dumps({"parameters": {"retry_after": 3}}).encode())
        self.assertEqual(self.send([io.BytesIO(), busy, io.BytesIO()])[0], 2)

    def test_counts_only_delivered_and_hides_token(self):
        sent, log = self.send([io.BytesIO(), self.error(400)])
        self.assertEqual(sent, 1)
        self.assertNotIn("SECRET", log)


if __name__ == "__main__":
    unittest.main()
