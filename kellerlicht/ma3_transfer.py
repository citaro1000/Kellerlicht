"""Übernahme einer Show aus grandMA3: nimmt Patch (MVR) und Data Pool (XML) an und legt daraus eine Show an.

Die Dateien kommen vom KellerLicht-Plugin in grandMA3 oder aus dem Show-Fenster. Das Ergebnis wird nur
abgelegt. Das laufende Licht ändert sich erst, wenn jemand die Show lädt.
"""
from __future__ import annotations

import asyncio
import base64
import re
import tempfile
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Optional
from xml.sax.saxutils import quoteattr

from aiohttp import web

from .engine import Show
from .fixtures import Library
from .importers.ma3xml import import_ma3_xml
from .importers.mvr import import_mvr
from .peers import normalize_address
from .shows import MAX_BYTES, ShowError, ShowStore, clean_name, read_show, used_gdtf_files
from .shows_api import _handler

if TYPE_CHECKING:
    from .server import App

KINDS = ("mvr", "xml")
PLUGIN = Path(__file__).parent / "web" / "static" / "ma3" / "kellerlicht.lua"


def plugin_xml(address: str) -> str:
    """Das Lua-Plugin als eine Datei, wie grandMA3 sie importiert (Lua in Base64-Blöcken zu 1024 Byte)."""
    lua = PLUGIN.read_text(encoding="utf-8").replace("@ADDRESS@", address).encode()
    blocks = [base64.b64encode(lua[i:i + 1024]).decode() for i in range(0, len(lua), 1024)]
    return "\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>', '<GMA3 DataVersion="2.0.0.0">',
        f'    <UserPlugin Name={quoteattr("An KellerLicht senden")} Author="KellerLicht" Version="1.0.0.0">',
        '        <ComponentLua Name="KellerLicht">', f'            <FileContent Size="{len(blocks)}">',
        *(f'                <Block Base64="{b}" />' for b in blocks),
        '            </FileContent>', '        </ComponentLua>', '    </UserPlugin>', '</GMA3>', ''])


def build_show(name: str, files: dict[str, Path], base: Optional[dict], library: Library,
               store: ShowStore) -> tuple[str, list[str]]:
    """Baut aus den Exporten eine Show und speichert sie. Liefert Zusammenfassung und Hinweise.

    `base` ist der bisherige Stand gleichen Namens. Was nur KellerLicht kennt (Layouts, MIDI, Executor …),
    bleibt daraus erhalten, die Programmierung kommt neu aus grandMA3.
    """
    with tempfile.TemporaryDirectory() as tmp:
        # Eigene Bibliothek, damit der Import die laufende Show nicht berührt
        show = Show(Library(tmp) if "mvr" in files else library)
        if base:
            show.load_data(base)
        parts, warnings = [], []
        if "mvr" in files:
            mvr = import_mvr(show, files["mvr"])
            parts.append(mvr.summary())
            warnings += mvr.warnings
        if "xml" in files:
            before = dict(show.sequences)
            for pool in (show.sequences, show.groups, show.presets, show.matricks_pool):
                pool.clear()
            ma3 = import_ma3_xml(show, files["xml"], before=before)
            parts.append(ma3.summary())
            warnings += ma3.warnings
            for page in show.pages.values():
                for slot in [s for s, seq in page.items() if seq not in show.sequences]:
                    del page[slot]
        if not show.patch:
            warnings.append("Die Show hat noch keine Geräte, es fehlt der Patch als MVR-Datei")
        store.save(name, show.to_json(), used_gdtf_files(show))
    return ". ".join(parts), warnings


class Ma3Api:
    def __init__(self, app: "App"):
        self.app = app
        self.pending: dict[str, dict[str, Path]] = {}     # Show -> empfangene Dateien
        self._tmp = tempfile.TemporaryDirectory(prefix="kellerlicht-ma3-")

    def _discard(self, key: str) -> None:
        for path in self.pending.pop(key, {}).values():
            path.unlink(missing_ok=True)

    @_handler
    async def get_plugin(self, request):
        try:
            address = normalize_address(request.host)
        except ShowError:                                 # z. B. IPv6: Adresse im Plugin eintippen
            address = ""
        return web.Response(text=plugin_xml(address), content_type="application/xml",
                            headers={"Content-Disposition": 'attachment; filename="KellerLicht.xml"'})

    @_handler
    async def post_file(self, request):
        key, kind = clean_name(request.query["show"]).lower(), request.query["kind"]
        if kind not in KINDS:
            raise ShowError("Bitte eine MVR- oder XML-Datei senden")
        if request.query.get("first"):
            self._discard(key)
        for old in [k for k in self.pending if k != key]:   # abgebrochene Übertragungen
            self._discard(old)
        dest = Path(self._tmp.name) / f"{uuid.uuid4().hex}.{kind}"
        try:
            size = 0
            with dest.open("wb") as f:
                async for chunk in request.content.iter_chunked(1 << 18):
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise ShowError("Die Datei ist zu groß")
                    f.write(chunk)
            if not size:
                raise ShowError("Die Datei ist leer")
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        files = self.pending.setdefault(key, {})
        if kind in files:
            files[kind].unlink(missing_ok=True)
        files[kind] = dest

    @_handler
    async def post_finish(self, request):
        name = clean_name(request.query["show"])
        files = self.pending.pop(name.lower(), None)
        if not files:
            raise ShowError("Es wurden keine Dateien aus grandMA3 empfangen")
        shows = self.app.shows
        try:
            async with shows.lock:
                running = self.app.show
                is_running = running.name.lower() == name.lower()
                path = shows.store.path(name)
                name = running.name if is_running else path.stem      # Schreibweise der vorhandenen Show
                if is_running:
                    base = running.to_json()
                else:
                    base = (await asyncio.to_thread(read_show, path))[0] if path.is_file() else None
                try:
                    summary, warnings = await asyncio.to_thread(
                        build_show, name, files, base, self.app.library, shows.store)
                except ShowError:
                    raise
                except Exception as e:                    # fremde Dateien: jede Unstimmigkeit melden
                    raise ShowError(f"Übernahme aus grandMA3 fehlgeschlagen: {e}") from e
        finally:
            for path in files.values():
                path.unlink(missing_ok=True)
        await self.app.broadcast({"type": "shows_changed", "transferred": name})
        msg = f"Show „{name}“ aus grandMA3 übernommen, sie ist noch nicht geladen. {summary}"
        if warnings:
            msg += ". Hinweise: " + "; ".join(warnings[:8])
        # Anführungszeichen und Zeilenumbrüche würde das Plugin nicht lesen können
        msg = re.sub(r"\s+", " ", msg.replace('"', "'").replace("\\", "/"))
        return {"name": name, "warnings": warnings, **await shows._log("MA3-Übernahme", msg)}

    def register(self, app: web.Application) -> None:
        app.router.add_get("/api/ma3/plugin", self.get_plugin)
        app.router.add_post("/api/ma3/file", self.post_file)
        app.router.add_post("/api/ma3/finish", self.post_finish)
