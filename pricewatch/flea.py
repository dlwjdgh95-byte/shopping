"""일본 중고 마켓(PayPay 플리마·라쿠마) 검색 감시. 둘 다 Buyee로 대리 구매 가능.

메루카리는 검색 결과를 robots.txt가 막은 API(/v2/)로만 내려 주고,
Buyee·ZenMarket·FromJapan의 메루카리 검색은 자동 접속을 403으로 막아서 넣지 않았다(우회 안 함).

robots.txt가 막는 정렬·가격 필터 파라미터는 쓰지 않는다. 그래서 각 마켓 기본 정렬의 상위 결과만 보고,
가격·브랜드·사이즈는 여기서 거른다. 검색어를 구체적으로(브랜드+종류) 둘수록 잘 잡힌다.
"""
from __future__ import annotations

import html
import json
import re
import time
import urllib.parse
from dataclasses import dataclass, field

from . import fetch
from .core import my_sizes, norm

NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
SIZE_IN_TEXT = re.compile(r"サイズ\s*[】:：]?\s*([A-Za-z0-9.]+(?:\s?cm)?)")


@dataclass
class Listing:
    market: str
    id: str
    title: str
    brand: str
    price: int
    url: str
    size: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"flea:{self.market}:{self.id}"


# ---------- 파싱(네트워크 없음) ----------

def parse_paypay_search(page: str) -> list[Listing]:
    m = NEXT_DATA.search(page)
    if not m:
        raise fetch.Blocked("PayPay 검색 결과 형식이 바뀜")
    result = json.loads(m.group(1))["props"]["initialState"]["searchState"]["search"]["result"]
    out = []
    for it in result.get("items") or []:
        if it.get("itemStatus") != "OPEN":
            continue
        brand = (it.get("brand") or {}).get("name", "") if isinstance(it.get("brand"), dict) else ""
        out.append(Listing("paypay", it["id"], it.get("title", ""), brand, int(it["price"]),
                           f"https://paypayfleamarket.yahoo.co.jp/item/{it['id']}"))
    return out


def parse_paypay_size(page: str) -> str | None:
    m = NEXT_DATA.search(page)
    if not m:
        return None
    found = {}

    def walk(o):
        if isinstance(o, dict):
            for spec in o.get("specs") or []:
                if "サイズ" in spec.get("name", "") and spec.get("specRefs"):
                    found.setdefault("size", spec["specRefs"][0].get("name"))
            if isinstance(o.get("description"), str):
                found.setdefault("desc", o["description"])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(json.loads(m.group(1))["props"]["initialState"].get("itemsState", {}))
    if found.get("size"):
        return found["size"]
    dm = SIZE_IN_TEXT.search(found.get("desc", ""))
    return dm.group(1) if dm else None


def parse_rakuma_search(page: str) -> list[Listing]:
    out = []
    for box in page.split('<div class="item-box">')[1:]:
        if "item-box__soldout_ribbon" in box:
            continue
        url = re.search(r'href="(https://item\.fril\.jp/[0-9a-f]+)"', box)
        name = re.search(r'data-rat-item_name="([^"]+)"', box)
        brand = re.search(r'class="brand-name"[^>]*>([^<]*)<', box)
        price = re.search(r'item-box__item-price.*?data-content="(\d+)"', box, re.S)
        if not (url and name and price):
            continue
        out.append(Listing("rakuma", url.group(1).rsplit("/", 1)[1], html.unescape(name.group(1)),
                           html.unescape(brand.group(1)) if brand else "",
                           int(price.group(1)), url.group(1)))
    return out


def parse_rakuma_size(page: str) -> str | None:
    m = re.search(r'item-status-size"></i>[^<]*</th>\s*<td[^>]*>\s*([^<]*?)\s*</td>', page)
    if m and m.group(1) not in ("", "なし", "-"):
        return html.unescape(m.group(1))
    return None


TITLE_SIZE = re.compile(r"(?<![A-Za-z])(XXS|XS|S|M|L|XL|XXL|2XL|3XL)(?![A-Za-z])", re.I)


def size_from_title(title: str) -> str | None:
    """상세에 사이즈가 없을 때 제목에서 단독 사이즈 표기(… グレー S コート …)를 찾는다."""
    hits = {h.upper() for h in TITLE_SIZE.findall(title)}
    return hits.pop() if len(hits) == 1 else None


# ---------- 판정 ----------

def size_ok(size: str | None, wanted: set[str]) -> bool | None:
    """True/False, 사이즈 표기가 없으면 None(확인 필요)."""
    if not size:
        return None
    s = norm(size).removesuffix("cm")
    return s in {w.removesuffix("cm") for w in wanted}


def brand_ok(listing: Listing, brands: list[str]) -> bool:
    if not brands:
        return True
    hay = f"{listing.brand} {listing.title}".lower()
    # 영문 브랜드는 단어 경계로(YMC가 YMCA에 걸리지 않게)
    return any(re.search(rf"(?<![a-z]){re.escape(b.lower())}(?![a-z])", hay) for b in brands)


def format_listing(l: Listing, sized: bool | None) -> str:
    market = {"paypay": "PayPay 플리마", "rakuma": "라쿠마"}[l.market]
    size = f"사이즈 {l.size}" if sized else "사이즈 표기 없음(확인 필요)"
    return f"[{market} 중고] {l.title}\n¥{l.price:,} · {size}\n{l.url}"


# ---------- 실행 ----------

SEARCH_URL = {
    "paypay": ("https://paypayfleamarket.yahoo.co.jp", "/search/{q}"),
    "rakuma": ("https://fril.jp", "/s?query={q}"),
}
DETAIL_BASE = {"paypay": "https://paypayfleamarket.yahoo.co.jp", "rakuma": "https://item.fril.jp"}
MAX_DETAILS = 20  # 한 번 실행에 상세 페이지는 이만큼만 연다


def search(market: str, query: str) -> list[Listing]:
    base, path = SEARCH_URL[market]
    q = urllib.parse.quote(query)
    page = fetch.get_page(base, path.format(q=q))
    return parse_paypay_search(page) if market == "paypay" else parse_rakuma_search(page)


def detail_size(l: Listing) -> str | None:
    path = l.url.removeprefix(DETAIL_BASE[l.market])
    page = fetch.get_page(DETAIL_BASE[l.market], path)
    return parse_paypay_size(page) if l.market == "paypay" else parse_rakuma_size(page)


def run(cfg: dict, state: dict) -> tuple[list[str], list[str]]:
    """새 매물 알림 문장들과 문제 목록을 돌려준다. state를 갱신한다.

    state[key] = {"price": 가격, "size": 사이즈 또는 null}. 한 번 본 매물은 상세를 다시 열지 않고,
    가격이 내려갔을 때만 다시 알린다. 검색 결과에서 사라진 매물은 지운다.
    """
    messages, problems, current = [], [], set()
    unread = set()  # 이번에 검색하지 못한 마켓. 기록을 지우지 않는다
    details = 0
    for w in cfg.get("flea") or []:
        try:
            listings = search(w["market"], w["query"])
        except (fetch.Blocked, OSError, KeyError, TypeError, ValueError) as e:  # 뒤 셋은 화면 개편
            problems.append(f"{w['market']} '{w['query']}': 읽기 실패 ({type(e).__name__} {e})")
            unread.add(w["market"])
            continue
        time.sleep(fetch.DELAY)
        if w.get("sizes"):  # 브랜드마다 사이즈가 다를 때(EG 아우터 M 등)
            wanted = {norm(x) for x in w["sizes"]}
        else:
            wanted = my_sizes(cfg, "_flea", w["category"]) if w.get("category") else set()
        for l in listings:
            if (not brand_ok(l, w.get("brands") or []) or l.price > w.get("max_price", 10**9)
                    or any(x.lower() in l.title.lower() for x in w.get("exclude") or [])):
                continue
            current.add(l.key)
            prev = state.get(l.key)
            if prev is None:
                if details >= MAX_DETAILS:
                    continue  # 다음 실행에서 본다
                try:
                    l.size = detail_size(l) or size_from_title(l.title)
                except (fetch.Blocked, OSError):
                    continue
                details += 1
                time.sleep(fetch.DELAY)
            else:
                l.size = prev.get("size")
            sized = size_ok(l.size, wanted) if wanted else True
            if sized is not False and (prev is None or l.price < prev["price"]):
                messages.append(format_listing(l, sized))
            state[l.key] = {"price": l.price, "size": l.size}
    for key in [k for k in state if k.startswith("flea:") and k not in current
                and k.split(":")[1] not in unread]:
        del state[key]
    return messages, problems
