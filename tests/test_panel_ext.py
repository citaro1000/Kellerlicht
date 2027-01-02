"""Randfälle der Bedienseite: Groupmaster, Farbe in laufende Cues, Seiten speichern."""
import asyncio
import hashlib
import json
import re
import time
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from kellerlicht import panel
from kellerlicht.engine import Show
from kellerlicht.fixtures import Library
from kellerlicht.qr import qr_rows
from kellerlicht.server import App, load_config
from kellerlicht.ui_objects import Panel, PanelElement, PanelPage


def make_show(tmp_path) -> Show:
    show = Show(Library(tmp_path / "library"), tmp_path / "show.json")
    for line in ('Patch Fixture 1 Thru 2 Type "RGB Par" Address 1.1', "Fixture 1 Thru 2", 'Store Group 1 Label "Theke"',
                 "Fixture 1", "Store Group 2", "ClearAll", "Fixture 1 Thru 2 At Full", 'Attribute "ColorAdd_R" At 100',
                 'Attribute "ColorAdd_G" At 0', 'Attribute "ColorAdd_B" At 0', "Store Preset 4.1", "ClearAll",
                 "Fixture 1 Thru 2 At Full", "Fixture 1 Thru 2 At Preset 4.1", "Store Sequence 1 Cue 1"):
        show.execute(line)
    return show


def dmx(show, now):
    """DMX-Werte der beiden Fixtures."""
    buf = show.render(now)[1]
    n = len(show.channels(1))
    return [list(buf[i * n:(i + 1) * n]) for i in range(2)]


def start(show) -> float:
    show.execute("Go Sequence 1")
    return time.monotonic() + 60              # alle Überblendungen sind fertig


def test_groupmaster_zero_darkens_and_survives_saving(tmp_path):
    show = make_show(tmp_path)
    now = start(show)
    assert max(dmx(show, now)[0]) == 255
    show.execute("FaderMaster Group 2 At 0")
    one, two = dmx(show, now)
    assert max(one) == 0 and max(two) == 255
    show.execute("FaderMaster Group 1 At 50")             # Fixture 2 liegt nur in Gruppe 1
    assert 120 <= max(dmx(show, now)[1]) <= 135
    show.save()
    again = Show(Library(tmp_path / "library"), tmp_path / "show.json")
    again.load()
    assert (again.groups[1].master, again.groups[2].master) == (50, 0)


def test_color_changes_running_cue(tmp_path):
    show = make_show(tmp_path)
    now = start(show)
    before = dmx(show, now)
    show.set_preset_color(1, "#0000ff")
    after = dmx(show, now)
    assert show.sequences[1].current == 1
    assert show.current_values(now)[1]["ColorAdd_B"] == 100 and show.current_values(now)[1]["ColorAdd_R"] == 0
    assert before != after and max(after[0]) == 255
    assert show.preset_color(1) == "#0000ff"


def test_pages_and_feedback_survive_saving(tmp_path):
    show = make_show(tmp_path)
    show.panel = Panel("Keller", pages=[
        PanelPage(1, "Bar", [PanelElement(1, "button", action="command", ref="Off", feedback="1:1")]),
        PanelPage(4, "Tanz", [PanelElement(2, "fader", action="group", ref="1"), PanelElement(3, "color", action="preset", ref="4.1")])])
    show.save()
    again = Show(Library(tmp_path / "library"), tmp_path / "show.json")
    again.load()
    assert again.panel == show.panel


def test_page_from_v07_loads(tmp_path):
    show = make_show(tmp_path)
    show.save()
    path = tmp_path / "show.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    old = {"id": 7, "kind": "button", "x": 40, "y": 40, "w": 300, "h": 180, "action": "sequence", "ref": "1", "function": "toggle",
           "solo": True, "autostart": True, "label": "", "color": "#e67e22", "size": 44, "align": "center"}
    data["panel"] = {"title": "Alt", "help": "", "width": 1600, "height": 900, "elements": [old]}
    path.write_text(json.dumps(data), encoding="utf-8")
    again = Show(Library(tmp_path / "library"), path)
    again.load()
    assert [(p.id, len(p.elements)) for p in again.panel.pages] == [(1, 1)]
    assert again.to_json()["panel"] == data["panel"]       # unverändert, die Show gilt nicht als geändert


def test_designer_avoids_syntax_old_tablets_reject():
    """Ein unbekanntes Zeichen genügt, und der Designer fehlt dort ganz (iOS 10.3, Chrome 57)."""
    code = (Path(__file__).parent.parent / "kellerlicht/web/static/designer.js").read_text(encoding="utf-8")
    assert re.findall(r"\?\?|\?\.[a-zA-Z_(\[]|catch \{|\{ *\.\.\.|\.(?:flatMap|replaceChildren|flat|at)\(", code) == []


def panel_client(tmp_path, test, elements):
    async def go():
        cfg = load_config(tmp_path / "config.json")
        cfg["sacn"]["enabled"] = cfg["updates"]["check"] = cfg["network"]["discovery"] = cfg["midi"]["enabled"] = False
        app = App(cfg, tmp_path)
        for line in ('Patch Fixture 1 Type "Dimmer" Address 1.1', "Fixture 1 At Full", "Store Sequence 1 Cue 1"):
            app.show.execute(line)
        app.show.panel = Panel.from_dict({"title": "Keller", "elements": elements})
        async with TestClient(TestServer(app.make_app())) as client:
            async def post(n, *actions):
                r = await client.post("/bedienung/http", json={"client": "a", "n": n, "actions": list(actions)})
                assert r.status == 200
                return await r.json()
            await test(app, client, post)
    asyncio.run(go())


BUTTON = {"id": 1, "kind": "button", "x": 0, "y": 0, "w": 200, "h": 100, "action": "sequence", "ref": "1"}


def test_page_carries_its_elements(tmp_path):
    """Die Tasten sind ohne WebSocket zu sehen, und eine Beschriftung kann das Skript nicht beenden."""
    async def check(app, client, post):
        html = await (await client.get("/bedienung")).text()
        data = re.search(r"window\.PANEL = (.*);\n", html).group(1)
        assert "</script>" not in data
        assert json.loads(data)["page"]["pages"][0]["elements"][0]["label"] == "</script>Hallo"
    panel_client(tmp_path, check, [{**BUTTON, "function": "toggle", "label": "</script>Hallo"}])


def test_http_instead_of_websocket(tmp_path):
    async def check(app, client, post):
        press = {"press": {"id": 1, "down": True}}
        assert (await post(1, press, {"press": {"id": 1, "down": False}}))["state"]["elements"]["1"]["on"]
        assert (await post(1, press))["state"]["elements"]["1"]["on"]           # Wiederholung schaltet nicht wieder aus
        assert not (await post(2, press))["state"]["elements"]["1"]["on"]
        assert (await client.post("/bedienung/http", json={"cmd": "Off"})).status == 400
    panel_client(tmp_path, check, [{**BUTTON, "function": "toggle"}])


def test_http_device_gone_releases_button(tmp_path):
    async def check(app, client, post):
        await post(1, {"press": {"id": 1, "down": True}})
        assert app.show.sequences[1].current is not None
        app.panel.polling["a"][0] -= 60
        await app.panel.update()
        assert app.show.sequences[1].current is None and not app.panel.polling
    panel_client(tmp_path, check, [{**BUTTON, "function": "temp"}])


def test_tempo_button_knows_the_beat(tmp_path):
    """Aus Serverzeit und beat0 blinkt die Seite im Takt des Speed Masters, auch nach einer Änderung von woanders."""
    async def check(app, client, post):
        ws = await client.ws_connect("/bedienung/ws")
        for bpm in (120, 90):
            app.show.execute(f"SpeedMaster 2 At {bpm}")
            states = [(await post(bpm))["state"]]
            while states[-1]["elements"]["1"]["bpm"] != bpm or len(states) < 2:
                m = json.loads((await ws.receive(timeout=3)).data)
                if m["type"] == "state":
                    states.append(m)
            for st in (states[0], states[-1]):
                e = st["elements"]["1"]
                beats = app.show.speed_masters[2].beats(st["now"] / 1000)
                off = (st["now"] - e["beat0"]) * bpm / 60000 - beats
                assert e["bpm"] == bpm and abs(off - round(off)) < 0.01
        app.show.execute("SpeedMaster 2 At 0")
        assert (await post(200))["state"]["elements"]["1"] == {"bpm": 0, "beat0": 0}
        app.panel._clock -= 60                  # ohne Änderung kommt die Serverzeit trotzdem regelmäßig
        while json.loads((await ws.receive(timeout=3)).data).get("elements", {}).get("1", {}).get("bpm") != 0:
            pass
        app.panel._clock -= 60
        assert json.loads((await ws.receive(timeout=3)).data)["now"]
    panel_client(tmp_path, check, [{**BUTTON, "action": "speed", "ref": "2"}])


def test_qr_code_leads_to_the_network_address(tmp_path, monkeypatch):
    monkeypatch.setattr(panel, "lan_ip", lambda: "192.168.178.20")
    monkeypatch.setattr(panel, "networks", lambda: [{"ip": ip, "name": ""} for ip in ("172.20.0.1", "169.254.3.4", "192.168.178.20")])

    async def check(app, client, post):
        async def urls(origin, **headers):
            r = await client.get("/api/panel/qr", params={"origin": origin}, headers=headers)
            return r.status, [a["url"] for a in (await r.json()).get("addresses", [])]
        home, other = "http://192.168.178.20:8080/bedienung", "http://172.20.0.1:8080/bedienung"
        assert await urls("http://localhost:8080") == (200, [home, other])            # am Rechner selbst geöffnet
        assert await urls("http://172.20.0.1:8080") == (200, [other, home])           # was hier geht, steht vorn
        for bad in ("", "javascript:alert(1)", "http://a/b?c", "http://user:pw@host"):
            assert (await urls(bad))[0] == 400
        m = await (await client.get("/api/panel/qr", params={"origin": "http://localhost:8080"})).json()
        assert m["addresses"][0]["rows"] == qr_rows(home) and not m["remote"]
    panel_client(tmp_path, check, [BUTTON])


def test_qr_code_outside_names_no_home_address(tmp_path, monkeypatch):
    monkeypatch.setattr(panel, "from_internet", lambda request: True)
    monkeypatch.setattr(panel, "networks", lambda: [{"ip": "192.168.178.20", "name": ""}])

    async def check():
        request = make_mocked_request("GET", "/api/panel/qr?origin=https://licht.example.com")
        m = json.loads((await panel.PanelControl.api_qr(None, request)).text)
        assert m["remote"] and [a["url"] for a in m["addresses"]] == ["https://licht.example.com/bedienung"]
    asyncio.run(check())


def test_qr_rows_match_a_reference_code():
    """Prüfsumme des Codes, den auch die Bibliothek qrcode für diese Adresse erzeugt."""
    rows = qr_rows("http://192.168.178.20:8080/bedienung")
    assert len(rows) == 29 and {len(r) for r in rows} == {29}
    assert hashlib.sha256("".join(rows).encode()).hexdigest() == "0c606214c0a3d1639392643bf9bf8ac9a4d24cac33211cb4a1bb7619aa7573ec"
    assert len(qr_rows("x" * 106)) == 41
    with pytest.raises(ValueError):
        qr_rows("x" * 107)


def test_guest_page_cannot_be_zoomed():
    static = Path(panel.__file__).parent / "web" / "static"
    assert "maximum-scale=1, user-scalable=no" in (static / "panel.html").read_text("utf-8")      # Android, Safari bis iOS 9
    assert "touch-action:pan-x pan-y" in (static / "panel.css").read_text("utf-8")                # Safari ab iOS 13
    assert '"gesturestart"' in (static / "panel.js").read_text("utf-8")                           # Safari dazwischen


def test_lines_and_rectangles_are_decoration():
    line = PanelElement(1, "line", w=500, h=40)
    assert line.stroke == 1 and PanelElement(2, "rect").stroke == 0        # eine Linie ist nie unsichtbar
    with pytest.raises(ValueError):
        PanelElement(3, "rect", action="sequence")
    p = Panel(pages=[PanelPage(1, "Seite 1", [line, PanelElement(2, "rect", stroke=6), PanelElement(3, "button", action="alloff")])])
    assert Panel.from_dict(p.to_json()) == p
    assert [e.get("stroke") for e in p.to_json()["elements"]] == [1, 6, None]


def test_elements_show_the_appearance_of_their_sequence(tmp_path):
    app = App(load_config(tmp_path / "config.json"), tmp_path)
    app.show = show = make_show(tmp_path)
    show.execute("Fixture 1 At 50")
    show.execute("Store Sequence 1 Cue 2")
    show.sequences[1].color, show.sequences[1].cues[2].color = "#00ff00", "#ff0000"
    seq = {"action": "sequence", "ref": "1"}
    show.panel = Panel.from_dict({"elements": [
        {"id": 1, "kind": "button", **seq}, {"id": 2, "kind": "button", **seq, "function": "toggle", "cue": "2"},
        {"id": 3, "kind": "button", **seq, "color": "#123456"}, {"id": 4, "kind": "select", **seq}, {"id": 5, "kind": "fader", **seq}]})

    def colors():
        state = json.loads(app.panel.messages()["state"])["elements"]
        return [state[str(n)].get("color") for n in range(1, 6)]
    page = json.loads(app.panel.messages()["page"])
    assert page["pages"][0]["elements"][3]["options"] == [["", "Aus", ""], ["1", "Cue 1", ""], ["2", "Cue 2", "#ff0000"]]
    assert colors() == ["#00ff00", "#ff0000", None, "#00ff00", "#00ff00"]
    show.execute("Goto Sequence 1 Cue 2")
    assert colors() == ["#ff0000", "#ff0000", None, "#ff0000", "#ff0000"]
    assert json.loads(app.panel.messages()["page"]) == page       # sonst bauten die Geräte die Seite bei jeder Cue neu auf


def test_speed_fader(tmp_path):
    """Der Fader regelt in BPM und nur in seinem Bereich. Ein Tempo von woanders zeigt er auch außerhalb richtig an."""
    fader = {"id": 2, "kind": "fader", "action": "speed", "ref": "7"}

    async def check(app, client, post):
        m = await post(1)
        assert m["page"]["pages"][0]["elements"][1]["bpm"] == [60, 180] and "bpm" not in m["page"]["pages"][0]["elements"][0]
        assert m["page"]["pages"][0]["elements"][1]["label"] == "Speed 7" and "BPM" in m["page"]["help"]
        assert m["state"]["elements"]["2"] == {"value": 60} and m["state"]["elements"]["3"] == {"off": True}
        for n, (value, bpm) in enumerate([(150, 150), (999, 180), (0, 60), (float("inf"), 60)], 2):
            m = await post(n, {"fader": {"id": 2, "value": value}})
            assert app.show.speed(7).bpm == bpm and m["state"]["elements"]["2"] == {"value": bpm}
        app.show.execute("SpeedMaster 7 At 300")
        assert (await post(9, {"fader": {"id": 3, "value": 5}}))["state"]["elements"]["2"] == {"value": 300}
    panel_client(tmp_path, check, [BUTTON, {**fader, "low": 60, "high": 180}, {**fader, "id": 3, "ref": ""}])


def test_speed_fader_range_is_saved_only_when_changed(tmp_path):
    fader = {"id": 1, "kind": "fader", "action": "speed", "ref": "1"}
    usual, own = Panel.from_dict({"elements": [fader]}), Panel.from_dict({"elements": [{**fader, "low": 60, "high": 180}]})
    assert (usual.elements[0].low, usual.elements[0].high) == (0, 225)
    assert not {"low", "high"} & set(usual.to_json()["elements"][0])         # sonst gälten alte Shows als geändert
    assert Panel.from_dict(own.to_json()) == own != usual
    for low, high in ((120, 120), (200, 100), (700, 800), (float("nan"), 100)):
        with pytest.raises(ValueError):
            Panel.from_dict({"elements": [{**fader, "low": low, "high": high}]})


def test_speed_slider_in_the_main_window(tmp_path):
    async def check(app, client, post):
        ws = await client.ws_connect("/ws")
        for bad in ({}, {"number": 0, "bpm": 90}, {"number": 3, "bpm": "x"}):       # Unsinn darf die Verbindung nicht beenden
            await ws.send_json({"speed": bad})
        await ws.send_json({"speed": {"number": 3, "bpm": 97}})
        while True:
            m = json.loads((await ws.receive(timeout=3)).data)
            if m["type"] == "state" and m["state"]["speed_masters"][2]["bpm"] == 97:
                break
    panel_client(tmp_path, check, [BUTTON])


def test_button_overwrites_a_preset_unseen(tmp_path):
    async def check(app, client, post):
        show = make_show(tmp_path / "neu")
        show.execute("Copy Preset 4.1 At Preset 4.20")
        show.presets[4, 20].label = "Farbe 1"
        show.execute("Copy Preset 4.1 At Preset 4.2")
        show.set_preset_color(2, "#0000ff")
        for line in ("ClearAll", "Fixture 1 Thru 2 At Full", "Fixture 1 Thru 2 At Preset 4.20", "Store Sequence 1 Cue 1", "ClearAll"):
            show.execute(line)
        show.panel, app.show = app.show.panel, show
        now = start(show)
        show.execute("Fixture 1 At Preset 4.1")                       # Reste im Programmer
        values = lambda: show.current_values(now)[1]
        assert values()["ColorAdd_R"] == 100
        await post(1)
        await post(2, {"press": {"id": 1, "down": True}}, {"press": {"id": 1, "down": False}})
        assert not show.programmer and not show.selection and not show.prog_presets
        assert values()["ColorAdd_B"] == 100 and values()["ColorAdd_R"] == 0 and show.sequences[1].current == 1
        assert show.preset_color(1) == "#ff0000" and show.presets[4, 20].label == "Farbe 1"
        on = app.panel._element_state
        blue, red, other = show.panel.elements
        assert on(blue) == {"on": True, "color": "#0000ff"} and on(red) == {"on": False, "color": "#ff0000"}
        assert on(other) == {"off": True}                             # Quelle gibt es nicht
        await post(3, {"press": {"id": 2, "down": True}})             # und zurück
        assert values()["ColorAdd_R"] == 100 and on(red)["on"] and not on(blue)["on"]
        again = Panel.from_dict(json.loads(json.dumps(show.panel.to_json())))
        assert again == show.panel
    extra = [{"ref": "4.1", "function": "preset", "source": "4.9"}, {"ref": "", "function": "preset", "source": "4.1"}]
    button = {**BUTTON, "action": "preset"}
    panel_client(tmp_path, check, [{**button, "ref": "4.20", "source": "4.2", "extras": extra},
                                   {**button, "id": 2, "ref": "4.20", "source": "4.1"},
                                   {**button, "id": 3, "ref": "4.20", "source": "4.8"}])


def test_overwriting_as_extra_and_bad_pairs(tmp_path):
    show = make_show(tmp_path)

    for bad in ({"ref": "4.1", "source": "4.1"}, {"ref": "1.1", "source": "4.1"}, {"ref": "4.1", "source": "x"}):
        with pytest.raises(ValueError):
            PanelElement(**{**BUTTON, "extras": [{**bad, "function": "preset"}]})
    with pytest.raises(ValueError):
        PanelElement(**{**BUTTON, "action": "preset", "source": "4;1"})
    assert "source" not in Panel.from_dict({"elements": [BUTTON]}).to_json()["elements"][0]
    with pytest.raises(Exception, match="4.9"):
        show.overwrite_preset("4.9", "4.1")
    show.overwrite_preset("4.1", "4.5")
    assert show.preset_holds("4.1", "4.5") and show.presets[4, 5].label == ""
