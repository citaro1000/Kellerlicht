"""Import von grandMA3-XML-Exporten.

Zwei Arten von Dateien werden gelesen:
* einzelne Sequenzen (`Export Sequence 1 "name"`) mit den mitexportierten Gruppen, Presets und MAtricks
* ein ganzer Data Pool (`<GMA3><Pool>`), wie ihn das KellerLicht-Plugin und das Export-Menü schreiben.
  Dort steckt die Objektnummer in der Position, Lücken sind als `<NullChild/>` enthalten.

Übernommen werden Cues mit Nummer, Name und Einblendzeit, gespeicherte Werte, Rezepte (Gruppe × Preset),
mehrstufige Phaser, einfache Cue-Befehle, Gruppen, Presets, MAtricks und aus dem Data Pool auch Makros, Layouts und die
Executor-Belegung. Physikalische Werte (Pan/Tilt in Grad) werden über die GDTF-Daten des gepatchten
Geräts in Prozent umgerechnet, deshalb muss der Patch zuerst importiert werden.

Was nicht übernommen wird, steht in den Hinweisen des Ergebnisses.
"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from itertools import count
from pathlib import Path
from typing import Iterator, Optional

from ..engine import EXECUTOR_SLOTS, Cue, CueRecipe, Group, Phaser, Preset, PresetLink, Sequence, Show, SpeedMaster, Values, _match_names, _without
from ..matricks import MAtrick, from_ma_xml
from ..parser import PRIORITIES, ParseError, parse, speed_scale
from ..sequence_edit import carry_edits
from ..ui_objects import Layout, LayoutElement, Macro, View, split_commands

POOL_TYPES = {"dimmer": 1, "position": 2, "gobo": 3, "color": 4, "beam": 5,
              "focus": 6, "control": 7, "shapers": 8, "video": 9,
              "all 1": 21, "all 2": 22, "all 3": 23, "all 4": 24, "all 5": 25}


@dataclass
class Ma3Result:
    sequence: int = 0
    label: str = ""
    cues: int = 0
    groups: list[int] = field(default_factory=list)
    presets: list[str] = field(default_factory=list)
    matricks: list[int] = field(default_factory=list)
    sequences: list[int] = field(default_factory=list)
    macros: list[int] = field(default_factory=list)
    layouts: list[int] = field(default_factory=list)
    notes: Counter = field(default_factory=Counter)

    @property
    def warnings(self) -> list[str]:
        return [f"{text} ({n}×)" if n > 1 else text for text, n in self.notes.items()]

    def summary(self) -> str:
        if len(self.sequences) == 1:
            msg = f"Sequenz {self.sequence} '{self.label}' mit {self.cues} Cues importiert"
        else:
            msg = f"{len(self.sequences)} Sequenzen mit {self.cues} Cues importiert"
        extra = []
        if self.groups:
            extra.append(f"{len(self.groups)} Gruppen")
        if self.presets:
            extra.append(f"{len(self.presets)} Presets")
        if self.matricks:
            extra.append(f"{len(self.matricks)} Verteilungen")
        if self.macros:
            extra.append(f"{len(self.macros)} Makros")
        if self.layouts:
            extra.append(f"{len(self.layouts)} Layouts")
        if extra:
            msg += ", dazu " + ", ".join(extra)
        return msg


# Speed Master ohne eigenen Namen: "Speed15" oder nur die Nummer
_SPEED_NUMBER = re.compile(r"(?:speed\s*|(?:master\s*)?3\.)?(\d{1,2})", re.I)
_COPY = re.compile(r"copy preset\s+(\d+\.\d+)\s+at\s+(?:preset\s+)?(\d+\.\d+)", re.I)


_STORE_GROUP = re.compile(r'store group\s*(?:(\d+)|"([^"]*))', re.I)


def _changed_matricks(command: str) -> set[int | str]:
    """Verteilungen (Nummer oder Name), die der Befehl neu speichert oder ändert."""
    found = set()
    for line in split_commands(command) if "matricks" in command.lower() else ():
        try:
            cmd = parse(line)
        except ParseError:
            continue
        if cmd.action in ("store_matricks", "copy_matricks", "set_matricks"):
            found.add(cmd.params["target" if cmd.action == "copy_matricks" else "number"])
    return found


_SET_VARIABLE = re.compile(r'setglobalvariable\s*"([^"*]+)"\s*"([^"]*)', re.I)
_SELECT_VARIABLE = re.compile(r"selectfixtures group\s*\$(\w+)", re.I)


# Regeln in Filtern und Worlds, deren Wirkung in der Datei steht
_PLAIN_RULES = ("FilterRuleCollect", "FilterRuleAndCollect", "FilterRuleAttributes")


def _cooked(part: ET.Element) -> set[tuple[int, str]]:
    """Gerät und Attribut der Werte, die MA in diesem Part schon aus Rezepten berechnet hat."""
    return {(int(_number(ph.get("ID")) or 0), ph.get("Attribute") or "")
            for data in part.findall("PresetData") for ph in data.iter("Phaser") if ph.get("Cooked")}


def _norm(addr: str) -> str:
    """Adressen vergleichbar machen: 'ShowData.DataPools.Default.Groups.\'A B\'' -> 'default.groups.a b'."""
    a = addr.replace("'", "").strip()
    for prefix in ("ShowData.DataPools.", "ShowData."):
        if a.startswith(prefix):
            a = a[len(prefix):]
    return a.lower()


def _number(text: Optional[str]) -> Optional[float]:
    if text is None:
        return None
    try:
        return float(text.strip())
    except ValueError:
        return None


def _ma_number(text: Optional[str]) -> Optional[float]:
    """Zahl eines Phasers. Davor kann * (aus einem Rezept berechnet) oder ? (aus einem Preset im Step) stehen."""
    return _number((text or "").lstrip("*?"))


def _numbered(container: Optional[ET.Element], tag: str) -> Iterator[tuple[int, ET.Element]]:
    """Objekte eines Pools mit ihrer Nummer. Leere Plätze stehen als <NullChild/> in der Datei."""
    for number, el in enumerate(container if container is not None else (), start=1):
        if el.tag == tag:
            yield number, el


def _own_phasers(container: ET.Element) -> Iterator[ET.Element]:
    """Die <Phaser> des Objekts. Presets, auf die es verweist, liegen als Kopie darin (<DependencyExport>) und zählen nicht."""
    for el in container:
        if el.tag == "Phaser":
            yield el
        elif el.tag != "DependencyExport":
            yield from _own_phasers(el)


def _label(el: ET.Element) -> str:
    return " ".join(el.get("Name", "").split())       # MA trennt Zeilen im Namen mit \r


class _Context:
    def __init__(self, root: ET.Element, res: Ma3Result, show: Show):
        self.show = show
        self.res = res
        self.by_addr: dict[str, tuple[ET.Element, str]] = {}   # norm. Adresse -> (Objekt, AddressNum)
        self._refs: dict[str, str] = {}
        self._found: dict[str, tuple[Optional[ET.Element], str]] = {}
        self._filters: dict[str, tuple[Optional[frozenset[str]], bool]] = {}
        self.root = root
        self._entries: dict[int, dict[int, list[_Entry]]] = {}
        self._shared: dict[tuple[int, int], list[_Entry]] = {}
        # Presets, die Befehle in der Datei kopieren. Nur für die Ziele merken sich Cues die Herkunft ihrer Werte.
        self.copied: set[str] = set()
        self.targets: set[str] = set()
        # Gruppen, die Makros neu speichern. Cues mit solchen Gruppen merken sich ihre Rezepte.
        self.stored: set[int] = set()
        # Verteilungen, die Befehle ändern. Cues mit Rezepten, die sie benutzen, merken sich ihre Rezepte ebenso.
        self.changed: set[int] = set()
        # Variablen, die ein Befehl der Datei liest. Andere zu setzen bewirkt nichts.
        self.read_variables: set[str] = set()
        self.appearances = {el.get("Name"): _appearance_color(el) for el in root.iter("Appearance")}
        stored, changed = set(), set()
        for el in root.iter():
            command = el.get("Command") or ""
            self.read_variables |= {name.lower() for name in re.findall(r"\$(\w+)", command)}
            for source, target in _COPY.findall(command):
                self.copied |= {source, target}
                self.targets.add(target)
            stored |= {name or number for number, name in _STORE_GROUP.findall(command)}
            changed |= _changed_matricks(command)
        for pool in root.findall("Pool"):
            self._index_pool(pool)
        for ref in stored:
            obj, num = self.lookup(f"Default.Groups.{ref}")
            if obj is not None:
                self.stored.add(int(num.rsplit(".", 1)[-1]))
        names = {n: _label(el) for pool in root.findall("Pool") for n, el in _numbered(pool.find("MAtricks"), "MAtrick")}
        for ref in changed:
            self.changed |= {ref} if isinstance(ref, int) else set(_match_names(names, ref))
        for cue in root.iter("Cue") if self.stored or self.changed else ():
            self.copied |= {self.preset_ref(rec.get("Values")) for rec in self.live_recipes(cue)}
        for dep in root.iter("Dependency"):
            obj = next(iter(dep), None)
            if obj is None or not dep.get("Address"):
                continue
            self.by_addr.setdefault(_norm(dep.get("Address")), (obj, dep.get("AddressNum", "")))
        self.speed_numbers = {" ".join(obj.get("Name", "").split()).lower(): int(num.rsplit(".", 1)[-1])
                              for obj, num in self.by_addr.values()
                              if obj.tag == "MasterSpeed" and num.rsplit(".", 1)[-1].isdigit()}
        self._renumber_speed_masters()

    def _renumber_speed_masters(self) -> None:
        """Speed Master aus einer früheren Übertragung auf die Nummer setzen, die sie in grandMA3 haben."""
        show = self.show
        moved = {m.number: n for m in show.speed_masters.values()
                 if (n := self.speed_numbers.get(m.ma_name.lower(), m.number)) != m.number}
        if not moved:
            return
        masters = [m for m in show.speed_masters.values() if m.number in moved]
        for m in masters:
            del show.speed_masters[m.number]
        for m in masters:
            m.number = moved[m.number]
            show.speed_masters[m.number] = m
        for s in show.sequences.values():
            s.speed_master = moved.get(s.speed_master, s.speed_master)
        for e in [e for holder in (*show.layouts.values(), show.panel) for e in holder.elements]:
            if "speed" in (e.kind, getattr(e, "action", "")) and e.ref.isdigit():
                e.ref = str(moved.get(int(e.ref), int(e.ref)))

    def _index_pool(self, pool: ET.Element) -> None:
        name = pool.get("Name", "Default")

        def add(path: str, container: Optional[ET.Element], tag: str) -> None:
            for number, el in _numbered(container, tag):
                for ref in (el.get("Name"), str(number)):     # Objekte ohne Namen heißen nach ihrer Nummer
                    if ref:
                        self.by_addr.setdefault(_norm(f"{name}.{path}.{ref}"), (el, f"{number}"))

        add("Groups", pool.find("Groups"), "Group")
        add("MAtricks", pool.find("MAtricks"), "MAtrick")
        add("Sequences", pool.find("Sequences"), "Sequence")
        add("Macros", pool.find("Macros"), "Macro")
        add("Filters", pool.find("Filters"), "Filter")
        add("Worlds", pool.find("Worlds"), "World")
        for presets in pool.iterfind("./PresetPools/Presets"):
            for preset in presets.iter("Preset"):
                mode = preset.get("PresetMode") or preset.get("PresetModeInternal") or presets.get("PresetMode")
                if mode:
                    preset.set("PresetMode", mode)
            add(f"PresetPools.{presets.get('Name', '')}", presets, "Preset")

    def live_recipes(self, cue: ET.Element) -> list[ET.Element]:
        """Rezepte, die KellerLicht später neu berechnen können muss, weil Befehle ihre Gruppe oder Verteilung ändern."""
        recipes = [r for r in cue.iterfind("./Part/StandardRecipe") if r.get("Enabled", "Yes") == "Yes" and self.group_number(r)]
        if any(self.matricks_number(r) in self.changed for r in recipes):
            return recipes          # alle, damit beim Rechnen ihre Reihenfolge stimmt
        return [r for r in recipes if self.group_number(r) in self.stored]

    def matricks_number(self, recipe: ET.Element) -> int:
        obj, num = self.lookup(recipe.get("MAtricks"))
        last = num.rsplit(".", 1)[-1]
        return int(last) if obj is not None and obj.tag == "MAtrick" and last.isdigit() else 0

    def group_number(self, recipe: ET.Element) -> int:
        obj, num = self.lookup(recipe.get("Selection"))
        last = num.rsplit(".", 1)[-1]
        return int(last) if obj is not None and obj.tag == "Group" and last.isdigit() else 0

    def recipe_filter(self, recipe: ET.Element) -> tuple[Optional[frozenset[str]], bool]:
        """Attribute, die der Filter des Rezepts durchlässt (None = alle), und ob das sicher ist."""
        addr = recipe.get("Filter")
        if not addr:
            return None, True
        if addr not in self._filters:
            obj, _ = self.lookup(addr)
            if obj is None or any(el.tag.startswith("FilterRule") and el.tag not in _PLAIN_RULES for el in obj.iter()):
                self._filters[addr] = None, False        # z. B. nur die Auswahl oder geparkte Geräte
            else:
                names = frozenset(i.text.strip().lower() for i in obj.iterfind("./Attributes/I") if i.text)
                # Die Geräte einer World stehen nicht in der Datei
                self._filters[addr] = names or None, obj.tag == "Filter" or self._world_is_open(addr)
        return self._filters[addr]

    def _world_is_open(self, addr: str) -> bool:
        """True, wenn MA mit dieser World überall für alle Geräte der Rezepte Werte berechnet hat."""
        seen = False
        for part in self.root.iter("Part"):
            recipes = [r for r in part.findall("StandardRecipe")
                       if r.get("Filter") == addr and r.get("Enabled", "Yes") == "Yes"]
            cooked = _cooked(part) if recipes else set()
            for rec in recipes:
                group, _ = self.lookup(rec.get("Selection"))
                preset, _ = self.lookup(rec.get("Values"))
                if group is None or preset is None or not cooked:
                    continue
                entries = self.entries_by_fixture(preset)
                attrs = {e.attr for own in entries.values() for e in own}
                done = {fid for fid, attr in cooked if attr in attrs}
                wanted = {fid for fid in _recipe_places(self, rec, group, None) if self.entries_for(preset, fid)}
                if done and not wanted <= done:
                    return False
                seen = seen or bool(done & wanted)
        return seen

    def preset_ref(self, addr: Optional[str]) -> str:
        """Nummer ("4.1") zu einer Preset-Adresse wie uColor.'Rot' oder …PresetPools.Color.Rot, sonst leer."""
        if not addr:
            return ""
        if "PresetPools" not in addr:
            addr = "PresetPools." + re.sub(r"^[*?]*[us]?(?=['A-Z])", "", addr)
        if addr not in self._refs:
            key = _norm(addr)
            obj, num = self.lookup(key)
            pool = key.partition("presetpools.")[2].partition(".")[0]
            last = num.rsplit(".", 1)[-1]
            known = obj is not None and obj.tag == "Preset" and pool in POOL_TYPES and last.isdigit()
            self._refs[addr] = f"{POOL_TYPES[pool]}.{int(last)}" if known else ""
        return self._refs[addr]

    def lookup(self, addr: Optional[str]) -> tuple[Optional[ET.Element], str]:
        if not addr:
            return None, ""
        key = _norm(addr)
        if key in self.by_addr:
            return self.by_addr[key]
        if key not in self._found:              # Rezepte kürzen die Adresse manchmal ab
            self._found[key] = next((v for k, v in self.by_addr.items()
                                     if k.endswith("." + key) or key.endswith("." + k)), (None, ""))
        return self._found[key]

    def entries_by_fixture(self, container: ET.Element) -> dict[int, list["_Entry"]]:
        if id(container) not in self._entries:
            out: dict[int, list[_Entry]] = {}
            for e in self.phaser_values(container):
                out.setdefault(e.fid, []).append(e)
            self._entries[id(container)] = out
        return self._entries[id(container)]

    def entries_for(self, preset: ET.Element, fid: int) -> list["_Entry"]:
        """Was das Preset für dieses Fixture enthält: eigene Werte, sonst je nach Modus die eines anderen Geräts.

        Bei „Global“ zählen nur Geräte vom gleichen Typ (oder von unbekanntem, weil nicht gepatcht), bei „Universal“
        alle, das passendste zuerst. Einträge, die MA als „Selective“ speichert, gelten immer nur für ihr Gerät.
        """
        key = id(preset), fid
        if key not in self._shared:
            entries, mode, show = self.entries_by_fixture(preset), preset.get("PresetMode"), self.show
            found = entries.get(fid) or []
            if not found and mode in ("Universal", "Global"):
                mine = show.patch.get(fid)
                sources = {f: shared for f, own in entries.items() if (shared := [e for e in own if not e.selective])}
                if mine is None:          # noch nicht gepatcht: der erste Eintrag je Attribut
                    found = list({e.attr: e for own in reversed(sources.values()) for e in reversed(own)}.values())
                else:
                    def distance(f: int) -> int:
                        p = show.patch.get(f)
                        return 2 if p is None else 3 if p.type_name != mine.type_name else int(p.mode != mine.mode)

                    order = sorted((f for f in sources if mode == "Universal" or distance(f) < 3), key=distance)
                    found = next((m for f in order if (m := [e for e in sources[f] if show.match_attribute(fid, e.attr)])), [])
            self._shared[key] = found
        return self._shared[key]

    def phaser_values(self, container: ET.Element) -> list["_Entry"]:
        """Alle <Phaser>-Einträge eines Presets oder Cue-Parts."""
        out = []
        for ph in _own_phasers(container):
            if ph.get("IDType", "0") != "0":
                self.res.notes["Werte für Nicht-Fixture-Objekte übersprungen"] += 1
                continue
            fid = int(_number(ph.get("ID")) or 0)
            attr = ph.get("Attribute")
            steps = ph.findall("Step")
            if not fid or not attr or not steps:
                continue
            values = [_step_value(st, "Absolute", attr) for st in steps]
            relative = [_step_value(st, "Relative", attr) for st in steps]
            # Ein Step ohne absoluten Wert lässt den Wert darunter durch, einer ohne relativen verschiebt nichts
            values = [v or _Value(None) for v in values] if any(values) else []
            relative = [v if v and v.value is not None else _Value(0.0) for v in relative] if any(relative) else []
            if not values and not relative:
                names = ", ".join(sorted({k for st in steps for k in st.attrib})) or "leer"
                self.res.notes[f"Einträge ohne lesbaren Wert übersprungen (Step enthält: {names})"] += 1
                continue
            def layer(name: str) -> tuple[float, ...]:
                found = (_ma_number(st.get(name)) for st in steps)
                return tuple(100.0 if v is None else max(0.0, round(v, 3)) for v in found)

            def curve(name: str) -> tuple[Optional[float], ...]:
                # Nur "Free" gibt den Griff direkt in Prozent des Kanals an
                found = tuple(_ma_number(st.get(name)) if st.get(name + "SplineType") == "Free" else None for st in steps)
                return found if len(steps) > 1 and any(v is not None for v in found) else ()

            # Speed (in Hertz) und Measure (in Schlägen) sind Festkommazahlen, Wert × 2^24
            speed, measure = _ma_number(ph.get("Speed")), _ma_number(ph.get("Measure"))
            out.append(_Entry(
                fid, attr, values, relative,
                speed=round(speed / (1 << 24) * 60.0, 2) if speed else 60.0,
                beats=round(measure / (1 << 24), 3) if measure else 0.0,
                widths=layer("Width"), transitions=layer("Trans"),
                smooth=any(_ma_number(st.get(k)) for st in steps for k in ("Accel", "Decel")
                           if st.get(k + "SplineType") != "Free"),
                leaving=curve("Accel"), arriving=curve("Decel"),
                phase=_ma_number(ph.get("Phase")), preset=self.preset_ref(ph.get("AbsPreset")),
                refs=self._step_refs(steps), speed_master=self.speed_master(ph.get("SpeedMaster")),
                selective=ph.get("Selective") == "Selective"))
        return out

    def curve(self, show: Show, fid: int, e: "_Entry", attr: str, relative: bool) -> tuple[tuple, tuple]:
        """Griffe der Kurve in Prozent des Kanals, erst die aus den Steps heraus, dann die hinein. Leer ohne eigene."""
        if relative != bool(e.relative) or not (e.leaving or e.arriving):
            return (), ()
        function = next((v.function for v in (e.relative or e.steps) if v.function), "")
        scale = 1.0
        if function and fid != e.fid and fid in show.patch and e.fid in show.patch:
            # Das Preset stammt von einem anderen Gerät, und die Griffe zählen in Prozent von dessen Schwenkbereich
            mine, other = (next((c.percent(function, 1.0, True) for c in show.channels(f) if c.attribute == a), None)
                           for f, a in ((fid, attr), (e.fid, show.match_attribute(e.fid, e.attr))))
            scale = mine / other if mine and other else 1.0
        none = (None,) * len(e.relative or e.steps)
        return tuple(tuple(None if v is None else round(v * scale, 4) for v in side or none)
                     for side in (e.leaving, e.arriving))

    def speed_master(self, name: Optional[str]) -> int:
        """Nummer zum Namen eines Speed Masters, 0 = keiner. Sein Tempo steht nicht in der Datei.

        "None" am Phaser heißt hier: Es gilt der Speed Master der Sequenz. Das Handbuch sagt dazu nichts, aber alle
        mitgelieferten Phaser-Presets tragen "None", auch in Sequenzen, die einem Speed Master folgen sollen.
        """
        name = " ".join((name or "").split())
        if name.lower() in ("", "none"):
            return 0
        masters = self.show.speed_masters
        number = self.speed_numbers.get(name.lower())
        if not number:
            number = next((m.number for m in masters.values() if name.lower() in (m.ma_name.lower(), m.label.lower())), 0)
        plain = _SPEED_NUMBER.fullmatch(name)             # Speed Master ohne eigenen Namen
        if not number:
            number = int(plain[1]) if plain else next(
                n for n in count(1) if n not in masters and n not in self.speed_numbers.values())
        found = masters.setdefault(number, SpeedMaster(number))
        if found.label == found.ma_name and not plain:    # nicht in KellerLicht umbenannt
            found.label = name
        found.ma_name = name
        return found.number

    def _step_refs(self, steps: list[ET.Element]) -> tuple[str, ...]:
        refs = tuple(ref if (ref := self.preset_ref(st.get("Integrated"))) in self.targets else "" for st in steps)
        return refs if any(refs) else ()

    def resolve(self, show: Show, fid: int, e: "_Entry",
                relative: bool = False) -> Optional[tuple[str, list[Optional[float]]]]:
        """Attributname und Step-Werte in Prozent für dieses Fixture, None wenn es sie nicht kann."""
        steps = e.relative if relative else e.steps
        if not steps:
            return None
        if fid not in show.patch:
            if any(v.function for v in steps):
                self.res.notes["Werte in Grad für nicht gepatchte Fixtures übersprungen"] += 1
                return None
            return e.attr, [v.value for v in steps]
        attr = show.match_attribute(fid, e.attr)
        channels = {c.attribute: c for c in show.channels(fid)}
        if attr is None:
            # z. B. Gobo1PosRotate liegt im Kanal Gobo1Pos
            attr = next((c.attribute for c in channels.values()
                         if any(f.attribute.lower() == e.attr.lower() for f in c.functions)), None)
        if attr is None:
            return None
        out = []
        for v in steps:
            if v.value is None:
                out.append(None)
                continue
            val = v.value if not v.function else (
                channels[attr].percent(v.function, v.value, relative) if attr in channels else None)
            if val is None:
                self.res.notes["Physikalische Werte ohne passende Gerätedaten übersprungen"] += 1
                return None
            # Werte aus Presets können von einem anderen Gerät stammen, dann zählt dessen Kanal
            source = fid if v.function else e.fid
            dimmer = show.split_dimmer(source) if attr == "Dimmer" and source in show.patch else None
            if dimmer and relative:
                val *= 100 / (dimmer.dimmer_range[1] - dimmer.dimmer_range[0])
            elif dimmer:
                val = dimmer.from_channel(val)
            out.append(round(val, 4))
        return attr, out


@dataclass
class _Value:
    value: Optional[float]    # None: MA-Wert "Release", der Wert darunter gilt
    function: str = ""        # gesetzt: physikalischer Wert (z. B. Grad) dieser Kanalfunktion


def _step_value(step: ET.Element, layer: str, attr: str) -> Optional[_Value]:
    """Wert eines Steps auf der Ebene "Absolute" oder "Relative", in Prozent oder physikalisch."""
    if any("Release" in (step.get(layer + kind) or "") for kind in ("", "Phys")):
        return _Value(None)
    val = _ma_number(step.get(layer))
    if val is not None:
        return _Value(max(0.0, min(100.0, val)) if layer == "Absolute" else val)
    val = _ma_number(step.get(layer + "Phys"))
    return None if val is None else _Value(val, step.get("Function") or attr)


@dataclass
class _Entry:
    fid: int
    attr: str
    steps: list[_Value]       # absolute Werte, leer wenn der Eintrag nur relativ ist
    relative: list[_Value]    # Verschiebung gegenüber dem aktuellen Wert, leer wenn es keine gibt
    speed: float = 60.0
    speed_master: int = 0
    beats: float = 0.0
    widths: tuple[float, ...] = ()
    transitions: tuple[float, ...] = ()
    smooth: bool = False
    phase: Optional[float] = None
    preset: str = ""          # aus diesem Preset stammt der Eintrag, z. B. "4.1"
    refs: tuple[str, ...] = ()       # dasselbe je Step
    leaving: tuple[Optional[float], ...] = ()      # Griffe der Kurve, siehe Phaser.leaving
    arriving: tuple[Optional[float], ...] = ()
    selective: bool = False   # gilt nur für dieses Gerät, auch in einem Preset für alle

    def mirrored(self, sign: int) -> "_Entry":
        """Andersherum (-1) oder still in der Mitte (0). Grad zählen ab der Mitte, Prozent von 0 bis 100."""
        def turn(v: _Value, middle: float) -> _Value:
            return replace(v, value=None if v.value is None else middle + (v.value - middle) * sign)

        return replace(self, steps=[turn(v, 0.0 if v.function else 50.0) for v in self.steps],
                       relative=[turn(v, 0.0) for v in self.relative], refs=(),
                       leaving=tuple(None if v is None else v * sign for v in self.leaving),
                       arriving=tuple(None if v is None else v * sign for v in self.arriving))


def _group(number: int, el: ET.Element, label: str) -> Group:
    items = [it for it in el.iter("Item") if it.get("IDType", "0") == "0" and (it.get("ID") or "").isdigit()]
    grid = [[int(_number(it.get(k)) or 0) for k in "XY"] for it in items]
    return Group(number, [int(it.get("ID")) for it in items], label, grid if any(map(any, grid)) else [])


def _add(ctx: _Context, show: Show, values: Values, phasers: list[Phaser], entries: list[tuple[int, _Entry]],
         spread: Optional[dict[int, float]] = None, links: Optional["_Links"] = None, preset: str = "") -> None:
    """Einzelwerte in `values`, mehrstufige und relative Einträge als Phaser (einer je Attribut und Step-Folge)."""
    multi: dict[tuple, list[tuple[int, Optional[float]]]] = {}
    moved: dict[tuple[int, str], tuple] = {}      # Relativer Anteil je Gerät und Attribut, der letzte gilt
    touched: set[tuple[int, str]] = set()
    for fid, e in entries:
        for relative in (False, True):
            resolved = ctx.resolve(show, fid, e, relative)
            if resolved is None:
                continue
            attr, steps = resolved
            if not relative:
                touched.add((fid, attr))
            if links is not None and not relative:
                links.set(fid, attr, preset or e.preset)
            if len(steps) == 1 and not relative:
                values.setdefault(fid, {})[attr] = steps[0]
                continue
            leaving, arriving = ctx.curve(show, fid, e, attr, relative)
            key = (attr, tuple(steps), e.speed, e.speed_master, e.beats, e.widths, e.transitions, e.smooth, relative,
                   () if relative else e.refs, leaving, arriving)
            place = (fid, spread.get(fid, 0.0) if spread else e.phase or 0.0)
            if relative:
                moved[(fid, attr)] = key, place
            elif any(v is not None for v in steps):
                multi.setdefault(key, []).append(place)
    for key, place in moved.values():
        if any(key[1]) or any(key[-2]) or any(key[-1]):       # beim Kreis steht die Bewegung von Pan nur in der Kurve
            multi.setdefault(key, []).append(place)
    # spätere Einträge ersetzen die Phaser früherer Rezepte am selben Attribut, auch durch einen festen Wert
    phasers[:] = _without(phasers, lambda fid, attr: (fid, attr) in touched)
    phasers[:] = _without(phasers, lambda fid, attr: (fid, attr) in moved, relative=True)
    for (attr, steps, speed, speed_master, beats, widths, transitions, smooth, relative, refs,
         leaving, arriving), found in multi.items():
        phasers.append(Phaser(fixtures=[fid for fid, _ in found], attribute=attr, form="steps", speed=speed,
                              speed_master=speed_master,
                              steps=list(steps), relative=relative, widths=list(widths),
                              transitions=list(transitions), beats=beats, smooth=smooth, refs=list(refs),
                              leaving=list(leaving), arriving=list(arriving),
                              phases=[phase for _, phase in found]))


class _Links:
    """Sammelt für eine Cue, welches kopierbare Preset welchen Wert geliefert hat. Der letzte gewinnt."""

    def __init__(self, targets: set[str]):
        self.targets = targets
        self.owner: dict[tuple[int, str], str] = {}
        # Preset -> Phase, gespiegelte Attribute, Richtung und Tempo je Fixture aus dem Rezept
        self.places: dict[str, dict[int, tuple[float, str, int, float]]] = {}

    def set(self, fid: int, attr: str, preset: str) -> None:
        if preset in self.targets:
            self.owner[(fid, attr)] = preset
        else:
            self.owner.pop((fid, attr), None)

    def result(self) -> list[PresetLink]:
        attrs: dict[tuple[str, int], set[str]] = {}
        for (fid, attr), preset in self.owner.items():
            attrs.setdefault((preset, fid), set()).add(attr)
        groups: dict[tuple[str, tuple[str, ...], str], list[tuple[int, float, int, float]]] = {}
        for (preset, fid), names in attrs.items():
            phase, mirror, sign, speed = self.places.get(preset, {}).get(fid, (0.0, "", 1, 0.0))
            groups.setdefault((preset, tuple(sorted(names)), mirror), []).append((fid, phase, sign, speed))
        return [PresetLink(preset, [x[0] for x in found], list(names), [x[1] for x in found],
                           mirror, [x[2] for x in found] if mirror else [],
                           [x[3] for x in found] if any(x[3] for x in found) else [])
                for (preset, names, mirror), found in groups.items()]


def _recipe_matrick(ctx: _Context, rec: ET.Element) -> MAtrick:
    """Verteilung des Rezepts: die aus dem Pool, auf die es verweist, samt seinen eigenen Angaben."""
    ref, _ = ctx.lookup(rec.get("MAtricks"))
    return from_ma_xml({} if ref is None else ref.attrib).overridden(from_ma_xml(rec.attrib))


def _cue_recipe(ctx: _Context, rec: ET.Element, preset: str, names: Optional[frozenset[str]]) -> CueRecipe:
    source = ctx.matricks_number(rec)
    if source in ctx.changed:
        matrick = {k: v for k, v in asdict(from_ma_xml(rec.attrib)).items() if v is not None and k != "label"}
    else:
        source, full = 0, _recipe_matrick(ctx, rec)
        unused = {"invert", "y_invert"} if not full.mirror else set()
        matrick = {k: v for k, v in asdict(full).items() if k not in unused and (v or isinstance(v, float))}
    return CueRecipe(ctx.group_number(rec), preset, matrick, sorted(names or ()),
                     ctx.speed_master(rec.get("SpeedMasterOverride")), source)


def _recipe_places(ctx: _Context, rec: ET.Element, group: ET.Element,
                   preset: Optional[ET.Element]) -> dict[int, tuple[float, str, int, float]]:
    """Fixtures des Rezepts nach der Unterauswahl: Phasenversatz, gespiegelte Attribute, Richtung, Tempo (0 = Preset)."""
    places = _group(0, group, "").places()
    matrick, grid = _recipe_matrick(ctx, rec), list(places.values())
    signs, mirror = matrick.signs(grid), ""
    if preset is not None and any(s != 1 for s in signs):
        entries = [e for own in ctx.entries_by_fixture(preset).values() for e in own]
        moving = {e.attr for e in entries if len(e.steps or e.relative) > 1}    # siehe Preset.mirrored
        mirror = " ".join(n for n in matrick.mirror.split() if not moving or n in moving)
    return {fid: (phase, mirror, sign if mirror else 1, speed or 0.0)
            for fid, phase, sign, speed in zip(places, matrick.spread(grid), signs, matrick.speeds(grid)) if phase is not None}


def _apply_recipe(ctx: _Context, show: Show, rec: ET.Element, values: Values,
                  phasers: list[Phaser], links: _Links, cooked: set[tuple[int, str]]) -> None:
    """Rezept ausrechnen, außer MA hat das schon getan: dann stehen seine Werte in `cooked`."""
    names, certain = ctx.recipe_filter(rec)
    if rec.get("Enabled", "Yes") != "Yes" or cooked and not certain:
        return        # das Rezept kann auch absichtlich leer geblieben sein
    group, _ = ctx.lookup(rec.get("Selection"))
    preset, _ = ctx.lookup(rec.get("Values") or rec.get("Preset"))
    if group is None or preset is None:
        if rec.get("Selection") and rec.get("Values") and not cooked:
            ctx.res.notes["Rezept ohne mitexportierte Gruppe/Preset übersprungen"] += 1
        return
    places = _recipe_places(ctx, rec, group, preset)
    spread = {fid: phase for fid, (phase, _, _, _) in places.items()}
    picked = [(fid, e.mirrored(sign) if sign != 1 and e.attr in mirror.split() else e)
              for fid, (_, mirror, sign, _) in places.items()
              for e in ctx.entries_for(preset, fid)
              if names is None or e.attr.lower() in names]
    if override := ctx.speed_master(rec.get("SpeedMasterOverride")):
        picked = [(fid, replace(e, speed_master=override)) for fid, e in picked]
    picked = [(fid, replace(e, speed=places[fid][3]) if places[fid][3] else e) for fid, e in picked]
    if cooked:          # MA lässt beim Berechnen auch einzelne Geräte aus
        picked = [(fid, e) for fid, e in picked if (fid, e.attr) not in cooked]
    _add(ctx, show, values, phasers, picked, spread if any(spread.values()) else None,
         links, ctx.preset_ref(rec.get("Values") or rec.get("Preset")))


def _read_preset(ctx: _Context, show: Show, ptype: int, number: int, obj: ET.Element) -> Optional[Preset]:
    vals: Values = {}
    entries = ctx.entries_by_fixture(obj)
    shared = [e for own in entries.values() for e in own if not e.selective]
    universal = obj.get("PresetMode") == "Universal" and bool(shared)
    mixed = not universal or any(e.selective for own in entries.values() for e in own)
    keep = f"{ptype}.{number}" in ctx.copied      # auch leere oder freigebende Presets lassen sich kopieren
    for fid, own in entries.items():
        for e in own:
            resolved = ctx.resolve(show, fid, e)
            if resolved and (resolved[1][0] is not None or keep):
                vals.setdefault(fid, {})[resolved[0]] = resolved[1][0]
    # Mehrstufige Einträge als Phaser
    moving = [(fid, e) for fid, own in entries.items() if fid in show.patch for e in own if len(e.steps) > 1 or e.relative]
    if shared:
        # Grad-Werte, Phaser und was nicht für alle gilt, hängt vom Gerät ab: für jedes passende Fixture einzeln eintragen
        for fid in show.patch:
            if fid in entries:
                continue
            found = ctx.entries_for(obj, fid)
            if mixed or any(e.steps and e.steps[0].function for e in found):
                for e in found:
                    if (resolved := ctx.resolve(show, fid, e)) and (resolved[1][0] is not None or keep and mixed):
                        vals.setdefault(fid, {})[resolved[0]] = resolved[1][0]
            moving += [(fid, e) for e in found if len(e.steps) > 1 or e.relative]
    phasers: list[Phaser] = []
    _add(ctx, show, {}, phasers, moving)
    if not vals and not phasers and not keep:
        return None
    return Preset(ptype, number, vals, _label(obj), universal, [p for p in phasers if not p.relative],
                  [p for p in phasers if p.relative])


def _cue_commands(ctx: _Context, show: Show, text: str) -> list[str]:
    """Befehle einer Cue, die KellerLicht ausführen kann, sofern sie etwas bewirken."""
    lines = split_commands(text)
    lua = [line for line in lines if line.lower().startswith("lua")]
    if lua:
        ctx.res.notes["Lua-Aufrufe in Cues werden nicht ausgeführt"] += 1
    rest = [line for line in lines if line not in lua]
    known = [line for line in rest if _understood(line, show)]
    useful = any(_useful(ctx, line) for line in known)
    if len(known) < len(rest):
        ctx.res.notes["Cues mit MA-Befehlen, die KellerLicht nicht kennt, führen "
                      + ("nur einen Teil ihrer Befehle aus" if useful else "ihren Befehl nicht aus")] += 1
    return known if useful else []


def _read_sequence(ctx: _Context, show: Show, seq_el: ET.Element, number: int) -> Sequence:
    priority = seq_el.get("Priority")
    seq = Sequence(number, label=_label(seq_el), tracking=seq_el.get("Tracking") != "No",
                   priority=priority if priority in PRIORITIES else "LTP",
                   speed_master=ctx.speed_master(seq_el.get("SpeedMaster")), speed_scale=speed_scale(seq_el.get("SpeedScale") or "") or 1.0,
                   color=ctx.appearances.get(seq_el.get("Appearance"), ""))
    tracked: set[tuple[int, str]] = set()
    for cue_el in seq_el.findall("Cue"):
        no = _number(cue_el.get("No"))
        if no is None:
            continue   # OffCue u. ä. haben keine Nummer
        values: Values = {}
        phasers: list[Phaser] = []
        fade, color, commands, recipes, links = 0.0, "", [], [], _Links(ctx.targets)
        live = {id(rec) for rec in ctx.live_recipes(cue_el)} if ctx.stored or ctx.changed else set()
        for i, part in enumerate(cue_el.findall("Part")):
            if i == 0:
                fade = _number(part.get("CueInFade")) or 0.0
                color = ctx.appearances.get(part.get("Appearance"), "")
            commands += _cue_commands(ctx, show, part.get("Command") or "")
            # Berechnete Rezepte stehen fertig in den Werten, mit MAtricks und Filtern. MA exportiert aber auch
            # Parts, in denen nur ein Teil der Rezepte berechnet ist, z. B. der Dimmer, nicht aber der Farbphaser.
            cooked = _cooked(part)
            for rec in part.findall("StandardRecipe"):
                if (ref := ctx.preset_ref(rec.get("Values"))) in ctx.targets:
                    selection, _ = ctx.lookup(rec.get("Selection"))
                    if selection is not None:
                        preset, _ = ctx.lookup(rec.get("Values"))
                        links.places.setdefault(ref, {}).update(_recipe_places(ctx, rec, selection, preset))
                names, certain = ctx.recipe_filter(rec)
                if names is not None and ref not in ctx.targets and id(rec) in live and ref:
                    preset, _ = ctx.lookup(rec.get("Values"))             # nur, was das Preset auch enthält
                    names &= {e.attr.lower() for own in ctx.entries_by_fixture(preset).values() for e in own}
                if id(rec) in live and ref and certain and names != frozenset():
                    recipes.append(_cue_recipe(ctx, rec, ref, names))
                _apply_recipe(ctx, show, rec, values, phasers, links, cooked)
            for data in part.findall("PresetData"):   # gespeicherte Werte gewinnen gegen Rezepte
                _add(ctx, show, values, phasers, [(e.fid, e) for e in ctx.phaser_values(data)], links=links)
        if not seq.tracking:
            tracked.clear()
        for fid, attrs in values.items():
            for attr in list(attrs):
                if attrs[attr] is not None:
                    tracked.add((fid, attr))
                elif (fid, attr) in tracked:
                    tracked.discard((fid, attr))
                else:
                    del attrs[attr]              # nichts da, was freizugeben wäre
        values = {fid: attrs for fid, attrs in values.items() if attrs}
        command = "; ".join(commands)
        if no == 0 and not values and not phasers and not command:
            continue      # leere CueZero
        seq.cues[no] = Cue(no, values, fade, _label(cue_el), phasers, command, links.result(), recipes, color=color)
    return seq


def _appearance_color(el: ET.Element) -> str:
    """Farbe einer Appearance. Bilder übernimmt KellerLicht nicht, aber die Farbe, in der MA sie einfärbt."""
    back = [int(_number(el.get(key)) or 0) for key in ("BackR", "BackG", "BackB")]
    tint = [round(255 * float(x)) for x in (el.get("Color") or "0,0,0,0").split(",")[:3]]
    if not _number(el.get("BackAlpha")) or not any(back):
        if "MediaFileName" not in el.attrib or min(tint) == 255:
            return ""                     # ohne Hintergrund, oder ein Bild in seinen eigenen Farben
        back = tint
    return "#" + "".join(f"{min(x, 255):02x}" for x in back) if any(back) else ""


def _import_dependencies(ctx: _Context, show: Show) -> None:
    """Mitexportierte Gruppen, Presets und MAtricks auf freie Plätze legen."""
    for addr, (obj, num) in ctx.by_addr.items():
        last = num.rsplit(".", 1)[-1] if num else ""
        if not last.isdigit():
            continue
        number = int(last)
        parts = addr.split(".")
        if obj.tag == "Group":
            if number in show.groups:
                ctx.res.notes["Gruppen-Platz schon belegt, Gruppe nicht übernommen"] += 1
                continue
            show.groups[number] = _group(number, obj, _label(obj))
            ctx.res.groups.append(number)
        elif obj.tag == "MAtrick":
            if number not in show.matricks_pool:
                show.matricks_pool[number] = from_ma_xml(obj.attrib, _label(obj))
                ctx.res.matricks.append(number)
        elif obj.tag == "Preset" and "presetpools" in parts:
            ptype = POOL_TYPES.get(parts[parts.index("presetpools") + 1])
            if ptype is None:
                continue
            if (ptype, number) in show.presets:
                ctx.res.notes["Preset-Platz schon belegt, Preset nicht übernommen"] += 1
                continue
            preset = _read_preset(ctx, show, ptype, number, obj)
            if preset:
                show.presets[(ptype, number)] = preset
                ctx.res.presets.append(f"{ptype}.{number}")


# ---------------------------------------------------------------- Data Pool

def _understood(line: str, show: Show) -> bool:
    """Kann KellerLicht den Befehl ausführen? Aufgerufene Makros müssen dafür schon übernommen sein."""
    try:
        cmd = parse(line)
        if cmd.action == "macro":
            show.find_macro(cmd.params["number"])
        return True
    except ParseError:
        return False


def _useful(ctx: _Context, line: str) -> bool:
    """Nur aufzuräumen oder Variablen zu setzen, die niemand liest, bewirkt nichts. Die Taste täte scheinbar etwas."""
    cmd = parse(line)
    if cmd.action == "set_variable":
        return cmd.params["name"].lower() in ctx.read_variables
    return cmd.action not in ("clear", "clearall")


def _calls_macro(line: str) -> bool:
    try:
        return parse(line).action == "macro"
    except ParseError:
        return False


def _without_view_commands(lines: list[str]) -> list[str]:
    """Ohne Befehle, die nur die Ansicht im Pult betreffen oder in KellerLicht von selbst passieren (Cook)."""
    rest = [line for line in lines if not re.match(r"(grid\b|cook sequence\b|set userprofile\b)", line, re.I)]
    # Blind darf nur weg, wenn das Makro keine Werte in den Programmer holt, sonst wären sie live zu sehen
    if not any(re.match(r"(at|preset|fixture)\b", line, re.I) for line in rest):
        rest = [line for line in rest if not re.match(r"blind( on| off)?$", line, re.I)]
    return rest


def _place(pool: dict, number: int, label: str) -> int:
    """Platz für ein Makro oder Layout: Eigene Objekte mit anderem Namen bleiben erhalten."""
    if number not in pool or pool[number].label == label:
        return number
    same = next((n for n, o in pool.items() if label and o.label == label), None)
    return same if same is not None else max(pool) + 1


def _import_macros(ctx: _Context, show: Show, pool: ET.Element) -> dict[int, int]:
    numbers: dict[int, int] = {}
    waiting = {}
    for number, el in _numbered(pool.find("Macros"), "Macro"):
        lines = _without_view_commands(
            [c for m in el.findall("MacroLine") for c in split_commands(m.get("Command") or "")])
        if lines:
            waiting[number] = lines, _label(el)
    while ready := [n for n, (lines, _) in waiting.items() if all(_understood(line, show) for line in lines)]:
        for number in ready:            # danach sind auch Makros möglich, die diese hier aufrufen
            lines, label = waiting.pop(number)
            n = numbers[number] = _place(show.macros, number, label)
            show.macros[n] = Macro(n, lines, label)
            ctx.res.macros.append(n)
    # Übrig sind Makros mit fremden Befehlen und solche, die Fehlendes aufrufen. Bei den zweiten entfällt der Aufruf.
    for number, (lines, label) in list(waiting.items()):
        rest = [line for line in lines if _understood(line, show)]
        if rest and all(_calls_macro(line) for line in lines if line not in rest) and any(
                _useful(ctx, line) and not _calls_macro(line) for line in rest):
            del waiting[number]
            n = numbers[number] = _place(show.macros, number, label)
            show.macros[n] = Macro(n, rest, label)
            ctx.res.macros.append(n)
            ctx.res.notes["Makros ohne ihre Aufrufe von Makros, die KellerLicht nicht ausführen kann"] += 1
    if waiting:
        ctx.res.notes["Makros mit Befehlen, die KellerLicht nicht kennt, übersprungen"] += len(waiting)
    return numbers


_LAYOUT_COLS, _LAYOUT_ROWS = 64, 48     # so fein darf das Raster höchstens werden


def _import_layouts(ctx: _Context, show: Show, pool: ET.Element, macros: dict[int, int]) -> None:
    """Layout-Elemente auf das KellerLicht-Raster legen. MA rechnet in Pixeln, y zeigt nach oben."""
    for number, el in _numbered(pool.find("Layouts"), "Layout"):
        found = []
        for item in el:
            if item.tag == "NullChild":
                continue
            ref = _layout_ref(ctx, show, item.get("Object") or item.get("Assign"), macros)
            box = [_number(item.get(a) or item.get(b)) for a, b in
                   (("PosX", "PositionX"), ("PosY", "PositionY"), ("PositionW", "Width"), ("PositionH", "Height"))]
            if ref is None or box[0] is None or box[1] is None:
                ctx.res.notes["Layout-Elemente ohne passendes Objekt übersprungen"] += 1
                continue
            found.append((ref, item, box[0], box[1], box[2] or 50.0, box[3] or 50.0))
        if not found:
            continue
        left, bottom = min(f[2] for f in found), min(f[3] for f in found)
        right, top = max(f[2] + f[4] for f in found), max(f[3] + f[5] for f in found)
        cell = max((right - left) / _LAYOUT_COLS, (top - bottom) / _LAYOUT_ROWS,
                   min(min(f[4], f[5]) for f in found) / 2, 1.0)
        cols, rows = max(4, math.ceil((right - left) / cell)), max(2, math.ceil((top - bottom) / cell))
        label = _label(el)
        n = _place(show.layouts, number, label)
        show.layouts[n] = Layout(n, label, cols, rows, elements=[
            LayoutElement(kind, target, x=round((x - left) / cell), y=round((top - y - h) / cell),
                          w=max(1, round(w / cell)), h=max(1, round(h / cell)),
                          label=_label(item) or (_label(ctx.lookup(item.get("Object") or item.get("Assign"))[0])
                                                 if kind == "command" else ""))
            for (kind, target), item, x, y, w, h in found])
        ctx.res.layouts.append(n)
        main = f"layout:{n}"                     # ohne View wäre das Layout in der Oberfläche nicht zu finden
        if all(v.main != main for v in show.views.values()):
            number = max(show.views, default=0) + 1
            show.views[number] = View(number, label or f"Layout {n}", main)


def _layout_ref(ctx: _Context, show: Show, addr: Optional[str], macros: dict[int, int]) -> Optional[tuple[str, str]]:
    if m := re.fullmatch(r"ShowData\.Masters\.Speed\.'?(.+?)'?", addr or ""):
        return "speed", str(ctx.speed_master(m[1]))
    obj, num = ctx.lookup(addr)
    last = num.rsplit(".", 1)[-1]
    if obj is None or not last.isdigit():
        return None
    number = int(last)
    if obj.tag == "Group" and number in show.groups:
        return "group", str(number)
    if obj.tag == "Sequence" and number in show.sequences:
        return "sequence", str(number)
    if obj.tag == "Macro" and number in macros:
        return "macro", str(macros[number])
    if obj.tag == "MAtrick" and number in show.matricks_pool:
        return "command", f"MAtricks {number}"
    if obj.tag == "Preset":
        parts = _norm(addr).split(".")
        ptype = POOL_TYPES.get(parts[parts.index("presetpools") + 1]) if "presetpools" in parts else None
        if ptype and (ptype, number) in show.presets:
            return "preset", f"{ptype}.{number}"
    return None


def _import_pages(ctx: _Context, show: Show, pool: ET.Element) -> None:
    for page, el in _numbered(pool.find("Pages"), "Page"):
        for index, ex in _numbered(el, "Exec"):
            slot = index + 100            # der erste Platz einer Page ist Executor 101
            obj, num = ctx.lookup(ex.get("Object"))
            if slot in EXECUTOR_SLOTS and obj is not None and obj.tag == "Sequence" and int(num) in show.sequences:
                show.pages.setdefault(page, {})[slot] = int(num)


def _restore_variables(show: Show, pool: ET.Element) -> None:
    """Variablen setzen, mit denen Makros Gruppen zusammenstellen („SelectFixtures Group $Wahl … Store Group …“).

    Ihre Werte stehen nicht im Export. Sie ergeben sich daraus, welche der wählbaren Gruppen in der gespeicherten
    Gruppe stecken. Ohne sie fiele beim ersten Tastendruck alles weg, was vorher in der Gruppe war.
    """
    groups = {}
    for number, el in _numbered(pool.find("Groups"), "Group"):
        ids = frozenset(_group(number, el, "").fixtures)
        for ref in (str(number), _label(el).lower()):
            groups.setdefault(ref, ids)
    choices: dict[str, set[str]] = {}
    for el in pool.iter():
        for name, value in _SET_VARIABLE.findall(el.get("Command") or ""):
            if groups.get(" ".join(value.lower().split())):
                choices.setdefault(name.lower(), set()).add(value)
    content = lambda value: groups[" ".join(value.lower().split())]
    for macro in pool.iterfind("./Macros/Macro"):
        names: list[str] = []
        for line in (c for m in macro for c in split_commands(m.get("Command") or "")):
            if re.match(r"clear", line, re.I):
                names = []
            elif m := _SELECT_VARIABLE.match(line):
                names.append(m[1].lower())
            elif names and (m := _STORE_GROUP.match(line)):
                have = groups.get(" ".join((m[1] or m[2]).lower().split()), frozenset())
                for name in names:
                    fits = [v for v in choices.get(name, ()) if content(v) <= have]
                    # Überschneiden sich Gruppen, zählt die Wahl, die keine andere Variable erklären kann
                    others = [content(v) for n in names if n != name for v in choices.get(n, ())]
                    if fits:
                        show.variables[name] = min(
                            fits, key=lambda v: (sum(bool(o & content(v)) for o in others), len(content(v)), v))
                    else:
                        show.variables.pop(name, None)


def _import_pool(ctx: _Context, show: Show, pool: ET.Element) -> None:
    """Ganzen Data Pool übernehmen. Gleiche Nummern werden ersetzt."""
    res = ctx.res
    for number, el in _numbered(pool.find("Groups"), "Group"):
        group = _group(number, el, _label(el))
        if group.fixtures or number in ctx.stored:
            show.groups[number] = group
            res.groups.append(number)
    for number, el in _numbered(pool.find("MAtricks"), "MAtrick"):
        show.matricks_pool[number] = from_ma_xml(el.attrib, _label(el))
        res.matricks.append(number)
    for presets in pool.iterfind("./PresetPools/Presets"):
        ptype = POOL_TYPES.get(presets.get("Name", "").lower())
        for number, el in _numbered(presets, "Preset"):
            if ptype is None or ptype > 20 and f"{ptype}.{number}" not in ctx.copied:
                res.notes["Presets aus den „All“-Pools stehen nur in den Sequenzen, nicht im Preset-Pool"] += 1
                continue
            preset = _read_preset(ctx, show, ptype, number, el)
            if preset:
                show.presets[(ptype, number)] = preset
                res.presets.append(f"{ptype}.{number}")
    macros = _import_macros(ctx, show, pool)      # zuerst, damit Cues sie aufrufen können
    for number, el in _numbered(pool.find("Sequences"), "Sequence"):
        seq = _read_sequence(ctx, show, el, number)
        if not any(c.values or c.phasers or c.command or c.recipes for c in seq.cues.values()):
            if seq.cues:
                res.notes["Sequenzen ohne Lichtwerte und ohne nutzbaren Befehl übersprungen"] += 1
            continue
        show.sequences[number] = seq
        res.sequences.append(number)
        res.cues += len(seq.cues)
    _restore_variables(show, pool)
    _import_layouts(ctx, show, pool, macros)
    if not show.pages:
        _import_pages(ctx, show, pool)
    if not any(show.pages.values()):
        for number in res.sequences[:len(EXECUTOR_SLOTS)]:
            show.auto_assign(number)


def import_ma3_xml(show: Show, path: str | Path, sequence: Optional[int] = None,
                   pools: bool = True, before: Optional[dict[int, Sequence]] = None) -> Ma3Result:
    """`before`: Sequenzen des vorherigen Stands, deren Änderungen von Hand bleiben sollen. Sonst die der Show."""
    res = Ma3Result()
    root = ET.parse(path).getroot()
    seq_els, pool_els = root.findall("Sequence"), root.findall("Pool")
    if root.tag != "GMA3" or not (seq_els or pool_els):
        raise ValueError("Keine grandMA3-Sequenz und kein Data Pool in der Datei "
                         "(erwartet <GMA3><Sequence …> oder <GMA3><Pool …>)")
    before = dict(show.sequences if before is None else before)
    masters = {n: show.speed_masters.get(s.speed_master) for n, s in before.items()}
    ctx = _Context(root, res, show)

    for pool in pool_els[:1]:
        _import_pool(ctx, show, pool)
        kept = carry_edits(show, {n: s for n, s in before.items() if show.sequences.get(n) is not s}, masters)
        res.notes = Counter({**dict.fromkeys(kept, 1), **res.notes})      # zuerst, weil das Log kürzt
    new = []
    for i, el in enumerate(seq_els):
        first = sequence or (max(show.sequences, default=0) + 1)
        seq = _read_sequence(ctx, show, el, first + (i if sequence else len(new)))
        if seq.cues:
            new.append(seq)
    if not new and not pool_els:
        raise ValueError("Die Sequenz enthält keine Cues mit Werten")
    for seq in new:
        show.sequences[seq.number] = seq
        show.auto_assign(seq.number)
        res.sequences.append(seq.number)
        res.cues += len(seq.cues)

    missing = {f for n in res.sequences for c in show.sequences[n].cues.values()
               for f in list(c.values) + [x for p in c.phasers for x in p.fixtures] if f not in show.patch}
    if missing:
        what = "aus der Sequenz" if len(res.sequences) == 1 else "aus den Sequenzen"
        res.notes[f"{len(missing)} Fixtures {what} sind nicht gepatcht (erst MVR importieren)"] += 1
    if res.sequences:
        res.sequence = show.selected_sequence = res.sequences[0]
        res.label = show.sequences[res.sequence].label
    if pools and seq_els:
        _import_dependencies(ctx, show)
    show.save()
    for cb in show.listeners:
        cb()
    return res
