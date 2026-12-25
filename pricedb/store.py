"""가격 DB(SQLite). 매일 전체를 저장하지 않고, 가격이나 재고가 바뀐 날만 events에 한 줄 남긴다."""
from __future__ import annotations

import datetime as dt
import sqlite3
import statistics
from dataclasses import dataclass

from .fetch import Catalog

SCHEMA = """
CREATE TABLE IF NOT EXISTS shops(host TEXT PRIMARY KEY, name TEXT, currency TEXT);
CREATE TABLE IF NOT EXISTS products(
  host TEXT, product_id INTEGER, vendor TEXT, title TEXT, handle TEXT, type TEXT, first_seen TEXT,
  PRIMARY KEY(host, product_id)) WITHOUT ROWID;
-- 현재 상태. price와 compare_at은 통화 단위 x 100
CREATE TABLE IF NOT EXISTS variants(
  variant_id INTEGER PRIMARY KEY, host TEXT, product_id INTEGER, size TEXT, sku TEXT,
  price INTEGER, compare_at INTEGER, available INTEGER, listed INTEGER, missed INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS variants_product ON variants(host, product_id);
-- 바뀐 날만 기록. listed=0은 몰에서 내려감
CREATE TABLE IF NOT EXISTS events(
  variant_id INTEGER, day TEXT, price INTEGER, compare_at INTEGER, available INTEGER, listed INTEGER,
  PRIMARY KEY(variant_id, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS runs(
  day TEXT, host TEXT, status TEXT, products INTEGER, in_stock INTEGER, on_sale INTEGER,
  median_discount INTEGER, changes INTEGER, note TEXT, PRIMARY KEY(day, host)) WITHOUT ROWID;
-- 몰이 세일 페이지를 공개한 날. 과거 세일 날짜의 근거
CREATE TABLE IF NOT EXISTS sale_pages(
  host TEXT, handle TEXT, published_at TEXT, products INTEGER, first_seen TEXT,
  PRIMARY KEY(host, handle, published_at)) WITHOUT ROWID;
-- 최저가 알림을 보낸 추천 상품
CREATE TABLE IF NOT EXISTS alerts(host TEXT, handle TEXT, day TEXT, price INTEGER, PRIMARY KEY(host, handle));
-- 상품마다 마지막으로 알린, 한국에서 받는 금액(원)
CREATE TABLE IF NOT EXISTS told(pick TEXT PRIMARY KEY, day TEXT, total INTEGER);
-- 몰은 읽혔는데 못 찾은 추천 상품. told=1은 알림을 보냄
CREATE TABLE IF NOT EXISTS lost(host TEXT, handle TEXT, since TEXT, told INTEGER DEFAULT 0, PRIMARY KEY(host, handle));
"""
MISSES = 2      # 이만큼 연달아 안 보이면 내려간 것으로 본다(쪽을 넘기는 사이 한 번 빠질 수 있음)
SHRINK = 0.7    # 상품 수가 직전의 70% 아래로 줄면 잘못 읽은 것으로 의심한다
SUSPECT_DAYS = 7


@dataclass
class Result:
    status: str      # ok | partial | suspect | failed
    previous: str | None
    products: int = 0
    in_stock: int = 0
    on_sale: int = 0
    median_discount: int | None = None
    changes: int = 0
    note: str = ""


def connect(path: str) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    return db


def discount(price: int, compare_at: int | None) -> int:
    return round(100 * (1 - price / compare_at)) if compare_at and 0 < price < compare_at else 0


def summarize(cat: Catalog) -> tuple[int, int, int | None]:
    """(살 수 있는 상품 수, 그중 할인 상품 수, 할인율 중앙값). 품절 상품은 세지 않는다."""
    best = []
    for p in cat.products.values():
        offers = [discount(v.price, v.compare_at) for v in p.variants if v.available]
        if offers:
            best.append(max(offers))
    sale = [d for d in best if d > 0]
    return len(best), len(sale), round(statistics.median(sale)) if sale else None


def _lasting(db: sqlite3.Connection, host: str, good: str, day: str, status: str, note: str = "%") -> bool:
    """제대로 읽은 날(good) 뒤로 같은 문제가 두 번 넘게, 일주일 동안 이어졌으면 정말 바뀐 것으로 받아들인다."""
    n, first = db.execute("SELECT count(*), min(day) FROM runs WHERE host=? AND day>? AND day<? AND status=? AND note LIKE ?",
                          (host, good, day, status, note)).fetchone()
    return n >= 2 and (dt.date.fromisoformat(day) - dt.date.fromisoformat(first)).days >= SUSPECT_DAYS


def save(db: sqlite3.Connection, day: str, name: str, cat: Catalog) -> Result:
    """몰 하나의 하루치를 한 번에 저장한다. 중간에 실패하면 그 몰은 전날 상태로 남는다."""
    last = db.execute("SELECT status FROM runs WHERE host=? AND day<? ORDER BY day DESC LIMIT 1",
                      (cat.host, day)).fetchone()
    size = db.execute("SELECT products, day FROM runs WHERE host=? AND day<? AND status IN ('ok','partial') "
                      "ORDER BY day DESC LIMIT 1", (cat.host, day)).fetchone()
    counted = db.execute("SELECT 1 FROM runs WHERE host=? AND day=? AND status='ok'", (cat.host, day)).fetchone()
    res = Result("ok", last[0] if last else None, products=len(cat.products), note=cat.note)
    known = db.execute("SELECT currency FROM shops WHERE host=?", (cat.host,)).fetchone()
    known = known and known[0]
    cat.currency = cat.currency or known or cat.declared
    moved = size and known and cat.currency != known
    if not cat.error and cat.products and not cat.currency:
        cat.error = "가격의 통화를 확인하지 못함"
    if not cat.error and moved:  # 값이 바뀐 것처럼 기록하지 않고, 일주일 넘게 이어지면 새 통화로 기록을 다시 시작한다
        if not _lasting(db, cat.host, size[1], day, "failed", "통화가 %"):
            cat.error = f"통화가 {known}에서 {cat.currency}(으)로 바뀜"
        else:
            with db:
                db.execute("DELETE FROM events WHERE variant_id IN (SELECT variant_id FROM variants WHERE host=?)", (cat.host,))
                db.execute("DELETE FROM variants WHERE host=?", (cat.host,))
                db.execute("DELETE FROM alerts WHERE host=?", (cat.host,))
    if cat.error:
        cat.currency = known
    if not cat.error and not cat.products:
        cat.error = "상품이 0개"
    if cat.error:
        res.status, res.note, res.products = "failed", cat.error, 0
    elif size and len(cat.products) < size[0] * SHRINK and not _lasting(db, cat.host, size[1], day, "suspect"):
        res.status, res.note = "suspect", f"상품 수가 {size[0]:,}개에서 {len(cat.products):,}개로 줄어듦"
    elif not cat.complete:
        res.status = "partial"
    with db:
        db.execute("INSERT INTO shops VALUES(?,?,?) ON CONFLICT(host) DO UPDATE SET name=excluded.name, "
                   "currency=COALESCE(excluded.currency, currency)", (cat.host, name, cat.currency))
        if res.status != "failed":
            res.in_stock, res.on_sale, res.median_discount = summarize(cat)
            res.changes = _apply(db, day, cat, gone=res.status == "ok" and not counted)  # 하루에 두 번 세지 않는다
        db.execute("INSERT OR REPLACE INTO runs VALUES(?,?,?,?,?,?,?,?,?)",
                   (day, cat.host, res.status, res.products, res.in_stock, res.on_sale,
                    res.median_discount, res.changes, res.note))
        db.executemany("INSERT INTO sale_pages VALUES(?,?,?,?,?) ON CONFLICT DO UPDATE SET "
                       "products=excluded.products",
                       [(cat.host, h, p, n, day) for h, p, n in cat.sale_pages])
    return res


def _apply(db: sqlite3.Connection, day: str, cat: Catalog, gone: bool) -> int:
    old = {r[0]: r[1:] for r in db.execute(
        "SELECT variant_id, price, compare_at, available, listed, missed, product_id, size, sku "
        "FROM variants WHERE host=?", (cat.host,))}
    events, rows, seen = [], [], set()
    for p in cat.products.values():
        for v in p.variants:
            seen.add(v.id)
            state = (v.price, v.compare_at, int(v.available), 1)
            before = old.get(v.id)
            if before is None or before[:4] != state:
                events.append((v.id, day, *state))
            if before != (*state, 0, v.product_id, v.size, v.sku):
                rows.append((v.id, cat.host, v.product_id, v.size, v.sku, *state))
    db.executemany("INSERT INTO products VALUES(?,?,?,?,?,?,?) ON CONFLICT DO UPDATE SET vendor=excluded.vendor, "
                   "title=excluded.title, handle=excluded.handle, type=excluded.type",
                   [(cat.host, p.id, p.vendor, p.title, p.handle, p.type, day) for p in cat.products.values()])
    db.executemany("INSERT OR REPLACE INTO variants VALUES(?,?,?,?,?,?,?,?,?,0)", rows)
    if gone:
        for vid, s in old.items():
            if vid in seen or not s[3]:
                continue
            if s[4] + 1 >= MISSES:
                events.append((vid, day, s[0], s[1], 0, 0))
                db.execute("UPDATE variants SET available=0, listed=0, missed=0 WHERE variant_id=?", (vid,))
            else:
                db.execute("UPDATE variants SET missed=missed+1 WHERE variant_id=?", (vid,))
    db.executemany("INSERT OR REPLACE INTO events VALUES(?,?,?,?,?,?)", events)
    return len(events)
