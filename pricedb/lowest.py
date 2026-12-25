"""추세로 본 최저가 판정. 위시리스트 알림(picks)이 쓴다.

지금 값이 기록 이후 최저이고, 그 몰이 보통 내리는 폭만큼은 내렸을 때만 최저가로 본다.
세일 초반의 얕은 할인에서 알리지 않기 위해서다.
"""
from __future__ import annotations

import datetime as dt
import sqlite3

MIN_DISCOUNT = 40   # 몰의 할인이 아직 얕을 때 쓰는 최소 할인율(%). 임시값
MIN_SALE = 10       # 할인 상품이 이보다 적은 몰은 분포를 믿지 않는다
ENOUGH_DAYS = 60    # 이보다 짧은 기록으로는 "기록상 최저"라고 말하지 않는다. 임시값


def floor(usual: int | None) -> int:
    """이 할인율부터 그 몰의 최저가로 본다."""
    return max(MIN_DISCOUNT, usual or 0)


def is_lowest(price: float, regular: float | None, low: float | None, usual: int | None,
              alerted: float | None = None) -> bool:
    """low: 기록된 최저가. alerted: 이미 알린 값. 같은 값으로 돌아온 것은 다시 알리지 않는다."""
    if not regular or price <= 0 or round(100 * (1 - price / regular)) < floor(usual):
        return False
    return (low is None or price <= low) and (alerted is None or price < alerted)


def since_text(since: str, today: str) -> str:
    days = (dt.date.fromisoformat(today) - dt.date.fromisoformat(since)).days + 1
    return f"{days}일 기록 중 최저" if days >= ENOUGH_DAYS else f"기록 시작 후 최저({days}일째)"


def depth(db: sqlite3.Connection, host: str, seen: set[int] | None = None) -> tuple[int | None, int | None]:
    """그 몰에서 지금 살 수 있는 할인 상품의 할인율 (중앙값, 상위 10%가 시작되는 값). seen은 오늘 읽은 사이즈."""
    best: dict[int, int] = {}
    for vid, pid, off in db.execute(
            "SELECT variant_id, product_id, CAST(round(100.0*(compare_at-price)/compare_at) AS INTEGER) FROM variants "
            "WHERE host=? AND available=1 AND listed=1 AND compare_at>price AND price>0", (host,)):
        if seen is None or vid in seen:
            best[pid] = max(best.get(pid, 0), off)
    offs = sorted(best.values())
    if len(offs) < MIN_SALE:
        return None, None
    return offs[(len(offs) - 1) // 2], offs[int(0.9 * (len(offs) - 1))]


def lows(db: sqlite3.Connection, host: str, product_id: int) -> dict[int, tuple[str, int | None, int]]:
    """사이즈별 (기록 시작일, 재고가 있을 때의 최저가, 최고가)."""
    return {vid: row for vid, *row in db.execute(
        "SELECT v.variant_id, min(e.day), min(CASE WHEN e.available=1 AND e.listed=1 THEN e.price END), max(e.price) "
        "FROM variants v JOIN events e USING(variant_id) WHERE v.host=? AND v.product_id=? GROUP BY v.variant_id",
        (host, product_id))}
