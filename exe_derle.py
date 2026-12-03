"""Tek exe üretir: dist\\UzakBaglan.exe

Kullanım:  python exe_derle.py
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent

HIDDEN_IMPORTS = (
    "pynput.keyboard._win32",
    "pynput.mouse._win32",
)
COLLECT_ALL = ("aiortc", "aioice", "av", "pylibsrtp")  # WebRTC'nin C eklentileri ve veri dosyaları


def main() -> int:
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--noconsole",
           "--name", "UzakBaglan"]
    for module in HIDDEN_IMPORTS:
        cmd += ["--hidden-import", module]
    for package in COLLECT_ALL:
        cmd += ["--collect-all", package]
    cmd.append("app.py")
    result = subprocess.run(cmd, cwd=HERE)
    if result.returncode == 0:
        print(f"\nHazır: {HERE / 'dist' / 'UzakBaglan.exe'}")
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
