"""Midicraft-Pulte: Aufbau, Werksbelegung und LED-Farben.

Zeilen von oben nach unten, immer fünf Bedienelemente: b = Taste, f = Fader, p = Poti, e = Encoder. Die Zahl ist die
MIDI-Note des linken Elements ab Werk. Für ENC und SPOT nennt das Handbuch keine, diese Pulte werden angelernt.
Ein Element heißt in der Show z. B. „push/b1“ oder „fade/f2“, gezählt von links nach rechts und von oben nach unten.
"""
from __future__ import annotations

COLUMNS = 5
MODELS: dict[str, tuple[tuple[str, int | None], ...]] = {
    "push": (("b", 0), ("b", 5), ("b", 10), ("b", 15), ("b", 20), ("b", 25)),
    "fade": (("b", 0), ("b", 5), ("f", 10), ("b", 20), ("b", 25)),
    "turn": (("p", 0), ("b", 5), ("p", 10), ("b", 15), ("p", 20), ("b", 25)),
    "mix": (("p", 0), ("b", 5), ("f", 10), ("b", 20), ("b", 25)),
    "enc": (("e", None), ("b", None), ("f", None), ("b", None), ("b", None)),
    "spot": (("p", None), ("b", None), ("p", None), ("b", None), ("f", None)),
}
DEFAULTS = {"enabled": False, "device": "auto", "channel": 0, "leds": True, "offset": 0}

# LED-Farben laut Handbuch: 1–13 dunkel, 15–27 hell
BRIGHT = 14
LED_OFF, LED_MENU = 0, 126            # 126: dunkel in der am Pult eingestellten Farbe
COLORS = {"executor": 3, "sequence": 6, "macro": 2, "group": 10, "preset": 8, "overwrite": 8, "command": 11, "speed": 13}


def _elements(rows) -> dict[str, int | None]:
    out: dict[str, int | None] = {}
    count: dict[str, int] = {}
    for kind, first in rows:
        for i in range(COLUMNS):
            count[kind] = count.get(kind, 0) + 1
            out[f"{kind}{count[kind]}"] = None if first is None else first + i
    return out


ELEMENTS = {model: _elements(rows) for model, rows in MODELS.items()}     # Element -> Note ab Werk


def split_key(key: str) -> tuple[str, str] | None:
    """„push/b1“ -> ("push", "b1"), None bei allem anderen."""
    model, _, element = key.partition("/")
    return (model, element) if element in ELEMENTS.get(model, ()) else None


def is_value(key: str) -> bool:
    """Fader, Potis und Encoder senden Werte, Tasten nur gedrückt und losgelassen."""
    pult = split_key(key)
    return bool(pult) and pult[1][0] != "b"


def setup_element(model: str) -> str | None:
    """Erste Taste eines Pults mit bekannter Werksbelegung: ein Druck darauf genügt zum Einrichten."""
    return "b1" if ELEMENTS[model]["b1"] is not None else None


def _int(value, low: int, high: int, default: int) -> int:
    return value if type(value) is int and low <= value <= high else default


def normalize(model: str, raw) -> dict:
    """Einstellungen eines Pults aus config.json, Unbrauchbares wird durch den Standard ersetzt."""
    raw = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULTS)
    for name in ("enabled", "leds"):
        if isinstance(raw.get(name), bool):
            out[name] = raw[name]
    if isinstance(raw.get("device"), str) and raw["device"]:
        out["device"] = raw["device"]
    out["channel"] = _int(raw.get("channel"), 0, 16, 0)
    out["offset"] = _int(raw.get("offset"), 0, 127, 0)
    learned = raw.get("map")
    out["map"] = {e: s for e, s in (learned.items() if isinstance(learned, dict) else ())
                  if e in ELEMENTS[model] and isinstance(s, str) and _signal(s)}
    return out


def _signal(text: str) -> bool:
    kind, _, number = text.partition(":")
    return kind in ("note", "cc") and number.isascii() and number.isdigit() and int(number) < 128


def signals(model: str, cfg: dict) -> dict[str, str]:
    """Element -> „note:5“ oder „cc:5“: angelernt, sonst ab Werk. Ein angelerntes Signal gilt nur einem Element."""
    out = dict(cfg["map"])
    used = set(out.values())
    for element, note in ELEMENTS[model].items():
        if element in out or note is None or note + cfg["offset"] > 127:
            continue
        signal = f"note:{note + cfg['offset']}"
        if signal not in used:
            out[element] = signal
    return out


def lookup(model: str, cfg: dict) -> dict[str, str]:
    """Signal -> Element. Fader und Potis ab Werk gelten auch als Controller mit derselben Nummer, das ist am Pult
    einstellbar (Note oder CC)."""
    found = signals(model, cfg)
    out = {signal: element for element, signal in found.items()}
    for element, signal in found.items():
        if element[0] != "b" and element not in cfg["map"]:
            out.setdefault(signal.replace("note:", "cc:"), element)
    return out
