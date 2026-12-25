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
SHIP_GUESS = 50000      # 배송비를 모르는 해외 몰에 쓰는 값. 확인한 곳은 3만 6천~7만 4천 원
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
    home = pick["tax"] == "국내"
    ship = int(pick["ship_krw"] or (0 if home else SHIP_GUESS))
    note = "" if pick["ship_krw"] else ", 배송비 별도" if home else f", 배송비는 {SHIP_GUESS // 10000}만 원으로 어림"
    if home:
        return goods + ship, note.removeprefix(", ") or "배송비 포함"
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


@dataclass
class Offer:
    """한 가게의 값을 한국에서 받는 금액으로 바꾼 것."""
    state: State
    krw: int | None
    total: float   # 원화로 못 바꾸면 무한대
    how: str
    guess: str


def offer(s: State, won: dict[str, float]) -> Offer:
    krw, guess = in_won(s, won)
    total, how = landed(krw, s.pick, won["USD"]) if krw else (float("inf"), "")
    return Offer(s, krw, total, how, guess)


def message(o: Offer, others: list[Offer], unread: list[str], day: str, best: int | None) -> str:
    """others는 싼 순서."""
    s = o.state
    p, off = s.pick, store.discount(s.price, s.regular)
    amount = f"{s.price / 100:,.0f} {s.currency}"
    lines = [f"최저가: {p['brand']} {p['name']}", f"{p['shop']}, {off}% 할인, {lowest.since_text(s.since, day)}"]
    if o.krw:
        paid = "" if s.currency == "KRW" else f"({', '.join(filter(None, [amount, o.guess]))})"
        lines.append(f"{o.krw:,}원{paid}, 한국에서 받는 금액 약 {o.total:,}원({o.how})")
    else:
        lines.append(f"{amount}(배송비와 세금 별도)")
    lines.append(f"내 사이즈 재고: {', '.join(s.sizes)}")
    others = [x for x in others if x.krw]
    if o.krw and others and others[0].total < o.total:
        lines.insert(1, f"지금 더 싼 곳: {others[0].state.pick['shop']} 약 {others[0].total:,}원 {url(others[0].state.pick)}")
        others = others[1:]
    if others:
        lines.append("다른 곳: " + ", ".join(f"{x.state.pick['shop']} 약 {x.total:,}원" for x in others[:3]))
    if unread:
        lines.append(f"오늘 값을 확인하지 못해 비교에서 빠진 곳: {', '.join(unread)}")
    if best and best > off:
        lines.append(f"이 몰에는 {best}% 이상 내린 상품도 있어 더 내려갈 수 있습니다.")
    return "\n".join([*lines, url(p)])


def run(db: sqlite3.Connection, day: str, send, seen: set[int]) -> int:
    """최저가가 된 추천 상품을 상품마다 한 번 알리고 보낸 수를 돌려준다. 보내지 못한 것은 다음 날 다시 본다."""
    sent, lost = 0, []
    stock: dict[str, list[State]] = {}  # 상품별로 내 사이즈가 있는 가게
    unread: dict[str, list[str]] = {}
    low: list[tuple[State, int | None]] = []
    read = {h for (h,) in db.execute("SELECT host FROM runs WHERE day=? AND status!='failed'", (day,))}
    for pick in load():
        if pick["host"] not in read:
            unread.setdefault(pick["pick"], []).append(pick["shop"])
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
        if not s:
            unread.setdefault(pick["pick"], []).append(pick["shop"])
        if not s or not s.sizes:
            continue
        stock.setdefault(pick["pick"], []).append(s)
        usual, best = lowest.depth(db, pick["host"], seen)
        if lowest.is_lowest(s.price, s.regular, s.low, usual, before and before[0]):
            low.append((s, best))
    won = rates() if low else {}
    for name in dict.fromkeys(s.pick["pick"] for s, _ in low):
        same = sorted((offer(s, won) for s in stock[name]), key=lambda o: o.total)
        ready = {s.pick["host"]: best for s, best in low if s.pick["pick"] == name}
        mine = next(o for o in same if o.state.pick["host"] in ready)
        # 앞서 알린 가게가 품절된 뒤 더 비싼 가게를 새 최저가처럼 알리지 않는다. 1%는 환율 차이
        told = db.execute("SELECT total FROM told WHERE pick=?", (name,)).fetchone()
        if told and mine.total > told[0] * 0.99:
            continue
        others = [o for o in same if o is not mine]
        skipped = unread.get(name, []) + [o.state.pick["shop"] for o in others if not o.krw]
        try:
            done = send(message(mine, others, skipped, day, ready[mine.state.pick["host"]]))
        except OSError as e:
            print(f"텔레그램 전송 실패({type(e).__name__}): {mine.state.pick['name']}")
            continue
        if done:
            with db:
                for o in same:
                    if o is mine or o.krw and o.state.pick["host"] in ready:
                        p = o.state.pick
                        db.execute("INSERT OR REPLACE INTO alerts VALUES(?,?,?,?)", (p["host"], p["handle"], day, o.state.price))
                if mine.krw:
                    db.execute("INSERT OR REPLACE INTO told VALUES(?,?,?)", (name, day, mine.total))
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
