"""Updates über GitHub-Releases: prüfen, auf Knopfdruck installieren, neu starten.

Windows-EXE: neue KellerLicht.exe laden, Prüfsumme vergleichen, Probestart, beim Neustart austauschen.
Quellcode (Raspberry Pi): per git auf den Release-Tag vorspulen, Pakete nachziehen, Probestart, neu starten.
Hängt die EXE noch nicht am Release, wird darauf gewartet: GitHub hängt sie erst an, wenn alle Tests bestanden sind.
Das gilt auch für den Raspberry Pi, der die EXE nur als Zeichen dafür braucht.
Bis zum Neustart läuft die Lichtausgabe weiter. Schlägt vorher etwas fehl, bleibt die alte Version aktiv.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Awaitable, Callable, Optional

import aiohttp
from aiohttp import web

from . import testversion

log = logging.getLogger("kellerlicht")

REPO = "citaro1000/kellerlicht"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
GIT_URL = f"https://github.com/{REPO}.git"
ASSET = "KellerLicht.exe"
CHECK_EVERY = 6 * 3600
ROOT = Path(os.environ.get("KELLERLICHT_ROOT") or Path(__file__).resolve().parents[1])   # auch in einer Testversion
BUILD_INFO = Path(__file__).with_name("_build.json")   # schreibt der PyInstaller-Bauplan in die EXE
BUILD_MARK = b"\nKELLERLICHT-BUILD:"                    # Release-Version am Ende der EXE (packaging/windows/stamp.py)
WAIT_POLL, WAIT_API, WAIT_MAX = 5, 30, 15 * 60         # Sekunden. Die GitHub-API erlaubt 60 Anfragen pro Stunde
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_CONSOLE = 0x00000010


class UpdateError(Exception):
    """Fehler mit einem Text, der so in der Oberfläche stehen kann."""


class _Stop(UpdateError):
    """Warten hat keinen Sinn mehr."""


def parse_version(text: str) -> Optional[tuple[int, ...]]:
    """v0.3 → (0, 3), auch aus „v0.3-5-gabc123“ (git describe). Endnullen zählen nicht."""
    m = re.match(r"v?(\d+(?:\.\d+)*)(?=$|[-+ ])", text or "")
    if not m:
        return None
    parts = [int(x) for x in m[1].split(".")]
    while parts and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _git(*args: str, root: Path = ROOT, timeout: float = 120) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    try:
        res = subprocess.run(["git", *args], cwd=root, env=env, capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=timeout)
    except FileNotFoundError:
        raise UpdateError("git ist nicht installiert (sudo apt install git)") from None
    except subprocess.TimeoutExpired:
        raise UpdateError("git antwortet nicht") from None
    if res.returncode:
        lines = (res.stderr or res.stdout).strip().splitlines()
        raise UpdateError(f"git {args[0]}: {lines[-1] if lines else 'Fehler'}")
    return res.stdout.strip()


def git_version(root: Path = ROOT) -> dict:
    """Version (Tag oder Tag plus Abstand) und Datum des ausgecheckten Stands."""
    try:
        date = _git("log", "-1", "--format=%cI", root=root)
        try:
            version = _git("describe", "--tags", "--match", "v[0-9]*", root=root)
        except UpdateError:   # keine Tags geholt
            version = "dev-" + _git("rev-parse", "--short", "HEAD", root=root)
        return {"version": version, "date": date}
    except UpdateError:
        return {"version": "", "date": ""}


def stamped_build(exe: Path) -> Optional[dict]:
    """Version, die beim Release an die fertige EXE gehängt wurde."""
    try:
        with exe.open("rb") as f:
            f.seek(max(0, exe.stat().st_size - 1024))
            _, mark, info = f.read().rpartition(BUILD_MARK)
        return json.loads(info) if mark else None
    except (OSError, ValueError):
        return None


def current_build() -> dict:
    """Version des laufenden Programmcodes."""
    if BUILD_INFO.exists():
        build = json.loads(BUILD_INFO.read_text(encoding="utf-8"))
        if build.get("test"):
            return build
    return installed_build()


def installed_build() -> dict:
    """Version, die ohne Testversion läuft."""
    if getattr(sys, "frozen", False):
        build = stamped_build(Path(sys.executable))
        if build:
            return build
        info = Path(getattr(sys, "_MEIPASS", ROOT)) / "kellerlicht" / BUILD_INFO.name
        return json.loads(info.read_text(encoding="utf-8")) if info.exists() else {"version": "", "date": ""}
    return git_version() if (ROOT / ".git").exists() else {"version": "", "date": ""}


def is_newer(build: dict, release: dict) -> bool:
    new, cur = parse_version(release["version"]), parse_version(build.get("version", ""))
    if new is None:
        return False
    if cur is not None:
        return new > cur
    try:   # Zwischenstand ohne Versionsnummer: nach Datum
        return datetime.fromisoformat(release["date"]) > datetime.fromisoformat(build.get("date", ""))
    except ValueError:
        return True


def parse_release(data: dict) -> dict:
    asset = next((a for a in data.get("assets") or [] if a.get("name") == ASSET and a.get("state", "uploaded") == "uploaded"), None)
    return {
        "version": str(data["tag_name"]),
        "date": data.get("published_at") or "",
        "notes": data.get("body") or "",
        "url": data.get("html_url") or "",
        "asset": asset and {"url": asset["browser_download_url"], "size": asset.get("size") or 0,
                            "digest": asset.get("digest") or ""},
    }


async def _download(url: str, digest: str, size: int, dest: Path, progress: Callable[[int], Awaitable]) -> None:
    kind, _, want = digest.partition(":")
    if kind != "sha256" or not want:
        raise UpdateError("GitHub liefert keine Prüfsumme für die Datei")
    sha, done, shown = hashlib.sha256(), 0, -1
    timeout = aiohttp.ClientTimeout(total=None, connect=20, sock_read=60)
    async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session, session.get(url) as r:
        if r.status != 200:
            raise UpdateError(f"Download fehlgeschlagen (HTTP {r.status})")
        with dest.open("wb") as f:
            async for chunk in r.content.iter_chunked(1 << 16):
                f.write(chunk)
                sha.update(chunk)
                done += len(chunk)
                percent = min(100, done * 100 // size) if size else 0
                if percent != shown:
                    shown = percent
                    await progress(percent)
    if sha.hexdigest() != want.lower():
        raise UpdateError("Prüfsumme stimmt nicht, Download verworfen")


def _probe(cmd: list[str], cwd: Optional[Path] = None, check: str = "--version", **extra_env: str) -> None:
    """Startet die neue Version kurz, damit eine kaputte nie übernommen wird."""
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1", **extra_env}
    flags = CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        res = subprocess.run([*cmd, check], cwd=cwd, env=env, creationflags=flags, capture_output=True,
                             stdin=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise UpdateError(f"Die neue Version startet nicht: {e}") from None
    if res.returncode or b"KellerLicht" not in res.stdout:
        lines = res.stderr.decode("utf-8", "replace").strip().splitlines()
        raise UpdateError(f"Die neue Version startet nicht: {lines[-1] if lines else 'unbekannter Fehler'}")


def install_from_git(tag: str, root: Path = ROOT, url: str = GIT_URL) -> None:
    """Spult den Code auf den Tag vor. Eigene Änderungen werden nie überschrieben."""
    if _git("status", "--porcelain", "--untracked-files=no", root=root):
        raise UpdateError("Am Programmcode gibt es eigene Änderungen, deshalb kein automatisches Update")
    before = _git("rev-parse", "HEAD", root=root)
    _git("fetch", "--no-tags", url, f"+refs/tags/{tag}:refs/tags/{tag}", root=root)
    try:
        _git("merge", "--ff-only", f"refs/tags/{tag}", root=root)
    except UpdateError as e:
        raise UpdateError(f"Der Programmstand lässt sich nicht auf {tag} vorspulen ({e})") from None
    try:
        try:
            pip = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r",
                                  "requirements.txt"], cwd=root, capture_output=True, text=True, timeout=900)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise UpdateError(f"Pakete nicht installiert: {e}") from None
        if pip.returncode:
            lines = pip.stderr.strip().splitlines()
            raise UpdateError(f"Pakete nicht installiert: {lines[-1] if lines else 'pip-Fehler'}")
        _probe([sys.executable, "-m", "kellerlicht"], cwd=root)
    except UpdateError:
        _git("reset", "--keep", before, root=root)   # zurück zum laufenden Stand
        raise


class Updater:
    def __init__(self, broadcast: Callable[[dict], Awaitable], check: bool = True, folder: Optional[Path] = None):
        self.broadcast = broadcast
        self.auto_check = check
        self.build = current_build()
        self.installed = installed_build() if self.build.get("test") else self.build
        self.test_folder = (folder or ROOT).resolve() / "testversion"
        self.test_code: Optional[Path] = None   # Testversion, die der Neustart benutzt
        self.frozen = bool(getattr(sys, "frozen", False))
        self.api_url = os.environ.get("KELLERLICHT_UPDATE_URL") or API_URL   # Umleitung nur für Tests
        self.web_url = os.environ.get("KELLERLICHT_UPDATE_WEB") or f"https://github.com/{REPO}"
        self.release: Optional[dict] = None
        self.phase = "idle"     # idle, checking, waiting, download, install, restart
        self.progress = 0
        self.error = ""
        self.restart = False
        self.new_exe: Optional[Path] = None
        self._task: Optional[asyncio.Task] = None

    # -------------------------------------------------------- Zustand
    def blocked(self) -> str:
        """Grund, warum hier kein Update per Knopf geht, sonst leer."""
        if self.frozen:
            if sys.platform != "win32":
                return "Updates per Knopf gibt es nur für die Windows-EXE und für Installationen mit git"
            return ""
        if not (ROOT / ".git").exists():
            return "KellerLicht wurde nicht mit git installiert. Bitte einmal mit git clone neu einrichten."
        return ""

    def available(self) -> bool:
        return bool(self.release and is_newer(self.build, self.release))

    def status(self) -> dict:
        r = self.release
        return {"current": self.build.get("version", ""), "latest": r and r["version"], "notes": r and r["notes"],
                "url": r and r["url"], "available": self.available(), "blocked": self.blocked(),
                "ready": bool(r and r["asset"]),
                "phase": self.phase, "progress": self.progress, "error": self.error,
                "testing": bool(self.build.get("test")), "installed": self.installed.get("version", "")}

    async def _set(self, **values) -> None:
        for k, v in values.items():
            setattr(self, k, v)
        await self.broadcast({"type": "update", "update": self.status()})

    # -------------------------------------------------------- Prüfen
    async def loop(self) -> None:
        while self.auto_check:
            await self.check(quiet=True)
            await asyncio.sleep(CHECK_EVERY)

    @staticmethod
    def _session() -> aiohttp.ClientSession:
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "KellerLicht"}
        return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20), headers=headers, trust_env=True)

    async def _latest(self, session: aiohttp.ClientSession) -> dict:
        async with session.get(self.api_url) as r:
            if r.status in (403, 429):
                raise UpdateError("GitHub nimmt gerade keine Anfragen an, bitte später erneut prüfen")
            if r.status != 200:
                raise UpdateError(f"GitHub antwortet mit HTTP {r.status}")
            return parse_release(await r.json(content_type=None))

    async def check(self, quiet: bool = False) -> None:
        """quiet: ohne Internet (im Keller normal) keine Fehlermeldung zeigen."""
        if self.phase != "idle":
            return
        await self._set(phase="checking", error="")
        error = ""
        try:
            async with self._session() as session:
                self.release = await self._latest(session)
        except UpdateError as e:
            error = str(e)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
            error = "GitHub ist nicht erreichbar. Hat dieser Rechner Internet?"
        except (ValueError, KeyError, TypeError):
            error = "Unerwartete Antwort von GitHub"
        finally:
            self.phase = "idle"
        if error:
            log.info("Update-Prüfung: %s", error)
        await self._set(error="" if quiet else error)

    # -------------------------------------------------------- Installieren
    def start_install(self, version: str) -> None:
        if self.phase != "idle":
            raise UpdateError("Es läuft schon eine Prüfung oder ein Update")
        if not self.available() or version != self.release["version"]:
            raise UpdateError("Diese Version steht nicht zur Verfügung, bitte erneut prüfen")
        if self.blocked():
            raise UpdateError(self.blocked())
        self.phase = "waiting" if not self.release["asset"] else "download" if self.frozen else "install"
        self._task = asyncio.create_task(self._install(self.release))

    async def cancel(self) -> None:
        """Nur solange auf GitHub gewartet wird, danach läuft das Update durch."""
        if self.phase != "waiting" or not self._task:
            raise UpdateError("Gerade wird nicht auf ein Update gewartet")
        self._task.cancel()
        await self._set(phase="idle", error="")

    async def _wait_for_exe(self, release: dict) -> dict:
        """Wartet, bis die geprüfte EXE am Release hängt, und liefert dann das vollständige Release."""
        version = release["version"]
        exe_url = release["url"].replace("/releases/tag/", "/releases/download/") + "/" + ASSET
        runs_url = self.api_url.replace("/releases/latest", "/actions/runs")
        now = asyncio.get_running_loop().time
        end, next_runs, next_latest = now() + WAIT_MAX, now(), now()
        async with self._session() as session:
            while now() < end:
                try:
                    async with session.head(exe_url, allow_redirects=False) as r:   # zählt nicht zum API-Limit
                        attached = r.status in (200, 302)
                    if attached and now() >= next_latest:
                        next_latest = now() + WAIT_API / 2
                        latest = await self._latest(session)
                        if latest["version"] != version:
                            self.release = latest
                            raise _Stop(f"Inzwischen gibt es {latest['version']}. Bitte noch einmal installieren")
                        if latest["asset"]:
                            self.release = latest
                            return latest
                    elif not attached and now() >= next_runs:
                        next_runs = now() + WAIT_API
                        if await self._tests_failed(session, runs_url, release):
                            raise _Stop(f"{version} hat die Tests auf GitHub nicht bestanden. "
                                        "Bitte auf das nächste Release warten")
                except _Stop:
                    raise
                except (UpdateError, aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, KeyError, TypeError) as e:
                    log.info("Warten auf %s: %s", version, e)   # kurze Aussetzer überbrücken
                await asyncio.sleep(WAIT_POLL)
        raise UpdateError(f"{version} ist auf GitHub noch nicht fertig. Bitte später noch einmal versuchen")

    @staticmethod
    async def _tests_failed(session: aiohttp.ClientSession, runs_url: str, release: dict) -> bool:
        async with session.get(runs_url, params={"event": "release", "branch": release["version"], "per_page": "5"}) as r:
            if r.status != 200:
                return False
            runs = [x for x in (await r.json(content_type=None))["workflow_runs"]   # nach erneutem Veröffentlichen: alte weg
                    if x["created_at"] >= release["date"]]
        return bool(runs) and all(x["status"] == "completed" for x in runs) and runs[0]["conclusion"] != "success"

    async def _install(self, release: dict) -> None:
        try:
            await self._set(progress=0, error="")
            if not release["asset"]:
                release = await self._wait_for_exe(release)
                await self._set(phase="download" if self.frozen else "install")
            if self.frozen:
                await self._install_exe(release["asset"])
            else:
                await asyncio.to_thread(install_from_git, release["version"])
        except Exception as e:   # Lichtausgabe läuft weiter, Fehler nur melden
            if not isinstance(e, UpdateError):
                log.exception("Update fehlgeschlagen")
            await self._set(phase="idle", error=f"Update nicht installiert: {e}")
            return
        await self._restart_soon()

    async def _restart_soon(self) -> None:
        await self._set(phase="restart")
        await asyncio.sleep(0.5)   # Meldung noch an die Oberflächen ausliefern
        self.request_restart()

    # -------------------------------------------------------- Testversion (ohne GitHub-Prüfung)
    def start_test(self) -> None:
        if self.phase != "idle":
            raise UpdateError("Es läuft schon eine Prüfung oder ein Update")
        self.phase = "download"
        self._task = asyncio.create_task(self._install_test())

    async def _install_test(self) -> None:
        try:
            await self._set(progress=0, error="")
            async with self._session() as session:
                commit = await testversion.latest_commit(session, self.web_url)
                if testversion.version_of(commit) == self.build.get("version"):
                    raise UpdateError("Der neueste Stand läuft schon")
                archive = await testversion.fetch(session, self.web_url, commit)
            await self._set(phase="install")
            code = await asyncio.to_thread(testversion.unpack, archive, commit, self.test_folder)
            cmd = [sys.executable] if self.frozen else [sys.executable, "-c", testversion.RUN, str(code)]
            await asyncio.to_thread(_probe, cmd, check="--selftest", **{testversion.CODE_ENV: str(code)})
            running = Path(__file__).resolve().parents[1]
            await asyncio.to_thread(testversion.clean, self.test_folder, {code, running})
        except Exception as e:
            if isinstance(e, (aiohttp.ClientError, asyncio.TimeoutError)):
                e = UpdateError("GitHub ist nicht erreichbar")
            elif not isinstance(e, UpdateError):
                log.exception("Testversion fehlgeschlagen")
            await self._set(phase="idle", error=f"Testversion nicht gestartet: {e}")
            return
        self.test_code = code
        await self._restart_soon()

    def leave_test(self) -> None:
        """Zurück zur installierten Version: ein normaler Neustart genügt."""
        if self.phase != "idle":
            raise UpdateError("Es läuft schon eine Prüfung oder ein Update")
        if not self.build.get("test"):
            raise UpdateError("Gerade läuft keine Testversion")
        self.phase = "restart"
        self._task = asyncio.create_task(self._restart_soon())

    async def _install_exe(self, asset: dict) -> None:
        exe = Path(sys.executable)
        new = exe.with_name(exe.stem + ".new.exe")
        try:
            await _download(asset["url"], asset["digest"], asset["size"], new,
                            lambda percent: self._set(progress=percent))
            await self._set(phase="install")
            await asyncio.to_thread(_probe, [str(new)])
        except PermissionError:
            raise UpdateError(f"Kein Schreibzugriff auf {exe.parent}. KellerLicht.exe bitte in einen eigenen "
                              "Ordner legen, z. B. unter Dokumente") from None
        except aiohttp.ClientError as e:
            new.unlink(missing_ok=True)
            raise UpdateError(f"Download abgebrochen ({type(e).__name__})") from None
        except BaseException:
            new.unlink(missing_ok=True)
            raise
        self.new_exe = new

    # -------------------------------------------------------- Neustart
    def request_restart(self) -> None:
        """Server sauber beenden. Danach ruft die Startfunktion relaunch() auf."""
        self.restart = True

        def leave() -> None:
            raise web.GracefulExit()

        asyncio.get_running_loop().call_soon(leave)

    def relaunch(self) -> None:
        """Erst nach dem Ende des Servers aufrufen: Port und DMX-Ausgabe müssen frei sein."""
        if not self.frozen:
            start = ["-c", testversion.RUN, str(self.test_code)] if self.test_code else ["-m", "kellerlicht"]
            cmd = [sys.executable, *start, *sys.argv[1:]]
            os.environ["KELLERLICHT_ROOT"] = str(ROOT)
            if sys.platform != "win32":
                os.execv(sys.executable, cmd)   # gleiche PID, systemd merkt nichts davon
            subprocess.Popen(cmd, creationflags=CREATE_NEW_CONSOLE)
            return
        exe = Path(sys.executable)
        if self.new_exe:
            swap_exe(exe, self.new_exe)
        args = sys.argv[1:]
        if "--no-browser" not in args:   # die offene Seite verbindet sich von selbst neu
            args = [*args, "--no-browser"]
        env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
        if self.test_code:
            env[testversion.CODE_ENV] = str(self.test_code)
        subprocess.Popen([str(exe), *args], env=env, creationflags=CREATE_NEW_CONSOLE)


def swap_exe(exe: Path, new: Path) -> None:
    """Windows lässt eine laufende EXE umbenennen, nur nicht überschreiben. Die alte bleibt als .old.exe liegen."""
    old = exe.with_name(exe.stem + ".old.exe")
    try:
        os.replace(exe, old)
        try:
            os.replace(new, exe)
        except OSError:
            os.replace(old, exe)
            raise
    except OSError as e:
        log.error("EXE nicht ausgetauscht, starte die bisherige Version: %s", e)
