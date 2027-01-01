"""Fernzugriff übers Internet: Anmeldung mit Passwort und verschlüsselter Tunnel.

Die normale Oberfläche im Heimnetz bleibt ohne Passwort, nimmt aber nichts aus dem Internet an. Für den Fernzugriff
gibt es einen zweiten Zugang auf 127.0.0.1, der immer eine Anmeldung verlangt. Nur auf ihn zeigt der Tunnel:
entweder cloudflared, das KellerLicht selbst lädt und startet, oder ein eigener (z. B. Tailscale Funnel).
Am Router wird kein Port geöffnet.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import ipaddress
import logging
import os
import platform
import re
import secrets
import subprocess
import sys
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Optional
from urllib.parse import quote, urlsplit

import aiohttp
from aiohttp import web

from . import settings
from .update import UpdateError, _download

if TYPE_CHECKING:
    from .server import App

log = logging.getLogger("kellerlicht")

MODES = ("off", "link", "own")
COOKIE = "kl_remote"
SESSION_SECONDS = 30 * 86400
MIN_PASSWORD, MAX_PASSWORD = 10, 200
FAIL_WINDOW, MAX_FAILS = 15 * 60, 5            # je Absender
CLOUDFLARED_API = "https://api.github.com/repos/cloudflare/cloudflared/releases/latest"
MAX_AGE = 90 * 86400                           # danach beim Start eine neue cloudflared-Version holen
FORWARDED = ("X-Forwarded-For", "X-Forwarded-Host", "Forwarded", "CF-Connecting-IP")
LINK = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com")
CSP = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"

LOGIN_PAGE = """<!DOCTYPE html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>KellerLicht – Anmelden</title><style>
body { margin:0; min-height:100vh; display:grid; place-items:center; background:#000; color:#e8e8ea;
       font:16px "Roboto Condensed","Arial Narrow",system-ui,sans-serif; }
form { width:min(340px, 90vw); box-sizing:border-box; padding:20px; background:#111113; border:1px solid #2c2c31; }
h1 { margin:0 0 16px; font-size:18px; letter-spacing:1.5px; color:#ffb400; }
input, button { width:100%; box-sizing:border-box; padding:12px; font:inherit; border-radius:2px; }
input { margin:6px 0 12px; background:#050506; color:#e8e8ea; border:1px solid #3a3a40; }
button { background:#1d3d1d; color:#6cf06c; border:1px solid #3c8a3c; font-weight:700; cursor:pointer; }
p { margin:0 0 12px; color:#ff6b6b; }
</style></head><body><form method="post" action="/login?next=%NEXT%"><h1>KELLERLICHT</h1>%ERROR%
<label>Passwort<input type="password" name="password" autocomplete="current-password" autofocus required></label>
<button>Anmelden</button></form></body></html>"""


# ------------------------------------------------------------ Passwort und Anmeldung
def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt${salt.hex()}${_scrypt(password, salt).hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        kind, salt, want = stored.split("$")
        return kind == "scrypt" and hmac.compare_digest(_scrypt(password, bytes.fromhex(salt)), bytes.fromhex(want))
    except ValueError:
        return False


def _sign(expires: str, stored: str) -> str:
    return hmac.new(stored.encode(), b"kellerlicht-session:" + expires.encode(), hashlib.sha256).hexdigest()


def make_session(stored: str) -> str:
    """Signiert mit dem Passwort-Hash: gilt auch nach einem Neustart, ein neues Passwort meldet alle ab."""
    expires = str(int(time.time()) + SESSION_SECONDS)
    return f"{expires}.{_sign(expires, stored)}"


def valid_session(cookie: str, stored: str) -> bool:
    expires, _, signature = cookie.partition(".")
    if not stored or not re.fullmatch(r"[0-9]{1,12}", expires) or not re.fullmatch(r"[0-9a-f]{64}", signature):
        return False
    return hmac.compare_digest(signature, _sign(expires, stored)) and int(expires) > time.time()


def from_internet(request: web.Request) -> bool:
    """Kommt die Anfrage nicht direkt aus dem eigenen Netz? Auch ein Tunnel auf den falschen Port zählt dazu."""
    if any(h in request.headers for h in FORWARDED):
        return True
    try:
        peer = ipaddress.ip_address((request.remote or "").split("%")[0])
        peer = getattr(peer, "ipv4_mapped", None) or peer
        if not peer.is_global:
            return False
        own = ipaddress.ip_address(request.transport.get_extra_info("sockname")[0].split("%")[0])
        own = getattr(own, "ipv4_mapped", None) or own
        # Im Heimnetz haben Geräte auch öffentliche IPv6-Adressen, dann aber alle dasselbe Präfix
        return own not in ipaddress.ip_network((peer, 24 if peer.version == 4 else 64), strict=False)
    except (ValueError, AttributeError, TypeError, IndexError):
        return True


class Outbox:
    """Warteschlange je Fernzugriff: Ein langsames Handynetz darf die Oberflächen im Keller nicht aufhalten."""

    def __init__(self, ws: web.WebSocketResponse):
        self.ws = ws
        self.queue: deque[str] = deque()
        self.state: Optional[str] = None       # nur der neueste Zustand zählt
        self.last = ""
        self.wake = asyncio.Event()
        self.task = asyncio.create_task(self._run())

    def put(self, data: str, is_state: bool) -> None:
        if is_state:
            if data == self.last:
                self.state = None
                return
            self.state = data
        else:
            self.queue.append(data)
        self.wake.set()

    async def _run(self) -> None:
        try:
            while True:
                await self.wake.wait()
                self.wake.clear()
                while self.queue or self.state is not None:
                    if len(self.queue) > 500:      # hängt zu weit zurück, die Seite verbindet sich neu
                        await self.ws.close()
                        return
                    if self.queue:
                        data = self.queue.popleft()
                    else:
                        data, self.state = self.state, None
                        self.last = data
                    await self.ws.send_str(data)
        except (ConnectionError, RuntimeError):
            pass


# ------------------------------------------------------------ cloudflared
def cloudflared_asset(system: str = sys.platform, machine: str = "") -> str:
    machine = (machine or platform.machine()).lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64", "armv7l": "armhf",
            "armv6l": "arm", "i386": "386", "i686": "386", "x86": "386"}.get(machine)
    if system == "win32" and arch:
        return f"cloudflared-windows-{'386' if arch == '386' else 'amd64'}.exe"
    if system.startswith("linux") and arch:
        return f"cloudflared-linux-{arch}"
    raise UpdateError("Für diesen Rechner gibt es kein passendes cloudflared. Bitte „Eigener Tunnel“ benutzen")


class Tunnel:
    """Lädt cloudflared, hält es am Laufen und liest den öffentlichen Link aus seiner Ausgabe."""

    def __init__(self, folder: Path, port: int, report):
        self.folder, self.port = folder, port
        self.report = report                   # async (ok, text, url)
        self.api_url = CLOUDFLARED_API
        self.exe = folder / ("cloudflared.exe" if sys.platform == "win32" else "cloudflared")
        self.proc: Optional[asyncio.subprocess.Process] = None

    async def _fetch(self) -> None:
        name = cloudflared_asset()
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20), trust_env=True,
                                             headers={"User-Agent": "KellerLicht"}) as s, s.get(self.api_url) as r:
                if r.status != 200:
                    raise UpdateError(f"GitHub antwortet mit HTTP {r.status}")
                data = await r.json(content_type=None)
            asset = next(a for a in data["assets"] if a["name"] == name)
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = self.exe.with_name(self.exe.name + ".tmp")
            try:
                await _download(asset["browser_download_url"], asset.get("digest") or "", asset.get("size") or 0, tmp,
                                lambda percent: self.report(False, f"lädt cloudflared … {percent} %", ""))
                tmp.chmod(0o755)
                os.replace(tmp, self.exe)
            finally:
                tmp.unlink(missing_ok=True)
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise UpdateError("cloudflared lässt sich nicht laden. Hat dieser Rechner Internet?") from None
        except (KeyError, TypeError, ValueError, StopIteration):
            raise UpdateError("Unerwartete Antwort von GitHub") from None

    async def _prepare(self) -> None:
        if self.exe.exists() and time.time() - self.exe.stat().st_mtime < MAX_AGE:
            return
        try:
            await self._fetch()
        except (UpdateError, OSError) as e:
            if not self.exe.exists():
                raise
            log.warning("cloudflared nicht aktualisiert, benutze die vorhandene Version: %s", e)

    def command(self) -> list[str]:
        # Eigene Konfiguration, sonst stört eine vorhandene ~/.cloudflared/config.yml
        cfg = self.folder / "cloudflared.yml"
        cfg.write_text("no-autoupdate: true\n", encoding="utf-8")
        return [str(self.exe), "tunnel", "--config", str(cfg), "--no-autoupdate",
                "--url", f"http://127.0.0.1:{self.port}"]

    async def run(self) -> None:
        pause = 5
        while True:
            started = time.monotonic()
            try:
                await self.report(False, "wird aufgebaut …", "")
                await self._prepare()
                error = await self._session()
            except (UpdateError, OSError) as e:
                error = str(e) or type(e).__name__
            if time.monotonic() - started > 300:
                pause = 5
            log.warning("Fernzugriff: %s", error)
            await self.report(False, f"{error} – neuer Versuch in {pause} s", "")
            await asyncio.sleep(pause)
            pause = min(pause * 2, 300)

    async def _session(self) -> str:
        """Ein Lauf von cloudflared, liefert den Grund für das Ende."""
        self.proc = proc = await asyncio.create_subprocess_exec(
            *self.command(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        url, connected, error = "", False, "Der Tunnel wurde beendet"
        try:
            async for raw in proc.stderr:
                line = raw.decode("utf-8", "replace").strip()
                if "Tunnel not found" in line:     # Link nach längerem Ausfall verfallen, neuen holen
                    return "Der Link ist abgelaufen"
                if m := LINK.search(line):
                    url = m[0]
                elif "Registered tunnel connection" in line:
                    connected = True
                elif "Unregistered tunnel connection" in line or "Retrying connection" in line:
                    connected = False
                elif " ERR " in line:
                    error = "cloudflared: " + line.split(" ERR ", 1)[1][:200]
                    continue
                else:
                    continue
                if url:
                    await self.report(connected, "verbunden" if connected else "wird verbunden …", url)
            return error
        finally:
            await self._stop(proc)

    @staticmethod
    async def _stop(proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), 3)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
            except ProcessLookupError:
                pass


# ------------------------------------------------------------ Fernzugriff
class Remote:
    def __init__(self, app: "App", base: Path):
        self.app = app
        self.folder = base / "tools"
        self.status = {"ok": False, "text": "aus", "url": ""}
        self.outboxes: dict[web.WebSocketResponse, Outbox] = {}
        self._runner: Optional[web.AppRunner] = None
        self._task: Optional[asyncio.Task] = None
        self._fails: dict[str, list[float]] = {}
        self._live: set[asyncio.Transport] = set()       # offene WebSockets über den Fernzugriff
        self._login = asyncio.Lock()
        self._waiting = 0

    @property
    def cfg(self) -> dict:
        return self.app.cfg["remote"]

    # -------------------------------------------------------- Ein und Aus
    async def start(self) -> None:
        mode, port = self.cfg["mode"], self.cfg["port"]
        if mode not in MODES or mode == "off":
            await self._report(False, "aus", "")
            return
        if not self.cfg["password"]:
            await self._report(False, "Kein Passwort gesetzt", "")
            return
        runner = web.AppRunner(self.app.make_app(remote=True), access_log=None, shutdown_timeout=2)
        try:
            await runner.setup()
            await web.TCPSite(runner, "127.0.0.1", port).start()
        except OSError as e:
            await runner.cleanup()
            await self._report(False, f"Port {port} ist nicht nutzbar: {e.strerror}", "")
            return
        self._runner = runner
        if mode == "own":
            await self._report(True, f"bereit für den Tunnel auf Port {port}", self.cfg["address"])
        else:
            self._task = asyncio.create_task(Tunnel(self.folder, port, self._report).run())

    async def stop(self, _app: Optional[web.Application] = None) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        await self.disconnect()
        if self._runner:
            runner, self._runner = self._runner, None
            await runner.cleanup()

    async def disconnect(self) -> None:
        for ws in list(self.outboxes):
            await ws.close()
        for transport in list(self._live):     # auch Verbindungen anderer Seiten, z. B. der Bedienseite
            transport.close()

    async def _report(self, ok: bool, text: str, url: str) -> None:
        new = {"ok": ok, "text": text, "url": url}
        if new != self.status:
            self.status = new
            if url and ok:
                log.info("Fernzugriff: %s", url)
            await self.app.broadcast({"type": "remote", "status": new})

    def add_client(self, ws: web.WebSocketResponse) -> None:
        self.outboxes[ws] = Outbox(ws)

    def remove_client(self, ws: web.WebSocketResponse) -> None:
        box = self.outboxes.pop(ws, None)
        if box:
            box.task.cancel()

    # -------------------------------------------------------- Zugangskontrolle
    @web.middleware
    async def guard_local(self, request: web.Request, handler) -> web.StreamResponse:
        """Die Oberfläche ohne Passwort ist nur für das eigene Netz."""
        if from_internet(request):
            return web.Response(status=403, text="Dieser Zugang ist nur für das Heimnetz. Ein Tunnel muss auf "
                                f"http://127.0.0.1:{self.cfg['port']} zeigen (Einstellungen → Fernzugriff).")
        return await handler(request)

    @web.middleware
    async def guard_remote(self, request: web.Request, handler) -> web.StreamResponse:
        request["remote"] = True
        upgrade = request.headers.get("Upgrade", "").lower() == "websocket"
        if (upgrade or request.method not in ("GET", "HEAD")) and not self._same_site(request):
            return web.json_response({"ok": False, "msg": "Anfrage von fremder Seite abgelehnt"}, status=403)
        if request.path == "/login":
            if request.method != "POST":
                raise web.HTTPSeeOther("/")
            return await self._do_login(request)
        if not valid_session(request.cookies.get(COOKIE, ""), self.cfg["password"]):
            if request.method == "GET" and not upgrade and "text/html" in request.headers.get("Accept", ""):
                return self._login_page(request.path_qs)
            return web.json_response({"ok": False, "msg": "Bitte neu anmelden"}, status=401)
        if request.path == "/logout" and request.method == "POST":
            res = web.json_response({"ok": True})
            res.del_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="Lax")
            return res
        if not upgrade or request.transport is None:
            return await handler(request)
        transport = request.transport
        self._live.add(transport)
        try:
            return await handler(request)
        finally:
            self._live.discard(transport)

    def _same_site(self, request: web.Request) -> bool:
        origin = request.headers.get("Origin")
        if origin is None:      # kein Browser, das Cookie ist trotzdem nötig
            return True
        host = urlsplit(origin).netloc.lower()
        allowed = {request.host.lower(), request.headers.get("X-Forwarded-Host", "").lower(),
                   urlsplit(self.cfg["address"]).netloc.lower()}
        return bool(host) and host in allowed

    @staticmethod
    async def prepare_response(request: web.Request, response: web.StreamResponse) -> None:
        static = request.path.startswith("/static/")
        response.headers["Cache-Control"] = "private, no-cache" if static else "private, no-store"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Robots-Tag"] = "noindex"

    @staticmethod
    def _login_page(target: str, error: str = "", status: int = 401) -> web.Response:
        text = LOGIN_PAGE.replace("%NEXT%", quote(target, safe="/")).replace(
            "%ERROR%", f"<p role=\"alert\">{html.escape(error)}</p>" if error else "")
        return web.Response(text=text, content_type="text/html", status=status,
                            headers={"Content-Security-Policy": CSP})

    @staticmethod
    def _sender(request: web.Request) -> str:
        """Adresse hinter dem Tunnel. Nur der letzte Eintrag stammt vom Tunnel, die davor kann jeder erfinden."""
        text = request.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
        try:
            ip = ipaddress.ip_address(text)
        except ValueError:
            return "?"
        return str(ip) if ip.version == 4 else str(ipaddress.ip_network((ip, 64), strict=False))

    async def _do_login(self, request: web.Request) -> web.Response:
        target = request.query.get("next", "/")
        if not re.fullmatch(r"/(?![/\\])[^\\\x00-\x20]*", target):    # nie auf eine fremde Seite weiterleiten
            target = "/"
        if request.content_length is None or request.content_length > 4096:
            return self._login_page(target, "Ungültige Anfrage", 400)
        password = str((await request.post()).get("password", ""))
        sender = self._sender(request)
        if self._waiting >= 5:
            return self._login_page(target, "Gerade zu viele Anmeldungen. Bitte kurz warten.", 429)
        self._waiting += 1
        try:
            async with self._login:             # nacheinander, damit Durchprobieren auch verteilt langsam bleibt
                old = time.monotonic() - FAIL_WINDOW
                self._fails = {k: t for k, v in self._fails.items() if (t := [x for x in v if x > old])}
                if len(self._fails.get(sender, [])) >= MAX_FAILS:
                    return self._login_page(target, "Zu viele Fehlversuche. Bitte in 15 Minuten noch einmal.", 429)
                stored = self.cfg["password"]
                if not await asyncio.to_thread(check_password, password[:MAX_PASSWORD], stored):
                    self._fails.setdefault(sender, []).append(time.monotonic())
                    log.warning("Fernzugriff: falsches Passwort von %s", sender)
                    await asyncio.sleep(3 if sum(map(len, self._fails.values())) > 30 else 0.5)
                    return self._login_page(target, "Das Passwort stimmt nicht.")
                self._fails.pop(sender, None)
        finally:
            self._waiting -= 1
        res = web.Response(status=303, headers={"Location": target})
        res.set_cookie(COOKIE, make_session(stored), max_age=SESSION_SECONDS, path="/",
                       secure=True, httponly=True, samesite="Lax")
        return res

    # -------------------------------------------------------- Einstellungen
    def _message(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "mode": self.cfg["mode"], "port": self.cfg["port"],
                                  "address": self.cfg["address"], "has_password": bool(self.cfg["password"]),
                                  "remote": bool(request.get("remote")), "status": self.status})

    async def api_get(self, request: web.Request) -> web.Response:
        return self._message(request)

    async def api_put(self, request: web.Request) -> web.Response:
        if request.get("remote"):    # wer ein fremdes Handy in die Hand bekommt, soll niemanden aussperren können
            return web.json_response({"ok": False, "msg": "Den Fernzugriff kann man nur im Heimnetz ändern"}, status=403)
        try:
            body = await request.json()
            mode, password, address = (str(body.get(k) or "") for k in ("mode", "password", "address"))
        except (ValueError, AttributeError):
            return self.app._bad("Ungültige Anfrage")
        address = address.strip().rstrip("/")
        if mode not in MODES:
            return self.app._bad("Unbekannte Art des Fernzugriffs")
        if password and not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
            return self.app._bad(f"Das Passwort braucht mindestens {MIN_PASSWORD} Zeichen")
        if address and not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d{1,5})?", address):
            return self.app._bad("Adresse bitte so angeben: https://kellerpi.beispiel.ts.net")
        async with self.app._settings_lock:
            if mode != "off" and not (password or self.cfg["password"]):
                return self.app._bad("Bitte zuerst ein Passwort eintragen")
            new = {**self.cfg, "mode": mode, "address": address}
            if password:
                new["password"] = await asyncio.to_thread(hash_password, password)
            try:
                settings.save(self.app.cfg_path, {"remote": new})
            except (OSError, ValueError) as e:
                return self.app._bad(f"config.json lässt sich nicht speichern: {e}")
            old = dict(self.cfg)
            self.cfg.update(new)
            if new["password"] != old["password"]:
                await self.disconnect()
            if (new["mode"], new["address"]) != (old["mode"], old["address"]) or not self._runner:
                await self.stop()
                await self.start()
        return self._message(request)

    def register(self, app: web.Application) -> None:
        app.router.add_get("/api/remote", self.api_get)
        app.router.add_put("/api/remote", self.api_put)
