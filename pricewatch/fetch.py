"""Shopify 몰의 공개 상품 목록(/products.json)을 읽는다.

예의를 지킨다: 정직한 User-Agent, robots.txt 확인, 요청 사이 1초 쉬기.
봇 확인 화면(Cloudflare 등)을 우회하지 않는다. 막히면 그 몰은 건너뛰고 알린다.
"""
from __future__ import annotations

import functools
import json
import time
import urllib.error
import urllib.request
import urllib.robotparser

USER_AGENT = "shopping-pricewatch/0.1 (personal wishlist watcher; github.com/dlwjdgh95-byte/shopping)"
DELAY = 1.0
PAGE_SIZE = 250  # products.json이 한 번에 주는 최대 개수


class Blocked(Exception):
    pass


def _get(url: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


@functools.lru_cache(maxsize=None)
def _robots(base: str) -> urllib.robotparser.RobotFileParser | None:
    rp = urllib.robotparser.RobotFileParser()
    try:
        rp.parse(_get(base.rstrip("/") + "/robots.txt").decode("utf-8", "replace").splitlines())
    except (urllib.error.URLError, TimeoutError):
        return None  # robots.txt가 없으면 허용으로 본다
    return rp


def allowed(base: str, path: str) -> bool:
    rp = _robots(base)
    return rp is None or rp.can_fetch(USER_AGENT, base.rstrip("/") + path)


def get_page(base: str, path: str) -> str:
    """robots.txt가 허용하는 일반 페이지 하나를 읽는다."""
    if not allowed(base, path):
        raise Blocked("robots.txt가 막음")
    try:
        return _get(base.rstrip("/") + path).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise Blocked(f"HTTP {e.code}") from e


def shopify_products(base: str, max_pages: int = 3) -> list[dict]:
    if not allowed(base, "/products.json"):
        raise Blocked("robots.txt가 막음")
    products = []
    for page in range(1, max_pages + 1):
        url = f"{base.rstrip('/')}/products.json?limit={PAGE_SIZE}&page={page}"
        try:
            body = _get(url)
        except urllib.error.HTTPError as e:
            raise Blocked(f"HTTP {e.code}") from e
        try:
            batch = json.loads(body)["products"]
            if not isinstance(batch, list):
                raise ValueError("상품 목록이 아님")
        except (ValueError, KeyError, TypeError) as e:
            raise Blocked("JSON이 아님(봇 확인 화면일 수 있음)") from e
        if not products and not batch:
            raise Blocked("상품 목록이 비어 있음")
        products.extend(batch)
        if len(batch) < PAGE_SIZE:
            break
        time.sleep(DELAY)
    return products
