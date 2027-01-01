"""Showfiles: speichern, laden, Sicherungen, Dateiaustausch und Übertragung zwischen zwei Servern."""
import asyncio
import json
import zipfile

import aiohttp
import pytest
from aiohttp import web

from kellerlicht import shows as shows_mod
from kellerlicht.parser import ParseError, parse
from kellerlicht.peers import Peers, normalize_address
from kellerlicht.server import App, load_config
from kellerlicht.shows import ShowError, clean_name

GDTF = """<GDTF DataVersion="1.2"><FixtureType Name="Spot" LongName="Keller Spot" Manufacturer="Test"><DMXModes>
<DMXMode Name="{mode}"><DMXChannels>{ch}</DMXChannels></DMXMode></DMXModes></FixtureType></GDTF>"""
CH = '<DMXChannel Offset="{}"><LogicalChannel Attribute="{}"/></DMXChannel>'


def make_gdtf(path, mode="Basic", attrs=("Dimmer", "Pan")):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("description.xml", GDTF.format(mode=mode, ch="".join(CH.format(i + 1, a) for i, a in enumerate(attrs))))


def make_app(folder, **network):
    folder.mkdir(exist_ok=True)
    cfg = load_config(folder / "config.json")
    cfg["sacn"]["enabled"] = False
    cfg["network"].update({"discovery": False, "name": folder.name, **network})
    return App(cfg, folder)


class Out:
    def __init__(self):
        self.sent = {}

    def send(self, uni, data):
        self.sent[uni] = bytes(data)

    def close(self):
        pass


def cmd(app, line, ok=True):
    res = asyncio.run(app.run_command(line))
    assert res["ok"] is ok, res
    return res["msg"]


def names(app, backup=False):
    return [s["show"] for s in app.shows.store.list(backup)]


def test_syntax():
    assert parse('SaveShow "Party"').params == {"name": "Party"}
    assert parse("SaveShow").params == {"name": ""}
    for bad in ("LoadShow", "NewShow"):
        with pytest.raises(ParseError):
            parse(bad)
    assert parse("S Cue 1").action == "store"          # Abkürzungen bleiben, wie sie waren
    assert parse("Phaser L 10").params["low"] == 10


def test_names_work_as_filenames():
    assert clean_name(' a/b:c?  "d". ') == "a_b_c_ _d_"
    assert clean_name("CON") == "CON_"
    assert clean_name("../../etc") == "_.._etc"
    for bad in ("", " . ", "\n"):
        with pytest.raises(ShowError):
            clean_name(bad)


def test_save_load_and_backup_of_unsaved_changes(tmp_path):
    app = make_app(tmp_path / "a")
    cmd(app, "SaveShow", ok=False)                       # noch ohne Namen
    cmd(app, 'Patch Fixture 1 Type "Dimmer" Address 1.1')
    cmd(app, "Fixture 1 At 50")
    cmd(app, "Store Cue 1")
    cmd(app, 'SaveShow "Party"')
    cmd(app, 'NewShow "Leer"')
    assert app.show.patch == {} and app.show.name == "Leer"
    assert names(app, True) == []                        # Party war gespeichert
    cmd(app, 'NewShow "party"', ok=False)                # gibt es schon, Groß/klein egal
    assert "Sicherungen" not in cmd(app, 'LoadShow "PARTY"')
    assert app.show.name == "Party" and app.show.sequences[1].cues[1].values[1]["Dimmer"] == 50
    assert app.show.programmer == {}

    cmd(app, 'Store Macro 1 "ClearAll"')                 # ungespeichert, dann weg damit
    assert "Sicherungen" in cmd(app, 'LoadShow "Leer"')
    assert names(app, True) == ["Party"]
    backup = app.shows.store.list(True)[0]["name"]
    asyncio.run(app.shows.load(backup, backup=True))
    assert 1 in app.show.macros and app.show.name == "Party"
    # Neustart: läuft mit derselben Show weiter
    again = make_app(tmp_path / "a")
    assert again.show.name == "Party" and 1 in again.show.macros


def test_overwrite_and_delete_keep_a_copy(tmp_path):
    app = make_app(tmp_path / "a")
    for n in range(1, 9):
        cmd(app, f'Store Macro {n} "Clear"')
        cmd(app, 'SaveShow "X"')
        cmd(app, "SaveShow")                             # unverändert: keine weitere Sicherung
    assert names(app) == ["X"]
    assert len(names(app, True)) == shows_mod.KEEP_BACKUPS
    app.shows.store.delete("X")
    assert names(app) == [] and len(names(app, True)) == shows_mod.KEEP_BACKUPS
    cmd(app, 'LoadShow "X"', ok=False)


def test_fader_moves_are_no_change(tmp_path):
    app = make_app(tmp_path / "a")
    cmd(app, 'Patch Fixture 1 Type "Dimmer" Address 1.1')
    cmd(app, "Fixture 1 At 50")
    cmd(app, "Store Cue 1")
    cmd(app, 'SaveShow "X"')
    cmd(app, "Sequence 1 At 30")
    app.show.grandmaster = 10
    assert not app.shows._changed()
    cmd(app, "Fixture 1 At 70")
    cmd(app, "Store Cue 2")
    assert app.shows._changed()


def test_unused_universes_go_dark(tmp_path):
    app = make_app(tmp_path / "a")
    out, only1 = Out(), Out()
    app.outputs = [("sacn", None, out), ("usb", 1, only1)]
    cmd(app, 'Patch Fixture 1 Type "Dimmer" Address 3.1')
    cmd(app, 'NewShow "Leer"')
    assert out.sent == {3: bytes(512)} and only1.sent == {}


def test_not_in_macro(tmp_path):
    app = make_app(tmp_path / "a")
    cmd(app, 'Store Macro 1 "SaveShow"')
    assert "Makro" in cmd(app, "Macro 1", ok=False)


def test_gdtf_travels_with_the_show(tmp_path):
    a, b = make_app(tmp_path / "a"), make_app(tmp_path / "b")
    make_gdtf(a.library.folder / "spot.gdtf")
    a.library.rescan()
    cmd(a, 'Patch Fixture 1 Type "Keller Spot" Address 1.1')
    cmd(a, 'SaveShow "Spots"')
    file = a.shows.store.existing("Spots")
    # b hat denselben Typ in einem anderen Stand und einen fremden Typ mit gleichem Dateinamen
    make_gdtf(b.library.folder / "alt.gdtf", mode="Anders", attrs=("Pan",))
    (b.library.folder / "spot.gdtf").write_bytes(b"egal")
    b.library.rescan()
    assert b.shows.store.import_file(file, "egal.klshow", b.library) == "Spots"
    assert b.show.patch == {}                            # Empfangen ändert nichts am Betrieb
    assert b.library.get("Keller Spot").modes[0].name == "Anders"
    cmd(b, 'LoadShow "Spots"')
    assert b.show.attributes(1) == ["Dimmer", "Pan"]
    assert (b.library.folder / "alt.gdtf.bak").exists()
    assert (b.library.folder / "spot.gdtf").read_bytes() == b"egal"
    again = make_app(tmp_path / "b")                     # auch nach dem Neustart
    assert again.show.attributes(1) == ["Dimmer", "Pan"]
    cmd(again, 'LoadShow "Spots"')                       # nochmal laden legt nichts doppelt an
    assert len(list(b.library.folder.glob("*.gdtf"))) == 2


def test_import_of_old_show_json(tmp_path):
    a, b = make_app(tmp_path / "a"), make_app(tmp_path / "b")
    cmd(a, 'Patch Fixture 1 Type "Dimmer" Address 1.1')
    data = a.show.to_json()
    del data["name"]
    old = tmp_path / "keller.json"
    old.write_text(json.dumps(data), encoding="utf-8")
    assert b.shows.store.import_file(old, "keller.json", b.library) == "keller"
    cmd(b, 'LoadShow "keller"')
    assert 1 in b.show.patch


def bundle(path, show, version=1, fmt="kellerlicht-show"):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("meta.json", json.dumps({"format": fmt, "version": version, "name": "Böse"}))
        z.writestr("show.json", show)
    return path


@pytest.mark.parametrize("make", [
    lambda p: p.write_bytes(b"kein zip"),
    lambda p: p.write_text('{"foo": 1}'),
    lambda p: bundle(p, "{}", version=99),
    lambda p: bundle(p, "{}", fmt="anders"),
    lambda p: bundle(p, "[]"),
    lambda p: bundle(p, '{"patch": [{"fid": 1}]}'),
    lambda p: bundle(p, '{"sequences": 5}'),
])
def test_broken_files_are_rejected(tmp_path, make):
    app = make_app(tmp_path / "a")
    p = tmp_path / "x"
    make(p)
    with pytest.raises(ShowError):
        app.shows.store.import_file(p, "x.klshow", app.library)
    assert names(app) == [] and not list(app.shows.store.folder.glob("*.tmp"))


def test_missing_type_leaves_running_show_alone(tmp_path):
    app = make_app(tmp_path / "a")
    cmd(app, 'Patch Fixture 7 Type "Dimmer" Address 1.1')
    patch = [{"fid": 1, "type_name": "Unbekannt", "mode": "M", "universe": 1, "address": 1}]
    p = bundle(tmp_path / "x", json.dumps({"patch": patch}))
    app.shows.store.import_file(p, "x.klshow", app.library)
    assert "Unbekannt" in cmd(app, 'LoadShow "Böse"', ok=False)
    assert list(app.show.patch) == [7]


def test_addresses():
    assert normalize_address(" http://KellerPi/ ") == "kellerpi:8080"
    assert normalize_address("192.168.1.20:9000") == "192.168.1.20:9000"
    for bad in ("", "a b", "x:99999", "a@b"):
        with pytest.raises(ShowError):
            normalize_address(bad)


async def serve(app):
    runner = web.AppRunner(app.make_app())
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, "127.0.0.1:%d" % site._server.sockets[0].getsockname()[1]


def test_two_computers(tmp_path):
    pc, pi = make_app(tmp_path / "pc"), make_app(tmp_path / "pi")

    async def go():
        (r1, pc_addr), (r2, pi_addr) = await serve(pc), await serve(pi)
        async with aiohttp.ClientSession() as s:
            async def call(method, addr, path, **kw):
                async with s.request(method, f"http://{addr}{path}", **kw) as r:
                    return r.status, await r.json()

            await pc.run_command('Patch Fixture 1 Type "Dimmer" Address 1.1')
            await pc.run_command('SaveShow "Größe & Co"')
            await pc.run_command('Store Macro 1 "Clear"')      # noch nicht gespeichert, muss trotzdem mit
            st, j = await call("POST", pc_addr, "/api/peers/send", json={"address": pi_addr, "name": "Größe & Co"})
            assert st == 200, j
            assert pi.show.patch == {}
            st, j = await call("GET", pc_addr, "/api/peers/shows", params={"address": pi_addr})
            assert j["name"] == "pi" and [x["name"] for x in j["shows"]] == ["Größe & Co"]
            _, mine = await call("GET", pc_addr, "/api/shows")
            assert mine["shows"][0]["hash"] == j["shows"][0]["hash"]     # als gleich erkannt
            st, j = await call("POST", pi_addr, "/api/shows/load", json={"name": "Größe & Co"})
            assert st == 200 and 1 in pi.show.macros

            # Rückweg: am Pi ändern, am PC holen; der alte PC-Stand bleibt als Sicherung
            await pi.run_command('Store Macro 2 "Clear"')
            st, j = await call("POST", pc_addr, "/api/peers/fetch", json={"address": pi_addr, "name": "Größe & Co"})
            assert st == 200, j
            assert 2 not in pc.show.macros and names(pc, True) == ["Größe & Co"]
            await call("POST", pc_addr, "/api/shows/load", json={"name": "Größe & Co"})
            assert 2 in pc.show.macros

            st, j = await call("POST", pc_addr, "/api/peers/fetch", json={"address": pi_addr, "name": "Gibt es nicht"})
            assert st == 400 and not j["ok"]
            st, j = await call("GET", pc_addr, "/api/peers/shows", params={"address": "127.0.0.1:1"})
            assert st == 400 and "nicht erreichbar" in j["msg"]
            st, _ = await call("POST", pi_addr, "/api/shows/save", json={"name": "x"}, headers={"Origin": "http://boese.example"})
            assert st == 403
            st, _ = await call("POST", pi_addr, "/api/shows/save", json={"name": "x"}, headers={"Origin": f"http://{pi_addr}"})
            assert st == 200
            st, j = await call("POST", pc_addr, "/api/peers", json={"address": pi_addr})
            _, j = await call("GET", pc_addr, "/api/peers")
            assert [p["address"] for p in j["peers"]] == [pi_addr]
        await r1.cleanup()
        await r2.cleanup()

    asyncio.run(go())
    for app in (pc, pi):
        assert not list(app.shows.store.folder.glob("*.tmp"))


def test_discovery_answer(tmp_path):
    """Antwortet auf die Suchanfrage und blendet sich selbst aus (Broadcast selbst hängt vom Netz ab)."""
    from kellerlicht.peers import QUERY, _Collector, _Responder

    async def go():
        loop = asyncio.get_running_loop()
        answer = json.dumps({"app": "kellerlicht", "id": "b", "name": "pi", "port": 8080}).encode()
        srv, _ = await loop.create_datagram_endpoint(lambda: _Responder(answer), local_addr=("127.0.0.1", 0))
        for own, expected in (("a", [{"name": "pi", "address": "127.0.0.1:8080"}]), ("b", [])):
            c = _Collector(own)
            t, _ = await loop.create_datagram_endpoint(lambda: c, local_addr=("127.0.0.1", 0))
            t.sendto(b"Unfug", srv.get_extra_info("sockname"))
            t.sendto(QUERY, srv.get_extra_info("sockname"))
            await asyncio.sleep(0.2)
            assert list(c.found.values()) == expected
            t.close()
        srv.close()

    asyncio.run(go())
    assert Peers({"discovery": False, "discovery_port": 1, "name": ""}, 1, tmp_path / "p.json").manual() == []


def test_other_computers_get_the_real_port(tmp_path):
    """--port gilt nur für diesen Start und steht nicht in der Konfiguration."""
    cfg = load_config(tmp_path / "config.json")
    cfg["sacn"]["enabled"] = False
    assert App(cfg, tmp_path, None, 9000).shows.peers.http_port == 9000
    assert App(cfg, tmp_path).shows.peers.http_port == 8080
    assert cfg["http_port"] == 8080
