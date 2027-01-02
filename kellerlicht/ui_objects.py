"""Bedienobjekte der Oberfläche: Makros, Layout-Views und gespeicherte Bildschirme (Views)."""
from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from typing import Optional

from . import midicraft

ELEMENT_KINDS = ("group", "preset", "macro", "command", "executor", "sequence", "speed", "label")
VIEW_MAINS = ("fixtures", "macros", "pools", "playbacks", "sheet", "grid")   # dazu "layout:<n>"
# Fenster, die jede Show mitbringt (werden bei älteren Shows einmalig ergänzt)
BUILTIN_VIEWS = (("Fixtures", "fixtures"), ("Makros", "macros"), ("Pools", "pools"),
                 ("Playbacks", "playbacks"), ("Fixture Sheet", "sheet"), ("Selection Grid", "grid"))
EXEC_FUNCTIONS = ("go", "goback", "off", "toggle", "temp", "flash", "swap", "top")
CUE_FUNCTIONS = EXEC_FUNCTIONS + ("goto",)      # goto: startet eine feste Cue, nur wo eine dazu gespeichert wird
CUE_PATTERN = r"[0-9]{1,9}(\.[0-9]{1,6})?"
PRESET_PATTERN = r"[1-9][0-9]?\.[1-9][0-9]{0,5}"
MIDI_KINDS = ("executor", "sequence", "macro", "group", "preset", "overwrite", "command", "grandmaster", "speed")
MIDI_VALUE_KINDS = ("executor", "sequence", "group", "grandmaster", "speed")     # für Fader, Potis und Encoder
MIDI_VALUE_ONLY = ("grandmaster", "speed")     # nicht für Tasten, die tippen das Tempo mit dem Befehl „SpeedMaster 1 Tap“ ein
MIDI_MAX_ACTIONS = 20
MIDI_VALUE_FUNCTIONS = ("master", "start")     # start: schaltet die Sequenz auch ein und bei 0 wieder aus
# Bedienseite: was ein Element auslösen kann
PANEL_ACTIONS = {"button": ("sequence", "macro", "command", "alloff", "speed", "preset"), "fader": ("sequence", "group", "grandmaster", "speed"),
                 "text": ("",), "color": ("preset",), "select": ("sequence",), "line": ("",), "rect": ("",)}
PANEL_PASSIVE = ("text", "line", "rect")      # zeigen nur etwas an
PANEL_REFS = {"sequence": r"[0-9]{1,9}", "macro": r"[0-9]{1,9}", "group": r"[0-9]{1,9}", "preset": r"4\.[1-9][0-9]{0,5}",
              "speed": r"[1-9][0-9]{0,2}"}
SPEED_LOW, SPEED_HIGH, SPEED_LIMIT = 0, 225, 600      # BPM: Bereich eines Tempo-Faders wie in grandMA3, höchstes Tempo
PANEL_MIN, PANEL_MAX = 300, 4000      # Kantenlänge der Fläche
PANEL_HELP = """Tippe auf eine Taste, um das Licht einzuschalten. Leuchtet die Taste, ist es an. Noch einmal tippen schaltet es wieder aus.

Regler ziehst du mit dem Finger. Je höher der Regler, desto heller das Licht.

Reagieren die Lampen nicht, steht oben eine Warnung mit einem Tipp, was zu prüfen ist."""


@dataclass
class Macro:
    number: int
    lines: list[str] = field(default_factory=list)
    label: str = ""
    color: str = ""


@dataclass
class LayoutElement:
    kind: str                     # siehe ELEMENT_KINDS
    ref: str = ""                 # "3", "4.1", Befehlstext …
    x: int = 0
    y: int = 0
    w: int = 2
    h: int = 2
    label: str = ""
    color: str = ""

    def __post_init__(self) -> None:
        if self.kind not in ELEMENT_KINDS:
            raise ValueError(f"Unbekannter Element-Typ: {self.kind}")
        self.w = max(1, int(self.w))
        self.h = max(1, int(self.h))
        self.x = max(0, int(self.x))
        self.y = max(0, int(self.y))


@dataclass
class Layout:
    number: int
    label: str = ""
    cols: int = 24
    rows: int = 14
    elements: list[LayoutElement] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict) -> "Layout":
        return cls(int(d["number"]), d.get("label", ""), int(d.get("cols", 24)), int(d.get("rows", 14)),
                   [LayoutElement(**e) for e in d.get("elements", [])])


@dataclass
class View:
    number: int
    label: str = ""
    main: str = "fixtures"        # fixtures | macros | layout:<n>

    def __post_init__(self) -> None:
        if self.main not in VIEW_MAINS and not self.main.startswith("layout:"):
            raise ValueError(f"Unbekannter Bildschirm-Inhalt: {self.main}")


def overwrites(source: str, target: str) -> bool:
    """Kann Preset „4.1“ das Preset „4.20“ überschreiben? Nur ein anderes desselben Typs."""
    return (all(re.fullmatch(PRESET_PATTERN, x) for x in (source, target)) and source != target
            and source.split(".")[0] == target.split(".")[0])


def _number(value, low: float, high: float) -> int:
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("Zahl erwartet")
    return round(max(low, min(high, value)))


def _speed_range(low, high) -> tuple[int, int]:
    low, high = _number(low, 0, SPEED_LIMIT), _number(high, 0, SPEED_LIMIT)
    if low >= high:
        raise ValueError("Beim Tempo muss „Ganz oben“ größer sein als „Ganz unten“")
    return low, high


@dataclass
class MidiBinding:
    """Funktion einer MIDI-Taste. Der Schlüssel dazu ist z. B. „note:60“ oder „cc:64“."""
    kind: str
    ref: str = ""                 # wie bei LayoutElement
    function: str = "go"          # nur bei executor und sequence
    label: str = ""
    low: int = SPEED_LOW          # nur bei speed: BPM ganz unten und ganz oben
    high: int = SPEED_HIGH
    cue: str = ""                 # nur bei goto
    source: str = ""              # nur bei overwrite: dieses Preset überschreibt das Preset „ref“
    more: list["MidiBinding"] = field(default_factory=list)     # weitere Funktionen, der Reihe nach nach dieser

    def __post_init__(self) -> None:
        if self.kind not in MIDI_KINDS:
            raise ValueError(f"Unbekannte MIDI-Funktion: {self.kind}")
        self.ref = str(self.ref).strip()
        self.label = str(self.label).strip()
        if self.kind == "grandmaster":
            self.ref = ""
        elif not self.ref:
            raise ValueError("Bitte ein Objekt oder einen Befehl wählen")
        pattern = {"command": r".+", "preset": r"\d+\.\d+", "overwrite": PRESET_PATTERN, "grandmaster": r"", "speed": PANEL_REFS["speed"]}.get(self.kind, r"\d+")
        if not re.fullmatch(pattern, self.ref):
            raise ValueError(f"Ungültiges Objekt: {self.ref}")
        if self.function not in CUE_FUNCTIONS + MIDI_VALUE_FUNCTIONS:
            raise ValueError(f"Unbekannte Executor-Funktion: {self.function}")
        self.cue = str(self.cue).strip() if self.function == "goto" else ""
        if self.function == "goto" and not re.fullmatch(CUE_PATTERN, self.cue):
            raise ValueError("Goto Cue braucht eine Cue-Nummer")
        self.source = str(self.source).strip() if self.kind == "overwrite" else ""
        if self.kind == "overwrite" and not overwrites(self.source, self.ref):
            raise ValueError("Bitte zwei verschiedene Presets desselben Typs wählen")
        self.low, self.high = _speed_range(self.low, self.high)
        if not isinstance(self.more, list) or len(self.more) >= MIDI_MAX_ACTIONS:
            raise ValueError(f"Höchstens {MIDI_MAX_ACTIONS} Funktionen je Taste oder Regler")
        self.more = [b if isinstance(b, MidiBinding) else MidiBinding(**b) for b in self.more]
        if any(b.more for b in self.more):
            raise ValueError("Weitere Funktionen können selbst keine weiteren haben")

    @property
    def actions(self) -> list["MidiBinding"]:
        return [self, *self.more]

    def to_json(self) -> dict:
        """Ohne den üblichen Bereich und ohne leere Liste: Sonst gälten gespeicherte Shows als geändert."""
        d = _without_usual_range(asdict(self))
        del d["more"]
        for key in ("cue", "source"):
            if not d[key]:
                del d[key]
        if self.more:
            d["more"] = [b.to_json() for b in self.more]
        return d


def _without_usual_range(d: dict) -> dict:
    return {k: v for k, v in d.items() if (k, v) not in (("low", SPEED_LOW), ("high", SPEED_HIGH))}


PANEL_EXTRAS = ("off", "on", "go", "toggle", "goto")     # was ein Button zusätzlich mit anderen Sequenzen machen kann, dazu „preset“


@dataclass
class PanelElement:
    """Button, Fader, Text, Farbfeld, Dropdown, Linie oder Rechteck der Bedienseite. Lage und Größe in Einheiten der Fläche (Panel.width × height)."""
    id: int
    kind: str                     # button | fader | text | color | select (Dropdown mit den Cues einer Sequenz) | line | rect
    x: int = 0
    y: int = 0
    w: int = 300
    h: int = 180
    action: str = ""              # siehe PANEL_ACTIONS
    ref: str = ""                 # Nummer (Farbfeld: Preset „4.1“) oder Befehl. Leer = noch nicht belegt
    function: str = "toggle"      # Button auf Sequenz: wie Executor-Tasten
    solo: bool = False            # Button auf Sequenz: beim Einschalten die anderen Tasten-Sequenzen ausschalten
    autostart: bool = True        # Fader auf Sequenz: Hochziehen startet, 0 schaltet aus
    label: str = ""
    color: str = ""
    size: int = 36                # Schriftgröße
    align: str = "center"         # nur Text
    feedback: str = ""            # Button leuchtet mit Sequenz „12“ oder nur bei deren Cue „12:3“, leer = eigene Sequenz
    extras: list[dict] = field(default_factory=list)    # Button: schaltet beim Drücken weitere Sequenzen, {"ref": "3", "function": "off"},
                          # oder überschreibt ein Preset, {"ref": "4.20", "function": "preset", "source": "4.1"}
    cue: str = ""                 # Button auf Sequenz mit go, toggle oder goto: startet diese Cue, leer = der Reihe nach
    source: str = ""              # Button auf Preset: überschreibt Preset „ref“ mit diesem
    readonly: bool = False        # Farbfeld zeigt die Farbe des Presets nur an
    stroke: int = 0               # Strichstärke von Linie und Rechteck. Rechteck mit 0 = gefüllte Fläche
    low: int = SPEED_LOW          # Fader auf Speed Master: BPM ganz unten und ganz oben
    high: int = SPEED_HIGH

    def __post_init__(self) -> None:
        if self.kind not in PANEL_ACTIONS:
            raise ValueError(f"Unbekanntes Element: {self.kind}")
        if self.action not in PANEL_ACTIONS[self.kind]:
            raise ValueError(f"Unbekannte Funktion: {self.action}")
        if self.function not in CUE_FUNCTIONS:
            raise ValueError(f"Unbekannte Tastenfunktion: {self.function}")
        if self.align not in ("left", "center", "right"):
            raise ValueError(f"Unbekannte Ausrichtung: {self.align}")
        self.id = int(self.id)
        self.ref, self.label, self.color = str(self.ref), str(self.label)[:500], str(self.color)
        if self.ref and self.action in PANEL_REFS and not re.fullmatch(
                PRESET_PATTERN if self.kind == "button" and self.action == "preset" else PANEL_REFS[self.action], self.ref):
            raise ValueError(f"Ungültiges Objekt: {self.ref}")
        self.feedback = str(self.feedback)
        if self.feedback and not re.fullmatch(r"[0-9]{1,9}(:[0-9]{1,9}(\.[0-9]{1,6})?)?", self.feedback):
            raise ValueError(f"Ungültige Rückmeldung: {self.feedback}")
        self.source = str(self.source)
        if self.source and not re.fullmatch(PRESET_PATTERN, self.source):
            raise ValueError(f"Ungültiges Preset: {self.source}")
        self.cue = str(self.cue)
        if self.cue and not re.fullmatch(CUE_PATTERN, self.cue):
            raise ValueError(f"Ungültige Cue: {self.cue}")
        self.extras = [{"ref": str(x["ref"]), "function": str(x["function"]),
                        **({"cue": str(x.get("cue", ""))} if x["function"] == "goto" else {}),
                        **({"source": str(x.get("source", ""))} if x["function"] == "preset" else {})} for x in self.extras]
        if len(self.extras) > 50 or not all(self._extra_ok(x) for x in self.extras):
            raise ValueError("Ungültige Zusatzfunktion")
        if self.color and not re.fullmatch(r"#[0-9a-fA-F]{6}", self.color):
            raise ValueError(f"Ungültige Farbe: {self.color}")
        self.solo, self.autostart, self.readonly = bool(self.solo), bool(self.autostart), bool(self.readonly)
        self.size = _number(self.size, 10, 300)
        self.stroke = _number(self.stroke, 1 if self.kind == "line" else 0, 40)
        self.low, self.high = _speed_range(self.low, self.high)

    @staticmethod
    def _extra_ok(x: dict) -> bool:
        if x["function"] == "preset":                # das Ziel darf im Designer noch fehlen
            return bool(re.fullmatch(PRESET_PATTERN, x["source"])) and (not x["ref"] or overwrites(x["source"], x["ref"]))
        return (x["function"] in PANEL_EXTRAS and bool(re.fullmatch(r"[0-9]{1,9}", x["ref"]))
                and bool(re.fullmatch(CUE_PATTERN, x.get("cue", "1"))))

    @property
    def start_cue(self) -> Optional[float]:
        """Feste Cue, die der Button startet."""
        fixed = self.kind == "button" and self.action == "sequence" and self.function in ("go", "toggle", "goto")
        return float(self.cue) if fixed and self.cue else None


FIRST_PAGE = "Seite 1"


@dataclass
class PanelPage:
    id: int
    name: str = ""
    elements: list[PanelElement] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.id, self.name = int(self.id), str(self.name)[:60]


@dataclass
class Panel:
    """Bedienseite für Gäste (/bedienung)."""
    title: str = ""
    help: str = ""                # leer = PANEL_HELP
    width: int = 1600
    height: int = 900
    pages: list[PanelPage] = field(default_factory=lambda: [PanelPage(1, FIRST_PAGE)])

    def __post_init__(self) -> None:
        self.title, self.help = str(self.title)[:100], str(self.help)[:5000]
        self.width = _number(self.width, PANEL_MIN, PANEL_MAX)
        self.height = _number(self.height, PANEL_MIN, PANEL_MAX)
        if not self.pages or len({p.id for p in self.pages}) != len(self.pages):
            raise ValueError("Seiten fehlen oder sind doppelt")
        if len({e.id for e in self.elements}) != len(self.elements):
            raise ValueError("Element-Nummer doppelt vergeben")
        for e in self.elements:   # alles bleibt auf der Fläche
            e.w, e.h = _number(e.w, 40, self.width), _number(e.h, 40, self.height)
            e.x, e.y = _number(e.x, 0, self.width - e.w), _number(e.y, 0, self.height - e.h)

    @property
    def elements(self) -> list[PanelElement]:
        """Elemente aller Seiten."""
        return [e for p in self.pages for e in p.elements]

    @classmethod
    def from_dict(cls, d: dict) -> "Panel":
        d = dict(d)
        pages = d.pop("pages", None) or [{"id": 1, "name": FIRST_PAGE, "elements": d.get("elements", [])}]
        d.pop("elements", None)                    # bis v0.7 gab es nur eine Seite
        return cls(**d, pages=[PanelPage(**{**p, "elements": [PanelElement(**e) for e in p.get("elements", [])]})
                               for p in pages])

    def to_json(self) -> dict:
        """Wie bis v0.7, solange nichts Neues benutzt wird: Sonst gälten gespeicherte Shows als geändert."""
        d = asdict(self)
        for p in d["pages"]:
            for e in p["elements"]:
                for key in ("feedback", "extras", "cue", "source", "stroke", "readonly"):
                    if not e[key]:
                        del e[key]
            p["elements"] = [_without_usual_range(e) for e in p["elements"]]
        if [(p.id, p.name) for p in self.pages] == [(1, FIRST_PAGE)]:
            d["elements"] = d.pop("pages")[0]["elements"]
        return d


def check_midi_key(key: str) -> str:
    if midicraft.split_key(key):
        return key
    m = re.fullmatch(r"(note|cc):(0|[1-9]\d{0,2})", key)
    if not m or int(m[2]) > 127:
        raise ValueError(f"Unbekannte MIDI-Taste: {key}")
    return key


def check_midi_binding(key: str, binding: MidiBinding) -> None:
    """Passen die Funktionen zum Bedienelement? Fader regeln Helligkeit oder Tempo, Tasten lösen etwas aus."""
    for b in binding.more:
        check_midi_binding(key, b)
    fits = (binding.kind in MIDI_VALUE_KINDS and (binding.kind in ("group", "grandmaster", "speed")
                                                  or binding.function in MIDI_VALUE_FUNCTIONS)
            if midicraft.is_value(key) else
            binding.kind not in MIDI_VALUE_ONLY and binding.function in CUE_FUNCTIONS)
    if not fits:
        raise ValueError("Diese Funktion passt nicht zu dem Bedienelement")


def dump(obj) -> dict:
    return asdict(obj)


def default_views() -> dict[int, View]:
    return {i: View(i, label, main) for i, (label, main) in enumerate(BUILTIN_VIEWS, start=1)}


def add_missing_builtin_views(views: dict[int, View]) -> bool:
    """Ergänzt fehlende Standard-Fenster auf freien Nummern. True, wenn etwas ergänzt wurde."""
    have = {v.main for v in views.values()}
    added = False
    for label, main in BUILTIN_VIEWS:
        if main not in have:
            n = 1
            while n in views:
                n += 1
            views[n] = View(n, label, main)
            added = True
    return added


def parse_macro_text(text: Optional[str]) -> list[str]:
    """Mehrere Befehle in einer Zeile mit ';' trennen, wie in MA-Makros mit mehreren Zeilen."""
    if not text:
        return []
    return [line for chunk in text.splitlines() for line in split_commands(chunk)]


def split_commands(text: str) -> list[str]:
    """Befehle an ';' trennen, außer innerhalb von Anführungszeichen."""
    return [part.strip() for part in re.findall(r'(?:"[^"]*(?:"|$)|[^";])+', text) if part.strip()]
