"""FX5-Interface (USB-HID), gegen ein nachgebildetes Gerät."""
import os
import sys

import pytest

from kellerlicht import settings
from kellerlicht.output import fx5, usb_dmx
from kellerlicht.output.fx5 import Fx5Dmx, find_devices
from kellerlicht.server import load_config
from test_settings import run, until
from test_usb_dmx import wait_for


class FakeFx5:
    """Setzt Berichte wie das Interface um: Blöcke in `dmx`, Betriebsart in `mode`."""

    def __init__(self):
        self.dmx, self.mode, self.writes, self.unplugged, self.closed = bytearray(512), None, 0, False, False

    def write(self, report):
        if self.unplugged:
            raise OSError("Gerät weg")
        assert len(report) == 34 and report[0] == 0
        self.writes += 1
        if report[1] == 16:
            self.mode = report[2]
        else:
            assert report[1] < 16
            self.dmx[report[1] * 32:report[1] * 32 + 32] = report[2:]

    def close(self):
        self.closed = True


@pytest.fixture
def device(monkeypatch):
    dev = FakeFx5()
    monkeypatch.setattr(fx5, "find_devices", lambda: [("FX5", "pfad")])
    monkeypatch.setattr(fx5, "open_port", lambda path: dev)
    return dev


def test_all_channels_arrive(device):
    out = Fx5Dmx()
    want = bytes(i % 251 for i in range(512))
    out.send(1, want)
    wait_for(lambda: device.dmx == want)
    out.send(1, b"\xff")
    wait_for(lambda: device.dmx == b"\xff" + bytes(511))
    assert device.mode == 2 and out.ok and out.status == "FX5 sendet"
    out.close()
    assert device.mode == 0 and device.closed


def test_unplug_is_noticed_without_changes(device, monkeypatch):
    monkeypatch.setattr(usb_dmx, "RETRY_SECONDS", 0.01)
    out = Fx5Dmx()
    wait_for(lambda: out.ok and device.writes > 20)
    device.unplugged = True
    wait_for(lambda: not out.ok and out.status == "Gerät weg")
    device.unplugged = False
    device.mode = None
    wait_for(lambda: out.ok and device.mode == 2)       # nach dem Einstecken neu eingerichtet
    out.close()


def test_missing_device(monkeypatch):
    monkeypatch.setattr(fx5, "find_devices", lambda: [])
    out = Fx5Dmx()
    wait_for(lambda: out.status == "kein FX5-Interface gefunden")
    out.close()
    assert not out.ok


def test_search_ignores_other_devices():
    assert all(name in fx5.DEVICES.values() for name, _ in find_devices())


def test_port_writes_reports(tmp_path):
    """Öffnen und Schreiben über das Betriebssystem, mit einer Datei statt des Geräts."""
    target = tmp_path / "gerät"
    with pytest.raises(OSError):
        fx5.open_port(target)
    target.touch()
    port = fx5.open_port(target)
    port.write(fx5.report(3, b"\x01"))
    port.write(fx5.report(4, b"\x02"))
    port.close()
    assert target.read_bytes() == b"\0\x03\x01" + bytes(31) + b"\0\x04\x02" + bytes(31)


@pytest.mark.skipif(sys.platform == "win32", reason="hidraw gibt es nur unter Linux")
def test_linux_search_and_access(tmp_path, monkeypatch):
    for n, ids in enumerate(("0003:0000046D:0000C31C", "0003:000004B4:00000F1F", "0003:000016C0:0000088B")):
        (tmp_path / f"hidraw{n}" / "device").mkdir(parents=True)
        (tmp_path / f"hidraw{n}" / "device" / "uevent").write_text(f"DRIVER=hid-generic\nHID_ID={ids}\n")
    monkeypatch.setattr(fx5, "HIDRAW", tmp_path)
    assert find_devices() == [("FX5", "/dev/hidraw2"), ("Digital Enlightenment USB-DMX", "/dev/hidraw1")]

    def denied(*args):
        raise PermissionError

    monkeypatch.setattr(os, "open", denied)
    with pytest.raises(OSError, match="udev-Regel"):
        fx5.LinuxPort("/dev/hidraw2")


def test_windows_search(monkeypatch):
    paths = [r"\\?\HID#VID_046D&PID_C31C&MI_00#7&1#{4d1e55b2-f16f-11cf-88cb-001111000030}",
             r"\\?\HID#VID_16C0&PID_088B#6&2&0&0000#{4d1e55b2-f16f-11cf-88cb-001111000030}",
             r"\\?\HID#INTC816&Col01#3&3#{4d1e55b2-f16f-11cf-88cb-001111000030}"]
    monkeypatch.setattr(fx5, "windows_interfaces", lambda guid: paths)
    monkeypatch.setattr(fx5.sys, "platform", "win32")
    assert find_devices() == [("FX5", paths[1])]


@pytest.mark.skipif(sys.platform != "win32", reason="Geräteliste von Windows")
def test_windows_lists_devices():
    disks = fx5.windows_interfaces("53f56307-b6bf-11d0-94f2-00a0c91efb8b")     # eine Festplatte gibt es immer
    assert disks and all(p.startswith("\\\\?\\") for p in disks)


def test_settings(tmp_path, device):
    with pytest.raises(settings.SettingsError) as e:
        settings.merge(load_config(tmp_path / "missing.json"), {"fx5": {"universe": 0}})
    assert e.value.field == "fx5.universe"

    async def test(app, client, path):
        body = await (await client.get("/api/settings")).json()
        assert body["fx5"] == ["FX5"] and body["outputs"]["fx5"] is None      # gefunden, aber noch aus
        await client.put("/api/settings", json={"fx5": {"enabled": True, "universe": 2}})
        for line in ('Patch Fixture 1 Type "Dimmer" Address 1.1', 'Patch Fixture 2 Type "Dimmer" Address 2.512',
                     "Fixture 1 + 2 At Full"):
            await client.post("/api/cmd", json={"cmd": line})
        await until(lambda: device.dmx == bytes(511) + b"\xff")
        assert app.output_status()["fx5"] == {"ok": True, "text": "FX5 sendet"}
        await client.put("/api/settings", json={"fx5": {"enabled": False}})
        assert device.closed and not app.outputs

    run(tmp_path, test)
