"""Tek exe üretir: dist/OfisUzaktanBaglanti.exe

Kullanım:  python exe_derle.py
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
EXE_NAME = "OfisUzaktanBaglanti"

HIDDEN_IMPORTS = (
    "pynput.keyboard._win32",
    "pynput.mouse._win32",
    "diagnose",
)
# H.264 (PyAV), DXGI ekran yakalama (dxcam + comtypes)
COLLECT_ALL = ("av", "dxcam", "comtypes")
EXCLUDES = (
    "cv2",  # dxcam "numpy" işleme yolunu kullanıyoruz; OpenCV gereksiz ve exe'yi ~60 MB büyütür
    # Şimdilik yalnız ofis içi kullanım: internet kanalı (WebRTC, p2p.py) exe'ye girmez
    "p2p", "aiortc", "aioice", "pylibsrtp", "cryptography",
)


def main() -> int:
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--noconsole",
           "--name", EXE_NAME]
    for module in HIDDEN_IMPORTS:
        cmd += ["--hidden-import", module]
    for package in COLLECT_ALL:
        cmd += ["--collect-all", package]
    for module in EXCLUDES:
        cmd += ["--exclude-module", module]
    cmd.append("app.py")
    result = subprocess.run(cmd, cwd=HERE)
    if result.returncode == 0:
        print(f"\nHazır: {HERE / 'dist' / (EXE_NAME + '.exe')}")
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
