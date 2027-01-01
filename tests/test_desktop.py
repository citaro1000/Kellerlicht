import asyncio
import json
import logging
import socket
import struct
import sys
import zipfile

from aiohttp import ClientSession
from aiohttp.test_utils import TestServer

from kellerlicht import desktop
from kellerlicht.engine import Show
from kellerlicht.fixtures import Library, safe_filename
from kellerlicht.importers.mvr import import_mvr
from kellerlicht.server import App, load_config
from test_mvr import SCENE, _gdtf_bytes


def test_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    assert desktop.data_dir(tmp_path) == tmp_path / "local" / "KellerLicht"
    (tmp_path / "config.json").write_text("{}")
    assert desktop.data_dir(tmp_path) == tmp_path      # portabel


def test_prepare_config_keeps_existing(tmp_path):
    path = tmp_path / "neu" / "config.json"
    desktop.prepare_config(path)
    assert load_config(path)["http_port"] == 8080
    path.write_text('{"http_port": 9000}')
    desktop.prepare_config(path)
    assert load_config(path)["http_port"] == 9000


def test_config_with_notepad_bom(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"sacn": {"source_name": "Käller"}}, ensure_ascii=False), encoding="utf-8-sig")
    assert load_config(path)["sacn"]["source_name"] == "Käller"


def test_show_file_is_utf8(tmp_path):
    show = Show(Library(tmp_path / "lib"), tmp_path / "show.json")
    show.execute('Store Macro 1 "ClearAll" Label "Bühne ♥"')
    show.save()
    assert "Bühne ♥" in (tmp_path / "show.json").read_bytes().decode("utf-8")
    assert Show(show.library, tmp_path / "show.json").macros[1].label == "Bühne ♥"


def test_safe_filename():
    assert safe_filename("Robe@Spot 1:2?.gdtf") == "Robe@Spot 1_2_.gdtf"
    assert safe_filename("a/b\\c.gdtf") == "c.gdtf"


def test_mvr_with_forbidden_characters(tmp_path):
    mvr = tmp_path / "rig.mvr"
    with zipfile.ZipFile(mvr, "w") as z:
        z.writestr("GeneralSceneDescription.xml", SCENE.replace("ACME@TestSpot", "ACME@Test:Spot"))
        z.writestr("ACME@Test:Spot.gdtf", _gdtf_bytes())
    show = Show(Library(tmp_path / "lib"), tmp_path / "show.json")
    import_mvr(show, mvr)
    assert sorted(show.patch) == [5, 101, 102]
    assert [f.name for f in (tmp_path / "lib").iterdir()] == ["ACME@Test_Spot.gdtf"]


def test_already_running(tmp_path):
    async def go():
        cfg = load_config(tmp_path / "missing.json")
        cfg["sacn"]["enabled"] = False
        async with TestServer(App(cfg, tmp_path).make_app()) as server:
            assert await asyncio.to_thread(desktop.already_running, server.port)
            port = server.port
        assert not await asyncio.to_thread(desktop.already_running, port)

    asyncio.run(go())


NETSTAT = """
Aktive Verbindungen

  Proto  Lokale Adresse         Remoteadresse          Status           PID
  TCP    0.0.0.0:18080          0.0.0.0:0              ABHÖREN          11
  TCP    127.0.0.1:8080         127.0.0.1:50123        HERGESTELLT      22
  TCP    0.0.0.0:8080           0.0.0.0:0              ABHÖREN          33
  TCP    [::]:9000              [::]:0                 ABHÖREN          44
  UDP    0.0.0.0:7000           *:*                                     55
"""


def test_listener_pid():
    assert desktop.listener_pid(NETSTAT, 8080) == 33      # auch auf deutschem Windows
    assert desktop.listener_pid(NETSTAT, 9000) == 44
    assert desktop.listener_pid(NETSTAT, 80) is None


def test_take_over(monkeypatch):
    asked, stopped = [], []
    monkeypatch.setattr(desktop, "current_build", lambda: {"version": "v0.5"})
    monkeypatch.setattr(desktop, "stop_running", lambda port: stopped.append(port) or True)
    monkeypatch.setattr(desktop, "ask", lambda text: asked.append(text) or answer)
    monkeypatch.setattr(desktop, "running_version", lambda port: other)

    other, answer = "v0.5", True                          # gleiche Version: nur Browser öffnen
    assert not desktop.take_over(1, True, False) and not asked
    other = ""                                            # v0.3 kennt keine Versionsabfrage
    assert desktop.take_over(1, True, False) and "ältere Version" in asked[-1] and stopped == [1]
    other, answer = "v0.4", False
    assert not desktop.take_over(1, True, False) and "v0.4" in asked[-1] and stopped == [1]
    assert not desktop.take_over(1, False, False) and len(asked) == 2     # ohne Browser keine Frage
    assert desktop.take_over(1, False, True) and stopped == [1, 1]


def test_running_version_and_cache(tmp_path):
    async def go():
        cfg = load_config(tmp_path / "missing.json")
        cfg["sacn"]["enabled"] = cfg["updates"]["check"] = cfg["network"]["discovery"] = False
        app = App(cfg, tmp_path)
        app.updater.build = {"version": "v0.5", "date": ""}
        async with TestServer(app.make_app()) as server:
            assert await asyncio.to_thread(desktop.running_version, server.port) == "v0.5"
            async with ClientSession() as s:
                async with s.get(server.make_url("/")) as r:
                    html = await r.text()
                    assert r.headers["Cache-Control"] == "no-cache" and r.charset == "utf-8"
                assert '"/static/app.js?v=v0.5"' in html and '"/static/app.css?v=v0.5"' in html
                async with s.get(server.make_url("/static/app.js?v=v0.5")) as r:
                    assert r.status == 200 and r.headers["Cache-Control"] == "no-cache"

    asyncio.run(go())


def open_ws(port):
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(b"GET /ws HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n"
              b"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: AAAAAAAAAAAAAAAAAAAAAA==\r\n\r\n")
    assert b" 101 " in s.recv(100)
    return s


def quiet_app(tmp_path):
    cfg = load_config(tmp_path / "config.json")
    cfg["sacn"]["enabled"] = cfg["updates"]["check"] = cfg["network"]["discovery"] = False
    return App(cfg, tmp_path)


def errors(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


def test_page_gone_during_welcome(tmp_path, caplog):
    """Die Seite ist schon wieder weg, während sie noch ihren ersten Stand bekommt."""
    async def go():
        app = quiet_app(tmp_path)
        async with TestServer(app.make_app()) as server:
            sock = await asyncio.to_thread(open_ws, server.port)
            # ohne Abschied schließen: Die Gegenseite bekommt ein RST
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh" if sys.platform == "win32" else "ii", 1, 0))
            sock.close()
            await asyncio.sleep(0.5)
            assert not app.clients

    asyncio.run(go())
    assert errors(caplog) == []


def test_aborted_connections_are_reported_once(tmp_path, caplog, monkeypatch):
    """Unter Windows scheitert das Schließen manchmal mit WinError 10054, wenn das Gerät die Verbindung schon abgebrochen hat."""
    if sys.platform == "win32":
        from asyncio.proactor_events import _ProactorBasePipeTransport as Transport
    else:
        from asyncio.selector_events import _SelectorTransport as Transport
    close = Transport._call_connection_lost

    def _call_connection_lost(self, exc):        # gleicher Name: daran erkennt KellerLicht die Meldung
        close(self, exc)
        raise ConnectionResetError(10054, "Eine vorhandene Verbindung wurde vom Remotehost geschlossen")

    async def go():
        app = quiet_app(tmp_path)
        async with TestServer(app.make_app()) as server:
            socks = [await asyncio.to_thread(open_ws, server.port) for _ in range(3)]
            monkeypatch.setattr(Transport, "_call_connection_lost", _call_connection_lost)
            for sock in socks:
                sock.close()
            await asyncio.sleep(0.5)
            monkeypatch.undo()
            assert not app.clients

    asyncio.run(go())
    assert errors(caplog) == []
    assert caplog.text.count("Gerät 127.0.0.1 hat eine Verbindung abgebrochen") == 1


def test_real_errors_stay_in_log(tmp_path, caplog):
    class Transport:
        def get_extra_info(self, _name):
            return "192.168.1.20", 50123

        def _call_connection_lost(self, inner=None):
            if inner:
                inner()
            raise ConnectionResetError(10054, "Socket war schon weg")

    def own_code():
        raise ConnectionResetError("aus dem eigenen Code")

    async def go():
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(quiet_app(tmp_path).loop_error)
        loop.call_soon(Transport()._call_connection_lost)
        loop.call_soon(Transport()._call_connection_lost)
        loop.call_soon(Transport()._call_connection_lost, own_code)
        loop.call_soon(lambda: 1 / 0)
        await asyncio.sleep(0.05)

    asyncio.run(go())
    assert [str(r.exc_info[1]) for r in caplog.records if r.levelno >= logging.ERROR] == ["aus dem eigenen Code", "division by zero"]
    assert caplog.text.count("Gerät 192.168.1.20 hat eine Verbindung abgebrochen") == 1
