"""Die Oberfläche soll auf alten Tablets laufen (ab iOS 10.3 und Chrome 57)."""
import re
from pathlib import Path

import pytest

STATIC = Path(__file__).parent.parent / "kellerlicht" / "web" / "static"
INDEX = (STATIC / "index.html").read_text(encoding="utf-8")
SCRIPTS = re.findall(r'<script src="/static/([^"]+)"', INDEX)
# Gehören zur Bedienseite, ihre Umstellung läuft getrennt
PANEL = {"designer.js", "panel-view.js"}

# Syntax, an der alte Browser die ganze Datei verwerfen. compat.js kann sie nicht nachrüsten.
TOO_NEW = {
    "??": r"\?\?",
    "?.": r"\?\.(?!\d)",
    "catch ohne (fehler)": r"\bcatch\s*\{",
    "{ ...objekt }": r"(?<!\$)\{\s*\.\.\.",
    "||= oder &&=": r"(\|\||&&)=",
}


def code(name: str) -> str:
    text = (STATIC / name).read_text(encoding="utf-8")
    return re.sub(r"^\s*//.*$", "", text, flags=re.M)


@pytest.mark.parametrize("name", [s for s in SCRIPTS if s not in PANEL])
def test_no_syntax_old_browsers_reject(name):
    found = [label for label, pattern in TOO_NEW.items() if re.search(pattern, code(name))]
    assert not found, f"{name} läuft damit nicht auf alten Tablets: {found}"


def test_compat_is_loaded_around_the_rest():
    assert SCRIPTS[0] == "compat.js"
    assert re.findall(r'<link rel="stylesheet" href="/static/([^"]+)"', INDEX)[-1] == "compat.css"


def test_pointer_fallback_reports_the_end_of_a_drag():
    """Der Designer speichert erst bei lostpointercapture. Ohne Pointer-Events (iOS vor 13) muss compat.js es melden."""
    code = (Path(__file__).parent.parent / "kellerlicht/web/static/compat.js").read_text(encoding="utf-8")
    assert 'fire("lostpointercapture"' in code


@pytest.mark.parametrize("name", ["index.html", "panel.html"])
def test_fullscreen_button_stays_hidden_until_the_browser_can_do_it(name):
    """iPhones und iPads vor iOS 12 können kein Vollbild für Webseiten. Dort soll kein toter Knopf stehen."""
    html = (STATIC / name).read_text(encoding="utf-8")
    assert re.search(r'<button id="fullbtn"[^>]* hidden>', html)
    assert html.index('id="fullbtn"') < html.index('src="/static/fullscreen.js"')
    script = (STATIC / "fullscreen.js").read_text(encoding="utf-8")
    for prefixed in ("webkitRequestFullscreen", "webkitExitFullscreen", "webkitFullscreenEnabled", "webkitFullscreenElement", "webkitfullscreenchange"):
        assert prefixed in script                      # iPad vor iOS 16.4, Chrome vor 71
