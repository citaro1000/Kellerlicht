"""Einstellungsseite: prüfen, speichern und Ausgänge im Betrieb umstellen."""
import asyncio
import json
import socket
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from kellerlicht import settings
from kellerlicht.output import usb_dmx
from kellerlicht.server import App, load_config
from test_usb_dmx import FakePort


def run(tmp_path, test, config=None):
    path = tmp_path / "meine.json"
    path.write_text(json.dumps(config or {"sacn": {"enabled": False}}), encoding="utf-8")

    async def go():
        app = App(load_config(path), tmp_path, path)
        async with TestClient(TestServer(app.make_app())) as client:
            await test(app, client, path)

    asyncio.run(go())


async def until(cond):
    async with asyncio.timeout(3):
        while not cond():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("changes, field", [
    ({"http_port": 0}, "http_port"),
    ({"http_port": None}, "http_port"),
    ({"fps": 100}, "fps"),
    ({"fps": True}, "fps"),
    ({"sacn": {"priority": 201}}, "sacn.priority"),
    ({"sacn": {"source_name": " "}}, "sacn.source_name"),
    ({"sacn": {"bind_ip": "192.168.1"}}, "sacn.bind_ip"),
    ({"sacn": {"unicast": {"0": "10.0.0.1"}}}, "sacn.unicast"),
    ({"sacn": {"unicast": {"1": "node"}}}, "sacn.unicast"),
    ({"usb_dmx": {"type": "rakete"}}, "usb_dmx.type"),
    ({"usb_dmx": {"device": "/etc/passwd"}}, "usb_dmx.device"),
    ({"usb_dmx": {"universe": 1.5}}, "usb_dmx.universe"),
    ({"uart": {"device": "auto"}}, "uart.device"),
    ({"uart": {"enabled": True, "device": "COM3"}, "usb_dmx": {"enabled": True, "device": "COM3"}}, "uart.device"),
    ({"uart": 5}, "uart"),
])
def test_invalid(tmp_path, changes, field):
    cfg = load_config(tmp_path / "missing.json")
    before = json.dumps(cfg)
    with pytest.raises(settings.SettingsError) as e:
        settings.merge(cfg, changes)
    assert e.value.field == field and json.dumps(cfg) == before


def test_error_leaves_file_alone(tmp_path):
    async def test(app, client, path):
        before = path.read_bytes()
        r = await client.put("/api/settings", json={"fps": 30, "sacn": {"priority": 999}})
        assert r.status == 400 and (await r.json())["field"] == "sacn.priority"
        assert path.read_bytes() == before and app.cfg["fps"] == 44

    run(tmp_path, test)


def test_save_keeps_unknown_keys(tmp_path):
    async def test(app, client, path):
        r = await client.put("/api/settings", json={"fps": 30, "sacn": {"source_name": "Käller"}, "show_file": "x"})
        assert r.status == 200
        raw = json.loads(path.read_text(encoding="utf-8"))
        assert raw["update"] == {"auto": True} and raw["sacn"]["extra"] == 1 and "show_file" not in raw
        assert load_config(path)["fps"] == 30 and load_config(path)["sacn"]["source_name"] == "Käller"

    run(tmp_path, test, {"update": {"auto": True}, "sacn": {"enabled": False, "extra": 1}})


def test_usb_switches_while_running(tmp_path, monkeypatch):
    ports = {"COM3": FakePort(), "COM4": FakePort()}
    monkeypatch.setattr(usb_dmx, "open_port", ports.get)

    async def test(app, client, path):
        usb = {"enabled": True, "device": "COM3", "type": "open"}
        await client.put("/api/settings", json={"usb_dmx": usb})
        await until(lambda: ports["COM3"].frames())
        first = app.usb
        await client.put("/api/settings", json={"fps": 40})
        assert app.usb is first                       # unverändert: läuft ohne Lücke weiter
        await client.put("/api/settings", json={"usb_dmx": {"device": "COM4"}})
        await until(lambda: ports["COM4"].frames())
        assert ports["COM3"].closed
        body = await (await client.put("/api/settings", json={"usb_dmx": {"enabled": False}})).json()
        assert body["outputs"]["usb"] is None and ports["COM4"].closed and not app.outputs

    run(tmp_path, test)


def test_sacn_stays_same_source(tmp_path):
    async def test(app, client, path):
        old = app.outputs[0][2]
        await until(lambda: old.seq.get(1, 0) > 2)
        await client.put("/api/settings", json={"sacn": {"priority": 150}})
        new = app.outputs[0][2]
        assert new is not old and new.priority == 150 and new.cid == old.cid and new.seq[1] > 2

    run(tmp_path, test, {"sacn": {"unicast": {"1": "127.0.0.1"}}})


def test_broken_outputs_do_not_stop_the_rest(tmp_path):
    class Broken:
        def send(self, uni, data):
            raise OSError("Kabel ab")

        def close(self):
            pass

    async def test(app, client, path):
        status = app.output_status()                  # Start klappt trotz fehlender Netzwerkkarte
        assert not status["sacn"]["ok"] and "203.0.113.9" in status["sacn"]["text"]
        app.cfg["uart"]["enabled"] = True
        app.outputs.append(("uart", 1, Broken()))
        await until(lambda: app.output_status()["uart"] == {"ok": False, "text": "Kabel ab"})
        body = await (await client.put("/api/settings", json={
            "sacn": {"bind_ip": "", "unicast": {"1": "127.0.0.1"}}, "uart": {"enabled": False}})).json()
        assert body["outputs"]["uart"] is None
        await until(lambda: app.output_status()["sacn"]["ok"] and app.outputs[0][2].seq.get(1, 0) > 2)

    run(tmp_path, test, {"sacn": {"bind_ip": "203.0.113.9"}})


def test_port_needs_restart_and_must_be_free(tmp_path):
    async def test(app, client, path):
        with socket.socket() as s:
            s.bind(("0.0.0.0", 0))
            s.listen()
            port = s.getsockname()[1]
            r = await client.put("/api/settings", json={"http_port": port})
            assert r.status == 400 and (await r.json())["field"] == "http_port"
        body = await (await client.put("/api/settings", json={"http_port": port})).json()
        assert body["restart"] and load_config(path)["http_port"] == port

    run(tmp_path, test)


def test_license_shown_in_settings_is_current():
    """Die Oberfläche zeigt eine Kopie, weil die LICENSE im Hauptordner nicht in der EXE steckt."""
    root = Path(__file__).parents[1]
    shown = (root / "kellerlicht" / "web" / "static" / "LICENSE.txt").read_text(encoding="utf-8")
    assert shown == (root / "LICENSE").read_text(encoding="utf-8")
