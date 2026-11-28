"""Telegram notifications for print events (KFM_TELEGRAM_TOKEN / KFM_TELEGRAM_CHAT_ID)."""

import logging

import httpx

from .config import Settings
from .i18n import t

log = logging.getLogger(__name__)

# event -> sent with KFM_NOTIFY=failures too
FAILURE = {"error": True, "offline": True, "paused": True, "complete": False, "cancelled": False, "started": False}
ICON = {"error": "❌", "offline": "🔌", "paused": "⏸", "complete": "✅", "cancelled": "⏹", "started": "▶️"}


class Notifier:
    def __init__(self, settings: Settings, client: httpx.AsyncClient):
        self.s = settings
        self.client = client

    @property
    def configured(self) -> bool:
        return bool(self.s.telegram_token and self.s.telegram_chat_id)

    def wanted(self, event: str) -> bool:
        if not self.configured or self.s.notify == "off":
            return False
        return self.s.notify == "all" or FAILURE.get(event, False)

    async def event(self, event: str, printer: str, filename: str = "", detail: str = "") -> None:
        if not self.wanted(event):
            return
        lang = self.s.notify_language
        text = f"{ICON.get(event, '')} {t('notify.' + event, lang, printer=printer, file=filename or '–')}"
        if detail:
            text += f"\n{detail}"
        await self.send(text)

    async def send(self, text: str) -> None:
        try:
            r = await self.client.post(
                f"https://api.telegram.org/bot{self.s.telegram_token}/sendMessage",
                json={"chat_id": self.s.telegram_chat_id, "text": text, "disable_web_page_preview": True},
                timeout=15)
            if r.status_code >= 400:
                log.warning("telegram: %s %s", r.status_code, r.text[:200])
        except httpx.HTTPError as err:
            log.warning("telegram: %s", err)
