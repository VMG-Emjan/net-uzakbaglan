"""Windows'ta Tk penceresine dosya sürükle-bırak (ek kütüphane olmadan, WM_DROPFILES ile).

Tk'nin Windows'ta yerleşik sürükle-bırak desteği yoktur. Pencereyi DragAcceptFiles ile
işaretleyip pencere işleyicisini sarıyoruz; bırakılan yollar Tk ana thread'inde geri çağrıya verilir.
"""
from __future__ import annotations

import logging
import queue
import sys
from pathlib import Path
from typing import Callable

log = logging.getLogger("dragdrop")

WM_DROPFILES = 0x0233
WM_COPYGLOBALDATA = 0x0049
WM_COPYDATA = 0x004A
MSGFLT_ALLOW = 1
GWLP_WNDPROC = -4
MAX_PATH_CHARS = 32768
POLL_MS = 100  # bırakılan dosyaların arayüze aktarılma aralığı

DropHandler = Callable[[list[Path], list[Path]], None]  # (dosyalar, atlanan klasörler)


def split_drop(paths: list[str]) -> tuple[list[Path], list[Path]]:
    """Bırakılan yolları dosyalar ve klasörler olarak ayırır (klasörler şimdilik gönderilmez)."""
    files, folders = [], []
    for raw in paths:
        path = Path(raw)
        (folders if path.is_dir() else files).append(path)
    return files, folders


class DropTarget:
    """Bir Tk penceresini dosya bırakma hedefi yapar. Pencere kapanırken detach() çağrılmalı."""

    def __init__(self, widget, on_drop: DropHandler) -> None:
        self._widget = widget
        self._on_drop = on_drop
        self._hwnd = None
        self._old_proc = None
        self._new_proc = None  # ctypes geri çağrısı: çöp toplayıcı silmesin diye referans tutulur
        self._pending: queue.SimpleQueue = queue.SimpleQueue()  # pencere işleyicisi → Tk yoklaması
        if sys.platform == "win32":
            try:
                self._attach()
            except (OSError, AttributeError) as exc:  # sürükle-bırak olmasa da pencere çalışsın
                log.warning("Sürükle-bırak açılamadı: %s", exc)
        if self.enabled:
            self._widget.after(POLL_MS, self._poll)

    def _poll(self) -> None:
        """Normal Tk bağlamında: kuyruktaki bırakmaları teslim et."""
        if not self.enabled:
            return
        while True:
            try:
                paths = self._pending.get_nowait()
            except queue.Empty:
                break
            self._deliver(paths)
        self._widget.after(POLL_MS, self._poll)

    @property
    def enabled(self) -> bool:
        return self._old_proc is not None

    def _attach(self) -> None:
        import ctypes
        from ctypes import wintypes as w

        user32, shell32 = ctypes.WinDLL("user32"), ctypes.WinDLL("shell32")
        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
        user32.GetParent.argtypes = [w.HWND]
        user32.GetParent.restype = w.HWND
        user32.SetWindowLongPtrW.argtypes = [w.HWND, ctypes.c_int, ctypes.c_void_p]
        user32.SetWindowLongPtrW.restype = ctypes.c_void_p
        user32.CallWindowProcW.argtypes = [ctypes.c_void_p, w.HWND, w.UINT, w.WPARAM, w.LPARAM]
        user32.CallWindowProcW.restype = LRESULT
        user32.ChangeWindowMessageFilterEx.argtypes = [w.HWND, w.UINT, w.DWORD, ctypes.c_void_p]
        shell32.DragAcceptFiles.argtypes = [w.HWND, w.BOOL]
        shell32.DragQueryFileW.argtypes = [w.HANDLE, w.UINT, w.LPWSTR, w.UINT]
        shell32.DragQueryFileW.restype = w.UINT
        shell32.DragFinish.argtypes = [w.HANDLE]

        self._widget.update_idletasks()
        # Tk'nin winfo_id'si içerik penceresidir; bırakma mesajı üst düzey çerçeveye gelir
        hwnd = user32.GetParent(self._widget.winfo_id()) or self._widget.winfo_id()

        def window_proc(h, msg, wparam, lparam):
            if msg == WM_DROPFILES:
                try:
                    count = shell32.DragQueryFileW(wparam, 0xFFFFFFFF, None, 0)
                    buffer = ctypes.create_unicode_buffer(MAX_PATH_CHARS)
                    paths = [buffer.value for i in range(count)
                             if shell32.DragQueryFileW(wparam, i, buffer, MAX_PATH_CHARS)]
                finally:
                    shell32.DragFinish(wparam)
                # Burada Tk'ye (after() dahil) DOKUNMA: Tk olay döngüsü GIL'i bırakmışken Tcl'e yeniden
                # girmek Python'u "PyEval_RestoreThread" ölümcül hatasıyla çökertir. Yalnızca kuyruğa koy.
                self._pending.put(paths)
                return 0
            return user32.CallWindowProcW(self._old_proc, h, msg, wparam, lparam)

        self._new_proc = WNDPROC(window_proc)
        for message in (WM_DROPFILES, WM_COPYDATA, WM_COPYGLOBALDATA):
            # program yönetici olarak çalışırsa normal Gezgin'den bırakma da gelsin (UIPI)
            user32.ChangeWindowMessageFilterEx(hwnd, message, MSGFLT_ALLOW, None)
        self._old_proc = user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC,
                                                  ctypes.cast(self._new_proc, ctypes.c_void_p))
        if not self._old_proc:
            raise OSError("Pencere işleyicisi değiştirilemedi")
        shell32.DragAcceptFiles(hwnd, True)
        self._hwnd, self._user32, self._shell32 = hwnd, user32, shell32

    def _deliver(self, paths: list[str]) -> None:
        files, folders = split_drop(paths)
        try:
            self._on_drop(files, folders)
        except Exception:
            log.exception("Bırakılan dosyalar işlenemedi")

    def detach(self) -> None:
        """Eski pencere işleyicisini geri koyar (pencere yok edilmeden önce)."""
        if self._old_proc is None or self._hwnd is None:
            return
        try:
            self._shell32.DragAcceptFiles(self._hwnd, False)
            self._user32.SetWindowLongPtrW(self._hwnd, GWLP_WNDPROC, self._old_proc)
        except OSError as exc:
            log.warning("Sürükle-bırak kapatılamadı: %s", exc)
        self._old_proc = None
