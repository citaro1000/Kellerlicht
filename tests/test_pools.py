import pytest

from kellerlicht.engine import Show, feature_of
from kellerlicht.fixtures import Library
from kellerlicht.parser import ParseError


@pytest.fixture
def show(tmp_path):
    s = Show(Library(tmp_path / "lib"), tmp_path / "show.json")
    s.execute('Patch Fixture 1 Thru 4 Type "RGB Par" Address 1.1')
    s.execute('Patch Fixture 5 Type "Moving Head 16bit" Address 1.20')
    return s


def test_feature_of():
    assert [feature_of(a) for a in ("Dimmer", "Pan", "Gobo1", "ColorAdd_R", "Shutter1", "Zoom", "Control1")] \
        == [1, 2, 3, 4, 5, 6, 7]


def test_groups(show, tmp_path):
    show.execute("Fixture 1 + 3")
    show.execute('Store Group 1 Label "Links"')
    show.execute("Clear")
    show.execute("Group 1 At 60")
    assert show.selection == [1, 3]
    assert show.programmer == {1: {"Dimmer": 60}, 3: {"Dimmer": 60}}
    reloaded = Show(show.library, tmp_path / "show.json")
    assert reloaded.groups[1].label == "Links" and reloaded.groups[1].fixtures == [1, 3]
    show.execute("Delete Group 1")
    with pytest.raises(ParseError):
        show.execute("Group 1")


def test_color_preset_only_takes_color(show, tmp_path):
    show.execute("Fixture 1 Thru 2 At 80")
    show.execute('Attribute "ColorAdd_G" At 0')
    show.execute('Store Preset 4.1 Label "Magenta"')
    p = show.presets[(4, 1)]
    assert p.values == {1: {"ColorAdd_G": 0}, 2: {"ColorAdd_G": 0}}
    show.execute("ClearAll")
    show.execute("Fixture 1 Thru 4 At Preset 4.1")
    assert show.programmer == {1: {"ColorAdd_G": 0}, 2: {"ColorAdd_G": 0}}
    reloaded = Show(show.library, tmp_path / "show.json")
    assert reloaded.presets[(4, 1)].label == "Magenta"


def test_empty_preset_rejected(show):
    show.execute("Fixture 1 At 50")
    with pytest.raises(ParseError):
        show.execute("Store Preset 2.1")


def test_sequence_master(show):
    show.execute("Fixture 1 At 100")
    show.execute("Store Sequence 3 Cue 1")
    show.execute("Go Sequence 3")
    show.execute("Sequence 3 At 50")
    assert show.current_values()[1]["Dimmer"] == 50
    assert show.render()[1][0] == 128
