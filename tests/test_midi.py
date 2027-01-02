import asyncio
import json
import os

import pytest
from aiohttp.test_utils import TestClient, TestServer

from kellerlicht import midi
from kellerlicht.engine import Show
from kellerlicht.fixtures import Library
from kellerlicht.midi import StreamParser
from kellerlicht.server import App, load_config
from kellerlicht.shows import fingerprint
from kellerlicht.ui_objects import MidiBinding, check_midi_key


def test_stream_parser():
    p = StreamParser()
    assert p.feed(bytes([0x90, 60, 100, 0x80, 60, 64])) == [("note", 60, 100, 1), ("note", 60, 0, 1)]
    # Running Status, Clock mitten in der Nachricht, Loslassen als Note On mit 0
    assert p.feed(bytes([0x91, 61, 0xF8, 90, 61])) == [("note", 61, 90, 2)]
    assert p.feed(bytes([0])) == [("note", 61, 0, 2)]
    # SysEx, Program Change und Pitch Bend werden übersprungen
    assert p.feed(bytes([0xF0, 1, 2, 3, 0xF7, 5, 0xC0, 7, 0xE0, 0, 64, 0xB0, 64, 127])) == [("cc", 64, 127, 1)]


def test_list_devices_runs_on_this_system():
    assert isinstance(midi.list_devices(), list)


def test_alsa_devices(tmp_path):
    for card, name, text in ((1, "midi0", "LPK25\n\nOutput 0\n  Tx bytes : 0\nInput 0\n  Rx bytes : 0\n"),
                             (2, "midi0", "LPK25\n\nInput 0\n"), (3, "midi1", "Nur Ausgang\n\nOutput 0\n")):
        (tmp_path / f"card{card}").mkdir()
        (tmp_path / f"card{card}" / name).write_text(text)
    assert list(midi._alsa_devices(tmp_path)) == ["LPK25", "LPK25 #2"]
    assert midi._alsa_devices(tmp_path)["LPK25 #2"].endswith("midiC2D0")


def test_auto_takes_only_the_lpk25(monkeypatch):
    monkeypatch.setattr(midi, "_backend", lambda: ({"Digitalpiano": 0, "LPK25 mk2": 1}, lambda d: d))
    assert midi.open_device("auto") == ("LPK25 mk2", 1)
    assert midi.open_device("Digitalpiano") == ("Digitalpiano", 0)
    monkeypatch.setattr(midi, "_backend", lambda: ({"Digitalpiano": 0}, lambda d: d))
    with pytest.raises(OSError, match="kein LPK25"):
        midi.open_device("auto")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="nur Linux")
def test_input_reads_and_reconnects(tmp_path, monkeypatch):
    import time
    fifo = tmp_path / "midi"
    os.mkfifo(fifo)
    monkeypatch.setattr(midi, "_backend", lambda: ({"LPK25": str(fifo)}, midi.AlsaPort))
    monkeypatch.setattr(midi, "RETRY_SECONDS", 0.05)
    events = []

    def wait(cond):
        end = time.monotonic() + 5
        while not cond():
            assert time.monotonic() < end
            time.sleep(0.01)

    inp = midi.MidiInput("auto", events.append)
    try:
        for note in (60, 61):           # zweite Runde: Gerät wurde ab- und wieder angesteckt
            events.clear()
            fd = os.open(fifo, os.O_RDWR)
            wait(lambda: inp.ok)
            os.write(fd, bytes([0x90, note, 100]))
            wait(lambda: ("note", note, 100, 1) in events)
            os.close(fd)
            wait(lambda: None in events)
    finally:
        inp.close()
    assert not inp._thread.is_alive()


def test_keys_and_bindings_are_checked():
    assert check_midi_key("cc:64") == "cc:64"
    for bad in ("note:128", "note:060", "pad:1", "note:"):
        with pytest.raises(ValueError):
            check_midi_key(bad)
    for bad in ({"kind": "label", "ref": "1"}, {"kind": "macro"}, {"kind": "group", "ref": "1; Clear"},
                {"kind": "preset", "ref": "4"}, {"kind": "executor", "ref": "201", "function": "boom"}):
        with pytest.raises(ValueError):
            MidiBinding(**bad)


def make_app(tmp_path) -> App:
    cfg = load_config(tmp_path / "config.json")
    cfg["sacn"]["enabled"] = cfg["updates"]["check"] = cfg["network"]["discovery"] = cfg["midi"]["enabled"] = False
    app = App(cfg, tmp_path)
    for line in ('Patch Fixture 1 Thru 2 Type "Dimmer" Address 1.1',
                 "Fixture 1 At Full", "Store Sequence 1 Cue 1", "Fixture 2 At Full", "Store Sequence 2 Cue 1",
                 "Assign Sequence 1 Executor 1.201", "Assign Sequence 2 Executor 2.201",
                 'Store Macro 3 "Fixture 2 At 50"'):
        app.show.execute(line)
    return app


def test_binding_saved_with_show(tmp_path):
    app = make_app(tmp_path)
    before = fingerprint(app.show.to_json())
    assert "midi" not in app.show.to_json()
    app.show.midi_map["note:60"] = MidiBinding("executor", "201", "flash")
    assert fingerprint(app.show.to_json()) != before
    app.show.save()
    assert Show(Library(tmp_path / "library"), tmp_path / "show.json").midi_map == app.show.midi_map


def run(tmp_path, test):
    async def go():
        app = make_app(tmp_path)
        async with TestClient(TestServer(app.make_app())) as client:
            async def key(name, down):
                app.midi._received((*name, 100 if down else 0, 1))
                await asyncio.sleep(0.05)
            await test(app, client, key)
    asyncio.run(go())


def test_flash_ends_on_its_own_sequence_after_page_change(tmp_path):
    async def check(app, client, key):
        r = await client.put("/api/midi/map/note:60", json={"kind": "executor", "ref": "201", "function": "flash"})
        assert r.status == 200
        await key(("note", 60), True)
        assert app.show.sequences[1].flash
        app.show.execute("Page 2")
        await key(("note", 60), False)
        assert not app.show.sequences[1].flash and app.show.sequences[1].current is None
        assert app.show.sequences[2].current is None
    run(tmp_path, check)


def test_temp_on_sequence(tmp_path):
    async def check(app, client, key):
        r = await client.put("/api/midi/map/note:60", json={"kind": "sequence", "ref": "2", "function": "temp"})
        assert r.status == 200
        seq = app.show.sequences[2]
        for _ in range(2):
            await key(("note", 60), True)
            assert seq.current == 1
            await key(("note", 60), False)
            assert seq.current is None
        app.show.midi_map["note:61"] = MidiBinding("sequence", "2")     # ältere Belegung ohne Funktion: Go+
        await key(("note", 61), True)
        await key(("note", 61), False)
        assert seq.current == 1
        app.show.midi_map["note:62"] = MidiBinding("sequence", "9", "temp")
        await key(("note", 62), True)
        assert 9 not in app.show.sequences
    run(tmp_path, check)


def test_unplug_releases_held_keys(tmp_path):
    async def check(app, client, key):
        app.show.midi_map["note:60"] = MidiBinding("executor", "201", "temp")
        await key(("note", 60), True)
        assert app.show.sequences[1].current == 1
        app.midi._received(None)
        await asyncio.sleep(0.05)
        assert app.show.sequences[1].current is None and not app.midi.held
    run(tmp_path, check)


def test_macro_sustain_and_errors(tmp_path):
    async def check(app, client, key):
        app.show.midi_map["cc:64"] = MidiBinding("macro", "3")
        app.show.midi_map["note:61"] = MidiBinding("executor", "209", "go")
        await key(("cc", 64), True)
        assert app.show.programmer[2]["Dimmer"] == 50
        app.show.execute("ClearAll")
        await key(("cc", 64), True)                 # gleicher Regler noch oben: nicht noch einmal
        assert not app.show.programmer
        ws = await client.ws_connect("/ws")
        await key(("note", 61), True)               # leerer Executor: Meldung statt Absturz
        found = False
        while not found:
            m = json.loads((await ws.receive(timeout=2)).data)
            found = m["type"] == "result" and not m["ok"] and "leer" in m["msg"]
        await ws.send_json({"midi_key": {"key": "cc:64", "down": False}})
        await ws.send_json({"midi_key": {"key": "cc:64", "down": True}})
        await asyncio.sleep(0.1)
        assert app.show.programmer[2]["Dimmer"] == 50
        await ws.close()
    run(tmp_path, check)


def test_api(tmp_path):
    async def check(app, client, key):
        assert (await client.put("/api/midi/map/note:200", json={"kind": "macro", "ref": "1"})).status == 400
        assert (await client.put("/api/midi/map/note:60", json={"kind": "macro", "ref": ""})).status == 400
        await client.put("/api/midi/map/note:60", json={"kind": "macro", "ref": "3"})
        assert (await (await client.get("/api/ui")).json())["midi"]["note:60"]["ref"] == "3"
        await client.delete("/api/midi/map/note:60")
        assert not app.show.midi_map
        assert (await client.put("/api/midi", json={"enabled": "ja", "device": "auto"})).status == 400
        r = await (await client.put("/api/midi", json={"enabled": True, "device": "Gibt es nicht"})).json()
        assert r["ok"] and r["device"] == "Gibt es nicht"
        assert json.loads((tmp_path / "config.json").read_text())["midi"]["device"] == "Gibt es nicht"
        await asyncio.sleep(0.1)
        assert "nicht gefunden" in app.midi.message()["midi"]["text"]
        await client.put("/api/midi", json={"enabled": False, "device": "auto"})
        assert app.midi.message()["midi"] is None
    run(tmp_path, check)


def test_several_functions_on_one_key(tmp_path):
    async def check(app, client, key):
        show = app.show
        r = await client.put("/api/midi/map/note:60", json={"kind": "sequence", "ref": "1", "function": "flash", "more": [
            {"kind": "executor", "ref": "209"},                 # leer: hält die übrigen nicht auf
            {"kind": "sequence", "ref": "2", "function": "temp"}, {"kind": "command", "ref": "Fixture 1 At 30"}]})
        assert r.status == 200
        show.save()
        assert Show(Library(tmp_path / "library"), tmp_path / "show.json").midi_map == show.midi_map
        await key(("note", 60), True)
        assert show.sequences[1].flash and show.sequences[2].current == 1 and show.programmer[1]["Dimmer"] == 30
        del show.midi_map["note:60"]                            # Loslassen gilt trotzdem beiden Sequenzen
        await key(("note", 60), False)
        assert not show.sequences[1].flash and show.sequences[2].current is None and not app.midi.held
        one = {"kind": "macro", "ref": "3"}
        for more in ([{"kind": "macro"}], [{"kind": "grandmaster"}], [{**one, "more": [one]}], [one] * 20, "x", ["x"]):
            assert (await client.put("/api/midi/map/note:60", json={**one, "more": more})).status == 400, more
        await client.put("/api/midi/map/note:60", json=one)     # ohne weitere Funktion gespeichert wie bisher
        assert show.to_json()["midi"]["note:60"] == {"kind": "macro", "ref": "3", "function": "go", "label": ""}
    run(tmp_path, check)


def test_goto_cue(tmp_path):
    async def check(app, client, key):
        show = app.show
        for n in ("2", "2.5"):
            show.execute("Fixture 1 At Full")
            show.execute(f"Store Sequence 1 Cue {n}")
        goto = {"kind": "sequence", "ref": "1", "function": "goto"}
        for bad in ({}, {"cue": "x"}, {"cue": "1;2"}):
            assert (await client.put("/api/midi/map/note:60", json={**goto, **bad})).status == 400
        assert (await client.put("/api/midi/map/fade/f1", json={**goto, "cue": "2"})).status == 400      # nicht auf Fader
        r = await client.put("/api/midi/map/note:60", json={**goto, "cue": "2.5", "more": [
            {"kind": "sequence", "ref": "2", "function": "goto", "cue": "9"},                            # gibt es nicht
            {"kind": "executor", "ref": "201", "function": "goto", "cue": "2"}]})
        assert r.status == 200
        for _ in range(2):                          # immer dieselbe Cue, Loslassen ändert nichts
            await key(("note", 60), True)
            await key(("note", 60), False)
            assert show.sequences[1].current == 2 and show.sequences[2].current is None
        saved = show.to_json()["midi"]["note:60"]
        assert saved["cue"] == "2.5" and saved["more"][1]["cue"] == "2"
        show.save()
        assert Show(Library(tmp_path / "library"), tmp_path / "show.json").midi_map == show.midi_map
        show.midi_map["push/b1"] = MidiBinding("sequence", "1", "goto", cue="2.5")
        show.midi_map["push/b2"] = MidiBinding("sequence", "1", "goto", cue="2")
        assert (app.midi._lamp("push/b1"), app.midi._lamp("push/b2")) == (6, 20)     # hell nur bei der eigenen Cue
    run(tmp_path, check)


def test_key_overwrites_a_preset(tmp_path):
    async def check(app, client, key):
        show = app.show
        for line in ("ClearAll", "Fixture 1 At 20", "Store Preset 1.1", "ClearAll", "Fixture 1 At 70", "Store Preset 1.2"):
            show.execute(line)
        one = {"kind": "overwrite", "ref": "1.2", "source": "1.1"}
        for bad in ({"source": ""}, {"source": "1.2"}, {"source": "4.1"}, {"ref": ""}):
            assert (await client.put("/api/midi/map/note:60", json={**one, **bad})).status == 400, bad
        assert (await client.put("/api/midi/map/fade/f1", json=one)).status == 400             # nicht auf Fader
        r = await client.put("/api/midi/map/note:60", json={"kind": "command", "ref": "Fixture 1 At 30", "more": [
            {**one, "source": "1.9"}, one]})                         # eine fehlende Quelle hält die übrigen nicht auf
        assert r.status == 200
        show.midi_map["push/b1"] = MidiBinding("overwrite", "1.2", source="1.1")
        assert app.midi._lamp("push/b1") == 8
        await key(("note", 60), True)
        await key(("note", 60), False)
        assert show.presets[1, 2].values[1]["Dimmer"] == 20 and not show.programmer and not show.selection
        assert app.midi._lamp("push/b1") == 22
        show.save()
        assert Show(Library(tmp_path / "library"), tmp_path / "show.json").midi_map == show.midi_map
    run(tmp_path, check)


def test_tap_tempo(tmp_path):
    async def check(app, client, key):
        r = await client.put("/api/midi/map/note:60", json={"kind": "speed", "ref": "7", "more": [{"kind": "speed", "ref": "8"}]})
        assert r.status == 200
        before = app.show.speed(7).bpm
        # verspätet verarbeitet, es zählt der Zeitpunkt des Drückens. Loslassen zählt nicht
        for i, (down, at) in enumerate(((True, 1000.0), (False, 1000.1), (True, 1000.4), (False, 1000.6))):
            await app.midi._handle("note:60", down, None, at)
            assert i >= 2 or app.show.speed(7).bpm == before        # erst ab dem zweiten Mal
        assert app.show.speed(7).bpm == app.show.speed(8).bpm == 150
        app.show.midi_map["push/b1"] = MidiBinding("speed", "7")
        assert app.midi._lamp("push/b1") == 13
    run(tmp_path, check)
