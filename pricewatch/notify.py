"""텔레그램 알림. 환경변수 TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID가 있어야 보낸다."""
from __future__ import annotations

import json
import os
import urllib.request

LIMIT = 3800  # 텔레그램 한 메시지 4096자 제한에 여유


def chunks(messages: list[str], limit: int = LIMIT) -> list[str]:
    out, cur = [], ""
    for m in messages:
        if cur and len(cur) + len(m) + 2 > limit:
            out.append(cur)
            cur = ""
        cur = f"{cur}\n\n{m}" if cur else m
    if cur:
        out.append(cur)
    return out


def telegram(messages: list[str]) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return False
    for text in chunks(messages):
        data = json.dumps({"chat_id": chat, "text": text, "disable_web_page_preview": True}).encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data,
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=30).read()
    return True
