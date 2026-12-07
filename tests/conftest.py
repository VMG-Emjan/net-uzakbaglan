"""Ortak test düzeneği."""
from __future__ import annotations

import sys

import pytest


@pytest.fixture(scope="session")
def tk_root():
    """Tüm pencere testleri için tek Tk kökü.

    Art arda çok sayıda Tk() açıp kapatmak bu makinede ara sıra Tcl/Tk kütüphane dosyalarının
    okunamamasıyla ('tcl_findLibrary', 'cursors.tcl') sonuçlanıyor; tek kök bunu önler.
    """
    if sys.platform != "win32":
        pytest.skip("Windows masaüstü penceresi")
    import tkinter as tk

    root = tk.Tk()
    root.geometry("200x100+10+10")
    root.withdraw()
    yield root
    root.destroy()
