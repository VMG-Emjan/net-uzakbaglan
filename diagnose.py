"""Tanı modu: `OfisUzaktanBaglanti.exe --tani`

Bu bilgisayarda ekran yakalama ve H.264 kodlamanın 30 fps'e yetip yetmediğini ölçer,
oturum şifrelemesinin (secure.py, cryptography paketi) çalıştığını yerel bir denemeyle doğrular;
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
MIN_FRAMES = 15  # bundan az kare ölçülürse (durağan ekran) zorlanmış kareyle ikinci tur
REPORT_PATH = CONFIG_PATH.with_name("tani.txt")

log = logging.getLogger("tani")


def _sample(source: ScreenVideoSource, duration_s: float, force_all: bool):
    """duration_s boyunca TARGET_FPS hızında kare iste → (süreler ms, boyutlar, çözülen sayısı)."""
    receiver = VideoReceiver(lambda: None)
    costs_ms: list[float] = []
    sizes: list[int] = []
    decoded = 0
    end = time.monotonic() + duration_s
    next_at = time.monotonic()
    while time.monotonic() < end:
        next_at += 1.0 / TARGET_FPS
        time.sleep(max(0.0, next_at - time.monotonic()))
        t = time.perf_counter()
        packet = source.next_packet(force_keyframe=force_all or not sizes)
        if packet is None:
            continue  # ekran değişmedi
        costs_ms.append((time.perf_counter() - t) * 1000)
        payload, keyframe = packet
        sizes.append(len(payload))
        decoded += receiver.feed(pack_frame(len(sizes), keyframe, payload))[1] is not None
    return costs_ms, sizes, decoded


def measure(duration_s: float = DURATION_S) -> list[str]:
    started = time.perf_counter()
    source = ScreenVideoSource(RateController().bitrate)
    open_s = time.perf_counter() - started
    try:
        costs_ms, sizes, decoded = _sample(source, duration_s, force_all=False)
        mode = "ekran değiştikçe"
        if len(costs_ms) < MIN_FRAMES:
            # Ekran durağan: her karede tam kare zorla, en kötü durumdaki maliyeti ölç
            costs_ms, sizes, decoded = _sample(source, duration_s, force_all=True)
            mode = "ekran durağandı; her kare zorla tam kare (en kötü durum)"
    finally:
        source.close()

    lines = [
        "Ofis Uzaktan Bağlantı tanı raporu",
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
        f"Ölçülen kare: {len(costs_ms)} ({mode}), çözülen: {decoded}",
        f"Yakalama + kodlama: medyan {median_ms:.1f} ms / kare  →  en fazla ~{capacity:.0f} fps",
        f"Kare boyutu: ilk (tam kare) {sizes[0] / 1024:.0f} KB, sonrakiler medyan "
        f"{statistics.median(sizes[1:] or sizes) / 1024:.1f} KB",
        f"{TARGET_FPS} fps için: {verdict}",
        cursor_line(),
        clipboard_line(),
    ]
    return lines


def encryption_line() -> str:
    """Oturum şifrelemesi bu kurulumda çalışıyor mu? (cryptography paketi exe'de var mı; yerel deneme, ağ yok)"""
    try:
        import cryptography

        from secure import PROTOCOL_VERSION, HostHandshake, viewer_respond

        started = time.perf_counter()
        handshake = HostHandshake()
        auth, viewer = viewer_respond("tani12", handshake.challenge())
        host = handshake.verify("tani12", auth)
        if host is None or host.open_message(viewer.seal_json({"type": "tani"})) != {"type": "tani"}:
            return "Oturum şifrelemesi: ÇALIŞMIYOR (deneme mesajı açılamadı)"
        took_ms = (time.perf_counter() - started) * 1000
    except Exception as exc:  # şifreleme yoksa program bağlantı kuramaz: raporda açıkça görünsün
        return f"Oturum şifrelemesi: ÇALIŞMIYOR ({type(exc).__name__}: {exc})"
    return (f"Oturum şifrelemesi: çalışıyor (protokol {PROTOCOL_VERSION}, AES-256-GCM, X25519 + scrypt + HKDF-SHA256, "
            f"cryptography {cryptography.__version__}, el sıkışma {took_ms:.0f} ms)")


def clipboard_line() -> str:
    """Pano okunabiliyor mu? (Yalnızca okur; panonun içeriğine dokunmaz ve rapora yazmaz.)"""
    try:
        from clipboard import WinClipboard

        board = WinClipboard()
        board.sequence()
        board.get_text()
    except Exception as exc:  # pano yoksa da tanı raporu tamamlansın
        return f"Pano paylaşımı: KULLANILAMIYOR ({type(exc).__name__}: {exc})"
    return "Pano paylaşımı: kullanılabilir"


def cursor_line() -> str:
    """Uzak imleç bu bilgisayarda okunabiliyor mu (sistem okunun şekli)?"""
    try:
        import cursor

        shape = cursor.render_cursor(cursor.system_cursor(cursor.IDC_ARROW))
    except Exception as exc:  # imleç yoksa da tanı raporu tamamlansın
        return f"Uzak imleç: OKUNAMADI ({type(exc).__name__}: {exc})"
    if shape is None:
        return "Uzak imleç: OKUNAMADI (boş şekil)"
    return f"Uzak imleç: okunabiliyor (ok {shape.width}x{shape.height})"


def run() -> None:
    enable_dpi_awareness()
    try:
        lines = measure()
    except Exception as exc:  # tanı aracı her durumda bir rapor bırakmalı
        log.exception("Tanı başarısız")
        lines = ["Ofis Uzaktan Bağlantı tanı raporu", f"HATA: {type(exc).__name__}: {exc}"]
    lines.append(encryption_line())
    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        from tkinter import Tk, messagebox

        root = Tk()
        root.withdraw()
        messagebox.showinfo("Ofis Uzaktan Bağlantı tanı", "\n".join(lines) + f"\n\nKaydedildi: {REPORT_PATH.name}")
        root.destroy()
    except Exception:  # pencere açılamasa da rapor dosyası yazıldı
        log.exception("Tanı penceresi gösterilemedi")
