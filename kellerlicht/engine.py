"""Show-Zustand: Patch, Programmer, Sequenzen mit Cues, Phaser und DMX-Berechnung."""
from __future__ import annotations

import json
import math
import re
import time
from bisect import bisect_right
from copy import deepcopy
from dataclasses import dataclass, field, asdict, replace
from fnmatch import fnmatchcase
from functools import lru_cache
from itertools import accumulate
from pathlib import Path
from typing import Callable, Optional

from .fixtures import FixtureType, Library
from .matricks import MAtrick
from .ui_objects import (EXEC_FUNCTIONS, PANEL_HELP, Layout, Macro, MidiBinding, Panel, View,
                         add_missing_builtin_views, check_midi_key, default_views, dump, parse_macro_text)
from .parser import PRESET_TYPES, PRIORITIES, SHOW_ACTIONS, Command, ParseError, parse, speed_scale
from .ui_objects import split_commands

Values = dict[int, dict[str, float]]   # fid -> attribut -> 0..100 %


@dataclass
class Patched:
    fid: int
    type_name: str
    mode: str
    universe: int
    address: int
    invert: str = ""          # Attribute, deren DMX-Ausgabe umgekehrt ist, z. B. "Pan Tilt" bei hängenden Lampen

    def to_dict(self) -> dict:
        """Zum Speichern: `invert` nur, wenn belegt, sonst gälten ältere Shows als geändert."""
        return {k: v for k, v in asdict(self).items() if k != "invert" or v}


@dataclass
class Phaser:
    """Phaser wie bei MA3: Werte laufen zyklisch durch Steps, je Fixture mit Phasenversatz.

    Einfache Formen (sinus/ramp/square) laufen zwischen low und high. Mit `steps`
    (Liste von Werten in %) gilt das Step-Modell: `trans` ist der Anteil eines Steps, der
    für den Übergang zum nächsten genutzt wird (100 = weich, 0 = hart), `width` der Anteil,
    in dem ein Dimmer-Step überhaupt leuchtet.
    """
    fixtures: list[int]
    attribute: str = "Dimmer"
    form: str = "sinus"        # sinus | ramp | square | steps
    speed: float = 60.0        # Durchläufe pro Minute (BPM)
    low: float = 0.0
    high: float = 100.0
    phase: float = 360.0       # Phasenverteilung über die Auswahl in Grad (0 = alle gleich)
    width: float = 100.0       # Step-Breite in %
    trans: float = 100.0       # Übergangsanteil in %
    steps: list[float] = field(default_factory=list)
    phases: list[float] = field(default_factory=list)   # optional: Versatz je Fixture (Grad), z. B. aus MAtricks
    relative: bool = False     # Werte kommen zum aktuellen Wert hinzu (z. B. Bewegung um eine Position)
    # Zeitmodell wie bei MA3, aktiv sobald `widths` gesetzt ist: `speed` zählt Schläge pro Minute, ein
    # Durchlauf dauert `beats` Schläge, jeder Step hat eine eigene Dauer (100 = ein Schlag) und einen
    # eigenen Übergang vom vorigen Wert (Anteil in % am Anfang des Steps). Ein Step None lässt den Wert
    # darunter durch.
    widths: list[float] = field(default_factory=list)
    transitions: list[float] = field(default_factory=list)
    beats: float = 0.0
    smooth: bool = False       # Übergänge weich statt gerade
    refs: list[str] = field(default_factory=list)       # je Step das Preset ("4.1"), aus dem sein Wert stammt
    speed_master: int = 0      # eigener Speed Master, 0 = der der Sequenz. `speed` multipliziert sich mit ihm
    # Kurve wie mit freien Griffen in MA3: Abstand des Griffs vom Wert des Steps in %, auf dem Weg aus dem Step heraus
    # und in ihn hinein. So läuft z. B. Pan beim Kreis, obwohl alle Steps denselben Wert haben. None = ohne eigenen Griff.
    leaving: list[Optional[float]] = field(default_factory=list)
    arriving: list[Optional[float]] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        for key in ("relative", "widths", "transitions", "beats", "smooth", "refs", "speed_master", "leaving", "arriving"):
            if not d[key]:         # sonst gälten ältere gespeicherte Shows nach dem Update als geändert
                del d[key]
        return d

    def offset(self, index: int) -> float:
        if self.phases and index < len(self.phases):
            return self.phases[index] / 360.0
        n = max(len(self.fixtures), 1)
        return index / n * self.phase / 360.0

    def value(self, index: int, t: float, base: float = 0.0) -> float:
        """Wert des Fixtures zur Zeit t. `base` ist der Wert unter dem Phaser."""
        if self.widths:
            return self._timed_value(index, t, base)
        x = (t * self.speed / 60.0 + self.offset(index)) % 1.0
        if self.steps:
            return self._step_value(x)
        if self.form == "ramp":
            k = x
        elif self.form == "square":
            k = 1.0 if x < 0.5 else 0.0
        else:
            k = 0.5 - 0.5 * math.cos(2 * math.pi * x)
        return self.low + (self.high - self.low) * k

    def _timed_value(self, index: int, t: float, base: float) -> float:
        plan = getattr(self, "_plan", None)
        if plan is None:
            ends = [e / 100.0 for e in accumulate(self.widths)]
            beats = self.beats or ends[-1] or 1.0
            starts = [0.0] + ends[:-1]
            last = max(i for i, st in enumerate(starts) if st < beats)    # spätere Steps erreicht er nie
            plan = self._plan = (starts[:last + 1], beats)
        starts, beats = plan
        pos = (t * self.speed / 60.0 / beats + self.offset(index)) % 1.0 * beats
        i = bisect_right(starts, pos) - 1
        cur = self.steps[i] if self.steps[i] is not None else base
        length = self.widths[i] / 100.0 * self.transitions[i] / 100.0
        gone = pos - starts[i]
        if gone >= length:
            return cur
        before = i - 1 if i else len(starts) - 1
        prev = self.steps[before]
        prev = prev if prev is not None else base
        k = gone / length
        if self.leaving and self.arriving and (self.leaving[before] is not None or self.arriving[i] is not None):
            third = 0.0 if self.smooth else (cur - prev) / 3
            a = prev + (third if self.leaving[before] is None else self.leaving[before])
            b = cur + (-third if self.arriving[i] is None else self.arriving[i])
            m = 1 - k                                   # kubische Bézierkurve
            return m ** 3 * prev + 3 * m * m * k * a + 3 * m * k * k * b + k ** 3 * cur
        if self.smooth:
            k = 0.5 - 0.5 * math.cos(math.pi * k)
        return prev + (cur - prev) * k

    def mirrored(self, sign: int) -> "Phaser":
        """Dieselbe Bewegung andersherum (-1) oder still in der Mitte (0)."""
        turn = lambda v: None if v is None else v * sign
        value = turn if self.relative else lambda v: _mirror(v, sign)
        return replace(self, low=value(self.low), high=value(self.high), steps=[value(v) for v in self.steps],
                       refs=[],              # das Preset im Step kennt die Spiegelung nicht
                       leaving=[turn(v) for v in self.leaving], arriving=[turn(v) for v in self.arriving])

    def _step_value(self, x: float) -> float:
        n = len(self.steps)
        if n == 1:
            return self.steps[0]
        pos = x * n
        i = int(pos) % n
        local = pos - int(pos)
        if self.attribute == "Dimmer" and local > self.width / 100.0:
            return 0.0
        trans = max(0.0, min(1.0, self.trans / 100.0))
        cur, nxt = self.steps[i], self.steps[(i + 1) % n]
        hold = 1.0 - trans
        if local <= hold or trans == 0:
            return cur
        k = (local - hold) / trans
        k = 0.5 - 0.5 * math.cos(math.pi * k)        # weich wie die MA-Standardkurve
        return cur + (nxt - cur) * k


SPEED_MAX = 600.0          # BPM
SPEED_MASTERS = 16         # so viele stehen immer zur Wahl, wie in grandMA3
TAP_PAUSE = 3.0            # Sekunden: danach beginnt das Eintippen von vorn


@dataclass
class SpeedMaster:
    """Gemeinsames Tempo für Phaser wie in grandMA3: 60 BPM lässt sie im gespeicherten Tempo laufen, 120 doppelt so schnell."""
    number: int
    label: str = ""
    bpm: float = 60.0
    ma_name: str = ""          # Name in grandMA3, damit eine neue Übertragung ihn nach dem Umbenennen wiederfindet
    # Laufzeit: Schläge bis `since`. So springt beim Ändern des Tempos kein Phaser.
    beat: float = 0.0
    since: float = 0.0
    last_tap: float = float("-inf")
    gaps: list[float] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = {"number": self.number, "label": self.label, "bpm": self.bpm}
        return {**d, "ma_name": self.ma_name} if self.ma_name else d

    @property
    def name(self) -> str:
        return self.label or f"Speed {self.number}"

    def beats(self, now: float) -> float:
        return self.beat + (now - self.since) * self.bpm / 60.0

    def set_bpm(self, bpm: float, now: Optional[float] = None) -> None:
        now = time.monotonic() if now is None else now
        self.beat, self.since = self.beats(now), now
        self.bpm = max(0.0, min(SPEED_MAX, round(bpm, 1)))

    def tap(self, gap: Optional[float] = None, now: Optional[float] = None) -> bool:
        """Im Takt antippen. `gap` ist der Abstand zum vorigen Tippen in Sekunden, wenn ihn das Gerät selbst misst.

        Ab dem zweiten Tippen gilt das mittlere Tempo, und der Schlag liegt auf dem Tippen.
        """
        now = time.monotonic() if now is None else now
        if gap is None:
            gap = now - self.last_tap
        self.last_tap = now
        if not 60.0 / SPEED_MAX <= gap <= TAP_PAUSE:
            self.gaps = []
            return False
        mean = sum(self.gaps) / len(self.gaps) if self.gaps else gap
        if not 0.67 <= gap / mean <= 1.5:      # anderes Lied
            self.gaps = []
        self.gaps = [*self.gaps, gap][-8:]
        self.set_bpm(60.0 * len(self.gaps) / sum(self.gaps), now)
        self.beat = float(round(self.beat))
        return True


@dataclass
class Cue:
    number: float
    values: Values = field(default_factory=dict)
    fade: float = 0.0
    label: str = ""
    phasers: list[Phaser] = field(default_factory=list)
    command: str = ""      # läuft beim Start der Cue, mehrere Befehle mit ; getrennt
    links: list["PresetLink"] = field(default_factory=list)
    recipes: list["CueRecipe"] = field(default_factory=list)
    original: dict = field(default_factory=dict)      # wie bei Sequence
    color: str = ""        # Appearance: "#rrggbb" oder leer


@dataclass
class CueRecipe:
    """Rezept aus grandMA3 (Gruppe × Preset). Speichert jemand die Gruppe oder die Verteilung neu, wird es neu berechnet."""
    group: int
    preset: str                                         # "4.1"
    matricks: dict = field(default_factory=dict)
    attributes: list[str] = field(default_factory=list)   # Filter: nur diese Attribute des Presets, leer = alle
    speed_master: int = 0                                 # ersetzt den der Phaser
    source: int = 0                                       # Nummer der Verteilung, die `matricks` nur ergänzt, 0 = keine

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if k in ("group", "preset", "matricks") or v}


@dataclass
class PresetLink:
    """Werte einer Cue, die aus einem Preset stammen und einer Änderung des Presets folgen."""
    preset: str                                         # "4.1"
    fixtures: list[int]
    attributes: list[str] = field(default_factory=list)
    phases: list[float] = field(default_factory=list)   # Versatz je Fixture, falls das Preset ein Phaser ist
    mirror: str = ""                                    # gespiegelte Attribute, siehe MAtrick
    signs: list[int] = field(default_factory=list)      # dazu je Fixture 1, -1 oder 0
    speeds: list[float] = field(default_factory=list)   # eigenes Tempo je Fixture, 0 = das des Presets

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if k not in ("mirror", "signs", "speeds") or v}

    def keep(self, wanted: Callable[[int], bool]) -> None:
        """Nur diese Fixtures folgen dem Preset weiter."""
        at = [i for i, fid in enumerate(self.fixtures) if wanted(fid)]
        self.phases = [self.phases[i] for i in at] if self.phases else []
        self.signs = [self.signs[i] for i in at] if self.signs else []
        self.speeds = [self.speeds[i] for i in at] if self.speeds else []
        self.fixtures = [self.fixtures[i] for i in at]

    def sign(self, fid: int, attr: str) -> int:
        return dict(zip(self.fixtures, self.signs)).get(fid, 1) if self.signs and mirrors(self.mirror, attr) else 1


# Befehle, die an der gespeicherten Show nichts ändern
RUNTIME_ACTIONS = ("select", "at", "preset", "clear", "clearall", "go", "goback", "goto", "off", "toggle", "top",
                   "macro", "phaser", "phaser_off", "matricks", "set_variable", "add_group", "speed_tap")


EXECUTOR_SLOTS = range(201, 216)   # Fader-Reihe wie am MA3-Pult

ATTRIBUTE_ALIASES = [(f"ColorRGB_{c}", f"ColorAdd_{c}") for c in ("R", "G", "B", "W", "RY", "UV", "C", "M", "Y")]


def feature_of(attr: str) -> int:
    """Ordnet ein GDTF-Attribut einem Preset-Typ zu (1 Dimmer … 9 Video), wie die MA-Featuregroups."""
    a = attr.split("@")[0].split("#")[0].lower()
    if a.startswith("dimmer"):
        return 1
    if a.startswith(("pan", "tilt", "xyz", "position")):
        return 2
    if a.startswith(("gobo", "anim")):
        return 3
    if a.startswith(("color", "cto", "ctc", "ctb", "tint", "hue", "saturation")):
        return 4
    if a.startswith(("shutter", "strobe", "iris", "prism", "effects", "beam", "frost")):
        return 5
    if a.startswith(("zoom", "focus")):
        return 6
    if a.startswith(("blade", "shaper")):
        return 8
    if a.startswith(("video", "media")):
        return 9
    return 7


@dataclass
class Group:
    number: int
    fixtures: list[int]
    label: str = ""
    grid: list = field(default_factory=list)      # Platz [x, y] je Fixture im Selection Grid von grandMA3
    master: float = 100.0                         # Groupmaster: begrenzt die Helligkeit der Fixtures

    def places(self) -> dict[int, tuple[int, int]]:
        if len(self.grid) != len(self.fixtures):
            return {fid: (i, 0) for i, fid in enumerate(self.fixtures)}
        return {fid: (c[0], c[1]) for fid, c in zip(self.fixtures, self.grid)}


@dataclass
class Preset:
    ptype: int
    number: int
    values: Values = field(default_factory=dict)
    label: str = ""
    universal: bool = False   # wie MA "Universal": gilt auch für Fixtures ohne eigene Werte
    phasers: list[Phaser] = field(default_factory=list)   # gehen für ihre Fixtures und Attribute vor `values`
    relative: list[Phaser] = field(default_factory=list)  # Bewegungen um den Wert herum, ersetzen keine festen Werte

    def mirrored(self, names: str) -> str:
        """Welche der Attribute sich spiegeln lassen: Bewegt sich im Preset etwas, dann wie in MA nur, was sich bewegt."""
        moving = [x.attribute for x in self.phasers + self.relative if len(x.steps) != 1]
        return " ".join(n for n in names.split() if not moving or any(mirrors(n, a) for a in moving))

    def values_for(self, show: "Show", fid: int) -> dict[str, float]:
        if fid in self.values:
            return self.values[fid]
        if not self.universal:
            return {}
        # Wie MA: zuerst die Werte eines Geräts vom gleichen Typ, sonst die des ersten passenden, ohne zu mischen
        def kind(f: int) -> tuple:
            return (show.patch[f].type_name, show.patch[f].mode) if f in show.patch else ()

        for source in sorted(self.values, key=lambda f: kind(f) != kind(fid)):
            out = {m: v for a, v in self.values[source].items() if (m := show.match_attribute(fid, a))}
            if out:
                return out
        return {}


@dataclass
class Sequence:
    number: int
    cues: dict[float, Cue] = field(default_factory=dict)
    current: Optional[float] = None
    master: float = 100.0
    label: str = ""
    tracking: bool = True      # False: jede Cue gilt für sich
    priority: str = "LTP"      # eine aus PRIORITIES; bei gleicher Priorität gewinnt die zuletzt gestartete
    speed_master: int = 0      # Nummer des Speed Masters, 0 = keiner
    speed_scale: float = 1.0   # Multiplikator: 2 = alle Phaser doppelt so schnell, auch ohne Speed Master
    color: str = ""            # Appearance: "#rrggbb" oder leer
    # Von Hand geänderte Felder mit ihrem Wert davor. Daran erkennt eine neue Übertragung aus grandMA3, was bleiben soll.
    original: dict = field(default_factory=dict)
    # Laufzeit (nicht gespeichert): Flash/Swap-Tasten
    flash: bool = False
    auto_off: bool = False
    # laufender Übergang
    fade_from: Values = field(default_factory=dict)
    fade_start: float = 0.0
    fade_time: float = 0.0

    def ordered(self) -> list[float]:
        return sorted(self.cues)

    @property
    def changed(self) -> bool:
        return bool(self.original) or any(c.original for c in self.cues.values())

    def tracked_state(self, upto: float) -> Values:
        """Tracking wie bei MA: Werte bleiben stehen, bis eine spätere Cue sie ändert."""
        state: Values = {}
        for n in self.ordered() if self.tracking else (upto,):
            if n > upto:
                break
            for fid, attrs in self.cues[n].values.items():
                state.setdefault(fid, {}).update(attrs)
                for attr in [a for a, v in attrs.items() if v is None]:     # None = Wert freigeben
                    del state[fid][attr]
        return state


def cue_text(n: float) -> str:
    """Cue-Nummer als Text, ganze Zahlen ohne Komma."""
    return str(int(n)) if n == int(n) else str(n)


class Show:
    def __init__(self, library: Library, show_file: str | Path | None = None):
        self.library = library
        self.show_file = Path(show_file) if show_file else None
        self.name = ""                                  # Name des Showfiles, leer = noch nie gespeichert
        self.patch: dict[int, Patched] = {}
        self.selection: list[int] = []
        self.programmer: Values = {}
        self.prog_phasers: list[Phaser] = []
        self.prog_presets: dict[int, dict[int, str]] = {}   # fid -> Preset-Typ -> zuletzt angewendetes Preset „4.1“
        self.matricks = MAtrick()                       # MAtricks im Programmer
        self.matricks_pool: dict[int, MAtrick] = {}
        self.macros: dict[int, Macro] = {}
        self.layouts: dict[int, Layout] = {}
        self.views: dict[int, View] = default_views()
        self.exec_buttons: dict[str, list[str]] = {}    # "Seite.Executor" -> [Taste 1, Taste 2]
        self.midi_map: dict[str, MidiBinding] = {}      # "note:60" -> Funktion der MIDI-Taste
        self.panel = Panel()                            # Bedienseite für Gäste
        self.swap_seq: Optional[int] = None
        self._macro_depth = 0
        self._places: dict[int, tuple[int, int]] = {}   # Rasterplätze der mit SelectFixtures gewählten Geräte
        self.variables: dict[str, str] = {}             # SetGlobalVariable
        self.sequences: dict[int, Sequence] = {}
        self.speed_masters: dict[int, SpeedMaster] = {}
        self.tracks_edits = False      # seit der letzten Übertragung aus grandMA3 stehen Änderungen von Hand in `original`
        self.groups: dict[int, Group] = {}
        self.presets: dict[tuple[int, int], Preset] = {}
        self.selected_sequence = 1
        self.pages: dict[int, dict[int, int]] = {}   # Seite -> Executor-Nummer -> Sequenz
        self.current_page = 1
        self.grandmaster = 100.0
        self.listeners: list[Callable[[], None]] = []
        if self.show_file and self.show_file.exists():
            self.load()

    # ------------------------------------------------------------ Hilfen
    def ftype(self, fid: int) -> FixtureType:
        return self.library.get(self.patch[fid].type_name)

    def channels(self, fid: int):
        p = self.patch[fid]
        return self.library.get(p.type_name).mode(p.mode).channels

    def split_dimmer(self, fid: int):
        """Dimmerkanal, in dem über dem Dimmer noch anderes liegt (z. B. Strobe), sonst None."""
        try:
            return next((c for c in self.channels(fid) if c.dimmer_range), None)
        except KeyError:            # Gerätetyp fehlt in der Bibliothek
            return None

    def attributes(self, fid: int) -> list[str]:
        attrs = [c.attribute for c in self.channels(fid)]
        if "Dimmer" not in attrs:
            attrs.insert(0, "Dimmer")   # virtueller Dimmer für RGB-Geräte
        return attrs

    def defaults(self, fid: int) -> dict[str, float]:
        chans = self.channels(fid)
        d = {c.attribute: c.from_channel(c.default) for c in chans}
        if "Dimmer" not in d:
            # Virtueller Dimmer: RGB-Mischung startet weiß, damit "At Full" Licht ergibt (wie bei MA)
            rgb = [a for a in ("ColorAdd_R", "ColorAdd_G", "ColorAdd_B") if a in d]
            if len(rgb) == 3 and all(d[a] == 0 for a in rgb):
                for a in rgb:
                    d[a] = 100.0
            d["Dimmer"] = 0.0
        return d

    def match_attribute(self, fid: int, attr: str) -> Optional[str]:
        """Findet den Attributnamen eines Fixtures, auch über MA/GDTF-Alias (ColorRGB_R = ColorAdd_R)."""
        attrs = self.attributes(fid)
        low = {a.lower(): a for a in attrs}
        key = attr.lower()
        if key in low:
            return low[key]
        for a, b in ATTRIBUTE_ALIASES:
            if key == a.lower() and b.lower() in low:
                return low[b.lower()]
            if key == b.lower() and a.lower() in low:
                return low[a.lower()]
        return None

    def seq(self, number: Optional[int]) -> Sequence:
        n = number if number is not None else self.selected_sequence
        if n not in self.sequences:
            self.sequences[n] = Sequence(n)
        return self.sequences[n]

    def _check_ids(self, ids: list[int]) -> list[int]:
        unknown = [i for i in ids if i not in self.patch]
        if unknown:
            raise ParseError(f"Fixture nicht gepatcht: {', '.join(map(str, unknown))}")
        return ids

    # ------------------------------------------------------------ Befehle
    def execute(self, line: str) -> str:
        cmd = parse(line)
        if cmd.action in SHOW_ACTIONS:   # tauscht die ganze Show aus, macht der Server
            raise ParseError("Shows speichern und laden geht nicht in einem Makro")
        if cmd.executor is not None and cmd.action in ("go", "goback", "off", "master", "toggle", "top"):
            cmd.sequence = self.executor_sequence(cmd.executor)
        cmd.sequence, cmd.cue = self._variable(cmd.sequence), self._variable(cmd.cue)
        cmd.params = {k: self._variable(v) for k, v in cmd.params.items()}
        run = getattr(self, f"_cmd_{cmd.action}")
        if isinstance(cmd.sequence, str) and cmd.action != "off":
            numbers = self._find_playable(cmd.sequence) if cmd.action in ("go", "goto") else self.find_sequences(cmd.sequence)
            if len(numbers) > 1 and cmd.action == "goto":       # nur die Sequenzen, die diese Cue haben
                numbers = [n for n in numbers if self._find_cue(self.sequences[n], cmd.cue) is not None] or numbers
            msg = [run(replace(cmd, sequence=n)) for n in numbers][-1]
        else:
            msg = run(cmd)
        # Aus Cues und Makros heraus sind das Zustände im Betrieb, dafür nicht jedes Mal die Show schreiben
        live = self._macro_depth and cmd.action in ("label_sequence", "copy_preset", "store_group", "store_matricks",
                                                      "copy_matricks", "set_matricks", "speed")
        if cmd.action not in RUNTIME_ACTIONS and not live:
            self.save()
        for cb in self.listeners:
            cb()
        return msg

    def _variable(self, value):
        """Setzt für $Name den Wert der Variable ein."""
        if not isinstance(value, str) or not re.fullmatch(r"\$\w+", value):
            return value
        if value[1:].lower() not in self.variables:
            raise ParseError(f"Variable {value} ist nicht gesetzt")
        return self.variables[value[1:].lower()]

    def _cmd_set_variable(self, cmd: Command) -> str:
        name = cmd.params["name"].lower()
        # Mit * werden alle passenden Variablen gesetzt, die es schon gibt. Leerzeichen zählen dabei, wie in
        # grandMA3: „Wahl *“ trifft „Wahl1“ nicht, sonst wären Variablen mit ähnlichem Namen mit überschrieben.
        for key in [k for k in self.variables if fnmatchcase(k, name)] if "*" in name else (name,):
            self.variables[key] = cmd.params["label"]
        return f"Variable {cmd.params['name']} = '{cmd.params['label']}'"

    def find_sequences(self, name: str) -> list[int]:
        """Nummern zum Namen. Groß/Klein ist egal, * steht für beliebigen Text.

        Auch der Name vor einer Umbenennung von Hand zählt, sonst fänden Befehle aus grandMA3 die Sequenz nicht mehr.
        """
        found = sorted({n for names in ({n: s.label for n, s in self.sequences.items()},
                                        {n: s.original.get("label", "") for n, s in self.sequences.items()})
                        for n in _match_names(names, name)})
        if not found:
            raise ParseError(f"Sequenz '{name}' gibt es nicht")
        return found

    def _find_playable(self, name: str) -> list[int]:
        """Wie find_sequences. Heißt gerade keine Sequenz so, zählt auch ein Name, den ihr eine Cue oder ein Makro gibt.

        Shows aus grandMA3 schalten so zwischen Farbpaletten um. Farbtasten wirken damit vor dem ersten Umschalten.
        """
        try:
            return self.find_sequences(name)
        except ParseError:
            if "*" in name:
                raise
            found = {n for n, label in self.scripted_labels() if _match_names({1: label}, name)}
            if not found:
                raise
            return sorted(found)

    def scripted_labels(self) -> list[tuple[int, str]]:
        """Sequenzen, die Cues und Makros im Betrieb umbenennen, mit den Namen, die sie dabei bekommen."""
        found = []
        for text in [c.command for s in self.sequences.values() for c in s.cues.values()] + [
                line for m in self.macros.values() for line in m.lines]:
            if "label sequence" not in text.lower():
                continue
            for line in split_commands(text):
                try:
                    cmd = parse(line)
                except ParseError:
                    continue
                if cmd.action == "label_sequence" and cmd.sequence in self.sequences:
                    found.append((cmd.sequence, cmd.params["label"]))
        return found

    def find_macro(self, ref: int | str) -> Macro:
        """Makro nach Nummer oder Name."""
        number = ref
        if isinstance(ref, str):
            number = next(iter(_match_names({n: m.label for n, m in self.macros.items()}, ref)), None)
        if number not in self.macros:
            raise ParseError(f"Makro {ref} gibt es nicht")
        return self.macros[number]

    @staticmethod
    def _find_cue(s: Sequence, ref: float | str) -> Optional[float]:
        if not isinstance(ref, str):
            return ref if ref in s.cues else None
        names = {n: c.label for n, c in s.cues.items()}, {n: c.original.get("label", "") for n, c in s.cues.items()}
        return next((n for x in names for n in _match_names(x, ref)), None)

    def _resolve_selection(self, cmd: Command) -> None:
        if cmd.fixtures is not None:
            self.selection = self._check_ids(cmd.fixtures)
        elif cmd.group is not None:
            g = self.groups.get(cmd.group)
            if g is None:
                raise ParseError(f"Gruppe {cmd.group} gibt es nicht")
            self.selection = [f for f in g.fixtures if f in self.patch]

    def _find_group(self, ref: int | str) -> Optional[int]:
        if not isinstance(ref, str):
            return ref
        return next(iter(_match_names({n: g.label for n, g in self.groups.items()}, ref)), None)

    def _cmd_add_group(self, cmd: Command) -> str:
        """SelectFixtures: Gruppe zur Auswahl dazunehmen. Fehlt sie oder die Variable, bleibt die Auswahl, wie sie ist."""
        try:
            group = self.groups.get(self._find_group(self._variable(cmd.group)))
        except ParseError:
            group = None
        have = set(self.selection)
        if not have:
            self._places = {}
        if group is not None:
            if group.grid or len(group.fixtures) == 1:     # ein einzelnes Gerät liegt bei MA auf dem ersten Platz
                self._places.update(group.places())
            self.selection = self.selection + [f for f in group.fixtures if f in self.patch and f not in have]
        return f"Auswahl: {_fmt_ids(self.selection)}"

    def _cmd_select(self, cmd: Command) -> str:
        self._resolve_selection(cmd)
        return f"Auswahl: {_fmt_ids(self.selection)}"

    def _cmd_at(self, cmd: Command) -> str:
        self._resolve_selection(cmd)
        if not self.selection:
            raise ParseError("Keine Fixtures ausgewählt")
        attr = cmd.attribute or "Dimmer"
        applied = []
        for fid in self.selection:
            match = self.match_attribute(fid, attr)
            if match:
                self.programmer.setdefault(fid, {})[match] = cmd.value
                applied.append(fid)
        if not applied:
            raise ParseError(f"Attribut '{attr}' gibt es bei der Auswahl nicht")
        return f"Fixture {_fmt_ids(applied)}: {attr} = {cmd.value:g} %"

    def encoder(self, attribute: str, value: Optional[float] = None, delta: Optional[float] = None) -> int:
        """Encoder der Oberfläche: setzt ein Attribut der Auswahl im Programmer (absolut oder relativ).

        Ohne Historie-Eintrag, damit Drehen am Encoder das Log nicht flutet. Gibt die Anzahl
        betroffener Fixtures zurück."""
        if value is None and delta is None:
            raise ParseError("Encoder braucht value oder delta")
        vals = self.current_values() if delta is not None else {}
        n = 0
        for fid in self.selection:
            match = self.match_attribute(fid, attribute)
            if not match:
                continue
            if delta is not None:
                base = self.programmer.get(fid, {}).get(match, vals.get(fid, {}).get(match, 0.0))
                v = base + delta
            else:
                v = value
            self.programmer.setdefault(fid, {})[match] = max(0.0, min(100.0, float(v)))
            n += 1
        if n:
            for cb in self.listeners:
                cb()
        return n

    def selection_attributes(self, vals: dict) -> list[dict]:
        """Attribute der Auswahl in Kanal-Reihenfolge, mit Wert des ersten Fixtures (für die Encoder)."""
        out: dict[str, dict] = {}
        for fid in self.selection:
            for a in self.attributes(fid):
                if a not in out:
                    out[a] = {"attribute": a, "feature": feature_of(a),
                              "value": round(min(100.0, vals.get(fid, {}).get(a, 0.0)), 1),
                              "programmed": a in self.programmer.get(fid, {})}
                elif a in self.programmer.get(fid, {}):
                    out[a]["programmed"] = True
        return list(out.values())

    def _preset_preview(self, p: Preset) -> dict[str, float]:
        """Werte des ersten Fixtures im Preset, ergänzt um dessen Grundwerte (für die Farbvorschau)."""
        if not p.values:
            return {}
        fid, vals = next(iter(p.values.items()))
        base = {k: v for k, v in self.defaults(fid).items() if feature_of(k) == p.ptype} if fid in self.patch else {}
        return {k: round(v, 1) for k, v in {**base, **vals}.items() if v is not None}

    def selection_grid(self) -> list[dict]:
        """Position jedes ausgewählten Fixtures nach MAtricks (x) und Stapelung gleicher Positionen (y)."""
        pos, _ = self.matricks.positions(len(self.selection))
        seen: dict[int, int] = {}
        grid = []
        for fid, x in zip(self.selection, pos):
            y = seen.get(x, 0)
            seen[x] = y + 1
            grid.append({"fid": fid, "x": x, "y": y})
        return grid

    # ------------------------------------------------------------ Gruppen / Presets / Master
    def _cmd_store_group(self, cmd: Command) -> str:
        if not self.selection and not cmd.params.get("overwrite"):
            raise ParseError("Keine Fixtures ausgewählt")
        number, name = self._find_group(self._variable(cmd.group)), ""
        if number is None:
            number, name = max(self.groups, default=0) + 1, self._variable(cmd.group)
        old = self.groups.get(number)
        label = cmd.params.get("label", old.label if old else name)
        grid = [list(self._places[f]) for f in self.selection if f in self._places]
        placed = len(grid) == len(self.selection) and any(map(any, grid))      # alle auf dem ersten Platz: kein Raster
        self.groups[number] = Group(number, list(self.selection), label, grid if placed else [],
                                    old.master if old else 100.0)
        self._refresh_group(number, old.fixtures if old else [])
        return f"Gruppe {number} gespeichert ({_fmt_ids(self.selection)})"

    def _cmd_delete_group(self, cmd: Command) -> str:
        if self.groups.pop(cmd.group, None) is None:
            raise ParseError(f"Gruppe {cmd.group} gibt es nicht")
        return f"Gruppe {cmd.group} gelöscht"

    def _cmd_store_preset(self, cmd: Command) -> str:
        ptype, num = cmd.preset
        values: Values = {}
        for fid, attrs in self.programmer.items():
            if self.selection and fid not in self.selection:
                continue
            picked = {a: v for a, v in attrs.items() if feature_of(a) == ptype}
            if picked:
                values[fid] = picked
        if not values:
            raise ParseError(f"Keine {PRESET_TYPES[ptype]}-Werte im Programmer")
        old = self.presets.get(cmd.preset)
        label = cmd.params.get("label", old.label if old else "")
        self.presets[cmd.preset] = Preset(ptype, num, values, label)
        return f"Preset {ptype}.{num} ({PRESET_TYPES[ptype]}) gespeichert für {_fmt_ids(sorted(values))}"

    def _cmd_delete_preset(self, cmd: Command) -> str:
        if self.presets.pop(cmd.preset, None) is None:
            raise ParseError(f"Preset {cmd.preset[0]}.{cmd.preset[1]} gibt es nicht")
        return f"Preset {cmd.preset[0]}.{cmd.preset[1]} gelöscht"

    def _cmd_preset(self, cmd: Command) -> str:
        self._resolve_selection(cmd)
        if not self.selection:
            raise ParseError("Keine Fixtures ausgewählt")
        p = self.presets.get(cmd.preset)
        if p is None:
            raise ParseError(f"Preset {cmd.preset[0]}.{cmd.preset[1]} gibt es nicht")
        moving = {(fid, x.attribute) for x in p.phasers for fid in x.fixtures}
        touched: set[tuple[int, str]] = set()
        link = PresetLink("", self.selection, mirror=p.mirrored(self.matricks.mirror or ""),
                          signs=self.matricks.signs([(i, 0) for i in range(len(self.selection))]))
        for fid in self.selection:
            vals = {a: _mirror(v, link.sign(fid, a)) for a, v in p.values_for(self, fid).items()
                    if v is not None and (fid, a) not in moving}
            if vals:
                self.programmer.setdefault(fid, {}).update(vals)
                touched |= {(fid, a) for a in vals}
        spread = dict.fromkeys(self.selection, 0.0)
        if not self.matricks.is_default():
            spread = dict(zip(self.selection, self.matricks.phases(len(self.selection), 0.0, 360.0)))
        link.phases = [spread[f] for f in self.selection]
        fresh = _linked_phasers(link, p.phasers)
        touched |= {(f, x.attribute) for x in fresh for f in x.fixtures}
        shifted = _linked_phasers(link, p.relative)
        # was das Preset setzt, ersetzt feste Werte und Phaser, die vorher im Programmer standen
        for fid, attr in touched & moving:
            self.programmer.get(fid, {}).pop(attr, None)
        self.prog_phasers = _without(self.prog_phasers, lambda fid, attr: (fid, attr) in touched) + fresh
        self.prog_phasers = _replace_relative(self.prog_phasers, shifted)
        hit = {fid for fid, _ in touched} | {f for x in shifted for f in x.fixtures}
        applied = [f for f in self.selection if f in hit]
        for fid in applied:
            self.prog_presets.setdefault(fid, {})[p.ptype] = f"{p.ptype}.{p.number}"
        if not applied:
            raise ParseError("Preset enthält keine Werte für die Auswahl")
        return f"Preset {p.ptype}.{p.number} auf Fixture {_fmt_ids(applied)}"

    def _cmd_copy_preset(self, cmd: Command) -> str:
        source, target = self.presets.get(cmd.preset), cmd.params["target"]
        if source is None:
            raise ParseError(f"Preset {cmd.preset[0]}.{cmd.preset[1]} gibt es nicht")
        if target[0] != cmd.preset[0]:
            raise ParseError("Presets lassen sich nur innerhalb eines Typs kopieren")
        new = replace(deepcopy(source), ptype=target[0], number=target[1])
        old = self.presets.get(target)
        if cmd.params.get("merge") and old is not None:
            covered = {(fid, a) for fid, attrs in new.values.items() for a in attrs}
            covered |= {(fid, p.attribute) for p in new.phasers for fid in p.fixtures}
            for fid, attrs in old.values.items():
                new.values[fid] = {**attrs, **new.values.get(fid, {})}
            new.phasers = _without(old.phasers, lambda fid, attr: (fid, attr) in covered) + new.phasers
            new.relative = _replace_relative(old.relative, new.relative)
            new.universal = new.universal or old.universal
            new.label = old.label
        self.presets[target] = new
        n = self._refresh_preset(target)
        return f"Preset {cmd.preset[0]}.{cmd.preset[1]} auf {target[0]}.{target[1]} kopiert ({n} Cues angepasst)"

    def overwrite_preset(self, source: str, target: str) -> None:
        """Überschreibt Preset „target“ mit dem Inhalt von „source“, für Tasten im Betrieb.

        Auswahl und Programmer sind davor und danach leer, und die Werte laufen nie durch den Programmer: Am Licht
        ändert sich nur, was dem Ziel folgt. Das Ziel behält seinen Namen. Gespeichert wird wie bei Makros nicht
        jedes Mal, sondern mit der nächsten Änderung an der Show."""
        old, new = (tuple(map(int, ref.split("."))) for ref in (source, target))
        if old not in self.presets:
            raise ParseError(f"Preset {source} gibt es nicht")
        label = self.presets[new].label if new in self.presets else ""
        self._cmd_clearall(Command(action="clearall"))
        self._cmd_copy_preset(Command(action="copy_preset", preset=old, params={"target": new}))
        self.presets[new].label = label

    def preset_holds(self, source: str, target: str) -> bool:
        """Steht in Preset „target“ gerade der Inhalt von „source“?"""
        a, b = (self.presets.get(tuple(map(int, ref.split(".")))) for ref in (source, target))
        return bool(a and b) and ((a.values, a.phasers, a.relative, a.universal)
                                  == (b.values, b.phasers, b.relative, b.universal))

    def _refresh_preset(self, key: tuple[int, int], depth: int = 0) -> int:
        """Überträgt den neuen Inhalt eines Presets auf alles, was damit verknüpft ist."""
        p, ref, changed = self.presets[key], f"{key[0]}.{key[1]}", 0

        def update_steps(phasers: list[Phaser]) -> bool:
            hit = [x for x in phasers if ref in x.refs and x.fixtures]
            for x in hit:
                v = p.values_for(self, x.fixtures[0]).get(x.attribute)
                x.steps = [v if r == ref else old for r, old in zip(x.refs, x.steps)]
            return bool(hit)

        for other in list(self.presets.values()):
            if update_steps(other.phasers) and depth < 8:
                self._refresh_preset((other.ptype, other.number), depth + 1)
        content: dict[tuple, dict] = {}           # gleiche Geräte bekommen dasselbe, spart bei großen Shows viel Zeit
        for s in self.sequences.values():
            for cue in s.cues.values():
                hit = update_steps(cue.phasers)
                for link in cue.links:
                    if link.preset == ref:
                        self._apply_link(cue, link, p, content)
                        hit = True
                changed += hit
        return changed

    # Farbe eines Presets von der Bedienseite aus ändern
    def _follows(self, p: Preset, values: Values, phasers: list[Phaser], tolerance: float = 1e-6) -> dict[int, list[str]]:
        """Fixtures, deren Werte genau denen des Presets entsprechen, mit dessen Attributen."""
        moving = {(fid, x.attribute) for x in phasers for fid in x.fixtures}
        out = {}
        for fid, attrs in values.items():
            want = p.values_for(self, fid) if fid in self.patch else {}
            if want and all(v is not None and attrs.get(a) is not None and abs(attrs[a] - v) <= tolerance
                            and (fid, a) not in moving for a, v in want.items()):
                out[fid] = list(want)
        return out

    def _link_programmer(self, cue: Cue) -> None:
        """Neu gespeicherte Werte aus einem Preset folgen ihm künftig, überschriebene nicht mehr dem alten."""
        for link in cue.links:
            link.keep(lambda f: not set(link.attributes) & self.programmer.get(f, {}).keys())
        cue.links = [x for x in cue.links if x.fixtures]
        for ref in sorted({r for refs in self.prog_presets.values() for r in refs.values()}):
            p = self.presets.get(tuple(map(int, ref.split("."))))
            mine = {f: v for f, v in self.programmer.items() if ref in self.prog_presets.get(f, {}).values()}
            if p and not p.phasers:
                self._add_links(cue, ref, self._follows(p, mine, cue.phasers))

    @staticmethod
    def _add_links(cue: Cue, ref: str, fixtures: dict[int, list[str]]) -> None:
        if fixtures:
            cue.links.append(PresetLink(ref, list(fixtures), sorted({a for x in fixtures.values() for a in x})))

    def preset_cues(self, key: tuple[int, int], link: bool = False) -> dict[str, int]:
        """Zählt Cues, die dem Preset folgen, und solche mit gleichen Werten ohne Verknüpfung (link: verknüpfen)."""
        p, ref = self.presets.get(key), f"{key[0]}.{key[1]}"
        linked = similar = 0
        for s in self.sequences.values() if p else ():
            for cue in s.cues.values():
                follows = any(x.preset == ref for x in cue.links) or any(ref in x.refs for x in cue.phasers)
                known = {(f, a) for x in cue.links for f in x.fixtures for a in x.attributes}
                free = {f: attrs for f, attrs in self._follows(p, cue.values, cue.phasers, 0.5).items()
                        if not any((f, a) in known for a in attrs)} if not p.phasers else {}
                if link:
                    self._add_links(cue, ref, free)
                    follows, free = follows or bool(free), {}
                linked += follows
                similar += bool(free) and not follows
        return {"linked": linked, "similar": similar}

    def _rgb_values(self, fid: int, rgb: tuple[float, float, float]) -> dict[str, float]:
        """Farbe (0..1) auf die Farbmischung des Geräts umgerechnet. Leer, wenn es keine hat."""
        out: dict[str, float] = {}
        names = {c: self.match_attribute(fid, f"ColorAdd_{c}") for c in ("R", "G", "B", "W")}
        if all(names[c] for c in "RGB"):
            white = min(rgb) if names["W"] else 0.0         # Weißanteil übernimmt die weiße LED
            out = {names[c]: (v - white) * 100.0 for c, v in zip("RGB", rgb)}
            if names["W"]:
                out[names["W"]] = white * 100.0
            # weitere LEDs wie Amber oder UV würden die gewählte Farbe verfälschen
            out.update({a: 0.0 for a in self.attributes(fid) if a.startswith(("ColorAdd_", "ColorRGB_")) and a not in out})
        cmy = [self.match_attribute(fid, f"ColorSub_{c}") for c in "CMY"]
        if all(cmy) and not out:
            out = {a: (1.0 - v) * 100.0 for a, v in zip(cmy, rgb)}
        return out

    def _wheel_colors(self, number: int) -> list[tuple[tuple[float, ...], Preset]]:
        """Farben der übrigen Color-Presets. Sie verraten, welche Stellung eines Farbrads zu welcher Farbe gehört."""
        found = []
        for key in sorted(k for k in self.presets if k[0] == 4 and k[1] != number):
            if color := self.preset_color(key[1]):
                found.append((_rgb(color), self.presets[key]))
        return found

    def _wheel_values(self, fid: int, rgb: tuple[float, ...], known: list[tuple[tuple[float, ...], Preset]]) -> dict[str, float]:
        """Farbrad auf die nächstliegende Farbe. Leer, wenn das Gerät Farben mischt oder kein Preset sein Farbrad kennt."""
        wheel = next((a for a in self.attributes(fid) if re.fullmatch(r"Color\d+", a)), None)
        if wheel is None or not max(rgb):
            return {}
        places: dict[float, tuple[float, ...]] = {}
        for color, p in known:
            v = p.values_for(self, fid).get(wheel)
            if v is not None and max(color):      # Farben, die das Rad nicht hat, stehen oft auf offen. Es zählt das erste Preset
                places.setdefault(round(v, 2), color)
        if len(places) < 2:
            return {}
        def distance(color: tuple[float, ...]) -> float:      # Helligkeit macht der Dimmer
            return sum((a / max(color) - b / max(rgb)) ** 2 for a, b in zip(color, rgb))
        return {wheel: min(places, key=lambda v: distance(places[v]))}

    def can_pick_color(self, number: int) -> bool:
        p = self.presets.get((4, number))
        return any(self._rgb_values(f, (1, 1, 1)) for f in (self._preset_fixtures(p) if p else self.patch))

    def _preset_fixtures(self, p: Preset) -> list[int]:
        return [f for f in dict.fromkeys([*p.values, *(f for x in p.phasers for f in x.fixtures)]) if f in self.patch]

    def set_preset_color(self, number: int, color: str) -> None:
        """Speichert die Farbe „#rrggbb“ in Color-Preset 4.number. Cues und Programmer, die es benutzen, folgen."""
        rgb = _rgb(color)
        key, ref = (4, number), f"4.{number}"
        p = self.presets.get(key)
        fixtures = self._preset_fixtures(p) if p else list(self.patch)       # neues Preset: alle Farblampen
        known = self._wheel_colors(number)
        new = {f: v for f in fixtures if (v := self._rgb_values(f, rgb) or self._wheel_values(f, rgb, known))}
        if not new:
            raise ParseError(f"Preset {ref} enthält keine Geräte mit Farbmischung")
        live = {}
        if p is None:
            p = self.presets[key] = Preset(4, number, label="")
        else:
            mine = {f: v for f, v in self.programmer.items() if self.prog_presets.get(f, {}).get(4) == ref}
            live = self._follows(p, mine, self.prog_phasers)
        p.values = {**p.values, **new}
        p.phasers = _without(p.phasers, lambda fid, attr: fid in new and feature_of(attr) == 4)
        for fid in live:
            self.programmer[fid].update(p.values_for(self, fid))
        self._refresh_preset(key)

    def preset_color(self, number: int) -> Optional[str]:
        """Farbe des ersten Geräts mit Farbmischung im Preset als „#rrggbb“."""
        p = self.presets.get((4, number))
        for fid, vals in p.values.items() if p else ():
            if fid in self.patch and (names := self._mix_names(fid)):
                return _mixed(vals, names)
        return None

    def _mix_names(self, fid: int) -> dict[str, str]:
        """Attribute der Farbmischung: {"R": …, "G": …, "B": …, "W": …} oder {"C": …, "M": …, "Y": …}."""
        for kind, keys in (("Add", "RGBW"), ("Sub", "CMY")):
            if self.match_attribute(fid, f"Color{kind}_{keys[0]}"):
                return {k: a for k in keys if (a := self.match_attribute(fid, f"Color{kind}_{k}"))}
        return {}

    def preset_colors(self, number: int) -> list[str]:
        """Farben, die in Color-Preset 4.number stehen, ohne Wiederholung. Mehrere bei bunten Presets und Farbphasern.

        Gezählt werden nur Geräte vom Typ des ersten: andere Typen brauchen für dieselbe Farbe oft andere Werte."""
        p = self.presets.get((4, number))
        if p is None:
            return []
        fixtures = self._preset_fixtures(p) or (list(self.patch) if p.universal else [])
        kind = lambda f: (self.patch[f].type_name, self.patch[f].mode)
        first = next((f for f in fixtures if self._mix_names(f)), None)
        if first is None:
            return self._wheel_shown(p, fixtures)
        names, colors, seen = self._mix_names(first), [], set()
        for fid in fixtures:
            if kind(fid) != kind(first):
                continue
            vals = p.values_for(self, fid)
            if not p.phasers:                  # meist haben alle dieselbe Farbe, einmal rechnen genügt
                key = tuple(vals.get(a) for a in names.values())
                if key in seen:
                    continue
                seen.add(key)
            steps = {x.attribute: x.steps or [x.low, x.high] for x in p.phasers if fid in x.fixtures and x.attribute in names.values()}
            if not steps and not any(vals.get(a) is not None for a in names.values()):
                continue
            for i in range(max(map(len, steps.values()), default=1)):
                now = {a: v for a, s in steps.items() if (v := s[i % len(s)]) is not None}
                color = _mixed({**vals, **now}, names)
                if all(_color_gap(color, c) > 24 for c in colors):
                    colors.append(color)
            if len(colors) >= 8:
                break
        return colors[:8]

    def _wheel_shown(self, p: Preset, fixtures: list[int]) -> list[str]:
        """Nur Geräte mit Farbrad: die Farbe verrät ein anderes Color-Preset mit derselben Stellung."""
        known, colors = self._wheel_colors(p.number), []
        for fid in fixtures:
            wheel = next((a for a in self.attributes(fid) if re.fullmatch(r"Color\d+", a)), None)
            place = p.values_for(self, fid).get(wheel) if wheel else None
            if place is None:
                continue
            for rgb, other in known:
                v = other.values_for(self, fid).get(wheel)
                if v is not None and abs(v - place) < 0.01:
                    color = "#" + "".join(f"{round(c * 255):02x}" for c in rgb)
                    if color not in colors:
                        colors.append(color)
                    break
        return colors[:8]

    def _refresh_group(self, number: int, before: list[int]) -> None:
        """Berechnet die Rezepte der Gruppe neu: Werte weg von den alten Fixtures, hin zu den neuen."""
        contents: dict[str, dict[tuple, dict]] = {}
        for s in self.sequences.values():
            for cue in s.cues.values():
                self._recook(cue, [r for r in cue.recipes if r.group == number], {number: before}, contents)

    def _refresh_matricks(self, before: dict[int, MAtrick]) -> int:
        """Berechnet die Rezepte neu, bei denen diese Verteilungen (mit bisherigem Inhalt) jetzt anders wirken.

        Die übrigen behalten, was grandMA3 berechnet hat. Liefert die Zahl der geänderten Cues."""
        known: dict[tuple, bool] = {}

        def differs(r: CueRecipe) -> bool:
            key = (r.source, r.group, r.preset, *r.matricks.items())
            if key not in known:
                known[key] = self._spread(r, before[r.source]) != self._spread(r, self.matricks_pool[r.source])
            return known[key]

        contents: dict[str, dict[tuple, dict]] = {}
        changed = 0
        fixtures = {n: set(g.fixtures) for n, g in self.groups.items()}
        for s in self.sequences.values():
            for cue in s.cues.values():
                hit = {id(r) for r in cue.recipes if r.source in before and r.group in fixtures and differs(r)}
                if not hit:
                    continue
                # Rezepte auf denselben Geräten mitrechnen, damit die Reihenfolge stimmt und Frei gewordenes wieder gilt
                touched = set().union(*(fixtures[r.group] for r in cue.recipes if id(r) in hit))
                while more := [r for r in cue.recipes if id(r) not in hit and fixtures.get(r.group, set()) & touched]:
                    hit |= {id(r) for r in more}
                    touched |= set().union(*(fixtures[r.group] for r in more))
                self._recook(cue, [r for r in cue.recipes if id(r) in hit], {}, contents)
                changed += 1
        return changed

    def _spread(self, r: CueRecipe, source: Optional[MAtrick]) -> PresetLink:
        """Wie das Rezept sein Preset auf die Gruppe verteilt."""
        p = self.presets.get(tuple(map(int, r.preset.split("."))))
        matrick = source.overridden(MAtrick(**r.matricks)) if source else MAtrick(**r.matricks)
        places = {f: c for f, c in self.groups[r.group].places().items() if f in self.patch}
        grid = list(places.values())
        used = [x for x in zip(places, matrick.spread(grid), matrick.signs(grid), matrick.speeds(grid)) if x[1] is not None]
        link = PresetLink(r.preset, [x[0] for x in used])
        if p is not None and (p.phasers or p.relative):
            link.phases = [x[1] for x in used]
            link.speeds = [x[3] or 0.0 for x in used] if any(x[3] for x in used) else []
        if p is not None and any(x[2] != 1 for x in used) and (names := p.mirrored(matrick.mirror)):
            link.mirror, link.signs = names, [x[2] for x in used]
        return link

    def _recook(self, cue: Cue, wanted: list[CueRecipe], before: dict[int, list[int]],
                contents: dict[str, dict[tuple, dict]]) -> None:
        """Berechnet diese Rezepte der Cue neu. `before`: bisherige Fixtures der Gruppen, sonst die jetzigen."""
        recipes = [(r, p) for r in wanted if r.group in self.groups
                   and (p := self.presets.get(tuple(map(int, r.preset.split("."))))) is not None]
        if not recipes:
            return
        groups = {r.group for r, _ in recipes}
        old = {n: [f for f in before.get(n, self.groups[n].fixtures) if f in self.patch] for n in groups}
        gone: dict[str, set[int]] = {}
        drop, shifted = set(), set()
        for r, p in recipes:
            gone.setdefault(r.preset, set()).update(old[r.group])
            cache = contents.setdefault(r.preset, {})
            link = PresetLink(r.preset, old[r.group])
            drop |= {(fid, a) for fid in link.fixtures for a in self._cached_content(link, p, fid, cache)
                     if self._passes(r, fid, a, cache)}
            shifted |= {(fid, x.attribute) for x in p.relative for fid in link.fixtures
                        if self._passes(r, fid, x.attribute, cache)}
        for link in cue.links:
            if (left := gone.get(link.preset)) is not None:
                drop |= {(f, a) for f in link.fixtures if f in left for a in link.attributes}
                link.keep(lambda f: f not in left)
        for fid, attr in drop:
            cue.values.get(fid, {}).pop(attr, None)
        cue.phasers = _without(cue.phasers, lambda fid, attr: (fid, attr) in drop)
        cue.phasers = _without(cue.phasers, lambda fid, attr: (fid, attr) in shifted, relative=True)
        fresh: list[PresetLink] = []
        for r, p in recipes:                    # spätere Rezepte gewinnen
            link = self._spread(r, self.matricks_pool.get(r.source))
            self._apply_link(cue, link, p, contents[r.preset], r)
            cue.phasers = _replace_relative(cue.phasers, _linked_phasers(
                link, p.relative, lambda fid, a: self._passes(r, fid, a, contents[r.preset]), r.speed_master))
            for x in fresh:
                if set(x.fixtures) <= set(link.fixtures):
                    x.attributes = [a for a in x.attributes if a not in link.attributes]
            fresh.append(link)
        cue.links = [x for x in cue.links if x.fixtures] + [x for x in fresh if x.attributes and x.fixtures]

    def _passes(self, r: Optional[CueRecipe], fid: int, attr: str, cache: dict[tuple, dict]) -> bool:
        """Lässt der Filter des Rezepts dieses Attribut des Geräts durch?"""
        if r is None or not r.attributes:
            return True
        key = ("filter", self.patch[fid].type_name, self.patch[fid].mode, *r.attributes)
        if key not in cache:
            cache[key] = {self.match_attribute(fid, a): True for a in r.attributes}
        return attr in cache[key]

    def _cached_content(self, link: PresetLink, p: Preset, fid: int, cache: dict[tuple, dict]) -> dict:
        own = p.universal and fid not in p.values and not p.phasers
        key = ((self.patch[fid].type_name, self.patch[fid].mode) if own else fid, tuple(link.attributes))
        if key not in cache:
            cache[key] = self._link_content(link, p, fid)
        return cache[key]

    def _link_content(self, link: PresetLink, p: Preset, fid: int) -> dict[str, Optional[float]]:
        """Alle Attribute, die der Link am Fixture setzt, mit festem Wert oder None."""
        vals = p.values_for(self, fid)
        moving = {x.attribute for x in p.phasers if fid in x.fixtures}
        return {a: vals.get(a) for a in {*link.attributes, *vals, *moving} if self.match_attribute(fid, a) == a}

    def _apply_link(self, cue: Cue, link: PresetLink, p: Preset, content: dict[tuple, dict],
                    recipe: Optional[CueRecipe] = None) -> None:
        moving = {(fid, x.attribute) for x in p.phasers for fid in x.fixtures}
        touched: set[tuple[int, str]] = set()
        for fid in link.fixtures:
            if fid not in self.patch:
                continue
            for attr, value in self._cached_content(link, p, fid, content).items():
                if not self._passes(recipe, fid, attr, content):
                    continue
                touched.add((fid, attr))
                if (fid, attr) in moving:
                    cue.values.get(fid, {}).pop(attr, None)
                else:                       # was das Preset nicht mehr enthält, gibt die Cue frei
                    cue.values.setdefault(fid, {})[attr] = _mirror(value, link.sign(fid, attr))
        cue.phasers = _without(cue.phasers, lambda fid, attr: (fid, attr) in touched)
        cue.phasers += _linked_phasers(link, p.phasers, lambda fid, attr: (fid, attr) in touched,
                                       recipe.speed_master if recipe else 0)
        link.attributes = sorted({a for _, a in touched} | set(link.attributes))

    # ------------------------------------------------------------ Executor-Seiten
    def executor_sequence(self, ref: tuple[Optional[int], int]) -> int:
        page = ref[0] if ref[0] is not None else self.current_page
        seq = self.pages.get(page, {}).get(ref[1])
        if seq is None:
            raise ParseError(f"Executor {page}.{ref[1]} ist leer")
        return seq

    def auto_assign(self, seq: int) -> Optional[int]:
        """Neue Sequenz auf den ersten freien Fader-Executor (201–215) der aktuellen Seite legen."""
        if any(seq in ex.values() for ex in self.pages.values()):
            return None
        page = self.pages.setdefault(self.current_page, {})
        for n in EXECUTOR_SLOTS:
            if n not in page:
                page[n] = seq
                return n
        return None

    def _cmd_assign(self, cmd: Command) -> str:
        if cmd.sequence not in self.sequences:
            raise ParseError(f"Sequenz {cmd.sequence} gibt es nicht")
        page = cmd.executor[0] if cmd.executor[0] is not None else self.current_page
        self.pages.setdefault(page, {})[cmd.executor[1]] = cmd.sequence
        return f"Sequenz {cmd.sequence} auf Executor {page}.{cmd.executor[1]}"

    def _cmd_unassign(self, cmd: Command) -> str:
        page = cmd.executor[0] if cmd.executor[0] is not None else self.current_page
        if self.pages.get(page, {}).pop(cmd.executor[1], None) is None:
            raise ParseError(f"Executor {page}.{cmd.executor[1]} ist schon leer")
        return f"Executor {page}.{cmd.executor[1]} freigegeben"

    def effective_master(self, s: Sequence, swapping: bool = False) -> float:
        if s.flash:
            return 100.0
        if swapping:
            return 0.0       # Swap: alle anderen Sequenzen sind dunkel
        return s.master

    def _cmd_toggle(self, cmd: Command) -> str:
        s = self.seq(cmd.sequence)
        # Umschalter haben eine eigene Cue zum Ausschalten, beenden allein ließe ihre Variablen stehen
        if s.current is None or self._is_switch(s) and len(s.cues) > 1:
            return self._cmd_go(cmd)
        return self._cmd_off(cmd)

    @staticmethod
    def _is_switch(s: Sequence) -> bool:
        """Sequenz ohne Licht, die in jeder Cue Variablen setzt, z. B. „Gruppe 1 in Farbgruppe 2: an, aus“."""
        return bool(s.cues) and all(_assignments(c.command) and not (c.values or c.phasers or c.recipes)
                                    for c in s.cues.values())

    def current_cue(self, s: Sequence) -> Optional[float]:
        """Laufende Cue. Bei Umschaltern die, deren Variablen gerade gelten, auch direkt nach dem Laden."""
        if not self._is_switch(s):
            return s.current
        held = [n for n in s.ordered()
                if all(self.variables.get(k) == v for k, v in _assignments(s.cues[n].command))]
        return s.current if s.current in held else held[0] if held else None

    def shown_cue(self, s: Sequence) -> Optional[float]:
        """Wie current_cue, aber None, wenn ein Umschalter auf „Off“ oder „Aus“ steht. Danach richtet sich die Anzeige."""
        n = self.current_cue(s)
        return None if n is not None and n in self.off_cues(s) else n

    def off_cues(self, s: Sequence) -> list[float]:
        """Cues „Off“ oder „Aus“ eines Umschalters. Andere Sequenzen schaltet der Befehl Off aus."""
        if not self._is_switch(s):
            return []
        return [n for n in s.ordered() if re.search(r"\b(off|aus)$", s.cues[n].label, re.I)]

    def choose_cue(self, seq_no: int, cue: Optional[float]) -> str:
        """Genau diese Cue starten, None schaltet die Sequenz aus."""
        if cue is None:
            cue = next(iter(self.off_cues(self.seq(seq_no))), None)
        msg = self.execute(f"Off Sequence {seq_no}" if cue is None else f"Goto Cue {cue_text(cue)} Sequence {seq_no}")
        for cb in self.listeners:
            cb()
        return msg

    def _cmd_top(self, cmd: Command) -> str:
        s = self.seq(cmd.sequence)
        order = s.ordered()
        if not order:
            raise ParseError(f"Sequenz {s.number} hat keine Cues")
        return self._start(s, order[0])

    def exec_functions(self, number: int, page: Optional[int] = None) -> list[str]:
        page = page if page is not None else self.current_page
        return self.exec_buttons.get(f"{page}.{number}", ["go", "off"])

    def set_exec_functions(self, number: int, functions: list[str], page: Optional[int] = None) -> None:
        if len(functions) != 2 or any(f not in EXEC_FUNCTIONS for f in functions):
            raise ParseError(f"Tastenfunktionen: zwei aus {', '.join(EXEC_FUNCTIONS)}")
        page = page if page is not None else self.current_page
        self.exec_buttons[f"{page}.{number}"] = list(functions)
        self.save()

    def exec_button(self, number: int, button: int, down: bool) -> Optional[str]:
        """Taste 1 oder 2 eines Executors der aktuellen Seite drücken/loslassen."""
        seq_no = self.executor_sequence((None, number))
        return self.press_sequence(seq_no, self.exec_functions(number)[button - 1], down)

    def press_sequence(self, seq_no: int, fn: str, down: bool) -> Optional[str]:
        """Executor-Funktion (go, flash …) auf eine Sequenz anwenden, beim Drücken und beim Loslassen."""
        s = self.seq(seq_no)
        msg = None
        simple = {"go": "Go", "goback": "GoBack", "off": "Off", "toggle": "Toggle", "top": "Top"}
        if fn in simple:
            if down:
                msg = self.execute(f"{simple[fn]} Sequence {seq_no}")
        elif fn == "temp":
            if down and s.current is None:
                msg = self.execute(f"Go Sequence {seq_no}")
            elif not down:
                msg = self.execute(f"Off Sequence {seq_no}")
        elif fn in ("flash", "swap"):
            if down:
                s.flash = True
                if fn == "swap":
                    self.swap_seq = s.number
                if s.current is None and s.cues:
                    s.auto_off = True
                    self._goto(s, s.ordered()[0])
                    s.fade_time = 0.0          # Flash ist sofort da
            else:
                s.flash = False
                if self.swap_seq == s.number:
                    self.swap_seq = None
                if s.auto_off:
                    s.auto_off = False
                    s.current = None
                    s.fade_from = {}
        for cb in self.listeners:
            cb()
        return msg

    def press_cue(self, seq_no: int, fn: str, cue: float) -> str:
        """Taste mit fester Cue: go und goto starten sie, toggle schaltet die Sequenz aus, wenn sie schon läuft."""
        return self.choose_cue(seq_no, None if fn == "toggle" and self.shown_cue(self.seq(seq_no)) == cue else cue)

    def press_solo(self, seq_no: int, fn: str, others: set[int], cue: Optional[float] = None) -> Optional[str]:
        """Wie press_sequence, schaltet beim Start aber `others` aus und blendet von ihnen über."""
        now = time.monotonic()
        running = [s for n, s in sorted(self.sequences.items())
                   if n in others and n != seq_no and s.current is not None]
        fading: Values = {}
        for o in running:
            for fid, attrs in self._sequence_values(o, now).items():
                f = fading.setdefault(fid, {})
                f.update(attrs)
                if "Dimmer" in attrs:
                    f["Dimmer"] = attrs["Dimmer"] * o.master / 100.0
        msg = self.press_sequence(seq_no, fn, True) if cue is None else self.press_cue(seq_no, fn, cue)
        s = self.seq(seq_no)
        if s.current is not None:
            for o in running:
                o.current = None
                o.fade_from = {}
            for fid, attrs in s.fade_from.items():
                fading.setdefault(fid, {}).update(attrs)
            s.fade_from = fading
        return msg

    def fade_sequence(self, seq_no: int, value: float) -> None:
        """Fader, der die Sequenz auch startet und bei 0 ausschaltet."""
        s = self.seq(seq_no)
        if value <= 0:
            s.current = None
            s.fade_from = {}
            s.master = 100.0         # sonst bliebe die Sequenz beim nächsten Start per Taste dunkel
            return
        s.master = value
        if s.current is None:
            self._cmd_go(Command(action="go", sequence=seq_no))
            s.fade_time = 0.0        # der Fader ist die Überblendung

    # ------------------------------------------------------------ Makros
    def _cmd_store_macro(self, cmd: Command) -> str:
        n = cmd.params["number"]
        m = self.macros.get(n) or Macro(n)
        if "text" in cmd.params:
            m.lines = parse_macro_text(cmd.params["text"])
        if "label" in cmd.params:
            m.label = cmd.params["label"]
        self.macros[n] = m
        return f"Makro {n} gespeichert ({len(m.lines)} Zeilen)"

    def _cmd_delete_macro(self, cmd: Command) -> str:
        if self.macros.pop(cmd.params["number"], None) is None:
            raise ParseError(f"Makro {cmd.params['number']} gibt es nicht")
        return f"Makro {cmd.params['number']} gelöscht"

    def _cmd_macro(self, cmd: Command) -> str:
        m = self.find_macro(cmd.params["number"])
        if self._macro_depth >= 8:
            raise ParseError("Makros rufen sich zu tief gegenseitig auf")
        self._macro_depth += 1
        missed = []
        try:
            for i, line in enumerate(m.lines, 1):
                try:
                    self.execute(line)
                except ParseError as e:
                    if _only_playback(line):      # fehlt eine Sequenz oder Variable, läuft der Rest wie in grandMA3
                        missed.append(f" (Zeile {i}: {e})")
                        continue
                    raise ParseError(f"Makro {m.number}, Zeile {i} ({line}): {e}")
        finally:
            self._macro_depth -= 1
        return f"Makro {m.number} {m.label} ausgeführt".replace("  ", " ").strip() + "".join(missed)

    def set_macro(self, n: int, lines: list[str], label: str = "", color: str = "") -> None:
        self.macros[n] = Macro(n, lines, label, color)
        self.save()

    # ------------------------------------------------------------ Layouts und Views
    def ui_data(self) -> dict:
        return {
            "layouts": [dump(l) for l in sorted(self.layouts.values(), key=lambda l: l.number)],
            "views": [dump(v) for v in sorted(self.views.values(), key=lambda v: v.number)],
            "macros": [dump(m) for m in sorted(self.macros.values(), key=lambda m: m.number)],
            "exec_functions": list(EXEC_FUNCTIONS),
            "midi": {k: dump(b) for k, b in self.midi_map.items()},
            "panel": dump(self.panel),
            "panel_help": PANEL_HELP,
        }

    def _cmd_page(self, cmd: Command) -> str:
        page = cmd.params.get("page", self.current_page + cmd.params.get("delta", 0))
        if page < 1:
            raise ParseError("Seite 1 ist die erste")
        self.current_page = page
        return f"Seite {page}"

    def _cmd_master(self, cmd: Command) -> str:
        s = self.seq(cmd.sequence)
        s.master = cmd.value
        return f"Sequenz {s.number} Master = {cmd.value:g} %"

    def _cmd_clear(self, cmd: Command) -> str:
        if self.selection:
            self.selection = []
            return "Auswahl gelöscht"
        self._clear_programmer()
        return "Programmer gelöscht"

    def _clear_programmer(self) -> None:
        self.programmer.clear()
        self.prog_phasers.clear()
        self.prog_presets.clear()

    def _cmd_group_master(self, cmd: Command) -> str:
        if cmd.group not in self.groups:
            raise ParseError(f"Gruppe {cmd.group} gibt es nicht")
        self.groups[cmd.group].master = cmd.value
        return f"Groupmaster {cmd.group} = {cmd.value:g} %"

    def _cmd_clearall(self, cmd: Command) -> str:
        self.selection = []
        self._clear_programmer()
        self.matricks = MAtrick()         # sonst landete sie mit dem nächsten Store MAtricks in einer anderen
        return "Auswahl und Programmer gelöscht"

    def _cmd_store(self, cmd: Command) -> str:
        if not self.programmer and not self.prog_phasers:
            raise ParseError("Programmer ist leer, nichts zu speichern")
        s = self.seq(cmd.sequence)
        self.selected_sequence = s.number
        cue = s.cues.get(cmd.cue) or Cue(cmd.cue)
        for fid, attrs in self.programmer.items():          # Merge wie MA-Standard
            cue.values.setdefault(fid, {}).update(attrs)
        if self.prog_phasers:
            cue.phasers = [Phaser(**asdict(p)) for p in self.prog_phasers]
        self._link_programmer(cue)
        if "fade" in cmd.params:
            cue.fade = cmd.params["fade"]
        if "label" in cmd.params:
            cue.label = cmd.params["label"]
        s.cues[cmd.cue] = cue
        self.auto_assign(s.number)
        self._clear_programmer()
        self.selection = []
        return f"Sequenz {s.number} Cue {cmd.cue:g} gespeichert"

    def change(self, obj: Sequence | Cue, **fields) -> None:
        """Ändert Felder und merkt sich ihren Wert davor. Was eine Cue oder ein Makro ändert, gehört zum Ablauf der Show."""
        for key, value in fields.items():
            if self._macro_depth:
                obj.original.pop(key, None)
            elif value != getattr(obj, key) and obj.original.setdefault(key, getattr(obj, key)) == value:
                del obj.original[key]
            setattr(obj, key, value)

    def _cmd_label_sequence(self, cmd: Command) -> str:
        s = self.sequences.get(cmd.sequence)
        if s is None:
            raise ParseError(f"Sequenz {cmd.sequence} gibt es nicht")
        self.change(s, label=cmd.params["label"])
        return f"Sequenz {s.number} heißt jetzt '{s.label}'"

    def _cmd_set_priority(self, cmd: Command) -> str:
        numbers = self.find_sequences(cmd.sequence) if isinstance(cmd.sequence, str) else [cmd.sequence]
        for n in numbers:
            if n not in self.sequences:
                raise ParseError(f"Sequenz {n} gibt es nicht")
            self.change(self.sequences[n], priority=cmd.params["priority"])
        return f"Sequenz {_fmt_ids(sorted(numbers))}: Priorität {cmd.params['priority']}"

    # ------------------------------------------------------------ Speed Master
    def speed(self, ref: int | str) -> SpeedMaster:
        """Speed Master nach Nummer (wird bei Bedarf angelegt) oder Name."""
        if isinstance(ref, str) and (m := re.fullmatch(r"3\.([1-9]\d{0,2})", ref)):        # so zählt grandMA3 alle Master
            ref = int(m[1])
        if isinstance(ref, str):
            found = _match_names({n: m.name for n, m in self.speed_masters.items()}, ref)
            if not found:
                raise ParseError(f"Speed Master '{ref}' gibt es nicht")
            return self.speed_masters[found[0]]
        if not 1 <= ref <= 999:
            raise ParseError("Speed Master haben die Nummern 1 bis 999")
        return self.speed_masters.setdefault(ref, SpeedMaster(ref))

    def speed_info(self, number: int) -> dict:
        m = self.speed_masters.get(number) or SpeedMaster(number)
        return {"number": number, "label": m.name, "bpm": m.bpm}

    def _cmd_speed(self, cmd: Command) -> str:
        m = self.speed(cmd.params["master"])
        m.set_bpm(cmd.value)
        return f"{m.name} = {m.bpm:g} BPM"

    def _cmd_speed_tap(self, cmd: Command) -> str:
        m = self.speed(cmd.params["master"])
        return f"{m.name} = {m.bpm:g} BPM" if m.tap() else f"{m.name}: im Takt weiter tippen"

    def _cmd_label_speed(self, cmd: Command) -> str:
        m = self.speed(cmd.params["master"])
        m.label = cmd.params["label"]
        return f"Speed Master {m.number} heißt jetzt '{m.name}'"

    def _cmd_sequence_speed(self, cmd: Command) -> str:
        ref = cmd.params.get("master")
        none = ref == 0 or isinstance(ref, str) and ref.lower() == "none"
        number = 0 if ref is None or none else self.speed(ref).number
        numbers = self.find_sequences(cmd.sequence) if isinstance(cmd.sequence, str) else [cmd.sequence]
        scale = cmd.params.get("scale")
        if isinstance(scale, str) and (scale := speed_scale(scale)) is None:         # aus einer Variablen
            raise ParseError(f"SpeedScale '{cmd.params['scale']}' gibt es nicht, möglich sind z. B. One, Mul2 und Div4")
        for n in numbers:
            s = self.sequences.get(n)
            if s is None:
                raise ParseError(f"Sequenz {n} gibt es nicht")
            self.change(s, **({"speed_scale": scale} if ref is None else {"speed_master": number}))
        what = f"mal {scale:g}" if ref is None else "ohne Speed Master" if none else self.speed(number).name
        return f"Sequenz {_fmt_ids(sorted(numbers))}: Tempo {what}"

    def _phaser_time(self, p: Phaser, now: float, s: Optional[Sequence] = None) -> float:
        """Zeit, in der der Phaser läuft. Ein Speed Master auf 60 BPM entspricht der echten Zeit.

        Der Multiplikator der Sequenz gilt für alle ihre Phaser, auch ohne Speed Master oder mit einem eigenen.
        """
        m = self.speed_masters.get(p.speed_master or (s.speed_master if s else 0))
        return (m.beats(now) if m else now) * (s.speed_scale if s else 1.0)

    def _start(self, s: Sequence, target: float) -> str:
        """Cue starten, liefert die Meldung für das Log."""
        errors = self._goto(s, target)
        return f"Sequenz {s.number}: Cue {target:g}" + "".join(f" (Befehl der Cue: {e})" for e in errors)

    def _goto(self, s: Sequence, target: float) -> list[str]:
        """Cue starten und ihren Befehl ausführen. Fehler darin halten die Cue nicht auf."""
        now = time.monotonic()
        s.fade_from = self._sequence_values(s, now)
        s.current = target
        s.fade_start = now
        s.fade_time = s.cues[target].fade
        errors = []
        if s.cues[target].command:
            if self._macro_depth >= 8:
                return ["Cues und Makros rufen sich zu tief gegenseitig auf"]
            self._macro_depth += 1
            try:
                for line in split_commands(s.cues[target].command):
                    try:
                        self.execute(line)
                    except ParseError as e:
                        errors.append(str(e))
            finally:
                self._macro_depth -= 1
        return errors

    def _cmd_go(self, cmd: Command) -> str:
        if cmd.cue is not None:
            return self._cmd_goto(cmd)
        s = self.seq(cmd.sequence)
        order = s.ordered()
        if not order:
            raise ParseError(f"Sequenz {s.number} hat keine Cues")
        current = self.current_cue(s)
        if current is None:
            nxt = order[0]
        else:
            later = [n for n in order if n > current]
            nxt = later[0] if later else order[0]   # am Ende wieder von vorn
        return self._start(s, nxt)

    def _cmd_goback(self, cmd: Command) -> str:
        s = self.seq(cmd.sequence)
        earlier = [n for n in s.ordered() if s.current is not None and n < s.current]
        if not earlier:
            raise ParseError("Keine vorherige Cue")
        return self._start(s, earlier[-1])

    def _cmd_goto(self, cmd: Command) -> str:
        s = self.seq(cmd.sequence)
        cue = self._find_cue(s, cmd.cue)
        if cue is None:
            name = cmd.cue if isinstance(cmd.cue, str) else f"{cmd.cue:g}"
            raise ParseError(f"Cue {name} gibt es in Sequenz {s.number} nicht")
        return self._start(s, cue)

    def _cmd_off(self, cmd: Command) -> str:
        if isinstance(cmd.sequence, str) or "more" in cmd.params:
            numbers: set[int] = set()
            for op, ref in [("+", cmd.sequence), *cmd.params.get("more", [])]:
                try:
                    found = set(self.find_sequences(ref)) if isinstance(ref, str) else {ref}
                except ParseError:
                    if op == "+":
                        raise
                    continue
                numbers = numbers | found if op == "+" else numbers - found
            targets = [self.sequences[n] for n in sorted(numbers) if n in self.sequences]
        else:
            targets = [self.seq(cmd.sequence)] if cmd.sequence is not None else list(self.sequences.values())
        for s in targets:
            s.current = None
            s.fade_from = {}
        return "Sequenz aus" if cmd.sequence is not None else "Alle Sequenzen aus"

    def _cmd_delete(self, cmd: Command) -> str:
        s = self.seq(cmd.sequence)
        if cmd.cue is None:
            self.sequences.pop(s.number, None)
            for ex in self.pages.values():
                for n in [n for n, q in ex.items() if q == s.number]:
                    del ex[n]
            return f"Sequenz {s.number} gelöscht"
        if s.cues.pop(cmd.cue, None) is None:
            raise ParseError(f"Cue {cmd.cue:g} gibt es nicht")
        if s.current == cmd.cue:
            s.current = None
        return f"Cue {cmd.cue:g} gelöscht"

    def _cmd_patch(self, cmd: Command) -> str:
        try:
            ftype = self.library.get(cmd.params["type"])
        except KeyError as e:
            raise ParseError(str(e.args[0]))
        mode = ftype.mode()
        uni, addr = cmd.params["universe"], cmd.params["address"]
        fp = mode.footprint
        if addr + fp * len(cmd.fixtures) - 1 > 512:
            raise ParseError("Fixtures passen nicht mehr in das Universe")
        new = set(range(addr, addr + fp * len(cmd.fixtures)))
        for other in self.patch.values():
            if other.fid in cmd.fixtures or other.universe != uni:
                continue
            ofp = self.library.get(other.type_name).mode(other.mode).footprint
            if new & set(range(other.address, other.address + ofp)):
                raise ParseError(f"Adresse überschneidet sich mit Fixture {other.fid}")
        for i, fid in enumerate(cmd.fixtures):
            old = self.patch.get(fid)
            self.patch[fid] = Patched(fid, ftype.name, mode.name, uni, addr + i * fp, old.invert if old else "")
        return (f"Fixture {_fmt_ids(cmd.fixtures)} = {ftype.name} ab {uni}.{addr:03d} "
                f"({fp} Kanäle je Gerät)")

    def _cmd_unpatch(self, cmd: Command) -> str:
        for fid in cmd.fixtures:
            self.patch.pop(fid, None)
            self.programmer.pop(fid, None)
        self.selection = [f for f in self.selection if f in self.patch]
        return f"Fixture {_fmt_ids(cmd.fixtures)} entfernt"

    def _cmd_phaser(self, cmd: Command) -> str:
        if not self.selection:
            raise ParseError("Keine Fixtures ausgewählt")
        params = dict(cmd.params)
        phase_range = params.pop("phase_range", None)
        p = Phaser(fixtures=list(self.selection), **params)
        if p.steps:
            p.form = "steps"
        if phase_range is not None or not self.matricks.is_default():
            pf, pt = phase_range if phase_range is not None else (0.0, p.phase)
            p.phases = self.matricks.phases(len(p.fixtures), pf, pt)
        self.prog_phasers = [x for x in self.prog_phasers
                             if not (x.attribute == p.attribute and set(x.fixtures) & set(p.fixtures))]
        link = PresetLink("", p.fixtures, mirror=self.matricks.mirror or "",
                          signs=self.matricks.signs([(i, 0) for i in range(len(p.fixtures))]))
        self.prog_phasers += _linked_phasers(link, [p])
        what = f"{len(p.steps)} Steps" if p.steps else p.form
        return f"Phaser {what} auf {p.attribute} für {_fmt_ids(p.fixtures)} ({p.speed:g} BPM)"

    def _cmd_matricks(self, cmd: Command) -> str:
        op = cmd.params["op"]
        m = self.matricks
        if op == "reset":
            self.matricks = MAtrick()
        elif op == "recall":                # ergänzt wie in grandMA3, was schon eingestellt ist
            self.matricks = m.merged(self.matricks_pool[self._find_matricks(cmd.params["value"])[0]])
        elif op == "shuffle":
            m.shuffle = 0 if m.shuffle else 1
        elif op == "phase":
            m.phase_from, m.phase_to = cmd.params["value"]
        else:
            v = int(cmd.params["value"])
            setattr(m, op, v if v > 1 else 0)
        return f"Verteilung: {self.matricks.describe()}"

    def _find_matricks(self, ref: int | str) -> list[int]:
        """Nummern der Verteilungen zu Nummer oder Name, im Namen auch mit *."""
        names = {n: m.label for n, m in self.matricks_pool.items()}
        found = _match_names(names, ref) if isinstance(ref, str) else [ref] if ref in names else []
        if not found:
            raise ParseError(f"Verteilung {ref} gibt es nicht")
        return found

    def _put_matricks(self, new: dict[int, MAtrick]) -> str:
        before = {n: self.matricks_pool[n] for n in new if n in self.matricks_pool}
        self.matricks_pool.update(new)
        cues = self._refresh_matricks(before) if before else 0
        return f"Verteilung {_fmt_ids(sorted(new))} gespeichert ({cues} Cues angepasst)"

    def _targets(self, ref: int | str) -> list[int]:
        """Ziele zum Speichern: eine Nummer darf auch neu sein."""
        return self._find_matricks(ref) if isinstance(ref, str) else [ref]

    def _cmd_store_matricks(self, cmd: Command) -> str:
        new = {}
        for n in self._targets(cmd.params["number"]):
            old = self.matricks_pool.get(n)
            new[n] = old.merged(self.matricks) if old and cmd.params["merge"] else replace(self.matricks)
            new[n].label = cmd.params.get("label", old.label if old else "")
        return self._put_matricks(new)

    def _cmd_copy_matricks(self, cmd: Command) -> str:
        source, new = self.matricks_pool[self._find_matricks(cmd.params["number"])[0]], {}
        for n in self._targets(cmd.params["target"]):
            old = self.matricks_pool.get(n)
            new[n] = old.merged(source) if old and cmd.params["merge"] else replace(
                source, label=old.label if old else source.label)
        return self._put_matricks(new)

    def _cmd_set_matricks(self, cmd: Command) -> str:
        try:
            return self._put_matricks({n: self.matricks_pool[n].with_property(cmd.params["property"], str(cmd.params["value"]))
                                       for n in self._find_matricks(cmd.params["number"])})
        except ValueError as e:
            raise ParseError(str(e))

    def _cmd_phaser_off(self, cmd: Command) -> str:
        self.prog_phasers.clear()
        return "Phaser im Programmer gelöscht"

    # ------------------------------------------------------------ Ausgabe
    def _sequence_values(self, s: Sequence, now: float, under: Optional[Values] = None) -> Values:
        """Werte einer Sequenz samt Überblendung. Was sie vorher nicht hatte, blendet sie aus `under` über,
        sofern dort schon Licht ist."""
        if s.current is None or s.current not in s.cues:
            return {}
        target = s.tracked_state(s.current)
        if s.fade_time <= 0 or now - s.fade_start >= s.fade_time:
            return target
        k = (now - s.fade_start) / s.fade_time
        out: Values = {}
        for fid in set(target) | set(s.fade_from):
            a, b = s.fade_from.get(fid, {}), target.get(fid, {})
            below = under.get(fid, {}) if under else {}
            if not below.get("Dimmer"):
                below = {}
            for attr in set(a) | set(b):
                va = a.get(attr, below.get(attr, b.get(attr, 0.0) if attr != "Dimmer" else 0.0))
                vb = b.get(attr, 0.0 if attr == "Dimmer" else va)
                out.setdefault(fid, {})[attr] = va + (vb - va) * k
        return out

    def _playback_order(self) -> list[tuple[Sequence, Optional[bool]]]:
        """Laufende Sequenzen in der Reihenfolge, in der sie sich überschreiben, die stärkste zuletzt.

        Wie in grandMA3 heben Swap und HTP nur den Dimmer an, die übrigen Werte laufen auf der Stufe LTP mit.
        Dafür steht die Sequenz zweimal in der Liste: False = alles außer dem Dimmer, True = nur der Dimmer.
        """
        entries = []
        for s in self.sequences.values():
            if s.current not in s.cues:
                continue
            level = PRIORITIES.index(s.priority)
            parts = [(level, None)]
            if s.priority in ("Swap", "HTP"):
                parts = [(PRIORITIES.index("LTP"), False), (level, True)]
            entries += [((-lv, s.fade_start, s.number), s, part) for lv, part in parts]
        return [(s, part) for _, s, part in sorted(entries, key=lambda e: e[0])]

    def current_values(self, now: Optional[float] = None) -> Values:
        """Logische Werte aller Fixtures (Prozent), inkl. Default, Sequenzen, Programmer, Phaser."""
        now = time.monotonic() if now is None else now
        vals: Values = {}
        for fid in self.patch:
            vals[fid] = self.defaults(fid)
        relative: list[tuple[Phaser, float, float]] = []      # Phaser, Master, Zeit
        swapping = any(q.flash and self.swap_seq == q.number for q in self.sequences.values())

        def play(s: Sequence, part: Optional[bool]) -> None:
            """part: None = alle Werte, True = nur Dimmer, False = alle anderen."""
            factor = self.effective_master(s, swapping) / 100.0
            htp = s.priority == "HTP"
            before: dict[int, float] = {}

            def put(fid: int, attr: str, v: float) -> None:
                if attr == "Dimmer":         # der Master blendet vom Licht darunter über (Soft LTP)
                    low = before.setdefault(fid, vals[fid].get(attr, 0.0))
                    v = max(low, v * factor) if htp else low + (v - low) * factor
                vals[fid][attr] = v

            for fid, attrs in self._sequence_values(s, now, vals).items():
                if fid in vals:
                    for attr, v in attrs.items():
                        if part is None or part == (attr == "Dimmer"):
                            put(fid, attr, v)
            for p in s.cues[s.current].phasers:
                if part is not None and part != (p.attribute == "Dimmer"):
                    continue
                if p.relative:
                    relative.append((p, factor if p.attribute == "Dimmer" else 1.0, self._phaser_time(p, now, s)))
                    continue
                t = self._phaser_time(p, now, s)
                for i, fid in enumerate(p.fixtures):
                    if fid in vals:
                        put(fid, p.attribute, p.value(i, t, vals[fid].get(p.attribute, 0.0)))

        def add_relative() -> None:          # relative wirken auf den fertigen Wert
            for p, factor, t in relative:
                for i, fid in enumerate(p.fixtures):
                    if fid in vals:
                        base = vals[fid].get(p.attribute, 0.0)
                        vals[fid][p.attribute] = max(0.0, min(100.0, base + p.value(i, t, base) * factor))
            relative.clear()

        order = self._playback_order()
        for s, part in order:
            if s.priority != "Super":
                play(s, part)
        for fid, attrs in self.programmer.items():
            if fid in vals:
                vals[fid].update(attrs)
        for p in self.prog_phasers:
            t = self._phaser_time(p, now)
            if p.relative:
                relative.append((p, 1.0, t))
                continue
            for i, fid in enumerate(p.fixtures):
                if fid in vals:
                    vals[fid][p.attribute] = p.value(i, t, vals[fid].get(p.attribute, 0.0))
        add_relative()
        for s, part in order:                # Super liegt sogar über dem Programmer
            if s.priority == "Super":
                play(s, part)
        add_relative()
        return vals

    def render(self, now: Optional[float] = None) -> dict[int, bytearray]:
        vals = self.current_values(now)
        universes: dict[int, bytearray] = {}
        gm_all = self.grandmaster / 100.0
        groupmaster: dict[int, float] = {}        # mehrere Gruppen: die Master wirken nacheinander
        for g in self.groups.values():
            if g.master < 100:
                for fid in g.fixtures:
                    groupmaster[fid] = groupmaster.get(fid, 1.0) * g.master / 100.0
        for fid, p in self.patch.items():
            if p.universe < 1:
                continue   # Fixture ohne Adresse: steuerbar, aber ohne DMX-Ausgabe
            buf = universes.setdefault(p.universe, bytearray(512))
            chans = self.channels(fid)
            v = vals[fid]
            gm = gm_all * groupmaster.get(fid, 1.0)
            has_dimmer = any(c.attribute == "Dimmer" for c in chans)
            virt = 1.0 if has_dimmer else v.get("Dimmer", 0.0) / 100.0
            for c in chans:
                pct = v.get(c.attribute, 0.0)
                if c.attribute == "Dimmer":
                    pct = c.to_channel(pct * gm if pct <= 100 or not gm else pct)
                elif not has_dimmer and c.attribute.startswith("Color"):
                    pct *= virt * gm
                n = len(c.offsets)
                maxv = (1 << (8 * n)) - 1
                raw = int(round(max(0.0, min(100.0, pct)) / 100.0 * maxv))
                if p.invert and mirrors(p.invert, c.attribute):
                    raw = maxv - raw
                for i, off in enumerate(c.offsets):
                    addr = p.address + off - 2
                    if 0 <= addr < 512:
                        buf[addr] = (raw >> (8 * (n - 1 - i))) & 0xFF
        universes.setdefault(1, bytearray(512))
        return universes

    # ------------------------------------------------------------ Status / Speichern
    def state(self) -> dict:
        vals = self.current_values()
        return {
            "selection": self.selection,
            "grandmaster": self.grandmaster,
            "selected_sequence": self.selected_sequence,
            "page": self.current_page,
            "executors": [self._executor_state(n) for n in EXECUTOR_SLOTS],
            "fixtures": [{
                "fid": fid, "type": p.type_name, "address": f"{p.universe}.{p.address:03d}" if p.universe else "–",
                "values": {k: round(min(v, 100.0), 1) for k, v in vals[fid].items()},
                "programmer": self.programmer.get(fid, {}),
                "selected": fid in self.selection,
            } for fid, p in sorted(self.patch.items())],
            "groups": [{"number": g.number, "label": g.label, "fixtures": g.fixtures, "master": g.master}
                       for g in sorted(self.groups.values(), key=lambda g: g.number)],
            "presets": [{"type": p.ptype, "number": p.number, "label": p.label,
                         "type_name": PRESET_TYPES[p.ptype],
                         "preview": self._preset_preview(p)}
                        for _, p in sorted(self.presets.items())],
            # Farben hinter den Farbfeldern der Bedienseite, für den Designer
            "panel_colors": {ref: self.preset_colors(int(ref[2:])) for ref in sorted(
                {e.ref if e.kind == "color" else e.source for e in self.panel.elements if e.action == "preset"}) if ref.startswith("4.")},
            "attributes": self.selection_attributes(vals),
            "selection_grid": self.selection_grid(),
            "sequences": [{
                "number": s.number, "current": self.shown_cue(s), "master": s.master, "label": s.label,
                "priority": s.priority, "speed_master": s.speed_master, "speed_scale": s.speed_scale,
                "cues": [{"number": n, "label": s.cues[n].label, "fade": s.cues[n].fade,
                          **({"color": s.cues[n].color} if s.cues[n].color else {})}
                         for n in s.ordered()],
                **({"color": s.color} if s.color else {}),
                **({"changed": True} if s.changed else {}),
            } for s in sorted(self.sequences.values(), key=lambda s: s.number)],
            "speed_masters": [self.speed_info(n) for n in sorted({*range(1, SPEED_MASTERS + 1), *self.speed_masters})],
            "running": self.running_state(),
            "phasers": len(self.prog_phasers),
            "matricks": self.matricks.describe(),
            "matricks_values": {"block": self.matricks.block or 0, "group": self.matricks.group or 0,
                                "wings": self.matricks.wings or 0, "shuffle": bool(self.matricks.shuffle)},
            "macros": [{"number": m.number, "label": m.label, "color": m.color}
                       for m in sorted(self.macros.values(), key=lambda m: m.number)],
        }

    def running_state(self, now: Optional[float] = None) -> list[dict]:
        """Alle laufenden Cues, auch von Sequenzen auf anderen Seiten oder ganz ohne Executor."""
        now = time.monotonic() if now is None else now
        executors: dict[int, list[str]] = {}
        for page, slots in sorted(self.pages.items()):
            for n, seq in sorted(slots.items()):
                executors.setdefault(seq, []).append(f"{page}.{n}")
        swapping = any(q.flash and self.swap_seq == q.number for q in self.sequences.values())
        out = []
        for s in sorted(self.sequences.values(), key=lambda s: s.number):
            if s.current not in s.cues or self.shown_cue(s) is None:
                continue
            cue, order = s.cues[s.current], s.ordered()
            i = order.index(s.current)
            following = order[(i + 1) % len(order)]      # wie Go: nach der letzten Cue wieder von vorn
            elapsed = max(0.0, now - s.fade_start)
            out.append({
                "sequence": s.number, "label": s.label or f"Seq {s.number}", "executors": executors.get(s.number, []),
                "cue": s.current, "cue_label": cue.label, "phasers": len(cue.phasers),
                "next": following if len(order) > 1 else None,
                "next_label": s.cues[following].label if len(order) > 1 else "",
                "first": i == 0,
                "elapsed": round(elapsed, 1), "fade": s.fade_time,
                "fade_left": round(max(0.0, s.fade_time - elapsed), 1),
                "master": s.master, "output": self.effective_master(s, swapping), "flash": s.flash,
            })
        return out

    def shown_color(self, s: Sequence) -> str:
        """Wie in grandMA3 geht die Appearance der laufenden Cue vor der ihrer Sequenz."""
        cue = s.cues.get(self.shown_cue(s))
        return cue.color if cue and cue.color else s.color

    def _executor_state(self, n: int) -> dict:
        seq_no = self.pages.get(self.current_page, {}).get(n)
        s = self.sequences.get(seq_no) if seq_no is not None else None
        if s is None:
            return {"number": n, "sequence": None}
        shown = self.shown_cue(s)
        return {"number": n, "sequence": s.number, "label": s.label or f"Seq {s.number}",
                "buttons": self.exec_functions(n), "flash": s.flash,
                "current": shown, "master": s.master,
                "cue_label": s.cues[shown].label if shown in s.cues else ""}

    def to_json(self) -> dict:
        return {
            "name": self.name,
            "patch": [p.to_dict() for p in self.patch.values()],
            "groups": [{k: v for k, v in asdict(g).items() if (k != "grid" or v) and (k != "master" or v != 100)} for g in self.groups.values()],
            "presets": [{"ptype": p.ptype, "number": p.number, "label": p.label, "universal": p.universal,
                         "values": {str(f): a for f, a in p.values.items()},
                         **({"phasers": [x.to_dict() for x in p.phasers]} if p.phasers else {}),
                         **({"relative": [x.to_dict() for x in p.relative]} if p.relative else {})}
                        for p in self.presets.values()],
            "sequences": [{
                "number": s.number, "master": s.master, "label": s.label,
                **({} if s.tracking else {"tracking": False}),
                **({} if s.priority == "LTP" else {"priority": s.priority}),
                **({"speed_master": s.speed_master} if s.speed_master else {}),
                **({"speed_scale": s.speed_scale} if s.speed_scale != 1 else {}),
                **({"color": s.color} if s.color else {}),
                **({"original": s.original} if s.original else {}),
                "cues": [{"number": c.number, "fade": c.fade, "label": c.label,
                          "values": {str(f): a for f, a in c.values.items()},
                          "phasers": [p.to_dict() for p in c.phasers],
                          **({"command": c.command} if c.command else {}),
                          **({"links": [x.to_dict() for x in c.links]} if c.links else {}),
                          **({"recipes": [x.to_dict() for x in c.recipes]} if c.recipes else {}),
                          **({"color": c.color} if c.color else {}),
                          **({"original": c.original} if c.original else {})} for c in s.cues.values()],
            } for s in self.sequences.values()],
            "grandmaster": self.grandmaster,
            **({"speed_masters": [m.to_dict() for m in self.speed_masters.values()]} if self.speed_masters else {}),
            **({"tracks_edits": True} if self.tracks_edits else {}),
            **({"variables": self.variables} if self.variables else {}),
            **({"split_dimmers": True} if any(self.split_dimmer(f) for f in self.patch) else {}),
            "matricks_pool": {str(n): m.to_dict() for n, m in self.matricks_pool.items()},
            "macros": [asdict(m) for m in self.macros.values()],
            "layouts": [asdict(l) for l in self.layouts.values()],
            "views": [asdict(v) for v in self.views.values()],
            "views_version": 2,
            "exec_buttons": self.exec_buttons,
            # nur wenn belegt, sonst gälten ältere gespeicherte Shows nach dem Update als geändert
            **({"midi": {k: b.to_json() for k, b in self.midi_map.items()}} if self.midi_map else {}),
            **({"panel": self.panel.to_json()} if self.panel != Panel() else {}),
            "pages": {str(p): {str(e): q for e, q in ex.items()} for p, ex in self.pages.items()},
            "current_page": self.current_page,
        }

    def save(self) -> None:
        if not self.show_file:
            return
        tmp = self.show_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.to_json(), indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.show_file)

    def load(self) -> None:
        self.load_data(json.loads(self.show_file.read_text(encoding="utf-8")))

    def load_data(self, data: dict) -> None:
        self.name = str(data.get("name", ""))
        self.patch = {p["fid"]: Patched(**p) for p in data.get("patch", [])}
        self.grandmaster = data.get("grandmaster", 100.0)
        self.matricks_pool = {int(n): MAtrick(**m) for n, m in data.get("matricks_pool", {}).items()}
        self.macros = {m["number"]: Macro(**m) for m in data.get("macros", [])}
        self.layouts = {l["number"]: Layout.from_dict(l) for l in data.get("layouts", [])}
        self.views = {v["number"]: View(**v) for v in data.get("views", [])} or default_views()
        if data.get("views_version", 1) < 2:
            add_missing_builtin_views(self.views)   # neue Fenster einmalig ergänzen, danach löschbar
        self.exec_buttons = data.get("exec_buttons", {})
        self.midi_map = {check_midi_key(k): MidiBinding(**b) for k, b in data.get("midi", {}).items()}
        self.panel = Panel.from_dict(data.get("panel", {}))
        self.pages = {int(p): {int(e): q for e, q in ex.items()} for p, ex in data.get("pages", {}).items()}
        self.current_page = data.get("current_page", 1)
        self.speed_masters = {m["number"]: SpeedMaster(**m) for m in data.get("speed_masters", [])}
        self.tracks_edits = data.get("tracks_edits", False)
        self.variables = dict(data.get("variables", {}))
        self.sequences = {}
        for sd in data.get("sequences", []):
            s = Sequence(sd["number"], master=sd.get("master", 100.0), label=sd.get("label", ""),
                         tracking=sd.get("tracking", True), speed_master=sd.get("speed_master", 0),
                         speed_scale=sd.get("speed_scale", 1.0), original=sd.get("original", {}),
                         color=sd.get("color", ""))
            if sd.get("priority") in PRIORITIES:
                s.priority = sd["priority"]
            for cd in sd["cues"]:
                s.cues[cd["number"]] = Cue(
                    cd["number"], {int(f): a for f, a in cd["values"].items()},
                    cd.get("fade", 0.0), cd.get("label", ""),
                    [Phaser(**p) for p in cd.get("phasers", [])], cd.get("command", ""),
                    [PresetLink(**x) for x in cd.get("links", [])], [CueRecipe(**x) for x in cd.get("recipes", [])],
                    cd.get("original", {}), cd.get("color", ""))
            self.sequences[s.number] = s
        self.groups = {g["number"]: Group(**g) for g in data.get("groups", [])}
        self.presets = {}
        for pd in data.get("presets", []):
            p = Preset(pd["ptype"], pd["number"], {int(f): a for f, a in pd["values"].items()},
                       pd.get("label", ""), pd.get("universal", False), [Phaser(**x) for x in pd.get("phasers", [])],
                       [Phaser(**x) for x in pd.get("relative", [])])
            self.presets[(p.ptype, p.number)] = p
        if not data.get("split_dimmers"):
            self._convert_dimmers()

    def _convert_dimmers(self) -> None:
        """Ältere Shows speichern Dimmer mit Strobe im selben Kanal in Prozent des ganzen Kanals."""
        split = {f: c for f in self.patch if (c := self.split_dimmer(f))}
        if not split:
            return
        for o in [*self.presets.values(), *(c for s in self.sequences.values() for c in s.cues.values())]:
            for fid, attrs in o.values.items():
                if fid in split and attrs.get("Dimmer") is not None:
                    attrs["Dimmer"] = split[fid].from_channel(attrs["Dimmer"])
            phasers = []
            for p in o.phasers:
                parts: dict[Optional[tuple], list[int]] = {}
                for i, fid in enumerate(p.fixtures):
                    c = split.get(fid) if p.attribute == "Dimmer" else None
                    parts.setdefault(c and c.dimmer_range, []).append(i)
                if set(parts) <= {None}:
                    phasers.append(p)
                    continue
                for area, keep in parts.items():
                    c = split[p.fixtures[keep[0]]] if area else None
                    conv = (lambda v: v) if c is None else (lambda v: v * 100 / (area[1] - area[0])) if p.relative else c.from_channel
                    phasers.append(replace(
                        p, fixtures=[p.fixtures[i] for i in keep], phases=[p.offset(i) * 360 for i in keep],
                        low=conv(p.low), high=conv(p.high), steps=[v if v is None else conv(v) for v in p.steps]))
            o.phasers = phasers


def mirrors(names: str, attr: str) -> bool:
    """Gehört das Attribut zu den genannten? names: siehe MAtrick.mirror und Patched.invert."""
    return attr.split("@")[0].split("#")[0].lower() in names.lower().split()


def _mirror(value: Optional[float], sign: int) -> Optional[float]:
    """Fester Wert, an der Mitte des Kanals gespiegelt (-1) oder auf der Mitte (0)."""
    return value if value is None or sign == 1 else 50.0 + (value - 50.0) * sign


def _linked_phasers(link: PresetLink, phasers: list[Phaser], wanted: Callable[[int, str], bool] = lambda fid, attr: True,
                    speed_master: int = 0) -> list[Phaser]:
    """Die Phaser eines Presets für die Fixtures des Links, mit dessen Phasen, Spiegelung und Tempo."""
    phase, tempo = dict(zip(link.fixtures, link.phases)), dict(zip(link.fixtures, link.speeds))
    out = []
    for p in phasers:
        own = {fid: p.offset(i) * 360.0 for i, fid in enumerate(p.fixtures)}
        parts: dict[tuple[int, float], list[int]] = {}
        for fid in link.fixtures:
            if fid in own and wanted(fid, p.attribute):
                parts.setdefault((link.sign(fid, p.attribute), tempo.get(fid) or p.speed), []).append(fid)
        for (sign, speed), fids in parts.items():
            new = replace(p if sign == 1 else p.mirrored(sign), fixtures=fids, phases=[phase.get(f, 0.0) + own[f] for f in fids],
                          speed=speed, speed_master=speed_master or p.speed_master)
            new.steps = list(new.steps)
            out.append(new)
    return out


def _replace_relative(phasers: list[Phaser], new: list[Phaser]) -> list[Phaser]:
    """Neue relative Phaser ersetzen die bisherigen derselben Fixtures und Attribute."""
    hit = {(fid, p.attribute) for p in new for fid in p.fixtures}
    return _without(phasers, lambda fid, attr: (fid, attr) in hit, relative=True) + new


def _without(phasers: list[Phaser], drop: Callable[[int, str], bool], relative: bool = False) -> list[Phaser]:
    """Phaser ohne die Fixtures, für die drop(fixture, attribut) gilt. Betrifft nur absolute oder nur relative."""
    out = []
    for p in phasers:
        keep = [i for i, fid in enumerate(p.fixtures) if p.relative != relative or not drop(fid, p.attribute)]
        if len(keep) == len(p.fixtures):
            out.append(p)
        elif keep:
            out.append(replace(p, fixtures=[p.fixtures[i] for i in keep],
                               phases=[p.phases[i] for i in keep] if p.phases else []))
    return out


def _only_playback(line: str) -> bool:
    try:
        return parse(line).action in ("go", "goback", "goto", "off", "sequence_speed")
    except ParseError:
        return False


@lru_cache(maxsize=4096)
def _assignments(command: str) -> tuple[tuple[str, str], ...]:
    """Variablen, die der Befehl einer Cue setzt, als (Name, Wert)."""
    if "variable" not in command.lower():
        return ()
    out = []
    for line in split_commands(command):
        try:
            cmd = parse(line)
        except ParseError:
            continue
        if cmd.action == "set_variable" and "*" not in cmd.params["name"]:
            out.append((cmd.params["name"].lower(), cmd.params["label"]))
    return tuple(out)


def _rgb(color: str) -> tuple[float, ...]:
    """„#rrggbb“ als drei Werte von 0 bis 1."""
    return tuple(int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))


def _mixed(vals: dict[str, float], names: dict[str, str]) -> str:
    """Farbmischung eines Geräts als „#rrggbb“. names: siehe Show._mix_names."""
    get = lambda k: vals.get(names.get(k, "")) or 0.0
    rgb = [100.0 - get(c) for c in "CMY"] if "C" in names else [get(c) + get("W") for c in "RGB"]
    return "#" + "".join(f"{round(max(0.0, min(100.0, v)) * 2.55):02x}" for v in rgb)


def _color_gap(a: str, b: str) -> float:
    return max(abs(x - y) for x, y in zip(_rgb(a), _rgb(b))) * 255


def _match_names(names: dict, pattern: str) -> list:
    """Schlüssel, deren Name passt. Leerzeichen zählen nur, wenn es sonst mehrere Deutungen gäbe."""
    for clean in (lambda t: " ".join(t.lower().split()), lambda t: "".join(t.lower().split())):
        rx = re.compile(".*".join(re.escape(part) for part in clean(pattern).split("*")), re.S)
        if found := sorted(n for n, name in names.items() if name and rx.fullmatch(clean(name))):
            return found
    return []


def _fmt_ids(ids: list[int]) -> str:
    if not ids:
        return "keine"
    parts, start, prev = [], ids[0], ids[0]
    for i in ids[1:] + [None]:
        if i is not None and i == prev + 1:
            prev = i
            continue
        parts.append(f"{start}" if start == prev else f"{start} Thru {prev}")
        if i is not None:
            start = prev = i
    return " + ".join(parts)
