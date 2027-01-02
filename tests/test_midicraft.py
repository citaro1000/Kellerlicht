"""Midicraft-Pulte ohne Hardware: simulierte Nachrichten, Anlernen, Fader und LED-Werte."""
import asyncio
import json
import os

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_midi import make_app

from kellerlicht import midi, midicraft
from kellerlicht.engine import Show
from kellerlicht.fixtures import Library
from kellerlicht.ui_objects import MidiBinding, check_midi_key

PORT = ("pult", 0, ())


class FakePort:
    """Steht für ein angeschlossenes Pult und merkt sich die LED-Nachrichten."""
    def __init__(self, name):
        self.name, self.sent = name, []

    def read(self, timeout):
        import time
        time.sleep(0.01)
        return []

    def send(self, messages):
        self.sent += [tuple(m) for m in messages]

    def close(self):
        pass


def run(tmp_path, monkeypatch, test, devices=("MIDICRAFT Controller",)):
    ports = {}

    def open_port(name):
        ports[name] = FakePort(name)
        return ports[name]

    async def go():
        monkeypatch.setattr(midi, "_backend", lambda: ({n: n for n in devices}, open_port))
        monkeypatch.setattr(midi, "LED_SECONDS", 0.01)
        app = make_app(tmp_path)
        async with TestClient(TestServer(app.make_app())) as client:
            async def signal(kind, number, value, channel=1, spec=None):
                app.midi._received((kind, number, value, channel), spec or auto_spec(app))
                await asyncio.sleep(0.05)
            await test(app, client, signal, ports)
    asyncio.run(go())


def auto_spec(app):
    return next((s for s in app.midi.inputs if isinstance(s, tuple)), PORT)


async def enable(client, model, **kw):
    r = await client.put(f"/api/midi/pult/{model}", json={"enabled": True, "device": "auto", "channel": 0, "leds": True, **kw})
    assert r.status == 200
    await asyncio.sleep(0.05)


def test_layouts():
    count = {m: {k: sum(e[0] == k for e in els) for k in "bfpe"} for m, els in midicraft.ELEMENTS.items()}
    assert count == {"push": dict(b=30, f=0, p=0, e=0), "fade": dict(b=20, f=5, p=0, e=0), "turn": dict(b=15, f=0, p=15, e=0),
                     "mix": dict(b=15, f=5, p=5, e=0), "enc": dict(b=15, f=5, p=0, e=5), "spot": dict(b=10, f=5, p=10, e=0)}
    fade = midicraft.ELEMENTS["fade"]
    assert (fade["b1"], fade["b6"], fade["f1"], fade["b11"], fade["b20"]) == (0, 5, 10, 20, 29)
    assert set(midicraft.ELEMENTS["enc"].values()) == set(midicraft.ELEMENTS["spot"].values()) == {None}


def test_broken_config_is_repaired():
    assert midicraft.normalize("push", "kaputt") == {**midicraft.DEFAULTS, "map": {}}
    c = midicraft.normalize("push", {"enabled": True, "channel": 99, "offset": "x", "map": {"b1": "note:200", "f1": "cc:1", "b2": "cc:3"}})
    assert c == {**midicraft.DEFAULTS, "enabled": True, "map": {"b2": "cc:3"}}


def test_keys_and_functions_are_checked(tmp_path, monkeypatch):
    assert check_midi_key("push/b30") == "push/b30"
    for bad in ("push/b31", "push/f1", "pult/b1", "push/"):
        with pytest.raises(ValueError):
            check_midi_key(bad)

    async def check(app, client, signal, ports):
        for key, body, status in (("push/b1", {"kind": "executor", "ref": "201", "function": "flash"}, 200),
                                  ("push/b1", {"kind": "grandmaster"}, 400),
                                  ("push/b1", {"kind": "sequence", "ref": "1", "function": "master"}, 400),
                                  ("push/b1", {"kind": "speed", "ref": "0"}, 400),
                                  ("fade/f3", {"kind": "speed", "ref": "0", "function": "master"}, 400),
                                  ("fade/f3", {"kind": "speed", "ref": "7", "function": "master", "low": 90, "high": 90}, 400),
                                  ("fade/f3", {"kind": "speed", "ref": "7", "function": "master", "low": 60, "high": 187}, 200),
                                  ("fade/f1", {"kind": "grandmaster"}, 200),
                                  ("fade/f1", {"kind": "macro", "ref": "3"}, 400),
                                  ("fade/f1", {"kind": "sequence", "ref": "1", "function": "go"}, 400),
                                  ("fade/f2", {"kind": "sequence", "ref": "1", "function": "start"}, 200)):
            assert (await client.put(f"/api/midi/map/{key}", json=body)).status == status, (key, body)
        assert set(app.show.midi_map) == {"push/b1", "fade/f1", "fade/f2", "fade/f3"}
        app.show.save()
        assert Show(Library(tmp_path / "library"), tmp_path / "show.json").midi_map == app.show.midi_map
        saved = app.show.to_json()["midi"]                   # ohne eigenen Bereich wie bisher, sonst gälten alte Shows als geändert
        assert saved["fade/f1"] == {"kind": "grandmaster", "ref": "", "function": "go", "label": ""}
        assert (saved["fade/f3"]["low"], saved["fade/f3"]["high"]) == (60, 187)
        await client.delete("/api/midi/map/push/b1")
        assert "push/b1" not in app.show.midi_map
    run(tmp_path, monkeypatch, check)


def test_push_and_fade_on_one_port_by_channel(tmp_path, monkeypatch):
    async def check(app, client, signal, ports):
        await enable(client, "push", channel=1)
        await enable(client, "fade", channel=2)
        m = app.show.midi_map
        m["push/b1"] = MidiBinding("sequence", "1", "temp")
        m["fade/b1"] = MidiBinding("sequence", "2", "temp")
        m["fade/f1"] = MidiBinding("sequence", "1", "master")
        m["fade/f2"] = MidiBinding("sequence", "2", "start")
        m["fade/f3"] = MidiBinding("grandmaster")
        seqs = app.show.sequences
        await signal("note", 0, 127, 1)
        assert seqs[1].current == 1 and seqs[2].current is None
        await signal("note", 0, 0, 1)
        await signal("note", 0, 127, 2)
        assert seqs[1].current is None and seqs[2].current == 1
        await signal("note", 0, 0, 2)
        await signal("note", 10, 127, 2)            # Fader sendet Noten …
        assert seqs[1].master == 100
        await signal("cc", 10, 0, 2)                # … oder Controller
        assert seqs[1].master == 0
        await signal("cc", 11, 127, 2)
        assert seqs[2].current == 1 and seqs[2].master == 100
        await signal("cc", 11, 0, 2)
        assert seqs[2].current is None
        for v in range(1, 65):                      # schnelle Folge: der letzte Wert gilt
            app.midi._received(("cc", 12, v, 2), auto_spec(app))
        await asyncio.sleep(0.05)
        assert app.show.grandmaster == round(64 / 127 * 100, 1)
        assert not app.midi.held
        assert not app.midi.message()["pulte"]["push"]["warn"]
        await enable(client, "fade", channel=1)
        assert "FADE" in app.midi.message()["pulte"]["push"]["warn"]
    run(tmp_path, monkeypatch, check)


def test_fader_sets_the_tempo(tmp_path, monkeypatch):
    async def check(app, client, signal, ports):
        await enable(client, "fade")
        app.show.midi_map["fade/f1"] = MidiBinding("speed", "7", "master")
        app.show.midi_map["fade/f2"] = MidiBinding("speed", "2", "master", low=60, high=187)
        for value, bpm in ((127, 225), (0, 0), (64, 113)):
            await signal("cc", 10, value)
            assert app.show.speed(7).bpm == bpm
        await signal("cc", 11, 90)                  # bei 127 BPM Breite ist jede Stufe genau 1 BPM
        assert app.show.speed(2).bpm == 150
    run(tmp_path, monkeypatch, check)


def test_leds_follow_the_show(tmp_path, monkeypatch):
    async def check(app, client, signal, ports):
        app.show.midi_map["push/b1"] = MidiBinding("sequence", "1", "toggle")
        app.show.midi_map["push/b2"] = MidiBinding("executor", "209")       # leer
        await enable(client, "push", channel=3)
        await asyncio.sleep(0.1)
        port = ports["MIDICRAFT Controller"]
        assert port.sent[0] == (0x92, 0, 6) and (0x92, 1, 0) in port.sent and len(port.sent) == 30
        port.sent.clear()
        app.show.execute("Go Sequence 1")
        await asyncio.sleep(0.1)
        assert port.sent == [(0x92, 0, 20)]
        port.sent.clear()
        await client.put("/api/midi/pult/push", json={"enabled": True, "device": "auto", "channel": 3, "leds": False})
        assert len(port.sent) == 30 and {m[2] for m in port.sent} == {midicraft.LED_MENU}
    run(tmp_path, monkeypatch, check)


def test_note_127_is_never_sent(tmp_path, monkeypatch):
    async def check(app, client, signal, ports):
        app.midi.pulte["push"]["map"] = {"b1": "note:127", "b2": "cc:4"}
        app.midi._refresh()
        sent = app.midi.lamp_messages("push", {})
        assert 127 not in sent and len(sent) == 28
    run(tmp_path, monkeypatch, check)


def test_setup_with_one_button(tmp_path, monkeypatch):
    async def check(app, client, signal, ports):
        assert (await client.post("/api/midi/pult/fade/learn", json={"what": "setup"})).status == 400     # noch aus
        await enable(client, "fade")
        assert (await client.post("/api/midi/pult/fade/learn", json={"what": "setup"})).status == 200
        await signal("note", 120, 127, 5)           # Fader 1 läge damit über 127
        assert "passt nicht" in app.midi.message()["learn"]["text"]
        await signal("note", 30, 127, 5)
        await signal("note", 30, 0, 5)
        assert app.midi.message()["learn"] is None and not app.midi.held
        saved = json.loads((tmp_path / "config.json").read_text())["midi"]["pulte"]["fade"]
        assert (saved["channel"], saved["offset"]) == (5, 30)
        app.show.midi_map["fade/f5"] = MidiBinding("grandmaster")
        await signal("cc", 44, 0, 5)
        assert app.show.grandmaster == 0
        await client.delete("/api/midi/pult/fade/signals")
        assert app.midi.pulte["fade"]["offset"] == 0
    run(tmp_path, monkeypatch, check)


def test_learn_all_and_single(tmp_path, monkeypatch):
    async def check(app, client, signal, ports):
        await enable(client, "spot")
        assert app.midi.message()["pulte"]["spot"]["signals"] == {}
        assert (await client.post("/api/midi/pult/spot/learn", json={"what": "setup"})).status == 400
        assert (await client.post("/api/midi/pult/spot/learn", json={"what": "all"})).status == 200
        elements = list(midicraft.ELEMENTS["spot"])
        for i, element in enumerate(elements):
            assert app.midi.message()["learn"]["element"] == element
            kind = "note" if element[0] == "b" else "cc"
            for value in (100, 99):                 # Poti sendet weiter, mit Feinwert auf CC + 32
                await signal(kind, i, value)
                if kind == "cc" and i < len(elements) - 1:
                    await signal("cc", i + 32, 7)
            await signal(kind, i, 0)
        assert app.midi.message()["learn"] is None
        learned = app.midi.pulte["spot"]["map"]
        assert list(learned) == elements and learned["p1"] == "cc:0" and learned["b1"] == "note:5"
        await client.post("/api/midi/pult/spot/learn", json={"what": "b2"})
        await signal("note", 5, 127)                # bisher b1
        assert app.midi.pulte["spot"]["map"]["b2"] == "note:5" and "b1" not in app.midi.pulte["spot"]["map"]
        await client.post("/api/midi/pult/spot/learn", json={"what": "b1"})
        await client.delete("/api/midi/learn")
        assert app.midi.message()["learn"] is None
        assert (await client.post("/api/midi/pult/spot/learn", json={"what": "b99"})).status == 400
    run(tmp_path, monkeypatch, check)


def test_keyboard_settings_keep_the_pulte(tmp_path, monkeypatch):
    async def check(app, client, signal, ports):
        await enable(client, "push", channel=4)
        await client.put("/api/midi", json={"enabled": False, "device": "auto"})
        cfg = json.loads((tmp_path / "config.json").read_text())["midi"]
        assert cfg["pulte"]["push"]["channel"] == 4 and cfg["enabled"] is False
        assert app.midi.message()["pulte"]["push"]["ok"]
    run(tmp_path, monkeypatch, check)


def test_ports_are_shared_not_opened_twice(tmp_path, monkeypatch):
    async def check(app, client, signal, ports):
        name = "MIDICRAFT Controller"
        await enable(client, "push", device=name, channel=1)
        await enable(client, "fade", channel=2)
        await asyncio.sleep(0.05)
        assert [s for s in app.midi.inputs if isinstance(s, str)] == [name]
        opened = [i.status for i in app.midi.inputs.values() if i.ok]
        assert opened == [name, name + " #2"]
        app.show.midi_map["push/b1"] = MidiBinding("macro", "3")
        await signal("note", 0, 127, 1, name)
        assert app.show.programmer[2]["Dimmer"] == 50
    run(tmp_path, monkeypatch, check, ("MIDICRAFT Controller", "MIDICRAFT Controller #2"))


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="nur Linux")
def test_alsa_port_sends(tmp_path):
    fifo = tmp_path / "midi"
    os.mkfifo(fifo)
    port = midi.AlsaPort(str(fifo))
    port.send([bytes([0x90, 1, 20])])
    assert port.read(1) == [("note", 1, 20, 1)]
    port.close()


def test_fader_with_several_functions(tmp_path, monkeypatch):
    async def check(app, client, signal, ports):
        await enable(client, "fade")
        r = await client.put("/api/midi/map/fade/f1", json={"kind": "grandmaster", "more": [
            {"kind": "executor", "ref": "209", "function": "master"}, {"kind": "sequence", "ref": "2", "function": "master"}]})
        assert r.status == 200
        await signal("cc", 10, 0)
        assert app.show.grandmaster == 0 and app.show.sequences[2].master == 0
        r = await client.put("/api/midi/map/fade/f1", json={"kind": "grandmaster", "more": [{"kind": "macro", "ref": "3"}]})
        assert r.status == 400                      # ein Makro passt nicht auf einen Fader
    run(tmp_path, monkeypatch, check)
