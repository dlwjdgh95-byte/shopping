"""추세로 본 최저가 판정. 추천 상품 알림(picks)과 가격 감시(pricewatch)가 같은 기준을 쓴다.

지금 값이 기록 이후 최저이고, 그 몰에서 가장 깊은 편인 할인일 때만 최저가로 본다.
세일 초반의 얕은 할인에서 알리지 않기 위해서다.
"""
from __future__ import annotations

import csv
import datetime as dt
import pathlib
import sqlite3

MIN_DISCOUNT = 40   # 몰의 할인이 아직 얕을 때 쓰는 최소 할인율(%). 임시값
MIN_SALE = 10       # 할인 상품이 이보다 적은 몰은 분포를 믿지 않는다
ENOUGH_DAYS = 60    # 이보다 짧은 기록으로는 "기록상 최저"라고 말하지 않는다. 임시값
WATCHED = ("www.youmustcreate.com", "store.unionlosangeles.com")  # pricewatch가 매시간 보는 몰


def floor(p90: int | None) -> int:
    """이 할인율부터 그 몰의 최저가로 본다."""
    return max(MIN_DISCOUNT, p90 or 0)


def is_lowest(price: float, regular: float | None, low: float | None, p90: int | None,
              alerted: float | None = None) -> bool:
    """low: 기록된 최저가. alerted: 이미 알린 값. 같은 값으로 돌아온 것은 다시 알리지 않는다."""
    if not regular or price <= 0 or round(100 * (1 - price / regular)) < floor(p90):
        return False
    return (low is None or price <= low) and (alerted is None or price < alerted)


def since_text(since: str, today: str) -> str:
    days = (dt.date.fromisoformat(today) - dt.date.fromisoformat(since)).days + 1
    return f"{days}일 기록 중 최저" if days >= ENOUGH_DAYS else f"기록 시작 후 최저({days}일째)"


def floors(db: sqlite3.Connection) -> dict[str, tuple[int, int | None, int | None]]:
    """몰별 (할인 상품 수, 할인율 중앙값, 상위 10%가 시작되는 할인율). 살 수 있는 상품만 센다."""
    found: dict[str, list[int]] = {}
    for host, off in db.execute(
            "SELECT host, max(CASE WHEN compare_at>price AND price>0 THEN round(100.0*(compare_at-price)/compare_at) END) "
            "FROM variants WHERE available=1 AND listed=1 GROUP BY host, product_id"):
        found.setdefault(host, [])
        if off:
            found[host].append(int(off))
    out = {}
    for host, offs in found.items():
        offs.sort()
        at = lambda share: offs[int(share * (len(offs) - 1))] if len(offs) >= MIN_SALE else None
        out[host] = len(offs), at(0.5), at(0.9)
    return out


def lows(db: sqlite3.Connection, host: str, product_id: int) -> dict[int, tuple[str, int | None, int]]:
    """사이즈별 (기록 시작일, 재고가 있을 때의 최저가, 최고가)."""
    return {vid: row for vid, *row in db.execute(
        "SELECT v.variant_id, min(e.day), min(CASE WHEN e.available=1 AND e.listed=1 THEN e.price END), max(e.price) "
        "FROM variants v JOIN events e USING(variant_id) WHERE v.host=? AND v.product_id=? GROUP BY v.variant_id",
        (host, product_id))}


def export(db: sqlite3.Connection, folder: pathlib.Path) -> None:
    """DB 전체를 받지 않는 pricewatch를 위한 작은 파일 두 개. 가격은 통화 단위."""
    with (folder / "floors.csv").open("w", encoding="utf-8", newline="") as f:
        out = csv.writer(f, lineterminator="\n")
        out.writerow(["host", "on_sale", "p50", "p90"])
        out.writerows([host, *row] for host, row in sorted(floors(db).items()))
    with (folder / "lows.csv").open("w", encoding="utf-8", newline="") as f:
        out = csv.writer(f, lineterminator="\n")
        out.writerow(["host", "handle", "size", "since", "low"])
        for host in WATCHED:
            for pid, handle in db.execute("SELECT product_id, handle FROM products WHERE host=? ORDER BY handle, product_id",
                                          (host,)).fetchall():
                sizes = dict(db.execute("SELECT variant_id, size FROM variants WHERE host=? AND product_id=?", (host, pid)))
                out.writerows([host, handle, sizes[vid], since, low / 100]
                              for vid, (since, low, _) in sorted(lows(db, host, pid).items()) if low)
