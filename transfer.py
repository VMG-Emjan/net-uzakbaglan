"""Dosya aktarımı (iki yönlü), görüntüyle aynı bağlantı üzerinden.

Gönderen:  {"type": "file_start", "id", "name", "size"}
           ikili parçalar:  b"F" | id (4 bayt) | en fazla 64 KB veri
           {"type": "file_end", "id", "sha256"}
Alan:      her parçaya {"type": "file_ack", "id", "received"}; sonunda "file_done" ya da "file_error"
Gönderen vazgeçerse {"type": "file_cancel", "id"}, alan vazgeçerse {"type": "file_error", "id"} yollar
(kimlik her zaman gönderenin sayacındandır).

Aynı anda en fazla WINDOW_CHUNKS parça yolda olur: büyük dosya görüntüyü dondurmaz.
Gelen dosya önce .part olarak yazılır, boyut ve SHA-256 tutarsa asıl adına taşınır;
hiçbir dosya otomatik açılmaz.
"""
from __future__ import annotations

import hashlib
import itertools
import logging
import os
import queue
import re
import shutil
import struct
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Callable

log = logging.getLogger("transfer")

CHUNK_BYTES = 64 * 1024
WINDOW_CHUNKS = 8                  # ~512 KB yolda: ofis ağında görüntüyü en fazla ~40 ms geciktirir
CHUNK_HEADER = struct.Struct(">cI")
CHUNK_MAGIC = b"F"
MAX_FILE_BYTES = 64 * 1024 ** 3    # 64 GB
MAX_INCOMING = 4
DISK_MARGIN_BYTES = 100 * 1024 ** 2
ACK_TIMEOUT_S = 30.0               # bu süre ilerleme olmazsa aktarım düşer
DONE_TIMEOUT_S = 60.0
PROGRESS_STEP = 0.05               # ilerleme olayı en fazla her %5'te bir
MAX_NAME_CHARS = 150
FILE_TYPES = ("file_start", "file_end", "file_cancel", "file_ack", "file_done", "file_error")
RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                  *(f"LPT{i}" for i in range(1, 10))}


def default_download_dir() -> Path:
    return Path.home() / "Downloads" / "Ofis Uzaktan Bağlantı"


# ---------------------------------------------------------------- adlar
def safe_name(raw: object) -> str:
    """Karşıdan gelen adı güvenli bir dosya adına çevirir (klasör ayırıcı, yasak karakter, ayrılmış ad)."""
    name = str(raw).replace("\\", "/").split("/")[-1]
    name = re.sub(r'[\x00-\x1f<>:"|?*]', "_", name).strip().rstrip(". ")
    if not name or name in (".", ".."):
        name = "dosya"
    stem, dot, ext = name.partition(".")
    if stem.upper() in RESERVED_NAMES:
        name = "_" + name
    if len(name) > MAX_NAME_CHARS:
        ext = Path(name).suffix[:20]
        name = name[: MAX_NAME_CHARS - len(ext)] + ext
    return name


def unique_path(directory: Path, name: str) -> Path:
    """Var olanın üstüne yazmamak için "ad (2).uzantı" biçiminde boş ad bulur."""
    candidate = directory / name
    stem, suffix = Path(name).stem, Path(name).suffix
    for n in itertools.count(2):
        if not candidate.exists() and not candidate.with_name(candidate.name + ".part").exists():
            return candidate
        candidate = directory / f"{stem} ({n}){suffix}"
    raise AssertionError("ulaşılamaz")


def pack_chunk(transfer_id: int, data: bytes) -> bytes:
    return CHUNK_HEADER.pack(CHUNK_MAGIC, transfer_id & 0xFFFFFFFF) + data


def unpack_chunk(data: bytes) -> tuple[int, bytes] | None:
    if len(data) < CHUNK_HEADER.size or data[:1] != CHUNK_MAGIC:
        return None
    _magic, transfer_id = CHUNK_HEADER.unpack_from(data)
    return transfer_id, data[CHUNK_HEADER.size:]


# ---------------------------------------------------------------- durum
@dataclass
class _Outgoing:
    id: int
    path: Path
    size: int
    acked: int = 0
    result: str | None = None        # "done" / hata metni
    cancelled: bool = False          # bu taraftaki kullanıcı "İptal"e bastı
    cond: threading.Condition = field(default_factory=threading.Condition)


@dataclass
class _Incoming:
    id: int
    name: str
    size: int
    final: Path
    part: Path
    handle: BinaryIO
    sha: "hashlib._Hash" = field(default_factory=hashlib.sha256)
    received: int = 0
    reported: float = 0.0


class TransferManager:
    def __init__(self, send_json: Callable[[dict], None], send_bytes: Callable[[bytes], None],
                 on_event: Callable[[str, dict], None], download_dir: Path | None = None) -> None:
        self._send_json = send_json
        self._send_bytes = send_bytes
        self._on_event = on_event
        self.download_dir = download_dir or default_download_dir()
        self._ids = itertools.count(1)
        self._queue: queue.Queue = queue.Queue()
        self._outgoing: dict[int, _Outgoing] = {}
        self._incoming: dict[int, _Incoming] = {}
        self._lock = threading.Lock()
        self._closed = threading.Event()
        threading.Thread(target=self._worker, name="transfer-out", daemon=True).start()

    # ---- gönderme
    def send_files(self, paths: list[str | Path]) -> None:
        for path in paths:
            self._queue.put(Path(path))

    def _worker(self) -> None:
        while not self._closed.is_set():
            try:
                path = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self._send_one(path)
            except Exception as exc:  # bir dosyanın hatası sıradakileri durdurmasın
                log.exception("Dosya gönderilemedi: %s", path)
                self._on_event("failed", {"name": path.name, "direction": "out", "error": str(exc)})

    def _send_one(self, path: Path) -> None:
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            raise ValueError("Dosya çok büyük (en fazla 64 GB)")
        out = _Outgoing(next(self._ids), path, size)
        with self._lock:
            self._outgoing[out.id] = out
        try:
            self._stream(out)
        except Exception:
            if out.result is None:  # karşı taraf hata bildirmediyse yarım .part dosyasını silsin
                self._send_json({"type": "file_cancel", "id": out.id})
            if out.cancelled:
                self._on_event("cancelled", {"name": path.name, "direction": "out"})
                return
            raise
        finally:
            with self._lock:
                self._outgoing.pop(out.id, None)

    # ---- iptal
    @property
    def active(self) -> bool:
        """Gönderilen, sırada bekleyen ya da alınan bir aktarım var mı?"""
        return bool(self._outgoing or self._incoming or not self._queue.empty())

    def cancel_all(self) -> None:
        """Bu taraftaki kullanıcı iptal etti: sırayı boşalt, gideni durdur, geleni reddet."""
        dropped = 0
        while True:
            try:
                self._queue.get_nowait()
                dropped += 1
            except queue.Empty:
                break
        if dropped:
            self._on_event("cancelled", {"name": f"sıradaki {dropped} dosya", "direction": "out"})
        with self._lock:
            outgoing = list(self._outgoing.values())
        for out in outgoing:
            with out.cond:
                out.cancelled = True
                out.cond.notify_all()
        for transfer_id in list(self._incoming):
            self._drop_incoming(transfer_id, "Alan taraf iptal etti", event="cancelled")

    def _stream(self, out: _Outgoing) -> None:
        info = {"name": out.path.name, "direction": "out", "total": out.size}
        self._send_json({"type": "file_start", "id": out.id, "name": out.path.name, "size": out.size})
        sha, sent, reported = hashlib.sha256(), 0, 0.0
        with out.path.open("rb") as handle:
            while chunk := handle.read(CHUNK_BYTES):
                with out.cond:  # en fazla WINDOW_CHUNKS parça onaysız yolda olsun
                    ok = out.cond.wait_for(lambda: out.cancelled or out.result is not None or self._closed.is_set()
                                           or sent - out.acked < WINDOW_CHUNKS * CHUNK_BYTES, ACK_TIMEOUT_S)
                if not ok:
                    raise TimeoutError("Karşı taraf yanıt vermiyor")
                if out.cancelled or out.result is not None or self._closed.is_set():
                    raise RuntimeError(out.result or "Aktarım iptal edildi")
                sha.update(chunk)
                self._send_bytes(pack_chunk(out.id, chunk))
                sent += len(chunk)
                if out.size and sent / out.size - reported >= PROGRESS_STEP:
                    reported = sent / out.size
                    self._on_event("progress", {**info, "done": sent})
        if sent != out.size:
            raise RuntimeError("Dosya gönderilirken değişti")
        self._send_json({"type": "file_end", "id": out.id, "sha256": sha.hexdigest()})
        with out.cond:
            out.cond.wait_for(lambda: out.result is not None or out.cancelled or self._closed.is_set(),
                              DONE_TIMEOUT_S)
        if out.result != "done":
            raise RuntimeError(out.result or "Karşı taraf dosyayı onaylamadı")
        self._on_event("sent", info)

    def _outgoing_update(self, message: dict, **changes) -> None:
        out = self._outgoing.get(message.get("id"))  # type: ignore[arg-type]
        if out is None:
            return
        with out.cond:
            for key, value in changes.items():
                setattr(out, key, value)
            out.cond.notify_all()

    # ---- alma
    def handle(self, message: dict) -> bool:
        """Dosya mesajıysa işler ve True döner."""
        kind = message.get("type")
        if kind not in FILE_TYPES:
            return False
        if kind == "file_ack" and isinstance(message.get("received"), int):
            self._outgoing_update(message, acked=message["received"])
        elif kind == "file_done":
            self._outgoing_update(message, result="done")
        elif kind == "file_error":
            self._outgoing_update(message, result=str(message.get("error", "Karşı taraf hata bildirdi"))[:200])
        elif kind == "file_cancel":
            # Yalnızca gönderen yollar ve onun kimliğiyle (= bizim GELEN aktarımımız) ilgilidir.
            # İki tarafın kimlik sayaçları ayrıdır; bizim giden aktarımımızı durdurmak "file_error" ile olur.
            self._drop_incoming(message.get("id"), "Gönderen iptal etti", notify=False, event="cancelled")
        elif kind == "file_start":
            self._start_incoming(message)
        elif kind == "file_end":
            self._finish_incoming(message)
        return True

    def handle_bytes(self, data: bytes) -> bool:
        parsed = unpack_chunk(data)
        if parsed is None:
            return False
        transfer_id, payload = parsed
        incoming = self._incoming.get(transfer_id)
        if incoming is None:
            return True  # iptal edilmiş / bilinmeyen aktarımın kalan parçaları
        if incoming.received + len(payload) > incoming.size:
            self._drop_incoming(transfer_id, "Bildirilen boyuttan fazla veri geldi")
            return True
        try:
            incoming.handle.write(payload)
        except OSError as exc:
            self._drop_incoming(transfer_id, f"Diske yazılamadı: {exc}")
            return True
        incoming.sha.update(payload)
        incoming.received += len(payload)
        self._send_json({"type": "file_ack", "id": transfer_id, "received": incoming.received})
        fraction = incoming.received / incoming.size if incoming.size else 1.0
        if fraction - incoming.reported >= PROGRESS_STEP:
            incoming.reported = fraction
            self._on_event("progress", {"name": incoming.name, "direction": "in", "total": incoming.size,
                                        "done": incoming.received})
        return True

    def _reject(self, transfer_id: object, error: str) -> None:
        self._send_json({"type": "file_error", "id": transfer_id, "error": error})

    def _start_incoming(self, message: dict) -> None:
        transfer_id, size = message.get("id"), message.get("size")
        if not isinstance(transfer_id, int) or not isinstance(size, int) or not 0 <= size <= MAX_FILE_BYTES:
            return self._reject(transfer_id, "Geçersiz dosya bilgisi")
        if transfer_id in self._incoming or len(self._incoming) >= MAX_INCOMING:
            return self._reject(transfer_id, "Aynı anda çok fazla aktarım")
        name = safe_name(message.get("name", "dosya"))
        try:
            self.download_dir.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(self.download_dir).free < size + DISK_MARGIN_BYTES:
                return self._reject(transfer_id, "Karşı tarafta diskte yeterli yer yok")
            final = unique_path(self.download_dir, name)
            part = final.with_name(final.name + ".part")
            handle = part.open("xb")
        except OSError as exc:
            return self._reject(transfer_id, f"Dosya oluşturulamadı: {exc}")
        self._incoming[transfer_id] = _Incoming(transfer_id, name, size, final, part, handle)
        self._on_event("progress", {"name": name, "direction": "in", "total": size, "done": 0})

    def _finish_incoming(self, message: dict) -> None:
        transfer_id = message.get("id")
        incoming = self._incoming.get(transfer_id)  # type: ignore[arg-type]
        if incoming is None:
            return
        if incoming.received != incoming.size:
            return self._drop_incoming(transfer_id, "Dosya eksik geldi")
        if incoming.sha.hexdigest() != message.get("sha256"):
            return self._drop_incoming(transfer_id, "Dosya bozuk geldi (SHA-256 tutmadı)")
        self._incoming.pop(transfer_id, None)
        try:
            incoming.handle.close()
            final = incoming.final
            if final.exists():  # aktarım sürerken aynı adla dosya oluştuysa üstüne yazma
                final = unique_path(final.parent, final.name)
            os.replace(incoming.part, final)
        except OSError as exc:
            incoming.part.unlink(missing_ok=True)
            return self._reject(transfer_id, f"Dosya kaydedilemedi: {exc}")
        self._send_json({"type": "file_done", "id": transfer_id})
        self._on_event("received", {"name": final.name, "direction": "in", "total": incoming.size,
                                    "path": str(final)})

    def _drop_incoming(self, transfer_id: object, error: str, notify: bool = True,
                       event: str = "failed") -> None:
        incoming = self._incoming.pop(transfer_id, None)  # type: ignore[arg-type]
        if incoming is None:
            return
        try:
            incoming.handle.close()
        finally:
            incoming.part.unlink(missing_ok=True)
        if notify:
            self._reject(transfer_id, error)
        self._on_event(event, {"name": incoming.name, "direction": "in", "error": error})

    # ---- kapanış
    def close(self) -> None:
        self._closed.set()
        with self._lock:
            outgoing = list(self._outgoing.values())
        for out in outgoing:
            try:  # bağlantı hâlâ açıksa karşı taraf yarım .part dosyasını silsin
                self._send_json({"type": "file_cancel", "id": out.id})
            except Exception:
                pass
            with out.cond:
                out.cond.notify_all()
        for transfer_id in list(self._incoming):
            self._drop_incoming(transfer_id, "Oturum kapandı", notify=False)
