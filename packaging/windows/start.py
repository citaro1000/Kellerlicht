"""Einstiegspunkt für PyInstaller."""
import os
import sys

code = os.environ.pop("KELLERLICHT_CODE", "")   # Testversion (kellerlicht/testversion.py), gilt nur für diesen Lauf
if code:
    sys.path.insert(0, code)

from kellerlicht.desktop import main  # noqa: E402

main()
