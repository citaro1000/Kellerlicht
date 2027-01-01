"""Fernzugriff: Anmeldung, Trennung vom Heimnetz-Zugang und cloudflared (durch ein Skript ersetzt)."""
import asyncio
import hashlib
import json
import os
import socket
import sys
import time

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kellerlicht import remote as remote_mod
from kellerlicht.remote import COOKIE, Outbox, Tunnel, check_password, cloudflared_asset, hash_password, make_session, valid_session
from kellerlicht.server import App, load_config
from kellerlicht.update import UpdateError

PW = "richtig-langes-passwort"
HTML = {"Accept": "text/html"}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def until(cond):
    async with asyncio.timeout(8):
        while not cond():
            await asyncio.sleep(0.01)


def run(tmp_path, test, mode="own", password=PW):
    path = tmp_path / "config.json"
    port = free_port()
    path.write_text(json.dumps({"sacn": {"enabled": False}, "midi": {"enabled": False}, "updates": {"check": False},
                                "network": {"discovery": False},
                                "remote": {"mode": mode, "port": port, "address": "https://pi.beispiel.ts.net",
                                           "password": hash_password(password) if password else ""}}))

    async def go():
        app = App(load_config(path), tmp_path, path)
        async with TestClient(TestServer(app.make_app())) as home, \
                aiohttp.ClientSession(f"http://127.0.0.1:{port}", cookie_jar=aiohttp.DummyCookieJar()) as away:
            await test(app, home, away)

    asyncio.run(go())


async def login(away, password=PW, sender="203.0.113.5", target="/"):
    return await away.post("/login", params={"next": target}, data={"password": password}, allow_redirects=False,
                           headers={"X-Forwarded-For": sender})


async def cookie(away):
    r = await login(away)
    assert r.status == 303
    return {"Cookie": f"{COOKIE}={r.cookies[COOKIE].value}"}


def test_password_and_session(monkeypatch):
    stored = hash_password(PW)
    assert PW not in stored and check_password(PW, stored) and not check_password(PW + "x", stored)
    assert not check_password("", "") and not check_password("x", "kaputt")
    s = make_session(stored)
    assert valid_session(s, stored) and not valid_session(s, hash_password(PW)) and not valid_session("", "")
    expires, sig = s.split(".")
    assert not valid_session(f"{int(expires) + 1}.{sig}", stored) and not valid_session("²." + sig, stored)
    now = time.time()
    monkeypatch.setattr(remote_mod.time, "time", lambda: now + 31 * 86400)
    assert not valid_session(s, stored)


def test_everything_needs_login(tmp_path):
    async def test(app, home, away):
        paths = {(r.method, r.resource.canonical) for r in app.make_app(remote=True).router.routes()}
        assert len(paths) > 30
        for method, path in paths:
            r = await away.request(method, path.replace("{n}", "1").replace("{key}", "1"))
            assert r.status == 401, (method, path)
        r = await away.get("/static/app.js")
        assert r.status == 401
        r = await away.get("/?view=3", headers=HTML)
        text = await r.text()
        assert r.status == 401 and "/login?next=/%3Fview%3D3" in text and "GO +" not in text
        with pytest.raises(aiohttp.WSServerHandshakeError):
            await away.ws_connect("/ws")

    run(tmp_path, test)


def test_full_control_after_login(tmp_path):
    async def test(app, home, away):
        r = await login(away, target="/?view=3")
        c = r.cookies[COOKIE]
        assert r.headers["Location"] == "/?view=3" and c["httponly"] and c["secure"] and c["samesite"] == "Lax"
        head = {"Cookie": f"{COOKIE}={c.value}"}
        r = await away.get("/", headers={**head, **HTML})
        assert r.status == 200 and "GO +" in await r.text() and r.headers["X-Frame-Options"] == "DENY"
        for path in ("/static/app.js", "/api/settings", "/api/shows", "/api/update"):
            assert (await away.get(path, headers=head)).status == 200
        line = 'Patch Fixture 1 Thru 4 Type "RGB Par" Address 1.1'
        async with away.ws_connect("/ws", headers={**head, "Origin": "https://pi.beispiel.ts.net"}) as ws:
            await ws.send_json({"cmd": line})
            async with asyncio.timeout(5):
                while (m := await ws.receive_json())["type"] != "result":
                    pass
            assert m["ok"] and len(app.show.patch) == 4
        # Showfenster prüft die Herkunft selbst, hinter dem Tunnel kann Host anders lauten
        r = await away.post("/api/shows/save", json={"name": "Fern"}, headers={**head, "Origin": "https://pi.beispiel.ts.net"})
        assert r.status == 200
        r = await away.post("/logout", headers=head)
        assert r.status == 200 and r.cookies[COOKIE].value == ""

    run(tmp_path, test)


def test_foreign_site_and_redirect(tmp_path):
    async def test(app, home, away):
        head = {**await cookie(away), "Origin": "https://boese.example"}
        assert (await away.post("/api/cmd", json={"cmd": "Clear"}, headers=head)).status == 403
        with pytest.raises(aiohttp.WSServerHandshakeError):
            await away.ws_connect("/ws", headers=head)
        for target in ("//boese.example", "https://boese.example", "/\\boese.example", "/\t/boese.example", "/a\r\nX: y"):
            assert (await login(away, target=target)).headers["Location"] == "/"

    run(tmp_path, test)


def test_guessing_is_locked(tmp_path, monkeypatch):
    real = asyncio.sleep
    monkeypatch.setattr(remote_mod.asyncio, "sleep", lambda s: real(0) if s in (0.5, 3) else real(s))

    async def test(app, home, away):
        for i in range(5):     # erfundene Einträge davor helfen nicht
            assert (await login(away, "falsch", f"198.51.100.{i}, 203.0.113.9")).status == 401
        assert (await login(away, PW, "203.0.113.9")).status == 429
        assert (await login(away, PW, "203.0.113.10")).status == 303
        r = await away.post("/login", data={"password": "x" * 5000})
        assert r.status == 400

    run(tmp_path, test)


def test_home_port_rejects_internet(tmp_path):
    async def test(app, home, away):
        assert (await home.get("/")).status == 200
        for name in ("X-Forwarded-For", "CF-Connecting-IP"):
            assert (await home.get("/", headers={name: "203.0.113.5"})).status == 403

    run(tmp_path, test)


@pytest.mark.parametrize("peer, own, outside", [
    ("192.168.1.5", "192.168.1.2", False), ("::ffff:192.168.1.5", "::ffff:192.168.1.2", False),
    ("fe80::1%eth0", "fe80::2%eth0", False), ("100.101.1.1", "100.101.1.2", False),
    ("2a02:8070:1:1::5", "2a02:8070:1:1::9", False), ("2a02:8070:1:2::5", "2a02:8070:1:1::9", True),
    ("8.8.8.8", "192.168.1.2", True), ("::ffff:8.8.8.8", "::ffff:192.168.1.2", True), ("", "", True),
])
def test_from_internet(peer, own, outside):
    class Transport:
        get_extra_info = staticmethod(lambda name: (own, 8080))

    class Request:
        headers, remote, transport = {}, peer, Transport

    assert remote_mod.from_internet(Request) is outside


def test_settings(tmp_path):
    async def test(app, home, away):
        async def put(**body):
            r = await home.put("/api/remote", json=body)
            return r.status, await r.json()

        assert (await put(mode="own"))[0] == 400                          # ohne Passwort nie
        assert (await put(mode="own", password="kurz"))[0] == 400
        assert (await put(mode="own", password=PW, address="http://x"))[0] == 400
        with pytest.raises(aiohttp.ClientConnectorError):
            await away.get("/")
        status, j = await put(mode="own", password=PW, address="https://pi.beispiel.ts.net/")
        assert status == 200 and j["status"]["ok"] and j["address"] == "https://pi.beispiel.ts.net"
        raw = app.cfg_path.read_text()
        assert PW not in raw and "password\": \"scrypt$" in raw
        assert "scrypt" not in json.dumps(j) + await (await home.get("/api/settings")).text()

        head = await cookie(away)
        assert (await away.put("/api/remote", json={"mode": "off"}, headers=head)).status == 403
        assert (await (await away.get("/api/remote", headers=head)).json())["remote"] is True
        async with away.ws_connect("/ws", headers=head) as ws:            # neues Passwort trennt alle
            assert (await put(mode="own", password=PW + "2"))[0] == 200
            async with asyncio.timeout(5):
                while (await ws.receive()).type not in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED):
                    pass
        assert (await away.get("/api/remote", headers=head)).status == 401
        assert (await put(mode="off"))[0] == 200
        with pytest.raises(aiohttp.ClientConnectorError):
            await away.get("/")

    run(tmp_path, test, mode="off", password="")


def test_disconnect_reaches_every_websocket(tmp_path, monkeypatch):
    """Andere Seiten mit eigener Verbindung kennt der Fernzugriff nicht, trennen muss er sie trotzdem."""
    async def other(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for _ in ws:
            pass
        return ws

    make = App.make_app

    def with_other(self, remote=False):
        app = make(self, remote)
        app.router.add_get("/andere/ws", other)
        return app

    monkeypatch.setattr(App, "make_app", with_other)

    async def test(app, home, away):
        async with away.ws_connect("/andere/ws", headers=await cookie(away)) as ws:
            assert (await home.put("/api/remote", json={"mode": "own", "password": PW + "2"})).status == 200
            msg = await ws.receive(timeout=5)
            assert msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
        await until(lambda: not app.remote._live)

    run(tmp_path, test)


def test_lost_connection_releases_flash(tmp_path):
    async def test(app, home, away):
        for line in ('Patch Fixture 1 Type "Dimmer" Address 1.1', "Fixture 1 At Full", "Store Cue 1", "Clear", "Clear"):
            assert (await app.run_command(line))["ok"]
        number, seq = 201, 1
        app.show.set_exec_functions(number, ["flash", "go"])
        ws = await away.ws_connect("/ws", headers=await cookie(away))
        await ws.send_json({"exec_button": {"number": number, "button": 1, "down": True}})
        await until(lambda: app.show.seq(seq).flash)
        await ws.close()
        await until(lambda: not app.show.seq(seq).flash)
        assert app.show.seq(seq).current is None and not app.remote.outboxes

    run(tmp_path, test)


def test_slow_client_gets_only_newest_state():
    class Slow:
        def __init__(self):
            self.sent, self.gate = [], asyncio.Event()

        async def send_str(self, data):
            await self.gate.wait()
            self.sent.append(data)

    async def go():
        ws = Slow()
        box = Outbox(ws)
        box.put("s0", True)
        await asyncio.sleep(0)
        for i in range(1, 50):
            box.put(f"s{i}", True)
        box.put("meldung", False)
        ws.gate.set()
        await until(lambda: len(ws.sent) == 3)
        assert ws.sent == ["s0", "meldung", "s49"]
        box.put("s49", True)
        await asyncio.sleep(0.01)
        assert len(ws.sent) == 3
        box.task.cancel()

    asyncio.run(go())


def test_asset_names():
    assert cloudflared_asset("linux", "aarch64") == "cloudflared-linux-arm64"
    assert cloudflared_asset("linux", "armv7l") == "cloudflared-linux-armhf"
    assert cloudflared_asset("win32", "AMD64") == "cloudflared-windows-amd64.exe"
    with pytest.raises(UpdateError):
        cloudflared_asset("darwin", "arm64")


FAKE = """import sys, time
def p(t): print("2027-01-01T00:00:00Z " + t, file=sys.stderr, flush=True)
p("INF Requesting new quick Tunnel on https://api.trycloudflare.com ...")
p("INF |  https://lila-keller-party-licht.trycloudflare.com  |")
p("INF Registered tunnel connection connIndex=0")
%s
"""


def test_tunnel_reads_link(tmp_path, monkeypatch):
    script = tmp_path / "fake.py"
    url = "https://lila-keller-party-licht.trycloudflare.com"

    async def session(body):
        script.write_text(FAKE % body)
        seen = []

        async def report(*a):
            seen.append(a)

        t = Tunnel(tmp_path / "tools", 1, report)
        t.folder.mkdir(exist_ok=True)
        assert t.command()[-1] == "http://127.0.0.1:1"
        monkeypatch.setattr(t, "command", lambda: [sys.executable, str(script)])
        return t, seen, asyncio.create_task(t._session())

    async def go():
        t, seen, task = await session('p("ERR failed to dial")')
        assert await task == "cloudflared: failed to dial"
        assert seen == [(False, "wird verbunden …", url), (True, "verbunden", url)]
        t, seen, task = await session('p("ERR Unauthorized: Tunnel not found"); time.sleep(60)')
        assert await task == "Der Link ist abgelaufen" and t.proc.returncode is not None
        t, seen, task = await session("time.sleep(60)")
        await until(lambda: len(seen) == 2)
        task.cancel()                       # Abschalten beendet auch cloudflared
        await asyncio.gather(task, return_exceptions=True)
        assert t.proc.returncode is not None

    asyncio.run(go())


def test_download_checks_digest(tmp_path):
    data = b"#!/bin/sh\n" * 1000

    async def go():
        digest = hashlib.sha256(data).hexdigest()

        async def release(request):
            return web.json_response({"assets": [{"name": cloudflared_asset(), "digest": f"sha256:{digest}",
                                                  "size": len(data), "browser_download_url": str(server.make_url("/f"))}]})

        async def file(request):
            return web.Response(body=data)

        async def report(*a):
            pass

        srv = web.Application()
        srv.router.add_get("/r", release)
        srv.router.add_get("/f", file)
        async with TestServer(srv) as server:
            t = Tunnel(tmp_path, 1, report)
            t.api_url = str(server.make_url("/r"))
            good, digest = digest, "0" * 64
            with pytest.raises(UpdateError):
                await t._prepare()
            assert not list(tmp_path.iterdir())
            digest = good
            await t._prepare()
            assert t.exe.read_bytes() == data and (sys.platform == "win32" or os.access(t.exe, os.X_OK))
            os.utime(t.exe, (1, 1))         # alt, aber GitHub nicht erreichbar: vorhandene Version behalten
            digest = "0" * 64
            await t._prepare()
            assert t.exe.read_bytes() == data

    asyncio.run(go())


def test_panel_page_needs_login(tmp_path):
    async def test(app, home, away):
        r = await away.get("/bedienung", headers=HTML)
        assert r.status == 401 and "type=\"password\"" in await r.text()
        with pytest.raises(aiohttp.WSServerHandshakeError):
            await away.ws_connect("/bedienung/ws")
        head = await cookie(away)
        r = await away.get("/bedienung", headers={**head, **HTML})
        assert r.status == 200 and "type=\"password\"" not in await r.text()
        body = {"client": "a", "n": 1, "actions": []}            # Ersatzweg ohne WebSocket
        assert (await away.post("/bedienung/http", json=body)).status == 401
        assert (await away.post("/bedienung/http", json=body, headers=head)).status == 200
        foreign = {**head, "Origin": "https://fremd.example"}
        assert (await away.post("/bedienung/http", json=body, headers=foreign)).status == 403
        async with away.ws_connect("/bedienung/ws", headers=head) as ws:
            assert (await ws.receive_json(timeout=5))["type"] == "page"
            assert (await home.put("/api/remote", json={"mode": "own", "password": PW + "2"})).status == 200
            await until(lambda: not app.panel.clients)          # neues Passwort trennt auch die Bedienseite

    run(tmp_path, test)
