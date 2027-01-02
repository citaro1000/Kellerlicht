"""Kommandozeilen-Parser mit grandMA3-ähnlicher Syntax.

Unterstützt (Schlüsselwörter dürfen abgekürzt werden, Groß/Klein egal):

    Fixture 1 Thru 4 At 50
    Fixture 1 + 3 + 7 Thru 9 - 8 At Full
    At 75                      (auf aktuelle Auswahl)
    Fixture 2 Attribute "ColorRGB_R" At 100
    Clear / ClearAll
    Store Cue 3 / Store Sequence 2 Cue 1
    Go / Go Sequence 2 / GoBack / Goto Cue 3 / Off Sequence 1
    Goto Cue "Rot" Sequence "Farbe" / Go Macro "Intro"     (Namen statt Nummern)
    Off Sequence "Farbe*" - Sequence "Farbe Rot"           (* steht für beliebigen Text)
    Label Sequence 2 "Farbe"
    Set Sequence 2 Priority "Swap"
    SetGlobalVariable "Modus" "Farbe" / Label Sequence 2 $Modus      (Variablen werden mit der Show gespeichert)
    Patch Fixture 5 Type "RGB Par" Address 1.17
    Patch Fixture 11 Thru 14 Type "Dimmer" Address 1.100   (fortlaufende Adressen)
    Unpatch Fixture 5
    Delete Cue 3 / Delete Sequence 2
    Phaser Sinus Attribute "Dimmer" Speed 60 Low 0 High 100 [Width 100]
    Phaser Steps 100 0 Speed 120 Trans 0 Width 50 Phase 0 Thru 360
    Phaser Off
    SpeedMaster 1 At 120
    SpeedMaster "BPM" Tap
    Set Sequence 3 SpeedMaster 1
    Set Sequence 3 SpeedScale 0.5      (oder wie in grandMA3: Set Sequence 3 Property "SpeedScale" "Div2")
    MAtricksBlock 2 / MAtricksGroup 3 / MAtricksWings 2 / MAtricksShuffle / MAtricksReset / MAtricks 5
    Store MAtricks 5 [/Merge]  (ändert auch Cues, deren Rezepte aus grandMA3 die Verteilung benutzen)
    Copy MAtricks 5 At "Pars *" [/Merge] / Set MAtricks 5 Property "XWings" "2"
    SelectFixtures Group 3     (ergänzt die Auswahl)
    Store Group "Pars" /Overwrite      (ändert auch Cues, deren Rezepte aus grandMA3 die Gruppe benutzen)
    Store Group 3 Label "Pars" / Group 3 At 50 / Delete Group 3
    Copy Preset 4.1 At Preset 4.20 [/Merge]    (ändert auch Cues, die Preset 4.20 aus grandMA3 benutzen)
    Store Preset 4.1 Label "Rot" / Preset 4.1 / Fixture 1 Thru 4 At Preset 4.1
    Sequence 2 At 70           (Master der Sequenz)
    FaderMaster Group 1 At 50  (Groupmaster)
    Assign Sequence 3 Executor 201 / Assign Sequence 3 Executor 2.201
    Go Executor 201 / Off Executor 201 / Executor 201 At 50 / Delete Executor 201
    Page 2 / Page + / Page -
    Toggle Executor 201 / Top Executor 201 / Toggle Sequence 2
    Store Macro 5 "Fixture 1 At Full; Go Executor 201" Label "Intro" / Macro 5 / Delete Macro 5
    SaveShow / SaveShow "Party" / LoadShow "Party" / NewShow "Silvester"
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional, Union

from .matricks import PROPERTIES


class ParseError(Exception):
    pass


# Prioritäten einer Sequenz wie in grandMA3, die stärkste zuerst
PRIORITIES = ("Super", "Swap", "HTP", "Highest", "High", "LTP", "Low", "Lowest")

SHOW_ACTIONS = ("save_show", "load_show", "new_show")


# Kanonische Schlüsselwörter. Reihenfolge = Priorität beim Auflösen
# mehrdeutiger Abkürzungen (wie bei MA: "F" -> Fixture, "T" -> Thru).
KEYWORDS = [
    "Fixture", "Thru", "At", "Full", "Zero", "Attribute", "Clear", "ClearAll",
    "Store", "Sequence", "Cue", "Go", "GoBack", "Goto", "Off", "Patch",
    "Unpatch", "Type", "Address", "Delete", "Phaser", "Speed", "Low", "High",
    "Width", "Sinus", "Ramp", "Square", "Fade", "Group", "Label", "Preset",
    "Executor", "Page", "Assign", "Phase", "Trans", "Steps", "Macro", "Toggle", "Top",
    "MAtricks", "MAtricksBlock", "MAtricksGroup", "MAtricksWings", "MAtricksShuffle", "MAtricksReset",
    "SaveShow", "LoadShow", "NewShow", "SetGlobalVariable", "Copy", "SelectFixtures",
    "FaderMaster", "Set", "Priority", "SpeedMaster", "SpeedScale", "Tap", "Property",
]
ALIASES = {
    "fi": "Fixture", "f": "Fixture", "t": "Thru", "th": "Thru", "attr": "Attribute",
    "seq": "Sequence", "go+": "Go", "go-": "GoBack", "ca": "ClearAll",
    "sin": "Sinus", "ph": "Phaser", "mablock": "MAtricksBlock", "magroup": "MAtricksGroup",
    "mawings": "MAtricksWings", "mashuffle": "MAtricksShuffle", "mareset": "MAtricksReset",
}


def resolve_keyword(word: str) -> Optional[str]:
    lw = word.lower()
    if lw in ALIASES:
        return ALIASES[lw]
    for kw in KEYWORDS:
        if kw.lower() == lw:
            return kw
    for kw in KEYWORDS:
        if kw.lower().startswith(lw):
            return kw
    return None


TOKEN_RE = re.compile(r"""\s*(?:(?P<str>"[^"]*"|'[^']*')|(?P<var>\$[A-Za-z_][A-Za-z0-9_]*)|(?P<num>\d+(?:\.\d+)?)|"""
                      r"(?P<op>[+\-])|(?P<opt>/[A-Za-z]+)|(?P<word>[A-Za-z_][A-Za-z0-9_+\-]*))")


@dataclass
class Token:
    kind: str  # kw | num | str | op
    value: Union[str, float]
    text: str


def tokenize(line: str) -> list[Token]:
    tokens: list[Token] = []
    pos = 0
    line = line.rstrip()
    if line.count('"') % 2:          # wie MA: das letzte Anführungszeichen darf fehlen
        line += '"'
    while pos < len(line):
        m = TOKEN_RE.match(line, pos)
        if not m or m.end() == pos:
            raise ParseError(f"Unerwartetes Zeichen bei Position {pos + 1}: '{line[pos:].strip()}'")
        pos = m.end()
        if m.group("str") is not None:
            s = m.group("str")
            tokens.append(Token("str", s[1:-1], s))
        elif m.group("var") is not None:      # der Wert wird erst beim Ausführen eingesetzt
            tokens.append(Token("str", m.group("var"), m.group("var")))
        elif m.group("num") is not None:
            tokens.append(Token("num", float(m.group("num")), m.group("num")))
        elif m.group("opt") is not None:
            tokens.append(Token("opt", m.group("opt")[1:].lower(), m.group("opt")))
        elif m.group("op") is not None:
            tokens.append(Token("op", m.group("op"), m.group("op")))
        else:
            w = m.group("word")
            kw = resolve_keyword(w)
            if kw is None:
                raise ParseError(f"Unbekanntes Schlüsselwort: '{w}'")
            tokens.append(Token("kw", kw, w))
    return tokens


# ---------------------------------------------------------------- AST

@dataclass
class Command:
    action: str                                   # select, at, clear, store, go, ...
    fixtures: Optional[list[int]] = None          # Auswahl (None = unverändert)
    attribute: Optional[str] = None
    value: Optional[float] = None
    sequence: Optional[Union[int, str]] = None    # Nummer oder Name, bei Namen auch mit *
    cue: Optional[Union[float, str]] = None
    group: Optional[Union[int, str]] = None
    preset: Optional[tuple[int, int]] = None
    executor: Optional[tuple[Optional[int], int]] = None   # (Seite oder None = aktuelle, Nummer)
    params: dict = field(default_factory=dict)


class _Stream:
    def __init__(self, tokens: list[Token]):
        self.t = tokens
        self.i = 0

    def peek(self) -> Optional[Token]:
        return self.t[self.i] if self.i < len(self.t) else None

    def next(self) -> Token:
        tok = self.peek()
        if tok is None:
            raise ParseError("Befehl unvollständig")
        self.i += 1
        return tok

    def is_kw(self, *names: str) -> bool:
        tok = self.peek()
        return tok is not None and tok.kind == "kw" and tok.value in names

    def accept_kw(self, *names: str) -> Optional[str]:
        if self.is_kw(*names):
            return self.next().value  # type: ignore[return-value]
        return None

    def expect_kw(self, name: str) -> None:
        if not self.accept_kw(name):
            tok = self.peek()
            raise ParseError(f"'{name}' erwartet, gefunden: {tok.text if tok else 'Ende'}")

    def number(self) -> float:
        tok = self.next()
        if tok.kind != "num":
            raise ParseError(f"Zahl erwartet, gefunden: '{tok.text}'")
        return tok.value  # type: ignore[return-value]

    def string(self) -> str:
        tok = self.next()
        if tok.kind not in ("str", "num"):
            raise ParseError(f'Name in Anführungszeichen erwartet, gefunden: \'{tok.text}\'')
        return str(tok.value) if tok.kind == "str" else tok.text

    def done(self) -> bool:
        return self.i >= len(self.t)


def _int(v: float, what: str) -> int:
    if v != int(v):
        raise ParseError(f"{what} muss eine ganze Zahl sein")
    return int(v)


def _parse_id_list(s: _Stream) -> list[int]:
    """1 Thru 4 + 7 - 3  ->  sortierte Liste ohne Duplikate (Reihenfolge wie eingegeben)."""
    result: list[int] = []

    def range_() -> list[int]:
        a = _int(s.number(), "Fixture-ID")
        if s.accept_kw("Thru"):
            b = _int(s.number(), "Fixture-ID")
            step = 1 if b >= a else -1
            return list(range(a, b + step, step))
        return [a]

    result.extend(range_())
    while s.peek() is not None and s.peek().kind == "op":
        op = s.next().value
        ids = range_()
        if op == "+":
            result.extend(i for i in ids if i not in result)
        else:
            result = [i for i in result if i not in ids]
    return result


def _parse_value(s: _Stream) -> float:
    if s.accept_kw("Full"):
        return 100.0
    if s.accept_kw("Zero"):
        return 0.0
    v = s.number()
    if not 0 <= v <= 100:
        raise ParseError("Wert muss zwischen 0 und 100 liegen")
    return v


def _parse_address(s: _Stream) -> tuple[int, int]:
    """1.17 -> (Universe 1, Adresse 17); 17 -> (1, 17)."""
    tok = s.next()
    if tok.kind != "num":
        raise ParseError("Adresse erwartet (z. B. 1.17)")
    if "." in tok.text:
        u, a = tok.text.split(".", 1)
        uni, addr = int(u), int(a)
    else:
        uni, addr = 1, int(tok.text)
    if not (1 <= addr <= 512) or uni < 1:
        raise ParseError("Adresse ungültig (Universe ≥ 1, Adresse 1–512)")
    return uni, addr


PRESET_TYPES = {1: "Dimmer", 2: "Position", 3: "Gobo", 4: "Color", 5: "Beam",
                6: "Focus", 7: "Control", 8: "Shapers", 9: "Video",
                # All-Pools aus grandMA3, mit Werten aller Art. Nur für Rezepte, die sie benutzen.
                21: "All 1", 22: "All 2", 23: "All 3", 24: "All 4", 25: "All 5"}


def _parse_preset_ref(s: _Stream) -> tuple[int, int]:
    """4.1 -> (Typ 4 = Color, Nummer 1)."""
    tok = s.next()
    if tok.kind != "num" or "." not in tok.text:
        raise ParseError("Preset als Typ.Nummer angeben, z. B. Preset 4.1")
    t, n = tok.text.split(".", 1)
    if int(t) not in PRESET_TYPES or int(n) < 1:
        raise ParseError(f"Preset-Typ 1–9 und Nummer ≥ 1, nicht {tok.text}")
    return int(t), int(n)


def _store_label(s: _Stream, cmd: Command) -> Command:
    if s.accept_kw("Label"):
        cmd.params["label"] = s.string()
    return cmd


def _parse_executor_ref(s: _Stream) -> tuple[Optional[int], int]:
    """201 -> (None, 201); 2.201 -> (Seite 2, 201)."""
    tok = s.next()
    if tok.kind != "num":
        raise ParseError("Executor-Nummer erwartet, z. B. Executor 201 oder 2.201")
    if "." in tok.text:
        page, num = tok.text.split(".", 1)
        return int(page), int(num)
    return None, int(tok.text)


def _object_ref(s: _Stream, what: str) -> Union[int, str]:
    """Nummer oder Name in Anführungszeichen."""
    tok = s.peek()
    if tok is not None and tok.kind == "str":
        return s.next().value  # type: ignore[return-value]
    return _int(s.number(), what)


_STORE_OPTIONS = ("merge", "overwrite", "noconfirmation")


def _options(s: _Stream, *allowed: str) -> set[str]:
    """Optionen wie /Overwrite am Ende eines Befehls."""
    found = set()
    while s.peek() is not None and s.peek().kind == "opt":
        opt = s.next()
        name = next((a for a in allowed if a.startswith(str(opt.value))), None)     # auch abgekürzt, z. B. /m
        if name is None:
            raise ParseError(f"Unbekannte Option: {opt.text}")
        found.add(name)
    return found


def speed_scale(text: str) -> Optional[float]:
    """Tempo-Faktor einer Sequenz, wie grandMA3 ihn nennt: One, Mul2, Div4 … None, wenn es keiner ist."""
    m = re.fullmatch(r"one|(mul|div)([1-9]\d{0,2})", text.strip(), re.I)
    if m is None:
        return None
    return 1.0 if not m[1] else float(m[2]) if m[1].lower() == "mul" else 1.0 / int(m[2])


def _parse_set(s: _Stream) -> Command:
    if s.accept_kw("MAtricks"):
        ref = _object_ref(s, "Nummer der Verteilung")
        s.accept_kw("Property")
        name = s.string()
        if name.lower() not in PROPERTIES:
            raise ParseError(f"Die Eigenschaft '{name}' einer Verteilung kennt KellerLicht nicht")
        return Command(action="set_matricks", params={"number": ref, "property": name, "value": s.string()})
    s.expect_kw("Sequence")
    ref = _object_ref(s, "Sequenz-Nummer")
    if s.accept_kw("Property") and s.peek() is not None and s.peek().kind == "str":      # Name in Anführungszeichen
        name = s.string()
        what = next((k for k in ("SpeedMaster", "SpeedScale", "Priority") if k.lower() == name.lower()), None)
        if what is None:
            raise ParseError(f"Die Eigenschaft '{name}' einer Sequenz lässt sich nicht setzen")
    else:
        what = s.accept_kw("SpeedMaster", "SpeedScale", "Priority")
        if what is None:
            s.expect_kw("Priority")
    if what == "SpeedMaster":
        return Command(action="sequence_speed", sequence=ref, params={"master": _object_ref(s, "Speed-Master-Nummer")})
    if what == "SpeedScale":
        if s.peek() is not None and s.peek().kind == "str":
            text = s.string()
            scale = text if text.startswith("$") else speed_scale(text)
        else:
            scale = s.number()
        if scale is None or not isinstance(scale, str) and not 0 < scale <= 256:
            raise ParseError("SpeedScale ist ein Faktor über 0, z. B. 2 oder 0.5")
        return Command(action="sequence_speed", sequence=ref, params={"scale": scale})
    name = s.string()
    found = next((p for p in PRIORITIES if p.lower() == name.lower()), None)
    if found is None:
        raise ParseError(f"Priorität '{name}' gibt es nicht, möglich sind: {', '.join(PRIORITIES)}")
    return Command(action="set_priority", sequence=ref, params={"priority": found})


def _seq_cue(s: _Stream, names: bool = False) -> tuple:
    """Sequence n Cue m in beliebiger Reihenfolge, mit `names` auch über den Namen."""
    seq = cue = None
    while True:
        if seq is None and s.accept_kw("Sequence"):
            seq = _object_ref(s, "Sequenz-Nummer") if names else _int(s.number(), "Sequenz-Nummer")
        elif cue is None and s.accept_kw("Cue"):
            tok = s.peek()
            cue = s.next().value if names and tok is not None and tok.kind == "str" else s.number()
        else:
            return seq, cue


def parse(line: str) -> Command:
    s = _Stream(tokenize(line))
    if s.done():
        raise ParseError("Leerer Befehl")
    cmd = _parse(s)
    if not s.done():
        raise ParseError(f"Unerwartet: '{s.peek().text}'")
    return cmd


def _parse(s: _Stream) -> Command:
    tok = s.peek()
    if tok.kind == "num":
        # Wie bei MA: "1 Thru 4" ohne Schlüsselwort = Fixture-Auswahl
        return _parse_selection(s, _parse_id_list(s))
    if tok.kind != "kw":
        raise ParseError(f"Befehl erwartet, gefunden: '{tok.text}'")

    kw = tok.value
    if kw == "Fixture":
        s.next()
        return _parse_selection(s, _parse_id_list(s))
    if kw in ("At", "Attribute"):
        return _parse_selection(s, None)
    if kw in ("Clear", "ClearAll"):
        s.next()
        return Command(action=kw.lower())
    if kw == "Group":
        s.next()
        cmd = _parse_selection(s, None, allow_bare=True)
        return cmd
    if kw == "Preset":
        s.next()
        return Command(action="preset", preset=_parse_preset_ref(s))
    if kw == "Sequence" and s.i + 2 < len(s.t) and s.t[s.i + 2].kind == "kw" and s.t[s.i + 2].value == "At":
        s.next()
        seq = _int(s.number(), "Sequenz-Nummer")
        s.expect_kw("At")
        return Command(action="master", sequence=seq, value=_parse_value(s))
    if kw == "FaderMaster":
        s.next()
        s.expect_kw("Group")
        group = _int(s.number(), "Gruppen-Nummer")
        s.expect_kw("At")
        return Command(action="group_master", group=group, value=_parse_value(s))
    if kw == "Store":
        s.next()
        if s.accept_kw("Macro"):
            cmd = Command(action="store_macro", params={"number": _int(s.number(), "Makro-Nummer")})
            tok = s.peek()
            if tok is not None and tok.kind == "str":
                cmd.params["text"] = s.next().value
            return _store_label(s, cmd)
        if s.accept_kw("Group"):
            cmd = _store_label(s, Command(action="store_group", group=_object_ref(s, "Gruppen-Nummer")))
            cmd.params["overwrite"] = "overwrite" in _options(s, "overwrite", "noconfirmation")
            return cmd
        if s.accept_kw("Preset"):
            return _store_label(s, Command(action="store_preset", preset=_parse_preset_ref(s)))
        if s.accept_kw("MAtricks"):
            options = _options(s, *_STORE_OPTIONS)             # sie dürfen auch vor der Nummer stehen
            cmd = _store_label(s, Command(action="store_matricks", params={"number": _object_ref(s, "Nummer der Verteilung")}))
            cmd.params["merge"] = "merge" in options | _options(s, *_STORE_OPTIONS)
            return cmd
        seq, cue = _seq_cue(s)
        if cue is None:
            raise ParseError("Store braucht eine Cue-Nummer: Store Cue 1")
        cmd = Command(action="store", sequence=seq, cue=cue)
        if s.accept_kw("Fade"):
            cmd.params["fade"] = s.number()
        if s.accept_kw("Label"):
            cmd.params["label"] = s.string()
        return cmd
    if kw == "Macro":
        s.next()
        return Command(action="macro", params={"number": _object_ref(s, "Makro-Nummer")})
    if kw == "SetGlobalVariable":
        s.next()
        return Command(action="set_variable", params={"name": s.string(), "label": s.string()})
    if kw == "Copy":
        s.next()
        if s.accept_kw("MAtricks"):
            cmd = Command(action="copy_matricks", params={"number": _object_ref(s, "Nummer der Verteilung")})
            s.expect_kw("At")
            s.accept_kw("MAtricks")
            cmd.params["target"] = _object_ref(s, "Nummer der Verteilung")
            cmd.params["merge"] = "merge" in _options(s, *_STORE_OPTIONS)
            return cmd
        s.expect_kw("Preset")
        cmd = Command(action="copy_preset", preset=_parse_preset_ref(s))
        s.expect_kw("At")
        s.accept_kw("Preset")
        cmd.params["target"] = _parse_preset_ref(s)
        cmd.params["merge"] = "merge" in _options(s, *_STORE_OPTIONS)
        return cmd
    if kw == "SelectFixtures":
        s.next()
        s.expect_kw("Group")
        return Command(action="add_group", group=_object_ref(s, "Gruppen-Nummer"))
    if kw == "Label":
        s.next()
        if s.accept_kw("SpeedMaster"):
            return Command(action="label_speed", params={"master": _object_ref(s, "Speed-Master-Nummer"), "label": s.string()})
        s.expect_kw("Sequence")
        return Command(action="label_sequence", sequence=_object_ref(s, "Sequenz-Nummer"),
                       params={"label": s.string()})
    if kw == "Set":
        s.next()
        return _parse_set(s)
    if kw == "SpeedMaster":
        s.next()
        ref = _object_ref(s, "Speed-Master-Nummer")
        if s.accept_kw("Tap"):
            return Command(action="speed_tap", params={"master": ref})
        s.expect_kw("At")
        return Command(action="speed", params={"master": ref}, value=s.number())
    if kw in ("Toggle", "Top"):
        s.next()
        if s.accept_kw("Sequence"):
            return Command(action=kw.lower(), sequence=_int(s.number(), "Sequenz-Nummer"))
        s.expect_kw("Executor")
        return Command(action=kw.lower(), executor=_parse_executor_ref(s))
    if kw in ("Go", "GoBack", "Off"):
        s.next()
        if s.accept_kw("Executor"):
            return Command(action=kw.lower(), executor=_parse_executor_ref(s))
        if kw == "Go" and s.accept_kw("Macro"):
            return Command(action="macro", params={"number": _object_ref(s, "Makro-Nummer")})
        seq, cue = _seq_cue(s, names=True)
        cmd = Command(action=kw.lower(), sequence=seq, cue=cue)
        if kw == "Off" and seq is not None:
            while s.peek() is not None and s.peek().kind == "op":
                op = s.next().value
                s.accept_kw("Sequence")
                cmd.params.setdefault("more", []).append((op, _object_ref(s, "Sequenz-Nummer")))
        return cmd
    if kw == "Executor":
        s.next()
        ref = _parse_executor_ref(s)
        s.expect_kw("At")
        return Command(action="master", executor=ref, value=_parse_value(s))
    if kw == "Assign":
        s.next()
        s.expect_kw("Sequence")
        seq = _int(s.number(), "Sequenz-Nummer")
        if not (s.accept_kw("Executor") or s.accept_kw("At")):
            raise ParseError("Assign Sequence n Executor 201")
        s.accept_kw("Executor")   # auch "At Executor 201"
        return Command(action="assign", sequence=seq, executor=_parse_executor_ref(s))
    if kw == "Page":
        s.next()
        tok = s.next()
        if tok.kind == "op":
            return Command(action="page", params={"delta": 1 if tok.value == "+" else -1})
        if tok.kind != "num":
            raise ParseError("Page n, Page + oder Page -")
        return Command(action="page", params={"page": _int(tok.value, "Seite")})
    if kw == "Goto":
        s.next()
        seq, cue = _seq_cue(s, names=True)
        if cue is None:
            raise ParseError("Goto braucht eine Cue-Nummer: Goto Cue 3")
        return Command(action="goto", sequence=seq, cue=cue)
    if kw == "Delete":
        s.next()
        if s.accept_kw("Executor"):
            return Command(action="unassign", executor=_parse_executor_ref(s))
        if s.accept_kw("Macro"):
            return Command(action="delete_macro", params={"number": _int(s.number(), "Makro-Nummer")})
        if s.accept_kw("Group"):
            return Command(action="delete_group", group=_int(s.number(), "Gruppen-Nummer"))
        if s.accept_kw("Preset"):
            return Command(action="delete_preset", preset=_parse_preset_ref(s))
        seq, cue = _seq_cue(s)
        if seq is None and cue is None:
            raise ParseError("Delete Cue n oder Delete Sequence n")
        return Command(action="delete", sequence=seq, cue=cue)
    if kw == "Patch":
        s.next()
        s.expect_kw("Fixture")
        fids = _parse_id_list(s)
        s.expect_kw("Type")
        ftype = s.string()
        s.expect_kw("Address")
        uni, addr = _parse_address(s)
        return Command(action="patch", fixtures=fids,
                       params={"type": ftype, "universe": uni, "address": addr})
    if kw == "Unpatch":
        s.next()
        s.expect_kw("Fixture")
        return Command(action="unpatch", fixtures=_parse_id_list(s))
    if kw.startswith("MAtricks"):
        s.next()
        op = {"MAtricksBlock": "block", "MAtricksGroup": "group", "MAtricksWings": "wings",
              "MAtricksShuffle": "shuffle", "MAtricksReset": "reset", "MAtricks": "recall"}[kw]
        params: dict = {"op": op}
        if op == "recall":
            params["value"] = _object_ref(s, "Nummer der Verteilung")
        elif op in ("block", "group", "wings"):
            params["value"] = _int(s.number(), "Zahl")
        return Command(action="matricks", params=params)
    if kw in ("SaveShow", "LoadShow", "NewShow"):
        s.next()
        name = "" if kw == "SaveShow" and s.done() else s.string()   # SaveShow allein: unter dem bisherigen Namen
        return Command(action=kw[:-4].lower() + "_show", params={"name": name})
    if kw == "Phase":
        s.next()
        a = s.number()
        s.expect_kw("Thru")
        return Command(action="matricks", params={"op": "phase", "value": (a, s.number())})
    if kw == "Phaser":
        s.next()
        if s.accept_kw("Off"):
            return Command(action="phaser_off")
        form = s.accept_kw("Sinus", "Ramp", "Square") or "Sinus"
        params: dict = {"form": form.lower(), "attribute": "Dimmer", "speed": 60.0,
                        "low": 0.0, "high": 100.0}
        while not s.done():
            k = s.accept_kw("Attribute", "Speed", "Low", "High", "Width", "Phase", "Trans", "Steps")
            if k is None:
                raise ParseError(f"Unerwartet: '{s.peek().text}'")
            if k == "Attribute":
                params["attribute"] = s.string()
            elif k == "Steps":
                steps = []
                while s.peek() is not None and s.peek().kind == "num":
                    steps.append(min(100.0, s.number()))
                if len(steps) < 2:
                    raise ParseError("Steps braucht mindestens zwei Werte, z. B. Steps 100 0")
                params["steps"] = steps
            elif k == "Phase":
                a = s.number()
                if s.accept_kw("Thru"):
                    params["phase_range"] = (a, s.number())
                else:
                    params["phase"] = a
            else:
                params[k.lower()] = s.number()
        return Command(action="phaser", params=params)
    raise ParseError(f"'{kw}' kann nicht am Anfang stehen")


def _parse_selection(s: _Stream, ids: Optional[list[int]], allow_bare: bool = False) -> Command:
    cmd = Command(action="select", fixtures=ids)
    if allow_bare:   # nach "Group": Nummer der Gruppe
        cmd.group = _int(s.number(), "Gruppen-Nummer")
    if s.accept_kw("Attribute"):
        cmd.attribute = s.string()
    if s.accept_kw("At"):
        if s.accept_kw("Preset"):
            if cmd.attribute is not None:
                raise ParseError("Attribute und Preset gehen nicht zusammen")
            cmd.action = "preset"
            cmd.preset = _parse_preset_ref(s)
        else:
            cmd.action = "at"
            cmd.value = _parse_value(s)
    elif cmd.attribute is not None:
        raise ParseError("Nach Attribute wird 'At <Wert>' erwartet")
    if ids is None and cmd.group is None and cmd.action == "select":
        raise ParseError("'At' erwartet")
    return cmd
