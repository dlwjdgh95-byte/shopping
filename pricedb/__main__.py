"""python3 -m pricedb [--db 파일] [--csv 파일] [--all | --only 몰 ...]"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import data, fetch, korea, picks, store, woo

KST = dt.timezone(dt.timedelta(hours=9))
HEADER = ["day", "shop", "status", "products", "in_stock", "on_sale", "median_discount", "changes", "note"]


THREADS = 48  # 몰마다 1초씩 쉬므로, 동시에 여는 몰 수가 전체 시간을 정한다


def load_shops() -> list[dict]:
    """명부에서 collect가 yes인 몰만."""
    return [r for r in data.rows("shops.csv") if r["collect"] == "yes"]


def collect(shop: dict, wanted: list[int] = ()) -> fetch.Catalog:
    if shop["platform"] == "cafe24":
        return korea.collect(shop["host"], wanted)
    if shop["platform"] == "woo":
        return woo.collect(shop["host"])
    # feeds의 *는 몰 전체 목록
    return fetch.collect(shop["host"], ["" if f == "*" else f for f in shop["feeds"].split()], shop.get("country", ""))


def telegram(text: str) -> bool:
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return False
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage",
                                 data=json.dumps({"chat_id": chat, "text": text[:4000]}).encode(),
                                 headers={"Content-Type": "application/json"})
    for last in (False, False, True):
        try:
            urllib.request.urlopen(req, timeout=30).read()
            return True
        except urllib.error.HTTPError as e:
            if e.code != 429 or last:
                raise
            try:  # 너무 자주 보냈다는 답에는 알려 준 만큼 쉬고 다시 보낸다
                wait = int(json.loads(e.read())["parameters"]["retry_after"])
            except (ValueError, KeyError, TypeError):
                wait = 5
            time.sleep(min(wait, 60))


def problems(results: list[tuple[str, store.Result]]) -> list[str]:
    """새로 생긴 문제만. 계속 막혀 있는 몰을 날마다 다시 알리지 않는다."""
    return [f"{name}: {r.note}" for name, r in results
            if r.status in ("failed", "suspect") and r.previous != r.status]


def write_csv(path: pathlib.Path, day: str, results: list[tuple[str, store.Result]]) -> None:
    """GitHub에서 바로 볼 수 있는 몰별 하루 요약. 같은 날 다시 돌리면 그날 줄을 바꾼다."""
    rows = []
    if path.exists():
        with path.open(encoding="utf-8", newline="") as f:
            rows = [r for r in csv.reader(f) if r and r[0] not in ("day", day)]
    rows += [[day, name, r.status, r.products, r.in_stock, r.on_sale,
              "" if r.median_discount is None else r.median_discount, r.changes, r.note]
             for name, r in sorted(results, key=lambda x: x[0].lower())]
    with path.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows([HEADER, *rows])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="pricedb.sqlite")
    ap.add_argument("--csv", type=pathlib.Path)
    ap.add_argument("--only", nargs="*", help="이 몰만(host)")
    ap.add_argument("--all", action="store_true", help="명부의 모든 몰. 없으면 위시리스트를 파는 몰만")
    args = ap.parse_args()

    shops, picked = load_shops(), {p["host"] for p in picks.load()}
    if args.only:
        shops = [s for s in shops if s["host"] in args.only]
    elif not args.all:
        shops = [s for s in shops if s["host"] in picked]
    day = dt.datetime.now(KST).date().isoformat()
    db = store.connect(args.db)
    wanted = picks.korean_numbers()
    results, seen = [], set()
    with ThreadPoolExecutor(THREADS) as pool:
        jobs = {pool.submit(collect, s, wanted.get(s["host"], [])): s for s in shops}
        for job in as_completed(jobs):
            shop = jobs.pop(job)  # 받은 목록을 바로 비워 메모리를 아낀다
            try:
                cat = job.result()
            except Exception as e:  # 몰 하나의 뜻밖의 형식 때문에 나머지를 잃지 않는다
                cat = fetch.Catalog(shop["host"], complete=False, error=f"{type(e).__name__}: {e}"[:200])
            res = store.save(db, day, shop["name"], cat)
            results.append((shop["name"], res))
            if shop["host"] in picked and res.status != "failed":
                seen.update(v.id for p in cat.products.values() for v in p.variants)
            print(f"{shop['name']}: {res.status}, 상품 {res.products:,}, 할인 {res.on_sale:,}, "
                  f"변화 {res.changes:,} {res.note}", flush=True)
    if args.csv:
        write_csv(args.csv, day, results)
    ok = sum(r.status != "failed" for _, r in results)
    healthy = ok * 2 >= len(results)  # 절반 넘게 실패하면 실행 환경 문제로 보고 저장도 알림도 하지 않는다
    if healthy and not args.only:
        try:
            picks.run(db, day, telegram, seen)
        except Exception as e:  # 알림 문제로 하루치 기록을 버리지 않는다
            print(f"추천 상품 확인 실패: {type(e).__name__}: {e}")
    db.close()
    print(f"{day}: {ok}/{len(results)}곳, 상품 {sum(r.products for _, r in results):,}개")
    if new := problems(results):  # 텔레그램에는 최저가만 보내고, 이것은 실행 기록에만 남긴다
        print("읽지 못했거나 이상한 몰\n" + "\n".join(new))
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
