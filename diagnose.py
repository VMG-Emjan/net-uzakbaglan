"""Tanı modu: `UzakBaglan.exe --tani`

Bu bilgisayarda ekran yakalama ve H.264 kodlamanın 30 fps'e yetip yetmediğini ölçer;
sonucu exe'nin yanındaki tani.txt dosyasına yazar. Ağa bağlanmaz.
"""
from __future__ import annotations

import logging
import platform
import statistics
import time

from common import CONFIG_PATH, enable_dpi_awareness
from video import TARGET_FPS, RateController, ScreenVideoSource, VideoReceiver, pack_frame

DURATION_S = 3.0
REPORT_PATH = CONFIG_PATH.with_name("tani.txt")

log = logging.getLogger("tani")


def measure(duration_s: float = DURATION_S) -> list[str]:
    started = time.perf_counter()
    source = ScreenVideoSource(RateController().bitrate)
    open_s = time.perf_counter() - started
    receiver = VideoReceiver(lambda: None)
    costs_ms: list[float] = []
    sizes: list[int] = []
    decoded = 0
    try:
        end = time.monotonic() + duration_s
        next_at = time.monotonic()
        first = True
        while time.monotonic() < end:
            next_at += 1.0 / TARGET_FPS
            time.sleep(max(0.0, next_at - time.monotonic()))
            # Ekran durağansa kare gelmez; maliyeti ölçmek için her seferinde kare iste
            t = time.perf_counter()
            packet = source.next_packet(force_keyframe=first)
            if packet is None:
                continue
            costs_ms.append((time.perf_counter() - t) * 1000)
            payload, keyframe = packet
            sizes.append(len(payload))
            decoded += receiver.feed(pack_frame(len(sizes), keyframe, payload))[1] is not None
            first = False
    finally:
        source.close()

    lines = [
        "UzakBağlan tanı raporu",
        f"Tarih: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"Sistem: {platform.platform()}",
        f"Kaynak: {source.label}  (açılış {open_s:.1f} sn)",
    ]
    if not costs_ms:
        lines.append("Ekran {:.0f} sn boyunca hiç değişmedi; kare ölçülemedi. Fareyi oynatıp tekrar deneyin."
                     .format(duration_s))
        return lines
    median_ms = statistics.median(costs_ms)
    capacity = 1000 / median_ms if median_ms > 0 else float("inf")
    verdict = "YETERLİ" if capacity >= TARGET_FPS else "YETERSİZ"
    lines += [
        f"Ölçülen kare: {len(costs_ms)} (ekran değiştikçe kare üretilir), çözülen: {decoded}",
        f"Yakalama + kodlama: medyan {median_ms:.1f} ms / kare  →  en fazla ~{capacity:.0f} fps",
        f"Kare boyutu: ilk (tam kare) {sizes[0] / 1024:.0f} KB, sonrakiler medyan "
        f"{statistics.median(sizes[1:] or sizes) / 1024:.1f} KB",
        f"{TARGET_FPS} fps için: {verdict}",
    ]
    return lines


def run() -> None:
    enable_dpi_awareness()
    try:
        lines = measure()
    except Exception as exc:  # tanı aracı her durumda bir rapor bırakmalı
        log.exception("Tanı başarısız")
        lines = ["UzakBağlan tanı raporu", f"HATA: {type(exc).__name__}: {exc}"]
    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        from tkinter import Tk, messagebox

        root = Tk()
        root.withdraw()
        messagebox.showinfo("UzakBağlan tanı", "\n".join(lines) + f"\n\nKaydedildi: {REPORT_PATH.name}")
        root.destroy()
    except Exception:  # pencere açılamasa da rapor dosyası yazıldı
        log.exception("Tanı penceresi gösterilemedi")
