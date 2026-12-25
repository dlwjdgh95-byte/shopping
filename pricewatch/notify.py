"""텔레그램 알림. 환경변수 TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID가 있어야 보낸다."""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

LIMIT = 3800  # 텔레그램 한 메시지 4096자 제한에 여유


def chunks(messages: list[str], limit: int = LIMIT) -> list[tuple[str, int]]:
    """메시지를 한도 안에서 묶는다. (묶은 글, 담긴 메시지 수) 목록."""
    out, cur, count = [], "", 0
    for m in messages:
        if cur and len(cur) + len(m) + 2 > limit:
            out.append((cur, count))
            cur, count = "", 0
        cur = f"{cur}\n\n{m}" if cur else m
        count += 1
    if cur:
        out.append((cur, count))
    return out


def _send(token: str, chat: str, text: str) -> None:
    data = json.dumps({"chat_id": chat, "text": text, "disable_web_page_preview": True}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data,
                                 headers={"Content-Type": "application/json"})
    for attempt in range(3):
        try:
            urllib.request.urlopen(req, timeout=30).read()
            return
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 2:
                raise
            try:
                wait = json.loads(e.read())["parameters"]["retry_after"]
            except (ValueError, KeyError, TypeError):
                wait = 5
            time.sleep(min(int(wait), 60))


def telegram(messages: list[str]) -> int:
    """앞에서부터 보내고, 보낸 메시지 수를 돌려준다. 중간에 실패하면 거기서 멈춘다."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("TELEGRAM_BOT_TOKEN 또는 TELEGRAM_CHAT_ID가 없음", file=sys.stderr)
        return 0
    sent = 0
    for i, (text, count) in enumerate(chunks(messages)):
        if i:
            time.sleep(1)  # 같은 방에는 1초에 한 통까지
        try:
            _send(token, chat, text)
        except Exception as e:
            code = getattr(e, "code", "")
            print(f"텔레그램 전송 실패: {type(e).__name__} {code}", file=sys.stderr)
            break
        sent += count
    return sent
