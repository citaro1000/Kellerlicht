"""MIDI-Eingang: Tasten eines Keyboards (z. B. AKAI LPK25) lösen Funktionen der Show aus.

Gelesen wird ohne Zusatzpaket: unter Linux über die Raw-MIDI-Geräte von ALSA (/dev/snd/midiC*D*),
unter Windows über winmm. Fertige python-rtmidi-Pakete gibt es für Python 3.13 nicht, auf dem Pi
müsste es beim Update erst kompiliert werden.

Ein Thread wartet auf das Gerät und liest es. Wird es abgezogen, verbindet er es nach dem
Einstecken von selbst wieder. Die Funktionen führt immer der asyncio-Loop aus.
"""
from __future__ import annotations

import asyncio
import logging
import os
import queue
import re
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from aiohttp import web

from . import settings
from .parser import ParseError
from .ui_objects import MidiBinding, check_midi_key

if TYPE_CHECKING:
    from .server import App

log = logging.getLogger("kellerlicht")

RETRY_SECONDS = 2.0
AUTO_NAME = "LPK25"      # „auto“ öffnet nur dieses Gerät, um anderen Programmen keines wegzunehmen
COMMANDS = {"group": "Group {}", "preset": "At Preset {}", "macro": "Macro {}",
            "command": "{}"}

Event = tuple[str, int, int]    # ("note" | "cc", Nummer, Wert); Note mit Wert 0 = losgelassen


def decode(status: int, d1: int, d2: int) -> Event | None:
    """Note On/Off und Control Change, egal auf welchem MIDI-Kanal."""
    kind = status & 0xF0
    if kind == 0x90:
        return "note", d1, d2
    if kind == 0x80:
        return "note", d1, 0
    if kind == 0xB0:
        return "cc", d1, d2
    return None


class StreamParser:
    """Zerlegt einen MIDI-Bytestrom, auch mit Running Status und dazwischen gesendeter Clock."""

    def __init__(self) -> None:
        self.status = 0
        self.data: list[int] = []

    def feed(self, raw: bytes) -> list[Event]:
        out = []
        for b in raw:
            if b >= 0xF8:                    # Echtzeit (Clock): darf mitten in einer Nachricht stehen
                continue
            if b >= 0x80:
                self.status = b if b < 0xF0 else 0     # SysEx und Systemnachrichten überspringen
                self.data = []
                continue
            if not self.status:
                continue
            self.data.append(b)
            if len(self.data) == (1 if self.status & 0xF0 in (0xC0, 0xD0) else 2):
                event = decode(self.status, self.data[0], self.data[-1])
                self.data = []
                if event:
                    out.append(event)
        return out


def _unique(names: list[str]) -> list[str]:
    """Gleiche Namen unterscheidbar machen: „LPK25“, „LPK25 #2“."""
    return [n if names[:i].count(n) == 0 else f"{n} #{names[:i].count(n) + 1}" for i, n in enumerate(names)]


# ------------------------------------------------------------------ Linux
class AlsaPort:
    def __init__(self, path: str):
        try:
            self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except PermissionError:
            raise OSError(f"kein Zugriff auf {path}, der Benutzer muss in der Gruppe „audio“ sein") from None
        self.parser = StreamParser()

    def read(self, timeout: float) -> list[Event]:
        import select
        if not select.select([self.fd], [], [], timeout)[0]:
            return []
        raw = os.read(self.fd, 256)
        if not raw:
            raise OSError("Verbindung getrennt")
        return self.parser.feed(raw)

    def close(self) -> None:
        os.close(self.fd)


def _alsa_devices(proc: Path = Path("/proc/asound"), dev: Path = Path("/dev/snd")) -> dict[str, str]:
    found = []
    for info in proc.glob("card[0-9]*/midi[0-9]*"):
        try:
            text = info.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if re.search(r"^Input \d+", text, re.M):    # reine Ausgänge überspringen
            card, device = int(info.parent.name[4:]), int(info.name[4:])
            found.append((card, device, text.splitlines()[0].strip() or info.parent.name))
    found.sort()
    return {name: str(dev / f"midiC{c}D{d}") for (c, d, _), name in zip(found, _unique([f[2] for f in found]))}


# ------------------------------------------------------------------ Windows
if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes as wt

    _PTR = ctypes.c_size_t
    _CALLBACK = ctypes.WINFUNCTYPE(None, wt.HANDLE, wt.UINT, _PTR, _PTR, _PTR)
    _CALLBACK_FUNCTION = 0x30000
    _MIM_CLOSE, _MIM_DATA = 0x3C2, 0x3C3
    _ALLOCATED = 4

    class _Caps(ctypes.Structure):
        _fields_ = [("wMid", wt.WORD), ("wPid", wt.WORD), ("vDriverVersion", wt.UINT),
                    ("szPname", wt.WCHAR * 32), ("dwSupport", wt.DWORD)]

    _winmm = ctypes.WinDLL("winmm")
    _winmm.midiInGetNumDevs.argtypes = []
    _winmm.midiInGetDevCapsW.argtypes = [_PTR, ctypes.POINTER(_Caps), wt.UINT]
    _winmm.midiInOpen.argtypes = [ctypes.POINTER(wt.HANDLE), wt.UINT, _CALLBACK, _PTR, wt.DWORD]
    for _name in ("midiInStart", "midiInReset", "midiInClose"):
        getattr(_winmm, _name).argtypes = [wt.HANDLE]

    def _win_devices() -> dict[str, int]:
        names, ids = [], []
        for i in range(_winmm.midiInGetNumDevs()):
            caps = _Caps()
            if _winmm.midiInGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
                names.append(caps.szPname)
                ids.append(i)
        return dict(zip(_unique(names), ids))

    class WinPort:
        def __init__(self, device: int):
            self.name = next((n for n, i in _win_devices().items() if i == device), None)
            self.events: queue.SimpleQueue = queue.SimpleQueue()
            self.checked = time.monotonic()
            self.handle = wt.HANDLE()
            self._callback = _CALLBACK(self._received)      # Referenz halten, solange das Gerät offen ist
            err = _winmm.midiInOpen(ctypes.byref(self.handle), device, self._callback, 0, _CALLBACK_FUNCTION)
            if err:
                raise OSError("wird schon von einem anderen Programm benutzt" if err == _ALLOCATED
                              else f"lässt sich nicht öffnen (Windows-Fehler {err})")
            err = _winmm.midiInStart(self.handle)
            if err:
                _winmm.midiInClose(self.handle)
                raise OSError(f"lässt sich nicht starten (Windows-Fehler {err})")

        def _received(self, _handle, msg, _instance, p1, _p2) -> None:
            # läuft im Treiber-Thread: nur ablegen, hier sind keine winmm-Aufrufe erlaubt
            if msg == _MIM_DATA:
                self.events.put(decode(p1 & 0xFF, p1 >> 8 & 0x7F, p1 >> 16 & 0x7F))
            elif msg == _MIM_CLOSE:
                self.events.put(OSError("Verbindung getrennt"))

        def read(self, timeout: float) -> list[Event]:
            # Windows meldet das Abziehen nicht zuverlässig, deshalb regelmäßig nachsehen
            if time.monotonic() - self.checked > 1:
                self.checked = time.monotonic()
                if self.name not in _win_devices():
                    raise OSError("Verbindung getrennt")
            try:
                event = self.events.get(timeout=timeout)
            except queue.Empty:
                return []
            if isinstance(event, OSError):
                raise event
            return [event] if event else []

        def close(self) -> None:
            _winmm.midiInReset(self.handle)
            _winmm.midiInClose(self.handle)


def _backend() -> tuple[dict, Callable]:
    if sys.platform == "win32":
        return _win_devices(), WinPort
    if sys.platform == "linux":
        return _alsa_devices(), AlsaPort
    return {}, AlsaPort


def list_devices() -> list[str]:
    return list(_backend()[0])


def open_device(wanted: str) -> tuple[str, "AlsaPort | WinPort"]:
    devices, port = _backend()
    if wanted == "auto":
        name = next((n for n in devices if AUTO_NAME in n.upper()), None)
        if name is None:
            raise OSError("kein LPK25 gefunden")
    elif wanted in devices:
        name = wanted
    else:
        raise OSError(f"{wanted} nicht gefunden")
    try:
        return name, port(devices[name])
    except OSError as e:
        raise OSError(f"{name}: {e.strerror or e}") from e


class MidiInput:
    """Liest ein Gerät im eigenen Thread. on_event(None) meldet, dass die Verbindung weg ist."""

    def __init__(self, device: str, on_event: Callable[[Event | None], None]):
        self.device = device
        self.on_event = on_event
        self.ok = False
        self.status = "wird gesucht"
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="midi", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(3)

    def _set_status(self, ok: bool, text: str) -> None:
        if (ok, text) != (self.ok, self.status):
            log.info("MIDI: %s", text)
        self.ok, self.status = ok, text

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._session()
            except Exception as e:      # abgezogen, belegt, keine Rechte …: später neu versuchen
                self._set_status(False, str(e) or type(e).__name__)
                self._stop.wait(RETRY_SECONDS)

    def _session(self) -> None:
        name, port = open_device(self.device)
        self._set_status(True, name)
        try:
            while not self._stop.is_set():
                for event in port.read(0.2):
                    self.on_event(event)
        finally:
            self.on_event(None)
            port.close()


class MidiControl:
    """Verbindet den MIDI-Eingang mit der Show und dem MIDI-Fenster der Oberfläche."""

    def __init__(self, app: "App"):
        self.app = app
        self.input: MidiInput | None = None
        self.held: dict[str, tuple[int, str] | None] = {}   # gedrückte Taste -> Sequenz und Funktion
        self._queue: asyncio.Queue = asyncio.Queue()

    # ------------------------------------------------------------ Eingang
    def _start(self) -> None:
        cfg = self.app.cfg["midi"]
        if not cfg["enabled"]:
            return
        loop = asyncio.get_running_loop()

        def on_event(event: Event | None) -> None:
            try:
                loop.call_soon_threadsafe(self._received, event)
            except RuntimeError:        # Programm wird gerade beendet
                pass

        self.input = MidiInput(cfg["device"], on_event)

    def close(self) -> None:
        if self.input:
            self.input.close()
            self.input = None

    def _received(self, event: Event | None) -> None:
        if event is None:               # Gerät weg: nichts darf hängen bleiben, z. B. ein Flash
            self._queue.put_nowait(None)
            return
        kind, number, value = event
        self.press(f"{kind}:{number}", value >= 64 if kind == "cc" else value > 0)

    def press(self, key: str, down: bool) -> None:
        self._queue.put_nowait((key, down))

    def show_replaced(self) -> None:
        """Loslassen darf nicht auf eine gleich nummerierte Sequenz der neuen Show wirken."""
        self.held = dict.fromkeys(self.held)

    async def loop(self) -> None:
        self._start()
        while True:
            item = await self._queue.get()
            events = [item] if item else [(key, False) for key in self.held]
            for key, down in events:
                try:
                    await self._handle(key, down)
                except Exception:       # eine fehlerhafte Taste darf die anderen nicht lahmlegen
                    log.exception("Fehler bei MIDI-Taste %s", key)

    async def _handle(self, key: str, down: bool) -> None:
        if down == (key in self.held):  # Wiederholung, z. B. Regler, der mehrere Werte sendet
            return
        if down:
            self.held[key] = None
        action = None if down else self.held.pop(key)
        await self.app.broadcast({"type": "midi_key", "key": key, "down": down})
        show = self.app.show
        binding = show.midi_map.get(key)
        if down and binding and binding.kind in COMMANDS:
            await self.app.run_command(COMMANDS[binding.kind].format(binding.ref))
            return
        try:
            if down and binding:
                # Sequenz merken: Loslassen gilt ihr auch nach einem Seitenwechsel oder neuer Belegung
                number = int(binding.ref)
                seq_no = show.executor_sequence((None, number)) if binding.kind == "executor" else number
                if seq_no not in show.sequences:
                    raise ParseError(f"Sequenz {seq_no} gibt es nicht")
                action = seq_no, binding.function
                self.held[key] = action
            if not action or action[0] not in show.sequences:
                return
            msg, ok = show.press_sequence(*action, down), True
        except ParseError as e:
            msg, ok = str(e), False
        if msg:
            await self.app.broadcast({"type": "result", "cmd": f"MIDI {key}", "ok": ok, "msg": msg})
        await self.app.broadcast({"type": "state", "state": show.state()})

    # ------------------------------------------------------------ Oberfläche
    def message(self) -> dict:
        i = self.input
        return {"type": "midi", "midi": {"ok": i.ok, "text": i.status} if i else None}

    def register(self, app: web.Application) -> None:
        app.router.add_get("/api/midi", self.api_get)
        app.router.add_put("/api/midi", self.api_put)
        app.router.add_put("/api/midi/map/{key}", self.api_put_key)
        app.router.add_delete("/api/midi/map/{key}", self.api_delete_key)

    async def api_get(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True, **self.app.cfg["midi"],
                                  "devices": await asyncio.to_thread(list_devices)})

    async def api_put(self, request: web.Request) -> web.Response:
        body = await request.json()
        enabled, device = body.get("enabled"), body.get("device")
        if not isinstance(enabled, bool) or not isinstance(device, str) or not 1 <= len(device) <= 200:
            return self.app._bad("MIDI-Einstellungen sind ungültig")
        new = {"enabled": enabled, "device": device}
        async with self.app._settings_lock:
            try:
                settings.save(self.app.cfg_path, {"midi": new})
            except (OSError, ValueError) as e:
                return self.app._bad(f"config.json lässt sich nicht speichern: {e}")
            self.app.cfg["midi"] = new
            await asyncio.to_thread(self.close)
            self._start()
        await self.app.broadcast(self.message())
        return await self.api_get(request)

    async def api_put_key(self, request: web.Request) -> web.Response:
        body = await request.json()
        try:
            key = check_midi_key(request.match_info["key"])
            binding = MidiBinding(**body)
        except (ValueError, TypeError) as e:
            return self.app._bad(str(e))
        self.app.show.midi_map[key] = binding
        return await self.app._ui_changed()

    async def api_delete_key(self, request: web.Request) -> web.Response:
        self.app.show.midi_map.pop(request.match_info["key"], None)
        return await self.app._ui_changed()
