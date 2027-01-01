"""Bearbeiten einer Sequenz im Fenster „Sequenzen“ und Erhalt der Änderungen bei neuer Übertragung aus grandMA3."""
from __future__ import annotations

import re
from typing import Optional

from aiohttp import web

from .engine import Cue, Sequence, Show, SpeedMaster
from .parser import PRIORITIES, ParseError, parse
from .ui_objects import split_commands

SCALE_MAX = 256.0         # wie in grandMA3


def detail(show: Show, number: int) -> dict:
    """Alles, was das Fenster zum Bearbeiten braucht und nicht schon im Status steht."""
    s = _sequence(show, number)
    return {
        "number": s.number, "label": s.label, "priority": s.priority,
        "speed_master": s.speed_master, "speed_scale": s.speed_scale, "color": s.color, "original": s.original,
        "executors": [f"{page}.{n}" for page, slots in sorted(show.pages.items())
                      for n, seq in sorted(slots.items()) if seq == s.number],
        # gespeichertes Tempo der Phaser und ihr Speed Master
        "tempos": sorted({(p.speed, p.speed_master or s.speed_master) for c in s.cues.values() for p in c.phasers}),
        "cues": [{"number": n, "label": c.label, "fade": c.fade, "command": c.command, "phasers": len(c.phasers),
                  "color": c.color, "original": c.original} for n, c in sorted(s.cues.items())],
    }


def edit(show: Show, number: int, body: dict) -> None:
    """Übernimmt Änderungen aus dem Fenster, entweder alle oder bei einem Fehler keine."""
    s = _sequence(show, number)
    fields = _checked(body, {"label": _label, "priority": _priority, "speed_master": _master, "speed_scale": _scale,
                             "color": _color})
    cues = []
    for key, changes in body.get("cues", {}).items():
        cue = s.cues.get(float(key))
        if cue is None:
            raise ParseError(f"Cue {key} gibt es in Sequenz {number} nicht")
        cues.append((cue, _checked(changes, {"label": _label, "fade": _fade, "command": _command, "color": _color})))
    if fields.get("speed_master"):
        show.speed(fields["speed_master"])        # anlegen, falls noch nie benutzt
    show.change(s, **fields)
    for cue, changes in cues:
        show.change(cue, **changes)
    show.save()


def _sequence(show: Show, number: int) -> Sequence:
    if number not in show.sequences:
        raise ParseError(f"Sequenz {number} gibt es nicht")
    return show.sequences[number]


def _checked(body: dict, checks: dict) -> dict:
    return {key: check(body[key]) for key, check in checks.items() if key in body}


def _label(value) -> str:
    return " ".join(str(value).replace('"', "").split())     # Befehle setzen Namen in Anführungszeichen


def _priority(value) -> str:
    if value not in PRIORITIES:
        raise ParseError(f"Priorität '{value}' gibt es nicht")
    return value


def _master(value) -> int:
    if not 0 <= int(value) <= 999:
        raise ParseError("Speed Master haben die Nummern 1 bis 999")
    return int(value)


def _scale(value) -> float:
    if not 0 < float(value) <= SCALE_MAX:
        raise ParseError(f"Der Multiplikator muss über 0 und höchstens {SCALE_MAX:g} sein")
    return float(value)


def _color(value) -> str:
    if value and not re.fullmatch(r"#[0-9a-f]{6}", str(value).lower()):
        raise ParseError(f"„{value}“ ist keine Farbe. Erwartet wird zum Beispiel #ff8800")
    return str(value).lower()


def _fade(value) -> float:
    if not 0 <= float(value) <= 3600:
        raise ParseError("Die Überblendzeit liegt zwischen 0 und 3600 Sekunden")
    return float(value)


def _command(value) -> str:
    lines = split_commands(str(value))
    for line in lines:
        try:
            parse(line)
        except ParseError as e:
            raise ParseError(f"Befehl „{line}“: {e}") from e
    return "; ".join(lines)


# ---------------------------------------------------------------- Neue Übertragung aus grandMA3
def carry_edits(show: Show, old: dict[int, Sequence], masters: dict[int, Optional[SpeedMaster]]) -> list[str]:
    """Überträgt Änderungen von Hand aus den ersetzten Sequenzen `old` auf die neuen. Liefert Hinweise.

    `masters` nennt je alter Sequenz ihren Speed Master. Dessen Nummer kann sich beim Import geändert haben.
    """
    if not show.tracks_edits:       # Bis v0.9.7 wurde nichts vermerkt. Ein Faktor kann dort von Hand gesetzt sein, also behalten
        for s in old.values():
            if s.speed_scale != 1:
                s.original.setdefault("speed_scale", 1.0)
        show.tracks_edits = True
    scripted = {n for n, _ in show.scripted_labels()}
    names = {n: s.label for n, s in show.sequences.items()}
    kept, lost = 0, []
    for s in old.values():
        if not s.changed:
            continue
        title = f"{s.number} „{s.label}“" if s.label else str(s.number)
        new = show.sequences.get(_successor(s, show, names, scripted))
        if new is None:
            lost.append(title)
            continue
        fields = {key: getattr(s, key) for key in s.original if key != "label" or new.number not in scripted}
        if fields.get("speed_master") and masters.get(s.number):
            fields["speed_master"] = masters[s.number].number
        show.change(new, **fields)
        for n, cue in s.cues.items():
            if cue.original and n in new.cues:
                show.change(new.cues[n], **{key: getattr(cue, key) for key in cue.original})
            elif cue.original:
                lost.append(f"{title} Cue {n:g}")
        kept += new.changed
    notes = []
    if kept:
        notes.append(f"In KellerLicht geänderte Werte von {kept} Sequenz{'en' if kept > 1 else ''} beibehalten")
    if lost:
        notes.append("Änderungen aus KellerLicht verloren, weil es in grandMA3 nicht mehr vorhanden ist: Sequenz "
                     + ", ".join(lost))
    return notes


def _successor(s: Sequence, show: Show, names: dict[int, str], scripted: set[int]) -> Optional[int]:
    """Nummer, die die Sequenz jetzt hat. In grandMA3 kann sie umbenannt oder verschoben worden sein."""
    name = s.original.get("label", s.label)
    if s.number in names and (s.number in scripted or names[s.number] == name):
        return s.number                           # den Namen ändert die Show selbst, oder alles ist wie vorher
    moved = [n for n, label in names.items() if name and label == name]
    if len(moved) == 1:
        return moved[0]
    renamed = s.number in names and list(show.sequences[s.number].cues) == list(s.cues)
    return s.number if renamed else None


# ---------------------------------------------------------------- HTTP
class SequenceApi:
    def __init__(self, app):
        self.app = app

    async def get(self, request: web.Request) -> web.Response:
        try:
            return web.json_response({"ok": True, **detail(self.app.show, int(request.match_info["n"]))})
        except ParseError as e:
            return web.json_response({"ok": False, "msg": str(e)}, status=404)

    async def put(self, request: web.Request) -> web.Response:
        show, number = self.app.show, int(request.match_info["n"])
        try:
            edit(show, number, await request.json())
        except (ParseError, ValueError, TypeError, AttributeError, OverflowError) as e:
            msg = str(e) if isinstance(e, ParseError) else "Dieser Wert passt hier nicht"
            return web.json_response({"ok": False, "msg": msg}, status=400)
        await self.app.broadcast({"type": "state", "state": show.state()})
        return web.json_response({"ok": True, **detail(show, number)})

    def register(self, app: web.Application) -> None:
        app.router.add_get(r"/api/sequences/{n:\d+}", self.get)
        app.router.add_put(r"/api/sequences/{n:\d+}", self.put)
