"""Oturum uyarı şeridi ve zaman aşımlı onay penceresi.

Şerit: ana pencere simge durumuna küçültülse de bilgisayarın başındaki kişi ekranının uzaktan
görüntülendiğini görsün diye çerçevesiz, her zaman üstte, kapatma düğmesi olmayan küçük bir Tk
penceresi (Toplevel). Yalnızca oturum bitince kaybolur; "Oturumu sonlandır" düğmesi oturumu hemen
keser. Sürüklenemez ve her yeniden-üste-alma adımında ekranın üst ortasına geri konur: oturum
sırasında fare karşı tarafın elinde olduğundan, karşı taraf şeridi ekran dışına itememeli.

Onay penceresi: "İzin ver" / "Reddet"; süre içinde cevap verilmezse kendiliğinden reddeder.
"""
from __future__ import annotations

import logging
import sys
from typing import Callable

from common import CONSENT_TIMEOUT_S

log = logging.getLogger("banner")

BANNER_BG = "#c62828"
BANNER_FG = "white"
REASSERT_MS = 1500  # başka bir "üstte" pencere örtmesin, yeri değişmesin diye yeniden üste alınır ve yerleştirilir
TOP_MARGIN_PX = 6
FLASH_COUNT = 5
TICK_MS = 1000


def peer_label(info: dict) -> str:
    """{'name', 'id'} → 'MASA-PC (ID 123 456 789)' (karşı tarafın beyanı; boşsa genel ad)."""
    from common import format_id

    name = str(info.get("name") or "").strip()
    peer_id = str(info.get("id") or "")
    if name and peer_id:
        return f"{name} (ID {format_id(peer_id)})"
    if peer_id:
        return f"ID {format_id(peer_id)}"
    return name or "bilinmeyen bilgisayar"


class SessionBanner:
    """show(metin) ile görünür, hide() ile kaybolur. Tüm çağrılar Tk ana thread'inden."""

    def __init__(self, root, on_end: Callable[[], None]) -> None:
        self._root = root
        self._on_end = on_end
        self._top = None
        self._text_var = None
        self._after_id = None

    @property
    def visible(self) -> bool:
        return self._top is not None and self._top.winfo_exists() and self._top.state() == "normal"

    @property
    def window(self):
        return self._top

    def home_position(self) -> tuple[int, int]:
        """Şeridin durması gereken yer: ekranın üst ortası."""
        top = self._top
        top.update_idletasks()
        return max((top.winfo_screenwidth() - top.winfo_reqwidth()) // 2, 0), TOP_MARGIN_PX

    def show(self, text: str) -> None:
        if self._top is None:
            self._build()
        self._text_var.set(text)
        self._place()  # gizliyken yerleştir: çerçevesiz pencere gösterildikten sonraki ilk konum ayarı kayboluyor
        self._top.deiconify()
        self._cancel_tick()
        self._keep_on_top()

    def hide(self) -> None:
        self._cancel_tick()
        if self._top is not None:
            self._top.withdraw()

    def destroy(self) -> None:
        self.hide()
        if self._top is not None:
            self._top.destroy()
            self._top = None

    def _build(self) -> None:
        import tkinter as tk

        top = tk.Toplevel(self._root, bg=BANNER_BG)
        top.withdraw()
        top.overrideredirect(True)            # çerçeve, kapat / küçült düğmesi yok; görev çubuğunda görünmez
        top.attributes("-topmost", True)
        top.protocol("WM_DELETE_WINDOW", lambda: None)  # Alt+F4 ile kapanmaz
        self._text_var = tk.StringVar()
        tk.Label(top, textvariable=self._text_var, bg=BANNER_BG, fg=BANNER_FG,
                 font=("Segoe UI", 10, "bold")).pack(side="left", padx=(12, 8), pady=6)
        tk.Button(top, text="Oturumu sonlandır", command=self._end, relief="flat",
                  bg="white", fg=BANNER_BG, font=("Segoe UI", 9, "bold")).pack(side="right", padx=8, pady=5)
        self._top = top

    def _place(self) -> None:
        x, y = self.home_position()
        self._top.geometry(f"+{x}+{y}")  # her turda: başka bir yolla kaydırılmış olsa da geri gelir

    def _keep_on_top(self) -> None:
        if self._top is None:
            return
        self._top.attributes("-topmost", True)
        self._top.lift()
        self._place()  # en son: -topmost'u yeniden vermek, ondan önce istenen konumu geri alıyor
        self._after_id = self._root.after(REASSERT_MS, self._keep_on_top)

    def _cancel_tick(self) -> None:
        if self._after_id is not None:
            self._root.after_cancel(self._after_id)
            self._after_id = None

    def _end(self) -> None:
        try:
            self._on_end()
        except Exception:
            log.exception("Oturum sonlandırılamadı")


class ConsentDialog:
    """Engellemeyen onay sorusu. on_answer(True/False) tam bir kez çağrılır; süre dolarsa False."""

    def __init__(self, root, message: str, on_answer: Callable[[bool], None],
                 timeout_s: int = CONSENT_TIMEOUT_S) -> None:
        import tkinter as tk

        self._root = root
        self._on_answer = on_answer
        self._remaining = timeout_s
        self._done = False
        self._after_id = None
        # transient değil: ana pencere küçültülmüş olsa da görünür kalsın
        top = self.window = tk.Toplevel(root, padx=18, pady=14)
        top.title("Bağlantı isteği")
        top.attributes("-topmost", True)
        top.resizable(False, False)
        top.protocol("WM_DELETE_WINDOW", lambda: self.answer(False))
        tk.Label(top, text=message, justify="left", font=("Segoe UI", 10)).pack(anchor="w")
        self._countdown = tk.StringVar()
        tk.Label(top, textvariable=self._countdown, fg="#5b6573", font=("Segoe UI", 9)).pack(anchor="w", pady=(8, 0))
        row = tk.Frame(top)
        row.pack(anchor="e", pady=(12, 0))
        self.allow_button = tk.Button(row, text="İzin ver", width=12, command=lambda: self.answer(True))
        self.allow_button.pack(side="left", padx=4)
        self.deny_button = tk.Button(row, text="Reddet", width=12, command=lambda: self.answer(False))
        self.deny_button.pack(side="left", padx=4)
        top.bind("<Escape>", lambda _e: self.answer(False))
        self.deny_button.focus_set()  # Enter'a yanlışlıkla basmak izin vermesin
        self._tick()

    @property
    def done(self) -> bool:
        return self._done

    def answer(self, accepted: bool) -> None:
        if self._done:
            return
        self._done = True
        if self._after_id is not None:
            self._root.after_cancel(self._after_id)
            self._after_id = None
        try:
            self.window.destroy()
        except Exception:  # pencere zaten kapanmış olabilir
            log.debug("Onay penceresi kapatılamadı")
        self._on_answer(accepted)

    def _tick(self) -> None:
        if self._done:
            return
        if self._remaining <= 0:
            self.answer(False)
            return
        self._countdown.set(f"{self._remaining} sn içinde cevap verilmezse bağlantı reddedilir.")
        self._remaining -= 1
        self._after_id = self._root.after(TICK_MS, self._tick)


def bring_to_front(root) -> None:
    """Oturum başladı: ana pencereyi geri getir, öne al ve görev çubuğunda yanıp söndür."""
    try:
        root.deiconify()
        root.lift()
        root.attributes("-topmost", True)
        root.after(800, lambda: root.attributes("-topmost", False))
    except Exception:  # pencere kapanıyor olabilir
        log.exception("Ana pencere öne getirilemedi")
        return
    flash_taskbar(root)


def flash_taskbar(root, count: int = FLASH_COUNT) -> bool:
    """Windows: görev çubuğu düğmesini yanıp söndürür (FlashWindowEx). Başka sistemde False."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class FLASHWINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                        ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]

        flash_all, flash_until_foreground = 0x3, 0xC
        hwnd = int(root.wm_frame(), 16)
        info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, flash_all | flash_until_foreground, count, 0)
        ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))
        return True
    except (AttributeError, OSError, ValueError):
        log.debug("Görev çubuğu yanıp söndürülemedi")
        return False
