"""Simulated printers for KFM_DEMO=true: same interface as Moonraker, no network.
Prints progress in fast motion, temperatures follow their targets."""

import io
import random
import time

from .moonraker import ACTIONS, Offline, PrinterError

SEED = [
    {"name": "Voron 2.4 350", "url": "http://voron.local"},
    {"name": "RatRig V-Core 3", "url": "http://vcore.local:7125"},
    {"name": "Ender 3 V2", "url": "http://ender.local"},
    {"name": "SV06 Werkstatt", "url": "http://sv06-offline.local"},
]

FILES = [
    ("benchy_0.2mm_PLA_1h12m.gcode", 4320, 3.8),
    ("gridfinity_base_3x3_PETG.gcode", 9100, 11.5),
    ("cable_clip_x8_PLA.gcode", 1450, 1.2),
    ("voron_stealthburner_ABS.gcode", 18200, 21.0),
    ("calibration/flow_cube_20mm.gcode", 1800, 1.6),
]
SPEEDUP = 12  # simulated seconds per real second

_state: dict[int, dict] = {}


def _svg(title: str, sub: str, hue: int, pct: float | None) -> bytes:
    bar = ""
    if pct is not None:
        bar = (f'<rect x="40" y="200" width="240" height="8" rx="4" fill="#00000040"/>'
               f'<rect x="40" y="200" width="{240 * pct:.0f}" height="8" rx="4" fill="#f0773a"/>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 240">'
            f'<defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1">'
            f'<stop offset="0" stop-color="hsl({hue},18%,30%)"/><stop offset="1" stop-color="hsl({hue},14%,14%)"/>'
            f'</linearGradient></defs><rect width="320" height="240" fill="url(#g)"/>'
            f'<rect x="70" y="150" width="180" height="14" fill="#5a524b"/>'
            f'<path d="M130 150 L145 {150 - 60 * (pct or 0.5):.0f} L175 {150 - 60 * (pct or 0.5):.0f} L190 150 Z" fill="#f0773a"/>'
            f'<rect x="60" y="40" width="200" height="10" fill="#3a3430"/>'
            f'<rect x="{110 + 60 * (pct or 0.5):.0f}" y="34" width="24" height="30" rx="3" fill="#c9c1b8"/>'
            f'<text x="12" y="22" font-family="sans-serif" font-size="13" fill="#fbf9f6">{title}</text>'
            f'<text x="12" y="228" font-family="monospace" font-size="11" fill="#e8dfd6">{sub}</text>'
            f'{bar}</svg>').encode()


class DemoMoonraker:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.url = cfg["url"]
        st = _state.setdefault(cfg["id"], self._initial(cfg["id"]))
        self.st = st

    @staticmethod
    def _initial(pid: int) -> dict:
        files = [{"path": p, "size": int(s * 1e5), "modified": time.time() - i * 86400, "est": e}
                 for i, (p, e, s) in enumerate(FILES)]
        st = {"state": "standby", "file": "", "started": 0.0, "done": 0.0, "last": time.time(),
              "ext": [22.0, 0.0], "bed": [21.0, 0.0], "files": files, "history": [], "console": [],
              "homed": "", "offline": False, "message": ""}
        if pid % 4 == 1:
            st.update(state="printing", file=files[1]["path"], done=files[1]["est"] * 0.37,
                      ext=[240.0, 240.0], bed=[80.0, 80.0], homed="xyz")
        elif pid % 4 == 2:
            st.update(state="printing", file=files[0]["path"], done=files[0]["est"] * 0.82,
                      ext=[210.0, 210.0], bed=[60.0, 60.0], homed="xyz")
        elif pid % 4 == 3:
            st.update(state="complete", file=files[2]["path"], done=files[2]["est"])
        else:
            st["offline"] = True
        for j in range(6):
            f = files[(pid + j) % len(files)]
            end = time.time() - (j + 1) * 7200
            st["history"].append({"job_id": f"{pid:02d}{j:04d}", "filename": f["path"],
                                  "status": "completed" if j % 4 else "cancelled",
                                  "start_time": end - f["est"], "end_time": end,
                                  "print_duration": f["est"], "filament_used": f["est"] * 1.1})
        return st

    def _file(self, path: str) -> dict:
        for f in self.st["files"]:
            if f["path"] == path:
                return f
        raise PrinterError("404: file not found")

    def _tick(self) -> None:
        st, now = self.st, time.time()
        dt, st["last"] = (now - st["last"]) * SPEEDUP, now
        if st["state"] == "printing":
            st["done"] += dt
            if st["done"] >= self._file(st["file"])["est"]:
                st["state"] = "complete"
                st["ext"][1] = st["bed"][1] = 0.0
                self._log_job("completed")
        for h in ("ext", "bed"):
            cur, tgt = st[h]
            goal = tgt if tgt > 0 else 22.0
            st[h][0] = round(cur + (goal - cur) * min(1.0, dt / 40) + random.uniform(-0.3, 0.3), 1)

    def _log_job(self, status: str) -> None:
        st = self.st
        st["history"].insert(0, {"job_id": f"{int(time.time())}", "filename": st["file"], "status": status,
                                 "start_time": time.time() - st["done"] / SPEEDUP, "end_time": time.time(),
                                 "print_duration": st["done"], "filament_used": st["done"] * 1.1})

    def _check(self) -> None:
        if self.st["offline"]:
            raise Offline("timed out")

    # --- same interface as Moonraker ---------------------------------------

    async def info(self) -> dict:
        self._check()
        return {"klippy_state": "ready", "moonraker_version": "v0.9.3-demo", "klipper_version": "v0.12.0-demo",
                "hostname": self.url.split("//")[-1].split(":")[0].split(".")[0], "message": ""}

    async def status(self) -> dict:
        self._check()
        self._tick()
        st = self.st
        est = self._file(st["file"])["est"] if st["file"] else 0
        progress = min(1.0, st["done"] / est) if est else 0.0
        heaters = {"extruder": {"temp": st["ext"][0], "target": st["ext"][1], "power": 0.4 if st["ext"][1] else 0},
                   "heater_bed": {"temp": st["bed"][0], "target": st["bed"][1], "power": 0.3 if st["bed"][1] else 0}}
        return {"state": st["state"], "message": st["message"], "filename": st["file"],
                "progress": round(progress, 4), "print_duration": round(st["done"]),
                "total_duration": round(st["done"] * 1.02), "filament_used": round(st["done"] * 1.1),
                "layer": int(progress * 120) if st["file"] else None, "layers": 120 if st["file"] else None,
                "heaters": heaters, "homed_axes": st["homed"], "position": [117.5, 98.2, round(progress * 24, 2)],
                "fan": 1.0 if st["state"] == "printing" else 0.0, "speed_factor": 1.0, "extrude_factor": 1.0,
                "idle": "Printing" if st["state"] == "printing" else "Idle"}

    async def action(self, name: str) -> None:
        self._check()
        if name not in ACTIONS:
            raise PrinterError("unknown action")
        st = self.st
        if name == "pause" and st["state"] == "printing":
            st["state"] = "paused"
        elif name == "resume" and st["state"] == "paused":
            st["state"] = "printing"
        elif name == "cancel" and st["state"] in ("printing", "paused"):
            st["state"] = "cancelled"
            st["ext"][1] = st["bed"][1] = 0.0
            self._log_job("cancelled")
        elif name == "estop":
            st.update(state="error", message="Shutdown due to webhooks request")
            st["ext"][1] = st["bed"][1] = 0.0
            st["homed"] = ""
        elif name in ("firmware_restart", "restart"):
            st.update(state="standby", message="")

    async def gcode(self, script: str) -> None:
        self._check()
        st = self.st
        st["console"].append({"message": script, "time": time.time(), "type": "command"})
        for line in script.upper().splitlines():
            parts = line.split()
            if not parts:
                continue
            if parts[0] == "G28":
                st["homed"] = "xyz"
            elif parts[0] in ("M104", "M109", "M140", "M190"):
                s = next((float(p[1:]) for p in parts if p.startswith("S")), 0.0)
                st["ext" if parts[0] in ("M104", "M109") else "bed"][1] = s
            elif parts[0] == "SET_HEATER_TEMPERATURE":
                heater = next((p.split("=")[1] for p in parts if p.startswith("HEATER=")), "")
                target = next((float(p.split("=")[1]) for p in parts if p.startswith("TARGET=")), 0.0)
                st["bed" if heater == "HEATER_BED" else "ext"][1] = target
        st["console"].append({"message": "ok", "time": time.time(), "type": "response"})

    async def console(self, count: int = 100) -> list[dict]:
        self._check()
        return self.st["console"][-count:]

    async def files(self) -> list[dict]:
        self._check()
        return [{k: f[k] for k in ("path", "size", "modified")} for f in self.st["files"]]

    async def metadata(self, filename: str) -> dict:
        self._check()
        f = self._file(filename)
        return {"filename": filename, "estimated_time": f["est"], "filament_total": f["est"] * 1.1,
                "filament_weight": round(f["est"] / 300, 1), "layer_height": 0.2, "object_height": 24,
                "slicer": "OrcaSlicer", "thumbnail": filename + ".png", "modified": f["modified"], "size": f["size"]}

    async def start(self, filename: str) -> None:
        self._check()
        if self.st["state"] in ("printing", "paused"):
            raise PrinterError("400: Printer is busy")
        self._file(filename)
        self.st.update(state="printing", file=filename, done=0.0, ext=[self.st["ext"][0], 215.0],
                       bed=[self.st["bed"][0], 60.0], homed="xyz", message="")

    async def delete(self, filename: str) -> None:
        self._check()
        self.st["files"] = [f for f in self.st["files"] if f["path"] != filename]

    async def upload(self, filename: str, data: io.BufferedIOBase, start: bool) -> None:
        self._check()
        size = len(data.read())
        self.st["files"] = [f for f in self.st["files"] if f["path"] != filename]
        self.st["files"].insert(0, {"path": filename, "size": size, "modified": time.time(),
                                    "est": max(600, size // 50)})
        if start:
            await self.start(filename)

    async def download(self, path: str, root: str = "gcodes") -> tuple[bytes, str]:
        self._check()
        name = path.removesuffix(".png")
        hue = sum(map(ord, name)) % 360
        return _svg(name.split("/")[-1][:30], "thumbnail", hue, None), "image/svg+xml"

    async def history(self, limit: int = 50) -> list[dict]:
        self._check()
        return self.st["history"][:limit]

    async def webcam_url(self, override: str = "") -> str | None:
        self._check()
        return None if self.cfg["id"] % 4 == 3 else "demo://cam"

    async def snapshot(self, url: str) -> tuple[bytes, str]:
        self._check()
        st = self.st
        est = self._file(st["file"])["est"] if st["file"] else 0
        pct = min(1.0, st["done"] / est) if est and st["state"] in ("printing", "paused") else None
        stamp = time.strftime("%H:%M:%S")
        return _svg(self.cfg["name"], f"{stamp}  {st['state']}", 25 + self.cfg["id"] * 40, pct), "image/svg+xml"
