import io
import json
import urllib.error

import pytest

from pricedb import __main__ as cli
from pricedb import data, fetch, korea, lowest, picks, store, woo
from pricedb.fetch import Catalog, Product, Variant

HOST = "shop.test"


def catalog(prices, **kw):
    """{variant_id: (가격, 정가, 재고)}"""
    products = {i: Product(i, "브랜드", f"옷{i}", f"h{i}", "니트", [Variant(i, i, "L", "", *v)])
                for i, v in prices.items()}
    return Catalog(HOST, "GBP", products, **kw)


@pytest.fixture
def db():
    return store.connect(":memory:")


def events(db, vid):
    return db.execute("SELECT day, price, compare_at, available, listed FROM events WHERE variant_id=? ORDER BY day",
                      (vid,)).fetchall()


def test_only_changes_are_recorded(db):
    a = {1: (10000, None, True), 2: (5000, None, True)}
    assert store.save(db, "2026-01-01", "몰", catalog(a)).changes == 2
    assert store.save(db, "2026-01-02", "몰", catalog(a)).changes == 0
    r = store.save(db, "2026-01-03", "몰", catalog({1: (7000, 10000, True), 2: (5000, None, False)}))
    assert (r.changes, r.in_stock, r.on_sale, r.median_discount) == (2, 1, 1, 30)
    assert events(db, 1) == [("2026-01-01", 10000, None, 1, 1), ("2026-01-03", 7000, 10000, 1, 1)]


def test_same_day_rerun_keeps_one_row(db):
    store.save(db, "2026-01-01", "몰", catalog({1: (100, None, True)}))
    store.save(db, "2026-01-01", "몰", catalog({1: (90, None, True)}))
    assert events(db, 1) == [("2026-01-01", 90, None, 1, 1)]


def test_gone_after_two_misses_and_back(db):
    full = {i: (100, None, True) for i in range(1, 11)}
    less = {i: v for i, v in full.items() if i != 1}
    store.save(db, "2026-01-01", "몰", catalog(full))
    assert store.save(db, "2026-01-02", "몰", catalog(less)).changes == 0
    assert store.save(db, "2026-01-03", "몰", catalog(less)).changes == 1
    assert store.save(db, "2026-01-04", "몰", catalog(less)).changes == 0
    store.save(db, "2026-01-05", "몰", catalog(full))
    assert [(e[0], e[4]) for e in events(db, 1)] == [("2026-01-01", 1), ("2026-01-03", 0), ("2026-01-05", 1)]


def test_one_miss_is_forgotten_when_seen_again(db):
    full = {i: (100, None, True) for i in range(1, 11)}
    less = {i: v for i, v in full.items() if i != 1}
    for day, c in enumerate([full, less, full, less], 1):
        store.save(db, f"2026-01-0{day}", "몰", catalog(c))
    assert len(events(db, 1)) == 1


@pytest.mark.parametrize("bad, status", [
    (Catalog(HOST, error="HTTP 403", complete=False), "failed"),
    (Catalog(HOST), "failed"),
    (catalog({1: (100, None, True)}), "suspect"),
    (catalog({i: (100, None, True) for i in range(1, 9)}, complete=False), "partial"),
])
def test_bad_reads_never_mark_products_gone(db, bad, status):
    store.save(db, "2026-01-01", "몰", catalog({i: (100, None, True) for i in range(1, 11)}))
    r = store.save(db, "2026-01-02", "몰", bad)
    assert (r.status, r.changes) == (status, 0)
    assert db.execute("SELECT count(*), sum(missed) FROM variants WHERE listed=1").fetchone() == (10, 0)


def test_failed_day_does_not_hide_a_shrink(db):
    store.save(db, "2026-01-01", "몰", catalog({i: (100, None, True) for i in range(1, 11)}))
    store.save(db, "2026-01-02", "몰", Catalog(HOST, error="HTTP 500"))
    assert store.save(db, "2026-01-03", "몰", catalog({1: (100, None, True)})).status == "suspect"


def test_robots_wildcards_and_longest_match():
    rules = fetch.parse_robots("""
User-agent: BadBot
Disallow: /
User-agent: *
Disallow: /collections/*?*&*
Disallow: /cart
Allow: /cart/public$
User-agent: Other
Disallow: /products.json
""")
    assert fetch.allowed(rules, "/products.json?limit=250&page=2")
    assert not fetch.allowed(rules, "/collections/sale/products.json?limit=250&page=2")
    assert not fetch.allowed(rules, "/cart/public/x")
    assert fetch.allowed(rules, "/cart/public")
    assert not fetch.allowed([("/*.json", False)], "/products.json")


def fake_site(monkeypatch, pages, missing=None):
    """missing은 pages에 없는 주소의 내용. 없으면 404."""
    def get(url, timeout=0):
        found = pages.get(url.removeprefix(f"https://{HOST}"), missing)
        if found is None:
            raise fetch.Blocked("HTTP 404")
        return found
    monkeypatch.setattr(fetch, "get", get)
    monkeypatch.setattr(fetch.time, "sleep", lambda s: None)


def item(i):
    return ('{"id":%d,"title":"t","handle":"h","vendor":null,"product_type":"","variants":[{"id":%d,"title":"L",'
            '"sku":null,"price":"80.00","compare_at_price":"0.00","available":true}]}' % (i, i))


def test_collect_reads_past_short_pages(monkeypatch):
    fake_site(monkeypatch, {
        "/meta.json": '{"currency":"GBP"}',
        "/products.json?limit=250&page=1": '{"products":[%s]}' % item(1),
        "/products.json?limit=250&page=2": '{"products":[%s]}' % item(2),
        "/products.json?limit=250&page=3": '{"products":[]}',
        "/collections.json?limit=250&page=1":
            '{"collections":[{"handle":"winter-sale","published_at":"2026-12-16","products_count":5},'
            '{"handle":"coats","published_at":"2026-01-01"}]}',
        "/collections.json?limit=250&page=2": '{"collections":[]}',
    })
    cat = fetch.collect(HOST)
    assert cat.complete and sorted(cat.products) == [1, 2]
    v = cat.products[1].variants[0]
    assert (v.price, v.compare_at) == (8000, None)
    assert cat.sale_pages == [("winter-sale", "2026-12-16", 5)]


def test_collect_stops_midway_is_a_failure(monkeypatch):
    fake_site(monkeypatch, {"/meta.json": '{"currency":"GBP"}', "/products.json?limit=250&page=1": '{"products":[%s]}' % item(1)})
    assert fetch.collect(HOST).error == "HTTP 404"


def test_unreadable_robots_is_not_permission(monkeypatch):
    def get(url, timeout=0):
        raise fetch.Blocked("HTTP 503")
    monkeypatch.setattr(fetch, "get", get)
    assert fetch.collect(HOST).error == "HTTP 503"


def test_429_waits_as_told(monkeypatch):
    waits, calls = [], []

    def urlopen(req, timeout):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.HTTPError("u", 429, "", {"Retry-After": "7"}, None)
        return io.BytesIO(b"ok")
    monkeypatch.setattr(fetch.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(fetch.time, "sleep", waits.append)
    assert fetch.get("https://x") == "ok" and waits == [7.0]


def test_only_new_problems_are_reported():
    R = store.Result
    assert cli.problems([("가", R("failed", "ok", note="HTTP 403")), ("나", R("failed", "failed", note="HTTP 403")),
                         ("다", R("failed", None, note="x")), ("라", R("partial", "ok"))]) == ["가: HTTP 403", "다: x"]


def test_csv_replaces_same_day(tmp_path):
    path, r = tmp_path / "d.csv", store.Result("ok", None, products=1)
    cli.write_csv(path, "2026-01-01", [("가", r)])
    cli.write_csv(path, "2026-01-02", [("가", r)])
    cli.write_csv(path, "2026-01-02", [("가", store.Result("ok", None, products=9))])
    assert [line.split(",")[:4] for line in path.read_text().splitlines()[1:]] == [
        ["2026-01-01", "가", "ok", "1"], ["2026-01-02", "가", "ok", "9"]]


def test_registry_is_consistent():
    rows = data.rows("shops.csv")
    assert len({r["host"] for r in rows}) == len(rows)
    for r in rows:
        assert r["collect"] in ("yes", "no")
        assert r["platform"] in ("shopify", "cafe24", "woo") and r["ships"] if r["collect"] == "yes" else r["reason"]


def test_collect_picks_reader_by_platform(monkeypatch):
    monkeypatch.setattr(fetch, "collect", lambda host, feeds, country: ("shopify", feeds))
    monkeypatch.setattr(korea, "collect", lambda host, wanted: "cafe24")
    monkeypatch.setattr(woo, "collect", lambda host: "woo")
    pick = lambda platform, feeds="": cli.collect({"host": HOST, "platform": platform, "feeds": feeds})
    assert [pick("cafe24"), pick("woo"), pick("shopify", "* shirts")] == ["cafe24", "woo", ("shopify", ["", "shirts"])]


CAFE24 = """<li id="anchorBoxId_{no}"><a href="/product/{slug}/{no}/category/1/"><img alt="관심상품 등록 전"></a>
<a href="/product/detail.html?product_no={no}"><span class="displaynone">상품명 :</span> {name}</a>
<ul><li><b>브랜드</b> : <span>가나</span></li></ul><i class="displaynone">Sold out</i> 판매가 : {price} {rest}</li>"""


def cafe24_item(no, slug="wool-knit", name="울 니트", price="100,000원", rest=""):
    return CAFE24.format(no=no, slug=slug, name=name, price=price, rest=rest)


def test_cafe24_list():
    page = (cafe24_item(1, rest="할인판매가 : 70,000원 (30,000원 할인) 배송비 3,000원")
            + cafe24_item(2, name="") + cafe24_item(3, rest="SOLD OUT") + cafe24_item(4, price="문의"))
    worded = set()
    items = korea.parse_list(HOST, page, worded)
    assert [(p.title, p.variants[0].price, p.variants[0].compare_at) for p in items.values()] == [
        ("울 니트", 7000000, 10000000), ("wool knit", 10000000, None), ("울 니트", 10000000, None)]
    assert {p.vendor for p in items.values()} == {"가나"}
    assert worded == {fetch.local_id(HOST, 3)}


def test_cafe24_walks_categories_until_nothing_new(monkeypatch):
    pages = {"/robots.txt": "", "/": '<a href="/product/list.html?cate_no=10">상의</a><a href="/category/outer/20/">',
             "/product/list.html?cate_no=10&page=1": cafe24_item(1) + cafe24_item(2),
             "/product/list.html?cate_no=10&page=2": cafe24_item(3, rest="품절"),
             "/product/list.html?cate_no=20&page=1": cafe24_item(1)}
    fake_site(monkeypatch, pages, missing="")
    cat = korea.collect(HOST)
    assert [p.variants[0].available for p in cat.products.values()] == [True, True, False]
    assert (cat.currency, cat.complete, cat.error) == ("KRW", False, None)


def test_woo_product():
    p = woo.parse(HOST, {"id": 7, "name": "Oxford &amp; Co", "permalink": "https://shop.test/p/", "is_in_stock": True,
                         "prices": {"price": "7000", "regular_price": "10000", "currency_minor_unit": 2}})
    assert (p.title, p.variants[0].price, p.variants[0].compare_at) == ("Oxford & Co", 7000, 10000)


@pytest.mark.parametrize("text, expected", [
    ("비치 타월 소비자가 : 50,000원 판매가 : 40,000원", (40000, 50000)),
    ("100,000원 70,000원 (30,000원 할인)", (70000, 100000)),
    ("무료배송쿠폰 판매가 50,000원 월 4,200원", (50000, None)),
    ("소비자가 100,000원 할인판매가 70,000원", (70000, 100000)),
    ("소비자가 100,000원 할인율 20% 할인판매가 80,000원 할인기간", (80000, 100000)),
    ("100,000원 할인 판매가 80,000원", (80000, None)),
    ("100,000원 월 약 15,000원", (100000, None)),
    ("100,000원 월10,000원", (100000, None)),
    ("100,000원 할인중 80,000원", (80000, 100000)),
    ("월넛 테이블 89,000원", (89000, None)),
    ("판매가 100,000원 SALE 30,000원 할인", (100000, None)),
    ("판매가 100,000원 할인중", (100000, None)),
    ("100,000원 5,000원 할인쿠폰", (100000, None)),
])
def test_cafe24_prices(text, expected):
    assert korea.prices(text) == expected


def test_cafe24_last_item_ignores_footer():
    items = korea.parse_list(HOST, cafe24_item(1) + "최근 본 상품 할인판매가 : 10,000원 품절", worded := set())
    assert [p.variants[0].price for p in items.values()] == [10000000] and not worded


def test_cafe24_category_overlapping_new_arrivals(monkeypatch):
    pages = {"/robots.txt": "", "/": '<a href="/category/new/1/"><a href="/category/outer/2/">',
             "/product/list.html?cate_no=1&page=1": cafe24_item(1),
             "/product/list.html?cate_no=2&page=1": cafe24_item(1),
             "/product/list.html?cate_no=2&page=2": cafe24_item(2)}
    fake_site(monkeypatch, pages, missing="")
    assert len(korea.collect(HOST).products) == 2


def test_lasting_shrink_stays_suspect_then_accepted(db):
    full = {i: (100, None, True) for i in range(1, 11)}
    less = {1: full[1]}
    store.save(db, "2026-01-01", "몰", catalog(full))
    states = [store.save(db, f"2026-01-{d:02}", "몰", catalog(less)).status for d in range(2, 10)]
    assert states == ["suspect"] * 7 + ["ok"]


def test_two_runs_a_day_count_one_miss(db):
    full = {i: (100, None, True) for i in range(1, 11)}
    less = {i: v for i, v in full.items() if i != 1}
    store.save(db, "2026-01-01", "몰", catalog(full))
    for _ in range(2):
        assert store.save(db, "2026-01-02", "몰", catalog(less)).changes == 0
    assert store.save(db, "2026-01-03", "몰", catalog(less)).changes == 1


def test_robots_with_bom():
    assert not fetch.allowed(fetch.parse_robots("\ufeffUser-agent: *\nDisallow: /"), "/x")


def test_slow_shop_stops(monkeypatch):
    monkeypatch.setattr(fetch, "get", lambda url: "")
    monkeypatch.setattr(fetch, "SHOP_SECONDS", -1)
    assert fetch.collect(HOST).error == "시간 초과"


def test_timeout_keeps_what_was_read(monkeypatch):
    def json_(self, path, key=None):
        if path == "/meta.json":
            return {"currency": "USD"}
        if path.endswith("page=1"):
            return [{"id": 1, "title": "옷", "handle": "h", "variants": [{"id": 1, "price": "5"}]}]
        raise fetch.TimedOut("시간 초과")
    monkeypatch.setattr(fetch, "get", lambda url: "")
    monkeypatch.setattr(fetch.Shop, "json", json_)
    cat = fetch.collect(HOST)
    assert (len(cat.products), cat.currency, cat.complete, cat.error) == (1, None, False, None)


def test_woo_short_page_is_not_the_end(monkeypatch):
    item = {"name": "a", "permalink": "", "prices": {"price": "1", "regular_price": "1", "currency_code": "EUR"}}
    pages = iter(["", json.dumps([{**item, "id": 1}]), json.dumps([{**item, "id": 2}]), "[]"])
    monkeypatch.setattr(fetch, "get", lambda url: next(pages))
    monkeypatch.setattr(fetch.time, "sleep", lambda s: None)
    cat = woo.collect(HOST)
    assert len(cat.products) == 2 and cat.complete


def test_cafe24_requests_are_spaced_across_shops(monkeypatch):
    waits = []
    monkeypatch.setattr(korea.time, "sleep", waits.append)
    monkeypatch.setattr(korea.time, "monotonic", lambda: 1e9)
    monkeypatch.setattr(korea, "_next", 0.0)
    for _ in range(3):
        korea.take_turn()
    assert waits == [0, korea.PACE, 2 * korea.PACE]


def test_shopify_prices_pinned_to_home_market(monkeypatch):
    pages = {"/robots.txt": "", "/meta.json": '{"currency":"EUR","country":"DK"}',
             "/products.json?limit=250&page=1&country=DK": '{"products":[%s]}' % item(1),
             "/products.json?limit=250&page=2&country=DK": '{"products":[]}',
             "/products/h.json?country=DK": '{"product":{"variants":[{"price_currency":"DKK"}]}}'}
    fake_site(monkeypatch, pages)
    cat = fetch.collect(HOST)
    assert (cat.currency, cat.error, len(cat.products)) == ("DKK", None, 1)
    del pages["/products/h.json?country=DK"]
    cat = fetch.collect(HOST)
    assert (cat.currency, cat.declared) == (None, "EUR")


def test_unverified_currency_keeps_the_stored_one(db):
    def save(day, currency, declared):
        cat = catalog({1: (100, None, True)})
        cat.currency, cat.declared = currency, declared
        return store.save(db, day, "몰", cat).status, db.execute("SELECT currency FROM shops").fetchone()[0]
    assert save("2026-01-01", None, None) == ("failed", None)
    assert save("2026-01-02", "DKK", "EUR") == ("ok", "DKK")
    assert save("2026-01-03", None, "EUR") == ("ok", "DKK")


def test_lasting_currency_change_restarts_the_record(db):
    store.save(db, "2026-01-01", "몰", catalog({1: (100, None, True)}))
    for day, status in (("2026-01-02", "failed"), ("2026-01-08", "failed"), ("2026-01-09", "ok")):
        cat = catalog({1: (150, None, True)})
        cat.currency = "USD"
        assert store.save(db, day, "몰", cat).status == status
    assert events(db, 1) == [("2026-01-09", 150, None, 1, 1)]


def test_currency_change_is_not_a_price_change(db):
    store.save(db, "2026-01-01", "몰", catalog({1: (100, None, True)}))
    other = catalog({1: (150, None, True)})
    other.currency = "USD"
    r = store.save(db, "2026-01-02", "몰", other)
    assert r.status == "failed" and "통화" in r.note
    assert len(events(db, 1)) == 1
    assert db.execute("SELECT currency FROM shops").fetchone() == ("GBP",)


@pytest.mark.parametrize("price, regular, low, usual, alerted, expected", [
    (60, 100, 60, None, None, True),
    (70, 100, 70, None, None, False),   # 얕은 할인
    (50, 100, 50, 60, None, False),     # 이 몰은 더 깊게 내린다
    (60, 100, 50, None, None, False),   # 더 쌌던 적이 있다
    (60, 100, 60, None, 60, False),     # 이미 알린 값
    (50, 100, 50, None, 60, True),      # 더 내려갔다
    (50, None, 50, None, None, False),
])
def test_lowest(price, regular, low, usual, alerted, expected):
    assert lowest.is_lowest(price, regular, low, usual, alerted) is expected


def test_since_text():
    assert lowest.since_text("2026-01-01", "2026-01-01") == "기록 시작 후 최저(1일째)"
    assert lowest.since_text("2026-01-01", "2026-03-01") == "60일 기록 중 최저"


def pick(**kw):
    return {"pick": "p", "brand": "브랜드", "name": "니트", "shop": "몰", "host": HOST, "platform": "shopify",
            "handle": "h1", "sizes": "L", "ship_krw": "10000", "tax": "별도", "from": "GB", **kw}


def fake_rates(monkeypatch):
    monkeypatch.setattr(picks, "rates", lambda: {"USD": 1300.0, "GBP": 1700.0})
    monkeypatch.setattr(picks, "korea_price", lambda p, v: None)


def test_pick_alerts_once_until_cheaper(db, monkeypatch):
    monkeypatch.setattr(picks, "load", lambda: [pick()])
    fake_rates(monkeypatch)
    sent = []

    def day(d, price, ok=True, available=True):
        store.save(db, d, "몰", catalog({1: (price, 10000, available)}))
        return picks.run(db, d, lambda text: sent.append(text) or ok, {1})

    assert day("2026-01-01", 10000) == 0
    assert day("2026-01-02", 5000, available=False) == 0  # 품절
    assert day("2026-01-03", 6000, ok=False) == 0         # 전송이 안 되면 다음 날 다시
    assert day("2026-01-04", 6000) == 1
    assert day("2026-01-05", 10000) == day("2026-01-06", 6000) == 0
    assert day("2026-01-07", 5000) == 1
    assert "50% 할인" in sent[-1] and "85,000원(50 GBP, 환율로 계산), 한국에서 받는 금액 약 95,000원" in sent[-1]
    assert picks.look(db, pick(), set()) is None  # 그날 못 읽은 상품은 넘어간다


def test_landed_cost():
    assert picks.landed(200000, pick(), 1300)[0] == round(210000 * 1.13 * 1.1)
    assert picks.landed(200000, pick(**{"from": "US"}), 1300)[0] == 210000
    assert picks.landed(900000, pick(tax="포함"), 1300)[0] == 910000
    assert picks.landed(100000, pick(ship_krw=""), 1300) == (150000, "150달러 이하라 면세, 배송비는 5만 원으로 어림")
    assert picks.landed(100000, pick(ship_krw="", tax="국내"), 1300) == (100000, "배송비 별도")


def test_my_size():
    assert picks.my_size("L / Ecru", "L|Large") and picks.my_size("", "*")
    assert not picks.my_size("XL", "L|Large")
    assert picks.my_size("30 / 32", "30") and not picks.my_size("32 / 30", "30") and picks.my_size("White / 30", "30")


def test_picks_are_in_registry():
    hosts = {s["host"]: s["platform"] for s in cli.load_shops()}
    assert all(hosts.get(p["host"]) == p["platform"] for p in picks.load())


def test_cafe24_product_page():
    page = ('<meta property="og:title" content="코트"><meta property="product:price:amount" content="389000" />'
            '<meta property="product:sale_price:amount" content="272300" />'
            '<script>var option_stock_data = \'{\\"A\\":{\\"option_value\\":\\"L\\",\\"is_selling\\":\\"T\\",\\"is_display\\":\\"T\\"},'
            '\\"B\\":{\\"option_value\\":\\"\\\\ud55c\\",\\"is_selling\\":\\"T\\",\\"is_auto_soldout\\":\\"T\\"}}\';</script>')
    p = korea.parse_product(HOST, 7, page)
    assert [(v.size, v.price, v.compare_at, v.available) for v in p.variants] == [
        ("", 27230000, 38900000, True), ("L", 27230000, 38900000, True), ("한", 27230000, 38900000, False)]
    assert korea.parse_product(HOST, 7, "<html>") is None


def test_cafe24_wanted_page_wins_over_list(monkeypatch):
    detail = '"product:price:amount" content="90000"'
    page = {"/": '<a href="/product/list.html?cate_no=1">', "/product/detail.html?product_no=5": detail,
            "/product/list.html?cate_no=1&page=1": cafe24_item(5)}
    fake_site(monkeypatch, page, missing="")
    (p,) = korea.collect(HOST, [5]).products.values()
    assert (p.title, p.variants[0].price) == ("울 니트", 9000000)


def test_discount_depth_counts_only_what_was_read(db):
    store.save(db, "2026-01-01", "몰", catalog({i: (100 - i, 100, True) for i in range(1, 21)}))
    assert lowest.depth(db, HOST) == (10, 18)
    assert lowest.depth(db, HOST, set(range(1, 11))) == (5, 9)
    assert lowest.depth(db, HOST, {1, 2}) == (None, None)


def test_lost_pick_goes_to_the_log_only(db, monkeypatch, capsys):
    monkeypatch.setattr(picks, "load", lambda: [pick(handle="gone")])
    store.save(db, "2026-01-01", "몰", catalog({1: (100, None, True)}))
    sent = []
    picks.run(db, "2026-01-01", lambda text: sent.append(text) or True, {1})
    assert not sent and "못 찾은 상품 1개" in capsys.readouterr().out


def test_home_market_from_registry_when_shop_does_not_say(monkeypatch):
    fake_site(monkeypatch, {"/products.json?limit=250&page=1&country=GB": '{"products":[%s]}' % item(1),
                            "/products.json?limit=250&page=2&country=GB": '{"products":[]}'})
    assert len(fetch.collect(HOST, country="GB").products) == 1
    assert "나라" in fetch.collect(HOST).error


def test_pick_without_list_price_uses_highest_seen(db):
    store.save(db, "2026-01-01", "몰", catalog({1: (10000, None, True)}))
    store.save(db, "2026-01-02", "몰", catalog({1: (5000, None, True)}))
    s = picks.look(db, pick())
    assert (s.price, s.regular, s.low) == (5000, 10000, 5000)


def test_one_alert_per_product_points_to_the_cheapest(db, monkeypatch):
    monkeypatch.setattr(picks, "load", lambda: [pick(), pick(host="other.test", shop="다른 몰"), pick(host="down.test", shop="닫힌 몰")])
    fake_rates(monkeypatch)
    sent = []

    def day(d, mine, other):
        store.save(db, d, "몰", catalog({1: mine}))
        rival = catalog({2: other})
        rival.host, rival.products[2].handle = "other.test", "h1"
        store.save(db, d, "다른 몰", rival)
        return picks.run(db, d, lambda text: sent.append(text) or True, {1, 2})

    assert day("2026-01-01", (5000, 10000, True), (8000, None, True)) == 1
    assert "다른 곳: 다른 몰 약 146,000원" in sent[0] and "닫힌 몰" not in sent[0]
    # 알린 가게가 품절되고 더 비싼 가게가 최저가가 되어도 알리지 않는다
    assert day("2026-01-02", (5000, 10000, False), (5500, 11000, True)) == 0
    # 할인 조건에는 안 들지만 더 싼 가게가 있으면 맨 위에 적는다
    assert day("2026-01-03", (4500, 10000, True), (4000, 4100, True)) == 1
    assert sent[1].splitlines()[1].startswith("지금 더 싼 곳: 다른 몰 약 78,000원")


def test_telegram_waits_and_retries_only_when_told(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    waits, answers = [], []

    def urlopen(req, timeout):
        code, body = answers.pop(0)
        if code == 200:
            return io.BytesIO(b"{}")
        raise urllib.error.HTTPError("u", code, "", {}, io.BytesIO(body))
    monkeypatch.setattr(cli.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(cli.time, "sleep", waits.append)
    answers[:] = [(429, b'{"parameters":{"retry_after":3}}'), (429, b"?"), (200, b"")]
    assert cli.telegram("x") and waits == [3, 5]
    for answers[:] in ([(400, b"")], [(429, b"")] * 3):
        with pytest.raises(OSError):
            cli.telegram("x")
        assert not answers


def test_woo_timeout_keeps_what_was_read(monkeypatch):
    def json_(self, path, key=None):
        if path.endswith("&page=1"):
            return [{"id": 1, "name": "a", "permalink": "", "prices": {"price": "1", "regular_price": "1", "currency_code": "EUR"}}]
        raise fetch.TimedOut("시간 초과")
    monkeypatch.setattr(fetch, "get", lambda url: "")
    monkeypatch.setattr(fetch.Shop, "json", json_)
    cat = woo.collect(HOST)
    assert (len(cat.products), cat.complete, cat.error, cat.note) == (1, False, None, "시간 초과로 일부만 읽음")
