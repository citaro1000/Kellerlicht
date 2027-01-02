import asyncio
import json
import re
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from kellerlicht.engine import Phaser, Preset, Show
from kellerlicht.fixtures import Channel, FixtureType, Library, Mode
from kellerlicht.parser import ParseError
from kellerlicht.server import App, load_config
from kellerlicht.shows import fingerprint
from kellerlicht.ui_objects import Panel, PanelElement, PanelPage


def make_app(tmp_path) -> App:
    cfg = load_config(tmp_path / "config.json")
    cfg["sacn"]["enabled"] = cfg["updates"]["check"] = cfg["network"]["discovery"] = cfg["midi"]["enabled"] = False
    app = App(cfg, tmp_path)
    for line in ('Patch Fixture 1 Thru 2 Type "Dimmer" Address 1.1',
                 "Fixture 1 At Full", "Store Sequence 1 Cue 1 Fade 2", "Fixture 2 At Full", "Store Sequence 2 Cue 1 Fade 2",
                 'Store Macro 3 "Fixture 2 At 50"'):
        app.show.execute(line)
    return app


def button(n, **kw):
    return {"id": n, "kind": "button", "action": "sequence", "ref": "1", **kw}


def test_validation_and_clamping():
    p = Panel.from_dict({"width": 1000, "height": 500, "elements": [button(1, x=990, y=-5, w=300, h=9999)]})
    e = p.elements[0]
    assert (e.x, e.y, e.w, e.h) == (700, 0, 300, 500)
    for bad in ({"kind": "rakete"}, {"action": "grandmaster"}, {"ref": "1; Clear"}, {"function": "boom"},
                {"extras": [{"ref": "1; Clear", "function": "off"}]}, {"extras": [{"ref": "1", "function": "boom"}]},
                {"color": "red"}, {"x": float("nan")}, {"unbekannt": 1}):
        with pytest.raises((ValueError, TypeError)):
            Panel.from_dict({"elements": [{**button(1), **bad}]})
    with pytest.raises(ValueError, match="doppelt"):
        Panel.from_dict({"elements": [button(1), button(1)]})


def test_saved_with_show(tmp_path):
    app = make_app(tmp_path)
    before = fingerprint(app.show.to_json())
    assert "panel" not in app.show.to_json()          # ältere Shows gelten nach dem Update nicht als geändert
    app.show.panel = Panel("Keller", pages=[PanelPage(1, "Bar", [PanelElement(1, "text", label="Hallo")]), PanelPage(2)])
    assert fingerprint(app.show.to_json()) != before
    app.show.save()
    assert Show(Library(tmp_path / "library"), tmp_path / "show.json").panel == app.show.panel


def test_solo_crossfades(tmp_path):
    show = make_app(tmp_path).show
    show.execute("Go Sequence 1")
    show.sequences[1].fade_time = 0
    show.press_solo(2, "toggle", {1, 2})
    t = show.sequences[2].fade_start
    assert show.sequences[1].current is None
    half, end = show.render(t + 1)[1], show.render(t + 3)[1]
    assert 126 <= half[0] <= 129 and 126 <= half[1] <= 129
    assert (end[0], end[1]) == (0, 255)
    show.execute("Go Sequence 1")
    show.press_solo(2, "toggle", {1, 2})              # ausschalten lässt die anderen in Ruhe
    assert show.sequences[1].current == 1 and show.sequences[2].current is None


def test_fader_starts_and_stops(tmp_path):
    show = make_app(tmp_path).show
    show.fade_sequence(1, 40)
    assert show.render()[1][0] == 102                 # sofort, ohne Fade der Cue
    show.fade_sequence(1, 0)
    assert show.render()[1][0] == 0
    show.execute("Go Sequence 1")
    assert show.sequences[1].master == 100            # Start per Taste bleibt nicht dunkel


def run(tmp_path, elements, test):
    async def go():
        app = make_app(tmp_path)
        async with TestClient(TestServer(app.make_app())) as client:
            r = await client.put("/api/panel", json={"title": "Keller", "elements": elements})
            assert r.status == 200
            ws = await client.ws_connect("/bedienung/ws")

            async def until(cond):
                while True:
                    m = json.loads((await ws.receive(timeout=3)).data)
                    if cond(m):
                        return m
            await test(app, client, ws, until)
    asyncio.run(go())


def test_page_and_messages(tmp_path):
    async def check(app, client, ws, until):
        page = await client.get("/bedienung")
        assert page.headers["Cache-Control"] == "no-cache" and "panel.js?v=" in await page.text()
        m = await until(lambda m: m["type"] == "page")
        assert m["title"] == "Keller" and "Tippe" in m["help"]
        assert [e["label"] for e in m["pages"][0]["elements"]] == ["Sequenz 1", "Makro 3", "Makro 9"]
        assert "ref" not in m["pages"][0]["elements"][0]          # Gäste sehen keine Befehle
        m = await until(lambda m: m["type"] == "state")
        assert m["elements"] == {"1": {"on": False}, "2": {}, "3": {"off": True}}
        assert "kein Ausgang" in m["warnings"][0]["text"]
        await ws.send_json({"press": {"id": 1, "down": True}})
        await until(lambda m: m["type"] == "state" and m["elements"]["1"] == {"on": True})
        await ws.send_json({"press": {"id": 2, "down": True}})
        await ws.send_json({"press": {"id": 3, "down": True}})
        assert "nicht belegt" in (await until(lambda m: m["type"] == "error"))["text"]
        assert app.show.programmer[2]["Dimmer"] == 50
        await client.put("/api/panel", json={"title": "Neu"})
        assert (await until(lambda m: m["type"] == "page"))["title"] == "Neu"
        assert (await client.put("/api/panel", json={"elements": [{"id": 1, "kind": "x"}]})).status == 400
        assert (await client.put("/api/panel", json=[1])).status == 400
    run(tmp_path, [button(1), button(2, action="macro", ref="3"), button(3, action="macro", ref="9")], check)


def test_guest_socket_ignores_everything_else(tmp_path):
    async def check(app, client, ws, until):
        for msg in ("kein json", "[1]", "5", '{"cmd": "Delete Sequence 1"}', '{"press": 1}', '{"press": {"id": 99, "down": true}}',
                    '{"fader": {"id": 1, "value": 10}}', '{"fader": {"id": 2, "value": "x"}}', '{"fader": {"id": 2, "value": NaN}}'):
            await ws.send_str(msg)
        await ws.send_json({"fader": {"id": 2, "value": 500}})
        await ws.send_json({"fader": {"id": 2, "value": 30}})
        await until(lambda m: m["type"] == "state" and m["elements"]["2"] == {"value": 30})
        assert app.show.grandmaster == 30 and 1 in app.show.sequences
    run(tmp_path, [button(1), {"id": 2, "kind": "fader", "action": "grandmaster"}], check)


def test_disconnect_releases_held_button(tmp_path):
    async def check(app, client, ws, until):
        await ws.send_json({"press": {"id": 1, "down": True}})
        await until(lambda m: m["type"] == "state" and m["elements"]["1"] == {"on": True})
        assert app.show.sequences[1].flash
        await ws.close()
        await asyncio.sleep(0.05)
        assert not app.show.sequences[1].flash and app.show.sequences[1].current is None
        assert not app.panel.clients
    run(tmp_path, [button(1, function="flash")], check)


def test_missing_interface_is_a_warning(tmp_path):
    app = make_app(tmp_path)
    app.output_status = lambda: {"sacn": {"ok": True, "text": "sendet"}, "uart": None,
                                 "usb": {"ok": False, "text": "kein FTDI-Interface gefunden"}}
    w = app.panel.warnings()
    assert len(w) == 1 and "USB-DMX-Interface" in w[0]["text"] and w[0]["detail"] == "kein FTDI-Interface gefunden"
    app.output_status = lambda: {"usb": {"ok": False, "text": "wird gesucht"}}
    assert app.panel.warnings() == []


def test_guest_page_runs_on_old_browsers():
    """Alte iPads (iOS 9 bis 14): keine neue Syntax und nichts aus dem DOM, das dort fehlt."""
    static = Path(__file__).parent.parent / "kellerlicht" / "web" / "static"
    new = (r"=>|`|\b(?:let|const|class|async|await)\s|\.\.\.|\?\.|\?\?"
           r"|\.(?:replaceChildren|append|prepend|(?<!classList\.)remove|closest|matches|toggle|dataset|includes|padStart)\b|new (?:Map|Set)\b")
    for name in ("panel.js", "panel-view.js", "fullscreen.js"):
        code = re.sub(r"//.*", "", (static / name).read_text(encoding="utf-8").replace("ws://", "").replace("wss://", ""))
        assert re.findall(new, code) == [], name


def test_websockets_are_not_compressed(tmp_path):
    async def check():
        app = make_app(tmp_path)
        async with TestClient(TestServer(app.make_app())) as client:
            for path in ("/bedienung/ws", "/ws"):
                ws = await client.ws_connect(path, compress=15)
                assert not ws.compress, path
                await ws.close()
    asyncio.run(check())


def test_show_from_v07_keeps_its_page_and_fingerprint(tmp_path):
    app = make_app(tmp_path)
    old = {"title": "Keller", "help": "", "width": 1600, "height": 900, "elements": [
        {"id": 1, "kind": "button", "x": 40, "y": 40, "w": 300, "h": 180, "action": "sequence", "ref": "1", "function": "toggle",
         "solo": False, "autostart": True, "label": "", "color": "", "size": 36, "align": "center"}]}
    data = {**app.show.to_json(), "panel": old}
    app.show.load_data(data)
    assert len(app.show.panel.pages) == 1 and app.show.panel.elements[0].ref == "1"
    assert fingerprint(app.show.to_json()) == fingerprint(data)
    for bad in ({"pages": [{"id": 1}, {"id": 1}]}, {"pages": [{"id": 1, "elements": [button(1)]}, {"id": 2, "elements": [button(1)]}]},
                {"elements": [button(1, feedback="Seq 1")]}, {"elements": [{"id": 1, "kind": "color", "action": "preset", "ref": "1.1"}]}):
        with pytest.raises(ValueError):
            Panel.from_dict(bad)


def color_show(tmp_path, *lines):
    show = Show(Library(tmp_path / "lib"), tmp_path / "color.json")
    for line in ('Patch Fixture 1 Thru 2 Type "RGB Par" Address 1.1', 'Patch Fixture 3 Type "RGBW Par" Address 1.101',
                 "Fixture 1 Thru 3 At Full", 'Attribute "ColorAdd_R" At 100', 'Attribute "ColorAdd_G" At 0',
                 'Attribute "ColorAdd_B" At 0', "Store Preset 4.1 Label \"Bar\"", "ClearAll", *lines):
        show.execute(line)
    return show


def test_color_goes_into_preset_and_cues(tmp_path):
    show = color_show(tmp_path, "Fixture 1 Thru 3 At Full", "Fixture 1 Thru 3 At Preset 4.1", "Store Sequence 1 Cue 1",
                      "Fixture 1 At Full", "Fixture 1 At Preset 4.1", 'Fixture 1 Attribute "ColorAdd_R" At 30', "Store Sequence 2 Cue 1",
                      "Go Sequence 1")
    assert show.preset_color(1) == "#ff0000"
    show.set_preset_color(1, "#4080ff")
    assert show.preset_color(1) == "#4080ff"
    assert list(show.render()[1][:3]) == [0x40, 0x80, 0xFF]
    w = show.render()[1]
    assert [w[101] + w[104], w[102] + w[104], w[103] + w[104]] == [0x40, 0x80, 0xFF]   # Weißanteil liegt auf W
    assert show.sequences[2].cues[1].values[1]["ColorAdd_R"] == 30                     # eigener Wert folgt nicht
    show.save()
    again = Show(show.library, tmp_path / "color.json")
    again.set_preset_color(1, "#00ff00")
    assert again.sequences[1].cues[1].values[1]["ColorAdd_G"] == 100


def test_overwritten_cue_no_longer_follows(tmp_path):
    show = color_show(tmp_path, "Fixture 1 Thru 2 At Preset 4.1", "Store Sequence 1 Cue 1",
                      'Fixture 1 Attribute "ColorAdd_R" At 30', "Store Sequence 1 Cue 1")
    show.set_preset_color(1, "#00ff00")
    values = show.sequences[1].cues[1].values
    assert values[1]["ColorAdd_R"] == 30 and values[2]["ColorAdd_R"] == 0


def test_color_reaches_programmer(tmp_path):
    show = color_show(tmp_path, "Fixture 1 Thru 2 At Preset 4.1", 'Fixture 2 Attribute "ColorAdd_R" At 30')
    show.set_preset_color(1, "#00ff00")
    assert show.programmer[1]["ColorAdd_G"] == 100 and show.programmer[2]["ColorAdd_R"] == 30


def test_old_cues_can_be_linked(tmp_path):
    show = color_show(tmp_path, "Fixture 1 Thru 2 At Preset 4.1", "Store Sequence 1 Cue 1")
    show.sequences[1].cues[1].links = []              # so wie vor diesem Update gespeichert
    assert show.preset_cues((4, 1)) == {"linked": 0, "similar": 1}
    assert show.preset_cues((4, 1), link=True) == {"linked": 1, "similar": 0}
    show.set_preset_color(1, "#0000ff")
    assert show.sequences[1].cues[1].values[2]["ColorAdd_B"] == 100
    assert show.preset_cues((4, 1)) == {"linked": 1, "similar": 0}


def test_new_preset_takes_all_color_lamps(tmp_path):
    show = color_show(tmp_path, 'Patch Fixture 9 Type "Dimmer" Address 1.200')
    show.set_preset_color(7, "#ffffff")
    assert sorted(show.presets[(4, 7)].values) == [1, 2, 3] and show.preset_color(7) == "#ffffff"


def test_color_wheel_takes_nearest_color(tmp_path):
    """Geräte mit Farbrad mischen nicht. Welche Stellung welche Farbe ist, zeigen die übrigen Color-Presets."""
    lib = Library(tmp_path / "lib")
    lib.types["spot"] = FixtureType("Spot", modes=[Mode("8CH", [Channel("Color1", [1]), Channel("Dimmer", [2])])])
    show = Show(lib, tmp_path / "wheel.json")
    for line in ('Patch Fixture 1 Thru 2 Type "RGB Par" Address 1.1', 'Patch Fixture 11 Thru 12 Type "Spot" Address 1.101'):
        show.execute(line)
    def store(number, rgb, wheel):
        for fid, attrs in ((1, zip(("ColorAdd_R", "ColorAdd_G", "ColorAdd_B"), rgb)), (11, [("Color1", wheel)])):
            for attr, v in attrs:
                show.execute(f'Fixture {fid} Attribute "{attr}" At {v}')
        show.execute("Fixture 1 + 11")
        show.execute(f"Store Preset 4.{number}")
        show.execute("ClearAll")
        show.presets[(4, number)].universal = True
    store(101, (100, 100, 100), 0)
    show.set_preset_color(101, "#ff0000")
    assert show.presets[(4, 101)].values[11] == {"Color1": 0}            # noch kein Preset kennt das Farbrad
    for args in ((1, (100, 100, 100), 0), (2, (100, 0, 0), 4), (3, (0, 100, 0), 10), (4, (0, 0, 100), 14),
                 (5, (60, 0, 100), 0), (6, (100, 100, 0), 18)):          # 5: UV hat das Rad nicht, dort steht es auf offen
        store(*args)
    for line in ("Fixture 1 + 2 + 11 + 12 At Preset 4.101", "Fixture 11 Thru 12 At Full", "Store Sequence 1 Cue 1", "ClearAll", "Go Sequence 1"):
        show.execute(line)
    for color, wheel in (("#ff0000", 4), ("#800000", 4), ("#00e020", 10), ("#6000ff", 14), ("#ffffff", 0), ("#fff000", 18)):
        show.set_preset_color(101, color)
        vals = show.current_values()
        assert vals[11]["Color1"] == vals[12]["Color1"] == wheel, color
        assert show.preset_color(101) == color
        assert show.render()[1][100] == show.render()[1][102] == round(wheel * 2.55)
    show.set_preset_color(101, "#000000")
    assert show.current_values()[11]["Color1"] == 18                     # Schwarz macht der Dimmer


def test_groupmaster(tmp_path):
    show = make_app(tmp_path).show
    for line in ("Fixture 1", "Store Group 1", "Fixture 1 + 2", "Store Group 2", "Fixture 1 Thru 2 At Full"):
        show.execute(line)
    before = show.to_json()
    show.execute("FaderMaster Group 1 At 50")
    assert list(show.render()[1][:2]) == [128, 255]
    show.groups[2].master = 50
    assert list(show.render()[1][:2]) == [64, 128]
    assert fingerprint(before) == fingerprint(show.to_json())       # Faderstellung ist keine Änderung der Show
    show.save()
    assert Show(show.library, show.show_file).groups[1].master == 50
    show.execute("Fixture 2")
    show.execute("Store Group 1")
    assert show.groups[1].master == 50


def test_feedback_color_and_group_over_socket(tmp_path):
    async def check(app, client, ws, until):
        app.show.execute('Patch Fixture 5 Type "RGB Par" Address 1.50')
        m = await until(lambda m: m["type"] == "state")
        assert m["elements"]["1"] == m["elements"]["2"] == m["elements"]["3"] == {"on": False}
        app.show.execute("Go Sequence 2")             # von woanders gestartet
        m = await until(lambda m: m["type"] == "state" and m["elements"]["1"]["on"])
        assert m["elements"]["2"] == {"on": True} and m["elements"]["3"] == {"on": False}
        await ws.send_json({"fader": {"id": 4, "value": 25}})
        await until(lambda m: m["type"] == "state" and m["elements"]["4"] == {"value": 25})
        assert app.show.groups[1].master == 25
        for value in ("rot", None, "#12345"):
            await ws.send_json({"color": {"id": 5, "value": value}})
            await until(lambda m: m["type"] == "color_done")
        await ws.send_json({"color": {"id": 5, "value": "#ff8000", "done": True}})
        await until(lambda m: m["type"] == "state" and m["elements"]["5"] == {"value": "#ff8000", "colors": ["#ff8000"]})
        assert "4, \"number\": 3" in (tmp_path / "show.json").read_text().replace("\n", "").replace("   ", " ").replace("  ", " ")
        assert (await (await client.get("/api/presets/4.3/cues")).json())["linked"] == 0
        assert (await client.get("/api/presets/1.3/cues")).status == 400
    app_elements = [button(1, action="macro", ref="3", feedback="2"), button(2, action="alloff", ref="", feedback="2:1"),
                    button(3, action="alloff", ref="", feedback="2:5"),
                    {"id": 4, "kind": "fader", "action": "group", "ref": "1"}, {"id": 5, "kind": "color", "action": "preset", "ref": "4.3"}]

    async def with_group(app, client, ws, until):
        app.show.execute("Fixture 1")
        app.show.execute("Store Group 1")
        await check(app, client, ws, until)
    run(tmp_path, app_elements, with_group)


def test_tap_tempo_button(tmp_path):
    async def check(app, client, ws, until):
        app.show.execute('Label SpeedMaster 2 "Musik"')
        m = await until(lambda m: m["type"] == "state" and "bpm" in m["elements"]["1"])
        assert m["elements"] == {"1": {"bpm": 60, "beat0": 0}, "2": {"off": True}}
        for gap in (None, 500, 500):
            await ws.send_json({"press": {"id": 1, "down": True, **({"gap": gap} if gap else {})}})
            await ws.send_json({"press": {"id": 1, "down": False}})
        await until(lambda m: m["type"] == "state" and m["elements"]["1"]["bpm"] == 120)
        await ws.send_json({"press": {"id": 1, "down": True, "gap": "x"}})       # Unsinn darf die Verbindung nicht beenden
        main = await client.ws_connect("/ws")
        await main.send_json({"speed_tap": {"number": 2, "gap": 400}})
        await until(lambda m: m["type"] == "state" and m["elements"]["1"]["bpm"] > 120)
        assert app.show.panel.elements[0].action == "speed"
    run(tmp_path, [button(1, action="speed", ref="2"), button(2, action="speed", ref="")], check)


def test_button_switches_other_sequences(tmp_path):
    def extra(ref, fn):
        return {"ref": str(ref), "function": fn}

    elements = [button(1, extras=[extra(2, "off"), extra(9, "off"), extra(1, "off")]), button(2, ref="2"),
                button(3, ref="1", function="temp", extras=[extra(2, "on")]),
                {"id": 4, "kind": "button", "action": "command", "ref": "Off Sequence 1", "extras": [extra(2, "toggle")]},
                button(5, solo=True, extras=[extra(2, "on")])]

    async def check(app, client, ws, until):
        show = app.show
        held = {}

        async def tap(n):
            await app.panel._press(held, n, True)
            await app.panel._press(held, n, False)
            return tuple(show.sequences[i].current is not None for i in (1, 2))
        assert await tap(2) == (False, True)
        assert await tap(1) == (True, False)               # schaltet 2 aus, fehlende und eigene Sequenz stören nicht
        show.execute("Go Sequence 2")
        assert await tap(1) == (False, True)               # Ausschalten lässt die andere in Ruhe
        start = show.sequences[2].fade_start
        assert await tap(3) == (False, True)
        assert await tap(5) == (True, True) and show.sequences[2].fade_start == start      # läuft ohne Neustart weiter
        assert await tap(4) == (False, False)
        saved = show.to_json()["panel"]["elements"]
        assert saved[3]["extras"] == [extra(2, "toggle")] and "extras" not in saved[1]
    run(tmp_path, elements, check)


def test_dropdown_and_fixed_cue(tmp_path):
    elements = [{"id": 1, "kind": "select", "action": "sequence", "ref": "5"}, button(2, ref="5", cue="2"),
                button(3, ref="5", cue="2.5", function="go", extras=[{"ref": "1", "function": "off"}]),
                button(4, ref="5", cue="9"), button(5, ref="6", extras=[{"ref": "7", "function": "off"}]),
                {"id": 6, "kind": "select", "action": "sequence", "ref": "7"}]

    async def check(app, client, ws, until):
        show = app.show
        for line in ('Store Sequence 5 Cue 1 Label "Weiß"', "Store Sequence 5 Cue 2", "Store Sequence 5 Cue 2.5", "Store Sequence 6 Cue 1"):
            show.execute("Fixture 1 At Full")
            show.execute(line)

        async def act(msg):
            await ws.send_json(msg)
            await app.panel._act({}, {})
            await asyncio.sleep(0.05)
            return app.panel._element_state(app.panel._element(1, "select")), show.sequences[5].current
        page = json.loads(app.panel.messages()["page"])
        assert page["pages"][0]["elements"][0]["options"] == [
            ["", "Aus", ""], ["1", "Weiß", ""], ["2", "Cue 2", ""], ["2.5", "Cue 2.5", ""]]
        assert page["pages"][0]["elements"][1]["label"] == "Cue 2"
        assert await act({"select": {"id": 1, "value": "2.5"}}) == ({"on": True, "value": "2.5"}, 2.5)
        assert await act({"select": {"id": 1, "value": "9"}}) == ({"on": True, "value": "2.5"}, 2.5)      # gibt es nicht
        assert await act({"select": {"id": 1, "value": ""}}) == ({"on": False, "value": ""}, None)
        tap = [{"press": {"id": 2, "down": d}} for d in (True, False)]
        state = lambda n: app.panel._element_state(app.panel._element(n, "button"))
        await act(tap[0])
        assert (await act(tap[1]))[1] == 2 and state(2) == {"on": True} and state(3) == {"on": False}
        show.execute("Goto Cue 1 Sequence 5")
        await act(tap[0])
        assert (await act(tap[1]))[1] == 2                 # andere Cue läuft: wechseln, nicht ausschalten
        await act(tap[0])
        assert (await act(tap[1]))[1] is None
        show.execute("Go Sequence 1")
        assert (await act({"press": {"id": 3, "down": True}}))[1] == 2.5 and show.sequences[1].current is None
        assert state(4) == {"off": True}
        saved = show.to_json()["panel"]["elements"]
        assert saved[1]["cue"] == "2" and "cue" not in saved[0]
    run(tmp_path, elements, check)


def test_dropdown_on_switch_uses_its_off_cue(tmp_path):
    """Umschalter aus grandMA3 setzen Variablen. „Aus“ muss ihre Cue „Off“ starten, sonst bliebe die Gruppe gewählt."""
    app = make_app(tmp_path)
    show = app.show
    show.execute("Fixture 1 At Full")
    show.execute("Store Sequence 7 Cue 1")
    show.execute("Fixture 1 At Full")
    show.execute("Store Sequence 7 Cue 2")
    for n, label, value in ((1, "Wahl Off", "0"), (2, "Wahl An", "1")):
        c = show.sequences[7].cues[n]
        c.values, c.phasers, c.label, c.command = {}, {}, label, f'SetGlobalVariable "Wahl" "{value}"'
    show.panel = Panel.from_dict({"elements": [{"id": 1, "kind": "select", "action": "sequence", "ref": "7"}]})
    e = show.panel.elements[0]
    assert app.panel._options(e)["options"] == [["", "Aus", ""], ["2", "Wahl An", ""]]
    show.choose_cue(7, 2)
    assert app.panel._element_state(e) == {"on": True, "value": "2"}
    show.choose_cue(7, None)
    assert list(show.variables.values()) == ["0"] and app.panel._element_state(e) == {"on": False, "value": ""}


def test_color_field_shows_what_the_preset_holds(tmp_path):
    show = color_show(tmp_path, 'Fixture 1 Thru 3 Attribute "ColorAdd_B" At 100', "Store Preset 4.2", "ClearAll")
    assert show.preset_colors(1) == ["#ff0000"] and show.preset_colors(2) == ["#0000ff"] and show.preset_colors(9) == []
    show.execute("Copy Preset 4.2 At 4.1")
    assert show.preset_colors(1) == ["#0000ff"]                          # von woanders geändert
    show.presets[(4, 1)].values[2] = {"ColorAdd_R": 100, "ColorAdd_G": 0, "ColorAdd_B": 0}
    assert show.preset_colors(1) == ["#0000ff", "#ff0000"]               # bunt
    show.presets[(4, 3)] = Preset(4, 3, {}, phasers=[Phaser([1], "ColorAdd_R", "steps", steps=[100, 0]),
                                                     Phaser([1], "ColorAdd_G", "steps", steps=[0, 100])])
    assert show.preset_colors(3) == ["#ff0000", "#00ff00"]
    del show.patch[1], show.patch[2], show.patch[3]
    assert show.preset_colors(1) == []


def test_color_field_shows_color_wheels(tmp_path):
    lib = Library(tmp_path / "lib")
    lib.types["spot"] = FixtureType("Spot", modes=[Mode("8CH", [Channel("Color1", [1]), Channel("Dimmer", [2])])])
    show = Show(lib, tmp_path / "wheel.json")
    show.execute('Patch Fixture 1 Type "RGB Par" Address 1.1')
    show.execute('Patch Fixture 11 Type "Spot" Address 1.101')
    show.presets[(4, 1)] = Preset(4, 1, {1: {"ColorAdd_R": 100.0}, 11: {"Color1": 4.0}})
    show.presets[(4, 7)] = Preset(4, 7, {11: {"Color1": 4.0}})
    show.presets[(4, 8)] = Preset(4, 8, {11: {"Color1": 30.0}})
    assert show.preset_colors(7) == ["#ff0000"] and show.preset_colors(8) == []


def test_readonly_color_field(tmp_path):
    app = make_app(tmp_path)
    app.show = color_show(tmp_path)
    app.show.panel = Panel.from_dict({"elements": [{"id": 1, "kind": "color", "action": "preset", "ref": "4.1"},
                                                   {"id": 2, "kind": "color", "action": "preset", "ref": "4.1", "readonly": True}]})
    state = json.loads(app.panel.messages()["state"])["elements"]
    assert state["1"] == {"value": "#ff0000", "colors": ["#ff0000"]} and state["2"]["fixed"] is True
    assert app.show.state()["panel_colors"] == {"4.1": ["#ff0000"]}
    with pytest.raises(ParseError):
        app.panel._pick(2, "#00ff00", True)
    app.panel._pick(1, "#00ff00", False)
    assert app.show.preset_colors(1) == ["#00ff00"]
    assert [e.get("readonly") for e in app.show.panel.to_json()["elements"]] == [None, True]


def test_goto_button_and_extra(tmp_path):
    elements = [button(1, ref="5", function="goto", cue="2", extras=[{"ref": "6", "function": "goto", "cue": "2"}]),
                button(2, ref="5", function="goto"), button(3, ref="6", function="goto", cue="1", solo=True),
                button(4, ref="1", extras=[{"ref": "6", "function": "goto", "cue": "9"}])]

    async def check(app, client, ws, until):
        show = app.show
        for line in ("Sequence 5 Cue 1", "Sequence 5 Cue 2", "Sequence 6 Cue 1", "Sequence 6 Cue 2"):
            show.execute("Fixture 1 At Full")
            show.execute("Store " + line)

        async def tap(n):
            for down in (True, False):
                await ws.send_json({"press": {"id": n, "down": down}})
                await asyncio.sleep(0.05)
            return show.sequences[5].current, show.sequences[6].current
        assert await tap(1) == (2, 2) and await tap(1) == (2, 2)          # schaltet beim zweiten Mal nicht aus
        assert app.panel._element_state(app.panel._element(2, "button")) == {"off": True}      # ohne Cue nicht belegt
        assert await tap(4) == (2, 2)                                     # Cue 9 gibt es nicht
        assert await tap(3) == (None, 1)                                  # immer nur eine Szene
        saved = show.to_json()["panel"]["elements"]
        assert saved[0]["extras"] == [{"ref": "6", "function": "goto", "cue": "2"}]
    run(tmp_path, elements, check)


def test_goto_extra_needs_a_cue():
    for cue in ({}, {"cue": "x"}):
        with pytest.raises(ValueError):
            PanelElement(1, "button", action="sequence", extras=[{"ref": "6", "function": "goto", **cue}])
