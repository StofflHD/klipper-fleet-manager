"""Client for the Moonraker HTTP API of one Klipper printer.

Everything the fleet manager does goes through Moonraker (the API server next to
Klipper that Mainsail and Fluidd use too), so nothing has to be installed on the
printers. Docs: https://moonraker.readthedocs.io/en/latest/web_api/
"""

from pathlib import PurePosixPath
from typing import IO, Any
from urllib.parse import quote, urljoin, urlsplit

import httpx

# Klipper objects polled for the live status
OBJECTS = ("webhooks", "print_stats", "virtual_sdcard", "display_status", "extruder",
           "heater_bed", "toolhead", "fan", "gcode_move", "idle_timeout")

ACTIONS = {
    "pause": "/printer/print/pause",
    "resume": "/printer/print/resume",
    "cancel": "/printer/print/cancel",
    "estop": "/printer/emergency_stop",
    "firmware_restart": "/printer/firmware_restart",
    "restart": "/printer/restart",
}


class PrinterError(Exception):
    """Moonraker answered, but with an error (message from Moonraker)."""


class Offline(Exception):
    """Moonraker can't be reached."""


def normalize_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if not url:
        raise ValueError("empty URL")
    if "://" not in url:
        url = "http://" + url
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("URL must be http(s)://host[:port]")
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"


def web_ui_url(url: str) -> str:
    """Fluidd/Mainsail: port 80 of the printer (nginx), Moonraker itself often on 7125."""
    p = urlsplit(url)
    return f"{p.scheme}://{p.hostname}/"


def _num(v: Any, digits: int = 1) -> float | None:
    return round(float(v), digits) if isinstance(v, (int, float)) else None


class Moonraker:
    def __init__(self, url: str, api_key: str, client: httpx.AsyncClient, timeout: float = 5.0):
        self.url = normalize_url(url)
        self.api_key = api_key
        self.client = client
        self.timeout = timeout

    # --- transport ---------------------------------------------------------

    def _headers(self) -> dict:
        return {"X-Api-Key": self.api_key} if self.api_key else {}

    async def _request(self, method: str, path: str, *, timeout: float | None = None, **kw) -> Any:
        try:
            r = await self.client.request(method, self.url + path, headers=self._headers(),
                                          timeout=timeout or self.timeout, **kw)
        except (httpx.TransportError, OSError) as err:
            raise Offline(str(err) or type(err).__name__) from None
        if r.status_code >= 400:
            try:
                msg = r.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                msg = r.text[:200] or r.reason_phrase
            if r.status_code in (401, 403):
                msg = f"{msg} (API key?)"
            raise PrinterError(f"{r.status_code}: {msg}")
        try:
            return r.json().get("result")
        except ValueError:
            raise PrinterError("no JSON answer - is this a Moonraker URL?") from None

    async def get(self, path: str, **params) -> Any:
        return await self._request("GET", path, params=params or None)

    async def post(self, path: str, **params) -> Any:
        return await self._request("POST", path, params=params or None)

    # --- status ------------------------------------------------------------

    async def info(self) -> dict:
        server = await self.get("/server/info")
        try:
            printer = await self.get("/printer/info")
        except PrinterError:
            printer = {}
        return {
            "klippy_state": server.get("klippy_state"),
            "moonraker_version": server.get("moonraker_version"),
            "klipper_version": printer.get("software_version"),
            "hostname": printer.get("hostname"),
            "message": printer.get("state_message", ""),
        }

    async def status(self) -> dict:
        """Live status in one flat dict (see Fleet / the web UI)."""
        try:
            res = await self.get("/printer/objects/query", **{o: "" for o in OBJECTS})
        except PrinterError:
            # Moonraker is up, Klipper is not (disconnected, shutdown, startup)
            info = await self.info()
            state = info["klippy_state"] or "error"
            return {"state": "error" if state == "disconnected" else state,
                    "message": info["message"] or f"Klipper: {state}"}
        s = res.get("status", {})
        web, ps = s.get("webhooks", {}), s.get("print_stats", {})
        klippy = web.get("state", "ready")
        state = (ps.get("state") or "standby") if klippy == "ready" else klippy
        sd, disp = s.get("virtual_sdcard", {}), s.get("display_status", {})
        progress = sd.get("progress") or disp.get("progress") or 0.0
        info = ps.get("info") or {}
        th, fan, gm = s.get("toolhead", {}), s.get("fan", {}), s.get("gcode_move", {})
        heaters = {}
        for name in ("extruder", "heater_bed"):
            h = s.get(name)
            if h:
                heaters[name] = {"temp": _num(h.get("temperature")), "target": _num(h.get("target")),
                                 "power": _num(h.get("power"), 2)}
        return {
            "state": state,
            "message": web.get("state_message", "") if klippy != "ready" else (ps.get("message") or disp.get("message") or ""),
            "filename": ps.get("filename") or "",
            "progress": round(float(progress), 4),
            "print_duration": _num(ps.get("print_duration"), 0),
            "total_duration": _num(ps.get("total_duration"), 0),
            "filament_used": _num(ps.get("filament_used"), 0),
            "layer": info.get("current_layer"),
            "layers": info.get("total_layer"),
            "heaters": heaters,
            "homed_axes": th.get("homed_axes", ""),
            "position": [_num(v, 2) for v in (th.get("position") or [])[:3]],
            "fan": _num(fan.get("speed"), 2),
            "speed_factor": _num(gm.get("speed_factor"), 2),
            "extrude_factor": _num(gm.get("extrude_factor"), 2),
            "idle": (s.get("idle_timeout") or {}).get("state"),
        }

    # --- control -----------------------------------------------------------

    async def action(self, name: str) -> None:
        await self.post(ACTIONS[name])

    async def gcode(self, script: str) -> None:
        # long moves (G28, heating with M109) can take minutes; Moonraker answers when done
        await self._request("POST", "/printer/gcode/script", params={"script": script}, timeout=600)

    async def console(self, count: int = 100) -> list[dict]:
        res = await self.get("/server/gcode_store", count=count)
        return res.get("gcode_store", [])

    # --- files -------------------------------------------------------------

    async def files(self) -> list[dict]:
        res = await self.get("/server/files/list", root="gcodes")
        return sorted(({"path": f["path"], "size": f.get("size", 0), "modified": f.get("modified", 0)}
                       for f in res or [] if f.get("path", "").lower().endswith((".gcode", ".g", ".gco", ".bgcode"))),
                      key=lambda f: -f["modified"])

    async def metadata(self, filename: str) -> dict:
        m = await self.get("/server/files/metadata", filename=filename)
        thumbs = sorted(m.get("thumbnails") or [], key=lambda t: t.get("width", 0) * t.get("height", 0))
        thumb = None
        if thumbs:
            # relative_path is relative to the folder of the G-code file
            folder = PurePosixPath(filename).parent
            thumb = str(folder / thumbs[-1]["relative_path"]) if str(folder) != "." else thumbs[-1]["relative_path"]
        return {
            "filename": filename,
            "estimated_time": m.get("estimated_time"),
            "filament_total": m.get("filament_total"),
            "filament_weight": m.get("filament_weight_total"),
            "layer_height": m.get("layer_height"),
            "object_height": m.get("object_height"),
            "slicer": m.get("slicer"),
            "thumbnail": thumb,
            "modified": m.get("modified"),
            "size": m.get("size"),
        }

    async def start(self, filename: str) -> None:
        await self.post("/printer/print/start", filename=filename)

    async def delete(self, filename: str) -> None:
        await self._request("DELETE", "/server/files/gcodes/" + quote(filename))

    async def upload(self, filename: str, data: IO[bytes], start: bool) -> None:
        files = {"file": (filename, data, "application/octet-stream")}
        form = {"root": "gcodes", "print": "true" if start else "false"}
        await self._request("POST", "/server/files/upload", files=files, data=form, timeout=900)

    async def download(self, path: str, root: str = "gcodes") -> tuple[bytes, str]:
        try:
            r = await self.client.get(f"{self.url}/server/files/{root}/{quote(path)}",
                                      headers=self._headers(), timeout=self.timeout)
        except (httpx.TransportError, OSError) as err:
            raise Offline(str(err)) from None
        if r.status_code >= 400:
            raise PrinterError(f"{r.status_code}")
        return r.content, r.headers.get("content-type", "application/octet-stream")

    # --- history -----------------------------------------------------------

    async def history(self, limit: int = 50) -> list[dict]:
        res = await self.get("/server/history/list", limit=limit, order="desc")
        return [{
            "job_id": j.get("job_id"),
            "filename": j.get("filename"),
            "status": j.get("status"),
            "start_time": j.get("start_time"),
            "end_time": j.get("end_time"),
            "print_duration": _num(j.get("print_duration"), 0),
            "filament_used": _num(j.get("filament_used"), 0),
        } for j in (res or {}).get("jobs", [])]

    # --- webcam ------------------------------------------------------------

    async def webcam_url(self, override: str = "") -> str | None:
        """Snapshot URL: the override, else the first enabled webcam configured in Moonraker
        (Mainsail/Fluidd settings). Relative URLs live on the web server of the printer
        (port 80, nginx of Mainsail/Fluidd), not on Moonraker's port."""
        url = override.strip()
        if not url:
            res = await self.get("/server/webcams/list")
            cams = [c for c in (res or {}).get("webcams", []) if c.get("enabled", True)]
            if not cams:
                cams = await self._fluidd_cameras()
            if not cams:
                return None
            url = cams[0].get("snapshot_url") or ""
            if not url:
                stream = cams[0].get("stream_url") or ""
                url = stream.replace("action=stream", "action=snapshot") if "action=stream" in stream else ""
            if not url:
                return None
        p = urlsplit(self.url)
        return urljoin(f"{p.scheme}://{p.hostname}/", url)

    async def _fluidd_cameras(self) -> list[dict]:
        """Older Fluidd versions keep their cameras in Moonraker's database (namespace
        "fluidd", key "cameras") instead of the webcams API."""
        try:
            res = await self.get("/server/database/item", namespace="fluidd", key="cameras")
        except PrinterError:
            return []
        value = (res or {}).get("value") or {}
        cams = value.get("cameras", value) if isinstance(value, dict) else value
        if isinstance(cams, dict):
            cams = list(cams.values())
        return [{"snapshot_url": c.get("snapshot_url") or c.get("snapshotUrl") or "",
                 "stream_url": c.get("url") or c.get("stream_url") or ""}
                for c in cams or [] if isinstance(c, dict) and c.get("enabled", True)]

    async def snapshot(self, url: str) -> tuple[bytes, str]:
        try:
            r = await self.client.get(url, timeout=self.timeout)
        except (httpx.TransportError, OSError) as err:
            raise Offline(str(err)) from None
        if r.status_code >= 400:
            raise PrinterError(f"webcam: {r.status_code}")
        ctype = r.headers.get("content-type", "image/jpeg").split(";")[0]
        if not ctype.startswith("image/"):
            raise PrinterError("webcam: not an image")
        return r.content, ctype


def eta(status: dict, meta: dict | None) -> float | None:
    """Remaining seconds: mean of the slicer estimate and the progress-based guess."""
    if status.get("state") not in ("printing", "paused"):
        return None
    done, progress = status.get("print_duration") or 0, status.get("progress") or 0
    guesses = []
    if meta and meta.get("estimated_time"):
        guesses.append(max(0.0, meta["estimated_time"] - done))
    if progress > 0.02 and done > 60:
        guesses.append(max(0.0, done / progress - done))
    return round(sum(guesses) / len(guesses)) if guesses else None

