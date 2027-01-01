"""Import einer einzelnen Sequenz im Exportformat von grandMA3 (XML, DataVersion 2.5).

Die Datei ist für diesen Test von Hand geschrieben, alle Namen, Nummern und Werte sind erfunden.
"""
import pytest

from kellerlicht.engine import Show
from kellerlicht.fixtures import Library, _guess_nofeature, Channel
from kellerlicht.importers.ma3xml import import_ma3_xml

POOLS = "ShowData.DataPools.Default"


def _dep(address: str, number: str, content: str) -> str:
    return f'<Dependency Address="{POOLS}.{address}" AddressNum="14.14.1.{number}">{content}</Dependency>'


def _value(fixture: int, attribute: str, value: float) -> str:
    return (f'<Phaser IDType="0" ID="{fixture}" Attribute="{attribute}" Selective="Global">'
            f'<Step Function="{attribute}" Absolute="{value}"/></Phaser>')


def _recipe(group: str, preset: str, extra: str = "", enabled: str = "Yes") -> str:
    return (f'<StandardRecipe Name="{group} / {preset}" Active="Yes" XGroup="2" XWings="2" Enabled="{enabled}" '
            f'Selection="Default.Groups.{group}" Values="{POOLS}.PresetPools.{preset}">{extra}</StandardRecipe>')


# Fixture 950 gibt es im Patch nicht: Die Presets sind "Universal" und gelten für alle passenden Geräte.
FULL = _dep("PresetPools.Dimmer.Voll", "5.1.21", '<Preset Name="Voll" PresetMode="Universal"><PresetData Size="1">'
            + _value(950, "Dimmer", 100) + "</PresetData></Preset>")
WHITE = _dep("PresetPools.Color.21", "5.4.21", '<Preset PresetMode="Universal"><PresetData Size="3">'
             + "".join(_value(950, f"ColorRGB_{c}", 100) for c in "RGB") + "</PresetData></Preset>")
# Zwei Steps, zehn Durchläufe je Sekunde: Speed und Measure sind Festkommazahlen mit 2^24
FLASH = _dep("PresetPools.Dimmer.Blitz", "5.1.22", '<Preset Name="Blitz" PresetMode="Universal"><PresetData Size="1">'
             f'<Phaser IDType="0" ID="950" Attribute="Dimmer" Speed="{10 << 24}" SpeedMaster="None" Measure="{1 << 24}" '
             'Selective="Global"><Step Function="Dimmer" Absolute="100" Accel="0" Decel="0" Trans="0" Width="50"/>'
             '<Step Function="Dimmer" Absolute="0" Accel="0" Decel="0" Trans="0" Width="100"/></Phaser>'
             "</PresetData></Preset>")
FRONT = _dep("Groups.Vorn", "6.31", '<Group Name="Vorn"><SelectionData Size="1"><Item IDType="0" ID="901" X="0" Y="0" Z="0"/>'
             "</SelectionData></Group>")
COLORS = _dep("Groups.Bunt", "6.32", '<Group Name="Bunt"><SelectionData Size="1"><Item IDType="0" ID="1" X="0" Y="0" Z="0"/>'
              "</SelectionData></Group>")
MIRROR = _dep("MAtricks.Spiegel", "11.12", '<MAtrick Name="Spiegel" Active="Yes" XGroup="2" YGroup="No Group" XWings="2" '
              'YWings="No Wings" XBlock="No Block" PhaseFromX="0°" PhaseToX="360°"/>')

EXPORT = f'''<?xml version="1.0" encoding="UTF-8"?>
<GMA3 DataVersion="2.5.0.3">
    <Sequence Name="Blitz vorn" Tracking="No" Priority="Swap" SpeedScale="One">
        <Cue Name="OffCue" Release="Yes">
            <Part CueInFade="1.000"/>
            <Part Name="Meldung" Command="Lua &quot;Printf(&apos;aus&apos;)&quot;"/>
        </Cue>
        <Cue Name="CueZero" No="  0">
            <Part/>
            <Part Name="Meldung" Command="Lua &quot;Printf(&apos;an&apos;)&quot;"/>
        </Cue>
        <Cue Name="Hell" No="  1">
            <Part Name="Hell" CueInFade="0.500">
                <DependencyExport Size="3">{FULL}{WHITE}{FLASH}</DependencyExport>
                <PresetData Size="1">
                    <Phaser IDType="0" ID="901" Attribute="Dimmer" AbsPreset="uDimmer.Voll" Selective="Selective"
                            Cooked="AbsPreset,RelPreset,Fade,Delay,Speed,Phase,GridPos,Measure,N">
                        <Step Function="Dimmer" Absolute="*100"/>
                    </Phaser>
                </PresetData>
                {_recipe("Vorn", "Dimmer.Voll", f'<DependencyExport Size="2">{FRONT}{MIRROR}</DependencyExport>')}
                {_recipe("Bunt", "Color.21", f'<DependencyExport Size="1">{COLORS}</DependencyExport>')}
                {_recipe("Vorn", "Dimmer.Blitz", enabled="No")}
            </Part>
        </Cue>
    </Sequence>
</GMA3>
'''


@pytest.fixture
def export(tmp_path):
    path = tmp_path / "blitz.xml"
    path.write_text(EXPORT, encoding="utf-8")
    return path


@pytest.fixture
def show(tmp_path):
    s = Show(Library(tmp_path / "lib"), tmp_path / "show.json")
    s.execute('Patch Fixture 901 Thru 902 Type "Dimmer" Address 1.1')
    s.execute('Patch Fixture 1 Type "RGB Par" Address 1.10')
    return s


def test_import_sequence(show, export, tmp_path):
    res = import_ma3_xml(show, export)
    seq = show.sequences[res.sequence]
    assert seq.label == "Blitz vorn"
    assert list(seq.cues) == [1.0]           # OffCue (ohne Nummer) und leere CueZero fallen weg
    cue = seq.cues[1.0]
    assert cue.fade == 0.5
    assert cue.values[901] == {"Dimmer": 100.0}
    show.execute(f"Go Sequence {res.sequence}")
    assert show.render(show.sequences[res.sequence].fade_start + 1)[1][0] == 255
    assert show.matricks_pool[12].label == "Spiegel"
    assert (show.matricks_pool[12].group, show.matricks_pool[12].wings) == (2, 2)
    assert any("Lua" in w for w in res.warnings)
    # bleibt nach Neustart erhalten
    assert Show(show.library, tmp_path / "show.json").sequences[res.sequence].label == seq.label


def test_import_pools(show, export):
    res = import_ma3_xml(show, export)
    assert show.groups[31].label == "Vorn" and show.groups[31].fixtures == [901]
    assert set(res.presets) >= {"1.21", "4.21"}
    # Universal-Preset aus MA wirkt auch auf Fixtures ohne eigene Werte; ColorRGB_* wird zu ColorAdd_*
    color = show.presets[(4, 21)]
    assert color.universal
    show.execute("Fixture 1 At Preset 4.21")
    assert show.programmer[1] == {"ColorAdd_R": 100.0, "ColorAdd_G": 100.0, "ColorAdd_B": 100.0}


def test_occupied_pool_not_overwritten(show, export):
    show.execute("Fixture 1")
    show.execute('Store Group 31 Label "Meins"')
    res = import_ma3_xml(show, export)
    assert show.groups[31].label == "Meins"
    assert any("Gruppen-Platz" in w for w in res.warnings)


def test_rejects_other_xml(show, tmp_path):
    f = tmp_path / "x.xml"
    f.write_text("<foo/>")
    with pytest.raises(ValueError):
        import_ma3_xml(show, f)


def test_nofeature_guess():
    chans = [Channel("NoFeature", [1]), Channel("NoFeature@Main Module", [2]),
             Channel("NoFeature@Main Module#2", [3]), Channel("NoFeature#3", [4])]
    _guess_nofeature("Dummy - LED - RGBA", chans)
    assert [c.attribute for c in chans] == ["ColorAdd_R", "ColorAdd_G", "ColorAdd_B", "ColorAdd_RY"]
    other = [Channel("NoFeature", [1])]
    _guess_nofeature("Dummy - Smoke", other)
    assert other[0].attribute == "NoFeature"


def test_multistep_phaser_from_recipe(show, tmp_path):
    """Das abgeschaltete Rezept mit dem Preset "Blitz" einschalten: MA-Steps werden zum Step-Phaser."""
    import xml.etree.ElementTree as ET
    root = ET.fromstring(EXPORT.encode("utf-8"))
    for rec in root.iter("StandardRecipe"):
        if "Blitz" in rec.get("Name", ""):
            rec.set("Enabled", "Yes")
    for part in root.iter("Part"):      # die fertig berechneten Werte kennen dieses Rezept nicht
        for data in part.findall("PresetData"):
            part.remove(data)
    f = tmp_path / "strobe.xml"
    ET.ElementTree(root).write(f, encoding="utf-8", xml_declaration=True)
    res = import_ma3_xml(show, f)
    ph = show.sequences[res.sequence].cues[1.0].phasers
    assert len(ph) == 1
    p = ph[0]
    assert p.fixtures == [901] and p.steps == [100.0, 0.0]
    assert p.speed == 600.0 and p.widths == [50.0, 100.0] and p.transitions == [0.0, 0.0] and p.beats == 1.0
