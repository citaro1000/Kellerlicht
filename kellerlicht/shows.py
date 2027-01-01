"""Showfiles: benannte Shows speichern, laden und als einzelne .klshow-Datei weitergeben.

Eine .klshow ist ein ZIP mit meta.json, show.json und den GDTF-Dateien der benutzten Fixture-Typen,
damit die Show auch auf einem Rechner läuft, der diese Geräte noch nicht in der Bibliothek hat.
Die laufende Show steht weiterhin in show.json; der Ordner shows/ enthält die gespeicherten Stände.
Was überschrieben, gelöscht oder durch Laden verdrängt würde, landet in shows/Sicherungen/.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import shutil
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from .engine import Show
from .fixtures import FixtureType, Library, load_gdtf, safe_filename
from .parser import ParseError

SUFFIX = ".klshow"
VERSION = 1
KEEP_BACKUPS = 5                      # Sicherungen je Show
MAX_BYTES = 300 * 1024 * 1024         # Dateigröße und entpackte Größe
UNNAMED = "Unbenannt"
_RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", re.I)   # unter Windows als Dateiname verboten


class ShowError(ParseError):
    """Fehler mit einer Meldung für die Oberfläche."""


def clean_name(name: str) -> str:
    """Showname, der auf dem Pi und unter Windows als Dateiname taugt."""
    name = re.sub(r"\s+", " ", str(name)).strip(" .")
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)[:80].strip(" .")
    if not name:
        raise ShowError("Bitte einen Namen für die Show angeben")
    return name + "_" if _RESERVED.fullmatch(name) else name


def fingerprint(data: dict) -> str:
    """Vergleichswert des Showinhalts, ohne Name, Faderstellungen und aktuelle Seite."""
    d = {k: v for k, v in data.items() if k not in ("name", "grandmaster", "current_page")}
    d["sequences"] = [{k: v for k, v in s.items() if k != "master"} for s in data.get("sequences", [])]
    d["groups"] = [{k: v for k, v in g.items() if k != "master"} for g in data.get("groups", [])]
    return hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()


def used_gdtf_files(show: Show) -> list[Path]:
    files = {}
    for p in show.patch.values():
        try:
            source = show.library.get(p.type_name).source
        except KeyError:
            continue
        path = show.library.folder / source
        if source != "builtin" and path.is_file():
            files[source] = path
    return list(files.values())


class ShowStore:
    def __init__(self, folder: str | Path):
        self.folder = Path(folder)
        self.backups = self.folder / "Sicherungen"
        self.backups.mkdir(parents=True, exist_ok=True)
        for old in self.folder.glob("*.tmp"):      # Reste eines abgebrochenen Vorgangs
            old.unlink(missing_ok=True)

    # ------------------------------------------------------------ Dateien
    def path(self, name: str, backup: bool = False) -> Path:
        """Pfad einer Show. Groß-/Kleinschreibung ist egal, wie im Dateisystem von Windows."""
        folder = self.backups if backup else self.folder
        name = clean_name(name)
        for f in folder.glob("*" + SUFFIX):
            if f.stem.lower() == name.lower():
                return f
        return folder / (name + SUFFIX)

    def existing(self, name: str, backup: bool = False) -> Path:
        p = self.path(name, backup)
        if not p.is_file():
            raise ShowError(f"Show „{name}“ gibt es nicht")
        return p

    def temp(self) -> Path:
        with tempfile.NamedTemporaryFile(dir=self.folder, suffix=".tmp", delete=False) as f:
            return Path(f.name)

    def list(self, backup: bool = False) -> list[dict]:
        out = []
        for f in (self.backups if backup else self.folder).glob("*" + SUFFIX):
            try:
                with zipfile.ZipFile(f) as z:
                    meta = _read_meta(z)
            except (OSError, ShowError, zipfile.BadZipFile):
                continue                            # fremde oder defekte Datei nicht anzeigen
            out.append({"name": f.stem, "show": meta.get("name", f.stem), "saved_at": meta.get("saved_at", ""),
                        "fixtures": meta.get("fixtures", 0), "sequences": meta.get("sequences", 0),
                        "hash": meta.get("hash", ""), "size": f.stat().st_size})
        return sorted(out, key=lambda s: s["saved_at"], reverse=True)

    # ------------------------------------------------------------ Schreiben
    @staticmethod
    def write(dest: Path, name: str, data: dict, gdtfs: list[Path]) -> None:
        meta = {"format": "kellerlicht-show", "version": VERSION, "name": name,
                "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "fixtures": len(data.get("patch", [])), "sequences": len(data.get("sequences", [])),
                "hash": fingerprint(data)}
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("meta.json", json.dumps(meta, indent=1, ensure_ascii=False))
            z.writestr("show.json", json.dumps({**data, "name": name}, indent=1, ensure_ascii=False))
            for f in gdtfs:                         # GDTF ist schon ein ZIP
                z.write(f, "library/" + f.name, compress_type=zipfile.ZIP_STORED)

    def save(self, name: str, data: dict, gdtfs: list[Path]) -> str:
        """Speichert unter dem Namen; ein anderer Stand mit gleichem Namen wandert in die Sicherungen."""
        name = clean_name(name)
        tmp = self.temp()
        try:
            self.write(tmp, name, data, gdtfs)
            self._place(tmp, name, fingerprint(data))
        finally:
            tmp.unlink(missing_ok=True)
        return name

    def _place(self, tmp: Path, name: str, new_hash: str) -> None:
        old = self.path(name)
        if old.is_file():
            if self._hash(old) != new_hash:
                self._move_to_backup(old)
            else:
                old.unlink()
        tmp.replace(self.folder / (name + SUFFIX))

    def _hash(self, path: Path) -> str:
        try:
            with zipfile.ZipFile(path) as z:
                return _read_meta(z).get("hash", "")
        except (OSError, ShowError, zipfile.BadZipFile):
            return ""

    # ------------------------------------------------------------ Sicherungen
    def _backup_path(self, name: str) -> Path:
        base = f"{name} @ {datetime.now():%Y-%m-%d %H-%M-%S}"
        dest, n = self.backups / (base + SUFFIX), 2
        while dest.exists():
            dest, n = self.backups / f"{base}-{n}{SUFFIX}", n + 1
        return dest

    def _move_to_backup(self, path: Path) -> None:
        path.replace(self._backup_path(path.stem))
        self._prune(path.stem)

    def backup(self, name: str, data: dict, gdtfs: list[Path]) -> None:
        name = clean_name(name or UNNAMED)
        tmp = self.temp()
        try:
            self.write(tmp, name, data, gdtfs)
            tmp.replace(self._backup_path(name))
        finally:
            tmp.unlink(missing_ok=True)
        self._prune(name)

    def _prune(self, name: str) -> None:
        mine = [f for f in self.backups.glob("*" + SUFFIX) if f.stem.rpartition(" @ ")[0].lower() == name.lower()]
        for f in sorted(mine, key=lambda f: f.stem)[:-KEEP_BACKUPS]:
            f.unlink(missing_ok=True)

    def delete(self, name: str) -> None:
        self._move_to_backup(self.existing(name))

    # ------------------------------------------------------------ Import und Laden
    def import_file(self, path: Path, filename: str, library: Library) -> str:
        """Nimmt eine .klshow oder eine alte show.json auf (ohne sie zu laden) und liefert den Namen."""
        if zipfile.is_zipfile(path):
            data, name = read_show(path)
            name = clean_name(name)
            probe_show(data, library)
            tmp = self.temp()
            try:
                shutil.copyfile(path, tmp)
                self._place(tmp, name, fingerprint(data))
            finally:
                tmp.unlink(missing_ok=True)
            return name
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except ValueError:
            raise ShowError("Das ist keine KellerLicht-Show (.klshow oder show.json)") from None
        if not isinstance(data, dict) or "patch" not in data:
            raise ShowError("Das ist keine KellerLicht-Show (.klshow oder show.json)")
        show = probe_show(data, library)
        stem = re.sub(r"\.json$", "", safe_filename(filename), flags=re.I)
        return self.save(data.get("name") or stem, show.to_json(), used_gdtf_files(show))


def _read_meta(z: zipfile.ZipFile) -> dict:
    try:
        if z.getinfo("meta.json").file_size > 1_000_000:
            raise ShowError("Showdatei ist beschädigt")
        meta = json.loads(z.read("meta.json"))
    except (KeyError, ValueError, zipfile.BadZipFile):
        raise ShowError("Das ist keine KellerLicht-Show") from None
    if not isinstance(meta, dict) or meta.get("format") != "kellerlicht-show":
        raise ShowError("Das ist keine KellerLicht-Show")
    return meta


def read_show(path: Path) -> tuple[dict, str]:
    """Showdaten und Name aus einer .klshow, mit Prüfung von Version und Größe."""
    try:
        with zipfile.ZipFile(path) as z:
            meta = _read_meta(z)
            if not isinstance(meta.get("version"), int) or meta["version"] > VERSION:
                raise ShowError("Die Show stammt aus einer neueren KellerLicht-Version. Bitte hier zuerst aktualisieren.")
            if sum(i.file_size for i in z.infolist()) > MAX_BYTES:
                raise ShowError("Showdatei ist zu groß")
            data = json.loads(z.read("show.json"))
    except (KeyError, ValueError, OSError, zipfile.BadZipFile):
        raise ShowError("Showdatei ist beschädigt") from None
    if not isinstance(data, dict):
        raise ShowError("Showdatei ist beschädigt")
    return data, str(meta.get("name") or path.stem)


def probe_show(data: dict, library: Library) -> Show:
    show = Show(library)
    try:
        show.load_data(data)
        show.to_json()
    except Exception as e:      # fremde Daten: jede Unstimmigkeit heißt "nicht lesbar"
        raise ShowError(f"Showdatei ist beschädigt ({type(e).__name__})") from e
    return show


class PreparedLoad:
    """Eine vollständig geprüfte Show. Erst install() ändert Bibliothek und laufenden Betrieb."""

    def __init__(self, path: Path, library: Library):
        data, self.name = read_show(path)
        self.library = library
        self.files: list[tuple[str, bytes, FixtureType]] = []
        trial = copy.copy(library)                  # Bibliothek zum Probieren, die echte bleibt unberührt
        trial.types = dict(library.types)
        with zipfile.ZipFile(path) as z, tempfile.TemporaryDirectory() as tmp:
            for info in z.infolist():
                fname = safe_filename(info.filename)
                if not info.filename.startswith("library/") or not fname.lower().endswith(".gdtf"):
                    continue
                try:
                    content = z.read(info)
                    probe = Path(tmp) / "typ.gdtf"
                    probe.write_bytes(content)
                    ftype = load_gdtf(probe)
                except Exception as e:
                    raise ShowError(f"GDTF {fname} in der Show ist beschädigt") from e
                ftype.source = fname
                trial.types[ftype.name.lower()] = ftype
                self.files.append((fname, content, ftype))
        self.show = probe_show(data, trial)
        self.show.name = self.name
        self.warnings: list[str] = []
        missing = set()
        for p in self.show.patch.values():
            try:
                ftype = trial.get(p.type_name)
            except KeyError:
                missing.add(p.type_name)
                continue
            if p.mode and p.mode.lower() not in (m.name.lower() for m in ftype.modes):
                self.warnings.append(f"Fixture {p.fid}: Modus „{p.mode}“ fehlt in {ftype.name}")
        if missing:
            raise ShowError("In der Bibliothek fehlen: " + ", ".join(sorted(missing))
                            + ". Bitte zuerst die GDTF-Dateien hochladen.")
        try:
            self.show.state()
            self.show.render()
        except Exception as e:
            raise ShowError(f"Showdatei ist beschädigt ({type(e).__name__})") from e

    def install(self) -> Show:
        lib = self.library
        for fname, content, ftype in self.files:
            key = ftype.name.lower()
            old = lib.types.get(key)
            if old is not None and old.source != "builtin":
                old_path = lib.folder / old.source
                if old_path.is_file():
                    if old_path.read_bytes() == content:
                        continue
                    # anderer Stand desselben Typs: aufheben, aber nicht mehr laden
                    old_path.replace(old_path.with_name(old_path.name + ".bak"))
            dest, n = lib.folder / fname, 2
            while dest.exists():                    # gleicher Dateiname, aber ein anderer Typ
                dest, n = lib.folder / f"{Path(fname).stem}_{n}.gdtf", n + 1
            dest.write_bytes(content)
            ftype.source = dest.name
            lib.types[key] = ftype
            lib.by_file[dest.name.lower()] = ftype
        self.show.library = lib
        return self.show
