"""Oturum ek özellikleri: pano paylaşımı + dosya aktarımı (iki taraf da aynı nesneyi kullanır).

Yalnızca onaylanmış oturumda oluşturulur ve oturum bitince kapatılır.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

from clipboard import ClipboardBackend, ClipboardSync, default_backend
from transfer import TransferManager

log = logging.getLogger("extras")

EventHandler = Callable[[str, dict], None]


class SessionExtras:
    def __init__(self, send_json: Callable[[dict], None], send_bytes: Callable[[bytes], None],
                 on_event: EventHandler, clipboard: ClipboardBackend | None = None,
                 download_dir: Path | None = None) -> None:
        self._on_event = on_event
        self.transfers = TransferManager(send_json, send_bytes, on_event, download_dir)
        self.clipboard = ClipboardSync(clipboard, send_json, on_event).start() if clipboard else None

    def handle(self, message: dict) -> bool:
        """Pano / dosya mesajıysa işler ve True döner."""
        if message.get("type") == "clipboard":
            if self.clipboard is not None:
                self.clipboard.apply(message)
            return True
        return self.transfers.handle(message)

    def handle_bytes(self, data: bytes) -> bool:
        return self.transfers.handle_bytes(data)

    def send_files(self, paths: list[str | Path]) -> None:
        self.transfers.send_files(paths)

    def cancel_transfers(self) -> None:
        self.transfers.cancel_all()

    @property
    def transfer_active(self) -> bool:
        return self.transfers.active

    @property
    def download_dir(self) -> Path:
        return self.transfers.download_dir

    def close(self) -> None:
        if self.clipboard is not None:
            self.clipboard.stop()
        self.transfers.close()


def default_extras(send_json: Callable[[dict], None], send_bytes: Callable[[bytes], None],
                   on_event: EventHandler) -> SessionExtras:
    """Gerçek uygulama: Windows panosu + İndirilenler\\Ofis Uzaktan Bağlantı."""
    return SessionExtras(send_json, send_bytes, on_event, clipboard=default_backend())


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def describe(kind: str, info: dict) -> str:
    """Olayı kullanıcıya gösterilecek kısa Türkçe metne çevirir."""
    name = info.get("name", "")
    if kind == "progress":
        total, done = info.get("total") or 0, info.get("done", 0)
        verb = "Gönderiliyor" if info.get("direction") == "out" else "Alınıyor"
        percent = 100 if not total else done * 100 // total
        return f"{verb}: {name}  %{percent} ({human_size(done)} / {human_size(total)})"
    if kind == "sent":
        return f"Gönderildi: {name} ({human_size(info.get('total', 0))})"
    if kind == "received":
        return f"Alındı: {name} → İndirilenler\\Ofis Uzaktan Bağlantı"
    if kind == "cancelled":
        reason = info.get("error")
        return f"İptal edildi: {name}" + (f" ({reason})" if reason else "")
    if kind == "failed":
        return f"Aktarılamadı: {name} — {info.get('error', 'bilinmeyen hata')}"
    if kind == "clipboard_in":
        return f"Panoya karşıdan metin geldi ({info.get('chars', 0)} karakter)"
    if kind == "clipboard_out":
        return f"Kopyalanan metin karşıya gönderildi ({info.get('chars', 0)} karakter)"
    return ""
