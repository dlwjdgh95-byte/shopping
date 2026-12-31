"""카페24로 만든 국내 편집샵. 공개 분류 목록을 넘기며 상품과 가격을 읽는다.

목록 화면에는 사이즈별 재고가 없어 상품마다 한 줄만 남긴다. 추천 상품만 상품 화면을 열어 사이즈별로 남긴다.
쿠폰과 회원 등급 할인은 화면에 보이지 않아, 기록하는 값은 쿠폰 적용 전 가격이다.
"""
from __future__ import annotations

import html
import json
import re
import threading
import time
import urllib.parse

from .fetch import Blocked, Catalog, Product, Shop, Variant, local_id

MAX_REQUESTS = 600  # 몰 하나에 하루 최대 요청 수. 넘으면 partial로 남는다
STALE_PAGES = 3
PACE = 0.25  # 카페24 몰은 서버를 함께 써서, 모든 몰을 합쳐 1초에 4번까지만 요청한다(더 빠르면 403으로 막음)
AMOUNT = r"(?:₩|KRW|\\)?\s*(\d{1,3}(?:,\d{3})+|\d{4,8})(?![\d-])"
LABELS = r"할인판매가|최적할인가|판매가격?|소비자가|정상가|할인가|세일가|SALE"
LABELED = re.compile(rf"(?:{LABELS})\s*:?\s*{AMOUNT}")
BARE = re.compile(r"(?:₩|KRW)\s*(\d{1,3}(?:,\d{3})+)|(\d{1,3}(?:,\d{3})+)\s*원")
NOISE = re.compile(rf"(?:배송비|적립금|쿠폰|(?<!\w)월(?![^\W\d]))(?:(?!{LABELS})\D){{0,12}}{AMOUNT}\s*원?")  # 월은 할부금
SAVED = re.compile(rf"(?:SALE\s*:?\s*)?{AMOUNT}\s*원?\s*(?:할인(?!\s*판매|\s*가(?!능)|율|기간|중|상품)|OFF\b|↓)")  # "30,000원 할인"
SOLD_OUT = re.compile(r"sold\s?-?out|품절|재고없음|out of stock", re.I)
ICON = re.compile(r"<img[^>]*(?:ico_product_soldout|alt=[\"'](?:품절|sold\s?-?out)[\"'])", re.I)  # 카페24 품절 아이콘
UI = re.compile(r"관심상품|^브랜드\s*:|링크이동|장바구니|품절|sold\s?-?out|wish\s?list|add to cart|^new$|^\d+$", re.I)
CATEGORY = re.compile(r"/product/([\w-]*list[\w-]*)\.html\?(?:[^\"'#]*&(?:amp;)?)?cate_no=(\d+)|/category/[^/\"']+/(\d+)")
ITEM = re.compile(r"<(\w+)[^>]*\bid=[\"']anchorBoxId_(\d+)")
ANCHOR = re.compile(r"(?s)<a\b([^>]*)>(.*?)</a>")
NAME = re.compile(r"(?s)class=\"name\s*\"[^>]*>(.*?)</(?:div|p|strong)>")
BRAND_ROW = re.compile(r"(?s)>\s*브랜드\s*(?::\s*)?(<.*?)</li>")
LABEL = re.compile(r"^\s*(?:상품명)?\s*:?\s*")
HIDDEN = re.compile(r"(?s)<(\w+)[^>]*\bdisplaynone\b[^>]*>[^<]*</\1>")  # 화면에 안 보이는 품절 글자
LINK = re.compile(r"href=[\"'][^\"']*/product/([^/\"'?]+)/(\d+)/")


_lock = threading.Lock()
_next = 0.0


def product_path(no: int) -> str:
    return f"/product/detail.html?product_no={no}"


def product_no(path: str) -> int | None:
    m = re.search(r"product_no=(\d+)", path)
    return int(m[1]) if m else None


def take_turn() -> None:
    global _next
    with _lock:
        now = time.monotonic()
        turn = max(now, _next)
        _next = turn + PACE
    time.sleep(turn - now)


def plain(raw: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", " ", raw))).strip()


def prices(text: str) -> tuple[int, int | None] | None:
    """(지금 가격, 정가). 할인이 없으면 정가는 None."""
    text = NOISE.sub(" ", text)
    # 이름표 바로 뒤의 금액은 뒤에 "할인"이 와도 가격이다. SALE만은 깎아 준 금액에도 붙는다
    found = [int(m[1].replace(",", "")) for m in LABELED.finditer(text)
             if not (m[0].startswith("SALE") and SAVED.match(text, m.start()))]
    if not any(found):
        found = [int((a or b).replace(",", "")) for a, b in BARE.findall(SAVED.sub(" ", text))]
    found = [f for f in found if f >= 1000]
    if not found:
        return None
    return min(found), max(found) if max(found) > min(found) else None


def close(page: str, m: re.Match) -> int:
    """상품 칸이 닫히는 자리. 마지막 상품 뒤의 최근 본 상품 같은 글을 섞지 않는다."""
    depth = 0
    for t in re.finditer(rf"<(/?){m[1]}\b", page[m.start():m.start() + 15000]):
        depth += -1 if t[1] else 1
        if depth == 0:
            return m.start() + t.start()
    return m.start() + 15000


def parse_list(host: str, page: str, worded: set[int]) -> dict[int, Product]:
    """worded에는 품절이라는 글자가 있는 상품을 담는다. 화면 틀에 늘 들어 있는 몰이 있어 따로 판단한다."""
    out = {}
    page = re.sub(r"(?s)<!--.*?-->|<(script|style)\b.*?</\1>", " ", page)
    marks = list(ITEM.finditer(page))
    for i, m in enumerate(marks):
        raw = page[m.start():min(close(page, m), marks[i + 1].start() if i + 1 < len(marks) else len(page))]
        text = plain(raw)
        price = prices(text)
        if not price:  # 화보, 매장 전용처럼 값이 없는 칸
            continue
        no, link = int(m[2]), LINK.search(raw)
        slug = urllib.parse.unquote(link[1]).replace("-", " ").strip() if link else ""
        names = [LABEL.sub("", plain(m[2])) for m in ANCHOR.finditer(raw) if re.search(rf"\b{no}\b", m[1])]
        # 상품 링크의 글자, 주소, 사진 설명 순으로 이름다운 첫 번째를 쓴다
        names += [LABEL.sub("", plain(n)) for n in NAME.findall(raw)]
        names += [slug, *map(html.unescape, re.findall(r"<img[^>]*\balt=[\"']([^\"']+)", raw))]
        title = next((n for n in names if re.search(r"[^\W\d_]{2}", n) and not UI.search(n) and not prices(n)), str(no))
        brand = BRAND_ROW.search(raw)
        brand = LABEL.sub("", plain(brand[1])) if brand else ""
        pid = local_id(host, no)
        out[pid] = Product(pid, brand, title, product_path(no), "",
                           [Variant(pid, pid, "", "", price[0] * 100, price[1] and price[1] * 100, not ICON.search(raw))])
        if SOLD_OUT.search(plain(HIDDEN.sub(" ", raw))):
            worded.add(pid)
    return out


def stock(page: str) -> dict[str, bool]:
    """상품 화면에 들어 있는 사이즈별 판매 여부."""
    m = re.search(r"option_stock_data\s*=\s*'(.*?)';", page)
    if not m:
        return {}
    options = json.loads(re.sub(r"\\(.)", r"\1", m[1]))  # 따옴표 안에 한 번 더 감싼 JSON
    # 색과 사이즈를 함께 고르는 상품은 "색 / 사이즈"로 적는다
    return {plain(" / ".join(o.get("option_value_orginal") or [str(o["option_value"])])): o.get("is_selling") == "T" and o.get("is_display") != "F"
            and o.get("is_auto_soldout") != "T" for o in options.values()}


def parse_product(host: str, no: int, page: str) -> Product | None:
    """상품 화면. 첫 줄은 목록에서 읽은 것과 같은 상품 전체이고, 그 뒤가 사이즈별이다."""
    found = dict(re.findall(r'product:(price|sale_price):amount"\s+content="(\d+)', page))
    price = min(map(int, found.values()), default=0)
    if not price:
        return None
    custom = re.search(r'(?s)id="span_product_price_custom"[^>]*>(.*?)</span>', page)
    regular = max([*map(int, found.values()), *(prices(plain(custom[1])) or ())[:1]] if custom else map(int, found.values()))
    regular = regular * 100 if regular > price else None
    title = re.search(r'og:title"\s+content="([^"]*)', page)
    pid, sizes = local_id(host, no), stock(page)
    variants = [Variant(pid, pid, "", "", price * 100, regular, any(sizes.values()) if sizes
                        else bool(re.search(r"is_soldout_icon\s*=\s*'F'", page)))]
    variants += [Variant(local_id(host, f"{no}/{size}"), pid, size, "", price * 100, regular, ok)
                 for size, ok in sizes.items()]
    return Product(pid, "", plain(title[1]) if title else str(no), product_path(no), "", variants)


def read_wanted(shop: Shop, wanted: list[int], cat: Catalog) -> dict[int, Product]:
    out = {}
    for no in wanted:
        take_turn()
        try:
            product = parse_product(shop.host, no, shop.text(product_path(no)))
        except (Blocked, ValueError, KeyError, AttributeError) as e:
            product, cat.note = None, f"추천 상품 {no}을 못 읽음: {e}"
        if product:
            out[product.id] = product
    return out


def categories(shop: Shop) -> dict[str, str]:
    """첫 화면에 걸린 분류. 분류 번호 -> 목록 화면 이름."""
    take_turn()
    out: dict[str, str] = {}
    for name, a, b in CATEGORY.findall(shop.text("/")):
        if "magazine" not in name:
            out.setdefault(a or b, name or "list")
    if not out:
        raise Blocked("분류 목록을 찾지 못함")
    return out


def read_lists(shop: Shop, cat: Catalog, worded: set[int]) -> None:
    """분류마다 쪽을 넘기며 cat을 채운다."""
    requests = 0
    for no, name in categories(shop).items():
        before, stale = set(), 0
        for page in range(1, 1000):
            if requests >= MAX_REQUESTS:
                cat.note = f"하루 요청 한도 {MAX_REQUESTS}회까지만 읽음"
                return
            requests += 1
            take_turn()
            try:
                items = parse_list(shop.host, shop.text(f"/product/{name}.html?cate_no={no}&page={page}"), worded)
            except Blocked as e:
                if "HTTP 404" in str(e):
                    break
                raise
            new = items.keys() - cat.products.keys()
            cat.products.update(items)
            stale = 0 if new else stale + 1
            # 마지막 쪽이거나, 다른 분류에서 이미 다 본 분류. 신상품 분류와 앞쪽만 겹칠 수 있어 세 쪽까지 본다
            if not items or items.keys() == before or stale == STALE_PAGES:
                break
            before = set(items)


def mark_sold_out(cat: Catalog, worded: set[int]) -> None:
    """품절 글자가 있는 상품을 품절로 바꾼다. 거의 모든 상품에 있으면 화면 틀의 글자로 보고 믿지 않는다."""
    if len(worded) / max(1, len(cat.products)) <= 0.9:
        for pid in worded:
            cat.products[pid].variants[0].available = False
    elif all(p.variants[0].available for p in cat.products.values()):
        cat.note = (cat.note + " 품절 표시를 구분하지 못함").strip()


def collect(host: str, wanted: list[int] = ()) -> Catalog:
    """wanted는 상품 화면까지 열어 볼 상품 번호."""
    cat = Catalog(host, "KRW", complete=False)  # 분류에 안 걸린 상품이 있을 수 있어 전부라고 보지 않는다
    detail: dict[int, Product] = {}
    worded: set[int] = set()
    try:
        take_turn()
        shop = Shop(host)
        detail = read_wanted(shop, wanted, cat)
        read_lists(shop, cat, worded)
    except Blocked as e:
        if not cat.products:
            cat.error = str(e)
            return cat
        cat.note = f"중간에 멈춤: {e}"
    mark_sold_out(cat, worded)
    for pid, product in detail.items():
        if listed := cat.products.get(pid):
            product.vendor, product.title = listed.vendor, listed.title
        cat.products[pid] = product
    return cat
