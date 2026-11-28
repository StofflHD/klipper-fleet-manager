"""The fleet: one poll loop per printer, the latest status of every printer in memory,
pushed to the web UI over a WebSocket, and Telegram messages on print events."""

import asyncio
import logging
import time
from dataclasses import dataclass, field

import httpx

from .config import Settings
from .db import Database
from .moonraker import Moonraker, Offline, PrinterError, eta, web_ui_url
from .notify import Notifier

log = logging.getLogger(__name__)

ACTIVE = ("printing", "paused")
# failed polls in a row before a printer counts as offline (a single lost answer is no event)
OFFLINE_AFTER = 2


@dataclass
class Runtime:
    cfg: dict
    client: Moonraker
    status: dict = field(default_factory=lambda: {"state": "connecting"})
    online: bool = False
    failures: int = 0
    last_seen: float | None = None
    error: str = ""
    meta: dict | None = None  # metadata of status["filename"]
    info: dict | None = None  # versions, hostname
    task: asyncio.Task | None = None
    wake: asyncio.Event = field(default_factory=asyncio.Event)

    def public(self) -> dict:
        c = self.cfg
        return {
            "id": c["id"], "name": c["name"], "url": c["url"], "has_key": bool(c["api_key"]),
            "webcam": c["webcam"], "online": self.online, "error": self.error,
            "last_seen": self.last_seen, "status": self.status, "info": self.info,
            "meta": self.meta, "eta": eta(self.status, self.meta),
            "web_ui": web_ui_url(c["url"]),
        }


def event_for(old: str | None, new: str) -> str | None:
    # back from offline: whatever it does now isn't news (e.g. still printing after a WLAN drop)
    if old is None or old == new or old in ("connecting", "offline"):
        return None
    if new == "printing" and old not in ACTIVE:
        return "started"
    if old in ACTIVE:
        if new == "paused":
            return "paused"
        if new in ("complete", "cancelled", "offline"):
            return new
        if new in ("error", "shutdown"):
            return "error"
    return None


class Fleet:
    def __init__(self, settings: Settings, db: Database):
        self.s = settings
        self.db = db
        self.http = httpx.AsyncClient(follow_redirects=True)
        self.notifier = Notifier(settings, self.http)
        self.printers: dict[int, Runtime] = {}
        self.listeners: set[asyncio.Queue] = set()

    def make_client(self, cfg: dict) -> Moonraker:
        if self.s.demo:
            from .demo import DemoMoonraker

            return DemoMoonraker(cfg)
        return Moonraker(cfg["url"], cfg["api_key"], self.http, self.s.request_timeout)

    # --- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        for cfg in self.db.printers():
            self._spawn(cfg)

    async def stop(self) -> None:
        for rt in self.printers.values():
            if rt.task:
                rt.task.cancel()
        await self.http.aclose()

    def _spawn(self, cfg: dict) -> None:
        rt = Runtime(cfg=cfg, client=self.make_client(cfg))
        self.printers[cfg["id"]] = rt
        rt.task = asyncio.create_task(self._loop(rt), name=f"poll-{cfg['id']}")

    def reload(self, pid: int) -> None:
        """Config of a printer changed (or it was added/removed): restart its loop."""
        old = self.printers.pop(pid, None)
        if old and old.task:
            old.task.cancel()
        cfg = self.db.printer(pid)
        if cfg:
            self._spawn(cfg)
        self.broadcast({"type": "reload"})

    def get(self, pid: int) -> Runtime | None:
        return self.printers.get(pid)

    def snapshot(self) -> list[dict]:
        order = {c["id"]: i for i, c in enumerate(self.db.printers())}
        return [rt.public() for rt in sorted(self.printers.values(), key=lambda r: order.get(r.cfg["id"], 1e9))]

    def poke(self, pid: int) -> None:
        """Poll right away (after an action), not only after the next interval."""
        if rt := self.printers.get(pid):
            rt.wake.set()

    # --- polling -----------------------------------------------------------

    async def _loop(self, rt: Runtime) -> None:
        while True:
            try:
                await self._poll(rt)
            except asyncio.CancelledError:
                raise
            except Exception:  # never let one printer's surprise stop its loop
                log.exception("poll %s", rt.cfg["name"])
            delay = self.s.poll_seconds if rt.online else self.s.offline_poll_seconds
            rt.wake.clear()
            try:
                await asyncio.wait_for(rt.wake.wait(), delay)
            except asyncio.TimeoutError:
                pass

    async def _poll(self, rt: Runtime) -> None:
        old_state = rt.status.get("state")
        try:
            if rt.info is None:
                rt.info = await rt.client.info()
            status = await rt.client.status()
        except (Offline, PrinterError) as err:
            rt.failures += 1
            rt.error = str(err)
            if rt.failures >= OFFLINE_AFTER or not rt.online:
                if rt.online or old_state == "connecting":
                    log.info("%s offline: %s", rt.cfg["name"], err)
                rt.online = False
                rt.info = None
                rt.status = {"state": "offline", "message": str(err)}
                self._changed(rt, old_state)
            return
        if not rt.online:
            log.info("%s online (%s)", rt.cfg["name"], status.get("state"))
        rt.online, rt.failures, rt.error, rt.last_seen = True, 0, "", time.time()
        rt.status = status
        fn = status.get("filename")
        if fn and (rt.meta is None or rt.meta.get("filename") != fn):
            try:
                rt.meta = await rt.client.metadata(fn)
            except (Offline, PrinterError):
                rt.meta = {"filename": fn}
        elif not fn:
            rt.meta = None
        self._changed(rt, old_state)

    def _changed(self, rt: Runtime, old_state: str | None) -> None:
        new = rt.status.get("state")
        ev = event_for(old_state, new)
        if ev:
            log.info("%s: %s -> %s (%s)", rt.cfg["name"], old_state, new, ev)
            fn = rt.status.get("filename") or (rt.meta or {}).get("filename", "")
            asyncio.create_task(self.notifier.event(ev, rt.cfg["name"], fn, rt.status.get("message", "")))
        self.broadcast({"type": "printer", "data": rt.public()})

    # --- WebSocket fan-out -------------------------------------------------

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self.listeners.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.listeners.discard(q)

    def broadcast(self, msg: dict) -> None:
        for q in list(self.listeners):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass  # slow browser: it gets the next update
