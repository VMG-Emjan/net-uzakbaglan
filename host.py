"""Paylaşan taraf: ekranı gönderir, gelen fare/klavye olaylarını uygular.

Güvenlik: karşı taraf önce şifreyi (HMAC ile) kanıtlamalı, ardından bu
bilgisayardaki kullanıcı bağlantıyı açıkça onaylamalıdır. Onaydan önce
hiçbir görüntü gönderilmez, hiçbir girdi uygulanmaz.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from websockets.exceptions import ConnectionClosed, InvalidURI, WebSocketException
from websockets.sync.client import connect

from common import is_valid_token, new_nonce, new_password, verify_mac
from cursor import default_tracker
from extras import SessionExtras, describe
from transfer import FILE_TYPES
from video import TARGET_FPS, Monitor, RateController, ScreenVideoSource, SendWindow, pack_frame

log = logging.getLogger("host")

FRAME_INTERVAL_S = 1.0 / TARGET_FPS
MAX_IN_FLIGHT = 4      # aynı anda yolda olabilecek kare; ~130 ms gidiş-dönüşe kadar 30 fps'i korur
SLOT_WAIT_S = 0.25     # pencere doluyken oturumun hâlâ sürdüğünü bu aralıkla denetle
MAX_AUTH_FAILURES = 5
MAX_SCROLL = 10
MOUSE_BUTTONS = ("left", "right", "middle")


class VideoSource(Protocol):
    """Ekranı yakalayıp kodlayan kaynak (gerçeği: video.ScreenVideoSource)."""

    monitor: Monitor
    label: str

    def next_packet(self, force_keyframe: bool) -> tuple[bytes, bool] | None: ...
    def set_bitrate(self, bitrate: int) -> None: ...
    def close(self) -> None: ...


class Injector(Protocol):
    def mouse_move(self, nx: float, ny: float) -> None: ...
    def mouse_button(self, button: str, down: bool) -> None: ...
    def scroll(self, dy: int) -> None: ...
    def key(self, token: dict, down: bool) -> None: ...
    def release_all(self) -> None: ...


# ---------------------------------------------------------------- gerçek uygulamalar
def default_video_source() -> VideoSource:
    return ScreenVideoSource(RateController().bitrate)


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
    # pano / dosya olayları: (tür, bilgi) — "progress", "sent", "received", "failed", "clipboard_in/out"
    on_transfer: Callable[[str, dict], None] | None = None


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
        capture_factory: Callable[[], VideoSource] = default_video_source,
        injector_factory: Callable[[Monitor], Injector] = InputInjector,
        cursor_factory: Callable[[Monitor], object] | None = default_tracker,
        # pano + dosya aktarımı; None = kapalı (testler). Uygulama extras.default_extras verir.
        extras_factory: Callable[..., SessionExtras] | None = None,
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
        self._window: SendWindow | None = None
        self._force_key = threading.Event()
        self._cursor_factory = cursor_factory
        self._cursor_reset = threading.Event()  # izleyici penceresi yenilendi: imleç şekillerini yeniden yolla
        self._extras_factory = extras_factory
        self._extras: SessionExtras | None = None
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
                    else:
                        self._handle_binary(message)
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
        if kind == "clipboard" or kind in FILE_TYPES:
            extras = self._extras
            if extras is not None and self._state == self.STREAMING:  # yalnızca onaylı oturumda
                extras.handle(data)
            return
        if kind == "registered":
            self.cb.on_registered(str(data.get("id", "")))
        elif kind == "peer_joined":
            self._on_peer_joined()
        elif kind == "auth":
            self._on_auth(data.get("mac"))
        elif kind == "peer_left":
            self._end_session(notify_relay=False)
        elif kind == "ack":
            window, seq = self._window, data.get("seq")
            if window is not None and isinstance(seq, int):
                window.acked(seq)
        elif kind == "keyframe":
            self._force_key.set()
            self._cursor_reset.set()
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
            source = self._capture_factory()
        except Exception as exc:  # ekran / kodlayıcı açılamadı
            log.exception("Görüntü kaynağı başlatılamadı")
            self.cb.on_status(f"Ekran yakalanamadı: {exc}")
            self._end_session(notify_relay=True)
            return
        window = SendWindow(MAX_IN_FLIGHT)
        self._window = window
        try:
            self._injector = self._injector_factory(source.monitor)
            mon = source.monitor
            self._send({"type": "auth_ok", "width": mon.width, "height": mon.height,
                        "encoder": source.label})
            self.cb.on_session(True)
            self.cb.on_status("Bağlı: ekranınız karşı tarafça görüntüleniyor.")
            self._extras = self._open_extras()
            self._force_key.set()
            self._stream_loop(source, window, RateController(), generation, self._open_cursor(mon))
        except Exception:
            log.exception("Görüntü akışı hatası")
            self._end_session(notify_relay=True)
        finally:
            window.close()
            if self._window is window:
                self._window = None
            source.close()

    # ---- pano + dosya aktarımı
    def _open_extras(self) -> SessionExtras | None:
        if self._extras_factory is None:
            return None
        try:
            return self._extras_factory(self._send, self._send, self._extras_event)
        except Exception:  # pano / aktarım açılamasa da ekran paylaşımı sürsün
            log.exception("Pano / dosya aktarımı başlatılamadı")
            return None

    def _extras_event(self, kind: str, info: dict) -> None:
        text = describe(kind, info)
        if text:
            self.cb.on_status(text)
        if self.cb.on_transfer is not None:
            self.cb.on_transfer(kind, info)

    def _handle_binary(self, data: bytes) -> None:
        extras = self._extras
        if extras is not None and self._state == self.STREAMING:
            extras.handle_bytes(data)

    @property
    def can_send_files(self) -> bool:
        return self._extras is not None and self._state == self.STREAMING

    @property
    def transfer_active(self) -> bool:
        extras = self._extras
        return extras is not None and extras.transfer_active

    def cancel_transfers(self) -> None:
        extras = self._extras
        if extras is not None:
            extras.cancel_transfers()

    def send_files(self, paths: list) -> bool:
        """Paylaşan taraftan izleyiciye dosya gönderir (yalnızca onaylı oturumda)."""
        extras = self._extras
        if extras is None or self._state != self.STREAMING:
            return False
        extras.send_files(paths)
        return True

    def _open_cursor(self, monitor: Monitor):
        if self._cursor_factory is None:
            return None
        try:
            return self._cursor_factory(monitor)
        except Exception:  # imleç yoksa da ekran paylaşımı sürsün
            log.exception("İmleç izleyici açılamadı")
            return None

    def _send_cursor(self, tracker):
        """İmleç mesajlarını yollar. Hata olursa imleç kapanır (None döner), görüntü akışı sürer."""
        if tracker is None:
            return None
        try:
            if self._cursor_reset.is_set():
                self._cursor_reset.clear()
                tracker.reset()
            for message in tracker.poll():
                self._send(message)
            return tracker
        except Exception:
            log.exception("İmleç okunamadı; bu oturumda imleç gönderimi kapatıldı")
            return None

    def _stream_loop(self, source: VideoSource, window: SendWindow, rate: RateController,
                     generation: int, cursor=None) -> None:
        """Saniyede TARGET_FPS kez: imleci yolla; pencerede yer varsa yakala, kodla, gönder."""
        seq = 0
        next_at = time.monotonic()
        while self._is_live(generation):
            delay = next_at - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            next_at = max(next_at + FRAME_INTERVAL_S, time.monotonic())
            cursor = self._send_cursor(cursor)  # ekran değişmese de imleç hareketi gitsin
            has_slot = window.wait_for_slot(SLOT_WAIT_S)
            new_bitrate = rate.update(window.blocked_s)
            if new_bitrate is not None:
                source.set_bitrate(new_bitrate)
                self._force_key.set()  # yeniden açılan kodlayıcı tam kareyle başlamalı
            if not has_slot:
                continue
            packet = source.next_packet(self._force_key.is_set())
            if packet is None:
                continue  # ekran değişmedi
            payload, keyframe = packet
            if keyframe:
                self._force_key.clear()
            seq += 1
            window.sent(seq)
            self._send(pack_frame(seq, keyframe, payload))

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
            extras, self._extras = self._extras, None
        self._release_busy()
        if extras is not None:
            extras.close()
        window = self._window
        if window is not None:
            window.close()  # akış thread'i pencere beklerken takılı kalmasın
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
