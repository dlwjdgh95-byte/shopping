"""WooCommerce 몰의 공개 상품 목록(Store API). 상품마다 최저가 한 줄을 남긴다."""
from __future__ import annotations

import html

from .fetch import Blocked, Catalog, Product, Shop, Variant, local_id, stopped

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

    def use(p: dict) -> None:
        item = parse(host, p)
        cat.products[item.id] = item
        cat.currency = p["prices"]["currency_code"]
    try:
        cat.complete = Shop(host).pages(f"/wp-json/wc/store/v1/products?per_page={SIZE}&page={{page}}", None, MAX_PAGES, use)
    except (Blocked, KeyError, ValueError) as e:
        return stopped(cat, e)
    return cat
