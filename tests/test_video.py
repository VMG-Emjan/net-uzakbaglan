"""Görüntü hattı testleri: çerçeve, akış denetimi, gerçek H.264 kodlama/çözme ve uçtan uca fps."""
from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import video  # noqa: E402
from host import HostCallbacks, HostSession  # noqa: E402
from test_end_to_end import FakeInjector, server_url, wait_for  # noqa: E402,F401
from video import (  # noqa: E402
    EncoderSpec,
    H264Encoder,
    Monitor,
    RateController,
    SendWindow,
    VideoReceiver,
    encode_size,
    pack_frame,
    unpack_frame,
)
from viewer import ViewerCallbacks, ViewerClient  # noqa: E402

X264_ONLY = tuple(s for s in video.ENCODERS if s.codec == "libx264")
W, H = 1920, 1080
MIN_ACCEPTABLE_FPS = 27  # hedef 30; ölçüm penceresindeki zamanlama sapmasına pay


def desktop_like(width: int = W, height: int = H) -> np.ndarray:
    """Masaüstüne benzer içerik: renkli geçişler, metin benzeri ince çizgiler (BGRA)."""
    img = np.zeros((height, width, 4), np.uint8)
    img[..., 0] = np.linspace(40, 220, width, dtype=np.uint8)[None, :]
    img[..., 1] = np.linspace(30, 200, height, dtype=np.uint8)[:, None]
    img[..., 2] = 180
    img[::18, :, :3] = 20          # satır çizgileri
    img[:, ::7, 1] //= 2           # dikey doku
    img[..., 3] = 255
    return img


class ScrollingSource:
    """Her karede tüm ekran 12 piksel kayar (sayfa kaydırma: en zor durumlardan biri)."""

    def __init__(self, specs=video.ENCODERS) -> None:
        self.monitor = Monitor(0, 0, W, H)
        self._base = desktop_like()
        self._encoder = H264Encoder(W, H, RateController().bitrate, specs=specs)
        self.label = f"{self._encoder.spec.label} · Deneme"
        self.i = 0

    def next_packet(self, force_keyframe: bool):
        self.i += 1
        frame = np.ascontiguousarray(np.roll(self._base, -12 * self.i, axis=0))
        return self._encoder.encode(frame, force_keyframe)

    def set_bitrate(self, bitrate: int) -> None:
        self._encoder.set_bitrate(bitrate)

    def close(self) -> None:
        self._encoder.close()


# ---------------------------------------------------------------- birim testleri
def test_frame_header_roundtrip():
    data = pack_frame(70000, True, b"\x00\x00\x01abc")
    assert unpack_frame(data) == (70000, True, b"\x00\x00\x01abc")
    assert unpack_frame(pack_frame(5, False, b"x"))[1] is False
    assert unpack_frame(b"FRAME-1") is None   # eski / bozuk veri
    assert unpack_frame(b"V\x00") is None     # kısa başlık


def test_encode_size_limits_width_and_keeps_even():
    assert encode_size(1920, 1080) == (1920, 1080)
    assert encode_size(3840, 2160) == (1920, 1080)
    assert encode_size(1366, 768) == (1366, 768)
    assert encode_size(2561, 1441) == (1920, 1080)


def test_send_window_blocks_when_full_and_resumes_on_ack():
    window = SendWindow(max_in_flight=2)
    window.sent(1)
    window.sent(2)
    assert window.wait_for_slot(timeout=0.05) is False
    window.acked(1)
    assert window.wait_for_slot(timeout=0.05) is True
    window.acked(99)  # gönderilmemiş sıra yok sayılır
    assert window.in_flight == 1
    window.close()
    assert window.wait_for_slot(timeout=0.05) is False


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_rate_controller_steps_down_when_congested_and_up_when_calm():
    clock = FakeClock()
    rate = RateController(clock)
    start = rate.bitrate
    clock.t = 2.0
    assert rate.update(total_blocked_s=1.0) == start // 2          # %50 bekleme → düş
    blocked = 1.0
    for _ in range(RateController.UP_AFTER_CALM_INTERVALS - 1):
        clock.t += 2.0
        assert rate.update(blocked) is None                        # sakin ama henüz yeterli değil
    clock.t += 2.0
    assert rate.update(blocked) == start                           # uzun süre sakin → çık
    clock.t += 1.0
    assert rate.update(blocked) is None                            # aralık dolmadan karar yok


def test_rate_controller_stays_within_tiers():
    clock = FakeClock()
    rate = RateController(clock)
    blocked = 0.0
    for _ in range(10):
        clock.t += 2.0
        blocked += 2.0
        rate.update(blocked)
    assert rate.bitrate == RateController.TIERS[-1]


# ---------------------------------------------------------------- gerçek H.264
def test_encoder_falls_back_when_first_choice_is_missing(monkeypatch):
    monkeypatch.setattr(video, "_working_spec", {})
    bogus = EncoderSpec("h264_yok", "nv12", "Yok")
    encoder = H264Encoder(640, 360, 1_000_000, specs=(bogus, *X264_ONLY))
    assert encoder.spec.codec == "libx264"


def test_h264_roundtrip_keyframes_and_scaling():
    encoder = H264Encoder(W, H, 4_000_000, specs=X264_ONLY)
    requests: list[int] = []
    receiver = VideoReceiver(lambda: requests.append(1))
    receiver.set_target_size((1280, 720))
    base = desktop_like()
    keys, images = [], 0
    for i in range(20):
        packet = encoder.encode(np.ascontiguousarray(np.roll(base, -8 * i, axis=0)),
                                force_keyframe=i in (0, 10))
        assert packet is not None, f"{i}. kare gecikmeli geldi (gecikmesiz olmalı)"
        payload, key = packet
        keys.append(key)
        seq, image = receiver.feed(pack_frame(i + 1, key, payload))
        assert seq == i + 1
        assert image is not None and image.size == (1280, 720)
        images += 1
    assert keys[0] and keys[10] and keys.count(True) == 2
    assert images == 20 and requests == []


def test_receiver_waits_for_keyframe_and_recovers_from_garbage():
    encoder = H264Encoder(640, 360, 1_000_000, specs=X264_ONLY)
    base = desktop_like(640, 360)
    frames = [encoder.encode(np.ascontiguousarray(np.roll(base, i, axis=1)), i == 0) for i in range(3)]
    requests: list[int] = []
    receiver = VideoReceiver(lambda: requests.append(1))
    assert receiver.feed(pack_frame(1, False, frames[1][0])) == (1, None)  # tam kare olmadan başlamaz
    assert receiver.feed(pack_frame(2, True, frames[0][0]))[1] is not None
    receiver.feed(pack_frame(3, False, b"\x00\x00\x00\x01\x65" + b"\xff" * 50))  # bozuk veri
    seq, _ = receiver.feed(pack_frame(4, True, frames[0][0]))  # tam kare gelince toparlanır
    assert seq == 4
    assert receiver.feed(pack_frame(5, False, frames[1][0]))[1] is not None


def test_bitrate_change_produces_decodable_keyframe():
    encoder = H264Encoder(640, 360, 2_000_000, specs=X264_ONLY)
    receiver = VideoReceiver(lambda: None)
    base = desktop_like(640, 360)
    assert receiver.feed(pack_frame(1, True, encoder.encode(base, True)[0]))[1] is not None
    encoder.set_bitrate(1_000_000)
    payload, key = encoder.encode(base, True)
    assert key
    assert receiver.feed(pack_frame(2, key, payload))[1] is not None


# ---------------------------------------------------------------- uçtan uca fps
def measure_fps(url: str, source_factory, seconds: float = 3.0):
    state: dict = {"id": "", "session": None}
    callbacks = HostCallbacks(
        on_status=lambda _s: None,
        on_registered=lambda i: state.__setitem__("id", i),
        on_password=lambda _p: None,
        on_session=lambda a: state.__setitem__("session", a),
        ask_consent=lambda reply: reply(True),
    )
    host = HostSession(url, callbacks, capture_factory=source_factory, injector_factory=FakeInjector)
    host.start()
    assert wait_for(lambda: state["id"])

    decoded: list[float] = []
    received = {"bytes": 0}
    receiver = VideoReceiver(lambda: client.request_keyframe())
    receiver.set_target_size((1280, 720))

    def on_frame(data: bytes) -> None:
        received["bytes"] += len(data)
        seq, image = receiver.feed(data)
        if seq is not None:
            client.ack(seq)
        if image is not None:
            decoded.append(time.monotonic())

    cbs = ViewerCallbacks(lambda _s: None, lambda _w, _h: None, on_frame, lambda _e: None, lambda: None)
    client = ViewerClient(url, state["id"], host.password, cbs)
    client.start()
    try:
        assert wait_for(lambda: len(decoded) >= 10, timeout=15), "görüntü gelmedi"
        start, bytes_at_start = time.monotonic(), received["bytes"]
        time.sleep(seconds)
        fps = len([t for t in decoded if t >= start]) / seconds
        mbit = (received["bytes"] - bytes_at_start) * 8 / seconds / 1e6
        return fps, mbit, client.remote_info.get("encoder", "")
    finally:
        client.close()
        host.stop()


@pytest.mark.parametrize("specs", [video.ENCODERS, X264_ONLY], ids=["en-iyi-kodlayici", "yazilim-x264"])
def test_end_to_end_1080p_scrolling_reaches_30_fps(server_url, specs, capsys):
    fps, mbit, label = measure_fps(server_url, lambda: ScrollingSource(specs))
    with capsys.disabled():
        print(f"\n  1080p kaydırma [{label}]: {fps:.1f} fps, {mbit:.1f} Mbit/s")
    assert fps >= MIN_ACCEPTABLE_FPS, f"{fps:.1f} fps (en az {MIN_ACCEPTABLE_FPS} bekleniyordu)"
    assert mbit < 10, f"bant genişliği çok yüksek: {mbit:.1f} Mbit/s"


class StaticSource:
    """Durağan ekran: yalnızca tam kare istenince kare verir (gerçek H.264 ile)."""

    def __init__(self) -> None:
        self._encoder = H264Encoder(640, 360, 1_000_000, specs=X264_ONLY)
        self._frame = desktop_like(640, 360)

    def next_packet(self, force_keyframe: bool):
        return self._encoder.encode(self._frame, True) if force_keyframe else None


def test_diagnose_static_screen_measures_forced_frames():
    import diagnose

    costs, sizes, decoded = diagnose._sample(StaticSource(), 0.5, force_all=False)
    assert len(costs) == 1  # durağan ekranda yalnızca ilk kare
    costs, sizes, decoded = diagnose._sample(StaticSource(), 0.5, force_all=True)
    assert len(costs) >= 3  # her istekte kare gelir (sayı makinenin o anki yüküne bağlı: süreye bağlama)
    assert decoded == len(costs)
