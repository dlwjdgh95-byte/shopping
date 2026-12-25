"""closet이 추천한 상품(data/picks.csv)이 최저가로 떨어졌을 때만 텔레그램으로 알린다.

python3 -m pricedb.picks --db 파일    지금 상태를 표로 출력(알림 없음)
"""
from __future__ import annotations

import argparse
import csv
import json
import pathlib
import re
import sqlite3
from dataclasses import dataclass

from . import lowest, store
from .fetch import Blocked, Shop, get

ROOT = pathlib.Path(__file__).resolve().parent.parent
DUTY, VAT = 0.13, 0.10  # 옷과 머플러의 관세율, 부가세율
LOST_DAYS = 2           # 이만큼 이어서 못 찾으면 알린다
USD_KRW = 1338          # 환율을 못 받았을 때 쓰는 값


@dataclass
class State:
    pick: dict
    variant: int
    price: int             # 몰의 통화 단위 x 100
    regular: int | None    # 정가. 몰이 정가를 안 보여 주면 기록된 최고가
    currency: str
    sizes: list[str]       # 살 수 있는 내 사이즈
    low: int | None
    since: str


def load(path: pathlib.Path = ROOT / "data/picks.csv") -> list[dict]:
    with path.open(encoding="utf-8", newline="") as f:
        return [r for r in csv.DictReader(f) if r["watch"] == "yes"]


def my_size(size: str, wanted: str) -> bool:
    """'L / Ecru'처럼 색과 함께 적힌 사이즈도 맞춘다. *는 사이즈가 하나뿐인 상품."""
    parts = [p.strip().lower() for p in [size, *size.split("/")]]
    numbers = [p for p in parts if p.isdigit()]
    parts = [p for p in parts if not p.isdigit() or p == numbers[0]]  # "32 / 30"의 30은 허리가 아니라 길이
    return wanted == "*" or any(w.strip().lower() in parts for w in wanted.split("|"))


def korean_numbers() -> dict[str, list[int]]:
    """몰별로 상품 화면까지 열어 볼 카페24 상품 번호."""
    out: dict[str, list[int]] = {}
    for p in load():
        if p["platform"] == "cafe24" and (m := re.search(r"product_no=(\d+)", p["handle"])):
            out.setdefault(p["host"], []).append(int(m[1]))
    return out


def look(db: sqlite3.Connection, pick: dict, seen: set[int] | None = None) -> State | None:
    """추천 상품의 지금 상태. seen은 오늘 읽은 사이즈로, 주면 그 밖의 것은 보지 않는다. 볼 것이 없으면 None."""
    rows = db.execute(
        "SELECT v.variant_id, v.size, v.price, v.compare_at, v.available, v.product_id, s.currency "
        "FROM products p JOIN variants v ON v.host=p.host AND v.product_id=p.product_id JOIN shops s ON s.host=p.host "
        "WHERE p.host=? AND p.handle=? AND v.listed=1", (pick["host"], pick["handle"])).fetchall()
    mine = [r for r in rows if my_size(r[1], pick["sizes"]) and (seen is None or r[0] in seen)]
    if not mine:
        return None
    best = min([r for r in mine if r[4]] or mine, key=lambda r: r[2])
    named = [r[1] for r in mine if r[4] and r[2] == best[2] and r[1] not in ("", "Default Title")]
    since, low, high = lowest.lows(db, pick["host"], best[5])[best[0]]
    regular = best[3] if store.discount(best[2], best[3]) else high
    sizes = named or (["단일 사이즈"] if best[4] else [])
    return State(pick, best[0], best[2], regular, best[6], sizes, low, since)


def landed(goods: int, pick: dict, usd: float) -> tuple[int, str]:
    """한국에서 받는 금액(원)과 설명."""
    ship = int(pick["ship_krw"]) if pick["ship_krw"] else 0
    note = "" if pick["ship_krw"] else ", 배송비는 확인 못 해 뺀 금액"
    if pick["tax"] == "국내":
        return goods + ship, "배송비 포함" if pick["ship_krw"] else "배송비 별도"
    if pick["tax"] == "포함":
        return goods + ship, "관세·부가세 포함" + note
    limit = 200 if pick["from"] == "US" else 150
    if goods <= limit * usd:
        return goods + ship, f"{limit}달러 이하라 면세" + note
    duty = (goods + ship) * DUTY
    return round((goods + ship + duty) * (1 + VAT)), "관세 13%·부가세 10%로 계산" + note


def korea_price(pick: dict, variant: int) -> int | None:
    """몰이 한국 손님에게 보여 주는 원화 가격."""
    if pick["platform"] != "shopify":
        return None
    try:
        product = Shop(pick["host"]).json(f"/products/{pick['handle']}.json?country=KR", "product")
        return next((round(float(v["price"])) for v in product["variants"]
                     if v["id"] == variant and v.get("price_currency") == "KRW"), None)
    except (Blocked, KeyError, TypeError, ValueError):
        return None


def rates() -> dict[str, float]:
    """통화 하나가 몇 원인지."""
    try:
        found = json.loads(get("https://api.frankfurter.dev/v1/latest?base=KRW", timeout=15))["rates"]
        return {"USD": USD_KRW, "KRW": 1.0, **{k: 1 / v for k, v in found.items()}}
    except (Blocked, KeyError, TypeError, ValueError, AttributeError, ZeroDivisionError):
        return {"USD": USD_KRW, "KRW": 1.0}


def in_won(s: State, won: dict[str, float]) -> tuple[int | None, str]:
    """(원화 상품값, 붙일 설명). 몰이 원화 가격을 보여 주지 않으면 환율로 바꾼다."""
    if s.currency == "KRW":
        return s.price // 100, ""
    if krw := korea_price(s.pick, s.variant):
        return krw, ""
    return (round(s.price / 100 * won[s.currency]), "환율로 계산") if s.currency in won else (None, "")


def url(pick: dict) -> str:
    return f"https://{pick['host']}" + (pick["handle"] if pick["handle"].startswith("/") else f"/products/{pick['handle']}")


def message(s: State, day: str, best: int | None, won: dict[str, float]) -> str:
    p, off = s.pick, store.discount(s.price, s.regular)
    amount = f"{s.price / 100:,.0f} {s.currency}"
    krw, guess = in_won(s, won)
    if s.currency == "KRW":
        amount = ""
    lines = [f"최저가: {p['brand']} {p['name']}", f"{p['shop']}, {off}% 할인, {lowest.since_text(s.since, day)}"]
    if krw:
        total, how = landed(krw, p, won["USD"])
        paid = f"({', '.join(filter(None, [amount, guess]))})" if amount else ""
        lines.append(f"{krw:,}원{paid}, 한국에서 받는 금액 약 {total:,}원({how})")
    else:
        lines.append(f"{amount}(배송비와 세금 별도)")
    lines.append(f"내 사이즈 재고: {', '.join(s.sizes)}")
    if best and best > off:
        lines.append(f"이 몰에는 {best}% 이상 내린 상품도 있어 더 내려갈 수 있습니다.")
    return "\n".join([*lines, url(p)])


def run(db: sqlite3.Connection, day: str, send, seen: set[int]) -> int:
    """최저가가 된 추천 상품을 알리고 보낸 수를 돌려준다. 보내지 못한 것은 다음 날 다시 본다."""
    sent, won, lost = 0, None, []
    read = {h for (h,) in db.execute("SELECT host FROM runs WHERE day=? AND status!='failed'", (day,))}
    for pick in load():
        if pick["host"] not in read:
            continue
        s = look(db, pick, seen)
        key = pick["host"], pick["handle"]
        before = db.execute("SELECT price FROM alerts WHERE host=? AND handle=?", key).fetchone()
        with db:
            if s:
                db.execute("DELETE FROM lost WHERE host=? AND handle=?", key)
            else:
                db.execute("INSERT OR IGNORE INTO lost VALUES(?,?,?,0)", (*key, day))
        # 상품 화면 하나를 못 읽은 날일 수 있어, 며칠 이어질 때만 알린다
        if db.execute("SELECT 1 FROM lost WHERE host=? AND handle=? AND told=0 AND since<=date(?, ?)",
                      (*key, day, f"-{LOST_DAYS} days")).fetchone():
            lost.append(pick)
        if not s or not s.sizes:
            continue
        usual, best = lowest.depth(db, pick["host"], seen)
        if not lowest.is_lowest(s.price, s.regular, s.low, usual, before and before[0]):
            continue
        won = won or rates()
        try:
            done = send(message(s, day, best, won))
        except OSError as e:
            print(f"텔레그램 전송 실패({type(e).__name__}): {pick['name']}")
            continue
        if done:
            with db:
                db.execute("INSERT OR REPLACE INTO alerts VALUES(?,?,?,?)", (*key, day, s.price))
            sent += 1
    # 주소나 사이즈 표기가 바뀐 상품은 알릴 수 없으므로, 못 찾았다고 한 번 알린다
    if lost and send("위시리스트에서 못 찾은 상품\n" + "\n".join(f"{p['name']}({p['shop']}) {url(p)}" for p in lost)):
        with db:
            db.executemany("UPDATE lost SET told=1 WHERE host=? AND handle=?", [(p["host"], p["handle"]) for p in lost])
    print(f"추천 상품 최저가 알림 {sent}건, 못 찾은 상품 {len(lost)}개")
    return sent


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="pricedb.sqlite")
    db = store.connect(ap.parse_args().db)
    won = rates()
    for pick in load():
        s = look(db, pick)
        if not s:
            print(pick["pick"], pick["shop"], "DB에 없음")
            continue
        usual, best = lowest.depth(db, pick["host"])
        krw, guess = in_won(s, won)
        off = store.discount(s.price, s.regular)
        print(pick["pick"], pick["shop"], f"{s.price / 100:,.0f} {s.currency}", f"{off}%", f"기준 {lowest.floor(usual)}%",
              f"{krw:,}원{guess} → {landed(krw, pick, won['USD'])}" if krw else "원화 가격 없음",
              s.sizes or "내 사이즈 없음",
              "최저가" if s.sizes and lowest.is_lowest(s.price, s.regular, s.low, usual) else "")


if __name__ == "__main__":
    main()
