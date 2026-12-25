"""WooCommerce 몰의 공개 상품 목록(Store API). 상품마다 최저가 한 줄을 남긴다."""
from __future__ import annotations

import html

from .fetch import Blocked, Catalog, Product, Shop, TimedOut, Variant, local_id

SIZE = 100
MAX_PAGES = 300


def parse(host: str, p: dict) -> Product:
    money = p["prices"]
    scale = 100 / 10 ** money.get("currency_minor_unit", 2)
    price, regular = (round(int(money[k] or 0) * scale) for k in ("price", "regular_price"))
    pid = local_id(host, p["id"])
    brand = (p.get("brands") or [{}])[0].get("name", "")
    kind = (p.get("categories") or [{}])[0].get("name", "")
    return Product(pid, html.unescape(brand), html.unescape(p["name"]), p["permalink"], html.unescape(kind),
                   [Variant(pid, pid, "", p.get("sku") or "", price, regular if regular > price else None,
                            bool(p.get("is_in_stock")))])


def collect(host: str) -> Catalog:
    cat = Catalog(host)
    try:
        shop = Shop(host)
        for page in range(1, MAX_PAGES + 1):
            batch = shop.json(f"/wp-json/wc/store/v1/products?per_page={SIZE}&page={page}")
            if not isinstance(batch, list):
                raise Blocked("상품 목록이 아님")
            if not batch:  # 숨긴 상품 때문에 중간 쪽이 덜 찰 수 있어, 빈 쪽에서만 멈춘다
                return cat
            for p in batch:
                item = parse(host, p)
                cat.products[item.id] = item
                cat.currency = p["prices"]["currency_code"]
        cat.complete = False
    except TimedOut as e:
        cat.complete = False
        if cat.products:  # 읽은 만큼은 남긴다
            cat.note = "시간 초과로 일부만 읽음"
        else:
            cat.error = str(e)
    except (Blocked, KeyError, ValueError) as e:
        cat.error, cat.complete = str(e) or type(e).__name__, False
    return cat
