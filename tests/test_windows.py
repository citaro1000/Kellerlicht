"""Encoder, Selection Grid, Preset-Vorschau und die neuen Standard-Fenster."""
import json

import pytest

from kellerlicht.engine import Show
from kellerlicht.fixtures import Library


@pytest.fixture
def show(tmp_path):
    s = Show(Library(tmp_path / "lib"), tmp_path / "show.json")
    s.execute('Patch Fixture 1 Thru 4 Type "RGB Par" Address 1.1')
    s.execute('Patch Fixture 5 Type "Dimmer" Address 1.20')
    return s


def test_encoder_absolute_and_relative(show):
    show.execute("Fixture 1 Thru 5")
    assert show.encoder("Dimmer", value=40) == 5
    assert show.programmer[3]["Dimmer"] == 40
    show.encoder("Dimmer", delta=15)
    assert show.programmer[1]["Dimmer"] == 55
    show.encoder("Dimmer", delta=100)
    assert show.programmer[1]["Dimmer"] == 100          # begrenzt
    # Farbe nur bei Geräten, die sie haben; relativ ab Grundwert (RGB startet weiß)
    assert show.encoder("ColorAdd_R", delta=-30) == 4
    assert show.programmer[1]["ColorAdd_R"] == 70
    assert "ColorAdd_R" not in show.programmer.get(5, {})
    assert show.encoder("Pan", value=10) == 0


def test_selection_attributes_for_encoders(show):
    show.execute("Fixture 1 + 5")
    show.execute("At 30")
    attrs = {a["attribute"]: a for a in show.state()["attributes"]}
    assert attrs["Dimmer"]["feature"] == 1 and attrs["Dimmer"]["programmed"]
    assert attrs["Dimmer"]["value"] == 30
    assert attrs["ColorAdd_R"]["feature"] == 4 and not attrs["ColorAdd_R"]["programmed"]
    show.execute("Clear")
    assert show.state()["attributes"] == []


def test_selection_grid_follows_matricks(show):
    show.execute("Fixture 1 Thru 4")
    assert [(c["fid"], c["x"], c["y"]) for c in show.selection_grid()] == [(1, 0, 0), (2, 1, 0), (3, 2, 0), (4, 3, 0)]
    show.execute("MAtricksWings 2")
    grid = {c["fid"]: (c["x"], c["y"]) for c in show.selection_grid()}
    assert grid == {1: (0, 0), 2: (1, 0), 3: (1, 1), 4: (0, 1)}
    st = show.state()
    assert st["matricks_values"] == {"block": 0, "group": 0, "wings": 2, "shuffle": False}


def test_preset_preview_includes_defaults(show):
    show.execute("Fixture 1 Thru 4")
    show.execute('Attribute "ColorAdd_G" At 0')
    show.execute('Store Preset 4.1 Label "Magenta"')
    p = next(x for x in show.state()["presets"] if x["number"] == 1)
    assert p["preview"] == {"ColorAdd_R": 100, "ColorAdd_G": 0, "ColorAdd_B": 100}


def test_new_shows_have_all_windows(show):
    mains = [v.main for v in show.views.values()]
    assert mains == ["fixtures", "macros", "pools", "playbacks", "sheet", "grid"]


def test_old_show_gets_new_windows_once(tmp_path, show):
    data = show.to_json()
    data["views"] = [{"number": 1, "label": "Fixtures", "main": "fixtures"},
                     {"number": 2, "label": "Makros", "main": "macros"},
                     {"number": 3, "label": "Mein Layout", "main": "layout:1"}]
    data.pop("views_version")
    path = tmp_path / "alt.json"
    path.write_text(json.dumps(data))
    old = Show(show.library, path)
    assert [(v.number, v.main) for v in old.views.values()][-4:] == [(4, "pools"), (5, "playbacks"), (6, "sheet"), (7, "grid")]
    # gelöschte Standard-Fenster kommen nicht wieder
    del old.views[6]
    old.save()
    again = Show(show.library, path)
    assert 6 not in again.views and "sheet" not in [v.main for v in again.views.values()]
