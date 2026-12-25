import csv
import io
import json
import urllib.error

import pytest

from pricedb import __main__ as cli
from pricedb import fetch, korea, store, woo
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


def fake_site(monkeypatch, pages):
    def get(url, timeout=0):
        path = url.split(HOST, 1)[1]
        if path not in pages:
            raise fetch.Blocked("HTTP 404")
        return pages[path]
    monkeypatch.setattr(fetch, "get", get)
    monkeypatch.setattr(fetch.time, "sleep", lambda s: None)


def item(i):
    return ('{"id":%d,"title":"t","handle":"h","vendor":null,"product_type":"","variants":[{"id":%d,"title":"L",'
            '"sku":null,"price":"80.00","compare_at_price":"0.00","available":true}]}' % (i, i))


def test_collect_reads_past_short_pages(monkeypatch):
    fake_site(monkeypatch, {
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
    fake_site(monkeypatch, {"/products.json?limit=250&page=1": '{"products":[%s]}' % item(1)})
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
    with (cli.ROOT / "data/shops.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len({r["host"] for r in rows}) == len(rows)
    for r in rows:
        assert r["collect"] in ("yes", "no")
        assert r["platform"] in ("shopify", "cafe24", "woo") and r["ships"] if r["collect"] == "yes" else r["reason"]


def test_collect_picks_reader_by_platform(monkeypatch):
    monkeypatch.setattr(fetch, "collect", lambda host, feeds: ("shopify", feeds))
    monkeypatch.setattr(korea, "collect", lambda host: "cafe24")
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
    monkeypatch.setattr(fetch, "get", lambda url: pages.get(url.removeprefix(f"https://{HOST}"), ""))
    monkeypatch.setattr(fetch.time, "sleep", lambda s: None)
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
    monkeypatch.setattr(fetch, "get", lambda url: pages.get(url.removeprefix(f"https://{HOST}"), ""))
    monkeypatch.setattr(fetch.time, "sleep", lambda s: None)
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
        if key == "currency":
            return "USD"
        if path.endswith("page=1"):
            return [{"id": 1, "title": "옷", "handle": "h", "variants": [{"id": 1, "price": "5"}]}]
        raise fetch.TimedOut("시간 초과")
    monkeypatch.setattr(fetch, "get", lambda url: "")
    monkeypatch.setattr(fetch.Shop, "json", json_)
    cat = fetch.collect(HOST)
    assert (len(cat.products), cat.currency, cat.complete, cat.error) == (1, "USD", False, None)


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
