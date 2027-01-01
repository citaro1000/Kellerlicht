"""Fixture-Typen, GDTF-Import und Bibliothek."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path


@dataclass
class ChannelFunction:
    """Abschnitt eines Kanals mit physikalischem Bereich, z. B. Pan von -270 bis 270 Grad."""
    attribute: str
    start: float              # Anfang und Ende im Kanal, 0..100 %
    end: float
    phys_from: float
    phys_to: float

    def percent(self, phys: float) -> float | None:
        lo, hi = sorted((self.phys_from, self.phys_to))
        margin = (hi - lo) * 0.001     # Rundung im Export
        if hi == lo or not lo - margin <= phys <= hi + margin:
            return None
        share = (min(hi, max(lo, phys)) - self.phys_from) / (self.phys_to - self.phys_from)
        return self.start + share * (self.end - self.start)


    def delta(self, phys: float) -> float | None:
        """Relativer Wert (z. B. +10 Grad) in Prozent des Kanals."""
        span = self.phys_to - self.phys_from
        return phys / span * (self.end - self.start) if span else None


@dataclass
class Channel:
    attribute: str            # GDTF-Attributname, z. B. Dimmer, ColorAdd_R, Pan
    offsets: list[int]        # 1-basiert relativ zur Startadresse; [coarse, fine, ...]
    default: float = 0.0      # 0..100 %
    functions: list[ChannelFunction] = field(default_factory=list)

    def percent(self, function: str, phys: float, relative: bool = False) -> float | None:
        """Physikalischer Wert (Grad, Hz …) -> Prozent des Kanals, None wenn nicht umrechenbar."""
        hits = [f for f in self.functions if f.attribute.lower() == function.lower()]
        if not hits and len(self.functions) == 1:
            hits = self.functions
        return next((p for p in (f.delta(phys) if relative else f.percent(phys) for f in hits) if p is not None), None)

    @cached_property
    def dimmer_range(self) -> tuple[float, float] | None:
        """Bereich des Dimmers in Prozent des Kanals, wenn darüber noch etwas anderes liegt, z. B. Strobe.

        Solche Dimmer rechnet KellerLicht von 0 bis 100 % innerhalb dieses Bereichs. Werte für die Funktionen
        darüber stehen als 100 + Prozent des Kanals.
        """
        if self.attribute != "Dimmer":
            return None
        own = [f for f in self.functions if f.attribute == "Dimmer" and f.end > f.start]
        best = max(own, key=lambda f: f.end - f.start, default=None)
        return (best.start, best.end) if best and best.end < 99 else None

    def from_channel(self, pct: float) -> float:
        """Prozent des Kanals -> Wert in KellerLicht."""
        if self.dimmer_range is None:
            return pct
        start, end = self.dimmer_range
        if pct > end + 0.2:
            return 100.0 if pct >= 99.9 else 100.0 + pct      # ganz oben ist der Shutter offen, also volles Licht
        return round(min(100.0, max(0.0, (pct - start) / (end - start) * 100)), 4)

    def to_channel(self, value: float) -> float:
        if self.dimmer_range is None or value <= 0:
            return value
        start, end = self.dimmer_range
        return value - 100 if value > 100 else start + value / 100 * (end - start)


@dataclass
class Mode:
    name: str
    channels: list[Channel]

    @property
    def footprint(self) -> int:
        return max((max(c.offsets) for c in self.channels if c.offsets), default=0)


@dataclass
class FixtureType:
    name: str
    manufacturer: str = "Generic"
    modes: list[Mode] = field(default_factory=list)
    source: str = "builtin"

    def mode(self, name: str | None = None) -> Mode:
        if name:
            for m in self.modes:
                if m.name.lower() == name.lower():
                    return m
        return self.modes[0]

    def to_dict(self) -> dict:
        return {
            "name": self.name, "manufacturer": self.manufacturer, "source": self.source,
            "modes": [{"name": m.name, "footprint": m.footprint,
                       "channels": [c.attribute for c in m.channels]} for m in self.modes],
        }


def _simple(name: str, attrs: list[str], defaults: dict[str, float] | None = None) -> FixtureType:
    defaults = defaults or {}
    chans = [Channel(a, [i + 1], defaults.get(a, 0.0)) for i, a in enumerate(attrs)]
    return FixtureType(name=name, modes=[Mode("Standard", chans)])


BUILTIN_TYPES = [
    _simple("Dimmer", ["Dimmer"]),
    _simple("RGB Par", ["ColorAdd_R", "ColorAdd_G", "ColorAdd_B"],
            {"ColorAdd_R": 100, "ColorAdd_G": 100, "ColorAdd_B": 100}),
    _simple("RGBW Par", ["Dimmer", "ColorAdd_R", "ColorAdd_G", "ColorAdd_B", "ColorAdd_W", "Shutter1"],
            {"Shutter1": 0}),
    FixtureType(name="Moving Head 16bit", modes=[Mode("Standard", [
        Channel("Pan", [1, 2], 50), Channel("Tilt", [3, 4], 50), Channel("Dimmer", [5]),
        Channel("ColorAdd_R", [6]), Channel("ColorAdd_G", [7]), Channel("ColorAdd_B", [8]),
    ])]),
]


# ---------------------------------------------------------------- GDTF

def _parse_default(raw: str | None) -> float:
    """GDTF-DMXValue 'wert/bytes' -> Prozent."""
    if not raw:
        return 0.0
    try:
        val, nbytes = raw.split("/")
        maxv = (1 << (8 * int(nbytes))) - 1
        return round(int(val) / maxv * 100.0, 3) if maxv else 0.0
    except ValueError:
        return 0.0


def _dmx_value(raw: str | None) -> tuple[int, int]:
    """GDTF-DMXValue '128/1' -> (128, 255)"""
    val, _, nbytes = (raw or "0/1").partition("/")
    return int(val), (1 << (8 * int(nbytes.rstrip("s") or 1))) - 1


def _channel_functions(ch: ET.Element) -> list[ChannelFunction]:
    groups: dict[tuple, list[tuple[float, float, ET.Element]]] = {}
    try:
        for cf in ch.iterfind("./LogicalChannel/ChannelFunction"):
            val, top = _dmx_value(cf.get("DMXFrom"))
            # Abschnitte, die nur in einem bestimmten Modus gelten, überlappen die übrigen
            key = (cf.get("ModeMaster"), cf.get("ModeFrom"), cf.get("ModeTo"))
            groups.setdefault(key, []).append((val / top * 100, (val - 1) / top * 100, cf))
        out = []
        for funcs in groups.values():
            funcs.sort(key=lambda f: f[0])
            ends = [f[1] for f in funcs[1:]] + [100.0]
            for (start, _, cf), end in zip(funcs, ends):
                out.append(ChannelFunction(cf.get("Attribute", ""), start, max(start, end),
                                           float(cf.get("PhysicalFrom", 0)), float(cf.get("PhysicalTo", 1))))
        return out
    except ValueError:            # unlesbare Bereiche: Kanal bleibt ohne Umrechnung benutzbar
        return []


_LETTER_ATTR = {"R": "ColorAdd_R", "G": "ColorAdd_G", "B": "ColorAdd_B", "W": "ColorAdd_W",
                "A": "ColorAdd_RY", "U": "ColorAdd_UV", "D": "Dimmer"}


def _guess_nofeature(type_name: str, chans: list[Channel]) -> None:
    """grandMA3 exportiert seine generischen LED-Typen ohne Attribute ("NoFeature").
    Steht die Farbreihenfolge im Namen (z. B. "LED - RGBA"), leiten wir die Attribute daraus ab."""
    real = [c for c in chans if c.attribute.split("@")[0].split("#")[0] == "NoFeature"]
    if len(real) != len(chans):
        return
    m = re.search(r"\b(D?[RGBWAU]{3,6})\s*$", type_name)
    if not m or len(m.group(1)) != len(chans):
        return
    letters = m.group(1)
    if len(set(letters)) != len(letters):
        return
    for c, letter in zip(chans, letters):
        c.attribute = _LETTER_ATTR[letter]


def load_gdtf(path: str | Path) -> FixtureType:
    """Liest Name, Hersteller und DMX-Modi aus einer .gdtf-Datei (ZIP mit description.xml)."""
    with zipfile.ZipFile(path) as z:
        xml = z.read("description.xml")
    root = ET.fromstring(xml)
    ft = root.find("FixtureType")
    if ft is None:
        raise ValueError("Keine FixtureType in description.xml")
    ftype = FixtureType(name=ft.get("LongName") or ft.get("Name") or Path(path).stem,
                        manufacturer=ft.get("Manufacturer", ""), source=Path(path).name)
    for dm in ft.iterfind("./DMXModes/DMXMode"):
        chans: list[Channel] = []
        for ch in dm.iterfind("./DMXChannels/DMXChannel"):
            offs = ch.get("Offset") or ""
            if not offs or offs.lower() == "none":
                continue  # virtuelle Kanäle haben keine Adresse
            offsets = [int(o) for o in offs.split(",") if o.strip()]
            lc = ch.find("LogicalChannel")
            attr = lc.get("Attribute") if lc is not None else None
            if not attr:
                continue
            default = ch.get("Default")
            if default is None and lc is not None:
                cf = lc.find("ChannelFunction")
                default = cf.get("Default") if cf is not None else None
            # Bei mehreren Geometrien gleicher Attribute (z. B. Pixel) eindeutig machen
            geo = ch.get("Geometry", "")
            name = attr
            if any(c.attribute == name for c in chans):
                name = f"{attr}@{geo}" if geo else f"{attr}#{len(chans)}"
            chans.append(Channel(name, offsets, _parse_default(default), _channel_functions(ch)))
        if chans:
            _guess_nofeature(ftype.name, chans)
            ftype.modes.append(Mode(dm.get("Name", f"Mode {len(ftype.modes) + 1}"), chans))
    if not ftype.modes:
        raise ValueError("GDTF enthält keinen DMX-Modus mit Kanälen")
    return ftype


def safe_filename(name: str) -> str:
    """Dateiname ohne Pfad und ohne Zeichen, die Windows verbietet (z. B. ':' in GDTF-Namen)."""
    return re.sub(r'[<>:"|?*\x00-\x1f]', "_", re.split(r"[\\/]", name)[-1])


class Library:
    def __init__(self, folder: str | Path):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.types: dict[str, FixtureType] = {}
        self.by_file: dict[str, FixtureType] = {}
        self.errors: dict[str, str] = {}
        for t in BUILTIN_TYPES:
            self.types[t.name.lower()] = t
        self.rescan()

    def rescan(self) -> None:
        for f in sorted(self.folder.glob("*.gdtf")):
            self.add_file(f)

    def add_file(self, path: Path) -> FixtureType | None:
        try:
            t = load_gdtf(path)
        except Exception as e:  # defekte Datei soll den Start nicht verhindern
            self.errors[path.name] = str(e)
            return None
        self.types[t.name.lower()] = t
        self.by_file[safe_filename(path.name).lower()] = t
        self.errors.pop(path.name, None)
        return t

    def get(self, name: str) -> FixtureType:
        key = name.lower()
        if key in self.types:
            return self.types[key]
        hits = [t for k, t in self.types.items() if key in k]
        if len(hits) == 1:
            return hits[0]
        raise KeyError(f"Fixture-Typ '{name}' nicht in der Bibliothek")
