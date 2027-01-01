"""Schreibt die Release-Version ans Ende einer fertig gebauten und geprüften KellerLicht.exe.

So muss die EXE für ein Release nicht noch einmal gebaut werden. Gelesen wird der Eintrag von kellerlicht/update.py.
Aufruf: python packaging/windows/stamp.py KellerLicht.exe v0.9.6 2027-01-01T17:24:02Z
"""
import json
import sys
from pathlib import Path

MARK = b"\nKELLERLICHT-BUILD:"


def stamp(content: bytes, version: str, date: str = "") -> bytes:
    return content + MARK + json.dumps({"version": version, "date": date}).encode()


if __name__ == "__main__":
    exe = Path(sys.argv[1])
    exe.write_bytes(stamp(exe.read_bytes(), *sys.argv[2:4]))
