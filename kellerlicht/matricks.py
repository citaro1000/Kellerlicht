"""MAtricks: verteilen Phasen (und später Fades/Delays) über eine Fixture-Auswahl.

Begriffe wie bei grandMA3 (nur X-Achse):
* Block n   – n aufeinanderfolgende Fixtures verhalten sich wie eines
* Group n   – nach n Positionen beginnt die Verteilung von vorn
* Wings n   – die Auswahl wird in n Flügel geteilt, jeder zweite gespiegelt
* Shuffle   – Positionen werden (reproduzierbar) gemischt
* Phase a Thru b – Phasenverteilung in Grad über die Positionen
"""
from __future__ import annotations

import random
from dataclasses import asdict, dataclass
from typing import Optional


@dataclass
class MAtrick:
    block: Optional[int] = None
    group: Optional[int] = None
    wings: Optional[int] = None
    shuffle: Optional[int] = None      # Seed, None = aus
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

    def to_dict(self) -> dict:
        """Zum Speichern: Felder der y-Achse nur, wenn belegt, sonst gälten ältere Shows als geändert."""
        return {k: v for k, v in asdict(self).items() if v is not None or not (k in "xy" or k.startswith("y_"))}

    def _axis_y(self) -> "MAtrick":
        return MAtrick(self.y_block, self.y_group, self.y_wings, self.y_shuffle, self.y_phase_from, self.y_phase_to)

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
                if out[i] is None or (wanted is not None and pos[cell - low] != wanted - 1):
                    out[i] = None
                else:
                    out[i] += phase[cell - low]
        return out

    def is_default(self) -> bool:
        return all(v is None for v in (self.block, self.group, self.wings, self.shuffle,
                                       self.phase_from, self.phase_to))

    def describe(self) -> str:
        parts = []
        for name, v in (("Block", self.block), ("Group", self.group), ("Wings", self.wings)):
            if v:
                parts.append(f"{name} {v}")
        if self.shuffle is not None:
            parts.append("Shuffle")
        if self.phase_from is not None or self.phase_to is not None:
            parts.append(f"Phase {self.phase_from or 0:g}–{self.phase_to or 0:g}°")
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
        if self.shuffle is not None:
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


def from_ma_xml(attrs: dict[str, str], name: str = "") -> MAtrick:
    def num(key: str) -> Optional[int]:
        v = parse_ma_value(attrs.get(key))
        return int(v) if v is not None else None

    shuffle, y_shuffle = parse_ma_value(attrs.get("XShuffle")), parse_ma_value(attrs.get("YShuffle"))
    return MAtrick(block=num("XBlock"), group=num("XGroup"), wings=num("XWings"),
                   shuffle=int(shuffle) if shuffle else None,
                   phase_from=parse_ma_value(attrs.get("PhaseFromX")),
                   phase_to=parse_ma_value(attrs.get("PhaseToX")), label=name,
                   x=num("X"), y=num("Y"), y_block=num("YBlock"), y_group=num("YGroup"), y_wings=num("YWings"),
                   y_shuffle=int(y_shuffle) if y_shuffle else None,
                   y_phase_from=parse_ma_value(attrs.get("PhaseFromY")),
                   y_phase_to=parse_ma_value(attrs.get("PhaseToY")))
