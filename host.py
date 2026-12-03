"""Paylaşan taraf: ekranı gönderir, gelen fare/klavye olaylarını uygular.

Güvenlik: karşı taraf önce şifreyi (HMAC ile) kanıtlamalı, ardından bu
bilgisayardaki kullanıcı bağlantıyı açıkça onaylamalıdır. Onaydan önce
hiçbir görüntü gönderilmez, hiçbir girdi uygulanmaz.
"""
from __future__ import annotations

import io
import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from websockets.exceptions import ConnectionClosed, InvalidURI, WebSocketException
from websockets.sync.client import connect

from common import is_valid_token, new_nonce, new_password, verify_mac

log = logging.getLogger("host")

MAX_FRAME_WIDTH = 1600
JPEG_QUALITY = 60
ACK_TIMEOUT_S = 2.0
IDLE_SLEEP_S = 0.08
MAX_AUTH_FAILURES = 5
MAX_SCROLL = 10
MOUSE_BUTTONS = ("left", "right", "middle")


@dataclass(frozen=True)
class Monitor:
    left: int
    top: int
    width: int
    height: int


class Capture(Protocol):
    monitor: Monitor

    def grab_jpeg(self) -> bytes: ...
    def close(self) -> None: ...


class Injector(Protocol):
    def mouse_move(self, nx: float, ny: float) -> None: ...
    def mouse_button(self, button: str, down: bool) -> None: ...
    def scroll(self, dy: int) -> None: ...
    def key(self, token: dict, down: bool) -> None: ...
    def release_all(self) -> None: ...


# ---------------------------------------------------------------- gerçek uygulamalar
class ScreenCapture:
    """Birincil ekranı JPEG olarak yakalar. Yakalayan thread'de oluşturulmalı."""

    def __init__(self) -> None:
        import mss

        self._sct = mss.mss()
        raw = self._sct.monitors[1]
        self.monitor = Monitor(raw["left"], raw["top"], raw["width"], raw["height"])

    def grab_jpeg(self) -> bytes:
        from PIL import Image

        shot = self._sct.grab(self._sct.monitors[1])
        image = Image.frombytes("RGB", shot.size, shot.rgb)
        if image.width > MAX_FRAME_WIDTH:
            ratio = MAX_FRAME_WIDTH / image.width
            image = image.resize((MAX_FRAME_WIDTH, int(image.height * ratio)), Image.BILINEAR)
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=JPEG_QUALITY)
        return buffer.getvalue()

    def close(self) -> None:
        self._sct.close()


class InputInjector:
    def __init__(self, monitor: Monitor) -> None:
        from pynput import keyboard, mouse

        self._kb_mod = keyboard
        self._mouse_mod = mouse
        self._kb = keyboard.Controller()
        self._mouse = mouse.Controller()
        self._monitor = monitor
        self._pressed_keys: set = set()
        self._pressed_buttons: set = set()

    def mouse_move(self, nx: float, ny: float) -> None:
        m = self._monitor
        self._mouse.position = (m.left + int(nx * (m.width - 1)), m.top + int(ny * (m.height - 1)))

    def mouse_button(self, button: str, down: bool) -> None:
        btn = getattr(self._mouse_mod.Button, button)
        if down:
            self._mouse.press(btn)
            self._pressed_buttons.add(btn)
        else:
            self._mouse.release(btn)
            self._pressed_buttons.discard(btn)

    def scroll(self, dy: int) -> None:
        self._mouse.scroll(0, dy)

    def key(self, token: dict, down: bool) -> None:
        if "k" in token:
            key = getattr(self._kb_mod.Key, token["k"], None)
            if key is None:
                return
        else:
            key = self._kb_mod.KeyCode.from_char(token["c"])
        if down:
            self._kb.press(key)
            self._pressed_keys.add(key)
        else:
            self._kb.release(key)
            self._pressed_keys.discard(key)

    def release_all(self) -> None:
        for key in list(self._pressed_keys):
            self._kb.release(key)
        for btn in list(self._pressed_buttons):
            self._mouse.release(btn)
        self._pressed_keys.clear()
        self._pressed_buttons.clear()


# ---------------------------------------------------------------- oturum
@dataclass
class HostCallbacks:
    on_status: Callable[[str], None]
    on_registered: Callable[[str], None]
    on_password: Callable[[str], None]
    on_session: Callable[[bool], None]
    # ask_consent(reply) -> kullanıcıya sorar, cevabı reply(True/False) ile verir
    ask_consent: Callable[[Callable[[bool], None]], None]


class PasswordBox:
    """Ofis içi ve internet kanallarının ortak kullandığı şifre."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._value = new_password()
        self.listeners: list[Callable[[str], None]] = []

    @property
    def value(self) -> str:
        return self._value

    def regenerate(self) -> str:
        with self._lock:
            self._value = new_password()
        for listener in list(self.listeners):
            listener(self._value)
        return self._value


LinkFactory = Callable[[], object]  # with/send/iterasyon/close destekleyen bağlantı döner


def websocket_link(server_url: str) -> LinkFactory:
    return lambda: connect(server_url, max_size=8 * 1024 * 1024, open_timeout=8)


def _clamp01(value: object) -> float | None:
    if not isinstance(value, (int, float)):
        return None
    return min(1.0, max(0.0, float(value)))


class HostSession:
    IDLE, CHALLENGED, AWAITING_CONSENT, STREAMING = "idle", "challenged", "consent", "streaming"

    def __init__(
        self,
        link: str | LinkFactory,
        callbacks: HostCallbacks,
        capture_factory: Callable[[], Capture] = ScreenCapture,
        injector_factory: Callable[[Monitor], Injector] = InputInjector,
        password_box: PasswordBox | None = None,
        busy_lock: threading.Lock | None = None,
        machine_id: str = "",
        name: str = "",
    ) -> None:
        self._link_factory = websocket_link(link) if isinstance(link, str) else link
        self.cb = callbacks
        self.name = name
        self.machine_id = machine_id
        self._password_box = password_box or PasswordBox()
        self._password_box.listeners.append(self.cb.on_password)
        # Aynı anda tek oturum: ofis içi ve internet kanalları bu kilidi paylaşır
        self._busy = busy_lock or threading.Lock()
        self._holding_busy = False
        self._capture_factory = capture_factory
        self._injector_factory = injector_factory
        self._lock = threading.Lock()
        self._state = self.IDLE
        self._nonce = ""
        self._failures = 0
        self._generation = 0
        self._ack = threading.Event()
        self._ws = None
        self._injector: Injector | None = None
        self._stopped = threading.Event()

    # ---- yaşam döngüsü
    def start(self) -> None:
        threading.Thread(target=self._run, name="host-recv", daemon=True).start()

    def stop(self) -> None:
        self._stopped.set()
        self._end_session(notify_relay=True)
        if self._ws is not None:
            self._ws.close()

    def end_current_session(self) -> None:
        self._end_session(notify_relay=True)

    @property
    def password(self) -> str:
        return self._password_box.value

    def regenerate_password(self) -> None:
        self._password_box.regenerate()

    def _release_busy(self) -> None:
        if self._holding_busy:
            self._holding_busy = False
            self._busy.release()

    # ---- ağ
    def _send(self, payload: dict | bytes) -> None:
        ws = self._ws
        if ws is None:
            return
        try:
            ws.send(payload if isinstance(payload, bytes) else json.dumps(payload))
        except ConnectionClosed:
            log.info("Gönderim sırasında bağlantı kapandı")

    def _run(self) -> None:
        self.cb.on_password(self.password)
        try:
            with self._link_factory() as ws:
                self._ws = ws
                self._send({"type": "register", "id": self.machine_id})
                for message in ws:
                    if isinstance(message, str):
                        self._handle(message)
        except (OSError, InvalidURI, WebSocketException, TimeoutError) as exc:
            log.warning("Host bağlantı hatası (%s): %s", self.name, exc)
        finally:
            self._end_session(notify_relay=False)
            self._ws = None
            if not self._stopped.is_set():
                self.cb.on_registered("")

    def _handle(self, raw: str) -> None:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return
        if not isinstance(data, dict):
            return
        kind = data.get("type")
        if kind == "registered":
            self.cb.on_registered(str(data.get("id", "")))
        elif kind == "peer_joined":
            self._on_peer_joined()
        elif kind == "auth":
            self._on_auth(data.get("mac"))
        elif kind == "peer_left":
            self._end_session(notify_relay=False)
        elif kind == "ack":
            self._ack.set()
        elif kind == "input":
            self._on_input(data)

    # ---- kimlik doğrulama ve onay
    def _on_peer_joined(self) -> None:
        if not self._holding_busy and not self._busy.acquire(blocking=False):
            self._send({"type": "error", "message": "Karşı taraf şu an meşgul."})
            self._send({"type": "unpair"})
            return
        self._holding_busy = True
        with self._lock:
            self._state = self.CHALLENGED
            self._nonce = new_nonce()
            nonce = self._nonce
        self.cb.on_status("Bağlantı isteği geldi, şifre kontrol ediliyor…")
        self._send({"type": "challenge", "nonce": nonce})

    def _on_auth(self, mac: object) -> None:
        with self._lock:
            if self._state != self.CHALLENGED:
                return
            ok = verify_mac(self.password, self._nonce, mac)
            self._nonce = ""
            self._state = self.AWAITING_CONSENT if ok else self.IDLE
            if not ok:
                self._failures += 1
            too_many = self._failures >= MAX_AUTH_FAILURES
            generation = self._generation
        if not ok:
            self._release_busy()
            self._send({"type": "auth_failed", "message": "Şifre yanlış."})
            self._send({"type": "unpair"})
            self.cb.on_status("Yanlış şifreyle bağlanma denemesi reddedildi.")
            if too_many:
                self._failures = 0
                self.regenerate_password()
                self.cb.on_status("Çok fazla hatalı deneme: şifre yenilendi.")
            return
        self.cb.on_status("Şifre doğru. Onayınız bekleniyor…")
        self.cb.ask_consent(lambda accepted: self._on_consent(accepted, generation))

    def _on_consent(self, accepted: bool, generation: int) -> None:
        with self._lock:
            if self._state != self.AWAITING_CONSENT or generation != self._generation:
                return
            self._state = self.STREAMING if accepted else self.IDLE
        if not accepted:
            self._release_busy()
            self._send({"type": "denied", "message": "Karşı taraf bağlantıyı reddetti."})
            self._send({"type": "unpair"})
            self.cb.on_status("Bağlantı reddedildi.")
            return
        self._failures = 0
        threading.Thread(target=self._stream, args=(generation,), name="host-stream", daemon=True).start()

    def _is_live(self, generation: int) -> bool:
        return self._state == self.STREAMING and generation == self._generation and not self._stopped.is_set()

    # ---- görüntü akışı
    def _stream(self, generation: int) -> None:
        try:
            capture = self._capture_factory()
        except Exception as exc:  # mss/ekran erişimi hatası
            log.exception("Ekran yakalama başlatılamadı")
            self.cb.on_status(f"Ekran yakalanamadı: {exc}")
            self._end_session(notify_relay=True)
            return
        try:
            self._injector = self._injector_factory(capture.monitor)
            mon = capture.monitor
            self._send({"type": "auth_ok", "width": mon.width, "height": mon.height})
            self.cb.on_session(True)
            self.cb.on_status("Bağlı: ekranınız karşı tarafça görüntüleniyor.")
            last = b""
            while self._is_live(generation):
                frame = capture.grab_jpeg()
                if frame == last:
                    time.sleep(IDLE_SLEEP_S)
                    continue
                last = frame
                self._ack.clear()
                self._send(frame)
                self._ack.wait(ACK_TIMEOUT_S)
        except Exception:
            log.exception("Görüntü akışı hatası")
            self._end_session(notify_relay=True)
        finally:
            capture.close()

    # ---- girdi
    def _on_input(self, data: dict) -> None:
        injector = self._injector
        if self._state != self.STREAMING or injector is None:
            return  # onaydan önce hiçbir girdi uygulanmaz
        try:
            self._apply_input(injector, data)
        except Exception:
            log.exception("Girdi uygulanamadı: %s", data.get("kind"))

    @staticmethod
    def _apply_input(injector: Injector, data: dict) -> None:
        kind = data.get("kind")
        if kind == "move":
            nx, ny = _clamp01(data.get("x")), _clamp01(data.get("y"))
            if nx is not None and ny is not None:
                injector.mouse_move(nx, ny)
        elif kind == "button":
            if data.get("button") in MOUSE_BUTTONS:
                injector.mouse_button(data["button"], bool(data.get("down")))
        elif kind == "scroll":
            dy = data.get("dy")
            if isinstance(dy, int):
                injector.scroll(max(-MAX_SCROLL, min(MAX_SCROLL, dy)))
        elif kind == "key":
            token = data.get("token")
            if is_valid_token(token):
                injector.key(token, bool(data.get("down")))

    # ---- oturum sonu
    def _end_session(self, notify_relay: bool) -> None:
        with self._lock:
            was_active = self._state != self.IDLE
            self._state = self.IDLE
            self._generation += 1
            injector, self._injector = self._injector, None
        self._release_busy()
        self._ack.set()
        if injector is not None:
            try:
                injector.release_all()
            except Exception:
                log.exception("Basılı tuşlar bırakılamadı")
        if was_active:
            if notify_relay:
                self._send({"type": "unpair"})
            self.cb.on_session(False)
            if not self._stopped.is_set():
                self.cb.on_status("Oturum sona erdi. Yeni bağlantı bekleniyor.")
