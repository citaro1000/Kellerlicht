"""Fenster „Sequenzen“: bearbeiten, Multiplikator und was davon eine neue Übertragung aus grandMA3 übersteht."""
import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer

from kellerlicht.engine import Show
from kellerlicht.fixtures import Library
from kellerlicht.ma3_transfer import build_show
from kellerlicht.parser import ParseError
from kellerlicht.sequence_edit import detail, edit
from kellerlicht.shows import read_show
from kellerlicht.ui_objects import Macro

from test_shows import make_app


@pytest.fixture
def show(tmp_path):
    s = Show(Library(tmp_path / "lib"), tmp_path / "show.json")
    s.execute('Patch Fixture 1 Thru 4 Type "Dimmer" Address 1.1')
    s.execute("Fixture 1 Thru 4")
    s.execute("Phaser Ramp Speed 60 Phase 0")
    s.execute('Store Sequence 5 Cue 1 Label "Start"')
    s.execute("Fixture 1 At 100")
    s.execute("Store Sequence 5 Cue 2")
    return s


def reload(show):
    return Show(show.library, show.show_file)


def test_scale_works_without_speed_master(show):
    show.execute("Go Sequence 5")
    phaser = show.sequences[5].cues[1].phasers[0]
    assert show._phaser_time(phaser, 10.0, show.sequences[5]) == 10
    show.execute("Set Sequence 5 SpeedScale 4")
    assert show._phaser_time(phaser, 10.0, show.sequences[5]) == 40
    show.execute("Set Sequence 5 SpeedMaster 12")
    show.speed(12).bpm, show.speed(12).beat, show.speed(12).since = 90, 0, 0
    assert show._phaser_time(phaser, 10.0, show.sequences[5]) == 60
    phaser.speed_master = 12                                  # derselbe Speed Master direkt am Phaser
    assert show._phaser_time(phaser, 10.0, show.sequences[5]) == 60
    assert show._phaser_time(phaser, 10.0) == 15              # im Programmer gibt es keinen Multiplikator


def test_edit_and_back(show):
    edit(show, 5, {"label": ' Mein  "Strobe" ', "priority": "HTP", "speed_master": 12, "speed_scale": 2,
                   "cues": {"1": {"fade": 1.5, "command": 'Off Sequence "Rot";; Go Macro 2'}, "2": {"label": "Ende"}}})
    s = reload(show).sequences[5]
    assert (s.label, s.priority, s.speed_master, s.speed_scale) == ("Mein Strobe", "HTP", 12, 2)
    assert s.original == {"label": "", "priority": "LTP", "speed_master": 0, "speed_scale": 1}
    assert (s.cues[1].fade, s.cues[1].command, s.cues[2].label) == (1.5, 'Off Sequence "Rot"; Go Macro 2', "Ende")
    assert s.cues[1].original == {"fade": 0, "command": ""}
    info = detail(show, 5)
    assert info["tempos"] == [(60, 12)] and info["executors"] == ["1.201"]
    assert show.state()["sequences"][0]["changed"]
    edit(show, 5, {**info["original"], "cues": {str(c["number"]): c["original"] for c in info["cues"]}})
    assert not show.sequences[5].changed and "original" not in str(show.to_json()["sequences"])


def test_running_cue_color_goes_first(show):
    plain = show.to_json()
    edit(show, 5, {"color": "#00FF00", "cues": {"1": {"color": "#ff0000"}}})
    s = show.sequences[5]
    assert show.shown_color(s) == "#00ff00"
    show.execute("Goto Sequence 5 Cue 1")
    assert show.shown_color(s) == "#ff0000"
    show.execute("Goto Sequence 5 Cue 2")                     # ohne eigene Farbe
    assert show.shown_color(s) == "#00ff00"
    again = reload(show).sequences[5]
    assert (again.color, again.cues[1].color, again.cues[2].color) == ("#00ff00", "#ff0000", "")
    edit(show, 5, {"color": "", "cues": {"1": {"color": ""}}})
    assert show.to_json() == plain                            # ohne Farben bleibt die Datei, wie sie war


@pytest.mark.parametrize("body", [
    {"speed_scale": 0}, {"speed_scale": float("nan")}, {"speed_scale": 300}, {"priority": "Hoch"}, {"speed_master": -1},
    {"color": "rot"}, {"cues": {"1": {"color": "#ff00"}}}, {"cues": {"9": {"fade": 1}}}, {"cues": {"1": {"fade": -1}}}, {"cues": {"1": {"command": "Banane 1"}}}])
def test_bad_values_change_nothing(show, body):
    before = show.to_json()
    with pytest.raises(ParseError):
        edit(show, 5, {"label": "Neu", **body})
    assert show.to_json() == before


def test_old_names_still_work_in_commands(show):
    show.execute('Label Sequence 5 "Farbe Rot"')
    show.sequences[5].original = {}                           # so heißt sie in grandMA3
    edit(show, 5, {"label": "Mein Rot", "cues": {"1": {"label": "Anfang"}}})
    show.execute('Goto Cue "Start" Sequence "Farbe Rot"')
    assert show.sequences[5].current == 1
    show.execute('Off Sequence "Farbe*"')
    assert show.sequences[5].current is None
    show.execute('Go Sequence "Mein Rot"')
    assert show.sequences[5].current == 1


def test_changes_from_macros_are_not_edits(show):
    show.macros[1] = Macro(1, ['Label Sequence 5 "Farbe 2"', "Set Sequence 5 SpeedScale 2"])
    show.execute("Macro 1")
    assert (show.sequences[5].label, show.sequences[5].speed_scale, show.sequences[5].changed) == ("Farbe 2", 2, False)


def test_api(tmp_path):
    async def run():
        app = make_app(tmp_path / "a")
        app.show.execute('Patch Fixture 1 Type "Dimmer" Address 1.1')
        app.show.execute("Fixture 1 At 100")
        app.show.execute("Store Sequence 7 Cue 1")
        async with TestClient(TestServer(app.make_app())) as c:
            r = await c.put("/api/sequences/7", json={"speed_scale": 0.5})
            assert (await r.json())["speed_scale"] == 0.5
            assert (await (await c.get("/api/sequences/7")).json())["original"] == {"speed_scale": 1}
            for bad in ({"speed_scale": "x"}, {"cues": {"x": {}}}, {"cues": []}, []):
                r = await c.put("/api/sequences/7", json=bad)
                assert r.status == 400 and (await r.json())["msg"]
            assert (await c.get("/api/sequences/8")).status == 404
            assert 8 not in app.show.sequences
    asyncio.run(run())


# ---------------------------------------------------------------- Neue Übertragung

def pool(*sequences, macros="", deps=""):
    """Je Sequenz (Name, Attribute, Cue-Nummern) oder None für einen leeren Platz."""
    def one(name, attrs="", cues=(1,)):
        return f'<Sequence Name="{name}" {attrs}>' + "".join(
            f'<Cue No="{n}" Name="Cue {n}"><Part CueInFade="2"><PresetData><Phaser IDType="0" ID="1" Attribute="Dimmer">'
            '<Step Absolute="100"/></Phaser></PresetData></Part></Cue>' for n in cues) + "</Sequence>"
    return ('<GMA3><Pool Name="Default"><Sequences>' + "".join("<NullChild/>" if s is None else one(*s) for s in sequences)
            + f"</Sequences><Macros>{macros}</Macros></Pool><Dependencies>{deps}</Dependencies></GMA3>")


@pytest.fixture
def transfer(tmp_path):
    app = make_app(tmp_path / "a")
    app.show.execute('Patch Fixture 1 Type "Dimmer" Address 1.1')

    def send(xml, show=None):
        path = tmp_path / "pool.xml"
        path.write_text(xml, encoding="utf-8")
        _, warnings = build_show("Party", {"xml": path}, (show or app.show).to_json(), app.library, app.shows.store)
        new = Show(app.library)
        new.load_data(read_show(app.shows.store.path("Party"))[0])
        return new, warnings
    return send


def test_edits_survive_new_transfer(transfer):
    first = pool(("Strobe", 'SpeedMaster="Tempo" Priority="Swap"', (1, 2)), ("Farbe",))
    show, _ = transfer(first)
    assert show.sequences[1].speed_master == 1
    show.speed(2).label = show.speed(2).ma_name = "Lauf"
    edit(show, 1, {"label": "Blitz", "speed_scale": 4, "cues": {"2": {"fade": 0, "label": "Wild"}}})
    edit(show, 2, {"speed_master": 2})
    # In grandMA3 kam inzwischen eine andere Priorität und die Nummer der Speed Master dazu
    dep = "".join(f'<Dependency Address="ShowData.Masters.Speed.\'{name}\'" AddressNum="14.13.3.{n}"><MasterSpeed Name="{name}"/>'
                  "</Dependency>" for name, n in (("Tempo", 12), ("Lauf", 1)))
    show, warnings = transfer(pool(("Strobe", 'SpeedMaster="Tempo" Priority="HTP" SpeedScale="Mul2"', (1, 2)), ("Farbe",),
                                   deps=dep), show)
    s = show.sequences[1]
    assert (s.label, s.speed_scale, s.priority, s.speed_master) == ("Blitz", 4, "HTP", 12)
    assert s.original == {"label": "Strobe", "speed_scale": 2}
    assert (s.cues[2].fade, s.cues[2].label, s.cues[1].fade) == (0, "Wild", 2)
    assert show.sequences[2].speed_master == 1                 # „Lauf“ hat jetzt die Nummer 1
    assert "In KellerLicht geänderte Werte von 2 Sequenzen beibehalten" in warnings
    assert transfer(first, show)[0].sequences[1].speed_scale == 4      # und auch die übernächste


def test_edits_follow_moved_and_renamed_sequences(transfer):
    show, _ = transfer(pool(("A",), ("B", "", (1, 2)), ("C",), ("D",)))
    for n in (1, 2, 3, 4):
        edit(show, n, {"speed_scale": n + 1})
    show, warnings = transfer(pool(("Neu",), ("A",), ("B neu", "", (1, 2)), ("B anders", "", (1, 2, 3))), show)
    assert {n: s.speed_scale for n, s in show.sequences.items()} == {1: 1, 2: 2, 3: 1, 4: 1}
    assert any("verloren" in w and "2 „B“, 3 „C“, 4 „D“" in w for w in warnings)
    show, _ = transfer(pool(("A",), ("B", "", (1, 2))))
    edit(show, 2, {"speed_scale": 8})
    show, _ = transfer(pool(("A",), ("B neu", "", (1, 2))), show)        # nur umbenannt
    assert show.sequences[2].speed_scale == 8


def test_names_switched_by_macros_stay_with_grandma3(transfer):
    macro = '<Macro Name="M"><MacroLine Command="Label Sequence 1 &quot;Farbe 2&quot;"/></Macro>'
    show, _ = transfer(pool(("Farbe 1",), ("Farbe 2",), macros=macro))
    edit(show, 1, {"label": "X", "speed_scale": 2})
    show, _ = transfer(pool(("Farbe 2",), ("Farbe 1",), macros=macro), show)
    assert (show.sequences[1].label, show.sequences[1].speed_scale) == ("Farbe 2", 2)
    assert not show.sequences[2].changed


def test_factor_from_older_version_is_kept(transfer):
    """Bis v0.9.7 stand nicht in der Show, ob ein Faktor von Hand kam."""
    old = pool(("Strobe",), ("Mal acht", 'SpeedScale="Mul8"'), ("Neu in MA",))
    show, _ = transfer(old)
    show.sequences[1].speed_scale, show.tracks_edits = 4, False
    new = pool(("Strobe",), ("Mal acht", 'SpeedScale="Mul8"'), ("Neu in MA", 'SpeedScale="Mul2"'))
    show, warnings = transfer(new, show)
    assert [s.speed_scale for s in show.sequences.values()] == [4, 8, 2]
    assert [s.changed for s in show.sequences.values()] == [True, False, False]
    assert warnings[0] == "In KellerLicht geänderte Werte von 1 Sequenz beibehalten"
    show, _ = transfer(old, show)                             # ab jetzt zählt, was vermerkt ist
    assert [s.speed_scale for s in show.sequences.values()] == [4, 8, 1]


def test_appearances_come_from_grandma3(transfer):
    def look(name, attrs):
        return (f'<Dependency Address="ShowData.Appearances.{name}"><Appearance Name="{name}" {attrs}/></Dependency>')
    deps = (look("red", 'Color="1.0,0.0,0.0,1.0" BackR="255" BackAlpha="255"')
            + look("Grund", 'Color="0.5,0.5,0.5,0.0" BackB="255" BackAlpha="255"')             # der Hintergrund zählt
            + look("Symbol", 'Color="1.0,0.5,0.0,1.0" MediaFileName="CUSTOM/FX.png"')          # eingefärbtes Bild
            + look("Foto", 'Color="1.0,1.0,1.0,1.0" MediaFileName="CUSTOM/Foto.png"')
            + look("Transparent", 'Color="1.0,1.0,1.0,0.0"'))
    names = ["red", "Grund", "Symbol", "Foto", "Transparent", "Fehlt"]
    xml = pool(("Farbwahl", 'Appearance="red"', range(1, 7)), ("Ohne",), deps=deps)
    for n, name in enumerate(names, 1):
        xml = xml.replace(f'Name="Cue {n}"><Part ', f'Name="Cue {n}"><Part Appearance="{name}" ', 1)
    show, _ = transfer(xml)
    s = show.sequences[1]
    assert s.color == "#ff0000" and show.sequences[2].color == ""
    assert [c.color for c in s.cues.values()] == ["#ff0000", "#0000ff", "#ff8000", "", "", ""]
    edit(show, 1, {"color": "#00ffff", "cues": {"2": {"color": ""}, "4": {"color": "#ffffff"}}})
    s = transfer(xml, show)[0].sequences[1]
    assert (s.color, s.original) == ("#00ffff", {"color": "#ff0000"})
    assert [c.color for c in s.cues.values()] == ["#ff0000", "", "#ff8000", "#ffffff", "", ""]
