"""핫딜 판정 로직 테스트(네트워크 없음)."""
import unittest

from pricewatch import core
from pricewatch.notify import chunks

CFG = {
    "rules": {"min_discount": 30},
    "sizes": {"knit": ["L"], "shoes": ["UK 7"]},
    "types": {"Jumpers": "knit", "Shoes": "shoes"},
    "shops": {"s": {"name": "샵", "url": "https://shop.example", "currency": "GBP",
                    "sizes": {"shoes": ["7"]}}},
    "watches": [{"shop": "s"}],
}


def product(ptype="Jumpers", variants=None, vendor="YMC", title="Beat Jumper"):
    return {"title": title, "handle": "beat", "vendor": vendor, "product_type": ptype,
            "options": [{"name": "Size"}, {"name": "Colour"}],
            "variants": variants or []}


def var(size, price, compare=None, available=True):
    return {"option1": size, "option2": "Navy", "price": str(price),
            "compare_at_price": str(compare) if compare else None, "available": available}


class PricewatchTest(unittest.TestCase):
    def test_discount_in_my_size(self):
        d = core.evaluate(product(variants=[var("M", 100, 200), var("L", 120, 200)]), "s", {}, CFG)
        self.assertIsNotNone(d)
        self.assertEqual(d.sizes, ["L"])
        self.assertEqual(d.discount, 40)
        self.assertEqual(d.url, "https://shop.example/products/beat")

    def test_no_alert_when_my_size_sold_out(self):
        p = product(variants=[var("L", 100, 200, available=False), var("M", 100, 200)])
        self.assertIsNone(core.evaluate(p, "s", {}, CFG))

    def test_small_discount_ignored_unless_under_max_price(self):
        p = product(variants=[var("L", 180, 200)])
        self.assertIsNone(core.evaluate(p, "s", {}, CFG))
        self.assertIsNotNone(core.evaluate(p, "s", {"max_price": 190}, CFG))

    def test_shop_specific_shoe_size(self):
        p = product("Shoes", [var("7", 100, 200), var("9", 50, 200)])
        d = core.evaluate(p, "s", {}, CFG)
        self.assertEqual((d.sizes, d.price), (["7"], 100.0))

    def test_watch_filters(self):
        p = product(variants=[var("L", 100, 200)])
        self.assertIsNone(core.evaluate(p, "s", {"vendors": ["Kapital"]}, CFG))
        self.assertIsNone(core.evaluate(p, "s", {"keywords": ["cardigan"]}, CFG))
        self.assertIsNotNone(core.evaluate(p, "s", {"vendors": ["ymc"], "keywords": ["beat"]}, CFG))
        womens, unisex = dict(p, tags=["Womens"]), dict(p, tags=["Mens", "Womens"])
        self.assertIsNone(core.evaluate(womens, "s", {"tags": ["Mens"]}, CFG))
        self.assertIsNotNone(core.evaluate(unisex, "s", {"tags": ["Mens"]}, CFG))
        self.assertIsNone(core.evaluate(product("Hats", [var("L", 1, 200)]), "s", {}, CFG))

    def test_new_deals_dedupes_and_realerts_on_drop(self):
        d = core.evaluate(product(variants=[var("L", 100, 200)]), "s", {}, CFG)
        state = {}
        self.assertEqual(len(core.new_deals([d], state, "2026-12-01")), 1)
        self.assertEqual(core.new_deals([d], state, "2026-12-02"), [])
        cheaper = core.evaluate(product(variants=[var("L", 80, 200)]), "s", {}, CFG)
        self.assertEqual(len(core.new_deals([cheaper], state, "2026-12-03")), 1)
        self.assertEqual(state[d.key]["since"], "2026-12-01")
        core.new_deals([], state, "2026-12-04")  # 세일 종료 → 기록 삭제
        self.assertEqual(state, {})

    def test_config_file_is_valid(self):
        cfg = core.load_config()
        self.assertIn("knit", cfg["sizes"])
        self.assertEqual((cfg["watches"], cfg["flea"]), ([], []))  # 위시리스트만 감시하는 동안은 꺼 둔다

    def test_chunks(self):
        self.assertEqual(chunks(["a" * 10, "b" * 10], limit=15), [("a" * 10, 1), ("b" * 10, 1)])
        self.assertEqual(chunks(["a", "b"]), [("a\n\nb", 2)])


if __name__ == "__main__":
    unittest.main()


from pricewatch import flea  # noqa: E402

PAYPAY_SEARCH = ('<script id="__NEXT_DATA__" type="application/json">'
                 '{"props":{"initialState":{"searchState":{"search":{"result":{"items":['
                 '{"id":"z1","title":"YMC ニット L","price":5000,"itemStatus":"OPEN","brand":{"name":"YMC"}},'
                 '{"id":"z2","title":"YMC ニット","price":4000,"itemStatus":"SOLD"}]}}}}}}</script>')
PAYPAY_ITEM = ('<script id="__NEXT_DATA__" type="application/json">'
               '{"props":{"initialState":{"itemsState":{"item":{"description":"x",'
               '"specs":[{"name":"サイズ（S/M/L）","unit":"","specRefs":[{"id":1,"name":"L"}]}]}}}}}</script>')
RAKUMA_SEARCH = ('<div class="item-box"><a href="https://item.fril.jp/abc123" data-rat-item_name="YMC ニット">'
                 '<a class="brand-name">YMC</a><p class="item-box__item-price"><span data-content="JPY">¥</span>'
                 '<span data-content="6000">6,000</span></p></div>'
                 '<div class="item-box"><a href="https://item.fril.jp/def456" data-rat-item_name="YMC コート">'
                 '<div class="item-box__soldout_ribbon">SOLD OUT</div>'
                 '<p class="item-box__item-price"><span data-content="9000">9,000</span></p></div>')
RAKUMA_ITEM = ('<th><i class="icon-status item-status-size"></i> サイズ</th>\n'
               '   <td class="notranslate-otft">L</td>')


class FleaTest(unittest.TestCase):
    def test_parsers(self):
        ls = flea.parse_paypay_search(PAYPAY_SEARCH)
        self.assertEqual([(l.id, l.price, l.brand) for l in ls], [("z1", 5000, "YMC")])
        self.assertEqual(flea.parse_paypay_size(PAYPAY_ITEM), "L")
        rs = flea.parse_rakuma_search(RAKUMA_SEARCH)
        self.assertEqual([(l.id, l.title, l.price) for l in rs], [("abc123", "YMC ニット", 6000)])
        self.assertEqual(flea.parse_rakuma_size(RAKUMA_ITEM), "L")

    def test_brand_word_boundary(self):
        l = flea.Listing("rakuma", "1", "YMCA 手袋", "", 300, "u")
        self.assertFalse(flea.brand_ok(l, ["YMC"]))
        l.title = "YMC ロンドン ニット"
        self.assertTrue(flea.brand_ok(l, ["YMC"]))

    def test_sizes(self):
        self.assertEqual(flea.size_from_title("EG ジャケット グレー s コート"), "S")
        self.assertIsNone(flea.size_from_title("S M 兼用"))
        self.assertTrue(flea.size_ok("26.5cm", {"26.5"}))
        self.assertFalse(flea.size_ok("M", {"l"}))
        self.assertIsNone(flea.size_ok(None, {"l"}))

    def test_flea_state_survives_shop_pruning(self):
        state = {"flea:paypay:z1": {"price": 1, "size": "L"}}
        core.new_deals([], state, "2026-12-01")
        self.assertIn("flea:paypay:z1", state)
