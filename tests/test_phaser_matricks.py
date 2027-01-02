import pytest

from kellerlicht.engine import Phaser, Show
from kellerlicht.fixtures import Library
from kellerlicht.matricks import MAtrick, from_ma_xml
from kellerlicht.parser import ParseError, parse


def test_step_phaser_hard_and_soft():
    p = Phaser([1], steps=[100, 0], speed=60, trans=0)
    assert p.value(0, 0.1) == 100 and p.value(0, 0.6) == 0
    soft = Phaser([1], steps=[100, 0], speed=60, trans=100)
    assert 0 < soft.value(0, 0.25) < 100           # mitten im Übergang
    assert soft.value(0, 0.0) == 100


def test_step_width_only_for_dimmer():
    p = Phaser([1], steps=[100, 100], speed=60, width=50, trans=0)
    assert p.value(0, 0.1) == 100 and p.value(0, 0.4) == 0
    pan = Phaser([1], attribute="Pan", steps=[80, 80], speed=60, width=50, trans=0)
    assert pan.value(0, 0.4) == 80


def test_matricks_positions():
    assert MAtrick(block=2).positions(6) == ([0, 0, 1, 1, 2, 2], 3)
    assert MAtrick(group=3).positions(6) == ([0, 1, 2, 0, 1, 2], 3)
    assert MAtrick(wings=2).positions(6) == ([0, 1, 2, 2, 1, 0], 3)
    pos, n = MAtrick(shuffle=1).positions(5)
    assert sorted(pos) == [0, 1, 2, 3, 4] and n == 5


def test_matricks_phases():
    assert MAtrick().phases(4, 0, 360) == [0, 90, 180, 270]      # zyklisch
    assert MAtrick().phases(3, 0, 180) == [0, 90, 180]           # von–bis
    assert MAtrick(wings=2).phases(4, 0, 360) == [0, 180, 180, 0]


def test_from_ma_xml():
    m = from_ma_xml({"XBlock": "No Block", "XGroup": "2", "XWings": "2",
                     "PhaseFromX": "0°", "PhaseToX": "360°"}, "Spiegel")
    assert (m.block, m.group, m.wings, m.phase_from, m.phase_to) == (0, 2, 2, 0, 360)     # 0 = ausdrücklich aus


def test_parser():
    c = parse("Phaser Steps 100 0 50 Speed 120 Trans 0 Width 50 Phase 0 Thru 180")
    assert c.params["steps"] == [100, 0, 50] and c.params["phase_range"] == (0, 180)
    assert parse("MAtricksWings 2").params == {"op": "wings", "value": 2}
    assert parse("Phase 0 Thru 360").params == {"op": "phase", "value": (0, 360)}
    assert parse("MAtricks 5").params == {"op": "recall", "value": 5}
    with pytest.raises(ParseError):
        parse("Phaser Steps 100")


@pytest.fixture
def show(tmp_path):
    s = Show(Library(tmp_path / "lib"), tmp_path / "show.json")
    s.execute('Patch Fixture 1 Thru 4 Type "Dimmer" Address 1.1')
    return s


def test_matricks_drive_phaser_and_store(show, tmp_path):
    show.execute("Fixture 1 Thru 4")
    show.execute("MAtricksWings 2")
    show.execute("Phaser Steps 100 0 Speed 60 Trans 0")
    p = show.prog_phasers[0]
    assert p.phases == [0, 180, 180, 0]
    vals = show.current_values(0.1)
    assert [round(vals[f]["Dimmer"]) for f in (1, 2, 3, 4)] == [100, 0, 0, 100]
    show.execute("Store Cue 1")
    show.execute("MAtricksReset")
    assert show.matricks.is_default()
    reloaded = Show(show.library, tmp_path / "show.json")
    assert reloaded.sequences[1].cues[1.0].phasers[0].phases == [0, 180, 180, 0]
