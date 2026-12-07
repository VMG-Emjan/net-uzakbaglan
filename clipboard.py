"""Pano paylaşımı (metin, iki yönlü).

Her iki taraf kendi panosunu izler; yeni bir metin kopyalanınca karşıya gönderir:
  {"type": "clipboard", "text": "..."}
Karşıdan gelen metin panoya yazılır ve geri yansıtılmaz (döngü olmaz). Oturum başlamadan
panoda olan metin gönderilmez: yalnızca oturum sırasında yapılan kopyalamalar gider.
"""
from __future__ import annotations

import logging
import sys
import threading
import time
from typing import Callable, Protocol

log = logging.getLogger("clipboard")

MAX_TEXT_CHARS = 1_000_000   # ~2 MB UTF-16; daha büyük metin gönderilmez / kabul edilmez
POLL_INTERVAL_S = 0.3
OPEN_RETRIES = 10            # pano başka bir programda açıksa kısa süre tekrar dene
OPEN_RETRY_DELAY_S = 0.02


class ClipboardBackend(Protocol):
    def sequence(self) -> int: ...
    def get_text(self) -> str | None: ...
    def set_text(self, text: str) -> None: ...


# ---------------------------------------------------------------- Windows panosu
class WinClipboard:
    """Win32 pano API'si (ctypes). Her thread'den kullanılabilir."""

    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes as w

        self._ctypes = ctypes
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        u, k = self._user32, self._kernel32
        u.OpenClipboard.argtypes = [w.HWND]
        u.GetClipboardData.argtypes = [w.UINT]
        u.GetClipboardData.restype = w.HANDLE
        u.SetClipboardData.argtypes = [w.UINT, w.HANDLE]
        u.SetClipboardData.restype = w.HANDLE
        u.GetClipboardSequenceNumber.restype = w.DWORD
        k.GlobalAlloc.argtypes = [w.UINT, ctypes.c_size_t]
        k.GlobalAlloc.restype = w.HGLOBAL
        k.GlobalLock.argtypes = [w.HGLOBAL]
        k.GlobalLock.restype = w.LPVOID
        k.GlobalUnlock.argtypes = [w.HGLOBAL]
        k.GlobalFree.argtypes = [w.HGLOBAL]

    def sequence(self) -> int:
        return int(self._user32.GetClipboardSequenceNumber())

    def _open(self) -> bool:
        for _ in range(OPEN_RETRIES):
            if self._user32.OpenClipboard(None):
                return True
            time.sleep(OPEN_RETRY_DELAY_S)
        return False

    def get_text(self) -> str | None:
        if not self._open():
            return None
        try:
            handle = self._user32.GetClipboardData(self.CF_UNICODETEXT)
            if not handle:
                return None  # panoda metin yok (ör. resim)
            pointer = self._kernel32.GlobalLock(handle)
            if not pointer:
                return None
            try:
                return self._ctypes.wstring_at(pointer)
            finally:
                self._kernel32.GlobalUnlock(handle)
        finally:
            self._user32.CloseClipboard()

    def set_text(self, text: str) -> None:
        data = text.encode("utf-16-le") + b"\x00\x00"
        if not self._open():
            raise OSError("Pano başka bir program tarafından kullanılıyor")
        try:
            self._user32.EmptyClipboard()
            handle = self._kernel32.GlobalAlloc(self.GMEM_MOVEABLE, len(data))
            if not handle:
                raise MemoryError("Pano için bellek ayrılamadı")
            pointer = self._kernel32.GlobalLock(handle)
            self._ctypes.memmove(pointer, data, len(data))
            self._kernel32.GlobalUnlock(handle)
            if not self._user32.SetClipboardData(self.CF_UNICODETEXT, handle):
                self._kernel32.GlobalFree(handle)  # başarısızsa bellek bizde kalır
                raise OSError("Panoya yazılamadı")
        finally:
            self._user32.CloseClipboard()


def default_backend() -> ClipboardBackend | None:
    return WinClipboard() if sys.platform == "win32" else None


# ---------------------------------------------------------------- eşitleme
def valid_clipboard_message(message: dict) -> bool:
    text = message.get("text")
    return isinstance(text, str) and 0 < len(text) <= MAX_TEXT_CHARS


class ClipboardSync:
    """Yerel panoyu izler, yeni metni gönderir; gelen metni panoya yazar (geri yansıtmadan)."""

    def __init__(self, backend: ClipboardBackend, send: Callable[[dict], None],
                 on_event: Callable[[str, dict], None] = lambda _k, _i: None,
                 interval_s: float = POLL_INTERVAL_S) -> None:
        self._backend = backend
        self._send = send
        self._on_event = on_event
        self._interval_s = interval_s
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._seen = backend.sequence()  # oturumdan önce kopyalanmış olan gönderilmez
        self._last_remote: str | None = None

    def start(self) -> "ClipboardSync":
        threading.Thread(target=self._run, name="clipboard", daemon=True).start()
        return self

    def stop(self) -> None:
        self._stopped.set()

    def _run(self) -> None:
        while not self._stopped.wait(self._interval_s):
            try:
                self.poll_once()
            except Exception:  # pano hatası oturumu düşürmesin
                log.exception("Pano okunamadı")

    def poll_once(self) -> None:
        with self._lock:
            sequence = self._backend.sequence()
            if sequence == self._seen:
                return
            self._seen = sequence
            text = self._backend.get_text()
            if not text or text == self._last_remote or len(text) > MAX_TEXT_CHARS:
                return  # metin değil / karşıdan gelenin kendisi / çok büyük
            self._last_remote = None
        self._send({"type": "clipboard", "text": text})
        self._on_event("clipboard_out", {"chars": len(text)})

    def apply(self, message: dict) -> None:
        """Karşıdan gelen metni panoya yaz."""
        if not valid_clipboard_message(message):
            return
        text = message["text"]
        with self._lock:
            try:
                self._backend.set_text(text)
            except (OSError, MemoryError) as exc:
                log.warning("Panoya yazılamadı: %s", exc)
                return
            self._last_remote = text
            self._seen = self._backend.sequence()  # kendi yazdığımızı yeni kopyalama sanma
        self._on_event("clipboard_in", {"chars": len(text)})
