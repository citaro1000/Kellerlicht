import asyncio
import hashlib
import importlib.util
import io
import json
import subprocess
import zipfile

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kellerlicht import testversion, update
from kellerlicht.server import App, load_config
from kellerlicht.update import UpdateError, Updater, is_newer, parse_release, parse_version


def release(version="v0.4", digest="", url="http://x/KellerLicht.exe", assets=True):
    return {"tag_name": version, "published_at": "2026-12-28T12:00:00Z", "body": "Neu", "html_url": "http://x",
            "assets": [{"name": "KellerLicht.exe", "size": 5, "digest": digest,
                        "browser_download_url": url}] if assets else []}


def test_versions():
    assert parse_version("v0.10") > parse_version("v0.9.5")
    assert parse_version("1.0") == parse_version("v1")
    assert parse_version("v0.3-5-gabc1234") == (0, 3)
    assert parse_version("6d1ca24") is None and parse_version("dev-1234567") is None and parse_version("") is None


def test_is_newer():
    rel = parse_release(release("v0.4"))
    assert is_newer({"version": "v0.3"}, rel)
    assert not is_newer({"version": "v0.4"}, rel)
    assert not is_newer({"version": "v0.4-2-gabc"}, rel)
    assert not is_newer({"version": "v0.5"}, rel)
    # Zwischenstand ohne Nummer: nach Datum
    assert is_newer({"version": "dev-abc", "date": "2026-12-28T12:00:00+01:00"}, rel)
    assert not is_newer({"version": "dev-abc", "date": "2026-12-28T13:30:00+00:00"}, rel)
    assert not is_newer({"version": "v0.3"}, parse_release(release("nightly")))


# -------------------------------------------------------- git (Raspberry Pi)
def git(root, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def commit(root, version, main="print('KellerLicht')"):
    (root / "kellerlicht").mkdir(exist_ok=True)
    (root / "kellerlicht" / "__main__.py").write_text(main)
    (root / "requirements.txt").write_text(f"# {version}\n")
    git(root, "add", ".")
    git(root, "commit", "-m", version)
    git(root, "tag", version)


@pytest.fixture
def repos(tmp_path):
    origin, pi = tmp_path / "origin", tmp_path / "pi"
    origin.mkdir()
    git(origin, "init", "-b", "main")
    commit(origin, "v0.3")
    git(tmp_path, "clone", str(origin), str(pi))
    return origin, pi


def test_git_update_keeps_branch_and_user_files(repos):
    origin, pi = repos
    (pi / "show.json").write_text("meine Show")
    commit(origin, "v0.4")
    update.install_from_git("v0.4", root=pi, url=str(origin))
    assert update.git_version(pi)["version"] == "v0.4"
    assert git(pi, "branch", "--show-current") == "main"
    assert (pi / "show.json").read_text() == "meine Show"


def test_git_update_rolls_back_broken_version(repos):
    origin, pi = repos
    commit(origin, "v0.4", main="raise RuntimeError('kaputt')")
    with pytest.raises(UpdateError, match="kaputt"):
        update.install_from_git("v0.4", root=pi, url=str(origin))
    assert update.git_version(pi)["version"] == "v0.3" or git(pi, "rev-parse", "HEAD") == git(pi, "rev-parse", "v0.3")
    assert "KellerLicht" in (pi / "kellerlicht" / "__main__.py").read_text()


def test_git_update_refuses_own_changes(repos):
    origin, pi = repos
    commit(origin, "v0.4")
    (pi / "requirements.txt").write_text("eigenes")
    with pytest.raises(UpdateError, match="eigene Änderungen"):
        update.install_from_git("v0.4", root=pi, url=str(origin))
    assert (pi / "requirements.txt").read_text() == "eigenes"


def test_git_update_refuses_diverged_history(repos):
    origin, pi = repos
    commit(origin, "v0.4")
    commit(pi, "eigener-commit", main="print('KellerLicht eigen')")
    head = git(pi, "rev-parse", "HEAD")
    with pytest.raises(UpdateError, match="vorspulen"):
        update.install_from_git("v0.4", root=pi, url=str(origin))
    assert git(pi, "rev-parse", "HEAD") == head


# -------------------------------------------------------- EXE
def test_swap_exe(tmp_path):
    exe, new = tmp_path / "KellerLicht.exe", tmp_path / "KellerLicht.new.exe"
    exe.write_text("alt")
    new.write_text("neu")
    (tmp_path / "KellerLicht.old.exe").write_text("uralt")
    update.swap_exe(exe, new)
    assert exe.read_text() == "neu" and (tmp_path / "KellerLicht.old.exe").read_text() == "alt" and not new.exists()
    update.swap_exe(exe, tmp_path / "fehlt.exe")   # misslungen: bisherige EXE bleibt
    assert exe.read_text() == "neu"


async def _hello(request):
    return web.Response(body=b"hallo")


def test_download_checks_sha256(tmp_path):
    async def go():
        app = web.Application()
        app.router.add_get("/exe", _hello)
        seen = []

        async def progress(p):
            seen.append(p)

        async with TestServer(app) as srv:
            url = str(srv.make_url("/exe"))
            good = "sha256:" + hashlib.sha256(b"hallo").hexdigest()
            await update._download(url, good, 5, tmp_path / "a", progress)
            assert (tmp_path / "a").read_bytes() == b"hallo" and seen[-1] == 100
            with pytest.raises(UpdateError, match="Prüfsumme stimmt nicht"):
                await update._download(url, "sha256:" + "0" * 64, 5, tmp_path / "b", progress)
            with pytest.raises(UpdateError, match="keine Prüfsumme"):
                await update._download(url, "", 5, tmp_path / "c", progress)

    asyncio.run(go())


def test_stamped_version(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("stamp", update.ROOT / "packaging" / "windows" / "stamp.py")
    stamp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(stamp)
    exe = tmp_path / "KellerLicht.exe"
    exe.write_bytes(b"MZ" + b"x" * 5000)
    assert update.stamped_build(exe) is None and update.stamped_build(tmp_path / "fehlt") is None
    exe.write_bytes(stamp.stamp(exe.read_bytes(), "v0.9.6", "2027-01-01T17:24:02Z"))
    monkeypatch.setattr(update.sys, "frozen", True, raising=False)
    monkeypatch.setattr(update.sys, "executable", str(exe))
    assert update.current_build() == {"version": "v0.9.6", "date": "2027-01-01T17:24:02Z"}


class FakeGitHub:
    """Release v0.4, dessen EXE erst später dazukommt."""

    def __init__(self):
        self.version, self.attached, self.runs, self.heads = "v0.4", False, [], 0

    async def latest(self, request):
        return web.json_response({**release(self.version, assets=self.attached),
                                  "html_url": str(request.url.with_path("/releases/tag/" + self.version))})

    async def exe(self, request):
        self.heads += 1
        return web.Response(status=200 if self.attached else 404)

    async def actions(self, request):
        assert request.query["branch"] == "v0.4" and request.query["event"] == "release"
        return web.json_response({"workflow_runs": self.runs})


def run_waiting(monkeypatch, scenario):
    """Startet die Installation ohne EXE am Release und spielt dann das Szenario durch."""
    monkeypatch.setattr(update, "WAIT_POLL", 0.01)
    monkeypatch.setattr(update, "WAIT_API", 0.02)
    installed = []
    monkeypatch.setattr(update, "install_from_git", installed.append)

    async def go():
        gh = FakeGitHub()
        app = web.Application()
        app.router.add_get("/releases/latest", gh.latest)
        app.router.add_get("/releases/download/v0.4/KellerLicht.exe", gh.exe)
        app.router.add_get("/actions/runs", gh.actions)
        phases = []

        async def broadcast(msg):
            phases.append(msg["update"]["phase"])

        async with TestServer(app) as srv:
            monkeypatch.setenv("KELLERLICHT_UPDATE_URL", str(srv.make_url("/releases/latest")))
            u = Updater(broadcast)
            u.frozen, u.build = False, {"version": "v0.3"}
            monkeypatch.setattr(u, "blocked", lambda: "")
            monkeypatch.setattr(u, "request_restart", lambda: phases.append("neu gestartet"))
            await u.check()
            assert u.available() and not u.status()["ready"]
            u.start_install("v0.4")
            await asyncio.sleep(0.05)
            assert u.phase == "waiting" and not installed
            await scenario(gh, u)
        return u, phases

    return *asyncio.run(go()), installed


def test_waits_for_exe_and_continues(monkeypatch):
    async def scenario(gh, u):
        gh.attached = True
        await u._task

    u, phases, installed = run_waiting(monkeypatch, scenario)
    assert installed == ["v0.4"] and phases[-1] == "neu gestartet"


def test_failed_tests_are_never_installed(monkeypatch):
    async def scenario(gh, u):
        gh.runs = [{"status": "completed", "conclusion": "failure", "created_at": "2026-12-27T00:00:00Z"}]   # früheres Release
        await asyncio.sleep(0.05)
        assert u.phase == "waiting"
        gh.runs = [{"status": "in_progress", "conclusion": None, "created_at": "2026-12-28T12:00:01Z"}]
        await asyncio.sleep(0.05)
        assert u.phase == "waiting"
        gh.runs = [{"status": "completed", "conclusion": "failure", "created_at": "2026-12-28T12:00:01Z"}]
        await u._task

    u, phases, installed = run_waiting(monkeypatch, scenario)
    assert not installed and u.phase == "idle" and "nicht bestanden" in u.error


def test_newer_release_while_waiting(monkeypatch):
    async def scenario(gh, u):
        gh.version, gh.attached = "v0.5", True
        await u._task

    u, phases, installed = run_waiting(monkeypatch, scenario)
    assert not installed and "v0.5" in u.error and u.available() and u.release["version"] == "v0.5"


def test_waiting_can_be_cancelled(monkeypatch):
    async def scenario(gh, u):
        await u.cancel()
        gh.attached = True
        await asyncio.sleep(0.05)
        with pytest.raises(UpdateError):
            await u.cancel()

    u, phases, installed = run_waiting(monkeypatch, scenario)
    assert not installed and u.phase == "idle" and u.error == ""


# -------------------------------------------------------- Server
def test_api(tmp_path, monkeypatch):
    async def go():
        gh = web.Application()
        answers = [web.json_response(release("v99.0")), web.Response(status=403)]
        gh.router.add_get("/latest", lambda r: answers.pop(0))
        async with TestServer(gh) as fake:
            monkeypatch.setenv("KELLERLICHT_UPDATE_URL", str(fake.make_url("/latest")))
            cfg = load_config(tmp_path / "missing.json")
            cfg["sacn"]["enabled"] = cfg["updates"]["check"] = False
            app = App(cfg, tmp_path)
            app.updater.build = {"version": "v0.3", "date": ""}
            async with TestClient(TestServer(app.make_app())) as c:
                assert (await (await c.get("/api/update")).json())["available"] is False
                st = await (await c.post("/api/update/check", json={})).json()
                assert st["available"] and st["latest"] == "v99.0" and st["notes"] == "Neu"
                assert (await c.post("/api/update/install", data='{"version":"v99.0"}')).status == 400   # kein JSON-Typ
                assert (await c.post("/api/update/install", json={"version": "v1"})).status == 400
                st = await (await c.post("/api/update/check", json={})).json()
                assert "später" in st["error"] and st["phase"] == "idle"

                def fail(tag):
                    raise UpdateError("kein Netz")

                monkeypatch.setattr(update, "install_from_git", fail)
                monkeypatch.setattr(app.updater, "blocked", lambda: "")
                assert (await c.post("/api/update/install", json={"version": "v99.0"})).status == 200
                await app.updater._task
                st = await (await c.get("/api/update")).json()
                assert "kein Netz" in st["error"] and st["phase"] == "idle" and not app.updater.restart

    asyncio.run(go())


# -------------------------------------------------------- Testversion
COMMIT = "0123456789abcdef" * 2 + "01234567"


def code_zip(main="print('KellerLicht')", names=()):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(f"kellerlicht-{COMMIT}/README.md", "nicht dabei")
        z.writestr(f"kellerlicht-{COMMIT}/kellerlicht/__init__.py", "")
        z.writestr(f"kellerlicht-{COMMIT}/kellerlicht/__main__.py", main)
        for name in names:
            z.writestr(name, "böse")
    return buf.getvalue()


def test_unpack_test_version(tmp_path):
    folder = tmp_path / "testversion"
    data = code_zip(names=["x/kellerlicht/../../../weg.py", "x/kellerlicht/C:weg.py"])
    code = testversion.unpack(data, COMMIT, folder)
    files = sorted(f.relative_to(tmp_path).as_posix() for f in tmp_path.rglob("*") if f.is_file())
    assert files == [f"testversion/{COMMIT[:12]}/kellerlicht/{n}" for n in ("__init__.py", "__main__.py", "_build.json")]
    build = json.loads((code / "kellerlicht" / "_build.json").read_text())
    assert build["version"] == "test-0123456" and build["test"]
    assert is_newer(build, {"version": "v0.1", "date": "2999-01-01T00:00:00Z"})       # späteres Release: anbieten
    assert not is_newer(build, {"version": "v9", "date": "2020-01-01T00:00:00Z"})
    with pytest.raises(ValueError):
        testversion.unpack(code_zip().replace(b"/kellerlicht/", b"/kellerdunkl/"), "b" * 40, folder)

    (folder / ("a" * 12)).mkdir()
    (folder / "eigener Ordner").mkdir()
    testversion.clean(folder, {code})
    assert sorted(f.name for f in folder.iterdir()) == [COMMIT[:12], "eigener Ordner"]


def run_test_version(tmp_path, monkeypatch, main):
    async def go():
        app = web.Application()

        async def refs(request):
            return web.Response(body=b"0159" + b"f" * 40 + b" HEAD\0main\n003d" + COMMIT.encode() + b" refs/heads/main\n")

        async def archive(request):
            return web.Response(body=code_zip(main))

        async def broadcast(msg):
            pass

        app.router.add_get("/info/refs", refs)
        app.router.add_get(f"/archive/{COMMIT}.zip", archive)
        async with TestServer(app) as srv:
            monkeypatch.setenv("KELLERLICHT_UPDATE_WEB", str(srv.make_url("")).rstrip("/"))
            u = Updater(broadcast, folder=tmp_path)
            restarts = []
            monkeypatch.setattr(u, "request_restart", lambda: restarts.append(1))
            u.start_test()
            await u._task
        return u, restarts

    return asyncio.run(go())


def test_test_version_starts(tmp_path, monkeypatch):
    u, restarts = run_test_version(tmp_path, monkeypatch, "import sys; assert sys.argv[1:] == ['--selftest']; print('KellerLicht')")
    assert restarts and not u.error and u.test_code == tmp_path / "testversion" / COMMIT[:12]


def test_broken_test_version_is_not_started(tmp_path, monkeypatch):
    u, restarts = run_test_version(tmp_path, monkeypatch, "raise RuntimeError('kaputt')")
    assert not restarts and u.test_code is None and "kaputt" in u.error and u.phase == "idle"


def test_leave_test_only_while_testing():
    async def broadcast(msg):
        pass

    with pytest.raises(UpdateError, match="keine Testversion"):
        Updater(broadcast).leave_test()
