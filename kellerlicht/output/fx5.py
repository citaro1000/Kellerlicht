"""DMX über das FX5 USB-DMX-Interface und baugleich angesprochene Geräte (Digital Enlightenment, Nodle U1).

Das Interface ist ein USB-HID-Gerät, braucht also keinen Treiber und hat keinen COM-Anschluss. Es speichert alle
512 Kanäle und erzeugt das DMX-Signal selbst. Der Rechner schickt Berichte mit 33 Byte:

* Byte 0 = 0 bis 15: Block mit 32 Kanälen, danach die 32 Werte
* Byte 0 = 16: Betriebsart, danach ihre Nummer (0 = Standby, 2 = Werte vom PC auf den DMX-Ausgang)

Das Protokoll ist im Treiber des Herstellers (github.com/fx5/usbdmx) und im HID-Plugin von QLC+ nachzulesen.
Der Zugriff geht direkt über das Betriebssystem. So läuft er ohne weiteres Paket auch als Testversion in einer
älteren EXE.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from .usb_dmx import UsbWorker

DEVICES = {                          # bei mehreren Geräten gilt diese Reihenfolge
    (0x16C0, 0x088B): "FX5",
    (0x04B4, 0x0F1F): "Digital Enlightenment USB-DMX",
    (0x16D0, 0x0830): "Nodle U1",
}
HID_GUID = "4d1e55b2-f16f-11cf-88cb-001111000030"
HIDRAW = Path("/sys/class/hidraw")
FPS = 40
BLOCK = 32
BLOCKS = 512 // BLOCK
SET_MODE = 16
STANDBY, PC_TO_DMX = 0, 2


class LinuxPort:
    def __init__(self, path):
        try:
            self.fd = os.open(path, os.O_RDWR | os.O_CLOEXEC)
        except PermissionError:
            raise OSError(f"keine Zugriffsrechte auf {path}, udev-Regel fehlt (siehe README, Abschnitt FX5)") from None

    def write(self, report: bytes) -> None:
        os.write(self.fd, report)

    def close(self) -> None:
        os.close(self.fd)


class WindowsPort:
    def __init__(self, path):
        import ctypes
        from ctypes import wintypes

        self.ctypes = ctypes
        self.dll = dll = ctypes.WinDLL("kernel32", use_last_error=True)
        dll.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        dll.CreateFileW.restype = wintypes.HANDLE
        dll.WriteFile.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD,
                                  ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
        dll.CloseHandle.argtypes = [wintypes.HANDLE]
        # GENERIC_READ | GENERIC_WRITE, für andere Programme mitbenutzbar, OPEN_EXISTING
        self.handle = dll.CreateFileW(str(path), 0xC0000000, 3, None, 3, 0, None)
        if self.handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        self.written = wintypes.DWORD()

    def write(self, report: bytes) -> None:
        if not self.dll.WriteFile(self.handle, report, len(report), self.ctypes.byref(self.written), None):
            raise self.ctypes.WinError(self.ctypes.get_last_error())

    def close(self) -> None:
        self.dll.CloseHandle(self.handle)


open_port = WindowsPort if sys.platform == "win32" else LinuxPort


def _linux_devices():
    for entry in HIDRAW.glob("hidraw*"):
        try:
            lines = (entry / "device" / "uevent").read_text().splitlines()
            # z. B. HID_ID=0003:000016C0:0000088B
            _, vid, pid = next(line for line in lines if line.startswith("HID_ID="))[7:].split(":")
        except (OSError, StopIteration, ValueError):
            continue                 # gerade abgezogen
        yield (int(vid, 16), int(pid, 16)), f"/dev/{entry.name}"


def windows_interfaces(guid: str) -> list[str]:
    """Pfade aller angeschlossenen Geräte einer Geräteklasse."""
    import ctypes
    import uuid

    dll = ctypes.WinDLL("cfgmgr32")
    cls = ctypes.create_string_buffer(uuid.UUID(guid).bytes_le, 16)
    size = ctypes.c_ulong()
    for _ in range(3):               # zwischen beiden Aufrufen kann ein Gerät dazukommen
        code = dll.CM_Get_Device_Interface_List_SizeW(ctypes.byref(size), cls, None, 0)
        if code == 0:
            buf = ctypes.create_unicode_buffer(size.value)
            code = dll.CM_Get_Device_Interface_ListW(cls, None, buf, size, 0)
            if code == 0:
                return [p for p in buf[:].split("\0") if p]
    raise OSError(f"USB-Geräte lassen sich nicht auflisten (Fehler {code})")


def _windows_devices():
    for path in windows_interfaces(HID_GUID):
        # z. B. \\?\hid#vid_16c0&pid_088b#7&2f1a...#{4d1e55b2-...}
        m = re.search(r"#vid_([0-9a-f]{4})&pid_([0-9a-f]{4})", path, re.IGNORECASE)
        if m:
            yield (int(m[1], 16), int(m[2], 16)), path


def find_devices() -> list[tuple[str, str]]:
    """Angeschlossene Interfaces als (Name, Pfad), FX5 zuerst."""
    found = _windows_devices() if sys.platform == "win32" else _linux_devices()
    order = list(DEVICES)
    found = sorted((order.index(ids), path) for ids, path in found if ids in DEVICES)
    return [(DEVICES[order[i]], path) for i, path in found]


def found_names() -> list[str]:
    """Für die Einstellungsseite. Ein Fehler beim Suchen steht schon im Zustand des Ausgangs."""
    try:
        return [name for name, _ in find_devices()]
    except Exception:
        return []


def report(first: int, data: bytes) -> bytes:
    """Ein Bericht, davor die Berichtsnummer 0, die HID-Treiber erwarten."""
    return bytes([0, first]) + data.ljust(BLOCK, b"\0")


class Fx5Dmx(UsbWorker):
    label = "FX5"

    def _session(self) -> None:
        devices = find_devices()
        if not devices:
            raise OSError("kein FX5-Interface gefunden")
        name, path = devices[0]
        port = open_port(path)
        try:
            port.write(report(SET_MODE, bytes([PC_TO_DMX])))
            sent: list[bytes | None] = [None] * BLOCKS
            turn = 0
            while not self._stop.is_set():
                data = self._slots[1:]
                for i in range(BLOCKS):
                    block = data[i * BLOCK:(i + 1) * BLOCK]
                    # Nur Änderungen senden, dazu reihum einen Block: So fällt auch bei ruhigem Licht auf,
                    # wenn das Interface abgezogen wird.
                    if block != sent[i] or i == turn:
                        port.write(report(i, block))
                        sent[i] = block
                turn = (turn + 1) % BLOCKS
                self._set_status(True, f"{name} sendet")
                self._stop.wait(1 / FPS)
            port.write(report(SET_MODE, bytes([STANDBY])))   # sonst bliebe das letzte Bild stehen
        finally:
            port.close()
