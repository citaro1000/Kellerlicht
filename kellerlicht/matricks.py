"""MAtricks: verteilen Phasen (und später Fades/Delays) über eine Fixture-Auswahl.

Begriffe wie bei grandMA3 (nur X-Achse):
* Block n   – n aufeinanderfolgende Fixtures verhalten sich wie eines
* Group n   – nach n Positionen beginnt die Verteilung von vorn
* Wings n   – die Auswahl wird in n Flügel geteilt, jeder zweite gespiegelt
* Shuffle   – Positionen werden (reproduzierbar) gemischt
* Phase a Thru b – Phasenverteilung in Grad über die Positionen
* Spiegeln  – Pan und/oder Tilt laufen z. B. im zweiten Flügel andersherum (nur aus grandMA3 übernommen)

None heißt „nicht angegeben“, 0 heißt „ausdrücklich aus“. Der Unterschied zählt, wenn eine Verteilung eine andere ergänzt.
"""
from __future__ import annotations

import random
import re
from dataclasses import asdict, dataclass, replace
from typing import Optional


@dataclass
class MAtrick:
    block: Optional[int] = None
    group: Optional[int] = None
    wings: Optional[int] = None
    shuffle: Optional[int] = None      # Seed, None oder 0 = aus
    phase_from: Optional[float] = None
    phase_to: Optional[float] = None
    label: str = ""
    # Nur aus grandMA3 übernommen: Unterauswahl (x=1 ist die erste Spalte jeder Gruppe) und die y-Achse
    x: Optional[int] = None
    y: Optional[int] = None
    y_block: Optional[int] = None
    y_group: Optional[int] = None
    y_wings: Optional[int] = None
    y_shuffle: Optional[int] = None
    y_phase_from: Optional[float] = None
    y_phase_to: Optional[float] = None
    mirror: Optional[str] = None       # gespiegelte Attribute, z. B. "Pan" oder "Pan Tilt"
    # Was gespiegelt ist: b/g/w = jeder zweite Block, jede zweite Gruppe, jeder zweite Flügel, x = die Unterauswahl,
    # r kehrt das Ergebnis um. Wirkt nur zusammen mit mirror, und b/g/w/x nur, wenn die Einstellung dazu belegt ist.
    invert: Optional[str] = None
    y_invert: Optional[str] = None
    speed_from: Optional[float] = None      # Tempo in BPM, ersetzt das der Phaser und verteilt sich wie die Phase
    speed_to: Optional[float] = None

    def to_dict(self) -> dict:
        """Zum Speichern: neuere Felder nur, wenn belegt, sonst gälten ältere Shows als geändert."""
        return {k: v for k, v in asdict(self).items()
                if v is not None or not (k in ("x", "y", "mirror", "invert") or k.startswith(("y_", "speed_")))}

    def merged(self, other: "MAtrick") -> "MAtrick":
        """Ergänzt um die Angaben von `other`, wie beim Laden und bei `Store MAtricks … /Merge` in grandMA3.

        Was `other` nicht angibt, bleibt. Ob gespiegelt wird, steht dort aber in jeder Verteilung und gilt deshalb
        immer. Die Schalter dazu kommen nur hinzu: Ausschalten kann sie erst `Set MAtricks … Property`.
        """
        new = self._with(other)
        new.mirror = other.mirror
        return new

    def overridden(self, own: "MAtrick") -> "MAtrick":
        """Diese Verteilung in einem Rezept, das eigene Angaben macht. Spiegelt es selbst, gelten nur seine Schalter."""
        new = self._with(own)
        if own.mirror is not None:
            new.invert, new.y_invert = own.invert, own.y_invert
        return new

    def _with(self, other: "MAtrick") -> "MAtrick":
        given = {k: v for k, v in asdict(other).items() if v is not None and k != "label"}
        for k in ("invert", "y_invert"):
            given[k] = "".join(sorted({*(getattr(self, k) or ""), *(given.get(k) or "")})) or None
        return replace(self, **given)

    def with_property(self, name: str, value: str) -> "MAtrick":
        """Eine Eigenschaft unter ihrem Namen in grandMA3 ändern, siehe PROPERTIES. ValueError, wenn das nicht geht."""
        key, value = PROPERTIES.get(name.lower()), value.strip()
        if key is None:
            raise ValueError(f"Die Eigenschaft '{name}' einer Verteilung kennt KellerLicht nicht")
        if key in _SWITCHES:
            if value.lower() not in ("yes", "no"):
                raise ValueError(f"{key} ist entweder Yes oder No")
            field, short = _SWITCHES[key]
            on = set(getattr(self, field) or "") - {short} | ({short} if value.lower() == "yes" else set())
            return replace(self, **{field: "".join(sorted(on)) or None})
        if key == "PhaserTransform":
            if value.lower() not in ("mirror", "none", ""):
                raise ValueError("PhaserTransform ist entweder Mirror oder None")
            return replace(self, mirror=(self.mirror or "Pan") if value.lower() == "mirror" else None)
        number = _property(key, value)
        if number is None and value.lower() not in ("none", ""):
            raise ValueError(f"'{value}' passt nicht zu {key}")
        return replace(self, **{_FIELDS[key]: number})

    def _axis_y(self) -> "MAtrick":
        return MAtrick(self.y_block, self.y_group, self.y_wings, self.y_shuffle, self.y_phase_from, self.y_phase_to,
                       x=self.y, invert=self.y_invert)

    def signs(self, grid: list) -> list[int]:
        """Richtung der gespiegelten Attribute je Platz im Raster: 1 normal, -1 gespiegelt, 0 bleibt in der Mitte."""
        out = [1] * len(grid)
        if not self.mirror or not grid:
            return out
        for axis, cells in ((self, [c[0] for c in grid]), (self._axis_y(), [c[1] for c in grid])):
            low = min(cells)
            signs = axis._axis_signs(max(cells) - low + 1)
            out = [s * signs[c - low] for s, c in zip(out, cells)]
        return out

    def _axis_signs(self, count: int) -> list[int]:
        inverted = self.invert or ""
        out = []
        n = -(-count // max(self.block or 1, 1))
        per_wing = -(-n // max(self.wings or 1, 1))
        for i in range(count):
            p = i // max(self.block or 1, 1)
            wing, k = divmod(p, per_wing)
            inner = min((wing + 1) * per_wing, n) - 1 - p if wing % 2 else k
            flips = bool("x" in inverted and self.x) + ("r" in inverted) + ("w" in inverted and wing % 2)
            flips += bool("b" in inverted and self.block and p % 2)
            flips += bool("g" in inverted and self.group and inner // self.group % 2)
            # Bei ungerader Anzahl gehört das mittlere Gerät zu beiden Flügeln und schwenkt nicht
            middle = "w" in inverted and self.wings == 2 and n % 2 and p == n // 2
            out.append(0 if middle else -1 if flips % 2 else 1)
        return out

    def spread(self, grid: list) -> list[Optional[float]]:
        """Phasenversatz je Platz im Raster [(x, y), …]. None = gehört nicht zur Unterauswahl."""
        if not grid:
            return []
        out = [0.0] * len(grid)
        for axis, wanted, cells in ((self, self.x, [c[0] for c in grid]), (self._axis_y(), self.y, [c[1] for c in grid])):
            low = min(cells)
            size = max(cells) - low + 1
            pos, _ = axis.positions(size)
            phase = axis.phases(size)
            for i, cell in enumerate(cells):
                if out[i] is None or (wanted and pos[cell - low] != wanted - 1):
                    out[i] = None
                else:
                    out[i] += phase[cell - low]
        return out

    def speeds(self, grid: list) -> list[Optional[float]]:
        """Eigenes Tempo je Platz im Raster, None = das des Phasers."""
        if self.speed_from is None and self.speed_to is None or not grid:
            return [None] * len(grid)
        start = self.speed_to if self.speed_from is None else self.speed_from
        end = start if self.speed_to is None else self.speed_to
        cells = [c[0] for c in grid]
        pos, n = self.positions(max(cells) - min(cells) + 1)
        return [start + (end - start) * pos[c - min(cells)] / max(n - 1, 1) for c in cells]

    def is_default(self) -> bool:
        return (not any((self.block, self.group, self.wings, self.shuffle))
                and self.phase_from is None and self.phase_to is None)

    def describe(self) -> str:
        parts = []
        for name, v in (("Block", self.block), ("Group", self.group), ("Wings", self.wings)):
            if v:
                parts.append(f"{name} {v}")
        if self.shuffle:
            parts.append("Shuffle")
        if self.phase_from is not None or self.phase_to is not None:
            parts.append(f"Phase {self.phase_from or 0:g}–{self.phase_to or 0:g}°")
        if self.mirror:
            parts.append(f"{self.mirror} gespiegelt")
        return ", ".join(parts) or "aus"

    def positions(self, count: int) -> tuple[list[int], int]:
        """Position jedes Fixtures (0-basiert) und Anzahl unterschiedlicher Positionen."""
        if count == 0:
            return [], 0
        pos = list(range(count))
        if self.block and self.block > 1:
            pos = [p // self.block for p in pos]
        n = max(pos) + 1
        if self.wings and self.wings > 1:
            per_wing = -(-n // self.wings)          # aufrunden
            new = []
            for p in pos:
                wing, k = divmod(p, per_wing)
                last = min((wing + 1) * per_wing, n) - 1      # der letzte Flügel kann kürzer sein
                new.append(last - p if wing % 2 else k)
            pos, n = new, per_wing
        # Gruppen zählen innerhalb der Flügel, so wie es Exporte aus grandMA3 zeigen
        if self.group and self.group > 1:
            pos = [p % self.group for p in pos]
            n = min(n, self.group)
        if self.shuffle:
            order = list(range(n))
            random.Random(self.shuffle).shuffle(order)
            pos = [order[p] for p in pos]
        return pos, n

    def phases(self, count: int, default_from: float = 0.0, default_to: float = 0.0) -> list[float]:
        """Phasenversatz in Grad je Fixture."""
        pf = self.phase_from if self.phase_from is not None else default_from
        pt = self.phase_to if self.phase_to is not None else default_to
        pos, n = self.positions(count)
        if n <= 1:
            return [pf] * count
        # wie MA: 0 Thru 360 verteilt zyklisch, sonst von Anfang bis Ende
        span = n if abs(pt - pf) % 360 == 0 and pt != pf else n - 1
        return [pf + (pt - pf) * p / span for p in pos]


def parse_ma_value(raw: Optional[str]) -> Optional[float]:
    """'No Block', 'None', '' -> None; '20' -> 20; '360°' -> 360."""
    if raw is None:
        return None
    raw = raw.strip().rstrip("°")
    if not raw or raw.lower().startswith("no") or raw.lower() == "none":
        return None
    try:
        return float(raw)
    except ValueError:
        return None


# Zahlen einer Verteilung: Name in grandMA3 -> Feld
_FIELDS = {"XBlock": "block", "XGroup": "group", "XWings": "wings", "XShuffle": "shuffle",
           "PhaseFromX": "phase_from", "PhaseToX": "phase_to", "X": "x", "Y": "y",
           "YBlock": "y_block", "YGroup": "y_group", "YWings": "y_wings", "YShuffle": "y_shuffle",
           "PhaseFromY": "y_phase_from", "PhaseToY": "y_phase_to", "SpeedFromX": "speed_from", "SpeedToX": "speed_to"}
# Schalter zum Spiegeln: Name in grandMA3 -> Feld und Buchstabe. InvertX kehrt das Ergebnis der ganzen Achse um.
_SWITCHES = {name: (field, short) for axis, field in (("X", "invert"), ("Y", "y_invert"))
             for name, short in ((f"{axis}inv", "x"), (f"{axis}invB", "b"), (f"{axis}invG", "g"), (f"{axis}invW", "w"),
                                 (f"Invert{axis}", "r"))}
PROPERTIES = {name.lower(): name for name in (*_FIELDS, *_SWITCHES, "PhaserTransform")}


def _property(name: str, raw: Optional[str]) -> Optional[float]:
    """Zahl einer Eigenschaft. None = nicht angegeben, 0 = ausdrücklich aus, z. B. „No Wings“."""
    if name.startswith("Speed"):
        m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(bpm|hz|s)", (raw or "").strip().lower())
        v = float(m[1]) if m else 0.0
        return None if not v else v if m[2] == "bpm" else v * 60 if m[2] == "hz" else 60 / v
    v = 0.0 if (raw or "").strip().lower().startswith("no ") else parse_ma_value(raw)
    return v if v is None or name.startswith("Phase") else int(v)


def from_ma_xml(attrs: dict[str, str], name: str = "") -> MAtrick:
    # Der Stil steht nur in der Datei, wenn er nicht Pan ist
    style = (attrs.get("InvertStyle") or "Pan").lower()
    mirrored = " ".join(a for a in ("Pan", "Tilt") if a.lower() in style or style == "all")
    switches: dict[str, str] = {}
    for key, (field, short) in _SWITCHES.items():
        if attrs.get(key) == "Yes":
            switches[field] = "".join(sorted(switches.get(field, "") + short))
    return MAtrick(label=name, mirror=mirrored if attrs.get("PhaserTransform") == "Mirror" else None, **switches,
                   **{field: _property(key, attrs.get(key)) for key, field in _FIELDS.items()})
