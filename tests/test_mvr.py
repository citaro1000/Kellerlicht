import io
import zipfile

from kellerlicht.engine import Show
from kellerlicht.fixtures import Library
from kellerlicht.importers.mvr import import_mvr, parse_address

from test_core import GDTF_XML


def _gdtf_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("description.xml", GDTF_XML)
    return buf.getvalue()


SCENE = """<?xml version="1.0" encoding="UTF-8"?>
<GeneralSceneDescription verMajor="1" verMinor="6"><Scene><Layers>
 <Layer name="Bühne" uuid="A"><ChildList>
  <Fixture name="Spot 1" uuid="B">
   <GDTFSpec>ACME@TestSpot.gdtf</GDTFSpec><GDTFMode>Basic</GDTFMode>
   <Addresses><Address break="0">513</Address></Addresses>
   <FixtureID>101</FixtureID><FixtureIDNumeric>101</FixtureIDNumeric><UnitNumber>0</UnitNumber>
  </Fixture>
  <GroupObject name="Truss" uuid="C"><ChildList>
   <Fixture name="Spot 2" uuid="D">
    <GDTFSpec>ACME@TestSpot</GDTFSpec><GDTFMode>Basic</GDTFMode>
    <Addresses><Address break="0">1.10</Address></Addresses>
    <FixtureID></FixtureID><FixtureIDNumeric>0</FixtureIDNumeric><UnitNumber>0</UnitNumber>
   </Fixture>
  </ChildList></GroupObject>
  <Fixture name="Ohne Adresse" uuid="E">
   <GDTFSpec>ACME@TestSpot.gdtf</GDTFSpec><GDTFMode>Basic</GDTFMode>
   <FixtureID>5</FixtureID><FixtureIDNumeric>5</FixtureIDNumeric><UnitNumber>0</UnitNumber>
   <DMXInvertPan>false</DMXInvertPan><DMXInvertTilt>false</DMXInvertTilt>
  </Fixture>
 </ChildList></Layer>
</Layers></Scene></GeneralSceneDescription>"""


def test_parse_address():
    assert parse_address("1") == (1, 1)
    assert parse_address("512") == (1, 512)
    assert parse_address("513") == (2, 1)
    assert parse_address("3.17") == (3, 17)


def test_import_mvr(tmp_path):
    mvr = tmp_path / "rig.mvr"
    with zipfile.ZipFile(mvr, "w") as z:
        z.writestr("GeneralSceneDescription.xml", SCENE)
        z.writestr("ACME@TestSpot.gdtf", _gdtf_bytes())
    show = Show(Library(tmp_path / "lib"), tmp_path / "show.json")
    show.execute('Patch Fixture 1 Type "Dimmer" Address 1.1')
    res = import_mvr(show, mvr)
    assert res.types == ["Test Spot 2000"]
    assert sorted(show.patch) == [5, 101, 102]
    assert show.patch[5].universe == 0 and res.unaddressed == 1
    assert (show.patch[101].universe, show.patch[101].address) == (2, 1)
    assert (show.patch[102].universe, show.patch[102].address) == (1, 10)
    assert show.patch[101].mode == "Basic"
    show.execute("Fixture 101 At Full")
    assert show.render()[2][2] == 255
    assert (tmp_path / "lib" / "ACME@TestSpot.gdtf").exists()


def test_inverted_pan(tmp_path):
    """„DMX Invert Pan“ aus dem Patch kehrt nur die Ausgabe um, die Werte in der Show bleiben."""
    mvr = tmp_path / "rig.mvr"
    with zipfile.ZipFile(mvr, "w") as z:
        z.writestr("GeneralSceneDescription.xml", SCENE.replace(
            "<FixtureID></FixtureID>", "<DMXInvertPan>true</DMXInvertPan><DMXInvertTilt>true</DMXInvertTilt>"))
        z.writestr("ACME@TestSpot.gdtf", _gdtf_bytes())
    show = Show(Library(tmp_path / "lib"), tmp_path / "show.json")
    import_mvr(show, mvr)
    assert {fid: p.invert for fid, p in show.patch.items()} == {5: "", 101: "", 102: "Pan Tilt"}
    show = Show(Library(tmp_path / "lib"), tmp_path / "show.json")          # übersteht das Speichern
    assert [("invert" in p) for p in show.to_json()["patch"]] == [p.invert != "" for p in show.patch.values()]
    show.execute('Fixture 101 + 102 Attribute "Pan" At 25')
    show.execute("Fixture 101 + 102 At Full")
    dmx, now = show.render(), show.current_values()
    assert now[101]["Pan"] == now[102]["Pan"] == 25
    assert list(dmx[2][0:3]) == [0x40, 0x00, 255] and list(dmx[1][9:12]) == [0xBF, 0xFF, 255]
    show.execute('Patch Fixture 102 Type "Test Spot 2000" Address 3.1')     # neue Adresse, gleiche Aufhängung
    assert list(show.render()[3][0:3]) == [0xBF, 0xFF, 255]
