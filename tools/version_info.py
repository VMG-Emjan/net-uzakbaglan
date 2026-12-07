"""Writes a PyInstaller version resource file (product name / version on the exe).

Usage:  python tools/version_info.py <version> <output-file>
        <version> may be a tag such as v1.2.3; missing parts become 0.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

PRODUCT = "Ofis Uzaktan Baglanti"
DESCRIPTION = "Ofis Uzaktan Baglanti - office LAN remote desktop"
COMPANY = "VMG-Emjan"
EXE_NAME = "OfisUzaktanBaglanti.exe"
COPYRIGHT = "Copyright (c) 2026 VMG-Emjan, MIT License"

TEMPLATE = """VSVersionInfo(
  ffi=FixedFileInfo(filevers={tup}, prodvers={tup}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', {company!r}),
      StringStruct('FileDescription', {description!r}),
      StringStruct('FileVersion', {text!r}),
      StringStruct('InternalName', {internal!r}),
      StringStruct('LegalCopyright', {copyright!r}),
      StringStruct('OriginalFilename', {exe!r}),
      StringStruct('ProductName', {product!r}),
      StringStruct('ProductVersion', {text!r})])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def parse_version(raw: str) -> tuple[int, int, int, int]:
    numbers = [int(n) for n in re.findall(r"\d+", raw)][:4]
    return tuple(numbers + [0] * (4 - len(numbers)))  # type: ignore[return-value]


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    tup = parse_version(argv[1])
    text = ".".join(str(n) for n in tup)
    Path(argv[2]).write_text(TEMPLATE.format(
        tup=tup, text=text, company=COMPANY, description=DESCRIPTION, internal=EXE_NAME[:-4],
        copyright=COPYRIGHT, exe=EXE_NAME, product=PRODUCT), encoding="utf-8")
    print(f"{argv[2]}: {PRODUCT} {text}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
