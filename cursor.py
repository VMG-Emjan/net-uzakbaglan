"""Uzak fare imleci: paylaşan tarafta okuma ve şekil çıkarma, bağlanan tarafta çözme.

DXGI ekran görüntüsü imleci içermez; imleç ayrı mesajlarla gider:
  {"type": "cursor_shape", "id": n, "hx": .., "hy": .., "png": base64}   (şekil başına bir kez)
  {"type": "cursor", "id": n, "x": 0..1, "y": 0..1, "visible": bool}    (değişince, en fazla 30/sn)

Şekil, imleci siyah ve beyaz zemine iki kez çizip farktan saydamlık çıkararak elde edilir;
renkli (32 bit), tek renkli ve ters renkli (ör. metin imleci) imleçlerin hepsinde çalışır.
"""
from __future__ import annotations

import base64
import binascii
import io
import logging
import sys
from typing import Callable, NamedTuple

log = logging.getLogger("cursor")

RENDER_SIZE = 128          # imlecin çizildiği tuval (büyük erişilebilirlik imleçleri dahil)
MAX_SHAPE_SIDE = 256       # bağlanan tarafın kabul ettiği en büyük şekil
MAX_PNG_BYTES = 256 * 1024
MAX_CACHED_SHAPES = 64
POSITION_DECIMALS = 4      # 1920 px'te ~0,2 px: gereksiz mesajı önler


class CursorInfo(NamedTuple):
    visible: bool
    handle: int
    x: int
    y: int


class CursorShape(NamedTuple):
    rgba: bytes
    width: int
    height: int
    hot_x: int
    hot_y: int


# ---------------------------------------------------------------- Windows: okuma ve çizim
def _win32():
    """ctypes tanımları (yalnızca Windows'ta, ilk kullanımda yüklenir)."""
    import ctypes
    from ctypes import wintypes as w

    class POINT(ctypes.Structure):
        _fields_ = [("x", w.LONG), ("y", w.LONG)]

    class CURSORINFO(ctypes.Structure):
        _fields_ = [("cbSize", w.DWORD), ("flags", w.DWORD), ("hCursor", w.HANDLE), ("ptScreenPos", POINT)]

    class ICONINFO(ctypes.Structure):
        _fields_ = [("fIcon", w.BOOL), ("xHotspot", w.DWORD), ("yHotspot", w.DWORD),
                    ("hbmMask", w.HBITMAP), ("hbmColor", w.HBITMAP)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", w.DWORD), ("biWidth", w.LONG), ("biHeight", w.LONG), ("biPlanes", w.WORD),
                    ("biBitCount", w.WORD), ("biCompression", w.DWORD), ("biSizeImage", w.DWORD),
                    ("biXPelsPerMeter", w.LONG), ("biYPelsPerMeter", w.LONG), ("biClrUsed", w.DWORD),
                    ("biClrImportant", w.DWORD)]

    user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    user32.GetCursorInfo.argtypes = [ctypes.POINTER(CURSORINFO)]
    user32.GetIconInfo.argtypes = [w.HANDLE, ctypes.POINTER(ICONINFO)]
    user32.DrawIconEx.argtypes = [w.HDC, ctypes.c_int, ctypes.c_int, w.HANDLE, ctypes.c_int, ctypes.c_int,
                                  w.UINT, w.HANDLE, w.UINT]
    user32.LoadCursorW.argtypes = [w.HINSTANCE, w.LPVOID]
    user32.LoadCursorW.restype = w.HANDLE
    gdi32.CreateCompatibleDC.argtypes = [w.HDC]
    gdi32.CreateCompatibleDC.restype = w.HDC
    gdi32.CreateDIBSection.argtypes = [w.HDC, ctypes.c_void_p, w.UINT, ctypes.POINTER(ctypes.c_void_p),
                                       w.HANDLE, w.DWORD]
    gdi32.CreateDIBSection.restype = w.HBITMAP
    gdi32.SelectObject.argtypes = [w.HDC, w.HGDIOBJ]
    gdi32.SelectObject.restype = w.HGDIOBJ
    gdi32.DeleteObject.argtypes = [w.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [w.HDC]
    return ctypes, user32, gdi32, CURSORINFO, ICONINFO, BITMAPINFOHEADER


_WIN = None


def _api():
    global _WIN
    if _WIN is None:
        _WIN = _win32()
    return _WIN


CURSOR_SHOWING = 0x1
DI_NORMAL = 0x3
IDC_ARROW, IDC_IBEAM, IDC_HAND = 32512, 32513, 32649


def system_cursor(idc: int) -> int:
    """Hazır sistem imlecinin tanıtıcısı (testler için)."""
    _ctypes, user32, *_ = _api()
    return int(user32.LoadCursorW(None, idc) or 0)


def read_cursor() -> CursorInfo:
    ctypes, user32, _gdi, CURSORINFO, _ii, _bih = _api()
    info = CURSORINFO()
    info.cbSize = ctypes.sizeof(CURSORINFO)
    if not user32.GetCursorInfo(ctypes.byref(info)):
        return CursorInfo(False, 0, 0, 0)
    visible = bool(info.flags & CURSOR_SHOWING) and bool(info.hCursor)
    return CursorInfo(visible, int(info.hCursor or 0), info.ptScreenPos.x, info.ptScreenPos.y)


def _draw_on(fill: int, handle: int, size: int):
    """İmleci düz renk (0 siyah / 255 beyaz) zemine çizer → numpy (size, size, 4) BGRA."""
    import numpy as np

    ctypes, user32, gdi32, _ci, _ii, BITMAPINFOHEADER = _api()
    header = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), size, -size, 1, 32, 0, 0, 0, 0, 0, 0)
    bits = ctypes.c_void_p()
    hdc = gdi32.CreateCompatibleDC(None)
    hbm = gdi32.CreateDIBSection(hdc, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
    if not hdc or not hbm:
        raise OSError("İmleç için çizim yüzeyi açılamadı")
    old = gdi32.SelectObject(hdc, hbm)
    try:
        ctypes.memset(bits, fill, size * size * 4)
        user32.DrawIconEx(hdc, 0, 0, handle, 0, 0, 0, None, DI_NORMAL)
        ctypes.windll.gdi32.GdiFlush()
        return np.frombuffer(ctypes.string_at(bits, size * size * 4), np.uint8).reshape(size, size, 4).copy()
    finally:
        gdi32.SelectObject(hdc, old)
        gdi32.DeleteObject(hbm)
        gdi32.DeleteDC(hdc)


def _hotspot(handle: int) -> tuple[int, int]:
    ctypes, user32, gdi32, _ci, ICONINFO, _bih = _api()
    info = ICONINFO()
    if not user32.GetIconInfo(handle, ctypes.byref(info)):
        return 0, 0
    for bitmap in (info.hbmMask, info.hbmColor):  # GetIconInfo'nun verdiği bitmap'ler bizim sorumluluğumuzda
        if bitmap:
            gdi32.DeleteObject(bitmap)
    return int(info.xHotspot), int(info.yHotspot)


def compose_shape(on_black, on_white):
    """İki zemindeki çizimden RGBA şekil çıkarır (numpy). Ters renkli pikseller siyah + beyaz kenar olur."""
    import numpy as np

    # BGRA → RGB; int32: aşağıdaki "× 255" int16'ya sığmaz (255 × 255 = 65025) ve beyazı siyaha çevirir
    black = on_black[..., 2::-1].astype(np.int32)
    white = on_white[..., 2::-1].astype(np.int32)
    diff = (white - black).max(axis=2)
    alpha = np.clip(255 - diff, 0, 255)
    rgb = np.where(alpha[..., None] > 0,
                   np.clip(black * 255 // np.maximum(alpha, 1)[..., None], 0, 255), 0)
    inverted = (black - white).max(axis=2) > 64  # siyahta açık, beyazda koyu: XOR (ters renk) pikseli
    if inverted.any():
        rgb[inverted] = 0
        alpha[inverted] = 255
        grown = inverted.copy()  # 1 px beyaz kenar: koyu zeminde de görünsün
        grown[1:, :] |= inverted[:-1, :]
        grown[:-1, :] |= inverted[1:, :]
        grown[:, 1:] |= inverted[:, :-1]
        grown[:, :-1] |= inverted[:, 1:]
        edge = grown & ~inverted & (alpha == 0)
        rgb[edge] = 255
        alpha[edge] = 255
    return np.dstack([rgb, alpha]).astype(np.uint8)


def render_cursor(handle: int, size: int = RENDER_SIZE) -> CursorShape | None:
    """İmleç şeklini RGBA olarak çıkarır; boşsa None."""
    import numpy as np

    rgba = compose_shape(_draw_on(0x00, handle, size), _draw_on(0xFF, handle, size))
    ys, xs = np.nonzero(rgba[..., 3])
    if len(xs) == 0:
        return None
    width, height = int(xs.max()) + 1, int(ys.max()) + 1  # sol üst köşe sabit: sıcak nokta kaymaz
    hot_x, hot_y = _hotspot(handle)
    cropped = np.ascontiguousarray(rgba[:height, :width])
    return CursorShape(cropped.tobytes(), width, height, min(hot_x, width - 1), min(hot_y, height - 1))


# ---------------------------------------------------------------- mesajlar
def shape_message(shape_id: int, shape: CursorShape) -> dict:
    from PIL import Image

    image = Image.frombytes("RGBA", (shape.width, shape.height), shape.rgba)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return {"type": "cursor_shape", "id": shape_id, "hx": shape.hot_x, "hy": shape.hot_y,
            "png": base64.b64encode(buffer.getvalue()).decode("ascii")}


def decode_shape(message: dict):
    """cursor_shape mesajı → (PIL RGBA görüntü, hx, hy) ya da geçersizse None."""
    from PIL import Image, UnidentifiedImageError

    png, hot_x, hot_y = message.get("png"), message.get("hx"), message.get("hy")
    if not (isinstance(png, str) and isinstance(hot_x, int) and isinstance(hot_y, int)):
        return None
    if len(png) > MAX_PNG_BYTES * 4 // 3 + 4:
        return None
    try:
        image = Image.open(io.BytesIO(base64.b64decode(png, validate=True)))
        if image.width > MAX_SHAPE_SIDE or image.height > MAX_SHAPE_SIDE:
            return None
        image = image.convert("RGBA")
    except (binascii.Error, ValueError, UnidentifiedImageError, OSError):
        return None
    return image, max(0, min(hot_x, image.width - 1)), max(0, min(hot_y, image.height - 1))


def valid_position(message: dict) -> bool:
    x, y, shape_id = message.get("x"), message.get("y"), message.get("id")
    return (isinstance(x, (int, float)) and isinstance(y, (int, float)) and isinstance(shape_id, int)
            and 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0 and isinstance(message.get("visible"), bool))


# ---------------------------------------------------------------- paylaşan taraf
class CursorTracker:
    """Her çağrıda imleci okur; gönderilmesi gereken mesajları döner (şekil bir kez, konum değişince)."""

    def __init__(self, monitor, read: Callable[[], CursorInfo] = read_cursor,
                 render: Callable[[int], CursorShape | None] = render_cursor) -> None:
        self.monitor = monitor
        self._read = read
        self._render = render
        self.reset()

    def reset(self) -> None:
        """Yeni izleyici penceresi açıldı: şekiller ve konum yeniden gönderilsin."""
        self._sent: set[int] = set()
        self._empty: set[int] = set()  # çizilemeyen / boş şekiller (her seferinde denenmesin)
        self._last: tuple | None = None

    def poll(self) -> list[dict]:
        info = self._read()
        messages: list[dict] = []
        handle = info.handle
        if info.visible and handle not in self._sent and handle not in self._empty:
            shape = self._render(handle)
            if shape is None:
                self._empty.add(handle)
            else:
                messages.append(shape_message(handle, shape))
                self._sent.add(handle)
        m = self.monitor
        inside = m.left <= info.x < m.left + m.width and m.top <= info.y < m.top + m.height
        visible = info.visible and inside and handle in self._sent
        x = round((info.x - m.left) / max(m.width - 1, 1), POSITION_DECIMALS) if inside else 0.0
        y = round((info.y - m.top) / max(m.height - 1, 1), POSITION_DECIMALS) if inside else 0.0
        state = (visible, handle, x, y) if visible else (False,)
        if state != self._last:
            self._last = state
            messages.append({"type": "cursor", "id": handle, "x": x, "y": y, "visible": visible})
        return messages


def default_tracker(monitor) -> CursorTracker | None:
    return CursorTracker(monitor) if sys.platform == "win32" else None
