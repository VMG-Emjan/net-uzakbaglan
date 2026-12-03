"""Bağlanan taraf: uzak ekranı gösterir, fare/klavye olaylarını gönderir."""
from __future__ import annotations

import io
import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable

from websockets.exceptions import ConnectionClosed, InvalidURI, WebSocketException
from websockets.sync.client import connect

from common import LinkError, auth_mac, key_token

log = logging.getLogger("viewer")

MOTION_INTERVAL_S = 0.025
WHEEL_STEP = 120
TK_BUTTONS = {1: "left", 2: "middle", 3: "right"}


@dataclass
class ViewerCallbacks:
    on_status: Callable[[str], None]
    on_ready: Callable[[int, int], None]
    on_frame: Callable[[bytes], None]
    on_error: Callable[[str], None]
    on_closed: Callable[[], None]


class ViewerClient:
    """Ağ tarafı. Kendi thread'inde çalışır; geri çağrılar o thread'den gelir."""

    def __init__(self, link: str | Callable[[], object], partner_id: str, password: str,
                 callbacks: ViewerCallbacks) -> None:
        # link: sunucu adresi ya da bağlantı üreten fonksiyon (LinkError fırlatabilir)
        if isinstance(link, str):
            url = link
            self._link_factory = lambda: connect(url, max_size=8 * 1024 * 1024, open_timeout=8)
        else:
            self._link_factory = link
        self.partner_id = partner_id
        self._password = password
        self.cb = callbacks
        self._ws = None
        self._closing = threading.Event()
        self._error_reported = False

    def start(self) -> None:
        threading.Thread(target=self._run, name="viewer-recv", daemon=True).start()

    def close(self) -> None:
        self._closing.set()
        ws = self._ws
        if ws is not None:
            try:
                ws.send(json.dumps({"type": "unpair"}))
            except ConnectionClosed:
                pass
            ws.close()

    def send(self, payload: dict) -> None:
        ws = self._ws
        if ws is None:
            return
        try:
            ws.send(json.dumps(payload))
        except ConnectionClosed:
            pass

    def send_input(self, payload: dict) -> None:
        self.send({"type": "input", **payload})

    def ack(self) -> None:
        self.send({"type": "ack"})

    def _fail(self, message: str) -> None:
        self._error_reported = True
        self.cb.on_error(message)

    def _run(self) -> None:
        self.cb.on_status("Karşı taraf aranıyor…")
        try:
            with self._link_factory() as ws:
                self._ws = ws
                ws.send(json.dumps({"type": "connect", "id": self.partner_id}))
                for message in ws:
                    if isinstance(message, bytes):
                        self.cb.on_frame(message)
                    elif not self._handle(message):
                        break
        except LinkError as exc:
            if not self._closing.is_set():
                self._fail(str(exc))
        except (OSError, InvalidURI, WebSocketException, TimeoutError) as exc:
            if not self._closing.is_set():
                self._fail(f"Bağlantı kurulamadı: {exc}")
        finally:
            self._ws = None
            self.cb.on_closed()

    def _handle(self, raw: str) -> bool:
        """False dönerse bağlantı kapatılır."""
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return True
        if not isinstance(data, dict):
            return True
        kind = data.get("type")
        if kind == "paired":
            self.cb.on_status("Karşı tarafa ulaşıldı, doğrulanıyor…")
        elif kind == "challenge":
            nonce = str(data.get("nonce", ""))
            self.send({"type": "auth", "mac": auth_mac(self._password, nonce)})
        elif kind == "auth_ok":
            self.cb.on_status("Şifre doğru, karşı tarafın onayı alındı.")
            self.cb.on_ready(int(data.get("width", 0)), int(data.get("height", 0)))
        elif kind in ("error", "auth_failed", "denied"):
            self._fail(str(data.get("message", "Bağlantı kurulamadı.")))
            return False
        elif kind == "peer_left":
            if not self._error_reported:
                self.cb.on_status("Karşı taraf bağlantıyı kapattı.")
            return False
        return True


class ViewerWindow:
    """Tk penceresi. Yalnızca Tk ana thread'inden kullanılmalı."""

    def __init__(self, root, client: ViewerClient, on_close: Callable[[], None]) -> None:
        import tkinter as tk

        self._client = client
        self._on_close = on_close
        self.top = tk.Toplevel(root)
        self.top.title(f"Uzak masaüstü — {client.partner_id}")
        self.top.geometry("1280x760")
        self.top.configure(bg="#111")
        self.top.protocol("WM_DELETE_WINDOW", self.close)

        bar = tk.Frame(self.top, bg="#1d2a3a")
        bar.pack(fill="x")
        tk.Label(bar, text=f"Bağlı: {client.partner_id}", fg="white", bg="#1d2a3a").pack(side="left", padx=10, pady=4)
        tk.Button(bar, text="Bağlantıyı kes", command=self.close).pack(side="right", padx=8, pady=3)

        self.canvas = tk.Canvas(self.top, bg="#111", highlightthickness=0, cursor="arrow")
        self.canvas.pack(fill="both", expand=True)
        self._image_id = self.canvas.create_image(0, 0, anchor="nw")
        self._photo = None
        self._view = (0, 0, 1, 1)  # offset_x, offset_y, width, height
        self._latest = None
        self._render_pending = False
        self._last_motion = 0.0
        self._down_keys: dict[str, dict] = {}
        self._closed = False
        self._bind_input()
        self.canvas.focus_set()

    # ---- görüntü
    def push_frame(self, jpeg: bytes) -> None:
        """Ağ thread'inden çağrılır: çözümle, en sonuncuyu sakla."""
        from PIL import Image

        try:
            image = Image.open(io.BytesIO(jpeg))
            image.load()
        except Exception:
            log.warning("Bozuk kare atlandı")
            self._client.ack()
            return
        self._latest = image

    def render_latest(self) -> None:
        from PIL import Image, ImageTk

        image, self._latest = self._latest, None
        if image is None or self._closed:
            return
        cw, ch = max(self.canvas.winfo_width(), 1), max(self.canvas.winfo_height(), 1)
        scale = min(cw / image.width, ch / image.height)
        w, h = max(int(image.width * scale), 1), max(int(image.height * scale), 1)
        if (w, h) != image.size:
            image = image.resize((w, h), Image.BILINEAR)
        ox, oy = (cw - w) // 2, (ch - h) // 2
        self._photo = ImageTk.PhotoImage(image)
        self.canvas.itemconfigure(self._image_id, image=self._photo)
        self.canvas.coords(self._image_id, ox, oy)
        self._view = (ox, oy, w, h)
        self._client.ack()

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
        self.top.destroy()
        self._on_close()
