# PyInstaller-Bauplan: eine einzelne EXE mit eingebauter Oberfläche
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH).parents[1]


def git(*args):
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True).stdout.strip()


# Version für den Update-Knopf: der Release-Tag, bei Zwischenständen nur der Commit
build_info = Path(workpath) / "_build.json"
build_info.parent.mkdir(parents=True, exist_ok=True)
build_info.write_text(json.dumps({
    "version": git("describe", "--tags", "--exact-match", "--match", "v[0-9]*") or "dev-" + git("rev-parse", "--short", "HEAD"),
    "date": git("log", "-1", "--format=%cI"),
}), encoding="utf-8")

# Testversionen (kellerlicht/testversion.py) dürfen die Standardbibliothek benutzen, auch was hier noch niemand importiert
SKIP = {"antigravity", "idlelib", "lib2to3", "test", "this", "tkinter", "turtle", "turtledemo"}
stdlib = [m for m in sys.stdlib_module_names if m not in SKIP and not m.startswith("_") and importlib.util.find_spec(m)]
for package in ("asyncio", "concurrent", "ctypes", "email", "html", "http", "importlib", "json", "logging", "sqlite3",
                "urllib", "wsgiref", "xml", "zipfile"):
    stdlib += collect_submodules(package)

a = Analysis(
    [str(Path(SPECPATH) / "start.py")],
    pathex=[str(root)],
    datas=[(str(root / "kellerlicht/web/static"), "kellerlicht/web/static"), (str(build_info), "kellerlicht")],
    hiddenimports=stdlib,
    excludes=["tkinter"],
)
exe = EXE(PYZ(a.pure), a.scripts, a.binaries, a.datas, name="KellerLicht", console=True, upx=False)
