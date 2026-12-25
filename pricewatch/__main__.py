"""실행: python3 -m pricewatch [--dry-run]

--dry-run: 알림을 보내지 않고 상태 파일도 바꾸지 않는다. 지금 조건에 맞는 딜을 모두 출력.
"""
from __future__ import annotations

import argparse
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
        try:
            by_shop[shop_id] = fetch.shopify_products(shop["url"], shop.get("max_pages", 3))
        except (fetch.Blocked, OSError) as e:
            problems.append(f"{shop.get('name', shop_id)}: 읽기 실패 ({e})")
            unread.add(shop_id)
    seen = set()
    for w in cfg["watches"]:
        for p in by_shop.get(w["shop"], []):
            d = core.evaluate(p, w["shop"], w, cfg)
            if d and d.key not in seen:
                seen.add(d.key)
                deals.append(d)

    deals.sort(key=lambda d: -d.discount)
    print(f"조건에 맞는 딜 {len(deals)}개, 읽은 몰 {len(by_shop)}곳")
    for p in problems:
        print("!", p, file=sys.stderr)

    state = core.load_state()
    if args.dry_run:
        for d in deals:
            print("\n" + core.format_deal(d))
        state = {}  # 중고는 처음 보는 것처럼 전부 출력하고, 기록은 남기지 않는다
        flea_msgs, flea_problems = flea.run(cfg, state)
        print(f"\n중고 매물 {len(flea_msgs)}개")
        for m in flea_msgs + flea_problems:
            print("\n" + m)
        return 0

    today = dt.date.today().isoformat()
    fresh = core.new_deals(deals, state, today, unread)
    flea_msgs, flea_problems = flea.run(cfg, state)
    print(f"중고 새 매물 {len(flea_msgs)}개")
    messages = ([core.format_deal(d) for d in fresh] + flea_msgs
                + [f"⚠️ {p}" for p in core.new_problems(problems + flea_problems, state, today)])
    if messages:
        sent = notify.telegram(messages)
        print(f"새 알림 {len(fresh)}개, 텔레그램 {'전송' if sent else '미설정(출력만)'}")
        if not sent:
            print("\n\n".join(messages))
            return 1  # 못 보낸 것을 알린 것으로 기록하지 않는다
    core.save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
