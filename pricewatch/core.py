"""핫딜 판정: 설정을 읽고, 상품이 내 사이즈·할인 조건에 맞는지 가리고, 이미 알린 건 거른다.

네트워크와 무관한 순수 로직만 둔다(테스트 대상).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "data" / "watch.yaml"
STATE = ROOT / "data" / "watch_state.json"
PROBLEM = "problem:"  # 읽기 실패 기록의 key 접두어


def load_config(path: Path = CONFIG) -> dict:
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    for key in ("rules", "sizes", "types", "shops", "watches"):
        cfg.setdefault(key, {} if key != "watches" else [])
    for w in cfg["watches"]:
        if w.get("shop") not in cfg["shops"]:
            raise ValueError(f"watch의 shop '{w.get('shop')}'이 shops에 없음")
    return cfg


def norm(s) -> str:
    return "".join(str(s).lower().split())


@dataclass
class Deal:
    shop: str
    shop_name: str
    title: str
    vendor: str
    url: str
    currency: str
    price: float
    compare_at: float | None
    sizes: list[str] = field(default_factory=list)  # 재고 있는 내 사이즈

    @property
    def discount(self) -> int:
        if not self.compare_at or self.compare_at <= self.price:
            return 0
        return round((1 - self.price / self.compare_at) * 100)

    @property
    def key(self) -> str:
        return f"{self.shop}:{self.url}"


def _size_option_index(product: dict) -> int | None:
    for i, opt in enumerate(product.get("options") or []):
        name = opt.get("name", "") if isinstance(opt, dict) else str(opt)
        if "size" in name.lower() or "사이즈" in name:
            return i
    return None


def _variant_values(variant: dict, idx: int | None) -> list[str]:
    vals = [variant.get(f"option{i}") for i in (1, 2, 3)]
    if idx is not None and idx < 3 and vals[idx]:
        return [vals[idx]]
    return [v for v in vals if v]


def matches_watch(product: dict, watch: dict) -> bool:
    vendors = {norm(v) for v in watch.get("vendors") or []}
    types = {norm(t) for t in watch.get("types") or []}
    keywords = [k.lower() for k in watch.get("keywords") or []]
    tags = {norm(t) for t in watch.get("tags") or []}
    if vendors and norm(product.get("vendor", "")) not in vendors:
        return False
    if types and norm(product.get("product_type", "")) not in types:
        return False
    if tags and not tags & {norm(t) for t in product.get("tags") or []}:
        return False
    if keywords and not any(k in product.get("title", "").lower() for k in keywords):
        return False
    return True


def my_sizes(cfg: dict, shop_id: str, category: str) -> set[str]:
    sizes = list(cfg["sizes"].get(category, []))
    sizes += cfg["shops"].get(shop_id, {}).get("sizes", {}).get(category, [])
    return {norm(s) for s in sizes}


def product_url(cfg: dict, shop_id: str, handle: str) -> str:
    return f"{cfg['shops'][shop_id]['url'].rstrip('/')}/products/{handle}"


def product_key(cfg: dict, shop_id: str, handle: str) -> str:
    return f"{shop_id}:{product_url(cfg, shop_id, handle)}"


def evaluate(product: dict, shop_id: str, watch: dict, cfg: dict) -> Deal | None:
    """조건에 맞으면 Deal, 아니면 None. 내 사이즈 재고가 없으면 할인이어도 None."""
    if not matches_watch(product, watch):
        return None
    types = {norm(k): v for k, v in cfg["types"].items()}
    category = types.get(norm(product.get("product_type", "")))
    if not category:
        return None
    wanted = my_sizes(cfg, shop_id, category)
    idx = _size_option_index(product)

    best = None  # 내 사이즈 중 가장 싼 변형
    sizes = []
    for v in product.get("variants") or []:
        if not v.get("available"):
            continue
        hit = [s for s in _variant_values(v, idx) if norm(s) in wanted]
        if not hit:
            continue
        sizes.extend(hit)
        price = float(v["price"])
        if best is None or price < float(best["price"]):
            best = v
    if best is None:
        return None

    shop = cfg["shops"][shop_id]
    compare = best.get("compare_at_price")
    deal = Deal(
        shop=shop_id,
        shop_name=shop.get("name", shop_id),
        title=product.get("title", ""),
        vendor=product.get("vendor", ""),
        url=product_url(cfg, shop_id, product["handle"]),
        currency=shop.get("currency", ""),
        price=float(best["price"]),
        compare_at=float(compare) if compare else None,
        sizes=sorted(set(sizes), key=sizes.index),
    )
    min_discount = watch.get("min_discount", cfg["rules"].get("min_discount", 30))
    max_price = watch.get("max_price")
    if deal.discount >= min_discount or (max_price is not None and deal.price <= max_price):
        return deal
    return None


def load_state(path: Path = STATE) -> dict:
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_state(state: dict, path: Path = STATE) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")


def new_deals(deals: list[Deal], state: dict, today: str, unread=()) -> list[Deal]:
    """처음 보는 딜이거나, 전에 알린 값보다 더 싸진 딜만 남기고 state를 갱신한다.

    state에는 지금까지 알린 가장 낮은 값을 둔다. 올랐다가 제자리로 내려온 것은 다시 알리지 않는다.
    조건에서 빠진 상품(품절·세일 종료)은 state에서 지워서, 나중에 다시 세일하면 또 알린다.
    이번에 읽지 못한 몰이나 상품(unread: state 키의 앞부분)의 기록은 그대로 둔다. 지우면 복구된 뒤 같은 딜을 또 알리게 된다.
    """
    fresh = []
    current = {d.key for d in deals}
    for d in deals:
        prev = state.get(d.key)
        if prev is None or d.price < prev["price"]:
            fresh.append(d)
        state[d.key] = {"price": min(d.price, prev["price"]) if prev else d.price,
                        "since": (prev or {}).get("since", today)}
    keep = ("flea:", "flea-fail:", PROBLEM, *unread)
    for key in [k for k in state if k not in current and not k.startswith(keep)]:
        del state[key]
    return fresh


def new_problems(problems: list[str], state: dict, today: str) -> list[tuple[str, str]]:
    """읽기 실패는 처음 한 번만 알린다. (문장, state 키) 목록을 돌려준다.

    복구되면 기록을 지워, 다시 실패할 때 또 알린다.
    문제 문장은 "대상: 내용" 꼴이고, 대상이 같으면 같은 문제로 본다(오류 코드가 바뀌어도 반복하지 않음).
    """
    current = {PROBLEM + p.split(": ", 1)[0]: p for p in problems}
    fresh = [(p, key) for key, p in current.items() if key not in state]
    for key in [k for k in state if k.startswith(PROBLEM) and k not in current]:
        del state[key]
    for key in current:
        state.setdefault(key, {"since": today})
    return fresh


def undo_unsent(state: dict, before: dict, keys: list[str]) -> None:
    """보내지 못한 알림의 기록을 실행 전으로 되돌려, 다음 실행에서 다시 보내게 한다."""
    for key in keys:
        if key in before:
            state[key] = before[key]
        else:
            state.pop(key, None)


def format_deal(d: Deal) -> str:
    was = f" (정가 {d.compare_at:g}, -{d.discount}%)" if d.discount else ""
    return (f"[{d.shop_name}] {d.vendor} {d.title}\n"
            f"{d.currency} {d.price:g}{was} · 내 사이즈 {', '.join(d.sizes)}\n{d.url}")
