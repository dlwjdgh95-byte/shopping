"""python3 -m pricedb [--db 파일] [--csv 파일] [--only 몰 ...]"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import pathlib
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

import yaml

from . import fetch, store

ROOT = pathlib.Path(__file__).resolve().parent.parent
KST = dt.timezone(dt.timedelta(hours=9))
HEADER = ["day", "shop", "status", "products", "in_stock", "on_sale", "median_discount", "changes", "note"]


def telegram(text: str) -> bool:
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return False
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage",
                                 data=json.dumps({"chat_id": chat, "text": text[:4000]}).encode(),
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=30).read()
    return True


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
    args = ap.parse_args()

    shops = yaml.safe_load((ROOT / "data/shops.yaml").read_text(encoding="utf-8"))["shops"]
    shops = [s for s in shops if not s.get("skip")]
    if args.only:
        shops = [s for s in shops if s["host"] in args.only]
    day = dt.datetime.now(KST).date().isoformat()
    db = store.connect(args.db)
    results = []
    with ThreadPoolExecutor(12) as pool:
        jobs = {pool.submit(fetch.collect, s["host"], s.get("feeds")): s for s in shops}
        for job in as_completed(jobs):
            shop = jobs.pop(job)  # 받은 목록을 바로 비워 메모리를 아낀다
            try:
                cat = job.result()
            except Exception as e:  # 몰 하나의 뜻밖의 형식 때문에 나머지를 잃지 않는다
                cat = fetch.Catalog(shop["host"], complete=False, error=f"{type(e).__name__}: {e}"[:200])
            res = store.save(db, day, shop["name"], cat)
            results.append((shop["name"], res))
            print(f"{shop['name']}: {res.status}, 상품 {res.products:,}, 할인 {res.on_sale:,}, "
                  f"변화 {res.changes:,} {res.note}", flush=True)
    db.close()
    if args.csv:
        write_csv(args.csv, day, results)
    ok = sum(r.status != "failed" for _, r in results)
    print(f"{day}: {ok}/{len(results)}곳, 상품 {sum(r.products for _, r in results):,}개")
    if new := problems(results):
        text = "가격 DB: 읽지 못했거나 이상한 몰\n" + "\n".join(new)
        try:
            print(text if telegram(text) else f"(텔레그램 설정 없음)\n{text}")
        except OSError as e:  # 알림 실패로 하루치 기록을 버리지 않는다
            print(f"텔레그램 전송 실패({type(e).__name__})\n{text}")
    return 0 if ok * 2 >= len(results) else 1  # 절반 넘게 실패하면 실행 환경 문제로 보고 저장하지 않는다


if __name__ == "__main__":
    sys.exit(main())
