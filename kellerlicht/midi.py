"""MIDI: Tasten und Fader eines Keyboards (z. B. AKAI LPK25) oder Midicraft-Pults steuern die Show.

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

from . import midicraft, settings
from .parser import ParseError
from .ui_objects import MidiBinding, check_midi_binding, check_midi_key

if TYPE_CHECKING:
    from .server import App

log = logging.getLogger("kellerlicht")

RETRY_SECONDS = 2.0
AUTO_NAME = "LPK25"      # „auto“ öffnet nur dieses Gerät, um anderen Programmen keines wegzunehmen
COMMANDS = {"group": "Group {}", "preset": "At Preset {}", "macro": "Macro {}",
            "command": "{}"}

PULT_NAME = "MIDICRAFT"
LED_SECONDS = 0.1
LEARN_SECONDS = 60.0

Event = tuple[str, int, int, int]    # ("note" | "cc", Nummer, Wert, Kanal 1–16); Note mit Wert 0 = losgelassen
# Gerätename, "auto" (LPK25) oder ("pult", n, Namen): der n-te Midicraft-Anschluss außer den schon benannten
Spec = str | tuple[str, int, tuple[str, ...]]


def decode(status: int, d1: int, d2: int) -> Event | None:
    """Note On/Off und Control Change."""
    kind, channel = status & 0xF0, (status & 0x0F) + 1
    if kind == 0x90:
        return "note", d1, d2, channel
    if kind == 0x80:
        return "note", d1, 0, channel
    if kind == 0xB0:
        return "cc", d1, d2, channel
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
        self.path, self.out = path, None
        self.parser = StreamParser()

    def read(self, timeout: float) -> list[Event]:
        import select
        if not select.select([self.fd], [], [], timeout)[0]:
            return []
        raw = os.read(self.fd, 256)
        if not raw:
            raise OSError("Verbindung getrennt")
        return self.parser.feed(raw)

    def send(self, messages: list[bytes]) -> None:
        if self.out is None:
            self.out = os.open(self.path, os.O_WRONLY | os.O_NONBLOCK)
        os.write(self.out, b"".join(messages))

    def close(self) -> None:
        os.close(self.fd)
        if self.out is not None:
            os.close(self.out)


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
    _winmm.midiOutGetNumDevs.argtypes = []
    _winmm.midiOutGetDevCapsW.argtypes = [_PTR, ctypes.c_void_p, wt.UINT]
    _winmm.midiOutOpen.argtypes = [ctypes.POINTER(wt.HANDLE), wt.UINT, _PTR, _PTR, wt.DWORD]
    _winmm.midiOutShortMsg.argtypes = [wt.HANDLE, wt.DWORD]
    for _name in ("midiInStart", "midiInReset", "midiInClose", "midiOutClose"):
        getattr(_winmm, _name).argtypes = [wt.HANDLE]

    def _win_devices() -> dict[str, int]:
        names, ids = [], []
        for i in range(_winmm.midiInGetNumDevs()):
            caps = _Caps()
            if _winmm.midiInGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
                names.append(caps.szPname)
                ids.append(i)
        return dict(zip(_unique(names), ids))

    class _OutCaps(ctypes.Structure):
        _fields_ = [("wMid", wt.WORD), ("wPid", wt.WORD), ("vDriverVersion", wt.UINT), ("szPname", wt.WCHAR * 32),
                    ("wTechnology", wt.WORD), ("wVoices", wt.WORD), ("wNotes", wt.WORD), ("wChannelMask", wt.WORD),
                    ("dwSupport", wt.DWORD)]

    def _win_outputs(name: str) -> list[int]:
        """Alle Ausgänge mit dem Namen des Eingangs. Bei zwei gleichen Geräten nennt Windows nicht, welcher Ausgang zu
        welchem Eingang gehört, dann bekommen beide die Nachricht und der MIDI-Kanal entscheidet."""
        found = []
        for i in range(_winmm.midiOutGetNumDevs()):
            caps = _OutCaps()
            if _winmm.midiOutGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0 and caps.szPname == name:
                found.append(i)
        return found

    class WinPort:
        def __init__(self, device: int):
            self.name = next((n for n, i in _win_devices().items() if i == device), None)
            self.events: queue.SimpleQueue = queue.SimpleQueue()
            self.checked = time.monotonic()
            self.handle = wt.HANDLE()
            self.outputs: list[wt.HANDLE] | None = None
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

        def send(self, messages: list[bytes]) -> None:
            if self.outputs is None:
                self.outputs = []
                for i in _win_outputs(re.sub(r" #\d+$", "", self.name or "")):
                    handle = wt.HANDLE()
                    if _winmm.midiOutOpen(ctypes.byref(handle), i, 0, 0, 0) == 0:
                        self.outputs.append(handle)
            if not self.outputs:
                raise OSError("kein MIDI-Ausgang zu diesem Gerät")
            for handle in self.outputs:
                for m in messages:
                    _winmm.midiOutShortMsg(handle, int.from_bytes(m, "little"))

        def close(self) -> None:
            for handle in self.outputs or []:
                _winmm.midiOutClose(handle)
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


def open_device(wanted: Spec) -> tuple[str, "AlsaPort | WinPort"]:
    devices, port = _backend()
    if isinstance(wanted, tuple):
        names = [n for n in devices if PULT_NAME in n.upper() and n not in wanted[2]]
        if len(names) <= wanted[1]:
            raise OSError("kein Midicraft-Pult gefunden")
        name = names[wanted[1]]
    elif wanted == "auto":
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

    def __init__(self, device: Spec, on_event: Callable[[Event | None], None]):
        self.device = device
        self.on_event = on_event
        self.ok = False
        self.status = "wird gesucht"
        self.port: "AlsaPort | WinPort | None" = None
        self.session = 0                # zählt Verbindungen: nach dem Einstecken sind die LEDs neu zu setzen
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="midi", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(3)

    def send(self, messages: list[bytes]) -> bool:
        with self._lock:                # nicht während der Port geschlossen wird
            if self.port is None:
                return False
            try:
                self.port.send(messages)
            except OSError as e:
                log.debug("MIDI: %s nimmt keine LED-Werte an: %s", self.status, e)
                return False
            return True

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
        self.port = port
        self.session += 1
        self._set_status(True, name)
        try:
            while not self._stop.is_set():
                for event in port.read(0.2):
                    self.on_event(event)
        finally:
            self.on_event(None)
            with self._lock:
                self.port = None
                port.close()


class MidiControl:
    """Verbindet Keyboard und Pulte mit der Show und dem MIDI-Fenster der Oberfläche."""

    def __init__(self, app: "App"):
        self.app = app
        self.inputs: dict[Spec, MidiInput] = {}
        self.held: dict[str, list[tuple[int, str]] | None] = {}   # gedrückte Taste -> Sequenzen und Funktionen
        self.held_by: dict[str, Spec | None] = {}           # gedrückte Taste -> Gerät, von dem sie kam
        self.values: dict[str, int] = {}                    # letzte Stellung der Fader und Potis, 0–127
        self.heard: dict[str, tuple[Spec | None, int]] = {}       # Pult -> Anschluss und Kanal der letzten Nachricht
        self.lit: dict[str, tuple[object, dict[int, int]]] = {}   # Pult -> Verbindung und gesendete LED-Werte
        self.learn: dict | None = None
        self._pending: set[str] = set()
        self._released: set[str] = set()
        self._queue: asyncio.Queue = asyncio.Queue()
        self.pulte = {m: midicraft.normalize(m, (p if isinstance(p := app.cfg["midi"].get("pulte"), dict) else {}).get(m))
                      for m in midicraft.MODELS}
        self._refresh()

    def _refresh(self) -> None:
        self.signals = {m: midicraft.signals(m, c) for m, c in self.pulte.items()}
        self.lookup = {m: midicraft.lookup(m, c) for m, c in self.pulte.items()}

    # ------------------------------------------------------------ Geräte
    def _wanted(self) -> list[Spec]:
        cfg, out = self.app.cfg["midi"], []
        if cfg["enabled"]:
            out.append(cfg["device"])
        enabled = [p["device"] for p in self.pulte.values() if p["enabled"]]
        named = [d for d in enabled if d != "auto"]
        out = list(dict.fromkeys(out + named))
        taken = tuple(sorted(out))      # kein Anschluss darf doppelt geöffnet werden
        return out + [("pult", i, taken) for i in range(enabled.count("auto"))]

    def _start(self) -> None:
        loop = asyncio.get_running_loop()
        for spec in self._wanted():
            if spec in self.inputs:
                continue

            def on_event(event: Event | None, spec: Spec = spec) -> None:
                try:
                    loop.call_soon_threadsafe(self._received, event, spec)
                except RuntimeError:        # Programm wird gerade beendet
                    pass

            self.inputs[spec] = MidiInput(spec, on_event)

    async def _sync(self) -> None:
        """Nach geänderten Einstellungen: nicht mehr gebrauchte Anschlüsse schließen, neue öffnen."""
        wanted = self._wanted()
        old = [self.inputs.pop(spec) for spec in list(self.inputs) if spec not in wanted]
        for i in old:
            await asyncio.to_thread(i.close)
        self._start()

    def close(self) -> None:
        for model in self.pulte:
            self._lamps_back(model)
        for i in self.inputs.values():
            i.close()
        self.inputs = {}

    def _reaches(self, model: str, spec: Spec | None) -> bool:
        """Kann das Pult an diesem Anschluss hängen?"""
        pult = self.pulte[model]
        if not pult["enabled"] or spec is None:
            return False
        if pult["device"] == "auto":
            return isinstance(spec, tuple) or PULT_NAME in spec.upper()
        return pult["device"] == spec

    # ------------------------------------------------------------ Eingang
    def _received(self, event: Event | None, spec: Spec | None = None) -> None:
        if event is None:               # Gerät weg: nichts darf hängen bleiben, z. B. ein Flash
            self._queue.put_nowait(("gone", spec))
            return
        kind, number, value, channel = event
        signal = f"{kind}:{number}"
        pulte = [m for m in self.pulte if self._reaches(m, spec)]
        if self.learn and self.learn["pult"] in pulte and self._learned(signal, value, channel, spec):
            return
        # ein Pult mit festem Kanal geht vor, mehrere Pulte können an einem Anschluss hängen
        for model in sorted(pulte, key=lambda m: -self.pulte[m]["channel"]):
            if self.pulte[model]["channel"] in (0, channel) and signal in self.lookup[model]:
                self.heard[model] = spec, channel
                key = f"{model}/{self.lookup[model][signal]}"
                if midicraft.is_value(key):
                    self.turn(key, value)
                else:
                    self.press(key, value >= 64 if kind == "cc" else value > 0, spec)
                return
        cfg = self.app.cfg["midi"]
        if spec is None or cfg["enabled"] and spec == cfg["device"]:
            self.press(signal, value >= 64 if kind == "cc" else value > 0, spec)
        elif value:
            self._queue.put_nowait(("unknown", f"{'Note' if kind == 'note' else 'CC'} {number}, Kanal {channel}"))

    def press(self, key: str, down: bool, spec: Spec | None = None) -> None:
        self._queue.put_nowait(("key", key, down, spec, time.monotonic()))

    def turn(self, key: str, value: int) -> None:
        """Fader bewegt. Kommen Werte schneller an, als sie verarbeitet werden, zählt nur der letzte."""
        self.values[key] = value
        if key not in self._pending:
            self._pending.add(key)
            self._queue.put_nowait(("value", key))

    def show_replaced(self) -> None:
        """Loslassen darf nicht auf eine gleich nummerierte Sequenz der neuen Show wirken."""
        self.held = dict.fromkeys(self.held)

    async def loop(self) -> None:
        self._start()
        while True:
            what, *args = await self._queue.get()
            try:
                if what == "key":
                    await self._handle(*args)
                elif what == "value":
                    self._pending.discard(args[0])
                    await self._turned(args[0], self.values[args[0]])
                elif what == "unknown":
                    await self.app.broadcast({"type": "midi_signal", "text": args[0]})
                else:
                    for key in [k for k in self.held if self.held_by.get(k) == args[0]]:
                        await self._handle(key, False)
            except Exception:       # eine fehlerhafte Taste darf die anderen nicht lahmlegen
                log.exception("Fehler bei MIDI-Nachricht %s", args)

    async def _handle(self, key: str, down: bool, spec: Spec | None = None, at: float | None = None) -> None:
        """at: wann die Taste gedrückt wurde, damit Wartezeiten das eingetippte Tempo nicht verfälschen."""
        if down == (key in self.held):  # Wiederholung, z. B. Regler, der mehrere Werte sendet
            return
        if down:
            self.held[key] = None
            self.held_by[key] = spec
        else:
            self._released.add(key)
        held = [] if down else self.held.pop(key) or []
        await self.app.broadcast({"type": "midi_key", "key": key, "down": down})
        binding = self.app.show.midi_map.get(key)
        if down and binding:
            for b in binding.actions:       # der Reihe nach, ein Fehler hält die übrigen nicht auf
                if b.kind in COMMANDS:
                    await self.app.run_command(COMMANDS[b.kind].format(b.ref))
                    continue
                if b.kind == "speed":
                    self.app.show.speed(int(b.ref)).tap(now=at)
                    continue
                if b.kind == "overwrite":
                    try:
                        self.app.show.overwrite_preset(b.source, b.ref)
                    except ParseError as e:
                        await self._result(key, str(e), False)
                    continue
                try:
                    seq_no = self._sequence(b)
                except ParseError as e:
                    await self._result(key, str(e), False)
                    continue
                if b.function == "goto":
                    await self._press(key, seq_no, "goto", True, float(b.cue))
                    continue
                # Sequenz merken: Loslassen gilt ihr auch nach einem Seitenwechsel oder neuer Belegung
                held.append((seq_no, b.function))
                await self._press(key, seq_no, b.function, True)
            self.held[key] = held
        elif not down:
            for action in held:
                await self._press(key, *action, False)
        await self.app.broadcast({"type": "state", "state": self.app.show.state()})

    async def _press(self, key: str, seq_no: int, function: str, down: bool, cue: float | None = None) -> None:
        if seq_no not in self.app.show.sequences:
            return
        try:
            show = self.app.show
            msg = show.press_sequence(seq_no, function, down) if cue is None else show.press_cue(seq_no, function, cue)
            ok = True
        except ParseError as e:
            msg, ok = str(e), False
        if msg:
            await self._result(key, msg, ok)

    async def _result(self, key: str, msg: str, ok: bool) -> None:
        await self.app.broadcast({"type": "result", "cmd": f"MIDI {key}", "ok": ok, "msg": msg})

    def _sequence(self, binding: MidiBinding) -> int:
        show, number = self.app.show, int(binding.ref)
        seq_no = show.executor_sequence((None, number)) if binding.kind == "executor" else number
        if seq_no not in show.sequences:
            raise ParseError(f"Sequenz {seq_no} gibt es nicht")
        return seq_no

    async def _turned(self, key: str, value: int) -> None:
        await self.app.broadcast({"type": "midi_value", "key": key, "value": value})
        binding = self.app.show.midi_map.get(key)
        for b in binding.actions if binding else []:
            self._set_value(b, value)

    def _set_value(self, binding: MidiBinding, value: int) -> None:
        show, percent = self.app.show, round(value / 127 * 100, 1)
        if binding.kind == "grandmaster":
            show.grandmaster = percent
        elif binding.kind == "group":
            if int(binding.ref) in show.groups:
                show.groups[int(binding.ref)].master = percent
        elif binding.kind == "speed":
            show.speed(int(binding.ref)).set_bpm(round(binding.low + (binding.high - binding.low) * value / 127))
        else:
            try:
                seq_no = self._sequence(binding)
                if binding.function == "start":
                    show.fade_sequence(seq_no, percent)
                else:
                    show.sequences[seq_no].master = percent
            except ParseError:          # leerer Executor auf dieser Seite: Fader ohne Wirkung
                pass

    # ------------------------------------------------------------ Anlernen
    def _learned(self, signal: str, value: int, channel: int, spec: Spec | None) -> bool:
        """Nächstes Signal dem gesuchten Element zuordnen. False: normal weiterverarbeiten."""
        learn = self.learn
        if time.monotonic() > learn["until"]:
            self.learn = None
            return False
        if not value:                   # Loslassen muss eine noch laufende Funktion beenden
            return False
        model, element = learn["pult"], learn["todo"][0]
        pult = self.pulte[model]
        if learn["seen"] and channel != learn["channel"]:       # ein anderes Pult am selben Anschluss
            return False
        kind, number = signal.split(":")
        if signal in learn["seen"] or kind == "cc" and f"cc:{int(number) - 32}" in learn["seen"]:
            return True                 # derselbe Fader bewegt sich noch, oder sein Feinwert (14 Bit)
        if learn["setup"]:
            offset = int(number) - midicraft.ELEMENTS[model][element]
            last = max(n for n in midicraft.ELEMENTS[model].values() if n is not None)
            if kind != "note" or not 0 <= offset <= 127 - last:
                learn["text"] = f"Das war {kind} {number} und passt nicht. Bitte nur diese Taste drücken."
                return True
            pult.update(channel=channel, offset=offset, map={})
        else:
            if learn["all"]:
                pult["channel"] = channel
            elif pult["channel"] not in (0, channel):
                learn["text"] = f"Das kam auf Kanal {channel}, eingestellt ist Kanal {pult['channel']}."
                return True
            pult["map"] = {e: s for e, s in pult["map"].items() if s != signal}
            pult["map"][element] = signal
        self.heard[model] = spec, channel
        self.lit.pop(model, None)
        learn.update(channel=channel, text="", until=time.monotonic() + LEARN_SECONDS)
        learn["seen"].add(signal)
        learn["todo"].pop(0)
        if not learn["todo"]:
            self.learn = None
        self._refresh()
        try:
            self._save()
        except (OSError, ValueError) as e:
            log.error("MIDI-Belegung lässt sich nicht speichern: %s", e)
        return True

    def _save(self) -> None:
        self.app.cfg["midi"]["pulte"] = self.pulte
        settings.save(self.app.cfg_path, {"midi": {"pulte": self.pulte}})

    # ------------------------------------------------------------ LEDs
    def _lamp(self, key: str) -> int:
        """Aus = nicht belegt, dunkel = belegt, hell = läuft, ist ausgewählt oder wird gedrückt.
        Bei mehreren Funktionen zählt die erste."""
        show = self.app.show
        b = show.midi_map.get(key)
        if not b:
            return midicraft.LED_OFF
        on = key in self.held
        if b.kind in ("executor", "sequence"):
            try:
                s = show.sequences[self._sequence(b)]
            except ParseError:
                return midicraft.LED_OFF
            shown = show.shown_cue(s)
            on = on or s.flash or (shown == float(b.cue) if b.cue else shown is not None)
        elif b.kind == "group" and int(b.ref) in show.groups:
            fixtures = set(show.groups[int(b.ref)].fixtures)
            on = on or bool(fixtures) and fixtures <= set(show.selection)
        elif b.kind == "overwrite":
            on = on or show.preset_holds(b.source, b.ref)
        return midicraft.COLORS[b.kind] + (midicraft.BRIGHT if on else 0)

    def _lamp_target(self, model: str) -> tuple[list[MidiInput], int]:
        """Anschlüsse und Kanal für die LEDs. Ohne festen Kanal erst bekannt, wenn das Pult etwas gesendet hat."""
        spec, heard = self.heard.get(model, (None, 0))
        ports = [i for s, i in self.inputs.items() if i.ok and self._reaches(model, s)]
        if spec in self.inputs and self.inputs[spec] in ports:
            ports = [self.inputs[spec]]
        return ports, self.pulte[model]["channel"] or heard

    def lamp_messages(self, model: str, sent: dict[int, int]) -> dict[int, int]:
        """Geänderte LED-Werte als Note -> Wert. Note 127 schaltet am Pult die Presets um, sie bleibt tabu."""
        new = {}
        for element, signal in self.signals[model].items():
            kind, number = signal.split(":")
            if element[0] == "b" and kind == "note" and number != "127":
                new[int(number)] = self._lamp(f"{model}/{element}")
        return {n: v for n, v in new.items() if sent.get(n) != v}

    def _lamps(self) -> list[tuple[str, list[MidiInput], object, dict[int, int], list[bytes]]]:
        jobs = []
        for model, pult in self.pulte.items():
            if not pult["enabled"] or not pult["leds"]:
                continue
            ports, channel = self._lamp_target(model)
            if not ports or not channel:
                continue
            link = [(id(i), i.session) for i in ports], channel
            old = self.lit.get(model)
            sent = dict(old[1]) if old and old[0] == link else {}
            for key in self._released:      # das Pult schaltet die LED beim Loslassen womöglich selbst
                m, _, element = key.partition("/")
                if m == model and self.signals[m].get(element, "").startswith("note:"):
                    sent.pop(int(self.signals[m][element][5:]), None)
            changed = self.lamp_messages(model, sent)
            if changed:
                jobs.append((model, ports, link, {**sent, **changed},
                             [bytes([0x8F + channel, n, v]) for n, v in changed.items()]))
        self._released.clear()
        return jobs

    def _lamps_back(self, model: str) -> None:
        """LEDs wieder in der am Pult eingestellten Farbe leuchten lassen."""
        ports, channel = self._lamp_target(model)
        _, sent = self.lit.pop(model, (None, {}))
        if sent and channel:
            for i in ports:
                i.send([bytes([0x8F + channel, n, midicraft.LED_MENU]) for n in sent])

    async def lamp_loop(self) -> None:
        while True:
            await asyncio.sleep(LED_SECONDS)
            try:
                for model, ports, link, state, messages in self._lamps():
                    done = [await asyncio.to_thread(i.send, messages) for i in ports]
                    if any(done):
                        self.lit[model] = link, state
            except Exception:
                log.exception("Fehler bei den LEDs der MIDI-Pulte")
                await asyncio.sleep(RETRY_SECONDS)

    # ------------------------------------------------------------ Oberfläche
    def _pult_status(self, model: str) -> dict:
        pult = self.pulte[model]
        ports = [i for s, i in self.inputs.items() if self._reaches(model, s)]
        best = next((i for i in ports if i.ok), ports[0] if ports else None)
        warn = ""
        for other, p in self.pulte.items():
            if other != model and pult["enabled"] and p["enabled"]:
                same_port = p["device"] == pult["device"] or "auto" in (p["device"], pult["device"])
                if same_port and (p["channel"] == pult["channel"] or 0 in (p["channel"], pult["channel"])):
                    warn = (f"{model.upper()} und {other.upper()} brauchen verschiedene MIDI-Kanäle. Am Pult im Menü "
                            "„Channel“ ändern, danach hier neu einrichten.")
        return {**pult, "ok": bool(best and best.ok), "text": best.status if best else "aus", "warn": warn,
                "signals": self.signals[model]}

    def message(self) -> dict:
        cfg = self.app.cfg["midi"]
        i = self.inputs.get(cfg["device"]) if cfg["enabled"] else None
        if self.learn and time.monotonic() > self.learn["until"]:
            self.learn = None
        learn = self.learn and {"pult": self.learn["pult"], "element": self.learn["todo"][0], "setup": self.learn["setup"],
                                "left": len(self.learn["todo"]), "text": self.learn["text"]}
        return {"type": "midi", "midi": {"ok": i.ok, "text": i.status} if i else None,
                "pulte": {m: self._pult_status(m) for m in self.pulte}, "learn": learn}

    def register(self, app: web.Application) -> None:
        app.router.add_get("/api/midi", self.api_get)
        app.router.add_put("/api/midi", self.api_put)
        app.router.add_put("/api/midi/map/{key:.+}", self.api_put_key)
        app.router.add_delete("/api/midi/map/{key:.+}", self.api_delete_key)
        app.router.add_put("/api/midi/pult/{model}", self.api_put_pult)
        app.router.add_delete("/api/midi/pult/{model}/signals", self.api_reset_pult)
        app.router.add_post("/api/midi/pult/{model}/learn", self.api_learn)
        app.router.add_delete("/api/midi/learn", self.api_stop_learn)

    async def api_get(self, request: web.Request) -> web.Response:
        cfg = self.app.cfg["midi"]
        return web.json_response({
            "ok": True, "enabled": cfg["enabled"], "device": cfg["device"],
            "devices": await asyncio.to_thread(list_devices), "values": self.values,
            "models": {m: {"rows": [kind for kind, _ in rows], "setup": midicraft.setup_element(m)}
                       for m, rows in midicraft.MODELS.items()}})

    async def api_put(self, request: web.Request) -> web.Response:
        body = await request.json()
        enabled, device = body.get("enabled"), body.get("device")
        if not isinstance(enabled, bool) or not _device_ok(device):
            return self.app._bad("MIDI-Einstellungen sind ungültig")
        new = {"enabled": enabled, "device": device}
        async with self.app._settings_lock:
            try:
                settings.save(self.app.cfg_path, {"midi": new})
            except (OSError, ValueError) as e:
                return self.app._bad(f"config.json lässt sich nicht speichern: {e}")
            self.app.cfg["midi"].update(new)
            await self._sync()
        await self.app.broadcast(self.message())
        return await self.api_get(request)

    def _model(self, request: web.Request) -> str:
        model = request.match_info["model"]
        if model not in self.pulte:
            raise web.HTTPNotFound
        return model

    async def _pult_changed(self) -> web.Response:
        self._refresh()
        try:
            self._save()
        except (OSError, ValueError) as e:
            return self.app._bad(f"config.json lässt sich nicht speichern: {e}")
        await self.app.broadcast(self.message())
        return web.json_response({"ok": True})

    async def api_put_pult(self, request: web.Request) -> web.Response:
        model, body = self._model(request), await request.json()
        enabled, device, channel, leds = (body.get(k) for k in ("enabled", "device", "channel", "leds"))
        if not isinstance(enabled, bool) or not isinstance(leds, bool) or not _device_ok(device) \
                or type(channel) is not int or not 0 <= channel <= 16:
            return self.app._bad("Einstellungen des Pults sind ungültig")
        async with self.app._settings_lock:
            await asyncio.to_thread(self._lamps_back, model)
            if self.learn and self.learn["pult"] == model:
                self.learn = None
            self.heard.pop(model, None)
            self.pulte[model].update(enabled=enabled, device=device, channel=channel, leds=leds)
            await self._sync()
            return await self._pult_changed()

    async def api_reset_pult(self, request: web.Request) -> web.Response:
        model = self._model(request)
        async with self.app._settings_lock:
            await asyncio.to_thread(self._lamps_back, model)
            self.pulte[model].update(offset=0, map={})
            return await self._pult_changed()

    async def api_learn(self, request: web.Request) -> web.Response:
        """what: „setup“ (erste Taste genügt), „all“ (alle nacheinander) oder ein Element wie „f2“."""
        model, what = self._model(request), (await request.json()).get("what")
        elements = midicraft.ELEMENTS[model]
        todo = {"setup": [midicraft.setup_element(model)], "all": list(elements)}.get(what, [what])
        if todo[0] not in elements:
            return self.app._bad("Dieses Bedienelement gibt es nicht")
        if not self.pulte[model]["enabled"]:
            return self.app._bad("Bitte zuerst „Angeschlossen“ einschalten")
        self.learn = {"pult": model, "todo": todo, "setup": what == "setup", "all": what == "all", "seen": set(),
                      "channel": 0, "text": "", "until": time.monotonic() + LEARN_SECONDS}
        await self.app.broadcast(self.message())
        return web.json_response({"ok": True})

    async def api_stop_learn(self, request: web.Request) -> web.Response:
        self.learn = None
        await self.app.broadcast(self.message())
        return web.json_response({"ok": True})

    async def api_put_key(self, request: web.Request) -> web.Response:
        body = await request.json()
        try:
            key = check_midi_key(request.match_info["key"])
            binding = MidiBinding(**body)
            check_midi_binding(key, binding)
        except (ValueError, TypeError) as e:
            return self.app._bad(str(e))
        self.app.show.midi_map[key] = binding
        return await self.app._ui_changed()

    async def api_delete_key(self, request: web.Request) -> web.Response:
        self.app.show.midi_map.pop(request.match_info["key"], None)
        return await self.app._ui_changed()


def _device_ok(device) -> bool:
    return isinstance(device, str) and 1 <= len(device) <= 200
