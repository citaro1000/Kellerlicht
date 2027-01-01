"""Testversion: den neuesten Programmcode von main sofort starten, ohne Release, EXE und Prüfung auf GitHub.

Der Code landet in einem eigenen Ordner und wird nur für diesen einen Lauf benutzt. Die installierte Version bleibt
unverändert und läuft beim nächsten normalen Start wieder. Neue Pakete oder Python-Bausteine kann eine Testversion
nicht nachladen, dafür braucht es das normale Update.
"""
from __future__ import annotations

import io
import json
import re
import shutil
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import aiohttp

CODE_ENV = "KELLERLICHT_CODE"      # liest packaging/windows/start.py
# Gleiches für Python ohne EXE: erster Parameter ist der Code-Ordner, der Rest geht an KellerLicht
RUN = ("import runpy, sys; sys.path[0] = sys.argv.pop(1); "
       "runpy.run_module('kellerlicht', run_name='__main__', alter_sys=True)")


async def latest_commit(session: aiohttp.ClientSession, web_url: str) -> str:
    """Neuester Stand von main, wie git ihn abfragt: sofort aktuell und ohne Anfragelimit."""
    async with session.get(web_url + "/info/refs", params={"service": "git-upload-pack"}) as r:
        r.raise_for_status()
        m = re.search(rb"([0-9a-f]{40}) refs/heads/main\n", await r.read())
    if not m:
        raise ValueError("main nicht gefunden")
    return m[1].decode()


async def fetch(session: aiohttp.ClientSession, web_url: str, commit: str) -> bytes:
    timeout = aiohttp.ClientTimeout(total=None, connect=20, sock_read=60)   # auch über langsames WLAN
    async with session.get(f"{web_url}/archive/{commit}.zip", timeout=timeout) as r:
        r.raise_for_status()
        return await r.read()


def version_of(commit: str) -> str:
    return "test-" + commit[:7]


def unpack(archive: bytes, commit: str, folder: Path) -> Path:
    """Legt das Paket kellerlicht aus dem Archiv in folder/<commit> ab."""
    dest = folder / commit[:12]
    shutil.rmtree(dest, ignore_errors=True)
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        for info in z.infolist():
            parts = info.filename.split("/")[1:]      # ohne den Ordner kellerlicht-<commit>
            if info.is_dir() or parts[0] != "kellerlicht" or ".." in parts or any("\\" in p or ":" in p for p in parts):
                continue
            target = dest.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(info))
    if not (dest / "kellerlicht" / "__init__.py").exists():
        raise ValueError("Archiv enthält kein KellerLicht")
    # Datum ist der Zeitpunkt der Installation: Jedes spätere Release wird wieder als Update angeboten
    (dest / "kellerlicht" / "_build.json").write_text(json.dumps({
        "version": version_of(commit), "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "test": True}), encoding="utf-8")
    return dest


def clean(folder: Path, keep: set[Path]) -> None:
    """Räumt frühere Testversionen weg."""
    for old in folder.iterdir() if folder.is_dir() else []:
        if old not in keep and re.fullmatch(r"[0-9a-f]{12}", old.name):
            shutil.rmtree(old, ignore_errors=True)
