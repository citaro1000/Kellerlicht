"""Import von MVR-Dateien (My Virtual Rig, DIN SPEC 15801).

grandMA3 exportiert den Patch als MVR. Die Datei ist ein ZIP mit
GeneralSceneDescription.xml und den benutzten GDTF-Dateien. Wir übernehmen
Fixture-ID, GDTF-Typ, Modus, DMX-Adresse und ob Pan oder Tilt umgekehrt ausgegeben werden.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from ..engine import Patched, Show
from ..fixtures import safe_filename


@dataclass
class MvrResult:
    patched: list[int] = field(default_factory=list)
    types: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    unaddressed: int = 0

    def summary(self) -> str:
        msg = f"{len(self.patched)} Fixtures gepatcht, {len(self.types)} Typen geladen"
        if self.unaddressed:
            msg += f", {self.unaddressed} davon ohne Adresse"
        if self.warnings:
            msg += f", {len(self.warnings)} Warnungen"
        return msg


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _text(el: ET.Element, name: str) -> str | None:
    for child in el:
        if _local(child.tag) == name:
            return (child.text or "").strip()
    return None


def parse_address(raw: str) -> tuple[int, int]:
    """'45' (absolut) oder '2.17' (Universe.Adresse) -> (universe, adresse)."""
    raw = raw.strip()
    if "." in raw:
        u, a = raw.split(".", 1)
        return int(u), int(a)
    absolute = int(raw)
    return (absolute - 1) // 512 + 1, (absolute - 1) % 512 + 1


def _iter_fixtures(el: ET.Element):
    for child in el:
        if _local(child.tag) == "Fixture":
            yield child
        # Fixtures können in Layern, Gruppen, Traversen und in anderen Fixtures stecken
        yield from _iter_fixtures(child)


def import_mvr(show: Show, path: str | Path, replace: bool = True) -> MvrResult:
    res = MvrResult()
    lib = show.library
    with zipfile.ZipFile(path) as z:
        names = {n.lower(): n for n in z.namelist()}
        if "generalscenedescription.xml" not in names:
            raise ValueError("Keine GeneralSceneDescription.xml in der MVR-Datei")
        root = ET.fromstring(z.read(names["generalscenedescription.xml"]))

        # GDTF-Dateien in die Bibliothek übernehmen
        for lname, real in names.items():
            if not lname.endswith(".gdtf"):
                continue
            dest = lib.folder / safe_filename(real)
            dest.write_bytes(z.read(real))
            t = lib.add_file(dest)
            if t:
                res.types.append(t.name)
            else:
                res.warnings.append(f"GDTF {real}: {lib.errors.get(dest.name)}")

    if replace:
        show.patch.clear()
        show.programmer.clear()
        show.selection = []

    used = set(show.patch)
    pending: list[tuple[str, str, int, int, str]] = []
    for fx in _iter_fixtures(root):
        name = fx.get("name", "")
        spec = _text(fx, "GDTFSpec")
        if not spec:
            res.warnings.append(f"'{name}': ohne GDTF übersprungen")
            continue
        fname = spec if spec.lower().endswith(".gdtf") else spec + ".gdtf"
        ftype = lib.by_file.get(safe_filename(fname).lower())
        if ftype is None:
            res.warnings.append(f"'{name}': Typ '{fname}' fehlt oder hat keine DMX-Kanäle")
            continue
        mode = ftype.mode(_text(fx, "GDTFMode"))
        addrs = next((c for c in fx if _local(c.tag) == "Addresses"), None)
        addr_el = next((a for a in (addrs if addrs is not None else [])
                        if _local(a.tag) == "Address" and a.get("break", "0") == "0"), None)
        if addr_el is None or not (addr_el.text or "").strip():
            uni, addr = 0, 0          # wie MA: Fixture existiert, gibt aber nichts aus
            res.unaddressed += 1
        else:
            uni, addr = parse_address(addr_el.text)
        invert = " ".join(a for a in ("Pan", "Tilt") if (_text(fx, f"DMXInvert{a}") or "").lower() in ("true", "1"))
        fid_raw = _text(fx, "FixtureIDNumeric") or _text(fx, "FixtureID") or ""
        try:
            fid = int(float(fid_raw))
        except ValueError:
            fid = 0
        if fid <= 0 or fid in used:
            if fid in used:
                res.warnings.append(f"'{name}': Fixture-ID {fid} doppelt, neue ID vergeben")
            pending.append((ftype.name, mode.name, uni, addr, invert))
            continue
        used.add(fid)
        show.patch[fid] = Patched(fid, ftype.name, mode.name, uni, addr, invert)
        res.patched.append(fid)

    nxt = max(used, default=0) + 1
    for tname, mname, uni, addr, invert in pending:
        show.patch[nxt] = Patched(nxt, tname, mname, uni, addr, invert)
        res.patched.append(nxt)
        nxt += 1

    show.save()
    for cb in show.listeners:
        cb()
    return res
