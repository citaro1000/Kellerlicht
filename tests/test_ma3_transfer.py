"""Ganze Show aus grandMA3: Data Pool (XML) und Patch (MVR), Empfang über HTTP und das Lua-Plugin."""
import asyncio
import base64
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile

import pytest
from aiohttp.test_utils import TestClient, TestServer

from kellerlicht.engine import Phaser, Show
from kellerlicht.fixtures import Library, load_gdtf
from kellerlicht.importers.ma3xml import import_ma3_xml
from kellerlicht.matricks import MAtrick
from kellerlicht.ma3_transfer import PLUGIN, plugin_xml
from kellerlicht.ui_objects import Layout, LayoutElement, PanelElement

from test_shows import make_app

GDTF = """<GDTF DataVersion="1.2"><FixtureType Name="Spot" LongName="Keller Spot" Manufacturer="Test"><DMXModes>
<DMXMode Name="Basic"><DMXChannels>
<DMXChannel Offset="1"><LogicalChannel Attribute="Dimmer"><ChannelFunction Attribute="Dimmer" DMXFrom="0/1"
  PhysicalFrom="0" PhysicalTo="1"/></LogicalChannel></DMXChannel>
<DMXChannel Offset="2,3"><LogicalChannel Attribute="Pan"><ChannelFunction Attribute="Pan" DMXFrom="0/1"
  PhysicalFrom="270" PhysicalTo="-270"/></LogicalChannel></DMXChannel>
<DMXChannel Offset="4"><LogicalChannel Attribute="Gobo1Pos">
  <ChannelFunction Attribute="Gobo1Pos" DMXFrom="0/1" PhysicalFrom="0" PhysicalTo="360"/>
  <ChannelFunction Attribute="Gobo1PosRotate" DMXFrom="128/1" PhysicalFrom="-100" PhysicalTo="100"/>
</LogicalChannel></DMXChannel>
</DMXChannels></DMXMode></DMXModes></FixtureType></GDTF>"""

FIXTURE = """<Fixture name="Spot {0}" uuid="{0}"><GDTFSpec>spot.gdtf</GDTFSpec><GDTFMode>Basic</GDTFMode>
<Addresses><Address break="0">{1}</Address></Addresses><FixtureID>{0}</FixtureID>
<FixtureIDNumeric>{0}</FixtureIDNumeric></Fixture>"""

# Aufbau wie ein echter Data-Pool-Export aus MA3 2.x: Nummer = Position, Lücken als NullChild
POOL = """<?xml version="1.0" encoding="UTF-8"?>
<GMA3 DataVersion="2.5.0.3"><Pool Name="Default">
 <PresetPools>
  <Presets Name="Dimmer" PresetMode="Universal"><NullChild/>
   <Preset Name="Voll"><PresetData Size="1"><Phaser IDType="0" ID="1" Attribute="Dimmer" Selective="Global">
     <Step Function="Dimmer" Absolute="100"/></Phaser></PresetData></Preset></Presets>
  <Presets Name="Position" PresetMode="Selective">
   <Preset Name="Mitte" PresetModeInternal="Global"><PresetData Size="1"><Phaser IDType="0" ID="77" Attribute="Pan">
     <Step Function="Pan" AbsolutePhys="-135"/></Phaser></PresetData></Preset></Presets>
 </PresetPools>
 <Groups><NullChild/><NullChild/><Group Name="Alle&#xD;Spots"><SelectionData Size="2">
   <Item IDType="0" ID="1"/><Item IDType="0" ID="2"/></SelectionData></Group></Groups>
 <Sequences><Sequence Name="Default"><Cue Name="OffCue"><Part/></Cue></Sequence><NullChild/>
  <Sequence Name="Szene A"><Cue Name="Start" No="  1"><Part CueInFade="2.000">
    <StandardRecipe Selection="ShowData.DataPools.Default.Groups.'Alle&#xD;Spots'"
      Values="ShowData.DataPools.Default.PresetPools.Dimmer.Voll"/>
    <StandardRecipe Selection="ShowData.DataPools.Default.Groups.'Alle&#xD;Spots'"
      Values="ShowData.DataPools.Default.PresetPools.Position.Mitte"/></Part></Cue></Sequence>
  <Sequence Name="Szene B"><Cue No="1"><Part><PresetData Size="1"><Phaser IDType="0" ID="2" Attribute="Dimmer">
    <Step Function="Dimmer" Absolute="50"/></Phaser></PresetData></Part></Cue></Sequence>
  <Sequence Name="Nur Befehl"><Cue No="1"><Part Command="Lua 'x'"/></Cue></Sequence></Sequences>
 <Macros><Macro Name="Start"><MacroLine Command="Go+ Sequence 3"/></Macro>
  <Macro Name="Plugin"><MacroLine Command="Go+ Sequence 3"/><MacroLine Command="SetUserVariable x 1"/></Macro></Macros>
 <MAtricks><MAtrick Name="Zwei" XGroup="2"/></MAtricks>
 <Pages><Page>{nulls}<Exec Object="ShowData.DataPools.Default.Sequences.Szene B"/></Page></Pages>
 <Layouts><Layout Name="Bühne">
  <Element Object="ShowData.DataPools.Default.Sequences.Szene A" PosX="-100" PosY="0" PositionW="100" PositionH="100"/>
  <Element Object="ShowData.DataPools.Default.Macros.Start" PosX="0" PosY="-100" PositionW="100" PositionH="100"/>
  <Element Object="ShowData.DataPools.Default.Plugins.X" PosX="0" PosY="0"/></Layout></Layouts>
</Pool></GMA3>""".replace("{nulls}", "<NullChild/>" * 101)      # Position 102 = Executor 202


@pytest.fixture
def files(tmp_path):
    with zipfile.ZipFile(tmp_path / "spot.gdtf", "w") as z:
        z.writestr("description.xml", GDTF)
    with zipfile.ZipFile(tmp_path / "rig.mvr", "w") as z:
        z.writestr("GeneralSceneDescription.xml", "<GeneralSceneDescription><Scene><Layers><Layer><ChildList>"
                   + FIXTURE.format(1, 1) + FIXTURE.format(2, 11)
                   + "</ChildList></Layer></Layers></Scene></GeneralSceneDescription>")
        z.write(tmp_path / "spot.gdtf", "spot.gdtf")
    (tmp_path / "pool.xml").write_text(POOL, encoding="utf-8")
    return tmp_path


def test_physical_values(files):
    dim, pan, gobo = load_gdtf(files / "spot.gdtf").modes[0].channels
    assert pan.percent("Pan", 0) == 50 and pan.percent("Pan", -135) == 75      # auch umgekehrter Bereich
    assert pan.percent("Pan", 300) is None
    assert gobo.percent("Gobo1PosRotate", -100) == pytest.approx(128 / 255 * 100)
    assert gobo.percent("Gobo1Pos", 360) == pytest.approx(127 / 255 * 100)
    assert gobo.percent("Zoom", 1) is None


def test_import_pool(files):
    lib = Library(files / "lib")
    lib.folder.joinpath("spot.gdtf").write_bytes((files / "spot.gdtf").read_bytes())
    lib.rescan()
    show = Show(lib)
    show.execute('Patch Fixture 1 Thru 2 Type "Keller Spot" Address 1.1')
    res = import_ma3_xml(show, files / "pool.xml")
    assert res.sequences == [3, 4] and res.groups == [3]
    assert show.groups[3].label == "Alle Spots" and show.groups[3].fixtures == [1, 2]
    assert show.presets[(1, 2)].universal
    cue = show.sequences[3].cues[1.0]
    assert cue.fade == 2 and cue.values == {1: {"Dimmer": 100.0, "Pan": 75.0}, 2: {"Dimmer": 100.0, "Pan": 75.0}}
    # globales Grad-Preset eines nicht gepatchten Geräts gilt für die passenden eigenen
    assert show.presets[(2, 1)].values == {1: {"Pan": 75.0}, 2: {"Pan": 75.0}}
    assert show.matricks_pool[1].group == 2
    assert show.pages == {1: {202: 4}}
    assert {n: m.lines for n, m in show.macros.items()} == {1: ["Go+ Sequence 3"]}
    a, b = show.layouts[1].elements
    assert (a.kind, a.ref, a.x, a.y) == ("sequence", "3", 0, 0) and (b.kind, b.ref) == ("macro", "1")
    assert b.x == a.w and b.y == a.h
    notes = " ".join(res.warnings)
    assert "ohne Lichtwerte" in notes and "Makros mit Befehlen" in notes and "Layout-Elemente" in notes
    Show(lib).load_data(show.to_json())


def test_relative_values(files):
    """Relative Werte (z. B. Lauf um eine Position) kommen zum absoluten Wert hinzu."""
    lib = Library(files / "lib")
    lib.folder.joinpath("spot.gdtf").write_bytes((files / "spot.gdtf").read_bytes())
    lib.rescan()
    show = Show(lib)
    show.execute('Patch Fixture 1 Thru 2 Type "Keller Spot" Address 1.1')
    f = files / "rel.xml"
    f.write_text("""<GMA3><Sequence Name="Rel"><Cue No="1"><Part><PresetData>
      <Phaser IDType="0" ID="1" Attribute="Pan"><Step Function="Pan" AbsolutePhys="0" RelativePhys="-54"/></Phaser>
      <Phaser IDType="0" ID="2" Attribute="Pan"><Step Function="Pan" RelativePhys="-54" Trans="0"/><Step Function="Pan" Trans="0"/></Phaser>
      <Phaser IDType="0" ID="1" Attribute="Dimmer"><Step Function="Dimmer" Absolute="80" Relative="30"/></Phaser>
      <Phaser IDType="0" ID="2" Attribute="Dimmer"><Step Function="Dimmer" Fremd="1"/></Phaser>
      </PresetData></Part></Cue></Sequence></GMA3>""")
    res = import_ma3_xml(show, f)
    show.execute("Go Sequence 1")
    start = show.sequences[1].fade_start + 5
    seen = [show.current_values(start + i / 10) for i in range(20)]
    assert all(v[1]["Pan"] == pytest.approx(60) and v[1]["Dimmer"] == 100 for v in seen)
    assert {round(v[2]["Pan"], 3) for v in seen} == {0.0, 10.0}
    assert any("Fremd, Function" in w for w in res.warnings)
    again = Show(lib)
    again.load_data(show.to_json())
    assert again.to_json() == show.to_json() and any(p.relative for p in again.sequences[1].cues[1.0].phasers)
    show.execute("Off Sequence 1")
    show.execute("Fixture 1")
    show.execute("Phaser Sinus Speed 60")
    show.execute("Store Sequence 2 Cue 1")
    assert all("relative" not in p for p in show.to_json()["sequences"][1]["cues"][0]["phasers"])


def _sequences(show, folder, body):
    f = folder / "pool2.xml"
    f.write_text(f'<GMA3><Pool Name="Default">{body}</Pool></GMA3>', encoding="utf-8")
    return import_ma3_xml(show, f)


def test_phaser_timing(files):
    """Berechnete Rezepte (*), Werte aus Presets in den Steps (?), Tempo in Hertz, Breite und Übergang je Step."""
    show = Show(Library(files / "lib"))
    show.execute('Patch Fixture 1 Thru 2 Type "Dimmer" Address 1.1')
    phaser = """<Phaser IDType="0" ID="{}" Attribute="Dimmer" Speed="*33554432" Measure="*67108864" Phase="{}"
      Cooked="AbsPreset"><Step Function="Dimmer" Integrated="Dimmer.100" Absolute="?100" Width="*100" Trans="*0"/>
      <Step Function="Dimmer" Absolute="*Specials:Release" Width="*100" Trans="*0"/>
      <Step Function="Dimmer" Absolute="*20" Width="*100" Trans="*50"/></Phaser>"""
    value = '<Phaser IDType="0" ID="1" Attribute="Dimmer"><Step Function="Dimmer" Absolute="{}"/></Phaser>'
    res = _sequences(show, files, f"""<Sequences>
      <Sequence Name="FX"><Cue No="1"><Part><StandardRecipe Selection="x" Values="y"/><PresetData>
        {phaser.format(1, 0)}{phaser.format(2, 180)}</PresetData></Part></Cue></Sequence>
      <Sequence Name="Spur"><Cue No="1"><Part><PresetData>{value.format(60)}</PresetData></Part></Cue>
        <Cue No="2"><Part><PresetData>{value.format("Specials:Release")}</PresetData></Part></Cue></Sequence>
      <Sequence Name="Einzeln" Tracking="No"><Cue No="1"><Part><PresetData>{value.format(60)}</PresetData></Part></Cue>
        <Cue No="2" Name="Leer"><Part><PresetData>{value.format("Specials:Release")}</PresetData></Part></Cue></Sequence>
      </Sequences>""")
    assert not res.warnings
    show = _reload(show)
    p, = show.sequences[1].cues[1.0].phasers
    assert (p.speed, p.beats, p.widths, p.transitions, p.phases) == (120, 4, [100] * 3, [0, 0, 50], [0, 180])
    # 2 Schläge je Sekunde, ein Durchlauf dauert 2 s: 100 %, durchlässig, Übergang auf 20 %, halten
    at = [p.value(0, t, base=60) for t in (0.1, 0.6, 1.125, 1.3, 1.9, 2.1)]
    assert at == pytest.approx([100, 60, 40, 20, 20, 100])
    assert p.value(1, 0.1, 60) == p.value(0, 1.1, 60)
    s = show.sequences[2]
    assert s.tracked_state(1.0) == {1: {"Dimmer": 60}} and s.tracked_state(2.0) == {1: {}}
    s = show.sequences[3]
    assert not s.tracking and s.tracked_state(1.0) == {1: {"Dimmer": 60}} and s.tracked_state(2.0) == {}


def _reload(show):
    again = Show(show.library)
    again.load_data(show.to_json())
    assert again.to_json() == show.to_json()
    return again


def test_color_picker(files):
    """Tasten, die per Befehl die Cue einer anderen Sequenz wählen, auch über Namen, * und Variablen."""
    show = Show(Library(files / "lib"))
    show.execute('Patch Fixture 1 Type "Dimmer" Address 1.1')
    cue = ('<Cue No="{0}" Name="{1}"><Part><PresetData><Phaser IDType="0" ID="1" Attribute="Dimmer">'
           '<Step Function="Dimmer" Absolute="{0}0"/></Phaser></PresetData></Part></Cue>')
    button = '<Sequence Name="{}"><Cue No="1"><Part Command="{}"/></Cue></Sequence>'
    pick = "Lua &quot;notify(1,true)&quot;; Goto Cue &quot;{0}&quot; Sequence &quot;Mix Ton&quot;; " \
           "Off Sequence &quot;Knopf *&quot; - Sequence &quot;Knopf {0}&quot;"
    res = _sequences(show, files, f"""<Macros>
       <Macro Name="Außen"><MacroLine Command="Go+ Macro &quot;Innen"/></Macro>
       <Macro Name="Innen"><MacroLine Command="Goto Cue &quot;Blau&quot; Sequ &quot;*ton&quot;; Off Seq &quot;Knopf*&quot;"/></Macro>
       <Macro Name="Fremd"><MacroLine Command="Blind On"/></Macro></Macros><Sequences>
      <Sequence Name="MixTon">{cue.format(1, "Rot")}{cue.format(2, "Blau")}</Sequence>
      {button.format("Knopf Rot", pick.format("Rot"))}{button.format("Knopf Blau", pick.format("Blau"))}
      {button.format("Fremd", "ClearAll; Assign Appearance 1 At Appearance 2")}
      {button.format("Fremdes Makro", "Go+ Macro &quot;Fremd&quot;")}
      {button.format("Nur Variable", "SetGlobalVariable &quot;a&quot; &quot;b&quot;")}
      {button.format("Umschalten", "SetGlobalVariable &quot;M&quot; &quot;Mix2 Ton&quot;; Label Sequence 1 $m")}
      </Sequences><Layouts><Layout Name="Farben">
        <Element Object="ShowData.DataPools.Default.Sequences.'Knopf Rot'" PosX="0" PosY="0" Width="50" Height="50"/>
        <Element Object="ShowData.DataPools.Default.Sequences.'Knopf Blau'" PosX="1550" PosY="0" Width="50" Height="50"/>
      </Layout></Layouts>""")
    assert res.sequences == [1, 2, 3, 7] and sorted(res.macros) == [1, 2]
    assert any("Cues mit MA-Befehlen" in w for w in res.warnings)
    assert [(e.x, e.w) for e in show.layouts[1].elements] == [(0, 2), (62, 2)] and show.layouts[1].cols == 64
    assert [v.main for v in show.views.values() if v.label == "Farben"] == ["layout:1"]
    show = _reload(show)
    on = lambda: {s.label: s.current for s in show.sequences.values() if s.current is not None}
    show.execute("Go Sequence 2")
    assert on() == {"MixTon": 1, "Knopf Rot": 1} and show.current_values()[1]["Dimmer"] == 10
    show.execute("Go Sequence 3")
    assert on() == {"MixTon": 2, "Knopf Blau": 1}
    show.execute('Go Sequence "Knopf Rot"')
    show.execute('Macro "außen"')
    assert on() == {"MixTon": 2}
    show.execute("Go Sequence 7")
    assert show.sequences[1].label == "Mix2 Ton"
    assert "gibt es nicht" in show.execute("Go Sequence 2")         # die Cue läuft trotzdem
    assert show.sequences[2].current == 1
    with pytest.raises(Exception, match="nicht gesetzt"):
        show.execute("Label Sequence 1 $fehlt")


def test_copy_preset(files):
    """Copy Preset ändert die Cues, die das Ziel-Preset benutzen, direkt oder über einen Step."""
    show = Show(Library(files / "lib"))
    show.execute('Patch Fixture 1 Thru 3 Type "Dimmer" Address 1.1')
    def ph(fid, steps, more=""):
        return f'<Phaser IDType="0" ID="{fid}" Attribute="Dimmer" {more}>{steps}</Phaser>'
    def st(value, more=""):
        return f'<Step Function="Dimmer" Absolute="{value}" Trans="0" {more}/>'
    presets = "".join(f'<Preset Name="{n}"><PresetData>{ph(99, x)}</PresetData></Preset>' for n, x in [
        ("Hell", st(80)), ("Blitz", st(100) + st(0)), ("Frei", st("Specials:Release")), ("Wahl", st(10)),
        ("FX", st("?10", 'Integrated="Dimmer.Wahl"') + st(50))])
    copy = '<Cue No="{0}"><Part Command="ClearAll; Copy Preset 1.{0} At Preset 1.4 /Overwrite /NoConfirmation"/></Cue>'
    ref = 'ShowData.DataPools.Default.PresetPools.Dimmer.'
    res = _sequences(show, files, f"""<PresetPools><Presets Name="Dimmer" PresetMode="Global">{presets}</Presets></PresetPools>
      <Groups><Group Name="Alle"><SelectionData><Item IDType="0" ID="1"/><Item IDType="0" ID="2"/></SelectionData></Group>
      <Group Name="Eins"><SelectionData><Item IDType="0" ID="1"/></SelectionData></Group></Groups><Sequences>
      <Sequence Name="Rezept"><Cue No="1"><Part><StandardRecipe Selection="Default.Groups.Alle" Values="{ref}Wahl"/></Part></Cue></Sequence>
      <Sequence Name="Fertig"><Cue No="1"><Part><StandardRecipe Selection="Default.Groups.Eins" Values="{ref}Wahl"/>
        <PresetData>{ph(1, st("*10"), 'AbsPreset="uDimmer.Wahl" Cooked="AbsPreset"')}{ph(3, st("7"))}</PresetData></Part></Cue></Sequence>
      <Sequence Name="Steps"><Cue No="1"><Part><PresetData>{ph(2, st("?10", 'Integrated="*Dimmer.Wahl"') + st(50))}
        </PresetData></Part></Cue></Sequence>
      <Sequence Name="Tasten">{copy.format(1)}{copy.format(2)}{copy.format(3)}</Sequence></Sequences>""")
    assert res.sequences == [1, 2, 3, 4]
    show = _reload(show)
    a, b, c = (show.sequences[n].cues[1.0] for n in (1, 2, 3))
    assert a.values == {1: {"Dimmer": 10}, 2: {"Dimmer": 10}} and b.values == {1: {"Dimmer": 10}, 3: {"Dimmer": 7}}
    assert "3 Cues" in show.execute("Copy Preset 1.1 At 1.4")
    assert a.values == {1: {"Dimmer": 80}, 2: {"Dimmer": 80}} and b.values == {1: {"Dimmer": 80}, 3: {"Dimmer": 7}}
    assert c.phasers[0].steps == [80, 50] == show.presets[(1, 5)].phasers[0].steps
    show.execute("Goto Cue 2 Sequence 4")                        # Phaser als Quelle
    assert [(p.fixtures, p.steps) for p in a.phasers + b.phasers] == [([1, 2], [100, 0]), ([1], [100, 0])]
    assert not any(a.values.values()) and b.values[3] == {"Dimmer": 7}
    show = _reload(show)
    a = show.sequences[1].cues[1.0]
    show.execute("Goto Cue 3 Sequence 4")                        # gibt den Wert frei
    assert not a.phasers and a.values == {1: {"Dimmer": None}, 2: {"Dimmer": None}}
    show.execute("Go Sequence 1")
    assert show.current_values()[1]["Dimmer"] == 0
    show.execute("Copy Preset 1.1 At 1.4 /Merge")
    assert show.current_values()[1]["Dimmer"] == 80 and show.presets[(1, 4)].label == "Frei"
    show.execute("Fixture 3")
    show.execute("At Preset 1.4")
    show.state()
    for bad in ("Copy Preset 1.9 At 1.4", "Copy Preset 1.1 At 2.4", "Copy Preset 1.1 At 1.4 /Quatsch"):
        with pytest.raises(Exception):
            show.execute(bad)


def test_group_selection(files):
    """Makros, die eine Gruppe neu speichern, verschieben die Rezepte darauf, samt Muster wie „jede zweite Reihe“."""
    show = Show(Library(files / "lib"))
    show.execute('Patch Fixture 1 Thru 12 Type "RGB Par" Address 1.1')
    def group(name, ids):
        items = "".join(f'<Item IDType="0" ID="{i}" X="{n}" Y="{n // 2}"/>' for n, i in enumerate(ids))
        return f'<Group Name="{name}"><SelectionData>{items}</SelectionData></Group>'
    red = "".join(f'<Phaser IDType="0" ID="99" Attribute="ColorRGB_{c}"><Step Absolute="{v}"/></Phaser>'
                  for c, v in (("R", 100), ("G", 0), ("B", 0)))
    recipe = '<StandardRecipe Selection="Default.Groups.Einzeln" Values="Default.PresetPools.{}" {}/>'
    macro = "".join(f'<MacroLine Command="{c}"/>' for c in (
        "ClearAll", "Blind", "Go+ Macro 77", "Grid 0/0/0 ;SelectFixtures Group $Eins", "SelectFixtures Group$Zwei",
        "Store Group 1 /Overwrite /NoConfirmation", "Cook Sequence &quot;*&quot; /Overwrite", "ClearAll", "Blind Off"))
    choose = "SetGlobalVariable &quot;{}&quot; &quot;{}&quot;; go Macro &quot;Update"
    _sequences(show, files, f"""<PresetPools>
      <Presets Name="Dimmer" PresetMode="Universal"><Preset Name="Voll"><PresetData><Phaser IDType="0" ID="99"
        Attribute="Dimmer"><Step Absolute="100"/></Phaser></PresetData></Preset></Presets>
      <Presets Name="Color" PresetMode="Universal"><Preset Name="Rot"><PresetData>{red}</PresetData></Preset></Presets>
      </PresetPools>
      <Groups>{group("Einzeln", [12])}{group("Links", [1, 2, 3, 4, 5])}{group("Rechts", [6, 7])}</Groups>
      <Macros><Macro Name="Update">{macro}</Macro></Macros><Sequences>
      <Sequence Name="Alle"><Cue No="1"><Part>{recipe.format("Dimmer.Voll", "")}{recipe.format("Color.Rot", "")}</Part></Cue></Sequence>
      <Sequence Name="Muster"><Cue No="1"><Part>{recipe.format("Dimmer.Voll", 'Y="1" YGroup="2"')}</Part></Cue></Sequence>
      <Sequence Name="Wahl"><Cue No="1"><Part Command="{choose.format("Eins", "Links")}"/></Cue>
        <Cue No="2"><Part Command="{choose.format("Zwei", "Rechts")}"/></Cue>
        <Cue No="3"><Part Command="{choose.format("*", "Aus")}"/></Cue></Sequence></Sequences>""")
    show = _reload(show)
    lit = lambda n: sorted(f for f, v in show.sequences[n].cues[1.0].values.items() if v.get("Dimmer"))
    assert lit(1) == [12]
    assert "Befehl der Cue" not in show.execute("Go Sequence 3")
    assert lit(1) == [1, 2, 3, 4, 5] and lit(2) == [1, 2, 5]         # Reihen 0, 0, 1, 1, 2
    assert show.sequences[1].cues[1.0].values[3]["ColorAdd_R"] == 100 and not show.selection
    show = _reload(show)
    show.variables["eins"] = "Links"
    show.execute("Goto Cue 2 Sequence 3")
    assert lit(1) == [1, 2, 3, 4, 5, 6, 7]
    show.execute("Goto Cue 3 Sequence 3")
    assert lit(1) == [] and show.groups[1].fixtures == []


def test_group_switches_survive_import(files):
    """Tasten, die eine Farbgruppe aus Gerätegruppen zusammensetzen: Stand aus der Datei, Umschalten, Anzeige."""
    show = Show(Library(files / "lib"))
    show.execute('Patch Fixture 1 Thru 9 Type "RGB Par" Address 1.1')
    def group(name, ids):
        items = "".join(f'<Item IDType="0" ID="{i}"/>' for i in ids)
        return f'<Group Name="{name}"><SelectionData>{items}</SelectionData></Group>'
    red = "".join(f'<Phaser IDType="0" ID="99" Attribute="ColorRGB_{c}"><Step Absolute="{v}"/></Phaser>'
                  for c, v in (("R", 100), ("G", 0), ("B", 0)))
    # Gerätegruppen A (1, 2) und B (3, 4), ausgeschaltet stehen dafür die Dummys 8 und 9 in der Farbgruppe
    off = {"A": "Aus A", "B": "Aus B"}
    def switch(g, c, wild=""):
        return (f'<Sequence Name="{g} Zone{c}"><Cue No="1" Name="On"><Part Command="{wild}SetGlobalVariable &quot;Z{c}{g}&quot; '
                f'&quot;{g}&quot;; Go+ Macro &quot;{g} Zone{c}&quot;"/></Cue><Cue No="2" Name="Off"><Part Command="'
                f'SetGlobalVariable &quot;Z{c}{g}&quot; &quot;{off[g]}"/></Cue></Sequence>')
    def macros(c, other):
        pick = "".join(f'<MacroLine Command="Goto Cue &quot;Off&quot; Sequence &quot;{{0}} Zone{n}&quot;"/>' for n in (7, other))
        one = lambda g: f'<Macro Name="{g} Zone{c}">{pick.format(g)}<MacroLine Command="Go+ Macro &quot;Neu {c}&quot;"/></Macro>'
        return one("A") + one("B") + (
            f'<Macro Name="Neu {c}"><MacroLine Command="ClearAll"/><MacroLine Command="SelectFixtures Group $Z{c}A"/>'
            f'<MacroLine Command="SelectFixtures Group $Z{c}B"/><MacroLine Command="Store Group &quot;Farbe {c}&quot; /Overwrite"/>'
            '<MacroLine Command="ClearAll"/></Macro>')
    wild = "SetGlobalVariable &quot;Z *&quot; &quot;Aus A&quot;;"
    color = ('<Sequence Name="Licht {0}"><Cue No="1" Name="Rot"><Part><StandardRecipe Selection="Default.Groups.Farbe {0}" '
             'Values="Default.PresetPools.Color.Rot"/></Part></Cue></Sequence>')
    _sequences(show, files, f"""<PresetPools>
      <Presets Name="Color" PresetMode="Universal"><Preset Name="Rot"><PresetData>{red}</PresetData></Preset></Presets>
      </PresetPools>
      <Groups>{group("A", [1, 2])}{group("B", [3, 4])}{group("Aus A", [8])}{group("Aus B", [9])}
        {group("Farbe 1", [3, 4, 8])}{group("Farbe 2", [1, 2, 9])}</Groups>
      <Macros>{macros(1, 2)}{macros(2, 1)}</Macros><Sequences>{color.format(1)}{color.format(2)}
      {switch("A", 1)}{switch("B", 1)}{switch("A", 2, wild)}{switch("B", 2)}</Sequences>""")
    show = _reload(show)
    on = lambda: {s["label"] for s in show.state()["sequences"] if s["current"] is not None and "Zone" in s["label"]}
    red = lambda: [f for f in range(1, 5) if show.current_values()[f].get("ColorAdd_G") == 0]      # Vorgabe ist Weiß
    assert on() == {"B Zone1", "A Zone2"} and not show.running_state()
    show.execute('Go Sequence "Licht 1"')
    assert red() == [3, 4]
    assert "'A Zone7' gibt es nicht" in show.execute('Go Macro "A Zone1"')     # fehlt, der Rest des Makros läuft trotzdem
    show.execute('Go Sequence "A Zone1"')
    assert on() == {"A Zone1", "B Zone1"} and red() == [1, 2, 3, 4]
    show = _reload(show)
    assert on() == {"A Zone1", "B Zone1"}                      # auch nach dem Neustart
    show.execute('Toggle Sequence 4')
    assert on() == {"A Zone1"}
    show.execute('Go Sequence "A Zone2"')                  # „Z *“ trifft Z1B nicht
    assert on() == {"A Zone2"} and show.variables["z1b"] == "Aus B"
    show.execute('Go Sequence "B Zone1"')
    show.execute('Go Sequence "Licht 1"')
    assert red() == [3, 4] and sorted(show.groups[5].fixtures) == [3, 4, 8]


def test_recipes_with_filters(files):
    """Rezepte mit Filter: nur die erlaubten Attribute, auch in halb berechneten Parts und nach einem Gruppenwechsel."""
    show = Show(Library(files / "lib"))
    show.execute('Patch Fixture 1 Thru 4 Type "RGB Par" Address 1.1')
    look = "".join(f'<Phaser IDType="0" ID="99" Attribute="{a}"><Step Absolute="{v}"/></Phaser>'
                   for a, v in (("Dimmer", 30), ("ColorRGB_R", 100), ("ColorRGB_G", 0), ("ColorRGB_B", 0)))
    def rule(tag, name, *attrs, extra=""):
        names = f"<Attributes>{''.join(f'<I>{a}</I>' for a in attrs)}</Attributes>" if attrs else ""
        return f'<{tag} Name="{name}">{names}<FilterRuleCollect>{extra}</FilterRuleCollect></{tag}>'
    def recipe(flt, values="Color.Look"):
        return f'<StandardRecipe Selection="Default.Groups.Alle" Values="Default.PresetPools.{values}" Filter="Default.{flt}"/>'
    def done(*fids):                       # von MA berechneter Dimmer
        return "<PresetData>" + "".join(f'<Phaser IDType="0" ID="{f}" Attribute="Dimmer" Cooked="AbsPreset">'
                                        '<Step Absolute="*100"/></Phaser>' for f in fids) + "</PresetData>"
    def seq(name, body):
        return f'<Sequence Name="{name}"><Cue No="1"><Part>{body}</Part></Cue></Sequence>'
    dimmer, color = recipe("Worlds.Offen", "Dimmer.Voll"), recipe("Filters.Farbe")
    _sequences(show, files, f"""<PresetPools>
      <Presets Name="Dimmer" PresetMode="Universal"><Preset Name="Voll"><PresetData><Phaser IDType="0" ID="99"
        Attribute="Dimmer"><Step Absolute="100"/></Phaser></PresetData></Preset></Presets>
      <Presets Name="Color" PresetMode="Universal"><Preset Name="Look"><PresetData>{look}</PresetData></Preset></Presets>
      </PresetPools>
      <Groups><Group Name="Alle"><SelectionData>{"".join(f'<Item IDType="0" ID="{i}"/>' for i in (1, 2, 3))}</SelectionData></Group></Groups>
      <Filters>{rule("Filter", "Farbe", "ColorRGB_R", "ColorRGB_G", "ColorRGB_B")}{rule("Filter", "Farbrad", "Color1")}
        {rule("Filter", "Auswahl", extra="<FilterRuleSelection/>")}</Filters>
      <Worlds>{rule("World", "Offen")}{rule("World", "Links")}</Worlds>
      <Macros><Macro Name="Update"><MacroLine Command="Store Group 1 /Overwrite"/></Macro></Macros><Sequences>
      {seq("Halb", color + dimmer + recipe("Filters.Farbrad") + done(1, 2, 3))}{seq("Offen", color)}
      {seq("Unklar", recipe("Filters.Auswahl") + dimmer + done(1, 2, 3))}
      {seq("World", recipe("Worlds.Links", "Dimmer.Voll") + done(1))}
      {seq("Teil", color + done(1).replace("Dimmer", "ColorRGB_R").replace("*100", "*40"))}</Sequences>""")
    show = _reload(show)
    cue = lambda n: show.sequences[n].cues[1.0]
    red = {"ColorAdd_R": 100, "ColorAdd_G": 0, "ColorAdd_B": 0}
    assert cue(1).values == {f: {**red, "Dimmer": 100} for f in (1, 2, 3)}      # Dimmer 30 hält der Filter zurück
    assert cue(2).values == {f: red for f in (1, 2, 3)}
    assert cue(3).values == {f: {"Dimmer": 100} for f in (1, 2, 3)}             # Filter, der sich nicht nachrechnen lässt
    assert cue(4).values == {1: {"Dimmer": 100}} and not cue(4).recipes         # diese World lässt nur Gerät 1 durch
    assert cue(5).values == {1: {**red, "ColorAdd_R": 40}, 2: red, 3: red}      # die Farbe ist nur für Gerät 1 berechnet
    show.execute("Fixture 4")
    show.execute("Store Group 1")
    lit = lambda n: {f: v for f, v in cue(n).values.items() if any(x is not None for x in v.values())}
    assert lit(1) == {4: {**red, "Dimmer": 100}} and lit(2) == {4: red}


def test_color_phaser_from_presets(files):
    """Farbphaser, deren Steps auf Presets verweisen: MA berechnet manchmal nur die anderen Rezepte einer Cue."""
    show = Show(Library(files / "lib"))
    show.execute('Patch Fixture 1 Thru 4 Type "RGB Par" Address 1.1')
    def color(fid, *steps, more=""):
        return "".join(f'<Phaser IDType="0" ID="{fid}" Attribute="ColorRGB_{c}" {more}>' + "".join(
            f'<Step Absolute="{rgb[i]}" {x}/>' for rgb, x in steps) + "</Phaser>" for i, c in enumerate("RGB"))
    full = "".join(f'<Phaser IDType="0" ID="{f}" Attribute="Dimmer" AbsPreset="uDimmer.Voll" Cooked="AbsPreset">'
                   '<Step Absolute="*100"/></Phaser>' for f in (1, 2, 3, 4))
    red, blue = ("?100", "?0", "?0"), ("?0", "?0", "?100")
    fx = color(99, (red, 'Integrated="uColor.Rot"'), (blue, 'Integrated="uColor.Blau"'))
    recipe = ('<StandardRecipe Selection="Default.Groups.Alle" Values="ShowData.DataPools.Default.PresetPools.{}" '
              'Enabled="Yes"/>')
    items = "".join(f'<Item IDType="0" ID="{i}"/>' for i in (1, 2, 3, 4))
    both = recipe.format("Color.FX") + recipe.format("Dimmer.Voll")
    own = color(4, (("0", "100", "0"), ""))                        # von Hand gespeichert, gewinnt gegen das Rezept
    done = "".join(color(f, (("*0", "*100", "*0"), ""), more='Cooked="AbsPreset"') for f in (1, 2, 3, 4))
    _sequences(show, files, f"""<PresetPools>
      <Presets Name="Dimmer" PresetMode="Universal"><Preset Name="Voll"><PresetData><Phaser IDType="0" ID="99"
        Attribute="Dimmer"><Step Absolute="100"/></Phaser></PresetData></Preset></Presets>
      <Presets Name="Color" PresetMode="Universal">
        <Preset Name="Rot"><PresetData>{color(99, (red, ""))}</PresetData></Preset>
        <Preset Name="Blau"><PresetData>{color(99, (blue, ""))}</PresetData></Preset>
        <Preset Name="FX"><PresetData>{fx}</PresetData></Preset></Presets></PresetPools>
      <Groups><Group Name="Alle"><SelectionData>{items}</SelectionData></Group></Groups><Sequences>
      <Sequence Name="Teilweise" Priority="Swap"><Cue No="1"><Part>{both}<PresetData>{full}{own}</PresetData></Part></Cue></Sequence>
      <Sequence Name="Fertig"><Cue No="1"><Part>{both}<PresetData>{full}{done}</PresetData></Part></Cue></Sequence>
      </Sequences>""")
    show = _reload(show)
    rgb = lambda fid, t: [round(show.current_values(t)[fid][f"ColorAdd_{c}"]) for c in "RGB"]
    def seen(fid):
        return {tuple(rgb(fid, 1000 + t / 2)) for t in range(4)}      # Anfang und Ende der Übergänge
    assert [show.sequences[n].priority for n in (1, 2)] == ["Swap", "LTP"]
    show.execute("Go Sequence 1")
    assert len(seen(1)) > 1 and len(seen(3)) > 1 and all(g == 0 for _, g, _ in seen(1))
    assert show.current_values()[1]["Dimmer"] == 100 and seen(4) == {(0, 100, 0)}
    show.execute("Off")
    show.execute("Go Sequence 2")                                   # schon berechnet: Rezept nicht noch einmal
    assert not show.sequences[2].cues[1.0].phasers and seen(1) == {(0, 100, 0)}
    show.execute("Off")

    # dasselbe Preset direkt auf eine Auswahl
    show.execute("Fixture 1 Thru 3 At Preset 4.3")
    assert len(seen(1)) > 1 and len(show.prog_phasers) == 3 and not any(show.programmer.values())
    show.execute("Fixture 1 At Preset 4.1")                         # festes Preset löst den Phaser wieder ab
    assert seen(1) == {(100, 0, 0)} and len(seen(2)) > 1
    show.execute("Fixture 1 Thru 3 At Preset 4.3")
    show.execute("Store Sequence 9 Cue 1")
    show = _reload(show)
    show.execute("Go Sequence 9")
    assert len(seen(1)) > 1


def test_speed_masters(files):
    """Zuordnung kommt aus grandMA3, das Tempo steht nicht in der Datei und bleibt bei neuer Übertragung erhalten."""
    show = Show(Library(files / "lib"))
    show.execute('Patch Fixture 1 Type "Dimmer" Address 1.1')
    def seq(name, attrs, phaser):
        return (f'<Sequence Name="{name}" {attrs}><Cue No="1"><Part><PresetData><Phaser IDType="0" ID="1" Attribute="Dimmer" '
                f'{phaser}><Step Absolute="0"/><Step Absolute="100"/></Phaser></PresetData></Part></Cue></Sequence>')
    pool = "<Sequences>" + seq("Strobe", 'SpeedMaster="Tempo" SpeedScale="Div2"', 'SpeedMaster="None"') + seq(
        "Eigen", 'SpeedMaster="Tempo" SpeedScale="Mul4"', 'SpeedMaster="Lauf" Speed="33554432"') + seq("Ohne", "", "") + "</Sequences>"
    _sequences(show, files, pool)
    assert [m.label for m in show.speed_masters.values()] == ["Tempo", "Lauf"]
    show.execute('SpeedMaster "Tempo" At 90')
    show.execute('Label SpeedMaster 1 "Musik"')
    show = _reload(show)
    _sequences(show, files, pool)
    assert [(m.label, m.bpm) for m in show.speed_masters.values()] == [("Musik", 90), ("Lauf", 60)]
    assert [(s.speed_master, s.speed_scale) for s in show.sequences.values()] == [(1, 0.5), (1, 4), (0, 1)]
    own = show.sequences[2].cues[1.0].phasers[0]
    assert (own.speed, own.speed_master) == (120, 2)
    show.speed(1).set_bpm(90, 0.0)
    show.speed(1).beat = show.speed(2).beat = show.speed(1).since = show.speed(2).since = 0.0
    times = [show._phaser_time(s.cues[1.0].phasers[0], 10.0, s) for s in show.sequences.values()]
    assert times == [pytest.approx(7.5), 40, 10]          # der Multiplikator gilt auch bei eigenem Speed Master


def test_speed_masters_keep_their_number(files):
    """Die Nummer steht nur bei den Abhängigkeiten. Was eine frühere Übertragung anders gezählt hat, zieht um."""
    def xml(deps):
        seqs = "".join(f'<Sequence Name="{n}" SpeedMaster="{m}"><Cue No="1"><Part><PresetData><Phaser '
                       'IDType="0" ID="1" Attribute="Dimmer"><Step Absolute="100"/></Phaser></PresetData></Part></Cue></Sequence>'
                       for n, m in (("Strobe", "Tempo"), ("Pan", "Lauf"), ("Ohne Namen", "Speed7")))
        path = files / "s.xml"
        path.write_text(f'<GMA3><Pool Name="Default"><Sequences>{seqs}</Sequences></Pool><Dependencies>{deps}</Dependencies></GMA3>',
                        encoding="utf-8")
        return path
    def dep(name, n):
        return (f'<Dependency Address="ShowData.Masters.Speed.\'{name}\'" AddressNum="14.13.3.{n}">'
                f'<MasterSpeed Name="{name}"/></Dependency>')
    show = Show(Library(files / "lib"))
    show.execute('Patch Fixture 1 Type "Dimmer" Address 1.1')
    import_ma3_xml(show, xml(""))
    assert [s.speed_master for s in show.sequences.values()] == [1, 2, 7]
    show.execute('SpeedMaster "Tempo" At 90')
    show.layouts[1] = Layout(1, elements=[LayoutElement("speed", "1"), LayoutElement("sequence", "1")])
    show.panel.pages[0].elements.append(PanelElement(1, "button", action="speed", ref="1"))
    show = _reload(show)
    show.sequences.clear()
    import_ma3_xml(show, xml(dep("Tempo", 12) + dep("Lauf", 1)))
    assert [s.speed_master for s in show.sequences.values()] == [12, 1, 7]
    assert {n: (m.name, m.bpm) for n, m in show.speed_masters.items()} == {
        12: ("Tempo", 90), 1: ("Lauf", 60), 7: ("Speed 7", 60)}
    assert [e.ref for e in show.layouts[1].elements] == ["12", "1"] and show.panel.elements[0].ref == "12"
    # Alle 16 stehen zur Wahl, auch ohne Sequenz
    assert [m["number"] for m in show.state()["speed_masters"]] == list(range(1, 17))


def test_matricks_like_ma():
    """Flügel spiegeln vom Ende her, Gruppen zählen innerhalb der Flügel."""
    assert MAtrick(wings=2).positions(5)[0] == [0, 1, 2, 1, 0]
    assert MAtrick(group=2, wings=2).positions(6)[0] == [0, 1, 0, 0, 1, 0]
    m = MAtrick(y=2, y_group=2, phase_from=0, phase_to=360)
    assert m.spread([(0, 0), (1, 1), (2, 2), (3, 3)]) == [None, 90, None, 270]
    assert "y" not in MAtrick().to_dict() and MAtrick(**m.to_dict()) == m


async def _send(client, show, **parts):
    for i, (kind, data) in enumerate(parts.items()):
        r = await client.post("/api/ma3/file", params={"show": show, "kind": kind, **({} if i else {"first": "1"})}, data=data)
        assert (await r.json())["ok"], await r.text()
    return await (await client.post("/api/ma3/finish", params={"show": show})).json()


def test_transfer_and_repeat(files):
    app = make_app(files / "keller")
    mvr, pool = (files / "rig.mvr").read_bytes(), (files / "pool.xml").read_bytes()

    async def go():
        async with TestClient(TestServer(app.make_app())) as client:
            r = await _send(client, "Party", xml=pool, mvr=mvr)
            assert r["ok"] and r["name"] == "Party", r
            # nur abgelegt: weder Show noch Bibliothek des laufenden Betriebs ändern sich
            assert not app.show.patch and "keller spot" not in app.library.types
            await app.shows.load("Party")
            assert sorted(app.show.patch) == [1, 2] and sorted(app.show.sequences) == [3, 4]

            app.show.execute("Assign Sequence 3 At Executor 205")
            app.show.set_macro(1, ["Off Sequence 3"], "Eigenes")
            r = await _send(client, "party", xml=pool.replace(b"Szene B", b"Szene C"))
            assert r["ok"], r
            assert app.show.sequences[4].label == "Szene B"
            await app.shows.load("Party")
            assert app.show.sequences[4].label == "Szene C" and sorted(app.show.patch) == [1, 2]
            assert app.show.pages[1] == {202: 4, 205: 3}
            assert {m.label for m in app.show.macros.values()} == {"Eigenes", "Start"}

            assert not (await _send(client, "Kaputt", xml=b"<foo/>"))["ok"]
            assert not (await (await client.post("/api/ma3/finish", params={"show": "Nichts"})).json())["ok"]
            r = await client.post("/api/ma3/file", params={"show": "x", "kind": "xml"}, data=b"x",
                                  headers={"Origin": "http://boese.example"})
            assert r.status == 403
            assert [s["show"] for s in app.shows.store.list()] == ["Party"]
            xml = await (await client.get("/api/ma3/plugin")).text()
            assert f"127.0.0.1:{client.port}" in _lua(xml)
    asyncio.run(go())


def _lua(xml: str) -> str:
    root = ET.fromstring(xml.encode())
    content = root.find("./UserPlugin/ComponentLua/FileContent")
    assert int(content.get("Size")) == len(content)
    return b"".join(base64.b64decode(b.get("Base64")) for b in content).decode()


def test_plugin_file():
    assert _lua(plugin_xml("pi:8080")) == PLUGIN.read_text(encoding="utf-8").replace("@ADDRESS@", "pi:8080")


# Nachbildung der benutzten grandMA3-Funktionen. Der echte Export wird durch die Testdateien ersetzt.
FAKE_MA = r"""
local dir, plugin, address = arg[1], arg[2], arg[3]
local function copy(from, to)
    local a = assert(io.open(dir .. "/" .. from, "rb")); local b = assert(io.open(to, "wb"))
    b:write(a:read("a")); a:close(); b:close()
end
Enums = { PathType = { UserSequences = 1 } }
function GetPath(t) assert(t == 1); return dir .. "/gma3_library/datapools/sequences" end
function DataPool() return { Export = function(_, folder, name) copy("pool.xml", folder .. "/" .. name); return true end } end
function Cmd(line) assert(line == 'Export Stage /File "kellerlicht_transfer" /MVR'); copy("rig.mvr", dir .. "/gma3_library/mvr/kellerlicht_transfer.mvr") end
function Root() return { ManetSocket = { Showfile = "Käller & Party" } } end
local vars = {}
function UserVars() return vars end
function GetVar(v, k) return v[k] end
function SetVar(v, k, x) v[k] = x end
function TextInput() return "http://" .. address .. "/" end
function StartProgress() return 1 end
function SetProgressRange() end
function SetProgress() end
function SetProgressText() end
function StopProgress() end
function Printf() end
function MessageBox(m) print(m.message) end
local co = coroutine.wrap(function() dofile(plugin)(); return "fertig" end)
repeat until co() == "fertig"
"""


@pytest.mark.skipif(not shutil.which("lua5.4") or subprocess.run(
    ["lua5.4", "-e", "require('socket')"], capture_output=True).returncode != 0, reason="Lua 5.4 mit LuaSocket fehlt")
def test_plugin_against_server(files):
    for d in ("datapools/sequences", "mvr"):
        (files / "gma3_library" / d).mkdir(parents=True)
    (files / "fake.lua").write_text(FAKE_MA, encoding="utf-8")
    app = make_app(files / "keller")

    async def run(address):
        p = await asyncio.create_subprocess_exec("lua5.4", str(files / "fake.lua"), str(files), str(PLUGIN), address,
                                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out = (await asyncio.wait_for(p.communicate(), 30))[0].decode()
        assert p.returncode == 0, out
        return out

    async def go():
        async with TestServer(app.make_app()) as srv:
            out = await run(f"127.0.0.1:{srv.port}")
            assert "„Käller & Party“ aus grandMA3 übernommen" in out, out
            await app.shows.load("Käller & Party")
            assert sorted(app.show.patch) == [1, 2] and sorted(app.show.sequences) == [3, 4]
        assert "nicht erreichbar" in await run(f"127.0.0.1:{srv.port}")
    asyncio.run(go())


def test_dimmer_with_strobe_in_same_channel(tmp_path):
    """Kanal: 0 bis 7 aus, 8 bis 134 Dimmer, ab 135 Strobe, ab 240 offen. Voll heißt hier DMX 134."""
    functions = "".join(f'<ChannelFunction Attribute="{a}" DMXFrom="{n}/1" PhysicalFrom="0" PhysicalTo="1"/>'
                        for a, n in (("NoFeature", 0), ("Dimmer", 8), ("StrobeRate", 135), ("Shutter1", 240)))
    (tmp_path / "lib").mkdir()
    with zipfile.ZipFile(tmp_path / "lib" / "mover.gdtf", "w") as z:
        z.writestr("description.xml", f"""<GDTF><FixtureType Name="Mover" LongName="Mover"><DMXModes><DMXMode Name="M">
          <DMXChannels><DMXChannel Offset="1" Geometry="G"><LogicalChannel Attribute="Dimmer">{functions}</LogicalChannel>
          </DMXChannel></DMXChannels></DMXMode></DMXModes></FixtureType></GDTF>""")
    show = Show(Library(tmp_path / "lib"))
    show.execute('Patch Fixture 1 Type "Mover" Address 1.1')
    show.execute('Patch Fixture 2 Type "Dimmer" Address 1.2')
    def cue(*ids):
        return "".join(f'<Phaser IDType="0" ID="{i}" Attribute="Dimmer"><Step Function="Dimmer" Absolute="{v}"/></Phaser>'
                       for i, v in ids)
    recipe = ('<StandardRecipe Selection="Default.Groups.Beide" Values="Default.PresetPools.Dimmer.Voll"/>')
    items = "".join(f'<Item IDType="0" ID="{i}"/>' for i in (1, 2))
    _sequences(show, tmp_path, f"""<PresetPools><Presets Name="Dimmer" PresetMode="Universal"><Preset Name="Voll"><PresetData>
      {cue((99, 100))}</PresetData></Preset></Presets></PresetPools>
      <Groups><Group Name="Beide"><SelectionData>{items}</SelectionData></Group></Groups>
      <Sequences><Sequence Name="A"><Cue No="1"><Part><PresetData>{cue((1, 52.549), (2, 100))}</PresetData></Part></Cue>
      <Cue No="2"><Part><PresetData>{cue((1, 2.7451), (2, 0))}</PresetData></Part></Cue>
      <Cue No="3"><Part><PresetData>{cue((1, 70), (2, 50))}</PresetData></Part></Cue></Sequence>
      <Sequence Name="B"><Cue No="1"><Part>{recipe}</Part></Cue></Sequence></Sequences>""")
    dmx = lambda s=show: tuple(s.render()[1][:2])
    for cue_no, want in ((1, (134, 255)), (2, (0, 0)), (3, (178, 128))):       # 70 % des Kanals ist Strobe
        show.execute(f"Goto Cue {cue_no} Sequence 1")
        assert dmx() == want
    show.execute("Goto Cue 1 Sequence 1")
    assert show.state()["fixtures"][0]["values"]["Dimmer"] == 100
    show.grandmaster = 50
    assert dmx() == (71, 128)
    show.grandmaster = 100
    show.execute("Off Sequence 1")
    show.execute("Go Sequence 2")                          # Preset von einem anderen Gerät
    assert dmx() == (134, 255)
    show.execute("Fixture 1 Thru 2 At Full")               # Strobe wird nicht mehr versehentlich erreicht
    assert dmx() == (134, 255)

    # Shows von früher speichern Prozent des ganzen Kanals
    data = show.to_json()
    assert data.pop("split_dimmers")
    data["sequences"][0]["cues"][0]["values"]["1"]["Dimmer"] = 52.549
    data["sequences"][0]["cues"][1]["phasers"] = [Phaser([1, 2], steps=[52.549, 0], widths=[100, 100],
                                                         transitions=[0, 0], phase=0).to_dict()]
    old = Show(show.library)
    old.load_data(data)
    old.execute("Goto Cue 1 Sequence 1")
    assert dmx(old) == (134, 255)
    mover, other = old.sequences[1].cues[2.0].phasers
    assert (mover.fixtures, mover.steps, other.fixtures, other.steps) == ([1], [100, 0], [2], [52.549, 0])
    again = Show(show.library)
    again.load_data(old.to_json())                         # nur einmal umrechnen
    assert again.sequences[1].cues[1.0].values[1]["Dimmer"] == 100


def test_preset_scope(files):
    """Welche Geräte ein Preset füllt: „Selective“ nur das gespeicherte, „Global“ den gleichen Typ, „Universal“ alle."""
    show = Show(Library(files / "lib"))
    show.execute('Patch Fixture 1 Thru 3 Type "Dimmer" Address 1.1')
    show.execute('Patch Fixture 4 Thru 5 Type "RGBW Par" Address 1.101')
    def ph(fid, value, scope):
        return f'<Phaser IDType="0" ID="{fid}" Attribute="Dimmer" Selective="{scope}"><Step Absolute="{value}"/></Phaser>'
    presets = "".join(f'<Preset Name="{mode}" PresetMode="{mode}"><PresetData>{ph(1, 10, "Selective")}{ph(2, 20, "Global")}'
                      '</PresetData></Preset>' for mode in ("Selective", "Global", "Universal"))
    presets += f'<Preset Name="Eins" PresetMode="Universal"><PresetData>{ph(1, 10, "Selective")}</PresetData></Preset>'
    items = "".join(f'<Item IDType="0" ID="{n}"/>' for n in range(1, 6))
    cues = "".join(f'<Cue No="{n}"><Part><StandardRecipe Selection="Default.Groups.Alle" '
                   f'Values="Default.PresetPools.Dimmer.{name}"/></Part></Cue>'
                   for n, name in enumerate(("Selective", "Global", "Universal", "Eins"), 1))
    _sequences(show, files, f"""<PresetPools><Presets Name="Dimmer">{presets}</Presets></PresetPools>
      <Groups><Group Name="Alle"><SelectionData>{items}</SelectionData></Group></Groups>
      <Sequences><Sequence Name="Licht">{cues}</Sequence></Sequences>""")
    own, same, every = {1: 10, 2: 20}, {1: 10, 2: 20, 3: 20}, {1: 10, 2: 20, 3: 20, 4: 20, 5: 20}
    for number, wanted in enumerate((own, same, every, {1: 10}), 1):
        cue, preset = show.sequences[1].cues[number], show.presets[(1, number)]
        assert {fid: v["Dimmer"] for fid, v in cue.values.items()} == wanted
        assert {fid: v["Dimmer"] for fid in show.patch if (v := preset.values_for(show, fid))} == wanted
