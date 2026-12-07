"""Görüntü hattı: ekran yakalama (DXGI), H.264 kodlama / çözme, kare çerçevesi.

Paylaşan taraf:  DXGI yakalama → (ölçekleme + renk dönüşümü) → H.264 kodlayıcı
                 (NVIDIA → Intel → AMD → yazılım; çalışan ilki seçilir)
Bağlanan taraf:  H.264 çözücü → pencere boyutuna ölçekleme → ekran

Her kare kanalda tek bir ikili mesajdır:  b"V" | bayraklar (1 bayt) | sıra no (4 bayt) | H.264
Kanallar (websocket / WebRTC veri kanalı) güvenilir ve sıralı olduğu için kare kaybolmaz;
H.264 akışı yalnızca oturum başında ve istenince tam kare (IDR) içerir.
"""
from __future__ import annotations

import fractions
import logging
import struct
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

log = logging.getLogger("video")

TARGET_FPS = 30
MAX_ENCODE_WIDTH = 1920
GOP_FRAMES = 3000  # güvenilir kanal: periyodik tam kareye gerek yok, istenince gönderilir

FRAME_HEADER = struct.Struct(">cBI")
FRAME_MAGIC = b"V"
FLAG_KEYFRAME = 0x01


# ---------------------------------------------------------------- kare çerçevesi
def pack_frame(seq: int, keyframe: bool, payload: bytes) -> bytes:
    return FRAME_HEADER.pack(FRAME_MAGIC, FLAG_KEYFRAME if keyframe else 0, seq & 0xFFFFFFFF) + payload


def unpack_frame(data: bytes) -> tuple[int, bool, bytes] | None:
    if len(data) < FRAME_HEADER.size:
        return None
    magic, flags, seq = FRAME_HEADER.unpack_from(data)
    if magic != FRAME_MAGIC:
        return None
    return seq, bool(flags & FLAG_KEYFRAME), data[FRAME_HEADER.size:]


def encode_size(width: int, height: int, max_width: int = MAX_ENCODE_WIDTH) -> tuple[int, int]:
    """Kodlanacak boyut: en fazla max_width genişlik, oran korunur, ikisi de çift sayı."""
    if width > max_width:
        height = round(height * max_width / width)
        width = max_width
    return max(2, width - width % 2), max(2, height - height % 2)


# ---------------------------------------------------------------- ekran yakalama
@dataclass(frozen=True)
class Monitor:
    left: int
    top: int
    width: int
    height: int


def primary_monitor() -> Monitor:
    """Windows'ta birincil ekran her zaman (0, 0) noktasındadır."""
    import mss

    with mss.MSS() as sct:
        monitors = sct.monitors[1:]
    primary = next((m for m in monitors if m["left"] == 0 and m["top"] == 0), monitors[0])
    return Monitor(primary["left"], primary["top"], primary["width"], primary["height"])


class DxgiScreen:
    """DXGI Desktop Duplication: ekran kartından yakalama, yalnızca değişince kare verir."""

    name = "DXGI"
    MAX_DEVICES = 4

    def __init__(self) -> None:
        import dxcam

        last_error: Exception | None = None
        self._camera = None
        for device_idx in range(self.MAX_DEVICES):  # birincil ekran hangi ekran kartındaysa
            try:
                self._camera = dxcam.create(device_idx=device_idx, output_color="BGRA",
                                            processor_backend="numpy")
                break
            except (IndexError, RuntimeError) as exc:
                last_error = exc
        if self._camera is None:
            raise RuntimeError(f"DXGI birincil ekranı bulamadı: {last_error}")
        self.width, self.height = self._camera.width, self._camera.height

    def grab(self, force: bool):
        """Yeni kare (numpy BGRA) ya da ekran değişmediyse None. force=True son kareyi verir."""
        return self._camera.grab(new_frame_only=not force)

    def close(self) -> None:
        self._camera.release()


class MssScreen:
    """Yedek yöntem (GDI). DXGI çalışmazsa (ör. uzak masaüstü oturumu) kullanılır."""

    name = "GDI"

    def __init__(self, monitor: Monitor) -> None:
        import mss

        self._sct = mss.MSS()
        self._region = {"left": monitor.left, "top": monitor.top,
                        "width": monitor.width, "height": monitor.height}
        self.width, self.height = monitor.width, monitor.height
        self._last = None

    def grab(self, force: bool):
        import numpy as np

        shot = self._sct.grab(self._region)
        frame = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
        if not force and self._last is not None and np.array_equal(frame, self._last):
            return None
        self._last = frame
        return frame

    def close(self) -> None:
        self._sct.close()


def open_screen(monitor: Monitor):
    try:
        screen = DxgiScreen()
        if (screen.width, screen.height) == (monitor.width, monitor.height):
            return screen
        log.warning("DXGI boyutu (%sx%s) birincil ekranla uyuşmuyor, GDI kullanılacak",
                    screen.width, screen.height)
        screen.close()
    except Exception as exc:  # DXGI her ortamda yok (uzak masaüstü, eski sürücü)
        log.warning("DXGI yakalama açılamadı, GDI kullanılacak: %s", exc)
    return MssScreen(monitor)


# ---------------------------------------------------------------- kodlayıcı
@dataclass(frozen=True)
class EncoderSpec:
    codec: str
    pix_fmt: str
    label: str
    options: dict = field(default_factory=dict)


# Hepsi: B-kare yok, gecikmesiz çıktı, istenince IDR. (h264_mf 12 kare geciktirdiği için yok.)
ENCODERS: tuple[EncoderSpec, ...] = (
    EncoderSpec("h264_nvenc", "nv12", "NVIDIA",
                {"preset": "p1", "tune": "ull", "zerolatency": "1", "delay": "0",
                 "forced-idr": "1", "rc": "cbr"}),
    EncoderSpec("h264_qsv", "nv12", "Intel",
                {"preset": "veryfast", "async_depth": "1", "forced_idr": "1", "look_ahead": "0"}),
    EncoderSpec("h264_amf", "nv12", "AMD", {"usage": "ultralowlatency"}),
    EncoderSpec("libx264", "yuv420p", "Yazılım",
                {"preset": "ultrafast", "tune": "zerolatency", "forced-idr": "1"}),
)
# Aday listesi başına, bu süreçte çalıştığı görülen ilk (en iyi) kodlayıcı; her oturumda yeniden
# denememek için. Listeye göre ayrı tutulur: kısıtlı bir listeyle yapılan seçim diğerini etkilemez.
_working_spec: dict[tuple[str, ...], EncoderSpec] = {}


def _open_context(spec: EncoderSpec, width: int, height: int, bitrate: int, fps: int):
    import av

    ctx = av.CodecContext.create(spec.codec, "w")
    ctx.width, ctx.height, ctx.pix_fmt = width, height, spec.pix_fmt
    ctx.time_base = fractions.Fraction(1, fps)
    ctx.framerate = fps
    ctx.options = {**spec.options, "b": str(bitrate), "maxrate": str(bitrate),
                   "bufsize": str(bitrate // 2), "g": str(GOP_FRAMES), "bf": "0"}
    ctx.open()
    return ctx


def _probe(spec: EncoderSpec, width: int, height: int, bitrate: int, fps: int) -> bool:
    """Açılıyor ve ilk karede hemen tam kare veriyor mu? (Sürücü var ama kart yoksa burada düşer.)"""
    import av
    import numpy as np
    from av.video.frame import PictureType

    try:
        ctx = _open_context(spec, width, height, bitrate, fps)
        frame = av.VideoFrame.from_ndarray(np.zeros((height, width, 4), np.uint8), format="bgra")
        frame = frame.reformat(format=spec.pix_fmt)
        frame.pts, frame.pict_type = 0, PictureType.I
        return any(packet.is_keyframe for packet in ctx.encode(frame))
    except Exception as exc:
        log.info("Kodlayıcı kullanılamıyor: %s (%s)", spec.codec, exc)
        return False


class H264Encoder:
    def __init__(self, width: int, height: int, bitrate: int, fps: int = TARGET_FPS,
                 specs: tuple[EncoderSpec, ...] = ENCODERS) -> None:
        self.width, self.height, self.bitrate, self.fps = width, height, bitrate, fps
        self.spec = self._choose(specs)
        self._ctx = _open_context(self.spec, width, height, bitrate, fps)
        self._pts = 0
        log.info("Kodlayıcı: %s (%s) %sx%s %s bit/s", self.spec.label, self.spec.codec,
                 width, height, bitrate)

    def _choose(self, specs: tuple[EncoderSpec, ...]) -> EncoderSpec:
        cache_key = tuple(s.codec for s in specs)
        known = _working_spec.get(cache_key)
        ordered = ([known] if known else []) + [s for s in specs if s is not known]
        for spec in ordered:
            if _probe(spec, self.width, self.height, self.bitrate, self.fps):
                _working_spec[cache_key] = spec
                return spec
        raise RuntimeError("Hiçbir H.264 kodlayıcı açılamadı.")

    def encode(self, bgra, force_keyframe: bool) -> tuple[bytes, bool] | None:
        """numpy BGRA kare → (H.264 baytları, tam kare mi). Ölçekleme + renk dönüşümü tek adımda."""
        import av
        from av.video.frame import PictureType

        try:  # kopyasız sarma (~0 ms); salt okunur dizilerde kopyalı yola düşer (~7 ms)
            frame = av.VideoFrame.from_numpy_buffer(bgra, format="bgra")
        except (ValueError, TypeError, BufferError):
            frame = av.VideoFrame.from_ndarray(bgra, format="bgra")
        frame = frame.reformat(width=self.width, height=self.height, format=self.spec.pix_fmt)
        frame.pts = self._pts
        self._pts += 1
        if force_keyframe:
            frame.pict_type = PictureType.I
        packets = self._ctx.encode(frame)
        if not packets:
            return None
        return b"".join(bytes(p) for p in packets), any(p.is_keyframe for p in packets)

    def set_bitrate(self, bitrate: int) -> None:
        """Bit hızını değiştirir (kodlayıcı yeniden açılır; sonraki kare tam kare olmalı)."""
        if bitrate == self.bitrate:
            return
        self._ctx = _open_context(self.spec, self.width, self.height, bitrate, self.fps)
        self.bitrate = bitrate
        log.info("Bit hızı: %s", bitrate)

    def close(self) -> None:
        self._ctx = None


class ScreenVideoSource:
    """Birincil ekranı yakalar ve H.264 olarak kodlar. Yakalayan thread'de oluşturulmalı."""

    def __init__(self, bitrate: int) -> None:
        self.monitor = primary_monitor()
        self._screen = open_screen(self.monitor)
        width, height = encode_size(self._screen.width, self._screen.height)
        try:
            self._encoder = H264Encoder(width, height, bitrate)
        except Exception:
            self._screen.close()
            raise
        self.label = f"{self._encoder.spec.label} · {self._screen.name} · {width}x{height}"

    def next_packet(self, force_keyframe: bool) -> tuple[bytes, bool] | None:
        frame = self._screen.grab(force=force_keyframe)
        if frame is None:
            return None
        return self._encoder.encode(frame, force_keyframe)

    def set_bitrate(self, bitrate: int) -> None:
        self._encoder.set_bitrate(bitrate)

    def close(self) -> None:
        self._encoder.close()
        self._screen.close()


# ---------------------------------------------------------------- akış denetimi
class SendWindow:
    """Aynı anda yolda olabilecek kare sayısını sınırlar ve beklenen süreyi ölçer."""

    def __init__(self, max_in_flight: int) -> None:
        self.max_in_flight = max_in_flight
        self._cond = threading.Condition()
        self._sent = 0
        self._acked = 0
        self._closed = False
        self.blocked_s = 0.0  # pencere dolu olduğu için beklenen toplam süre

    @property
    def in_flight(self) -> int:
        return self._sent - self._acked

    def sent(self, seq: int) -> None:
        with self._cond:
            self._sent = max(self._sent, seq)

    def acked(self, seq: int) -> None:
        with self._cond:
            if self._acked < seq <= self._sent:
                self._acked = seq
                self._cond.notify_all()

    def wait_for_slot(self, timeout: float) -> bool:
        """Yer açılana kadar bekler. Yer varsa True; süre dolduysa ya da kapandıysa False."""
        start = time.monotonic()
        with self._cond:
            ok = self._cond.wait_for(lambda: self._closed or self.in_flight < self.max_in_flight,
                                     timeout)
        self.blocked_s += time.monotonic() - start
        return ok and not self._closed

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()


class RateController:
    """Ağın yetişip yetişmediğine göre bit hızı kademesi seçer.

    Her ölçüm aralığında, gönderenin "pencere dolu" diye beklediği sürenin oranına bakar:
    çok bekliyorsa kademe düşer; uzun süre hiç beklemiyorsa kademe çıkar.
    """

    TIERS = (8_000_000, 4_000_000, 2_000_000, 1_000_000)
    START_TIER = 1
    INTERVAL_S = 2.0
    DOWN_RATIO = 0.25
    UP_RATIO = 0.02
    UP_AFTER_CALM_INTERVALS = 3

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self.tier = self.START_TIER
        self._interval_start = clock()
        self._blocked_at_start = 0.0
        self._calm = 0

    @property
    def bitrate(self) -> int:
        return self.TIERS[self.tier]

    def update(self, total_blocked_s: float) -> int | None:
        """Yeni bit hızı (değiştiyse) ya da None."""
        now = self._clock()
        elapsed = now - self._interval_start
        if elapsed < self.INTERVAL_S:
            return None
        ratio = (total_blocked_s - self._blocked_at_start) / elapsed
        self._interval_start, self._blocked_at_start = now, total_blocked_s
        old = self.tier
        if ratio > self.DOWN_RATIO:
            self.tier = min(self.tier + 1, len(self.TIERS) - 1)
            self._calm = 0
        elif ratio < self.UP_RATIO:
            self._calm += 1
            if self._calm >= self.UP_AFTER_CALM_INTERVALS:
                self.tier = max(self.tier - 1, 0)
                self._calm = 0
        else:
            self._calm = 0
        return self.bitrate if self.tier != old else None


# ---------------------------------------------------------------- çözücü (bağlanan taraf)
class VideoReceiver:
    """Kareleri sırayla çözer; en son görüntüyü istenen boyutta PIL görüntüsü olarak verir."""

    def __init__(self, request_keyframe: Callable[[], None]) -> None:
        self._request_keyframe = request_keyframe
        self._decoder = self._new_decoder()
        self._waiting_key = True
        self._target: tuple[int, int] | None = None
        self.bytes_received = 0

    @staticmethod
    def _new_decoder():
        import av
        from av.codec.context import Flags

        decoder = av.CodecContext.create("h264", "r")
        decoder.flags |= Flags.low_delay
        return decoder

    def set_target_size(self, size: tuple[int, int] | None) -> None:
        self._target = size

    def feed(self, data: bytes):
        """→ (sıra no ya da None, PIL görüntüsü ya da None)."""
        import av

        parsed = unpack_frame(data)
        if parsed is None:
            return None, None
        seq, keyframe, payload = parsed
        self.bytes_received += len(data)
        if self._waiting_key and not keyframe:
            return seq, None  # çözücü tam kare olmadan başlayamaz
        try:
            frames = self._decoder.decode(av.Packet(payload))
        except av.error.FFmpegError as exc:
            log.warning("Kare çözülemedi (%s), tam kare isteniyor", exc)
            self._decoder = self._new_decoder()
            self._waiting_key = True
            self._request_keyframe()
            return seq, None
        if keyframe:
            self._waiting_key = False
        image = None
        for frame in frames:
            target = self._target
            if target and target != (frame.width, frame.height):
                frame = frame.reformat(width=target[0], height=target[1], format="rgb24")
            image = frame.to_image()
        return seq, image
