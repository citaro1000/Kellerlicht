"""Prüft das gebaute Programm: Oberfläche, Befehle, sACN-Ausgabe mit Bildrate, Speichern mit Umlauten.

Aufruf: python packaging/windows/smoke_test.py dist/KellerLicht.exe
"""
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from stamp import stamp

PORT = 18080
URL = f"http://127.0.0.1:{PORT}"


def get(path: str) -> bytes:
    with urllib.request.urlopen(URL + path, timeout=5) as r:
        return r.read()


def cmd(line: str) -> None:
    req = urllib.request.Request(URL + "/api/cmd", json.dumps({"cmd": line}).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        res = json.load(r)
    assert res["ok"], res


def start(program: list[str], cfg: Path, old: subprocess.Popen | None = None) -> subprocess.Popen:
    proc = subprocess.Popen([*program, "--config", str(cfg), "--port", str(PORT), "--no-browser",
                             *(["--replace"] if old else [])])
    if old:
        old.wait(60)   # die neue EXE beendet die laufende
    for _ in range(120):
        assert proc.poll() is None, f"Programm beendet mit Code {proc.returncode}"
        try:
            get("/")
            return proc
        except OSError:
            time.sleep(0.5)
    stop(proc)
    raise SystemExit("Server antwortet nicht")


def stop(proc: subprocess.Popen) -> None:
    if sys.platform == "win32":   # Onefile-EXE startet einen Kindprozess, deshalb den ganzen Baum beenden
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    else:
        proc.terminate()
    proc.wait(20)


def measure_sacn(sock: socket.socket, seconds: float) -> tuple[float, float, bytes]:
    sock.setblocking(False)
    try:                          # Rückstau verwerfen
        while True:
            sock.recv(2048)
    except BlockingIOError:
        pass
    sock.settimeout(2)
    times, data = [], b""
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        data = sock.recv(2048)
        times.append(time.perf_counter())
    gaps = [b - a for a, b in zip(times, times[1:])]
    return len(gaps) / (times[-1] - times[0]), max(gaps) * 1000, data


def post(path: str, body: dict) -> dict:
    req = urllib.request.Request(URL + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def check_update(exe: Path) -> None:
    """Spielt ein Update der EXE durch: laden, prüfen, austauschen, Neustart. Das „Release“ kommt von localhost."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        folder, web_dir = Path(tmp) / "Käller Update", Path(tmp) / "release"
        folder.mkdir()
        web_dir.mkdir()
        program = folder / "KLUpdateTest.exe"
        shutil.copy(exe, program)
        content = stamp(exe.read_bytes(), "v99.0")      # wie beim echten Release
        download = web_dir / "releases/download/v99.0/KellerLicht.exe"
        download.parent.mkdir(parents=True)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), lambda *a: SimpleHTTPRequestHandler(*a, directory=str(web_dir)))
        base = f"http://127.0.0.1:{httpd.server_port}"

        def release(digest: str | None) -> None:
            (web_dir / "latest").write_text(json.dumps({
                "tag_name": "v99.0", "published_at": "2099-01-01T00:00:00Z", "body": "Test",
                "html_url": base + "/releases/tag/v99.0",
                "assets": [{"name": "KellerLicht.exe", "size": len(content), "digest": "sha256:" + digest,
                            "browser_download_url": base + "/releases/download/v99.0/KellerLicht.exe"}] if digest else []}))

        def wait_idle_error() -> str:
            for _ in range(120):
                st = json.loads(get("/api/update"))
                if st["phase"] == "idle":
                    return st["error"]
                time.sleep(0.5)
            raise SystemExit("Update hängt")

        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        os.environ["KELLERLICHT_UPDATE_URL"] = base + "/latest"
        os.environ["KELLERLICHT_UPDATE_WEB"] = base
        cfg = folder / "config.json"
        cfg.write_text(json.dumps({"sacn": {"enabled": False}, "updates": {"check": False}}), encoding="utf-8")
        proc = start([str(program)], cfg)
        try:
            download.write_bytes(content)
            release("0" * 64)                       # falsche Prüfsumme: alte Version läuft weiter
            assert post("/api/update/check", {})["available"]
            post("/api/update/install", {"version": "v99.0"})
            assert "Prüfsumme" in wait_idle_error()
            assert proc.poll() is None and not program.with_name("KLUpdateTest.new.exe").exists()

            download.unlink()                       # Release ist da, die EXE noch nicht: warten, dann von selbst weiter
            release(None)
            assert not post("/api/update/check", {})["ready"]
            post("/api/update/install", {"version": "v99.0"})
            time.sleep(1)
            assert json.loads(get("/api/update"))["phase"] == "waiting"
            release(hashlib.sha256(content).hexdigest())
            download.write_bytes(content)
            proc.wait(120)                          # das alte Programm beendet sich selbst
            for _ in range(120):
                try:
                    get("/")
                    break
                except OSError:
                    time.sleep(0.5)
            else:
                raise SystemExit("Nach dem Update antwortet der Server nicht")
            assert program.read_bytes() == content
            assert program.with_name("KLUpdateTest.old.exe").read_bytes() == exe.read_bytes()
            assert json.loads(get("/api/update"))["current"] == "v99.0"
            print("Update: Austausch und Neustart in Ordnung")

            # Testversion direkt aus dem Programmcode, danach zurück zur installierten
            commit, root = "ab" * 20, Path(__file__).resolve().parents[2]
            (web_dir / "info").mkdir()
            (web_dir / "info/refs").write_bytes(f"003d{commit} refs/heads/main\n".encode())
            (web_dir / "archive").mkdir()
            with zipfile.ZipFile(web_dir / f"archive/{commit}.zip", "w") as z:
                for f in (root / "kellerlicht").rglob("*"):
                    if f.is_file() and "__pycache__" not in f.parts:
                        extra = b"// Testversion" if f.name == "app.js" else b""
                        z.writestr(f"kellerlicht-{commit}/{f.relative_to(root).as_posix()}", f.read_bytes() + extra)
            for run, version in ((True, "test-abababa"), (False, "v99.0")):
                post("/api/update/test", {"run": run})
                for _ in range(120):
                    try:
                        st = json.loads(get("/api/update"))
                        if st["current"] == version or st["error"]:
                            break
                    except OSError:
                        pass
                    time.sleep(0.5)
                assert st["current"] == version and st["installed"] == "v99.0", st
                assert get("/static/app.js").endswith(b"// Testversion") == run
            print("Testversion: Start und Rückkehr in Ordnung")
        finally:
            subprocess.run(["taskkill", "/IM", program.name, "/T", "/F"], capture_output=True)
            httpd.shutdown()


def main(program: list[str]) -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp) / "Käller Show"
        folder.mkdir()
        cfg = folder / "config.json"
        cfg.write_text(json.dumps({"sacn": {"unicast": {"1": "127.0.0.1"}}}), encoding="utf-8")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("127.0.0.1", 5568))
            proc = start(program, cfg)
            try:
                assert b"KellerLicht" in get("/") and len(get("/static/app.js")) > 1000
                assert b"panel.js" in get("/bedienung")
                cmd('Patch Fixture 1 Type "Dimmer" Address 1.1')
                cmd("Fixture 1 At Full")
                cmd('Store Macro 1 "ClearAll" Label "Bühne ♥ grün"')
                cmd('SaveShow "Bühne ♥"')
                cmd('NewShow "Leer"')
                cmd('LoadShow "Bühne ♥"')
                cmd("Fixture 1 At Full")
                time.sleep(0.5)
                fps, gap, data = measure_sacn(sock, 5)
                print(f"sACN: {fps:.1f} Frames/s, größte Lücke {gap:.0f} ms, Kanal 1 = {data[126]}")
                assert data[126] == 255 and 40 < fps < 48
            finally:
                stop(proc)
            proc = start(program, cfg)   # Neustart: Show muss wieder da sein
            try:
                ui = json.loads(get("/api/ui"))
                assert ui["macros"][0]["label"] == "Bühne ♥ grün", ui["macros"]
                assert json.loads(get("/api/library"))["types"]
                shows = json.loads(get("/api/shows"))
                assert {s["name"] for s in shows["shows"]} == {"Bühne ♥", "Leer"}, shows
                assert shows["current"]["name"] == "Bühne ♥", shows
                if sys.platform == "win32":
                    proc = start(program, cfg, old=proc)
                    assert json.loads(get("/api/ui"))["macros"][0]["label"] == "Bühne ♥ grün"
                    print("Laufende Version abgelöst")
            finally:
                stop(proc)
    if sys.platform == "win32" and program[0].endswith("KellerLicht.exe"):
        check_update(Path(program[0]).resolve())
    print("Alles in Ordnung")


if __name__ == "__main__":
    main(sys.argv[1:])
