"""USB-DMX mit FTDI-Chip, gegen einen nachgebildeten Anschluss."""
import asyncio
import time
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from serial.tools import list_ports

from kellerlicht.output import usb_dmx
from kellerlicht.output.usb_dmx import UsbDmx, detect_type, find_device, pro_message
from kellerlicht.server import App, load_config


class FakePort:
    def __init__(self, reply=b""):
        self.reply, self.events, self.unplugged, self.closed = reply, [], False, False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True

    def __setattr__(self, name, value):
        if name == "baudrate":
            self.events.append(("baud", value, time.monotonic()))
        super().__setattr__(name, value)

    def reset_input_buffer(self):
        pass

    def read(self, n):
        return self.reply[:n]

    def write(self, data):
        if self.unplugged:
            raise OSError("Gerät weg")
        self.events.append(("data", bytes(data), time.monotonic()))

    def frames(self):
        return [e[1] for e in list(self.events) if e[0] == "data" and len(e[1]) > 500]


def wait_for(cond):
    end = time.monotonic() + 3
    while not cond():
        assert time.monotonic() < end, "Zeit abgelaufen"
        time.sleep(0.005)


def usb(vid, device, product=None):
    return SimpleNamespace(vid=vid, device=device, product=product)


def test_find_device(monkeypatch):
    ports = [usb(None, "COM1"), usb(0x2341, "COM2")]
    monkeypatch.setattr(list_ports, "comports", lambda: ports)
    with pytest.raises(OSError, match="kein FTDI"):
        find_device()
    ports.append(usb(0x0403, "COM3"))
    assert find_device() == "COM3"
    ports.append(usb(0x0403, "COM4", "DMX USB PRO"))
    assert find_device() == "COM4"


def test_detect_type():
    assert detect_type(FakePort()) == "open"
    received = pro_message(5, bytes(10))      # am DMX-Eingang empfangenes Paket davor
    assert detect_type(FakePort(received + pro_message(10, b"\x01\x02\x03\x04"))) == "pro"


def test_open_frame_and_timing(monkeypatch):
    port = FakePort()
    monkeypatch.setattr(usb_dmx, "open_port", lambda device: port)
    out = UsbDmx("COM3", "open")
    out.send(1, bytes([10, 20, 30]))
    want = b"\x00\x0a\x14\x1e" + bytes(509)
    wait_for(lambda: port.frames().count(want) >= 3)
    out.close()
    assert out.ok and out.status == "Open DMX an COM3" and port.closed
    ev = port.events[:len(port.events) // 4 * 4]
    for slow, zero, fast, data in zip(ev[::4], ev[1::4], ev[2::4], ev[3::4]):
        # Break als langsames Nullbyte: 9 Bit auf 0 (Norm: mindestens 92 µs), 2 Stoppbits auf 1 (mindestens 12 µs)
        assert slow[0] == "baud" and 9 / slow[1] >= 92e-6 and 2 / slow[1] >= 12e-6
        assert zero[:2] == ("data", b"\0") and fast[:2] == ("baud", 250000)
        assert fast[2] - zero[2] >= 11 / slow[1] and len(data[1]) == 513
    # Baudrate erst wieder wechseln, wenn alle 513 Slots durch die Leitung sind
    for data, slow in zip(ev[3::4], ev[4::4]):
        assert slow[2] - data[2] >= 513 * 44e-6


def test_pro_frame(monkeypatch):
    port = FakePort(pro_message(10, bytes(4)))
    monkeypatch.setattr(usb_dmx, "open_port", lambda device: port)
    out = UsbDmx("COM3")
    out.send(1, b"\xff" * 512)
    wait_for(lambda: b"\x7e\x06\x01\x02\x00" + b"\xff" * 512 + b"\xe7" in port.frames())
    out.close()
    assert out.status == "DMX USB Pro an COM3"
    assert not any(e[0] == "baud" for e in port.events)


def test_replug(monkeypatch):
    ports = [FakePort()]
    monkeypatch.setattr(usb_dmx, "RETRY_SECONDS", 0.01)
    monkeypatch.setattr(usb_dmx, "open_port", lambda device: ports[-1])
    out = UsbDmx("COM3", "open")
    wait_for(lambda: out.ok)
    ports[0].unplugged = True
    wait_for(lambda: out.status == "Gerät weg" and not out.ok)
    ports.append(FakePort())
    wait_for(lambda: out.ok and ports[1].frames())
    out.close()


def test_unknown_type():
    out = UsbDmx("COM3", "rakete")      # Tippfehler in config.json: melden, aber weiterlaufen
    wait_for(lambda: "'rakete' unbekannt" in out.status)
    out.close()
    assert not out.ok


def test_server_outputs_universe_and_status(tmp_path, monkeypatch):
    port = FakePort()
    monkeypatch.setattr(usb_dmx, "open_port", lambda device: port)

    async def go():
        cfg = load_config(tmp_path / "missing.json")
        assert not cfg["usb_dmx"]["enabled"]
        cfg["sacn"]["enabled"] = False
        cfg["usb_dmx"].update(enabled=True, device="COM3", type="open", universe=2)
        app = App(cfg, tmp_path)
        async with TestClient(TestServer(app.make_app())) as client:
            for line in ('Patch Fixture 1 Type "Dimmer" Address 1.1', 'Patch Fixture 2 Type "Dimmer" Address 2.3',
                         "Fixture 1 At 50", "Fixture 2 At Full"):
                await client.post("/api/cmd", json={"cmd": line})
            want = b"\x00\x00\x00\xff" + bytes(509)
            async with asyncio.timeout(3):
                while want not in port.frames():
                    await asyncio.sleep(0.01)
                async with client.ws_connect("/ws") as ws:
                    while (msg := await ws.receive_json())["type"] != "usb":
                        pass
            assert msg["usb"] == {"ok": True, "text": "Open DMX an COM3"}
            app.cfg["usb_dmx"]["universe"] = 5
            assert "im Universum 5 ist nichts gepatcht" in app.output_status()["usb"]["text"]
        assert port.closed

    asyncio.run(go())
