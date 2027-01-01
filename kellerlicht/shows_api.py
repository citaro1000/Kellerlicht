"""HTTP-Schnittstelle und Befehle für Showfiles (SaveShow, LoadShow, NewShow, Austausch im Netz)."""
from __future__ import annotations

import asyncio
import functools
import logging
import shutil
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote, urlsplit

from aiohttp import web

from .engine import Show
from .peers import Peers
from .shows import MAX_BYTES, SUFFIX, PreparedLoad, ShowError, ShowStore, clean_name, fingerprint, used_gdtf_files

if TYPE_CHECKING:
    from .parser import Command
    from .server import App

log = logging.getLogger("kellerlicht")


def _handler(func):
    """Fehler als JSON melden und Anfragen fremder Webseiten ablehnen."""
    @functools.wraps(func)
    async def wrapped(self, request: web.Request) -> web.StreamResponse:
        origin = request.headers.get("Origin")
        if origin and not request.get("remote") and urlsplit(origin).netloc != request.host:
            return web.json_response({"ok": False, "msg": "Anfrage von fremder Seite abgelehnt"}, status=403)
        try:
            res = await func(self, request)
        except ShowError as e:
            return web.json_response({"ok": False, "msg": str(e)}, status=400)
        except (KeyError, TypeError, AttributeError, ValueError):
            return web.json_response({"ok": False, "msg": "Ungültige Anfrage"}, status=400)
        except OSError as e:
            log.exception("Showfile")
            return web.json_response({"ok": False, "msg": f"Datei-Fehler: {e}"}, status=500)
        return res if isinstance(res, web.StreamResponse) else web.json_response({"ok": True, **(res or {})})
    return wrapped


class ShowsApi:
    def __init__(self, app: "App", base: Path, port: int):
        self.app = app
        self.store = ShowStore(base / app.cfg["shows"])
        self.peers = Peers(app.cfg["network"], port, base / "peers.json")
        self.lock = asyncio.Lock()                  # immer nur ein Vorgang an den Dateien

    def message(self) -> dict:
        return {"type": "show", "name": self.app.show.name}

    # ------------------------------------------------------------ Vorgänge
    # Dateiarbeit läuft in einem Thread, damit die DMX-Ausgabe nicht stockt.
    async def save(self, name: str = "") -> str:
        show = self.app.show
        name = clean_name(name or show.name)
        async with self.lock:
            await asyncio.to_thread(self.store.save, name, show.to_json(), used_gdtf_files(show))
        show.name = name
        show.save()
        await self.app.broadcast(self.message())
        return f"Show „{name}“ gespeichert"

    def _changed(self) -> bool:
        """Hat die laufende Show Änderungen, die in keiner gespeicherten Show stehen?"""
        show = self.app.show
        now = fingerprint(show.to_json())
        if not show.name:
            return now != fingerprint(Show(show.library).to_json())
        path = self.store.path(show.name)
        return not path.is_file() or self.store._hash(path) != now

    async def _activate(self, new: Show) -> None:
        old = self.app.show
        new.show_file = old.show_file
        new.listeners = old.listeners
        self.app.replace_show(new)
        new.save()
        await self.app.broadcast({"type": "ui", "ui": new.ui_data()})
        await self.app.broadcast({"type": "state", "state": new.state()})
        await self.app.broadcast(self.message())

    async def _backup_running(self) -> str:
        if not self._changed():
            return ""
        show = self.app.show
        await asyncio.to_thread(self.store.backup, show.name, show.to_json(), used_gdtf_files(show))
        return ". Der vorherige Stand liegt in den Sicherungen"

    async def load(self, name: str, backup: bool = False) -> str:
        async with self.lock:
            path = self.store.existing(name, backup)
            prepared = await asyncio.to_thread(PreparedLoad, path, self.app.library)
            note = await self._backup_running()
            await self._activate(prepared.install())
        return f"Show „{prepared.name}“ geladen{note}" + "".join(f". Hinweis: {w}" for w in prepared.warnings[:5])

    async def new(self, name: str) -> str:
        name = clean_name(name)
        async with self.lock:
            if self.store.path(name).is_file():
                raise ShowError(f"Show „{name}“ gibt es schon, bitte einen neuen Namen eintragen")
            note = await self._backup_running()
            show = Show(self.app.library)
            show.name = name
            await asyncio.to_thread(self.store.save, name, show.to_json(), [])
            await self._activate(show)
        return f"Neue Show „{name}“{note}"

    async def command(self, cmd: "Command") -> str:
        name = cmd.params.get("name", "")
        if cmd.action == "save_show":
            return await self.save(name)
        return await (self.load(name) if cmd.action == "load_show" else self.new(name))

    async def _export(self, name: str) -> Path:
        """Temporäre Kopie zum Verschicken. Die laufende Show geht mit dem aktuellen Stand raus."""
        show = self.app.show
        tmp = self.store.temp()
        try:
            async with self.lock:
                if show.name and clean_name(name).lower() == show.name.lower():
                    await asyncio.to_thread(self.store.write, tmp, show.name, show.to_json(), used_gdtf_files(show))
                else:
                    await asyncio.to_thread(shutil.copyfile, self.store.existing(name), tmp)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return tmp

    async def _log(self, cmd: str, msg: str) -> dict:
        entry = {"cmd": cmd, "ok": True, "msg": msg}
        self.app.history.append(entry)
        await self.app.broadcast({"type": "result", **entry})
        return {"msg": msg}

    # ------------------------------------------------------------ HTTP
    @_handler
    async def get_shows(self, request):
        shows = await asyncio.to_thread(self.store.list)
        backups = await asyncio.to_thread(self.store.list, True)
        show = self.app.show
        changed = self._changed()
        for s in shows:
            s["current"] = bool(show.name) and s["name"].lower() == show.name.lower()
            if s["current"] and changed:            # verschickt wird der aktuelle Stand, also auch den melden
                s.update(hash=fingerprint(show.to_json()), fixtures=len(show.patch), sequences=len(show.sequences))
        return {"host": self.peers.name, "current": {"name": show.name, "changed": changed},
                "shows": shows, "backups": backups}

    @_handler
    async def post_save(self, request):
        return await self._log("SaveShow", await self.save((await request.json()).get("name", "")))

    @_handler
    async def post_load(self, request):
        b = await request.json()
        return await self._log("LoadShow", await self.load(b["name"], bool(b.get("backup"))))

    @_handler
    async def post_new(self, request):
        return await self._log("NewShow", await self.new((await request.json())["name"]))

    @_handler
    async def delete_show(self, request):
        name = request.query["name"]
        async with self.lock:
            await asyncio.to_thread(self.store.delete, name)
        return await self._log("DeleteShow", f"Show „{name}“ gelöscht, eine Kopie liegt in den Sicherungen")

    @_handler
    async def get_file(self, request):
        name = clean_name(request.query["name"])
        tmp = await self._export(name)
        try:
            res = web.StreamResponse(headers={
                "Content-Type": "application/zip", "Content-Length": str(tmp.stat().st_size),
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name + SUFFIX)}"})
            await res.prepare(request)
            with tmp.open("rb") as f:
                while chunk := f.read(1 << 18):
                    await res.write(chunk)
            await res.write_eof()
            return res
        finally:
            tmp.unlink(missing_ok=True)

    @_handler
    async def post_import(self, request):
        part = await (await request.multipart()).next()
        if part is None or not getattr(part, "filename", None):
            raise ShowError("Bitte eine Showdatei senden")
        tmp = self.store.temp()
        try:
            size = 0
            with tmp.open("wb") as f:
                while chunk := await part.read_chunk(1 << 18):
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise ShowError("Showdatei ist zu groß")
                    f.write(chunk)
            async with self.lock:
                name = await asyncio.to_thread(self.store.import_file, tmp, part.filename, self.app.library)
        finally:
            tmp.unlink(missing_ok=True)
        await self.app.broadcast({"type": "shows_changed"})
        return {"name": name, **await self._log("Show-Import", f"Show „{name}“ empfangen, sie ist noch nicht geladen")}

    # ------------------------------------------------------------ Andere Rechner
    @_handler
    async def get_peers(self, request):
        found = await self.peers.discover()
        known = {p["address"] for p in found}
        manual = self.peers.manual()
        for p in found:
            p["manual"] = p["address"] in manual
        return {"peers": found + [{"name": a, "address": a, "manual": True} for a in manual if a not in known]}

    @_handler
    async def post_peer(self, request):
        return {"address": self.peers.add((await request.json())["address"])}

    @_handler
    async def delete_peer(self, request):
        self.peers.remove(request.query["address"])

    @_handler
    async def get_peer_shows(self, request):
        return await self.peers.shows(request.query["address"])

    @_handler
    async def post_fetch(self, request):
        b = await request.json()
        tmp = self.store.temp()
        try:
            await self.peers.download(b["address"], b["name"], tmp)
            async with self.lock:
                name = await asyncio.to_thread(self.store.import_file, tmp, b["name"], self.app.library)
        finally:
            tmp.unlink(missing_ok=True)
        return {"name": name, **await self._log("Show holen", f"Show „{name}“ von {b['address']} geholt")}

    @_handler
    async def post_send(self, request):
        b = await request.json()
        tmp = await self._export(b["name"])
        try:
            await self.peers.upload(b["address"], b["name"], tmp)
        finally:
            tmp.unlink(missing_ok=True)
        return await self._log("Show senden", f"Show „{b['name']}“ an {b['address']} gesendet")

    def register(self, app: web.Application) -> None:
        r = app.router
        r.add_get("/api/shows", self.get_shows)
        r.add_delete("/api/shows", self.delete_show)
        r.add_post("/api/shows/save", self.post_save)
        r.add_post("/api/shows/load", self.post_load)
        r.add_post("/api/shows/new", self.post_new)
        r.add_get("/api/shows/file", self.get_file)
        r.add_post("/api/shows/import", self.post_import)
        r.add_get("/api/peers", self.get_peers)
        r.add_post("/api/peers", self.post_peer)
        r.add_delete("/api/peers", self.delete_peer)
        r.add_get("/api/peers/shows", self.get_peer_shows)
        r.add_post("/api/peers/fetch", self.post_fetch)
        r.add_post("/api/peers/send", self.post_send)

        async def start(_app):
            await self.peers.start()

        async def stop(_app):
            self.peers.stop()

        app.on_startup.append(start)
        app.on_cleanup.append(stop)
