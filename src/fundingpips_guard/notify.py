from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .config import NotificationConfig


class Notifier:
    def __init__(self, config: NotificationConfig) -> None:
        self.config = config

    def send(self, severity: str, code: str, message: str) -> None:
        event = {
            "at": datetime.now(timezone.utc).isoformat(),
            "severity": severity,
            "code": code,
            "message": message,
        }
        print(json.dumps(event, sort_keys=True), flush=True)
        if not self.config.telegram_enabled:
            return
        token = os.getenv(self.config.telegram_token_env)
        chat_id = os.getenv(self.config.telegram_chat_id_env)
        if not token or not chat_id:
            print(json.dumps({"severity": "ERROR", "code": "TELEGRAM_CONFIG_MISSING"}), flush=True)
            return
        payload = urlencode({"chat_id": chat_id, "text": f"[{severity}] {code}\n{message}"}).encode()
        request = Request(f"https://api.telegram.org/bot{token}/sendMessage", data=payload, method="POST")
        try:
            with urlopen(request, timeout=8) as response:
                response.read()
        except Exception as exc:  # Alert delivery must never block the risk loop.
            print(json.dumps({"severity": "ERROR", "code": "TELEGRAM_SEND_FAILED", "message": str(exc)}), flush=True)
