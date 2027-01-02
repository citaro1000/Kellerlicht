"""Webserver (Commandbox + Layout-View) und DMX-Ausgabeschleife."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import sys
import tempfile
import time
import traceback
import uuid
from pathlib import Path
from urllib.parse import quote

from aiohttp import ClientSession, web, WSMsgType

from . import settings
from .engine import Show
from .fixtures import Library, safe_filename
from .parser import SHOW_ACTIONS, ParseError, parse
from .remote import Remote
from .shows_api import ShowsApi
from .ma3_transfer import Ma3Api
from .sequence_edit import SequenceApi
from .importers.ma3xml import import_ma3_xml
from .importers.mvr import import_mvr
from .midi import MidiControl
from .output.sacn import SacnSender
from .output.fx5 import Fx5Dmx, found_names
from .output.usb_dmx import UsbDmx, UsbWorker
from .panel import PAGE, PanelControl, tap_gap
from .ui_objects import Layout, View, parse_macro_text
from .update import UpdateError, Updater, current_build

log = logging.getLogger("kellerlicht")
STATIC = Path(__file__).parent / "web" / "static"
OUTPUT_KEYS = {"sacn": "sacn", "uart": "uart", "usb": "usb_dmx", "fx5": "fx5"}   # Ausgang -> Abschnitt in config.json
TASKS = web.AppKey("tasks", list)

DEFAULT_CONFIG = {
    "http_port": 8080,
    "fps": 44,
    "sacn": {"enabled": True, "source_name": "KellerLicht", "unicast": {}, "bind_ip": "", "priority": 100},
    "uart": {"enabled": False, "device": "/dev/ttyAMA0", "universe": 1},
    "usb_dmx": {"enabled": False, "device": "auto", "type": "auto", "universe": 1},
    "fx5": {"enabled": False, "universe": 1},
    "midi": {"enabled": True, "device": "auto"},
    "updates": {"check": True},
    "remote": {"mode": "off", "port": 8081, "address": "", "password": ""},
    "library": "library",
    "show_file": "show.json",
    "shows": "shows",
    "network": {"discovery": True, "name": "", "discovery_port": 45680},
}


def load_config(path: Path) -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if path.exists():
        user = json.loads(path.read_text(encoding="utf-8-sig"))
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    return cfg


class App:
    def __init__(self, cfg: dict, base: Path, cfg_path: Path | None = None, port: int | None = None):
        self.cfg = cfg
        self.cfg_path = cfg_path or base / "config.json"
        self.start_port = cfg["http_port"]
        self.library = Library(base / cfg["library"])
        self.show = Show(self.library, base / cfg["show_file"])
        self.shows = ShowsApi(self, base, port or cfg["http_port"])
        self.ma3 = Ma3Api(self)
        self.sequences = SequenceApi(self)
        self.clients: set[web.WebSocketResponse] = set()
        self._aborted: set[str] = set()            # schon gemeldete Geräte, siehe loop_error
        self.history: list[dict] = []
        self._last_ui = ""
        self.updater = Updater(self.broadcast, cfg["updates"]["check"], base)
        self.midi = MidiControl(self)
        self.panel = PanelControl(self)
        self.outputs = []                          # (Art, Universum oder None = alle, Sender)
        self.output_errors: dict[str, str] = {}    # Art -> Fehler beim Öffnen oder Senden
        self._universes: set[int] = set()          # gepatchte Universen im letzten Bild
        self.usb: UsbDmx | None = None
        self._cid = str(uuid.uuid4())              # bleibt gleich, damit sACN-Empfänger eine Quelle sehen
        self._settings_lock = asyncio.Lock()
        self.remote = Remote(self, base)
        for kind in OUTPUT_KEYS:
            self._open_output(kind)

    # -------------------------------------------------------- Ausgänge
    def _open_output(self, kind: str) -> None:
        c = self.cfg[OUTPUT_KEYS[kind]]
        self.output_errors.pop(kind, None)
        if not c["enabled"]:
            return
        universe = c.get("universe")
        try:
            if kind == "sacn":
                out = SacnSender(c["source_name"], cid=self._cid,
                                 unicast={int(k): v for k, v in c["unicast"].items()},
                                 bind_ip=c["bind_ip"], priority=c["priority"])
            elif kind == "uart":
                from .output.uart_dmx import UartDmx
                out = UartDmx(c["device"])
            elif kind == "fx5":
                out = Fx5Dmx()
            else:
                out = self.usb = UsbDmx(c["device"], c["type"])
        except Exception as e:     # z. B. Netzwerkkarte oder Anschluss fehlt: Rest trotzdem starten
            self._output_failed(kind, e)
            return
        self.outputs.append((kind, universe, out))

    async def _reopen_output(self, kind: str) -> None:
        old = next((o for o in self.outputs if o[0] == kind), None)
        if old:
            self.outputs.remove(old)
            if kind == "usb":
                self.usb = None
            await asyncio.to_thread(old[2].close)   # wartet beim USB-Interface auf dessen Thread
        self._open_output(kind)
        if old and kind == "sacn" and self.outputs and self.outputs[-1][0] == "sacn":
            self.outputs[-1][2].seq = old[2].seq    # sonst verwerfen Empfänger die ersten Pakete

    def _output_failed(self, kind: str, e: Exception) -> None:
        text = str(e) or type(e).__name__
        if self.output_errors.get(kind) != text:
            log.error("Ausgang %s: %s", kind, text)
        self.output_errors[kind] = text

    def output_status(self) -> dict:
        """Je Ausgang None (aus) oder {ok, text}."""
        res: dict = {}
        for kind, key in OUTPUT_KEYS.items():
            out = next((o for k, _, o in self.outputs if k == kind), None)
            if not self.cfg[key]["enabled"]:
                res[kind] = None
            elif kind in self.output_errors:
                res[kind] = {"ok": False, "text": self.output_errors[kind]}
            elif out is None:
                res[kind] = {"ok": False, "text": "wird gestartet"}
            elif isinstance(out, UsbWorker):
                res[kind] = {"ok": out.ok, "text": out.status}
            elif kind == "sacn" and out.failed:
                uni, text = min(out.failed.items())
                res[kind] = {"ok": False, "text": f"Universum {uni}: {text}"}
            else:
                res[kind] = {"ok": True, "text": "sendet"}
            universe = self.cfg[key].get("universe")
            if res[kind] and res[kind]["ok"] and universe and self._universes and universe not in self._universes:
                # Ohne Hinweis sähe alles richtig aus: Das Interface sendet, aber nur Nullen
                res[kind]["text"] += f", aber im Universum {universe} ist nichts gepatcht"
        return res

    def replace_show(self, show: Show) -> None:
        """Andere Show in Betrieb nehmen. Universes, die sie nicht benutzt, werden dunkel."""
        gone = self.show.render().keys() - show.render().keys()
        self.midi.show_replaced()
        self.panel.show_replaced()
        self.show = show
        for kind, only_uni, out in self.outputs:
            try:
                for uni in gone:
                    if only_uni is None or only_uni == uni:
                        out.send(uni, bytearray(512))
            except Exception as e:
                self._output_failed(kind, e)

    # -------------------------------------------------------- DMX-Schleife
    async def dmx_loop(self) -> None:
        nxt = time.monotonic()
        while True:
            frames = self.show.render()
            self._universes = set(frames)
            for kind, only_uni, out in list(self.outputs):
                try:
                    for uni, data in frames.items():
                        if only_uni is None or only_uni == uni:
                            out.send(uni, data)
                    self.output_errors.pop(kind, None)
                except Exception as e:     # ein defekter Ausgang darf die anderen nicht anhalten
                    self._output_failed(kind, e)
            nxt += 1.0 / self.cfg["fps"]
            delay = nxt - time.monotonic()
            if delay < -1:
                nxt = time.monotonic()
            await asyncio.sleep(max(0.0, delay))

    def usb_message(self) -> dict:
        status = self.output_status()
        return {"type": "usb", "usb": status["usb"], "outputs": status}

    async def state_loop(self) -> None:
        last_usb = last_midi = None
        while True:
            await asyncio.sleep(0.1)
            usb = self.usb_message()
            if usb != last_usb:
                last_usb = usb
                await self.broadcast(usb)
            midi = self.midi.message()
            if midi != last_midi:
                last_midi = midi
                await self.broadcast(midi)
            await self.panel.update()
            if self.clients:
                await self.broadcast({"type": "state", "state": self.show.state()})

    async def broadcast(self, msg: dict) -> None:
        data = json.dumps(msg)
        for ws in list(self.clients):
            if box := self.remote.outboxes.get(ws):   # Fernzugriff: nie auf das Internet warten
                box.put(data, msg["type"] == "state")
                continue
            try:
                await ws.send_str(data)
            except ConnectionError:
                self.clients.discard(ws)

    def loop_error(self, loop: asyncio.AbstractEventLoop, context: dict) -> None:
        """Fehler aus der Ereignisschleife ins Log. Ein harmloser wird nur einmal je Gerät und in einer Zeile gemeldet:
        Hat das Gerät die Verbindung schon abgebrochen, stolpert Python unter Windows beim Schließen des Sockets darüber
        (WinError 10054, github.com/python/cpython/issues/160429)."""
        e = context.get("exception")
        if isinstance(e, ConnectionError) and e.__traceback__:
            *_, (frame, _) = traceback.walk_tb(e.__traceback__)
            if frame.f_code.co_name == "_call_connection_lost":      # nur der Socket selbst, kein Fehler aus unserem Code
                peer = str((frame.f_locals["self"].get_extra_info("peername") or ["unbekannt"])[0])
                if peer not in self._aborted:
                    self._aborted.add(peer)
                    log.warning("Gerät %s hat eine Verbindung abgebrochen. Das ist harmlos und wird bis zum nächsten "
                                "Start nicht noch einmal gemeldet", peer)
                return
        loop.default_exception_handler(context)

    # -------------------------------------------------------- HTTP
    async def ws_handler(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20, compress=False)   # siehe panel.py: Safari in iOS 15
        await ws.prepare(request)
        if request.get("remote"):
            self.remote.add_client(ws)
        self.clients.add(ws)
        held: dict[tuple[int, int], bool] = {}     # gedrückte Executor-Tasten
        try:
            try:
                await ws.send_str(json.dumps({"type": "history", "history": self.history[-100:]}))
                await ws.send_str(json.dumps({"type": "state", "state": self.show.state()}))
                await ws.send_str(json.dumps({"type": "ui", "ui": self.show.ui_data()}))
                await ws.send_str(json.dumps(self.usb_message()))
                await ws.send_str(json.dumps(self.midi.message()))
                await ws.send_str(json.dumps(self.shows.message()))
                await ws.send_str(json.dumps({"type": "update", "update": self.updater.status()}))
            except ConnectionError:          # Seite schon wieder zu oder neu geladen
                return ws
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                req = json.loads(msg.data)
                if "cmd" in req:
                    await self.run_command(req["cmd"])
                elif "grandmaster" in req:
                    self.show.grandmaster = max(0.0, min(100.0, float(req["grandmaster"])))
                elif "speed_tap" in req:
                    try:
                        self.show.speed(int(req["speed_tap"]["number"])).tap(tap_gap(req["speed_tap"].get("gap")))
                    except (ParseError, KeyError, TypeError, ValueError):
                        pass
                elif "speed" in req:     # Tempo-Regler, solange er gezogen wird. Gespeichert wird beim Loslassen per Befehl
                    try:
                        self.show.speed(int(req["speed"]["number"])).set_bpm(float(req["speed"]["bpm"]))
                    except (ParseError, KeyError, TypeError, ValueError):
                        pass
                elif "exec_button" in req:   # Taste gedrückt/losgelassen (für Temp/Flash/Swap)
                    b = req["exec_button"]
                    try:
                        key = int(b["number"]), int(b["button"])
                        held.pop(key, None)
                        if b["down"]:
                            held[key] = True
                        msg = self.show.exec_button(int(b["number"]), int(b["button"]), bool(b["down"]))
                        if msg:
                            await self.broadcast({"type": "result", "cmd": f"Executor {b['number']}",
                                                  "ok": True, "msg": msg})
                    except ParseError as e:
                        await self.broadcast({"type": "result", "cmd": f"Executor {b['number']}",
                                              "ok": False, "msg": str(e)})
                    await self.broadcast({"type": "state", "state": self.show.state()})
                elif "midi_key" in req:      # „Ausprobieren“ im MIDI-Fenster
                    k = req["midi_key"]
                    self.midi.press(str(k["key"]), bool(k["down"]))
                elif "executor" in req:  # Executor-Fader der aktuellen Seite
                    try:
                        seq = self.show.seq(self.show.executor_sequence((None, int(req["executor"]["number"]))))
                        seq.master = max(0.0, min(100.0, float(req["executor"]["value"])))
                    except ParseError:
                        pass
                elif "encoder" in req:  # Encoder-Leiste: Attribut der Auswahl, ohne Eintrag in der Historie
                    e = req["encoder"]
                    try:
                        self.show.encoder(str(e["attribute"]),
                                          value=float(e["value"]) if e.get("value") is not None else None,
                                          delta=float(e["delta"]) if e.get("delta") is not None else None)
                    except (ParseError, KeyError, TypeError, ValueError):
                        pass
                    await self.broadcast({"type": "state", "state": self.show.state()})
                elif "master" in req:   # Fader einer Sequenz, ohne Eintrag in der Historie
                    seq = self.show.seq(int(req["master"]["sequence"]))
                    seq.master = max(0.0, min(100.0, float(req["master"]["value"])))
        finally:
            self.clients.discard(ws)
            self.remote.remove_client(ws)
            for number, button in held:      # Verbindung weg, während Flash gehalten wurde: loslassen
                try:
                    self.show.exec_button(number, button, False)
                except ParseError:
                    pass
        return ws

    async def run_command(self, line: str) -> dict:
        line = line.strip()
        if not line:
            return {}
        try:
            cmd = parse(line)
            msg = await self.shows.command(cmd) if cmd.action in SHOW_ACTIONS else self.show.execute(line)
            entry = {"cmd": line, "ok": True, "msg": msg}
        except ParseError as e:
            entry = {"cmd": line, "ok": False, "msg": str(e)}
        except Exception as e:  # nie den Server sterben lassen
            log.exception("Fehler bei Befehl %r", line)
            entry = {"cmd": line, "ok": False, "msg": f"Interner Fehler: {e}"}
        self.history.append(entry)
        await self.broadcast({"type": "result", **entry})
        await self.broadcast({"type": "state", "state": self.show.state()})
        ui = json.dumps(self.show.ui_data())
        if ui != self._last_ui:           # z. B. Makro per Befehl gespeichert
            self._last_ui = ui
            await self.broadcast({"type": "ui", "ui": self.show.ui_data()})
        return entry

    async def api_cmd(self, request: web.Request) -> web.Response:
        body = await request.json()
        return web.json_response(await self.run_command(body.get("cmd", "")))

    async def api_library(self, request: web.Request) -> web.Response:
        return web.json_response({
            "types": [t.to_dict() for t in self.library.types.values()],
            "errors": self.library.errors,
        })

    async def api_library_upload(self, request: web.Request) -> web.Response:
        reader = await request.multipart()
        added, failed = [], {}
        async for part in reader:
            if not part.filename or not part.filename.lower().endswith(".gdtf"):
                continue
            dest = self.library.folder / safe_filename(part.filename)
            dest.write_bytes(await part.read(decode=False))
            t = self.library.add_file(dest)
            if t:
                added.append(t.name)
            else:
                failed[dest.name] = self.library.errors.get(dest.name, "?")
                dest.unlink(missing_ok=True)
        return web.json_response({"added": added, "failed": failed})

    async def _import_upload(self, request: web.Request, suffix: str, label: str, func) -> web.Response:
        reader = await request.multipart()
        part = await reader.next()
        if part is None or not (part.filename or "").lower().endswith(suffix):
            return web.json_response({"ok": False, "msg": f"Bitte eine {suffix}-Datei senden"}, status=400)
        tmp = self.library.folder / f"_upload{suffix}"
        tmp.write_bytes(await part.read(decode=False))
        try:
            res = func(self.show, tmp)
        except Exception as e:
            return web.json_response({"ok": False, "msg": f"{label} fehlgeschlagen: {e}"})
        finally:
            tmp.unlink(missing_ok=True)
        entry = {"cmd": f"{label} {part.filename}", "ok": True, "msg": res.summary()}
        self.history.append(entry)
        await self.broadcast({"type": "result", **entry})
        await self.broadcast({"type": "state", "state": self.show.state()})
        return web.json_response({**entry, "warnings": res.warnings})

    async def api_import_mvr(self, request: web.Request) -> web.Response:
        return await self._import_upload(request, ".mvr", "MVR-Import", import_mvr)

    async def api_import_ma3(self, request: web.Request) -> web.Response:
        return await self._import_upload(request, ".xml", "MA3-Import", import_ma3_xml)

    # -------------------------------------------------------- Layouts, Views, Makros
    async def _ui_changed(self) -> web.Response:
        self.show.save()
        await self.broadcast({"type": "ui", "ui": self.show.ui_data()})
        await self.broadcast({"type": "state", "state": self.show.state()})
        return web.json_response({"ok": True})

    @staticmethod
    def _bad(msg: str) -> web.Response:
        return web.json_response({"ok": False, "msg": msg}, status=400)

    async def api_ui(self, request: web.Request) -> web.Response:
        return web.json_response(self.show.ui_data())

    async def api_put_layout(self, request: web.Request) -> web.Response:
        n = int(request.match_info["n"])
        try:
            self.show.layouts[n] = Layout.from_dict({**await request.json(), "number": n})
        except (ValueError, TypeError, KeyError) as e:
            return self._bad(f"Layout ungültig: {e}")
        return await self._ui_changed()

    async def api_delete_layout(self, request: web.Request) -> web.Response:
        n = int(request.match_info["n"])
        self.show.layouts.pop(n, None)
        for v in [v for v in self.show.views.values() if v.main == f"layout:{n}"]:
            v.main = "fixtures"
        return await self._ui_changed()

    async def api_put_view(self, request: web.Request) -> web.Response:
        n = int(request.match_info["n"])
        body = await request.json()
        try:
            self.show.views[n] = View(n, body.get("label", ""), body.get("main", "fixtures"))
        except ValueError as e:
            return self._bad(str(e))
        return await self._ui_changed()

    async def api_delete_view(self, request: web.Request) -> web.Response:
        self.show.views.pop(int(request.match_info["n"]), None)
        return await self._ui_changed()

    async def api_put_macro(self, request: web.Request) -> web.Response:
        n = int(request.match_info["n"])
        body = await request.json()
        lines = body.get("lines")
        lines = parse_macro_text(lines) if isinstance(lines, str) else [str(x) for x in (lines or [])]
        self.show.set_macro(n, lines, body.get("label", ""), body.get("color", ""))
        return await self._ui_changed()

    async def api_delete_macro(self, request: web.Request) -> web.Response:
        self.show.macros.pop(int(request.match_info["n"]), None)
        return await self._ui_changed()

    async def api_put_exec_buttons(self, request: web.Request) -> web.Response:
        n = int(request.match_info["n"])
        body = await request.json()
        try:
            self.show.set_exec_functions(n, body.get("functions", []))
        except ParseError as e:
            return self._bad(str(e))
        return await self._ui_changed()

    # -------------------------------------------------------- Updates
    async def api_update(self, request: web.Request) -> web.Response:
        return web.json_response(self.updater.status())

    async def api_update_check(self, request: web.Request) -> web.Response:
        await self.updater.check()
        return web.json_response(self.updater.status())

    async def api_update_cancel(self, request: web.Request) -> web.Response:
        try:
            await self.updater.cancel()
        except UpdateError as e:
            return self._bad(str(e))
        return web.json_response({"ok": True})

    async def api_update_test(self, request: web.Request) -> web.Response:
        """Testversion von main starten ({"run": true}) oder zurück zur installierten Version ({"run": false})."""
        if request.content_type != "application/json":
            return self._bad("JSON erwartet")
        try:
            if (await request.json()).get("run"):
                self.updater.start_test()
            else:
                self.updater.leave_test()
        except UpdateError as e:
            return self._bad(str(e))
        return web.json_response({"ok": True})

    async def api_update_install(self, request: web.Request) -> web.Response:
        if request.content_type != "application/json":   # fremde Webseiten können so kein Update auslösen
            return self._bad("JSON erwartet")
        try:
            self.updater.start_install((await request.json()).get("version", ""))
        except UpdateError as e:
            return self._bad(str(e))
        return web.json_response({"ok": True})
    # -------------------------------------------------------- Einstellungen
    async def _settings_response(self) -> web.Response:
        ports, networks, fx5 = await asyncio.gather(asyncio.to_thread(settings.serial_ports),
                                                    asyncio.to_thread(settings.networks),
                                                    asyncio.to_thread(found_names))
        return web.json_response({
            "ok": True,
            "settings": {k: self.cfg[k] for k in settings.EDITABLE},
            "outputs": self.output_status(),
            "ports": ports,
            "networks": networks,
            "fx5": fx5,
            "restart": self.cfg["http_port"] != self.start_port,
            "windows": sys.platform == "win32",
            "files": {"config": str(self.cfg_path), "show": str(self.show.show_file),
                      "library": str(self.library.folder)},
        })

    async def api_settings(self, request: web.Request) -> web.Response:
        return await self._settings_response()

    async def api_put_settings(self, request: web.Request) -> web.Response:
        async with self._settings_lock:
            try:
                new = settings.merge(self.cfg, await request.json())
                if new["http_port"] not in (self.cfg["http_port"], self.start_port):
                    settings.check_port(new["http_port"])
                settings.save(self.cfg_path, new)
            except settings.SettingsError as e:
                return web.json_response({"ok": False, "msg": str(e), "field": e.field}, status=400)
            except (OSError, ValueError) as e:
                return self._bad(f"config.json lässt sich nicht speichern: {e}")
            old = {k: self.cfg[k] for k in new}
            self.cfg.update(new)
            for kind, key in OUTPUT_KEYS.items():   # unveränderte Ausgänge laufen ohne Lücke weiter
                if old[key] != new[key] or kind in self.output_errors:
                    await self._reopen_output(kind)
        return await self._settings_response()

    async def index(self, request: web.Request) -> web.Response:
        return self.html_page("index.html")

    def html_page(self, name: str) -> web.Response:
        # Version an den Adressen: Nach einem Update holt jeder Browser die neuen Dateien
        html = (STATIC / name).read_text(encoding="utf-8")
        version = quote(self.updater.build.get("version") or "0")
        html = re.sub(r'"(/static/[^"?]+)"', rf'"\1?v={version}"', html)
        return web.Response(text=html, content_type="text/html")

    @staticmethod
    async def _no_stale_ui(request: web.Request, response: web.StreamResponse) -> None:
        """Browser muss vor dem Benutzen gespeicherter Seiten und Skripte nachfragen."""
        if request.path in ("/", PAGE) or request.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"

    def make_app(self, remote: bool = False) -> web.Application:
        """remote: Zugang für den Tunnel, gleiche Seiten, aber nur nach Anmeldung."""
        guard = self.remote.guard_remote if remote else self.remote.guard_local
        app = web.Application(client_max_size=50 * 1024 * 1024, middlewares=[guard])
        app.router.add_get("/", self.index)
        self.remote.register(app)
        app.router.add_get("/ws", self.ws_handler)
        app.router.add_post("/api/cmd", self.api_cmd)
        app.router.add_get("/api/library", self.api_library)
        app.router.add_post("/api/library", self.api_library_upload)
        app.router.add_post("/api/import/mvr", self.api_import_mvr)
        app.router.add_post("/api/import/ma3", self.api_import_ma3)
        app.router.add_get("/api/ui", self.api_ui)
        app.router.add_put(r"/api/layouts/{n:\d+}", self.api_put_layout)
        app.router.add_delete(r"/api/layouts/{n:\d+}", self.api_delete_layout)
        app.router.add_put(r"/api/views/{n:\d+}", self.api_put_view)
        app.router.add_delete(r"/api/views/{n:\d+}", self.api_delete_view)
        app.router.add_put(r"/api/macros/{n:\d+}", self.api_put_macro)
        app.router.add_delete(r"/api/macros/{n:\d+}", self.api_delete_macro)
        app.router.add_put(r"/api/executors/{n:\d+}/buttons", self.api_put_exec_buttons)
        self.shows.register(app)
        self.ma3.register(app)
        self.sequences.register(app)
        self.midi.register(app)
        self.panel.register(app)
        app.router.add_get("/api/update", self.api_update)
        app.router.add_post("/api/update/check", self.api_update_check)
        app.router.add_post("/api/update/install", self.api_update_install)
        app.router.add_post("/api/update/cancel", self.api_update_cancel)
        app.router.add_post("/api/update/test", self.api_update_test)
        app.router.add_get("/api/settings", self.api_settings)
        app.router.add_put("/api/settings", self.api_put_settings)
        app.router.add_static("/static", STATIC)
        if remote:         # Hintergrundaufgaben laufen schon im Hauptzugang
            app.on_startup.clear()
            app.on_cleanup.clear()
            app.on_response_prepare.append(self.remote.prepare_response)
            return app

        async def start_bg(app):
            asyncio.get_running_loop().set_exception_handler(self.loop_error)
            app[TASKS] = [asyncio.create_task(self.dmx_loop()), asyncio.create_task(self.state_loop()),
                          asyncio.create_task(self.updater.loop()),
                          asyncio.create_task(self.midi.loop()),
                          asyncio.create_task(self.midi.lamp_loop())]
            await self.remote.start()

        async def stop_bg(app):
            for t in app[TASKS]:
                t.cancel()
            await asyncio.to_thread(self.midi.close)
            for _, _, out in self.outputs:
                out.close()

        async def close_clients(app):   # sonst wartet das Beenden bis zu einer Minute auf offene Seiten
            for ws in [*self.clients, *self.panel.clients]:
                await ws.close()

        app.on_response_prepare.append(self._no_stale_ui)
        app.on_startup.append(start_bg)
        app.on_shutdown.append(self.remote.stop)
        app.on_shutdown.append(close_clients)
        app.on_cleanup.append(stop_bg)
        return app


def selftest() -> None:
    """Startet KellerLicht ohne Ausgaben in einem leeren Ordner und ruft die Oberfläche ab (Prüfung vor einem Update)."""
    async def go(folder: Path) -> None:
        cfg = load_config(folder / "config.json")
        for key in (*OUTPUT_KEYS.values(), "midi"):
            cfg[key]["enabled"] = False
        cfg["updates"]["check"] = cfg["network"]["discovery"] = False
        runner = web.AppRunner(App(cfg, folder).make_app())
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]
            async with ClientSession() as session:
                for path in ("/", "/static/app.js", "/api/ui", "/api/settings"):
                    async with session.get(f"http://127.0.0.1:{port}{path}") as r:
                        r.raise_for_status()
        finally:
            await runner.cleanup()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        asyncio.run(go(Path(tmp)))
    print("KellerLicht startet")


def main() -> None:
    ap = argparse.ArgumentParser(description="KellerLicht Lichtsteuerung")
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--port", type=int)
    ap.add_argument("--version", action="version", version=f"KellerLicht {current_build()['version']}")
    ap.add_argument("--selftest", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg_path = Path(args.config).resolve()
    cfg = load_config(cfg_path)
    app = App(cfg, cfg_path.parent, cfg_path, args.port)
    log.info("Ausgaben: %s", ", ".join(k for k, _, _ in app.outputs) or "keine")
    web.run_app(app.make_app(), port=args.port or cfg["http_port"])
    if app.updater.restart:
        app.updater.relaunch()


if __name__ == "__main__":
    main()
