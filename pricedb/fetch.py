"""Shopify 몰의 공개 상품 목록을 예의 있게 받는다.

정직한 User-Agent, robots.txt 확인(와일드카드 포함), 같은 몰에는 요청 사이 1초 쉬기.
429를 받으면 몰이 알려 준 만큼 쉰다. 봇 확인 화면은 우회하지 않는다.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field

USER_AGENT = "personal-price-watcher/0.1"
DELAY = 1.0
PAGE = 250
MAX_PAGES = 100  # Shopify는 100쪽(25,000개)까지만 보여 준다
TRIES = 3
SHOP_SECONDS = 3600  # 몰 하나에 쓰는 최대 시간. 느린 몰 하나 때문에 하루 전체를 잃지 않게 한다
SALE = re.compile(r"sale|black-?friday|bfcm|cyber|boxing|markdown|outlet|archive", re.I)


class Blocked(Exception):
    """이 몰은 지금 읽을 수 없다."""


class TimedOut(Blocked):
    """몰 하나에 쓸 시간을 다 썼다."""


@dataclass
class Variant:
    id: int
    product_id: int
    size: str
    sku: str
    price: int  # 통화 단위 x 100
    compare_at: int | None
    available: bool


@dataclass
class Product:
    id: int
    vendor: str
    title: str
    handle: str
    type: str
    variants: list[Variant]


@dataclass
class Catalog:
    host: str
    currency: str | None = None  # 실제 가격에서 확인한 통화
    products: dict[int, Product] = field(default_factory=dict)
    complete: bool = True
    sale_pages: list[tuple[str, str, int]] = field(default_factory=list)  # handle, published_at, 상품 수
    error: str | None = None
    note: str = ""
    declared: str | None = None  # 몰이 소개에 적은 통화. 확인하지 못했을 때만 쓴다


def _wait(error: urllib.error.HTTPError, attempt: int) -> float:
    try:
        return min(float(error.headers.get("Retry-After", "")), 120)
    except (TypeError, ValueError):
        return 5.0 * 2**attempt


def get(url: str, timeout: int = 40) -> str:
    for attempt in range(TRIES):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code != 429 and e.code < 500 or attempt == TRIES - 1:
                raise Blocked(f"HTTP {e.code}") from e
            time.sleep(_wait(e, attempt))
        except (OSError, http.client.HTTPException) as e:  # 연결 끊김, 시간 초과
            if attempt == TRIES - 1:
                raise Blocked(f"접속 실패({type(e).__name__})") from e
            time.sleep(5.0 * 2**attempt)
    raise AssertionError("unreachable")


def parse_robots(text: str) -> list[tuple[str, bool]]:
    """우리에게 적용되는 규칙(User-agent: *)만 (경로, 허용) 목록으로 뽑는다."""
    rules, applies, in_agents = [], False, False
    for line in text.removeprefix("\ufeff").splitlines():
        key, _, value = line.split("#", 1)[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            applies = (applies if in_agents else False) or value == "*"
            in_agents = True
        elif key in ("allow", "disallow"):
            in_agents = False
            if applies and value:
                rules.append((value, key == "allow"))
    return rules


def allowed(rules: list[tuple[str, bool]], path: str) -> bool:
    """가장 긴 규칙이 이기고, 길이가 같으면 허용이 이긴다(RFC 9309)."""
    best = (-1, True)
    for pattern, allow in rules:
        end = pattern.endswith("$")
        body = ".*".join(re.escape(p) for p in pattern.rstrip("$").split("*"))
        if re.match(body + ("$" if end else ""), path):
            best = max(best, (len(pattern), allow))
    return best[1]


def local_id(host: str, no: int | str) -> int:
    """몰 안에서만 유일한 번호를 DB 전체에서 겹치지 않게 바꾼다. Shopify 번호(2^53 미만)와도 겹치지 않는다."""
    digest = hashlib.sha256(f"{host}/{no}".encode()).digest()
    return int.from_bytes(digest[:8], "big") >> 2 | 1 << 61


def cents(value) -> int | None:
    return round(float(value) * 100) if value not in (None, "") else None


def parse_product(p: dict) -> Product:
    variants = [
        Variant(v["id"], p["id"], v.get("title") or "", v.get("sku") or "", cents(v["price"]) or 0,
                cents(v.get("compare_at_price")) or None, bool(v.get("available")))
        for v in p["variants"]
    ]
    return Product(p["id"], p.get("vendor") or "", p["title"], p["handle"], p.get("product_type") or "", variants)


class Shop:
    def __init__(self, host: str):
        self.host = host
        self.market = ""
        self.deadline = time.monotonic() + SHOP_SECONDS
        try:
            self.rules = parse_robots(get(f"https://{host}/robots.txt"))
        except Blocked as e:
            if str(e) != "HTTP 404":  # 규칙을 못 읽었으면 허용으로 보지 않는다
                raise
            self.rules = []

    def text(self, path: str) -> str:
        if not allowed(self.rules, path):
            raise Blocked("robots.txt가 막음")
        if time.monotonic() > self.deadline:
            raise TimedOut("시간 초과")
        time.sleep(DELAY)
        return get(f"https://{self.host}{path}")

    def json(self, path: str, key: str | None = None):
        body = self.text(path)
        try:
            data = json.loads(body)
            return data if key is None else data[key]
        except (ValueError, KeyError, TypeError) as e:
            raise Blocked("상품 목록이 아님(봇 확인 화면일 수 있음)") from e

    def pages(self, path: str, key: str | None, limit: int, use: Callable[[dict], None]) -> bool:
        """path의 {page}를 쪽 번호로 바꿔 가며 항목마다 use를 부른다. 끝까지 보면 True, limit쪽에서 잘리면 False."""
        for page in range(1, limit + 1):
            batch = self.json(path.replace("{page}", str(page)), key)
            if not isinstance(batch, list):
                raise Blocked("상품 목록이 아님")
            if not batch:  # 숨긴 상품 때문에 덜 찬 쪽이 중간에 있어, 빈 쪽에서만 멈춘다
                return True
            for item in batch:
                use(item)
        return False

    def feed(self, collection: str, into: dict[int, Product]) -> bool:
        """목록 하나를 끝까지 받는다. 100쪽에서 잘리면 False."""
        def use(p: dict) -> None:
            into[p["id"]] = parse_product(p)
        base = f"/collections/{collection}/products.json" if collection else "/products.json"
        return self.pages(f"{base}?limit={PAGE}&page={{page}}{self.market}", "products", MAX_PAGES, use)

    def settle(self, country: str) -> str | None:
        """몰의 본국 가격으로 고정한다. 그냥 읽으면 접속한 나라에 따라 가격과 통화가 달라지는 몰이 있다."""
        try:
            meta = self.json("/meta.json")
        except TimedOut:
            raise
        except Blocked:
            meta = {}
        meta = meta if isinstance(meta, dict) else {}
        country = meta.get("country") or country
        if re.fullmatch(r"[A-Z]{2}", str(country)):
            self.market = f"&country={country}"
        elif not meta:
            raise Blocked("몰의 나라를 확인하지 못함")
        return meta.get("currency")

    def price_currency(self, products: list[Product]) -> str | None:
        """상품을 열어 가격이 실제로 어느 통화인지 본다. 그사이 내려간 상품일 수 있어 세 개까지 본다."""
        for p in products[:3]:
            if found := self._price_currency(p.handle):
                return found
        return None

    def _price_currency(self, handle: str) -> str | None:
        try:
            product = self.json(f"/products/{urllib.parse.quote(handle)}.json?{self.market.lstrip('&')}".rstrip("?"), "product")
            return product["variants"][0].get("price_currency")
        except (Blocked, KeyError, IndexError, TypeError):
            return None

    def sale_pages(self) -> list[tuple[str, str, int]]:
        found = []

        def use(c: dict) -> None:
            if c.get("published_at") and SALE.search(c["handle"]):
                found.append((c["handle"], c["published_at"], c.get("products_count") or 0))
        self.pages(f"/collections.json?limit={PAGE}&page={{page}}", "collections", 30, use)
        return found


def stopped(cat: Catalog, e: Exception) -> Catalog:
    """읽다가 멈춘 몰. 시간이 다 된 것이면 읽은 만큼은 남긴다."""
    cat.complete = False
    if isinstance(e, TimedOut) and cat.products:
        cat.note = "시간 초과로 일부만 읽음"
    else:
        cat.error = str(e) or type(e).__name__
    return cat


def collect(host: str, feeds: list[str] | None = None, country: str = "") -> Catalog:
    """country는 몰이 자기 나라를 알려 주지 않을 때 쓸 명부의 나라."""
    cat = Catalog(host)
    try:
        shop = Shop(host)
        cat.declared = shop.settle(country)
        done = [shop.feed(f, cat.products) for f in feeds or [""]]
    except Blocked as e:
        return stopped(cat, e)
    # 나눠 받은 몰은 모든 상품을 덮었는지 알 수 없어, 사라진 상품을 판정하지 않는다
    cat.complete = all(done) and not feeds
    cat.currency = shop.price_currency(list(cat.products.values()))
    try:
        cat.sale_pages = shop.sale_pages()
    except Blocked as e:
        cat.note = f"세일 페이지 못 읽음: {e}"
    return cat
