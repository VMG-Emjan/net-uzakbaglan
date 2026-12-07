"""Bağlanan taraf: uzak ekranı gösterir, fare/klavye olaylarını gönderir.

El sıkışmadan (secure.py) sonra her oturum mesajı AES-256-GCM ile şifreli gider ve gelir;
doğrulanamayan, tekrarlanan, sıra dışı ya da şifresiz bir oturum mesajı bağlantıyı keser.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable

from websockets.exceptions import ConnectionClosed, InvalidURI, WebSocketException
from websockets.sync.client import connect

from common import LinkError, key_token
from cursor import MAX_CACHED_SHAPES, decode_shape, valid_position
from dragdrop import DropTarget
from extras import SessionExtras, describe
from secure import HandshakeError, ProtocolVersionError, SecureChannel, SecureChannelError, viewer_respond
from transfer import FILE_TYPES
from video import VideoReceiver

log = logging.getLogger("viewer")

MOTION_INTERVAL_S = 0.025
WHEEL_STEP = 120
TK_BUTTONS = {1: "left", 2: "middle", 3: "right"}
STATS_INTERVAL_S = 1.0
CANCEL_REFRESH_MS = 500
BAR_BG = "#1d2a3a"
# Şifreli kanal kurulduktan sonra şifresiz kabul edilen mesajlar: aracı sunucunun "karşı taraf ayrıldı"sı,
# ve ilk şifreli mesaj gelene kadar paylaşanın şifresiz red cevapları (yanlış şifrede anahtar ortak değildir)
RELAY_CONTROL = ("peer_left",)
HANDSHAKE_REPLIES = ("auth_failed", "error")
STATUS_BG = "#16202c"


@dataclass
class ViewerCallbacks:
    on_status: Callable[[str], None]
    on_ready: Callable[[int, int], None]
    on_frame: Callable[[bytes], None]
    on_error: Callable[[str], None]
    on_closed: Callable[[], None]
    on_cursor: Callable[[dict], None] | None = None  # cursor / cursor_shape mesajları (ağ thread'inden)
    on_transfer: Callable[[str, dict], None] | None = None  # pano / dosya olayları (çeşitli thread'lerden)


class ViewerClient:
    """Ağ tarafı. Kendi thread'inde çalışır; geri çağrılar o thread'den gelir."""

    def __init__(self, link: str | Callable[[], object], partner_id: str, password: str,
                 callbacks: ViewerCallbacks,
                 extras_factory: Callable[..., SessionExtras] | None = None,
                 identity: dict | None = None) -> None:
        # identity: paylaşan tarafa onay sorusunda gösterilecek {"name", "id"} (şifreli gider)
        # extras_factory: pano + dosya aktarımı; None = kapalı (testler). Uygulama default_extras verir.
        self._extras_factory = extras_factory
        self.extras: SessionExtras | None = None
        # link: sunucu adresi ya da bağlantı üreten fonksiyon (LinkError fırlatabilir)
        if isinstance(link, str):
            url = link
            self._link_factory = lambda: connect(url, max_size=8 * 1024 * 1024, open_timeout=8, compression=None)
        else:
            self._link_factory = link
        self.partner_id = partner_id
        self._password = password
        self.cb = callbacks
        self._identity = dict(identity or {})
        self._ws = None
        self._channel: SecureChannel | None = None
        self._established = False  # şifreli kanaldan en az bir doğrulanmış mesaj geldi
        self._closing = threading.Event()
        self._error_reported = False
        self.remote_info: dict = {}  # auth_ok: width, height, encoder

    def start(self) -> None:
        threading.Thread(target=self._run, name="viewer-recv", daemon=True).start()

    def close(self) -> None:
        self._closing.set()
        self._close_extras()
        ws = self._ws
        if ws is not None:
            self._send_plain({"type": "unpair"})
            ws.close()

    def send(self, payload: dict) -> None:
        self._send_secure(payload)

    def _send_raw(self, data: bytes) -> None:
        self._send_secure(data)

    def _send_secure(self, payload: dict | bytes) -> None:
        """Oturum mesajı: yalnızca şifreli kanal kuruluysa gider, yoksa atılır (şifresiz asla)."""
        ws, channel = self._ws, self._channel
        if ws is None or channel is None:
            return
        try:
            channel.send(ws.send, payload)
        except ConnectionClosed:
            pass
        except SecureChannelError as exc:
            log.warning("Şifreli gönderim başarısız: %s", exc)

    def _send_plain(self, payload: dict) -> None:
        """Aracı sunucu ve el sıkışma mesajları (connect, auth, unpair)."""
        ws = self._ws
        if ws is None:
            return
        try:
            ws.send(json.dumps(payload))
        except ConnectionClosed:
            pass

    def _open_extras(self) -> None:
        if self._extras_factory is None or self.extras is not None:
            return
        try:
            self.extras = self._extras_factory(self.send, self._send_raw, self._extras_event)
        except Exception:  # pano / aktarım açılamasa da uzak masaüstü sürsün
            log.exception("Pano / dosya aktarımı başlatılamadı")

    def _extras_event(self, kind: str, info: dict) -> None:
        if self.cb.on_transfer is not None:
            self.cb.on_transfer(kind, info)

    def _close_extras(self) -> None:
        extras, self.extras = self.extras, None
        if extras is not None:
            extras.close()

    def send_input(self, payload: dict) -> None:
        self.send({"type": "input", **payload})

    def ack(self, seq: int) -> None:
        self.send({"type": "ack", "seq": seq})

    def request_keyframe(self) -> None:
        self.send({"type": "keyframe"})

    def _fail(self, message: str) -> None:
        self._error_reported = True
        self.cb.on_error(message)

    def _run(self) -> None:
        self.cb.on_status("Karşı taraf aranıyor…")
        try:
            with self._link_factory() as ws:
                self._ws = ws
                self._send_plain({"type": "connect", "id": self.partner_id})
                for message in ws:
                    if not self._handle_message(message):
                        break
        except LinkError as exc:
            if not self._closing.is_set():
                self._fail(str(exc))
        except (OSError, InvalidURI, WebSocketException, TimeoutError) as exc:
            if not self._closing.is_set():
                self._fail(f"Bağlantı kurulamadı: {exc}")
        finally:
            self._close_extras()
            self._ws = None
            channel, self._channel = self._channel, None
            if channel is not None:
                channel.close()
            self.cb.on_closed()

    def _handle_message(self, message: str | bytes) -> bool:
        """Tek bir gelen mesaj; beklenmeyen bir hata bağlantıyı düzgünce kapatır (thread sessizce ölmez)."""
        try:
            return self._handle_plain(message) if isinstance(message, str) else self._handle_secure(message)
        except Exception:
            log.exception("Gelen mesaj işlenemedi; bağlantı kapatılıyor")
            self._fail("Karşı taraftan beklenmeyen bir mesaj geldi; bağlantı kesildi.")
            return False

    def _handle_plain(self, raw: str) -> bool:
        """Şifresiz metin: aracı sunucu ve el sıkışma. False dönerse bağlantı kapatılır."""
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = None
        kind = data.get("type") if isinstance(data, dict) else None
        if kind == "peer_left":
            if not self._error_reported:
                self.cb.on_status("Karşı taraf bağlantıyı kapattı.")
            return False
        if self._channel is not None:
            if not self._established and kind in HANDSHAKE_REPLIES:
                self._fail(str(data.get("message", "Bağlantı kurulamadı.")))
                return False
            return self._security_failure(f"el sıkışmadan sonra şifresiz mesaj ({kind!r})")
        if kind == "paired":
            self.cb.on_status("Karşı tarafa ulaşıldı, doğrulanıyor…")
        elif kind == "challenge":
            return self._on_challenge(data)
        elif kind in ("error", "auth_failed", "denied"):
            self._fail(str(data.get("message", "Bağlantı kurulamadı.")))
            return False
        return True

    def _on_challenge(self, challenge: dict) -> bool:
        try:
            auth, channel = viewer_respond(self._password, challenge)
        except ProtocolVersionError as exc:
            self._fail(str(exc))
            return False
        except HandshakeError as exc:
            self._fail(f"Bağlantı kurulamadı: {exc}")
            return False
        self._channel = channel
        self._send_plain(auth)
        self.send({**self._identity, "type": "hello"})  # şifreli kanaldaki ilk mesaj
        self.cb.on_status("Şifre doğrulanıyor, karşı tarafın onayı bekleniyor…")
        return True

    def _security_failure(self, reason: str) -> bool:
        log.warning("Güvenlik denetimi başarısız, bağlantı kesiliyor: %s", reason)
        self._fail(f"Güvenlik denetimi başarısız, bağlantı kesildi: {reason}")
        return False

    def _handle_secure(self, frame: bytes) -> bool:
        channel = self._channel
        if channel is None:
            log.debug("Şifreli kanal kurulmadan ikili mesaj geldi (ör. yanlış şifreden sonra hello); yok sayıldı")
            return True
        try:
            message = channel.open_message(frame)
        except SecureChannelError as exc:
            return self._security_failure(str(exc))
        self._established = True
        if isinstance(message, bytes):
            extras = self.extras
            if extras is None or not extras.handle_bytes(message):  # dosya parçası değilse görüntü
                self.cb.on_frame(message)
            return True
        return self._dispatch(message)

    def _dispatch(self, data: dict) -> bool:
        """Şifreli kanaldan gelen, doğrulanmış JSON mesajı. False dönerse bağlantı kapatılır."""
        kind = data.get("type")
        if kind == "auth_ok":
            self.remote_info = data
            self._open_extras()  # pano + dosya aktarımı yalnızca onaydan sonra
            self.cb.on_status("Şifre doğru, karşı tarafın onayı alındı.")
            self.cb.on_ready(int(data.get("width", 0)), int(data.get("height", 0)))
        elif kind in ("error", "auth_failed", "denied"):
            self._fail(str(data.get("message", "Bağlantı kurulamadı.")))
            return False
        elif kind in ("cursor", "cursor_shape"):
            if self.cb.on_cursor is not None:
                self.cb.on_cursor(data)
        elif kind == "clipboard" or kind in FILE_TYPES:
            if self.extras is not None:
                self.extras.handle(data)
        return True


def drop_summary(files: list, folders: list) -> str:
    """Bırakılan dosyalar için kısa Türkçe durum metni."""
    parts = []
    if files:
        parts.append(f"{len(files)} dosya sıraya alındı")
    if folders:
        parts.append(f"{len(folders)} klasör atlandı (klasör gönderilemez, içindeki dosyaları seçin)")
    return " · ".join(parts) or "Bırakılan öğe yok"


def open_folder(path) -> None:
    """Klasörü Windows Gezgini'nde açar (yoksa oluşturur)."""
    import os
    from pathlib import Path

    folder = Path(path)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(folder)  # type: ignore[attr-defined]  # yalnızca Windows
    except (OSError, AttributeError) as exc:
        log.warning("Klasör açılamadı: %s", exc)


class ViewerWindow:
    """Tk penceresi. push_frame ağ thread'inden, geri kalanı Tk ana thread'inden çağrılır."""

    def __init__(self, root, client: ViewerClient, on_close: Callable[[], None],
                 schedule: Callable[[Callable[[], None]], None]) -> None:
        import tkinter as tk

        self._client = client
        self._on_close = on_close
        self._schedule = schedule  # Tk ana thread'inde çalıştır
        info = client.remote_info
        self._remote_size = (max(int(info.get("width", 0)), 1), max(int(info.get("height", 0)), 1))
        self._encoder_label = str(info.get("encoder", ""))
        self.top = tk.Toplevel(root)
        self.top.title(f"Uzak masaüstü — {client.partner_id}")
        self.top.geometry("1280x760")
        self.top.configure(bg="#111")
        self.top.protocol("WM_DELETE_WINDOW", self.close)

        bar = tk.Frame(self.top, bg=BAR_BG)
        bar.pack(fill="x")
        tk.Label(bar, text=f"Bağlı: {client.partner_id}", fg="white", bg=BAR_BG).pack(side="left", padx=10, pady=4)
        self._stats_var = tk.StringVar(value="Görüntü bekleniyor…")
        tk.Label(bar, textvariable=self._stats_var, fg="#9fb3c8", bg=BAR_BG).pack(side="left", padx=14)
        tk.Button(bar, text="Bağlantıyı kes", command=self.close).pack(side="right", padx=8, pady=3)
        tk.Button(bar, text="Alınan dosyalar", command=self._open_downloads).pack(side="right", padx=2, pady=3)
        tk.Button(bar, text="📁 Dosya gönder", command=self._choose_files).pack(side="right", padx=2, pady=3)
        self._cancel_btn = tk.Button(bar, text="✕ İptal", command=self._cancel_transfers, state="disabled")
        self._cancel_btn.pack(side="right", padx=2, pady=3)
        # Aktarım durumu kendi satırında: üst çubukta düğmelerle yan yana sığmıyor, kesiliyordu
        status_row = tk.Frame(self.top, bg=STATUS_BG)
        status_row.pack(fill="x")
        self._transfer_var = tk.StringVar(value="Pano paylaşımı açık · dosyaları buraya sürükleyin ya da 📁")
        tk.Label(status_row, textvariable=self._transfer_var, fg="#d8e2ec", bg=STATUS_BG,
                 anchor="w").pack(side="left", padx=10, pady=1)

        # Uzak imleç görüntünün üstüne çizilir; yerel imleç küçük bir nokta olur (iki ok üst üste binmesin)
        self.canvas = tk.Canvas(self.top, bg="#111", highlightthickness=0, cursor="dot")
        self.canvas.pack(fill="both", expand=True)
        self._image_id = self.canvas.create_image(0, 0, anchor="nw")
        self._cursor_id = self.canvas.create_image(0, 0, anchor="nw", state="hidden")  # görüntünün üstünde
        self._cursor_shapes: dict[int, tuple] = {}   # id → (PIL RGBA, hx, hy)
        self._cursor_photos: dict[tuple, object] = {}  # (id, ölçek) → PhotoImage
        self._cursor_state: dict | None = None
        self._cursor_pending = False
        self._photo = None
        self._view = (0, 0, 1, 1)  # offset_x, offset_y, width, height
        self._latest = None
        self._render_pending = False
        self._rendered = 0
        self._stats_at = time.monotonic()
        self._stats_bytes = 0
        self._last_motion = 0.0
        self._down_keys: dict[str, dict] = {}
        self._closed = False
        self._receiver = VideoReceiver(client.request_keyframe)
        self._bind_input()
        self.canvas.focus_set()
        client.request_keyframe()  # pencere açılmadan gelen kareler atlandı: tam kareyle başla
        self._drop = DropTarget(self.top, self._on_drop)  # pencereye bırakılan dosyalar karşıya gider
        self._refresh_cancel()

    # ---- görüntü
    def push_frame(self, data: bytes) -> None:
        """Ağ thread'inden: çöz, onayla, en son görüntüyü sakla, çizimi sıraya al."""
        seq, image = self._receiver.feed(data)
        if seq is not None:
            self._client.ack(seq)
        if image is None or self._closed:
            return
        self._latest = image
        if not self._render_pending:  # Tk kuyruğu kareyle dolmasın: en fazla bir çizim bekler
            self._render_pending = True
            self._schedule(self.render_latest)

    def _fit_size(self) -> tuple[int, int, int, int]:
        """Pencereye sığan, oranı korunmuş boyut ve ortalama ofseti."""
        cw, ch = max(self.canvas.winfo_width(), 2), max(self.canvas.winfo_height(), 2)
        rw, rh = self._remote_size
        scale = min(cw / rw, ch / rh)
        w, h = max(int(rw * scale) // 2 * 2, 2), max(int(rh * scale) // 2 * 2, 2)
        return w, h, (cw - w) // 2, (ch - h) // 2

    def render_latest(self) -> None:
        from PIL import Image, ImageTk

        self._render_pending = False
        image, self._latest = self._latest, None
        if image is None or self._closed:
            return
        w, h, ox, oy = self._fit_size()
        self._receiver.set_target_size((w, h))  # sonraki kareler çözücüde bu boyuta ölçeklenir
        if image.size != (w, h):  # yalnızca pencere boyutu değiştiğinde
            image = image.resize((w, h), Image.BILINEAR)
        if self._photo is not None and (self._photo.width(), self._photo.height()) == (w, h):
            self._photo.paste(image)  # yeni nesne yaratmaktan hızlı
        else:
            self._photo = ImageTk.PhotoImage(image)
            self.canvas.itemconfigure(self._image_id, image=self._photo)
        self.canvas.coords(self._image_id, ox, oy)
        if self._view != (ox, oy, w, h):
            self._view = (ox, oy, w, h)
            self._place_cursor()  # pencere boyutu değişti: imleç yeni ölçeğe
        self._rendered += 1
        self._update_stats()

    # ---- pano + dosya aktarımı
    def _choose_files(self) -> None:
        from tkinter import filedialog, messagebox

        extras = self._client.extras
        if extras is None:
            messagebox.showinfo("Dosya gönder", "Dosya aktarımı bu bağlantıda kullanılamıyor.", parent=self.top)
            return
        paths = filedialog.askopenfilenames(parent=self.top, title="Karşıya gönderilecek dosyalar")
        self.canvas.focus_set()  # klavye yeniden uzak ekrana gitsin
        if paths:
            extras.send_files(list(paths))
            self._transfer_var.set(f"{len(paths)} dosya sıraya alındı…")

    def _on_drop(self, files: list, folders: list) -> None:
        """Tk ana thread'inden: pencereye bırakılan dosyaları gönder (klasörler atlanır)."""
        extras = self._client.extras
        if extras is None:
            self._transfer_var.set("Dosya aktarımı bu bağlantıda kullanılamıyor.")
            return
        self._transfer_var.set(drop_summary(files, folders))
        if files:
            extras.send_files(files)
        self._refresh_cancel()

    def _cancel_transfers(self) -> None:
        extras = self._client.extras
        if extras is not None:
            extras.cancel_transfers()
            self._transfer_var.set("İptal ediliyor…")
        self.canvas.focus_set()

    def _refresh_cancel(self) -> None:
        """İptal düğmesi yalnızca bir aktarım sürerken etkin (yarım saniyede bir bakılır)."""
        if self._closed:
            return
        extras = self._client.extras
        active = extras is not None and extras.transfer_active
        self._cancel_btn.configure(state="normal" if active else "disabled")
        self.top.after(CANCEL_REFRESH_MS, self._refresh_cancel)

    def _open_downloads(self) -> None:
        extras = self._client.extras
        if extras is not None:
            open_folder(extras.download_dir)
        self.canvas.focus_set()

    def show_transfer(self, kind: str, info: dict) -> None:
        """Tk ana thread'inden: pano / dosya olayını üst çubukta göster."""
        text = describe(kind, info)
        if text and not self._closed:
            self._transfer_var.set(text)

    # ---- uzak imleç
    def push_cursor(self, message: dict) -> None:
        """Ağ thread'inden: şekli çöz ve sakla ya da konumu güncelle; çizimi sıraya al."""
        if self._closed:
            return
        if message.get("type") == "cursor_shape":
            shape_id, decoded = message.get("id"), decode_shape(message)
            if isinstance(shape_id, int) and decoded is not None:
                if len(self._cursor_shapes) >= MAX_CACHED_SHAPES:
                    self._cursor_shapes.clear()  # sınırsız büyümesin; gerekenler yeniden istenir
                self._cursor_shapes[shape_id] = decoded
            return
        if not valid_position(message):
            return
        self._cursor_state = message
        if not self._cursor_pending:
            self._cursor_pending = True
            self._schedule(self._place_cursor)

    def _cursor_photo(self, shape_id: int, scale: float):
        from PIL import Image, ImageTk

        key = (shape_id, round(scale, 2))
        photo = self._cursor_photos.get(key)
        if photo is None:
            image = self._cursor_shapes[shape_id][0]
            size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
            if size != image.size:
                image = image.resize(size, Image.LANCZOS)
            if len(self._cursor_photos) >= MAX_CACHED_SHAPES:
                self._cursor_photos.clear()
            photo = self._cursor_photos[key] = ImageTk.PhotoImage(image)
        return photo

    def _place_cursor(self) -> None:
        """Tk ana thread'inden: imleci görüntüyle aynı ölçekte, sıcak noktası doğru yere gelecek şekilde çiz."""
        self._cursor_pending = False
        state = self._cursor_state
        if self._closed or state is None:
            return
        shape = self._cursor_shapes.get(state["id"])
        if not state["visible"] or shape is None or self._photo is None:
            self.canvas.itemconfigure(self._cursor_id, state="hidden")
            return
        ox, oy, w, h = self._view
        # Görüntü küçültülse de imleç gerçek boyutunda kalır (küçülünce seçilmiyordu); büyütmede ölçeklenir
        scale = max(w / self._remote_size[0], 1.0)
        _image, hot_x, hot_y = shape
        x = ox + state["x"] * (w - 1) - hot_x * scale
        y = oy + state["y"] * (h - 1) - hot_y * scale
        self.canvas.itemconfigure(self._cursor_id, image=self._cursor_photo(state["id"], scale), state="normal")
        self.canvas.coords(self._cursor_id, round(x), round(y))
        self.canvas.tag_raise(self._cursor_id)

    def _update_stats(self) -> None:
        now = time.monotonic()
        elapsed = now - self._stats_at
        if elapsed < STATS_INTERVAL_S:
            return
        received = self._receiver.bytes_received
        mbit = (received - self._stats_bytes) * 8 / elapsed / 1e6
        fps = self._rendered / elapsed
        self._stats_var.set(f"{fps:.0f} fps · {mbit:.1f} Mbit/s · {self._encoder_label}")
        self._stats_at, self._stats_bytes, self._rendered = now, received, 0

    # ---- girdi
    def _bind_input(self) -> None:
        c = self.canvas
        c.bind("<Motion>", self._on_motion)
        for num in TK_BUTTONS:
            c.bind(f"<ButtonPress-{num}>", lambda e, n=num: self._on_button(e, n, True))
            c.bind(f"<ButtonRelease-{num}>", lambda e, n=num: self._on_button(e, n, False))
        c.bind("<MouseWheel>", self._on_wheel)
        c.bind("<KeyPress>", lambda e: self._on_key(e, True))
        c.bind("<KeyRelease>", lambda e: self._on_key(e, False))

    def _normalize(self, x: int, y: int) -> tuple[float, float] | None:
        ox, oy, w, h = self._view
        nx, ny = (x - ox) / w, (y - oy) / h
        if 0.0 <= nx <= 1.0 and 0.0 <= ny <= 1.0:
            return nx, ny
        return None

    def _on_motion(self, event) -> None:
        now = time.monotonic()
        if now - self._last_motion < MOTION_INTERVAL_S:
            return
        self._last_motion = now
        point = self._normalize(event.x, event.y)
        if point:
            self._client.send_input({"kind": "move", "x": point[0], "y": point[1]})

    def _on_button(self, event, num: int, down: bool) -> str:
        self.canvas.focus_set()
        point = self._normalize(event.x, event.y)
        if point:
            self._client.send_input({"kind": "move", "x": point[0], "y": point[1]})
        if point or not down:
            self._client.send_input({"kind": "button", "button": TK_BUTTONS[num], "down": down})
        return "break"

    def _on_wheel(self, event) -> str:
        steps = int(event.delta / WHEEL_STEP) or (1 if event.delta > 0 else -1)
        self._client.send_input({"kind": "scroll", "dy": steps})
        return "break"

    def _on_key(self, event, down: bool) -> str:
        if down:
            token = key_token(event.keysym, event.char)
            if token is None:
                return "break"
            self._down_keys[event.keysym] = token
        else:
            token = self._down_keys.pop(event.keysym, None) or key_token(event.keysym, event.char)
            if token is None:
                return "break"
        self._client.send_input({"kind": "key", "token": token, "down": down})
        return "break"

    # ---- kapanış
    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for token in self._down_keys.values():
            self._client.send_input({"kind": "key", "token": token, "down": False})
        self._down_keys.clear()
        self._client.close()
        self._drop.detach()  # pencere işleyicisini pencere yok edilmeden önce geri koy
        self.top.destroy()
        self._on_close()
