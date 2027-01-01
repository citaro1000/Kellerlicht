import struct
import zipfile

import pytest

from kellerlicht.engine import Show, SpeedMaster
from kellerlicht.fixtures import Library, load_gdtf
from kellerlicht.output.sacn import build_packet, multicast_ip
from kellerlicht.parser import ParseError, parse


# ------------------------------------------------------------- Parser

def test_thru_at():
    c = parse("Fixture 1 Thru 4 At 50")
    assert (c.action, c.fixtures, c.value) == ("at", [1, 2, 3, 4], 50)


def test_abbreviations_and_plus_minus():
    c = parse("f 1 t 6 - 3 + 9 at full")
    assert c.fixtures == [1, 2, 4, 5, 6, 9] and c.value == 100


def test_bare_numbers_select():
    assert parse("2 Thru 3").fixtures == [2, 3]


def test_attribute():
    c = parse('Fixture 2 Attribute "ColorAdd_R" At 30')
    assert c.attribute == "ColorAdd_R" and c.value == 30


def test_store_go():
    c = parse("Store Sequence 2 Cue 1.5 Fade 3")
    assert (c.sequence, c.cue, c.params["fade"]) == (2, 1.5, 3)
    assert parse("Go+").action == "go"
    assert parse("Goto Cue 4").cue == 4


def test_patch():
    c = parse('Patch Fixture 5 Type "RGB Par" Address 2.17')
    assert c.params == {"type": "RGB Par", "universe": 2, "address": 17}


def test_patch_range(tmp_path):
    s = Show(Library(tmp_path / "lib"))
    s.execute('Patch Fixture 11 Thru 13 Type "RGB Par" Address 1.100')
    assert [s.patch[f].address for f in (11, 12, 13)] == [100, 103, 106]


@pytest.mark.parametrize("bad", ["Fixture At 50", "Fixture 1 At 150", "Banane 3", "Store", "At"])
def test_errors(bad):
    with pytest.raises(ParseError):
        parse(bad)


# ------------------------------------------------------------- Engine

@pytest.fixture
def show(tmp_path):
    s = Show(Library(tmp_path / "lib"), tmp_path / "show.json")
    s.execute('Patch Fixture 1 Type "Dimmer" Address 1')
    s.execute('Patch Fixture 2 Type "RGB Par" Address 1.10')
    s.execute('Patch Fixture 3 Type "Moving Head 16bit" Address 1.20')
    return s


def test_dimmer_output(show):
    show.execute("Fixture 1 At 50")
    assert show.render()[1][0] == 128


def test_virtual_dimmer_rgb(show):
    show.execute("Fixture 2 At Full")
    assert list(show.render()[1][9:12]) == [255, 255, 255]
    show.execute('Fixture 2 Attribute "ColorAdd_G" At 0')
    show.execute("Fixture 2 At 50")
    assert list(show.render()[1][9:12]) == [128, 0, 128]


def test_16bit_and_defaults(show):
    out = show.render()[1]
    assert out[19] == 128 and out[20] == 0     # Pan-Default 50 % = 32768 (16 bit)
    show.execute('Fixture 3 Attribute "Pan" At 100')
    assert show.render()[1][19:21] == b"\xff\xff"


def test_overlap_rejected(show):
    with pytest.raises(ParseError):
        show.execute('Patch Fixture 9 Type "RGB Par" Address 1.11')


def test_cues_tracking_and_clear(show):
    show.execute("Fixture 1 At 100")
    show.execute("Store Cue 1")
    assert show.programmer == {}
    show.execute("Fixture 2 At 40")
    show.execute("Store Cue 2")
    show.execute("Go")
    assert show.render()[1][0] == 255
    show.execute("Go")
    out = show.render()[1]
    assert out[0] == 255            # Tracking: Fixture 1 bleibt aus Cue 1 an
    assert out[9] == 102
    show.execute("Off Sequence 1")
    assert show.render()[1][0] == 0


def test_programmer_overrides_playback(show):
    show.execute("Fixture 1 At 100")
    show.execute("Store Cue 1")
    show.execute("Go")
    show.execute("Fixture 1 At 10")
    assert show.render()[1][0] == 26
    show.execute("Clear")   # Auswahl weg
    show.execute("Clear")   # Programmer weg
    assert show.render()[1][0] == 255


def test_fade(show):
    show.execute("Fixture 1 At 100")
    show.execute("Store Cue 1 Fade 2")
    show.execute("Go")
    s = show.sequences[1]
    assert show.render(s.fade_start + 1.0)[1][0] == 128
    assert show.render(s.fade_start + 5.0)[1][0] == 255


def test_phaser(show):
    show.execute("Fixture 1 + 2")
    show.execute("Phaser Sinus Speed 60 Phase 0")
    vals = show.current_values(0.5)          # halbe Periode -> Maximum
    assert round(vals[1]["Dimmer"]) == 100 and round(vals[2]["Dimmer"]) == 100
    vals = show.current_values(1.0)
    assert round(vals[1]["Dimmer"]) == 0


def test_save_and_load(show, tmp_path):
    show.execute("Fixture 1 At 70")
    show.execute("Store Cue 1 Label \"Intro\"")
    s2 = Show(show.library, tmp_path / "show.json")
    assert set(s2.patch) == {1, 2, 3}
    assert s2.sequences[1].cues[1.0].label == "Intro"


def test_grandmaster(show):
    show.execute("Fixture 1 At 100")
    show.grandmaster = 50
    assert show.render()[1][0] == 128


# ------------------------------------------------------------- GDTF

GDTF_XML = """<?xml version="1.0" encoding="UTF-8"?>
<GDTF DataVersion="1.2"><FixtureType Name="TestSpot" LongName="Test Spot 2000" Manufacturer="ACME">
 <DMXModes><DMXMode Name="Basic" Geometry="Base"><DMXChannels>
  <DMXChannel Offset="1,2" Geometry="Yoke"><LogicalChannel Attribute="Pan">
     <ChannelFunction Default="32768/2"/></LogicalChannel></DMXChannel>
  <DMXChannel Offset="3" Geometry="Head"><LogicalChannel Attribute="Dimmer">
     <ChannelFunction Default="0/1"/></LogicalChannel></DMXChannel>
  <DMXChannel Offset="None" Geometry="Head"><LogicalChannel Attribute="Virtual"/></DMXChannel>
 </DMXChannels></DMXMode></DMXModes></FixtureType></GDTF>"""


def test_gdtf_import(tmp_path):
    f = tmp_path / "lib" / "test.gdtf"
    f.parent.mkdir()
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("description.xml", GDTF_XML)
    t = load_gdtf(f)
    assert t.name == "Test Spot 2000" and t.manufacturer == "ACME"
    m = t.mode("Basic")
    assert [c.attribute for c in m.channels] == ["Pan", "Dimmer"] and m.footprint == 3
    assert round(m.channels[0].default) == 50
    lib = Library(tmp_path / "lib")
    s = Show(lib)
    s.execute('Patch Fixture 1 Type "test spot" Address 1.1')
    s.execute("Fixture 1 At Full")
    assert list(s.render()[1][:3]) == [128, 0, 255]


# ------------------------------------------------------------- sACN

def test_sacn_packet():
    data = bytes(range(256)) * 2
    pkt = build_packet(b"\x01" * 16, "Test", 7, 42, data)
    assert len(pkt) == 638
    assert pkt[4:16] == b"ASC-E1.17\x00\x00\x00"
    assert struct.unpack("!H", pkt[16:18])[0] == 0x7000 | 622
    assert pkt[111] == 42                               # Sequenznummer
    assert struct.unpack("!H", pkt[113:115])[0] == 7   # Universe
    assert struct.unpack("!H", pkt[123:125])[0] == 513
    assert pkt[125] == 0 and pkt[126:] == data
    assert multicast_ip(7) == "239.255.0.7" and multicast_ip(300) == "239.255.1.44"


# ------------------------------------------------------------- Prioritäten

def _light(show, number, value, **prio):
    show.execute(f"Fixture 1 At {value}")
    show.execute(f"Store Sequence {number} Cue 1")
    if prio:
        show.execute(f'Set Sequence {number} Priority "{prio["priority"]}"')


def _dim(show, at=None):
    return round(show.current_values(at)[1]["Dimmer"])


def test_latest_sequence_wins(show):
    _light(show, 1, 30)
    _light(show, 9, 80)
    show.execute("Go Sequence 9")
    show.execute("Go Sequence 1")
    assert _dim(show) == 30                       # zuletzt gestartet, trotz kleinerer Nummer
    show.execute("Off Sequence 1")
    assert _dim(show) == 80                       # darunter ist alles noch da
    show.execute("Go Sequence 1")
    show.execute("Sequence 1 At 50")
    assert _dim(show) == 55                       # der Fader blendet vom Licht darunter über


def test_sequence_priority(show, tmp_path):
    for n, value, prio in ((1, 10, "Super"), (2, 20, "Swap"), (3, 30, "Highest"), (4, 40, "Low")):
        _light(show, n, value, priority=prio)
    _light(show, 5, 50)
    for n in (1, 2, 3, 4, 5):
        show.execute(f"Go Sequence {n}")
    show.execute("Fixture 1 At 90")
    assert _dim(show) == 10                       # Super sogar über dem Programmer
    show.execute("Off Sequence 1")
    assert _dim(show) == 90
    show.execute("ClearAll")
    for n, rest in ((2, 20), (3, 30), (5, 50), (4, 40)):
        assert _dim(show) == rest
        show.execute(f"Off Sequence {n}")
    _light(show, 6, 60, priority="HTP")
    show.execute("Go Sequence 6")
    show.execute("Go Sequence 5")
    assert _dim(show) == 60
    again = Show(show.library, tmp_path / "prio.json")
    again.load_data(show.to_json())
    assert [again.sequences[n].priority for n in (1, 2, 5)] == ["Super", "Swap", "LTP"]
    assert again.to_json() == show.to_json() and "priority" not in show.to_json()["sequences"][-2]
    for bad in ('Set Sequence 1 Priority "Quatsch"', 'Set Sequence 77 Priority "High"'):
        with pytest.raises(ParseError):
            show.execute(bad)


def test_temp_strobe_over_everything(show):
    """Strobe auf Zeit: Der Dimmer-Phaser liegt über allem, nach dem Loslassen ist das Licht von vorher zurück."""
    show.execute("Fixture 1")
    show.execute("Phaser Steps 100 0 Speed 60 Trans 0 Phase 0")
    show.execute("Store Sequence 2 Cue 1")
    show.execute('Set Sequence 2 Priority "Swap"')
    _light(show, 7, 70)
    show.execute("Go Sequence 7")
    show.press_sequence(2, "temp", True)
    show.execute("Go Sequence 7")                 # auch danach Gestartetes bleibt darunter
    assert {_dim(show, 1000 + t / 4) for t in range(4)} == {100, 0}
    show.press_sequence(2, "temp", False)
    assert _dim(show) == 70


def test_swap_lifts_only_the_dimmer(show):
    show.execute('Patch Fixture 1 Type "RGB Par" Address 9.1')
    show.execute('Fixture 1 Attribute "ColorAdd_R" At 20')
    _light(show, 1, 100, priority="Swap")
    show.execute('Fixture 1 Attribute "ColorAdd_R" At 60')
    _light(show, 2, 50)
    show.execute("Go Sequence 1")
    show.execute("Go Sequence 2")
    assert _dim(show) == 100 and show.current_values()[1]["ColorAdd_R"] == 60


def test_fade_starts_from_light_below(show):
    _light(show, 1, 100)
    show.execute("Fixture 1 At 50")
    show.execute("Store Sequence 2 Cue 1 Fade 10")
    show.execute("Go Sequence 1")
    show.execute("Go Sequence 2")
    assert 95 < _dim(show) <= 100                 # kein dunkles Loch am Anfang
    assert _dim(show, show.sequences[2].fade_start + 11) == 50


def test_color_button_works_before_switching(tmp_path):
    """Shows aus grandMA3 benennen ihre Farbsequenz um. Die Farbtaste findet sie auch unter dem anderen Namen."""
    s = Show(Library(tmp_path / "lib"))
    for line in ('Patch Fixture 1 Type "Dimmer" Address 1.1', "Fixture 1 At 70", "Store Sequence 1 Cue 1",
                 "Fixture 1 At 70", "Store Sequence 2 Cue 1",
                 'Label Sequence 1 "Farbe Eins"', "ClearAll"):
        s.execute(line)
    s.sequences[2].cues[1.0].command = 'Label Sequence 1 "FarbeZwei"; SetGlobalVariable "X" "1"'
    s.execute('Goto Cue 1 Sequence "Farbe Zwei"')
    assert s.sequences[1].current == 1 and s.sequences[1].label == "Farbe Eins"
    for bad in ('Goto Cue 1 Sequence "*Zwei"', 'Goto Cue 1 Sequence "Fremd"', 'Set Sequence "Farbe Zwei" Priority High'):
        with pytest.raises(ParseError):
            s.execute(bad)


def test_speed_master(tmp_path):
    s = Show(Library(tmp_path / "lib"), tmp_path / "show.json")
    for line in ('Patch Fixture 1 Type "Dimmer" Address 1.1', "Fixture 1", "Phaser Ramp Speed 60", "Store Sequence 1 Cue 1",
                 "Go Sequence 1", 'SpeedMaster 1 At 120', 'Label SpeedMaster 1 "BPM"', 'Set Sequence 1 SpeedMaster "bpm"'):
        s.execute(line)
    m = s.speed_masters[1]
    def speed():                                     # Durchläufe pro Minute
        a, b = (s.current_values(m.since + t)[1]["Dimmer"] for t in (0, 0.01))
        return (b - a) % 100 / 100 / 0.01 * 60
    assert speed() == pytest.approx(120)
    s.execute("Set Sequence 1 SpeedScale 0.5")
    assert speed() == pytest.approx(60)
    now = m.since + 7.3
    before = s.current_values(now)[1]["Dimmer"]
    m.set_bpm(200, now)                              # Tempowechsel: kein Sprung
    assert s.current_values(now)[1]["Dimmer"] == pytest.approx(before) and speed() == pytest.approx(100)
    s.save()
    again = Show(Library(tmp_path / "lib"), tmp_path / "show.json")
    assert (again.speed("BPM").bpm, again.sequences[1].speed_master, again.sequences[1].speed_scale) == (200, 1, 0.5)
    s.execute('Set Sequence 1 SpeedMaster "None"')
    assert speed() == pytest.approx(30)              # der Multiplikator gilt auch ohne Speed Master
    for bad in ('SpeedMaster "Gibtsnicht" At 100', "SpeedMaster 0 At 100", "Set Sequence 1 SpeedScale 0", "Set Sequence 9 SpeedMaster 1"):
        with pytest.raises(ParseError):
            s.execute(bad)
    assert "speed_master" not in str(Show(Library(tmp_path / "lib")).to_json())


def test_tap_tempo():
    m = SpeedMaster(1)
    assert not m.tap(now=100.0) and m.bpm == 60
    assert m.tap(now=100.5) and m.bpm == 120
    assert m.tap(0.4, now=101.7) and m.bpm == 133.3      # der Abstand vom Gerät zählt, nicht die Ankunft
    assert m.beats(101.7) % 1 == 0                       # der Schlag liegt auf dem Tippen
    assert m.tap(0.8, now=102.5) and m.bpm == 75         # deutlich anderes Tempo: neu gemittelt
    assert not m.tap(0.01) and not m.tap(20.0) and not m.tap(float("nan")) and m.bpm == 75
