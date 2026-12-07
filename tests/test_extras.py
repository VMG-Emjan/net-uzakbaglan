"""Pano paylaşımı ve dosya aktarımı testleri."""
from __future__ import annotations

import hashlib
import json
import os
import queue
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import transfer  # noqa: E402
from clipboard import MAX_TEXT_CHARS, ClipboardSync  # noqa: E402
from extras import SessionExtras, describe  # noqa: E402
from test_end_to_end import FakeCapture, FakeInjector, server_url, wait_for  # noqa: E402,F401
from transfer import TransferManager, safe_name, unique_path  # noqa: E402

LAN_CHUNK_DELAY_S = 0.005  # 64 KB / ~100 Mbit/s


# ---------------------------------------------------------------- yardımcılar
class FakeClipboard:
    def __init__(self, text: str | None = None) -> None:
        self.text, self.seq = text, 1

    def sequence(self) -> int:
        return self.seq

    def get_text(self) -> str | None:
        return self.text

    def set_text(self, text: str) -> None:
        self.text, self.seq = text, self.seq + 1

    def user_copies(self, text: str) -> None:
        self.set_text(text)


class Pipe:
    """Sıralı, ayrı thread'den teslim eden bellek içi kanal (JSON gidiş-dönüşüyle)."""

    def __init__(self) -> None:
        self.target = None
        self.bytes_sent = 0
        self._q: queue.Queue = queue.Queue()
        threading.Thread(target=self._run, daemon=True).start()

    def send_json(self, message: dict) -> None:
        self._q.put(json.dumps(message))

    def send_bytes(self, data: bytes) -> None:
        self.bytes_sent += len(data)
        self._q.put(data)

    def _run(self) -> None:
        while True:
            item = self._q.get()
            if isinstance(item, bytes):
                self.target.handle_bytes(item)
            else:
                self.target.handle(json.loads(item))


def make_pair(tmp_path: Path):
    """A → B ve B → A kanallarıyla bağlı iki aktarım yöneticisi."""
    events = {"a": [], "b": []}
    a_to_b, b_to_a = Pipe(), Pipe()
    a = TransferManager(a_to_b.send_json, a_to_b.send_bytes, lambda k, i: events["a"].append((k, i)),
                        tmp_path / "a_in")
    b = TransferManager(b_to_a.send_json, b_to_a.send_bytes, lambda k, i: events["b"].append((k, i)),
                        tmp_path / "b_in")
    a_to_b.target, b_to_a.target = b, a
    return a, b, events, a_to_b


def write_file(path: Path, size: int) -> Path:
    path.write_bytes(os.urandom(size))
    return path


def kinds(events: list) -> list[str]:
    return [k for k, _ in events]


# ---------------------------------------------------------------- dosya adları
@pytest.mark.parametrize("raw, expected", [
    ("rapor.pdf", "rapor.pdf"),
    ("../../Windows/evil.exe", "evil.exe"),
    ("C:\\Windows\\System32\\x.dll", "x.dll"),
    ('a<b>:c|d?e*"f.txt', "a_b__c_d_e__f.txt"),
    ("CON.txt", "_CON.txt"),
    ("nul", "_nul"),
    ("", "dosya"),
    ("..", "dosya"),
    ("sonu noktalı. ", "sonu noktalı"),
    ("Çizim_ŞÖĞÜ.dwg", "Çizim_ŞÖĞÜ.dwg"),
])
def test_safe_name(raw, expected):
    assert safe_name(raw) == expected


def test_safe_name_limits_length_and_keeps_extension():
    name = safe_name("a" * 400 + ".xlsx")
    assert len(name) <= transfer.MAX_NAME_CHARS and name.endswith(".xlsx")


def test_unique_path_never_overwrites(tmp_path):
    (tmp_path / "a.txt").write_text("1")
    (tmp_path / "a (2).txt.part").write_text("yarım")
    assert unique_path(tmp_path, "a.txt") == tmp_path / "a (3).txt"


# ---------------------------------------------------------------- pano
def test_clipboard_does_not_send_what_was_copied_before_session():
    backend, sent = FakeClipboard("oturumdan önceki gizli metin"), []
    sync = ClipboardSync(backend, sent.append)
    sync.poll_once()
    assert sent == []
    backend.user_copies("yeni kopyalanan")
    sync.poll_once()
    assert sent == [{"type": "clipboard", "text": "yeni kopyalanan"}]


def test_clipboard_apply_does_not_echo_back():
    backend, sent, events = FakeClipboard(), [], []
    sync = ClipboardSync(backend, sent.append, lambda k, i: events.append(k))
    sync.apply({"type": "clipboard", "text": "karşıdan gelen"})
    assert backend.text == "karşıdan gelen"
    sync.poll_once()
    assert sent == [] and events == ["clipboard_in"]
    backend.user_copies("karşıdan gelen")  # kullanıcı aynı metni yeniden kopyalasa da döngü yok
    sync.poll_once()
    assert sent == []


@pytest.mark.parametrize("bad", [{"text": ""}, {"text": 5}, {}, {"text": "x" * (MAX_TEXT_CHARS + 1)}])
def test_clipboard_rejects_bad_messages(bad):
    backend = FakeClipboard("eski")
    ClipboardSync(backend, lambda _m: None).apply({"type": "clipboard", **bad})
    assert backend.text == "eski"


# ---------------------------------------------------------------- dosya aktarımı
def test_file_roundtrip_both_directions(tmp_path):
    a, b, events, _ = make_pair(tmp_path)
    big = write_file(tmp_path / "büyük çizim.dwg", 3 * 1024 * 1024 + 123)
    empty = write_file(tmp_path / "boş.txt", 0)
    a.send_files([big, empty])
    b.send_files([write_file(tmp_path / "geri.bin", 70_000)])
    assert wait_for(lambda: kinds(events["a"]).count("sent") == 2 and "received" in kinds(events["a"]), 20)
    received = tmp_path / "b_in" / "büyük çizim.dwg"
    assert hashlib.sha256(received.read_bytes()).digest() == hashlib.sha256(big.read_bytes()).digest()
    assert (tmp_path / "b_in" / "boş.txt").stat().st_size == 0
    assert (tmp_path / "a_in" / "geri.bin").stat().st_size == 70_000
    assert not list((tmp_path / "b_in").glob("*.part"))
    a.close(), b.close()


def test_sender_never_has_more_than_window_in_flight(tmp_path, monkeypatch):
    """Alan taraf yavaşken gönderen pencereyi aşmamalı (görüntü donmasın)."""
    a, b, events, pipe = make_pair(tmp_path)
    original = b.handle_bytes
    gate = threading.Event()
    monkeypatch.setattr(b, "handle_bytes", lambda data: (gate.wait(), original(data))[1])
    a.send_files([write_file(tmp_path / "x.bin", 2 * 1024 * 1024)])
    assert wait_for(lambda: pipe.bytes_sent > 0)
    window = transfer.WINDOW_CHUNKS * (transfer.CHUNK_BYTES + transfer.CHUNK_HEADER.size)
    threading.Event().wait(0.5)
    assert pipe.bytes_sent <= window
    gate.set()
    assert wait_for(lambda: "sent" in kinds(events["a"]), 20)
    a.close(), b.close()


def test_corrupted_file_is_rejected_and_part_removed(tmp_path, monkeypatch):
    a, b, events, _ = make_pair(tmp_path)
    original = a._send_json
    monkeypatch.setattr(a, "_send_json", lambda m: original({**m, "sha256": "0" * 64} if m["type"] == "file_end" else m))
    a.send_files([write_file(tmp_path / "bozuk.bin", 200_000)])
    assert wait_for(lambda: "failed" in kinds(events["a"]) and "failed" in kinds(events["b"]), 20)
    assert "SHA-256" in dict(events["b"])["failed"]["error"]
    assert list((tmp_path / "b_in").iterdir()) == []
    a.close(), b.close()


def test_receiver_rejects_more_data_than_announced(tmp_path):
    sent: list = []
    b = TransferManager(sent.append, lambda _d: None, lambda k, i: None, tmp_path / "in")
    b.handle({"type": "file_start", "id": 1, "name": "x.bin", "size": 10})
    b.handle_bytes(transfer.pack_chunk(1, b"a" * 11))
    assert sent[-1]["type"] == "file_error" and list((tmp_path / "in").iterdir()) == []


@pytest.mark.parametrize("start", [
    {"id": "1", "name": "x", "size": 5},
    {"id": 1, "name": "x", "size": -1},
    {"id": 1, "name": "x", "size": transfer.MAX_FILE_BYTES + 1},
])
def test_receiver_rejects_bad_file_start(tmp_path, start):
    sent: list = []
    b = TransferManager(sent.append, lambda _d: None, lambda k, i: None, tmp_path / "in")
    b.handle({"type": "file_start", **start})
    assert sent and sent[-1]["type"] == "file_error"


def test_sender_cancel_removes_partial_file(tmp_path):
    sent: list = []
    b = TransferManager(sent.append, lambda _d: None, lambda k, i: None, tmp_path / "in")
    b.handle({"type": "file_start", "id": 7, "name": "yarım.bin", "size": 1000})
    b.handle_bytes(transfer.pack_chunk(7, b"a" * 100))
    assert list((tmp_path / "in").glob("*.part"))
    b.handle({"type": "file_cancel", "id": 7})
    assert list((tmp_path / "in").iterdir()) == []


def test_describe_messages_are_turkish():
    assert describe("progress", {"name": "a.pdf", "direction": "out", "total": 200, "done": 100}).startswith(
        "Gönderiliyor: a.pdf  %50")
    assert describe("received", {"name": "a.pdf"}).startswith("Alındı: a.pdf")


# ---------------------------------------------------------------- uçtan uca (gerçek bağlantı)
def test_files_and_clipboard_end_to_end_while_video_keeps_flowing(server_url, tmp_path):
    from host import HostCallbacks, HostSession
    from video import unpack_frame
    from viewer import ViewerCallbacks, ViewerClient

    host_clip, viewer_clip = FakeClipboard(), FakeClipboard()
    host_events, viewer_events, frames = [], [], []

    def host_extras(send_json, send_bytes, on_event):
        extras = SessionExtras(send_json, send_bytes, on_event, host_clip, tmp_path / "host_in")
        # Gerçek ağ hızı: localhost'ta (sıkıştırma kapalı) 5 MB ~0,1 sn'de biter ve "aktarım sürerken
        # görüntü akıyor mu?" sorusu ölçülemez. ~100 Mbit/s ofis ağı: 64 KB parça başına ~5 ms.
        receive = extras.handle_bytes
        extras.handle_bytes = lambda data: (time.sleep(LAN_CHUNK_DELAY_S), receive(data))[1]
        return extras

    def viewer_extras(send_json, send_bytes, on_event):
        return SessionExtras(send_json, send_bytes, on_event, viewer_clip, tmp_path / "viewer_in")

    state: dict = {"id": ""}
    callbacks = HostCallbacks(lambda _s: None, lambda i: state.__setitem__("id", i), lambda _p: None,
                              lambda _a: None, lambda reply: reply(True),
                              on_transfer=lambda k, i: host_events.append(k))
    host = HostSession(server_url, callbacks, capture_factory=FakeCapture, injector_factory=FakeInjector,
                       cursor_factory=None, extras_factory=host_extras)
    host.start()
    assert wait_for(lambda: state["id"])

    def on_frame(data: bytes) -> None:
        frames.append(1)
        client.ack(unpack_frame(data)[0])

    cbs = ViewerCallbacks(lambda _s: None, lambda _w, _h: None, on_frame, lambda _e: None, lambda: None,
                          on_transfer=lambda k, i: viewer_events.append(k))
    client = ViewerClient(server_url, state["id"], host.password, cbs, extras_factory=viewer_extras)
    client.start()
    try:
        assert wait_for(lambda: client.extras is not None and host.can_send_files)
        # dosya: izleyici → paylaşan ve paylaşan → izleyici
        up = write_file(tmp_path / "yukle.bin", 5 * 1024 * 1024)
        down = write_file(tmp_path / "indir.bin", 300_000)
        frames_before = len(frames)
        client.extras.send_files([up])
        assert host.send_files([down])
        assert wait_for(lambda: "sent" in viewer_events and "sent" in host_events, 30)
        assert (tmp_path / "host_in" / "yukle.bin").read_bytes() == up.read_bytes()
        assert (tmp_path / "viewer_in" / "indir.bin").read_bytes() == down.read_bytes()
        assert len(frames) > frames_before + 5, "aktarım sırasında görüntü durmamalı"
        # pano: iki yön
        viewer_clip.user_copies("izleyiciden metin")
        assert wait_for(lambda: host_clip.text == "izleyiciden metin")
        host_clip.user_copies("paylaşandan metin")
        assert wait_for(lambda: viewer_clip.text == "paylaşandan metin")
    finally:
        client.close()
        host.stop()


def test_extras_are_ignored_before_approval(server_url, tmp_path):
    """Onay verilmeden gelen pano / dosya mesajları işlenmemeli."""
    from host import HostCallbacks, HostSession
    from viewer import ViewerCallbacks, ViewerClient

    host_clip = FakeClipboard("dokunulmamalı")
    state: dict = {"id": ""}
    consent: list = []
    callbacks = HostCallbacks(lambda _s: None, lambda i: state.__setitem__("id", i), lambda _p: None,
                              lambda _a: None, consent.append)  # onay hiç verilmiyor
    host = HostSession(server_url, callbacks, capture_factory=FakeCapture, injector_factory=FakeInjector,
                       cursor_factory=None,
                       extras_factory=lambda sj, sb, ev: SessionExtras(sj, sb, ev, host_clip, tmp_path / "in"))
    host.start()
    assert wait_for(lambda: state["id"])
    cbs = ViewerCallbacks(lambda _s: None, lambda _w, _h: None, lambda _f: None, lambda _e: None, lambda: None)
    client = ViewerClient(server_url, state["id"], host.password, cbs)
    client.start()
    try:
        assert wait_for(lambda: consent)  # onay penceresi bekliyor
        client.send({"type": "clipboard", "text": "izinsiz"})
        client.send({"type": "file_start", "id": 1, "name": "izinsiz.exe", "size": 3})
        threading.Event().wait(0.5)
        assert host_clip.text == "dokunulmamalı"
        assert not (tmp_path / "in").exists()
    finally:
        client.close()
        host.stop()


# ---------------------------------------------------------------- iptal
def slow_pair(tmp_path, monkeypatch):
    """Alan tarafı kapıyla yavaşlatılmış çift: aktarım iptal edilene kadar sürer."""
    a, b, events, pipe = make_pair(tmp_path)
    original, gate = b.handle_bytes, threading.Event()
    monkeypatch.setattr(b, "handle_bytes", lambda data: (gate.wait(), original(data))[1])
    return a, b, events, gate


def test_sender_cancel_stops_current_and_queued_and_cleans_receiver(tmp_path, monkeypatch):
    a, b, events, gate = slow_pair(tmp_path, monkeypatch)
    a.send_files([write_file(tmp_path / "bir.bin", 2 * 1024 * 1024), write_file(tmp_path / "iki.bin", 10)])
    assert wait_for(lambda: a.active and b.active)
    a.cancel_all()
    gate.set()
    assert wait_for(lambda: kinds(events["a"]).count("cancelled") == 2)       # giden + sıradaki
    assert wait_for(lambda: "cancelled" in kinds(events["b"]))                # alan taraf da bilgilendi
    assert wait_for(lambda: not a.active and not b.active)
    assert list((tmp_path / "b_in").iterdir()) == []                          # yarım .part silindi
    assert "sent" not in kinds(events["a"])
    a.close(), b.close()


def test_receiver_cancel_stops_sender(tmp_path, monkeypatch):
    a, b, events, gate = slow_pair(tmp_path, monkeypatch)
    a.send_files([write_file(tmp_path / "büyük.bin", 2 * 1024 * 1024)])
    assert wait_for(lambda: b.active)
    b.cancel_all()
    gate.set()
    assert wait_for(lambda: "failed" in kinds(events["a"]))
    assert "Alan taraf iptal etti" in dict(events["a"])["failed"]["error"]
    assert dict(events["b"])["cancelled"]["name"] == "büyük.bin"
    assert list((tmp_path / "b_in").iterdir()) == []
    a.close(), b.close()


def test_describe_cancelled():
    assert describe("cancelled", {"name": "a.pdf"}) == "İptal edildi: a.pdf"
    assert describe("cancelled", {"name": "a.pdf", "error": "Gönderen iptal etti"}).endswith("(Gönderen iptal etti)")


# ---------------------------------------------------------------- sürükle-bırak
def test_split_drop_and_summary(tmp_path):
    from dragdrop import split_drop
    from viewer import drop_summary

    folder = tmp_path / "klasör"
    folder.mkdir()
    files, folders = split_drop([str(write_file(tmp_path / "a.txt", 1)), str(folder)])
    assert [f.name for f in files] == ["a.txt"] and folders == [folder]
    assert drop_summary(files, folders) == "1 dosya sıraya alındı · 1 klasör atlandı (klasör gönderilemez, içindeki dosyaları seçin)"


def post_drop(hwnd: int, paths: list[str]) -> None:
    """Gezgin'in yaptığı gibi: DROPFILES yapısını belleğe kur, pencereye WM_DROPFILES gönder."""
    import ctypes
    from ctypes import wintypes as w

    kernel32, user32 = ctypes.WinDLL("kernel32"), ctypes.WinDLL("user32")
    kernel32.GlobalAlloc.restype = w.HGLOBAL
    kernel32.GlobalAlloc.argtypes = [w.UINT, ctypes.c_size_t]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [w.HGLOBAL]
    kernel32.GlobalUnlock.argtypes = [w.HGLOBAL]
    user32.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    names = ("\0".join(paths) + "\0\0").encode("utf-16-le")
    header = (20).to_bytes(4, "little") + bytes(12) + (1).to_bytes(4, "little")  # pFiles, pt, fNC, fWide
    handle = kernel32.GlobalAlloc(0x0042, len(header) + len(names))           # GHND
    pointer = kernel32.GlobalLock(handle)
    ctypes.memmove(pointer, header + names, len(header) + len(names))
    kernel32.GlobalUnlock(handle)
    assert user32.PostMessageW(hwnd, 0x0233, handle, 0)


@pytest.mark.skipif(sys.platform != "win32", reason="WM_DROPFILES Windows'a özgü")
def test_real_window_receives_dropped_files(tmp_path):
    import tkinter as tk

    from dragdrop import DropTarget

    root = tk.Tk()
    root.geometry("200x100+10+10")
    received: list = []
    target = DropTarget(root, lambda files, folders: received.append((files, folders)))
    try:
        assert target.enabled
        dropped = [str(write_file(tmp_path / "çizim ŞÖ.dwg", 5)), str(tmp_path)]
        post_drop(target._hwnd, dropped)
        for _ in range(100):
            root.update()
            if received:
                break
            threading.Event().wait(0.02)
        assert received, "bırakılan dosyalar gelmedi"
        files, folders = received[0]
        assert [f.name for f in files] == ["çizim ŞÖ.dwg"] and folders == [tmp_path]
        # Sarılmış pencere işleyicisinden geçen diğer mesajlar: boyut değişimi ve X ile kapatma
        # (kapatma işleyicisi Python'dur; burada Tcl'e yanlış yeniden giriş süreci çökertirdi)
        closed: list = []
        root.protocol("WM_DELETE_WINDOW", lambda: closed.append(True))
        root.geometry("420x260+30+30")
        import ctypes
        ctypes.WinDLL("user32").PostMessageW(target._hwnd, 0x0010, 0, 0)  # WM_CLOSE
        for _ in range(100):
            root.update()
            if closed:
                break
            threading.Event().wait(0.02)
        assert closed, "kapatma işleyicisi çalışmadı"
    finally:
        target.detach()
        root.destroy()
