"""실행: python3 -m pricewatch [--dry-run]

--dry-run: 알림을 보내지 않고 상태 파일도 바꾸지 않는다. 지금 조건에 맞는 딜을 모두 출력.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import sys

from . import core, fetch, flea, notify


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="pricewatch")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    cfg = core.load_config()
    deals, problems, unread = [], [], set()
    by_shop: dict[str, list[dict]] = {}
    for shop_id in dict.fromkeys(w["shop"] for w in cfg["watches"]):
        shop = cfg["shops"][shop_id]
        name, pages = shop.get("name", shop_id), shop.get("max_pages", 3)
        try:
            by_shop[shop_id] = fetch.shopify_products(shop["url"], pages)
        except Exception as e:  # 한 몰의 문제로 나머지 알림까지 멈추지 않는다
            problems.append(f"{name}: 읽기 실패 ({type(e).__name__} {e})")
            unread.add(f"{shop_id}:")
            continue
        if len(by_shop[shop_id]) >= pages * fetch.PAGE_SIZE:
            problems.append(f"{name} 상품 수: {pages * fetch.PAGE_SIZE}개까지만 읽음. max_pages를 늘려야 함")
            unread.add(f"{shop_id}:")
    seen = set()
    for w in cfg["watches"]:
        name = cfg["shops"][w["shop"]].get("name", w["shop"])
        for p in by_shop.get(w["shop"], []):
            try:
                d = core.evaluate(p, w["shop"], w, cfg)
            except Exception as e:
                problems.append(f"{name} 상품 형식: 읽지 못한 상품이 있음 ({type(e).__name__} {e})")
                if isinstance(p, dict) and p.get("handle"):
                    unread.add(core.product_key(cfg, w["shop"], p["handle"]))
                continue
            if d and d.key not in seen:
                seen.add(d.key)
                deals.append(d)

    deals.sort(key=lambda d: -d.discount)
    print(f"조건에 맞는 딜 {len(deals)}개, 읽은 몰 {len(by_shop)}곳")
    for p in problems:
        print("!", p, file=sys.stderr)

    today = dt.date.today().isoformat()
    if args.dry_run:
        for d in deals:
            print("\n" + core.format_deal(d))
        # 중고는 처음 보는 것처럼 전부 출력하고, 기록은 남기지 않는다
        flea_items, flea_problems = flea.run(cfg, {}, today)
        print(f"\n중고 매물 {len(flea_items)}개")
        for text in [t for t, _ in flea_items] + flea_problems:
            print("\n" + text)
        return 0

    state = core.load_state()
    before = copy.deepcopy(state)
    items = [(core.format_deal(d), d.key) for d in core.new_deals(deals, state, today, unread)]
    flea_items, flea_problems = flea.run(cfg, state, today)
    items += flea_items
    items += [(f"⚠️ {p}", key) for p, key in core.new_problems(problems + flea_problems, state, today)]

    sent = notify.telegram([text for text, _ in items]) if items else 0
    print(f"새 알림 {len(items)}개 중 {sent}개 전송")
    unsent = items[sent:]
    core.undo_unsent(state, before, [key for _, key in unsent])
    core.save_state(state)
    return 1 if unsent else 0


if __name__ == "__main__":
    sys.exit(main())
