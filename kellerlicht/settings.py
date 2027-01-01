"""Einstellungsseite: Werte prüfen, in config.json speichern und angeschlossene Geräte auflisten."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import sys
from pathlib import Path

from .output.usb_dmx import FTDI_VID, TYPES

EDITABLE = ("http_port", "fps", "sacn", "uart", "usb_dmx", "fx5")
MAX_UNIVERSE = 63999
DEVICE = re.compile(r"/dev/[\w./:+-]+|COM\d+", re.IGNORECASE)


class SettingsError(ValueError):
    """Ungültige Eingabe. `field` benennt das Feld, z. B. „sacn.priority“."""

    def __init__(self, field: str, msg: str):
        super().__init__(msg)
        self.field = field


def _int(field: str, label: str, value, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise SettingsError(field, f"{label}: bitte eine ganze Zahl von {low} bis {high} eingeben")
    return value


def _bool(field: str, value) -> bool:
    if not isinstance(value, bool):
        raise SettingsError(field, "Ein/Aus muss true oder false sein")
    return value


def _ipv4(field: str, label: str, value) -> str:
    try:
        return str(ipaddress.IPv4Address(str(value).strip()))
    except ValueError:
        raise SettingsError(field, f"{label}: „{value}“ ist keine IPv4-Adresse") from None


def _device(field: str, value, auto: bool) -> str:
    value = str(value).strip()
    if not (auto and value == "auto") and not DEVICE.fullmatch(value):
        raise SettingsError(field, f"Anschluss „{value}“ ist ungültig, erwartet z. B. /dev/ttyUSB0 oder COM3")
    return value


def merge(cfg: dict, changes: dict) -> dict:
    """Geänderte Einstellungen über die aktuellen legen und alles prüfen. `cfg` bleibt unverändert."""
    if not isinstance(changes, dict):
        raise SettingsError("", "Ungültige Einstellungen")
    new = {}
    for key in EDITABLE:
        value = changes.get(key, cfg[key])
        if isinstance(cfg[key], dict):
            if not isinstance(value, dict):
                raise SettingsError(key, f"{key} ist ungültig")
            value = {**cfg[key], **value}
        new[key] = value

    _int("http_port", "Port", new["http_port"], 1, 65535)
    _int("fps", "Bildrate", new["fps"], 1, 44)

    sacn = new["sacn"]
    _bool("sacn.enabled", sacn["enabled"])
    sacn["source_name"] = str(sacn["source_name"]).strip()
    if not 1 <= len(sacn["source_name"].encode()) <= 63:
        raise SettingsError("sacn.source_name", "Quellname: bitte 1 bis 63 Zeichen eingeben")
    _int("sacn.priority", "Priorität", sacn["priority"], 0, 200)
    sacn["bind_ip"] = _ipv4("sacn.bind_ip", "Netzwerk", sacn["bind_ip"]) if sacn["bind_ip"] else ""
    if not isinstance(sacn["unicast"], dict):
        raise SettingsError("sacn.unicast", "Unicast-Ziele sind ungültig")
    unicast = {}
    for uni, ip in sacn["unicast"].items():
        uni = int(uni) if str(uni).isdecimal() else uni
        _int("sacn.unicast", "Unicast-Universum", uni, 1, MAX_UNIVERSE)
        unicast[str(uni)] = _ipv4("sacn.unicast", f"Unicast-Ziel für Universum {uni}", ip)
    sacn["unicast"] = unicast

    for key, name in (("usb_dmx", "USB-DMX"), ("fx5", "FX5"), ("uart", "GPIO-DMX")):
        part = new[key]
        _bool(f"{key}.enabled", part["enabled"])
        _int(f"{key}.universe", f"{name}-Universum", part["universe"], 1, MAX_UNIVERSE)
        if "device" in part:
            part["device"] = _device(f"{key}.device", part["device"], auto=key == "usb_dmx")
    if new["usb_dmx"]["type"] not in TYPES:
        raise SettingsError("usb_dmx.type", f"Bauart unbekannt, möglich: {', '.join(TYPES)}")
    if (new["usb_dmx"]["enabled"] and new["uart"]["enabled"]
            and new["usb_dmx"]["device"] == new["uart"]["device"]):
        raise SettingsError("uart.device", "USB-DMX und GPIO-DMX können nicht denselben Anschluss benutzen")
    return new


def check_port(port: int) -> None:
    """Ein belegter oder gesperrter Port würde den nächsten Start verhindern."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if sys.platform != "win32":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", port))
        except OSError as e:
            raise SettingsError("http_port", f"Port {port} ist nicht nutzbar: {e.strerror}") from None


def save(path: Path, new: dict) -> None:
    """Schreibt nur die bekannten Schlüssel, alles andere in config.json bleibt stehen."""
    raw = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    for key, value in new.items():
        if isinstance(value, dict) and isinstance(raw.get(key), dict):
            raw[key].update(value)
        else:
            raw[key] = value
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)      # nie eine halbe Datei hinterlassen


def serial_ports() -> list[dict]:
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    return [{"device": p.device, "ftdi": p.vid == FTDI_VID,
             "text": p.product or (p.description if p.description not in ("n/a", p.device, p.name) else "") or ""}
            for p in sorted(list_ports.comports(), key=lambda p: p.device)]


def lan_ip() -> str | None:
    """Adresse dieses Rechners im Netzwerk (es wird nichts gesendet)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
        except OSError:
            return None


def networks() -> list[dict]:
    """IPv4-Adressen dieses Rechners, unter Linux mit dem Namen der Netzwerkkarte."""
    found = []
    if sys.platform == "win32":
        try:
            found = [{"ip": ip, "name": ""} for ip in socket.gethostbyname_ex(socket.gethostname())[2]]
        except OSError:
            pass
    else:
        try:
            import fcntl
        except ImportError:
            return []
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            for _, name in socket.if_nameindex():
                try:           # 0x8915 = SIOCGIFADDR
                    res = fcntl.ioctl(s.fileno(), 0x8915, name.encode()[:15].ljust(256, b"\0"))
                except OSError:
                    continue   # Karte ohne IPv4-Adresse
                found.append({"ip": socket.inet_ntoa(res[20:24]), "name": name})
    return [n for n in found if not n["ip"].startswith("127.")]
