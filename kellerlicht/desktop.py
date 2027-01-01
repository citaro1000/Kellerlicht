"""Start als Desktop-Programm (Windows-EXE): Datenordner anlegen, Server starten, Browser öffnen."""
from __future__ import annotations

import argparse
import asyncio
import http.client
import json
import logging
import os
import re
import subprocess
import sys
import time
import webbrowser
from contextlib import contextmanager
from pathlib import Path

from aiohttp import web

from .panel import PAGE
from .server import DEFAULT_CONFIG, App, load_config, selftest
from .settings import lan_ip
from .update import current_build

log = logging.getLogger("kellerlicht")


def data_dir(exe_dir: Path) -> Path:
    """Portabel, wenn config.json neben der EXE liegt, sonst %LOCALAPPDATA%\\KellerLicht."""
    if (exe_dir / "config.json").exists():
        return exe_dir
    base = os.environ.get("LOCALAPPDATA")
    return (Path(base) if base else Path.home()) / "KellerLicht"


def prepare_config(path: Path) -> None:
    """Legt beim ersten Start Ordner und config.json an, damit es etwas zum Bearbeiten gibt."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(json.dumps(DEFAULT_CONFIG, indent=2, ensure_ascii=False), encoding="utf-8")


def _get(port: int, path: str) -> bytes:
    con = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        con.request("GET", path)
        res = con.getresponse()
        return res.read() if res.status == 200 else b""
    except (OSError, http.client.HTTPException):
        return b""
    finally:
        con.close()


def already_running(port: int) -> bool:
    """Läuft auf dem Port schon ein KellerLicht?"""
    return b"<title>KellerLicht</title>" in _get(port, "/")


def running_version(port: int) -> str:
    """Version des laufenden KellerLicht, leer bei v0.3 und älter (die kennen /api/update nicht)."""
    try:
        return json.loads(_get(port, "/api/update"))["current"]
    except (ValueError, KeyError, TypeError):
        return ""


def ask(text: str) -> bool:
    """Ja/Nein-Frage als Windows-Fenster. Anderswo wird nichts abgelöst."""
    if sys.platform != "win32":
        return False
    import ctypes
    yes_no, question, foreground, topmost, yes = 0x4, 0x20, 0x10000, 0x40000, 6
    return ctypes.windll.user32.MessageBoxW(None, text, "KellerLicht", yes_no | question | foreground | topmost) == yes


def listener_pid(netstat: str, port: int) -> int | None:
    """Prozess, der auf dem Port lauscht. Nicht am Wort LISTENING erkannt, das übersetzt Windows."""
    m = re.search(rf"^\s*TCP\s+\S+:{port}\s+(?:0\.0\.0\.0|\[::\]):0\s+\S+\s+(\d+)\s*$", netstat, re.M)
    return int(m[1]) if m else None


def stop_running(port: int) -> bool:
    """Beendet das KellerLicht auf dem Port. Shows sind sicher: Gespeichert wird nach jedem Befehl."""
    if sys.platform != "win32":
        return False
    out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, errors="replace").stdout
    pid = listener_pid(out, port)
    if pid is None:
        return False
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    for _ in range(50):
        if not already_running(port):
            return True
        time.sleep(0.2)
    return False


def take_over(port: int, browser: bool, replace: bool) -> bool:
    """Es läuft schon ein KellerLicht: ablösen? Sonst zeigt der Browser weiter die alte Version."""
    mine, other = current_build()["version"], running_version(port)
    name = f"KellerLicht {other}" if other else "eine ältere Version von KellerLicht"
    if not replace:
        if other == mine:
            return False
        print(f"Es läuft noch {name}. Diese EXE ist {mine}.")
        if not browser or not ask(f"Es läuft noch {name}.\n\nBeenden und {mine} starten?\n\n"
                                  "Das Licht geht dabei für einige Sekunden aus. Die Show bleibt erhalten."):
            return False
    if stop_running(port):
        return True
    raise RuntimeError(f"Es läuft noch {name} und lässt sich nicht beenden. Bitte dessen Fenster schließen "
                       "und KellerLicht noch einmal starten.")


@contextmanager
def fine_timer():
    """Windows weckt sonst nur alle 15,6 ms auf, zu grob für gleichmäßige 44 DMX-Frames pro Sekunde."""
    if sys.platform != "win32":
        yield
        return
    import ctypes
    winmm = ctypes.WinDLL("winmm")
    winmm.timeBeginPeriod(1)
    try:
        yield
    finally:
        winmm.timeEndPeriod(1)


def run(cfg_path: Path, port: int | None, browser: bool, replace: bool = False) -> None:
    prepare_config(cfg_path)
    cfg = load_config(cfg_path)
    port = port or cfg["http_port"]
    url = f"http://localhost:{port}/"
    if already_running(port) and not take_over(port, browser, replace):
        print(f"KellerLicht läuft bereits: {url}")
        if browser:
            webbrowser.open(url)
        return

    kellerlicht = App(cfg, cfg_path.parent, cfg_path, port)
    app = kellerlicht.make_app()

    async def announce(_app) -> None:
        ip = lan_ip()
        print(f"\n  KellerLicht {current_build()['version']} läuft:   {url}")
        if ip:
            print(f"  Tablet/Handy:        http://{ip}:{port}/")
            print(f"  Bedienseite (Gäste): http://{ip}:{port}{PAGE}")
        print(f"  Shows, Bibliothek und config.json:  {cfg_path.parent}")
        print("  Zum Beenden dieses Fenster schließen.\n", flush=True)
        if browser:   # kurz warten, bis der Port offen ist
            asyncio.get_running_loop().call_later(1, webbrowser.open, url)

    app.on_startup.append(announce)
    with fine_timer():
        web.run_app(app, port=port, print=None)
    if kellerlicht.updater.restart:
        kellerlicht.updater.relaunch()


def main() -> None:
    ap = argparse.ArgumentParser(prog="KellerLicht", description="KellerLicht Lichtsteuerung")
    ap.add_argument("--config", help="Pfad zur config.json (Show und Bibliothek liegen daneben)")
    ap.add_argument("--port", type=int)
    ap.add_argument("--no-browser", action="store_true", help="Browser nicht automatisch öffnen")
    ap.add_argument("--replace", action="store_true", help="laufendes KellerLicht ohne Rückfrage beenden")
    ap.add_argument("--version", action="version", version=f"KellerLicht {current_build()['version']}")
    ap.add_argument("--selftest", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
    cfg_path = (Path(args.config).resolve() if args.config
                else data_dir(Path(sys.executable).parent) / "config.json")
    try:
        run(cfg_path, args.port, not args.no_browser, args.replace)
    except KeyboardInterrupt:
        pass
    except Exception as e:   # sonst schließt sich das Fenster, bevor man den Fehler lesen kann
        log.exception("Start fehlgeschlagen")
        print(f"\nKellerLicht konnte nicht starten: {e}\nEinstellungen: {cfg_path}")
        if sys.stdin and sys.stdin.isatty():
            input("Mit Enter schließen …")
        sys.exit(1)


if __name__ == "__main__":
    main()
