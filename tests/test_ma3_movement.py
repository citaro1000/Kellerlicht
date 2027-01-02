"""Bewegungen aus grandMA3: Kreise, deren Form nur in der Kurve steckt, und gespiegelte Flügel. Alle Daten sind erfunden."""
import math
import zipfile

import pytest

from kellerlicht.engine import Phaser, Show
from kellerlicht.fixtures import Library
from kellerlicht.importers.ma3xml import import_ma3_xml
from kellerlicht.matricks import MAtrick, from_ma_xml
from kellerlicht.parser import ParseError

# Zwei Movingheads: "Kopf" schwenkt 360 Grad, "Arm" nur 180. Tilt läuft andersherum, wie es manche GDTF-Dateien angeben.
GDTF = """<GDTF DataVersion="1.2"><FixtureType Name="{0}" LongName="Keller {0}" Manufacturer="Test"><DMXModes>
<DMXMode Name="Basic"><DMXChannels>
<DMXChannel Offset="1,2"><LogicalChannel Attribute="Pan"><ChannelFunction Attribute="Pan" DMXFrom="0/1" Default="32768/2"
  PhysicalFrom="-{1}" PhysicalTo="{1}"/></LogicalChannel></DMXChannel>
<DMXChannel Offset="3,4"><LogicalChannel Attribute="Tilt"><ChannelFunction Attribute="Tilt" DMXFrom="0/1" Default="32768/2"
  PhysicalFrom="90" PhysicalTo="-90"/></LogicalChannel></DMXChannel>
</DMXChannels></DMXMode></DMXModes></FixtureType></GDTF>"""
MIRROR = 'XWings="2" XinvW="Yes" PhaserTransform="Mirror"'


def _steps(fid, attribute, *steps, kind="RelativePhys"):
    """Mehrstufiger Wert mit freien Griffen: je Step Wert, Griff hinaus, Griff hinein."""
    return f'<Phaser IDType="0" ID="{fid}" Attribute="{attribute}">' + "".join(
        f'<Step Function="{attribute}" {kind}="{value}" Accel="{out}" AccelSplineType="Free" Decel="{into}" '
        'DecelSplineType="Free" Trans="100" Width="100"/>' for value, out, into in steps) + "</Phaser>"


# Tilt ±18 Grad. Pan steht in beiden Steps auf 0, seine ±18 Grad kommen aus Griffen von 24 Grad: 24 / 360 = 6,6667 %
def _circle(fid, pan=6.6667):
    return _steps(fid, "Pan", (0, pan, -pan), (0, -pan, pan)) + _steps(fid, "Tilt", (18, 0, 0), (-18, 0, 0))


def _group(name, *ids):
    return f'<Group Name="{name}"><SelectionData>' + "".join(
        f'<Item IDType="0" ID="{fid}" X="{x}"/>' for x, fid in enumerate(ids)) + "</SelectionData></Group>"


def _recipe(preset, extra=MIRROR, group="Alle"):
    return f'<StandardRecipe Selection="Default.Groups.{group}" Values="Default.PresetPools.Position.{preset}" {extra}/>'


def _preset(name, content):
    return f'<Preset Name="{name}"><PresetData>{content}</PresetData></Preset>'


@pytest.fixture
def show(tmp_path):
    lib = Library(tmp_path / "lib")
    for name, pan in (("Kopf", 180), ("Arm", 90)):
        with zipfile.ZipFile(lib.folder / f"{name}.gdtf", "w") as z:
            z.writestr("description.xml", GDTF.format(name, pan))
    lib.rescan()
    s = Show(lib, tmp_path / "show.json")
    s.execute('Patch Fixture 1 Thru 8 Type "Keller Kopf" Address 1.1')
    s.execute('Patch Fixture 11 Thru 12 Type "Keller Arm" Address 1.101')
    return s


def _load(show, presets, cues, groups=_group("Alle", 1, 2, 3, 4), rest=""):
    """Je Eintrag in cues entsteht eine Sequenz. Zurück kommt die Show nach Speichern und Laden."""
    path = show.library.folder / "pool.xml"
    path.write_text(f'<GMA3><Pool Name="Default"><PresetPools><Presets Name="Position" PresetMode="Universal">{presets}</Presets>'
                    f"</PresetPools><Groups>{groups}</Groups>{rest}<Sequences>" + "".join(
                        f'<Sequence Name="S{n}"><Cue No="1"><Part>{c}</Part></Cue></Sequence>' for n, c in enumerate(cues))
                    + "</Sequences></Pool></GMA3>", encoding="utf-8")
    import_ma3_xml(show, path)
    again = Show(show.library)
    again.load_data(show.to_json())
    assert again.to_json() == show.to_json()
    return again


def _path(show, fid, attribute, sequence=1, per=100.0):
    """Abstand von der Ruhelage an acht Zeitpunkten eines Durchlaufs (2 s), in Prozent oder Grad (per = Schwenkbereich)."""
    for s in show.sequences.values():
        s.current = None
    show.execute(f"Go Sequence {sequence}")
    start = math.ceil(show.sequences[sequence].fade_start / 2) * 2 + 10
    rest = show.defaults(fid)[attribute]
    return [round((show.current_values(start + i / 4)[fid][attribute] - rest) * per / 100, 6) for i in range(8)]


def _turned(values):
    return pytest.approx([-v for v in values], abs=0.01)


def test_curve_without_steps():
    """Die Griffe allein machen aus zwei gleichen Steps eine Bewegung, ohne Griffe ändert sich nichts an alten Phasern."""
    p = Phaser([1], "Pan", "steps", steps=[0, 0], speed=60, widths=[100, 100], transitions=[100, 100], relative=True,
               leaving=[8, -8], arriving=[-8, 8])
    assert [round(p.value(0, t), 2) for t in (0, 0.5, 1, 1.5)] == [0, -6, 0, 6]
    assert [p.mirrored(-1).value(0, t / 7) for t in range(14)] == pytest.approx([-p.value(0, t / 7) for t in range(14)])
    assert {p.mirrored(0).value(0, t / 7) for t in range(14)} == {0}
    half = Phaser([1], "Pan", "steps", steps=[0, 10], speed=60, widths=[100, 100], transitions=[100, 100],
                  leaving=[None, 0], arriving=[None, None])
    assert half.value(0, 1.5) == pytest.approx(5) and half.value(0, 1.25) == pytest.approx(2.5)      # ohne Griff gerade
    assert half.value(0, 0.25) > 7.6                                                                 # mit Griff weich los
    assert not {"leaving", "arriving"} & Phaser([1], steps=[0, 1]).to_dict().keys()


def test_circle_moves_pan_and_tilt(show):
    show = _load(show, _preset("Rund", _circle(99)), [_recipe("Rund", "")])
    pan, tilt = _path(show, 1, "Pan", per=360), _path(show, 1, "Tilt", per=180)
    assert max(pan) > 12 and min(pan) < -12
    assert [math.hypot(a, b) for a, b in zip(pan, tilt)] == pytest.approx([18] * 8, rel=0.03)     # rund, nicht nur auf und ab


def test_circle_from_other_fixture(show):
    """Die Griffe zählen in Prozent des Geräts, von dem das Preset stammt. In Grad bleibt der Kreis gleich groß."""
    show = _load(show, _preset("Rund", _circle(1)), [_recipe("Rund", "")], _group("Alle", 1, 11))
    assert _path(show, 11, "Pan", per=180) == pytest.approx(_path(show, 1, "Pan", per=360), abs=0.01)


def test_mirror_in_recipe(show):
    """Der zweite Flügel schwenkt andersherum, Tilt bleibt gleich. Bei ungerader Anzahl schwenkt die Mitte nicht."""
    still = '<Phaser IDType="0" ID="99" Attribute="{}"><Step Function="{}" AbsolutePhys="{}"/></Phaser>'
    fixed = still.format("Pan", "Pan", 36) + still.format("Tilt", "Tilt", 9)
    mixed = still.format("Pan", "Pan", 36) + _steps(99, "Tilt", (18, 0, 0), (-18, 0, 0))
    show = _load(show, _preset("Rund", _circle(99)) + _preset("Fest", fixed) + _preset("Gemischt", mixed), [
        _recipe("Rund"), _recipe("Rund", group="Drei"), _recipe("Fest"), _recipe("Gemischt"),
        _recipe("Rund", MIRROR + ' InvertX="Yes"'), _recipe("Rund", MIRROR + ' InvertStyle="Tilt"'),
        _recipe("Rund", 'XinvW="Yes" PhaserTransform="Mirror"'), _recipe("Rund", 'XWings="2" XinvW="Yes"'),
        _recipe("Rund", MIRROR + ' Xinv="Yes"')],
        _group("Alle", 1, 2, 3, 4) + _group("Drei", 1, 2, 3))
    pan, tilt = _path(show, 1, "Pan"), _path(show, 1, "Tilt")
    assert _path(show, 2, "Pan") == pytest.approx(pan)
    assert _path(show, 3, "Pan") == _turned(pan) and _path(show, 4, "Pan") == _turned(pan)
    assert _path(show, 4, "Tilt") == pytest.approx(tilt)
    assert _path(show, 3, "Pan", 2) == _turned(pan) and set(_path(show, 2, "Pan", 2)) == {0}
    assert _path(show, 2, "Tilt", 2) == pytest.approx(tilt)
    values = lambda n: {f: v.get("Pan") for f, v in show.sequences[n].cues[1.0].values.items()}
    assert values(3) == {1: 60, 2: 60, 3: 40, 4: 40}
    assert {v["Tilt"] for v in show.sequences[3].cues[1.0].values.values()} == {45}
    assert set(values(4).values()) == {60}            # bewegt sich etwas im Preset, spiegelt MA nur das
    assert _path(show, 1, "Pan", 5) == _turned(pan) and _path(show, 4, "Pan", 5) == pytest.approx(pan)
    assert _path(show, 4, "Pan", 6) == pytest.approx(pan) and _path(show, 4, "Tilt", 6) == _turned(tilt)
    for n in (7, 8):                                  # ohne Flügel oder ohne "Mirror" wirkt der Schalter nicht
        assert _path(show, 4, "Pan", n) == pytest.approx(pan)
    # Xinv gehört zur Unterauswahl X. Ohne sie ändert der Schalter nichts, so steht es auch in Exporten.
    assert _path(show, 1, "Pan", 9) == pytest.approx(pan) and _path(show, 4, "Pan", 9) == _turned(pan)


def test_mirror_from_matricks_object(show):
    """Das Spiegeln kann auch im MAtricks-Objekt stehen. Ein „No“ gilt nur, wenn das Rezept selbst spiegelt."""
    pool = '<MAtricks><MAtrick Name="Flügel" XWings="2" XinvW="Yes" PhaserTransform="Mirror"/></MAtricks>'
    ref = 'MAtricks="Default.MAtricks.Flügel" XinvW="No"'
    show = _load(show, _preset("Rund", _circle(99)),
                 [_recipe("Rund", ref), _recipe("Rund", ref + ' PhaserTransform="Mirror"')], rest=pool)
    pan = _path(show, 1, "Pan")
    assert _path(show, 4, "Pan") == _turned(pan)
    assert _path(show, 4, "Pan", 2) == pytest.approx(pan)
    # dieselbe Verteilung im Programmer, erst mit einem Preset, dann mit einem eigenen Phaser
    show.execute("Off Sequence 1")
    show.execute("Off Sequence 2")
    show.execute("MAtricks 1")
    assert "Pan gespiegelt" in show.matricks.describe()
    show.execute("Fixture 1 Thru 4 At Preset 2.1")
    now = show.current_values(0.5)
    assert abs(now[1]["Pan"] - 50) > 3 and now[4]["Pan"] - 50 == pytest.approx(50 - now[1]["Pan"], abs=0.01)
    assert now[4]["Tilt"] == pytest.approx(now[1]["Tilt"])
    show.execute("ClearAll")                    # setzt auch die Verteilung zurück
    assert show.matricks == MAtrick()
    show.execute("MAtricks 1")
    show.execute("Fixture 1 Thru 4")
    show.execute('Phaser Steps 60 50 Speed 60 Trans 0 Attribute "Pan"')
    assert [show.current_values(0.1)[f]["Pan"] for f in (1, 4)] == [60, 40]


def test_cooked_values_are_mirrored_already(show):
    """Was MA fertig berechnet hat, enthält die Spiegelung schon."""
    done = "".join(_steps(fid, "Pan", (0, s * 6, s * -6), (0, s * -6, s * 6)).replace("<Phaser", '<Phaser Cooked="AbsPreset"')
                   for fid, s in ((1, 1), (2, 1), (3, -1), (4, -1)))
    show = _load(show, _preset("Rund", _circle(99)), [_recipe("Rund") + f"<PresetData>{done}</PresetData>"])
    assert _path(show, 4, "Pan") == _turned(_path(show, 1, "Pan")) and max(_path(show, 1, "Pan")) > 3


def test_movement_follows_group(show):
    """Tasten, die eine Gruppe neu zusammensetzen: Kreis und Spiegelung gehen auf die neuen Geräte über."""
    pairs = _group("Zone", 1, 2) + _group("Paar", 3, 4) + "".join(_group(f"Dummy {n}", n) for n in (7, 8))
    macro = "".join(f'<MacroLine Command="{c}"/>' for c in (
        "ClearAll", "SelectFixtures Group 3", "SelectFixtures Group 2", "Store Group 1 /Overwrite", "ClearAll"))
    still = '<Phaser IDType="0" ID="99" Attribute="Pan"><Step Function="Pan" AbsolutePhys="36"/></Phaser>'
    show = _load(show, _preset("Rund", _circle(99)) + _preset("Fest", still),
                 [_recipe("Rund", group="Zone"), _recipe("Fest", group="Zone")], pairs,
                 f'<Macros><Macro Name="Neu">{macro}</Macro></Macros>')
    before = show.to_json()["sequences"]
    pan = _path(show, 1, "Pan")
    show.execute("Fixture 1 Thru 2")
    show.execute("Store Group 1")               # dieselben Geräte: Es kommt dasselbe heraus wie beim Import
    assert _path(show, 1, "Pan") == pytest.approx(pan) and _path(show, 2, "Pan") == _turned(pan)
    assert show.to_json()["sequences"][1]["cues"][0]["values"] == before[1]["cues"][0]["values"]
    show.execute("Go Macro 1")
    assert show.groups[1].fixtures == [7, 3, 4]
    assert _path(show, 3, "Pan") == pytest.approx(pan) and _path(show, 4, "Pan") == _turned(pan)
    assert set(_path(show, 1, "Pan")) == {0} and not show.sequences[1].cues[1.0].links
    assert {f: v["Pan"] for f, v in show.sequences[2].cues[1.0].values.items() if v} == {7: 60, 3: 60, 4: 40}
    for line in ("ClearAll", "SelectFixtures Group 3", "SelectFixtures Group 4", "Store Group 9"):
        show.execute(line)
    assert show.groups[9].fixtures == [7, 8] and not show.groups[9].grid      # einzelne Geräte: der Reihe nach


def test_signs():
    line = lambda n: [(x, 0) for x in range(n)]
    sign = lambda n=8, **how: MAtrick(mirror="Pan", **how).signs(line(n))
    assert sign(4, wings=2, invert="w") == [1, 1, -1, -1]
    assert sign(5, wings=2, invert="w") == [1, 1, 0, -1, -1]
    assert sign(4, wings=2, invert="rw") == [-1, -1, 1, 1]
    assert sign(4, wings=2, invert="wx") == [1, 1, -1, -1] and sign(4, x=1, group=2, invert="x") == [-1] * 4
    assert sign(block=2, invert="b") == [1, 1, -1, -1] * 2
    assert sign(group=2, invert="g") == [1, 1, -1, -1] * 2
    assert sign(4, invert="w") == [1] * 4 and MAtrick(wings=2, invert="w").signs(line(4)) == [1] * 4
    both = MAtrick(wings=2, y_wings=2, mirror="Pan", invert="w", y_invert="w")
    assert both.signs([(0, 0), (1, 0), (0, 1), (1, 1)]) == [1, -1, -1, 1]
    m = from_ma_xml({"XWings": "2", "XinvW": "Yes", "InvertX": "Yes", "PhaserTransform": "Mirror", "InvertStyle": "Pan and Tilt"})
    assert (m.mirror, m.invert) == ("Pan Tilt", "rw") and MAtrick(**m.to_dict()) == m
    assert not {"mirror", "invert", "y_invert"} & MAtrick(wings=2).to_dict().keys()


def test_copied_preset_keeps_movement(show):
    """Kopien von Bewegungs-Presets bewegen sich auch, und ein neuer Aufruf ersetzt die laufende Bewegung."""
    show = _load(show, _preset("Rund", _circle(99)), [])
    show.execute("Copy Preset 2.1 At Preset 2.5")
    assert show.preset_holds("2.1", "2.5")
    show.execute("Fixture 1 At Preset 2.5")
    assert {p.attribute for p in show.prog_phasers} == {"Pan", "Tilt"}
    show.execute("Fixture 1 At Preset 2.1")
    assert len(show.prog_phasers) == 2                # ersetzt, nicht doppelt


def _pool(*matricks):
    return "<MAtricks>" + "".join(f'<MAtrick Name="{name}" {how}/>' for name, how in matricks) + "</MAtricks>"


def _macros(**macros):
    return "<Macros>" + "".join(f'<Macro Name="{name}">' + "".join(f"<MacroLine Command='{c}'/>" for c in lines) + "</Macro>"
                                for name, lines in macros.items()) + "</Macros>"


def test_matricks_changed_by_macro(show):
    """Speichert ein Makro eine Verteilung um, bewegen sich die Cues, deren Rezepte sie benutzen, sofort anders."""
    pool = _pool(("Ziel", 'XWings="2"'), ("Spiegel", 'XinvW="Yes" PhaserTransform="Mirror"'), ("Glatt", ""), ("Fremd", 'XWings="2"'))
    macros = _macros(An=["ClearAll", "MAtricks 2", "Store MAtricks 1 /Merge /NoConfirmation"],
                     Aus=["ClearAll", "MAtricks 3", 'Store MAtricks "Zi*" /Merge'])
    fixed = '<Phaser IDType="0" ID="99" Attribute="Pan"><Step Function="Pan" AbsolutePhys="36"/></Phaser>'
    ref = 'MAtricks="Default.MAtricks.{}"'.format
    show = _load(show, _preset("Rund", _circle(99)) + _preset("Fest", fixed), [
        _recipe("Rund", ref("Ziel")), _recipe("Rund", ref("Fremd")), _recipe("Fest", ref("Ziel")) + _recipe("Fest", "", "Einer"),
        _recipe("Rund", ref("Ziel") + ' XWings="No Wings"')], _group("Alle", 1, 2, 3, 4) + _group("Einer", 4), pool + macros)
    assert [[r.source for r in s.cues[1.0].recipes] for s in show.sequences.values()] == [[1], [], [1, 0], [1]]
    pan = _path(show, 1, "Pan")
    assert _path(show, 4, "Pan") == pytest.approx(pan)
    saved = []
    show.save = lambda *a: saved.append(1)
    show.execute("Go Macro 1")
    assert show.matricks_pool[1].label == "Ziel" and not saved       # im Betrieb wird nicht jedes Mal gespeichert
    assert _path(show, 1, "Pan") == pytest.approx(pan) and _path(show, 4, "Pan") == _turned(pan)
    assert _path(show, 4, "Pan", 2) == pytest.approx(pan)                         # andere Verteilung
    assert _path(show, 4, "Pan", 4) == pytest.approx(pan)                         # das Rezept schaltet die Flügel selbst ab
    values = lambda: {f: v["Pan"] for f, v in show.sequences[3].cues[1.0].values.items()}
    assert values() == {1: 60, 2: 60, 3: 40, 4: 60}                              # das zweite Rezept gilt weiter als letztes
    again = Show(show.library)
    again.load_data(show.to_json())
    assert again.to_json() == show.to_json()
    show.execute("Go Macro 2")
    assert _path(show, 4, "Pan") == pytest.approx(pan) and values() == {1: 60, 2: 60, 3: 60, 4: 60}
    # Der Schalter steht noch in der Verteilung. Aus geht er wie in grandMA3 nur über die Eigenschaft.
    assert show.matricks_pool[1].invert == "w" and show.matricks_pool[1].wings == 2
    show.execute("Set MAtricks 1 Property 'XinvW' \"No\"")
    show.execute("Go Macro 1")
    assert show.matricks_pool[1].invert == "w"
    show.execute('Set MAtricks "Ziel" Property "XWings" "No Wings"')
    assert _path(show, 4, "Pan") == pytest.approx(pan) and show.matricks_pool[1].wings == 0


def test_matricks_commands(show):
    for line in ("Fixture 1 Thru 4", "MAtricksWings 2", "Phase 0 Thru 360", 'Store MAtricks 5 Label "Flügel"', "ClearAll",
                 "MAtricksBlock 2", "Store MAtricks 6", "MAtricks 5"):
        show.execute(line)
    # Laden ergänzt, was schon eingestellt ist. Ausdrücklich Ausgeschaltetes schaltet aus.
    assert (show.matricks.block, show.matricks.wings, show.matricks.phase_to) == (2, 2, 360)
    for line in ("MAtricksWings 1", "Store MAtricks 5 /m"):
        show.execute(line)
    assert show.matricks_pool[5] == MAtrick(block=2, wings=0, phase_from=0, phase_to=360, label="Flügel")
    show.execute("Copy MAtricks 6 At MAtricks 5")
    assert show.matricks_pool[5] == MAtrick(block=2, label="Flügel")
    show.execute('Copy MAtricks "Flügel" At 7')
    show.execute("Set MAtricks 7 Property 'XGroup' \"3\"")
    show.execute('Copy MAtricks 7 At "Flü*" /Merge')
    assert show.matricks_pool[5].group == show.matricks_pool[7].group == 3 and show.matricks_pool[6].group is None
    for line, error in (("MAtricks 99", "gibt es nicht"), ('Store MAtricks "Fehlt"', "gibt es nicht"),
                        ('Set MAtricks 5 Property "Farbe" "1"', "kennt KellerLicht nicht"),
                        ('Set MAtricks 5 Property "XinvW" "2"', "Yes oder No"), ("Store MAtricks 5 /weg", "Unbekannte Option")):
        with pytest.raises(ParseError, match=error):
            show.execute(line)


def test_matricks_tiles_in_layouts(show):
    """Kacheln von Verteilungen wählen sie aus, damit ein Makro sie in eine andere speichern kann."""
    layout = ('<Layouts><Layout Name="Tasten"><Element Object="Default.MAtricks.Spiegel" PosX="0" PosY="0" '
              'PositionW="100" PositionH="100"/></Layout></Layouts>')
    show = _load(show, _preset("Rund", _circle(99)), [_recipe("Rund")], rest=_pool(("Spiegel", 'XWings="2"')) + layout)
    tile = show.layouts[1].elements[0]
    assert (tile.kind, tile.ref, tile.label) == ("command", "MAtricks 1", "Spiegel")


def test_speed_from_matricks(show):
    """Die Verteilung kann das Tempo des Phasers ersetzen, auch nachdem sie sich geändert hat."""
    pool = _pool(("Tempo", 'SpeedFromX="60.00 BPM" SpeedToX="2 Hz"'), ("Gruppe", 'XGroup="2"'))
    change = _macros(Neu=["ClearAll", "MAtricks 2", "Store MAtricks 1 /Merge"])
    show = _load(show, _preset("Rund", _circle(99)), [_recipe("Rund", 'MAtricks="Default.MAtricks.Tempo"')], rest=pool + change)
    speeds = lambda: {f: p.speed for p in show.sequences[1].cues[1.0].phasers if p.attribute == "Pan" for f in p.fixtures}
    assert speeds() == {1: 60, 2: 80, 3: 100, 4: 120}
    show.execute("Go Macro 1")
    assert speeds() == {1: 60, 2: 120, 3: 60, 4: 120}


def test_nested_presets_do_not_count(show):
    """Ein Preset enthält im Export Kopien der Presets, auf die es verweist. Deren Werte gehören nicht dazu."""
    still = '<Phaser IDType="0" ID="1" Attribute="Pan"><Step Function="Pan" RelativePhys="9"/></Phaser>'
    nested = ('<Preset Name="Rund"><DependencyExport><Dependency Address="Default.PresetPools.Position.Ruhe">'
              f'{_preset("Ruhe", still)}</Dependency></DependencyExport><PresetData>{_circle(99)}</PresetData></Preset>')
    show = _load(show, nested, [_recipe("Rund", "")])
    assert _path(show, 1, "Pan") == pytest.approx(_path(show, 2, "Pan")) and max(_path(show, 1, "Pan")) > 3
