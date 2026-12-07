"""Uzak imleç testleri: şekil çıkarma, mesaj doğrulama, izleyici ve uçtan uca gönderim."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cursor  # noqa: E402
from cursor import CursorInfo, CursorShape, CursorTracker, compose_shape, decode_shape, shape_message  # noqa: E402
from test_end_to_end import FakeCapture, FakeInjector, server_url, wait_for  # noqa: E402,F401
from video import Monitor  # noqa: E402

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows imleç API'si gerekir")
MON = Monitor(0, 0, 1920, 1080)


def bgra(rgb, size=4):
    """Tek renkli size×size BGRA dizi."""
    arr = np.zeros((size, size, 4), np.uint8)
    arr[..., 0], arr[..., 1], arr[..., 2], arr[..., 3] = rgb[2], rgb[1], rgb[0], 255
    return arr


# ---------------------------------------------------------------- şekil çıkarma
def test_compose_opaque_transparent_and_semitransparent():
    on_black, on_white = bgra((0, 0, 0)), bgra((255, 255, 255))
    on_black[0, 0, :3] = on_white[0, 0, :3] = 255        # opak beyaz (int16 taşmasında siyah çıkıyordu)
    on_black[0, 1, :3] = on_white[0, 1, :3] = 0          # opak siyah
    on_black[0, 2, :3], on_white[0, 2, :3] = 0, 128      # yarı saydam siyah
    rgba = compose_shape(on_black, on_white)
    assert tuple(rgba[0, 0]) == (255, 255, 255, 255)
    assert tuple(rgba[0, 1]) == (0, 0, 0, 255)
    assert rgba[0, 2, 3] == 127 and tuple(rgba[0, 2, :3]) == (0, 0, 0)
    assert rgba[3, 3, 3] == 0                             # zemin saydam


def test_compose_inverted_pixels_become_black_with_white_edge():
    on_black, on_white = bgra((0, 0, 0), 5), bgra((255, 255, 255), 5)
    on_black[2, 2, :3], on_white[2, 2, :3] = 255, 0      # ters renk (XOR) pikseli
    rgba = compose_shape(on_black, on_white)
    assert tuple(rgba[2, 2]) == (0, 0, 0, 255)
    for y, x in ((1, 2), (3, 2), (2, 1), (2, 3)):
        assert tuple(rgba[y, x]) == (255, 255, 255, 255)  # beyaz kenar: koyu zeminde de görünür
    assert rgba[0, 0, 3] == 0


@windows_only
def test_system_arrow_has_white_body_black_outline_and_top_left_hotspot():
    shape = cursor.render_cursor(cursor.system_cursor(cursor.IDC_ARROW))
    assert shape is not None and (shape.hot_x, shape.hot_y) == (0, 0)
    rgba = np.frombuffer(shape.rgba, np.uint8).reshape(shape.height, shape.width, 4)
    opaque = rgba[rgba[..., 3] >= 200][:, :3]  # Windows 11 okunun siyah kenarı kenar yumuşatmalı (alfa ~231)
    assert (opaque.min(axis=1) > 200).sum() > 20, "okun içi beyaz olmalı"
    assert (opaque.max(axis=1) < 60).sum() > 10, "okun kenarı siyah olmalı"


@windows_only
@pytest.mark.parametrize("idc", [cursor.IDC_IBEAM, cursor.IDC_HAND])
def test_other_system_cursors_render_with_hotspot_inside(idc):
    shape = cursor.render_cursor(cursor.system_cursor(idc))
    assert shape is not None
    assert 0 <= shape.hot_x < shape.width and 0 <= shape.hot_y < shape.height
    assert shape.width <= cursor.MAX_SHAPE_SIDE and shape.height <= cursor.MAX_SHAPE_SIDE


# ---------------------------------------------------------------- mesajlar
def small_shape() -> CursorShape:
    rgba = np.zeros((6, 4, 4), np.uint8)
    rgba[..., 3] = 255
    return CursorShape(rgba.tobytes(), 4, 6, 1, 2)


def test_shape_message_roundtrip():
    message = shape_message(77, small_shape())
    assert message["type"] == "cursor_shape" and message["id"] == 77
    image, hot_x, hot_y = decode_shape(message)
    assert image.size == (4, 6) and image.mode == "RGBA" and (hot_x, hot_y) == (1, 2)


@pytest.mark.parametrize("bad", [
    {"png": "bu-base64-değil!", "hx": 0, "hy": 0},
    {"png": "aGVsbG8=", "hx": 0, "hy": 0},          # base64 ama PNG değil
    {"png": shape_message(1, small_shape())["png"], "hx": "0", "hy": 0},
    {"hx": 0, "hy": 0},
])
def test_decode_shape_rejects_bad_messages(bad):
    assert decode_shape(bad) is None


def test_decode_shape_rejects_oversized_image():
    side = cursor.MAX_SHAPE_SIDE + 1
    big = CursorShape(bytes(side * side * 4), side, side, 0, 0)
    assert decode_shape(shape_message(1, big)) is None


def test_valid_position():
    assert cursor.valid_position({"id": 1, "x": 0.5, "y": 1.0, "visible": True})
    assert not cursor.valid_position({"id": 1, "x": 1.5, "y": 0.5, "visible": True})
    assert not cursor.valid_position({"id": "1", "x": 0.5, "y": 0.5, "visible": True})
    assert not cursor.valid_position({"id": 1, "x": 0.5, "y": 0.5})


# ---------------------------------------------------------------- izleyici (paylaşan taraf)
class FakeMouse:
    def __init__(self) -> None:
        self.info = CursorInfo(True, 11, 960, 540)
        self.rendered: list[int] = []

    def read(self) -> CursorInfo:
        return self.info

    def render(self, handle: int):
        self.rendered.append(handle)
        return None if handle == 99 else small_shape()


def test_tracker_sends_shape_once_and_position_only_on_change():
    mouse = FakeMouse()
    tracker = CursorTracker(MON, mouse.read, mouse.render)
    first = tracker.poll()
    assert [m["type"] for m in first] == ["cursor_shape", "cursor"]
    assert first[1]["visible"] and first[1]["x"] == pytest.approx(960 / 1919, abs=1e-4)
    assert tracker.poll() == []                         # değişiklik yok → mesaj yok
    mouse.info = CursorInfo(True, 11, 961, 540)
    assert [m["type"] for m in tracker.poll()] == ["cursor"]
    assert mouse.rendered == [11]                       # şekil yalnızca bir kez çıkarıldı


def test_tracker_hides_cursor_off_monitor_or_when_hidden():
    mouse = FakeMouse()
    tracker = CursorTracker(MON, mouse.read, mouse.render)
    tracker.poll()
    mouse.info = CursorInfo(True, 11, 2500, 300)        # ikinci ekranda
    assert tracker.poll()[-1]["visible"] is False
    mouse.info = CursorInfo(False, 0, 100, 100)          # imleç gizli (ör. video oynatıcı)
    assert tracker.poll() == []                          # zaten gizli: tekrar yollanmaz


def test_tracker_does_not_retry_empty_shapes_and_reset_resends():
    mouse = FakeMouse()
    mouse.info = CursorInfo(True, 99, 10, 10)            # çizilemeyen şekil
    tracker = CursorTracker(MON, mouse.read, mouse.render)
    tracker.poll()
    tracker.poll()
    assert mouse.rendered == [99]
    mouse.info = CursorInfo(True, 11, 10, 10)
    tracker.poll()
    tracker.reset()
    assert [m["type"] for m in tracker.poll()] == ["cursor_shape", "cursor"]


# ---------------------------------------------------------------- uçtan uca
def test_cursor_reaches_viewer_and_is_resent_on_keyframe_request(server_url):
    from host import HostCallbacks, HostSession
    from viewer import ViewerCallbacks, ViewerClient

    mouse = FakeMouse()
    state: dict = {"id": ""}
    callbacks = HostCallbacks(lambda _s: None, lambda i: state.__setitem__("id", i), lambda _p: None,
                              lambda _a: None, lambda reply: reply(True))
    host = HostSession(server_url, callbacks, capture_factory=FakeCapture, injector_factory=FakeInjector,
                       cursor_factory=lambda monitor: CursorTracker(monitor, mouse.read, mouse.render))
    host.start()
    assert wait_for(lambda: state["id"])
    received: list[dict] = []

    def on_frame(data: bytes) -> None:
        from video import unpack_frame
        client.ack(unpack_frame(data)[0])

    cbs = ViewerCallbacks(lambda _s: None, lambda _w, _h: None, on_frame, lambda _e: None, lambda: None,
                          on_cursor=received.append)
    client = ViewerClient(server_url, state["id"], host.password, cbs)
    client.start()
    try:
        assert wait_for(lambda: len(received) >= 2)
        assert [m["type"] for m in received[:2]] == ["cursor_shape", "cursor"]
        assert decode_shape(received[0]) is not None
        before = len(received)
        client.request_keyframe()                         # yeni pencere: şekil yeniden gelmeli
        assert wait_for(lambda: any(m["type"] == "cursor_shape" for m in received[before:]))
    finally:
        client.close()
        host.stop()
