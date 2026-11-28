import asyncio
import logging
import math
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from . import __version__, i18n
from .auth import COOKIE, Auth, write_credentials
from .config import get_settings
from .db import Database
from .fleet import Fleet, Runtime
from .i18n import t
from .moonraker import ACTIONS, Moonraker, Offline, PrinterError, normalize_url

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
PUBLIC = {
    "/login", "/api/login", "/api/auth/state", "/api/i18n", "/favicon.ico",
    "/static/style.css", "/static/login.js", "/static/theme.js", "/static/i18n.js",
    "/static/logo.svg", "/static/favicon.svg",
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        settings = get_settings()
    except ValidationError as err:
        raise RuntimeError(f"invalid configuration: {err}") from None
    db = Database(settings.db_path)
    app.state.auth = Auth(settings.auth_file, settings.secret_file, settings.session_hours)
    if settings.demo:
        if not app.state.auth.configured:
            write_credentials(settings.auth_file, "admin", "demo")
            log.warning("demo mode: created login admin / demo")
        if not db.printers():
            from .demo import SEED

            for p in SEED:
                db.add(p)
    if settings.auth_disabled:
        log.warning("KFM_AUTH_DISABLED=true - the web UI is open to everyone who can reach it")
    elif not app.state.auth.configured:
        log.warning("no login configured - set one with: venv/bin/python -m app.passwd")
    app.state.fleet = Fleet(settings, db)
    await app.state.fleet.start()
    yield
    await app.state.fleet.stop()


app = FastAPI(title="Klipper Fleet Manager", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

_ASSET = re.compile(r'((?:href|src)="/static/[\w.-]+\.(?:css|js|svg|png))"')


def _page(name: str) -> HTMLResponse:
    """?v=<version> on CSS/JS links, so no cache mixes a new page with old assets."""
    html = (STATIC / name).read_text(encoding="utf-8")
    return HTMLResponse(_ASSET.sub(lambda m: f'{m.group(1)}?v={__version__}"', html))


def fleet() -> Fleet:
    return app.state.fleet


def auth() -> Auth:
    return app.state.auth


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
       "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
SECURITY_HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin"}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    if not request.url.path.startswith(("/docs", "/redoc")):
        response.headers["Content-Security-Policy"] = CSP
    path = request.url.path
    if path in ("/", "/login") or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.middleware("http")
async def require_login(request: Request, call_next):
    path = request.url.path
    # CSRF: other sites can't set custom headers on cross-site requests
    if request.method not in ("GET", "HEAD", "OPTIONS") and path.startswith("/api/"):
        if request.headers.get("x-requested-with") != "kfm":
            return JSONResponse({"detail": "missing X-Requested-With header"}, status_code=403)
    if get_settings().auth_disabled or path in PUBLIC:
        return await call_next(request)
    user = auth().check_token(request.cookies.get(COOKIE))
    if not user:
        if path.startswith("/api/"):
            return JSONResponse({"detail": "not logged in"}, status_code=401)
        return RedirectResponse("/login", status_code=303)
    request.state.user = user
    return await call_next(request)


@app.middleware("http")
async def language(request: Request, call_next):
    i18n.current.set(i18n.match(request.cookies.get("kfm_lang") or request.headers.get("accept-language")))
    return await call_next(request)


# --- login (same scheme as LUM) ---------------------------------------------

@app.get("/api/i18n")
async def translations(lang: str = ""):
    code = i18n.match(lang)
    return {"lang": code, "languages": i18n.languages(), "strings": i18n.merged(code)}


def _set_session(response: JSONResponse, username: str, request: Request) -> None:
    secure = get_settings().cookie_secure or request.url.scheme == "https"
    response.set_cookie(COOKIE, auth().make_token(username), max_age=auth().session_seconds,
                        httponly=True, samesite="strict", secure=secure, path="/")


def _check_lock(ip: str) -> None:
    if wait := auth().locked_for(ip):
        raise HTTPException(429, t("err.locked", count=math.ceil(wait / 60)))


class LoginBody(BaseModel):
    username: str
    password: str


class PasswordBody(BaseModel):
    current: str
    new: str


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return FileResponse(STATIC / "favicon.svg", media_type="image/svg+xml")


@app.get("/login")
async def login_page(request: Request):
    if get_settings().auth_disabled or auth().check_token(request.cookies.get(COOKIE)):
        return RedirectResponse("/", status_code=303)
    return _page("login.html")


@app.get("/api/auth/state")
async def auth_state():
    cfg = get_settings()
    return {"enabled": not cfg.auth_disabled, "configured": auth().configured, "demo": cfg.demo}


@app.post("/api/login")
async def login(body: LoginBody, request: Request):
    ip = client_ip(request)
    _check_lock(ip)
    if not auth().configured:
        raise HTTPException(503, t("err.no_login"))
    if not await asyncio.to_thread(auth().check_password, body.username, body.password):
        auth().record_failure(ip)
        log.warning("failed login for %r from %s", body.username, ip)
        await asyncio.sleep(1)
        raise HTTPException(401, t("err.wrong_login"))
    auth().reset_failures(ip)
    response = JSONResponse({"user": body.username})
    _set_session(response, body.username, request)
    return response


@app.post("/api/logout")
async def logout():
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE, path="/")
    return response


@app.post("/api/password")
async def change_password(body: PasswordBody, request: Request):
    if get_settings().auth_disabled:
        raise HTTPException(409, t("err.auth_disabled"))
    ip, user = client_ip(request), request.state.user
    _check_lock(ip)
    if not await asyncio.to_thread(auth().check_password, user, body.current):
        auth().record_failure(ip)
        await asyncio.sleep(1)
        raise HTTPException(403, t("err.wrong_current"))
    if len(body.new) < 8:
        raise HTTPException(400, t("err.pw_short"))
    await asyncio.to_thread(auth().change_password, body.new)
    response = JSONResponse({"ok": True})
    _set_session(response, user, request)
    return response


# --- pages + overview ---------------------------------------------------------

@app.get("/")
async def index():
    return _page("index.html")


@app.get("/api/status")
async def status(request: Request):
    cfg = get_settings()
    return {"version": __version__, "demo": cfg.demo, "user": getattr(request.state, "user", None),
            "auth_enabled": not cfg.auth_disabled, "notify": fleet().notifier.configured,
            "max_upload_mb": cfg.max_upload_mb}


@app.get("/api/printers")
async def printers():
    return fleet().snapshot()


# --- printer config -------------------------------------------------------------

class PrinterBody(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    url: str = Field(min_length=1, max_length=300)
    api_key: str | None = Field(default=None, max_length=200)  # None = keep the stored one
    webcam: str = Field(default="", max_length=500)


def _clean(body: PrinterBody) -> dict:
    try:
        url = normalize_url(body.url)
    except ValueError:
        raise HTTPException(400, t("err.bad_url")) from None
    webcam = body.webcam.strip()
    if webcam and not re.match(r"^(https?://|/)", webcam):
        raise HTTPException(400, t("err.bad_webcam"))
    data = {"name": body.name.strip(), "url": url, "webcam": webcam}
    if body.api_key is not None:
        data["api_key"] = body.api_key.strip()
    return data


def _rt(pid: int) -> Runtime:
    rt = fleet().get(pid)
    if not rt:
        raise HTTPException(404, t("err.no_printer"))
    return rt


@app.post("/api/printers/test")
async def test_printer(body: PrinterBody):
    """Try the connection before saving: versions + state from Moonraker."""
    data = _clean(body)
    if get_settings().demo:
        return {"ok": True, "info": {"klippy_state": "ready", "moonraker_version": "demo", "hostname": "demo"}}
    mr = Moonraker(data["url"], data.get("api_key", ""), fleet().http, get_settings().request_timeout)
    try:
        return {"ok": True, "info": await mr.info()}
    except Offline as err:
        return {"ok": False, "error": t("err.unreachable", detail=str(err))}
    except PrinterError as err:
        return {"ok": False, "error": str(err)}


@app.post("/api/printers", status_code=201)
async def add_printer(body: PrinterBody):
    data = _clean(body)
    data.setdefault("api_key", "")
    pid = fleet().db.add(data)
    fleet().reload(pid)
    return {"id": pid}


@app.put("/api/printers/{pid}")
async def edit_printer(pid: int, body: PrinterBody):
    _rt(pid)
    fleet().db.update(pid, _clean(body))
    fleet().reload(pid)
    return {"ok": True}


@app.delete("/api/printers/{pid}")
async def delete_printer(pid: int):
    _rt(pid)
    fleet().db.delete(pid)
    fleet().reload(pid)
    return {"ok": True}


class OrderBody(BaseModel):
    ids: list[int]


@app.post("/api/printers/order")
async def reorder(body: OrderBody):
    fleet().db.reorder(body.ids)
    fleet().broadcast({"type": "reload"})
    return {"ok": True}


# --- control ---------------------------------------------------------------------

async def _call(rt: Runtime, coro):
    try:
        result = await coro
    except Offline as err:
        raise HTTPException(502, t("err.unreachable", detail=str(err))) from None
    except PrinterError as err:
        raise HTTPException(502, t("err.printer", detail=str(err))) from None
    fleet().poke(rt.cfg["id"])
    return result


@app.post("/api/printers/{pid}/action/{name}")
async def action(pid: int, name: str):
    rt = _rt(pid)
    if name == "home":
        await _call(rt, rt.client.gcode("G28"))
    elif name in ACTIONS:
        await _call(rt, rt.client.action(name))
    else:
        raise HTTPException(404, "unknown action")
    return {"ok": True}


class FleetActionBody(BaseModel):
    ids: list[int]


@app.post("/api/fleet/action/{name}")
async def fleet_action(name: Literal["pause", "resume", "cancel", "estop"], body: FleetActionBody):
    """The same action on several printers at once; one failure doesn't stop the others."""
    async def one(pid: int):
        rt = fleet().get(pid)
        if not rt:
            return {"id": pid, "ok": False, "error": t("err.no_printer")}
        try:
            await rt.client.action(name)
            fleet().poke(pid)
            return {"id": pid, "ok": True}
        except (Offline, PrinterError) as err:
            return {"id": pid, "ok": False, "error": str(err)}
    return {"results": await asyncio.gather(*(one(p) for p in body.ids))}


class GcodeBody(BaseModel):
    script: str = Field(min_length=1, max_length=10000)


@app.post("/api/printers/{pid}/gcode")
async def gcode(pid: int, body: GcodeBody):
    rt = _rt(pid)
    await _call(rt, rt.client.gcode(body.script))
    return {"ok": True}


@app.get("/api/printers/{pid}/console")
async def console(pid: int, count: int = 100):
    rt = _rt(pid)
    return await _call(rt, rt.client.console(min(max(count, 1), 1000)))


class TempBody(BaseModel):
    heater: Literal["extruder", "heater_bed"]
    target: float = Field(ge=0, le=400)


@app.post("/api/printers/{pid}/temperature")
async def temperature(pid: int, body: TempBody):
    rt = _rt(pid)
    await _call(rt, rt.client.gcode(f"SET_HEATER_TEMPERATURE HEATER={body.heater} TARGET={body.target:g}"))
    return {"ok": True}


class FactorBody(BaseModel):
    kind: Literal["speed", "flow"]
    percent: int = Field(ge=10, le=300)


@app.post("/api/printers/{pid}/factor")
async def factor(pid: int, body: FactorBody):
    rt = _rt(pid)
    await _call(rt, rt.client.gcode(f"{'M220' if body.kind == 'speed' else 'M221'} S{body.percent}"))
    return {"ok": True}


# --- files -------------------------------------------------------------------------

@app.get("/api/printers/{pid}/files")
async def files(pid: int):
    rt = _rt(pid)
    return await _call(rt, rt.client.files())


@app.get("/api/printers/{pid}/metadata")
async def metadata(pid: int, filename: str):
    rt = _rt(pid)
    return await _call(rt, rt.client.metadata(filename))


class FileBody(BaseModel):
    filename: str = Field(min_length=1, max_length=500)


@app.post("/api/printers/{pid}/print")
async def start_print(pid: int, body: FileBody):
    rt = _rt(pid)
    if rt.status.get("state") in ("printing", "paused"):
        raise HTTPException(409, t("err.busy"))
    await _call(rt, rt.client.start(body.filename))
    return {"ok": True}


@app.delete("/api/printers/{pid}/files")
async def delete_file(pid: int, filename: str):
    rt = _rt(pid)
    if rt.status.get("filename") == filename and rt.status.get("state") in ("printing", "paused"):
        raise HTTPException(409, t("err.file_in_use"))
    await _call(rt, rt.client.delete(filename))
    return {"ok": True}


_SAFE_NAME = re.compile(r"^[^\\:*?\"<>|\x00-\x1f]+$")


@app.post("/api/upload")
async def upload(file: UploadFile = File(...), printers: str = Form(...), start: bool = Form(False)):
    """Send one G-code file to several printers at once (optionally start it)."""
    name = (file.filename or "").replace("\\", "/").split("/")[-1].strip()
    if not name or not _SAFE_NAME.match(name) or not name.lower().endswith((".gcode", ".g", ".gco", ".bgcode")):
        raise HTTPException(400, t("err.bad_file"))
    limit = get_settings().max_upload_mb * 1024 * 1024
    if file.size is not None and file.size > limit:
        raise HTTPException(413, t("err.too_big", mb=get_settings().max_upload_mb))
    try:
        ids = [int(x) for x in printers.split(",") if x.strip()]
    except ValueError:
        raise HTTPException(400, "printers: comma separated ids") from None
    if not ids:
        raise HTTPException(400, t("err.no_target"))

    # one after another: they all read the same spooled temp file
    results = []
    for pid in ids:
        rt = fleet().get(pid)
        if not rt:
            results.append({"id": pid, "ok": False, "error": t("err.no_printer")})
            continue
        go = start and rt.status.get("state") not in ("printing", "paused")
        try:
            await file.seek(0)
            await rt.client.upload(name, file.file, go)
            results.append({"id": pid, "ok": True, "started": go,
                            "note": t("upload.busy_not_started") if start and not go else ""})
            fleet().poke(pid)
        except (Offline, PrinterError) as err:
            results.append({"id": pid, "ok": False, "error": str(err)})
    log.info("upload %s -> %s", name, results)
    return {"filename": name, "results": results}


# --- history ---------------------------------------------------------------------

@app.get("/api/printers/{pid}/history")
async def printer_history(pid: int, limit: int = 50):
    rt = _rt(pid)
    return await _call(rt, rt.client.history(min(max(limit, 1), 500)))


@app.get("/api/history")
async def fleet_history(limit: int = 30):
    """The last jobs of every online printer, newest first."""
    async def one(rt: Runtime):
        if not rt.online:
            return []
        try:
            jobs = await rt.client.history(min(max(limit, 1), 200))
        except (Offline, PrinterError):
            return []
        return [{**j, "printer_id": rt.cfg["id"], "printer": rt.cfg["name"]} for j in jobs]
    lists = await asyncio.gather(*(one(rt) for rt in fleet().printers.values()))
    jobs = [j for lst in lists for j in lst]
    return sorted(jobs, key=lambda j: -(j.get("end_time") or j.get("start_time") or 0))[: limit * 3]


# --- images (proxied: the browser may not reach the printers, and CSP stays 'self') ---

_thumb_cache: dict[tuple[int, str], tuple[float, bytes, str]] = {}


def _image(data: bytes, ctype: str, max_age: int) -> Response:
    # SVG from a printer could carry script; the CSP sandbox keeps it inert when opened directly
    headers = {"Cache-Control": f"private, max-age={max_age}", "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'"}
    return Response(data, media_type=ctype, headers=headers)


@app.get("/api/printers/{pid}/webcam")
async def webcam(pid: int):
    rt = _rt(pid)
    try:
        url = await rt.client.webcam_url(rt.cfg["webcam"])
        if not url:
            raise HTTPException(404, t("err.no_webcam"))
        data, ctype = await rt.client.snapshot(url)
    except (Offline, PrinterError) as err:
        raise HTTPException(502, str(err)) from None
    return _image(data, ctype, 0)


@app.get("/api/printers/{pid}/thumbnail")
async def thumbnail(pid: int, filename: str):
    rt = _rt(pid)
    key = (pid, filename)
    hit = _thumb_cache.get(key)
    if hit and hit[0] > time.time() - 600:
        return _image(hit[1], hit[2], 600)
    try:
        meta = await rt.client.metadata(filename)
        if not meta.get("thumbnail"):
            raise HTTPException(404, "no thumbnail")
        data, ctype = await rt.client.download(meta["thumbnail"])
    except (Offline, PrinterError) as err:
        raise HTTPException(502, str(err)) from None
    if len(_thumb_cache) > 500:
        _thumb_cache.clear()
    _thumb_cache[key] = (time.time(), data, ctype)
    return _image(data, ctype, 600)


# --- live updates ----------------------------------------------------------------

def _ws_allowed(ws: WebSocket) -> bool:
    origin = ws.headers.get("origin")
    hosts = {ws.headers.get("host")}
    if forwarded := ws.headers.get("x-forwarded-host"):
        hosts.add(forwarded.split(",")[0].strip())
    if origin and urlparse(origin).netloc not in hosts:
        return False  # cross-site WebSocket hijacking
    return get_settings().auth_disabled or auth().check_token(ws.cookies.get(COOKIE)) is not None


@app.websocket("/ws")
async def ws_updates(ws: WebSocket):
    if not _ws_allowed(ws):
        await ws.close(code=4401)
        return
    await ws.accept()
    q = fleet().subscribe()
    try:
        await ws.send_json({"type": "printers", "data": fleet().snapshot()})
        while True:
            try:
                msg = await asyncio.wait_for(q.get(), 30)
            except asyncio.TimeoutError:
                msg = {"type": "ping"}
            await ws.send_json(msg)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        fleet().unsubscribe(q)
