import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from kellerlicht.engine import Show
from kellerlicht.fixtures import Library
from kellerlicht.parser import ParseError
from kellerlicht.server import App, load_config
from kellerlicht.ui_objects import Layout, LayoutElement, View, parse_macro_text


@pytest.fixture
def show(tmp_path):
    s = Show(Library(tmp_path / "lib"), tmp_path / "show.json")
    s.execute('Patch Fixture 1 Thru 4 Type "Dimmer" Address 1.1')
    return s


# ------------------------------------------------------------- Makros

def test_macro_runs_lines(show, tmp_path):
    show.execute('Store Macro 1 "Fixture 1 Thru 2 At Full; Store Cue 1; Go Executor 201" Label "Intro"')
    assert show.macros[1].lines == ["Fixture 1 Thru 2 At Full", "Store Cue 1", "Go Executor 201"]
    msg = show.execute("Macro 1")
    assert "Intro" in msg
    assert show.render()[1][0] == 255
    assert Show(show.library, tmp_path / "show.json").macros[1].label == "Intro"


def test_macro_error_names_line(show):
    show.execute('Store Macro 2 "Fixture 1 At 50; Banane"')
    with pytest.raises(ParseError, match="Zeile 2"):
        show.execute("Macro 2")


def test_macro_recursion_guard(show):
    show.execute('Store Macro 3 "Macro 3"')
    with pytest.raises(ParseError, match="zu tief"):
        show.execute("Macro 3")


def test_parse_macro_text():
    assert parse_macro_text("A; B\nC") == ["A", "B", "C"]


# ------------------------------------------------------------- Executor-Tasten

def _seq(show):
    show.execute("Fixture 1 At 100")
    show.execute("Store Sequence 5 Cue 1 Fade 3")     # landet auf Executor 201


def test_toggle_and_top(show):
    _seq(show)
    show.execute("Toggle Executor 201")
    assert show.sequences[5].current == 1
    show.execute("Toggle Executor 201")
    assert show.sequences[5].current is None
    show.execute("Top Executor 201")
    assert show.sequences[5].current == 1


def test_toggle_and_top_as_button(show):
    _seq(show)
    show.set_exec_functions(201, ["toggle", "top"])
    show.exec_button(201, 1, True)
    assert show.sequences[5].current == 1
    show.exec_button(201, 1, True)
    assert show.sequences[5].current is None
    show.exec_button(201, 2, True)
    assert show.sequences[5].current == 1


def test_temp_button(show):
    _seq(show)
    show.set_exec_functions(201, ["temp", "off"])
    show.exec_button(201, 1, True)
    assert show.sequences[5].current == 1
    show.exec_button(201, 1, False)
    assert show.sequences[5].current is None


def test_flash_is_instant_and_full(show):
    _seq(show)
    show.execute("Executor 201 At 20")
    show.set_exec_functions(201, ["flash", "off"])
    show.exec_button(201, 1, True)
    assert show.render(show.sequences[5].fade_start + 0.01)[1][0] == 255   # ohne Fade, Fader egal
    show.exec_button(201, 1, False)
    assert show.sequences[5].current is None


def test_swap_darkens_others(show):
    show.execute("Fixture 1 At 100")
    show.execute("Store Sequence 5 Cue 1")
    show.execute("Fixture 2 At 100")
    show.execute("Store Sequence 6 Cue 1")
    show.execute("Go Executor 201")
    show.execute("Go Executor 202")
    show.set_exec_functions(202, ["swap", "off"])
    show.exec_button(202, 1, True)
    out = show.render()[1]
    assert out[0] == 0 and out[1] == 255
    show.exec_button(202, 1, False)
    assert show.render()[1][0] == 255


def test_bad_exec_functions(show):
    _seq(show)
    with pytest.raises(ParseError):
        show.set_exec_functions(201, ["go", "kaffee"])


# ------------------------------------------------------------- Layouts / Views

def test_layout_roundtrip(show, tmp_path):
    show.layouts[1] = Layout(1, "Basic", elements=[LayoutElement("group", "1", 0, 0, 2, 2, "", "#e74c3c")])
    show.views[3] = View(3, "Basic", "layout:1")
    show.save()
    s2 = Show(show.library, tmp_path / "show.json")
    assert s2.layouts[1].elements[0].color == "#e74c3c"
    assert s2.views[3].main == "layout:1"
    assert 1 in s2.views          # Standard-Views bleiben


def test_layout_validation():
    with pytest.raises(ValueError):
        LayoutElement("rakete", "1")
    with pytest.raises(ValueError):
        View(1, "x", "kino")


# ------------------------------------------------------------- HTTP-API

def test_api(tmp_path):
    async def go():
        cfg = load_config(tmp_path / "missing.json")
        cfg["sacn"]["enabled"] = False
        app = App(cfg, tmp_path)
        async with TestClient(TestServer(app.make_app())) as client:
            r = await client.put("/api/layouts/1", json={"label": "Basic", "cols": 12, "rows": 6, "elements": [
                {"kind": "command", "ref": "ClearAll", "x": 0, "y": 0, "w": 2, "h": 1}]})
            assert (await r.json())["ok"]
            r = await client.put("/api/layouts/2", json={"elements": [{"kind": "rakete"}]})
            assert r.status == 400
            await client.put("/api/views/3", json={"label": "Basic", "main": "layout:1"})
            await client.put("/api/macros/4", json={"label": "Aus", "lines": "ClearAll\nOff Sequence 1"})
            ui = await (await client.get("/api/ui")).json()
            assert ui["layouts"][0]["elements"][0]["ref"] == "ClearAll"
            assert any(v["main"] == "layout:1" for v in ui["views"])
            assert ui["macros"][0]["lines"] == ["ClearAll", "Off Sequence 1"]
            await client.delete("/api/layouts/1")
            ui = await (await client.get("/api/ui")).json()
            assert next(v for v in ui["views"] if v["number"] == 3)["main"] == "fixtures"
            r = await client.put("/api/executors/201/buttons", json={"functions": ["temp", "flash"]})
            assert (await r.json())["ok"]
            r = await client.put("/api/executors/201/buttons", json={"functions": ["go"]})
            assert r.status == 400
            saved = json.loads((tmp_path / "show.json").read_text())
            assert saved["macros"][0]["label"] == "Aus"

    asyncio.run(go())
