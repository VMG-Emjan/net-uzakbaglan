"""Paylaşan taraf: ekranı gönderir, gelen fare/klavye olaylarını uygular.

Güvenlik: karşı taraf önce şifreyi kanıtlamalı (secure.py: X25519 + scrypt + HKDF,
şifre ağa gitmez), ardından bu bilgisayardaki kullanıcı bağlantıyı açıkça onaylamalıdır.
Onaydan önce hiçbir görüntü gönderilmez, hiçbir girdi uygulanmaz. El sıkışmadan sonra
her oturum mesajı AES-256-GCM ile şifrelidir; doğrulanamayan ya da şifresiz bir oturum
mesajı oturumu kapatır.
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

from common import CONSENT_TIMEOUT_S, is_valid_token, new_password
from cursor import default_tracker
from extras import SessionExtras, describe
from secure import (
    HandshakeError,
    HostHandshake,
    ProtocolVersionError,
    SecureChannel,
    SecureChannelError,
    peer_version_problem,
    remote_version,
    version_problem,
)
from transfer import FILE_TYPES
from video import TARGET_FPS, Monitor, RateController, ScreenVideoSource, SendWindow, pack_frame

log = logging.getLogger("host")

FRAME_INTERVAL_S = 1.0 / TARGET_FPS
MAX_IN_FLIGHT = 4      # aynı anda yolda olabilecek kare; ~130 ms gidiş-dönüşe kadar 30 fps'i korur
SLOT_WAIT_S = 0.25     # pencere doluyken oturumun hâlâ sürdüğünü bu aralıkla denetle
MAX_AUTH_FAILURES = 5
MAX_SCROLL = 10
MOUSE_BUTTONS = ("left", "right", "middle")
MAX_PEER_NAME = 64
# Şifreli kanal kurulduktan sonra şifresiz kabul edilen tek mesaj: aracı sunucunun "karşı taraf ayrıldı"sı.
# ("registered" yalnızca bağlantının başında, bir kez ve hiçbir eş bağlı değilken kabul edilir.)
RELAY_CONTROL = ("peer_left",)
HANDSHAKE_TIMEOUT_S = 10.0  # challenge → auth → hello bu sürede bitmezse istek reddedilir (meşgul kalınmaz)
CONSENT_BACKSTOP_S = CONSENT_TIMEOUT_S + 5.0  # onay penceresi kendi süresinde cevap vermezse yedek zaman aşımı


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
    # bağlanan bilgisayarın kendini tanıtması {"name", "id"} (onay sorusundan hemen önce; doğrulanmamış bilgi)
    on_peer: Callable[[dict], None] | None = None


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
    # Sıkıştırma kapalı: oturum mesajları şifreli (ve H.264 zaten sıkışık), deflate yalnızca CPU harcar
    return lambda: connect(server_url, max_size=8 * 1024 * 1024, open_timeout=8, compression=None)


def peer_identity(message: dict) -> dict:
    """hello mesajındaki ad / ID'yi güvenli biçime getirir (karşı tarafın beyanı, doğrulanmaz)."""
    name = message.get("name")
    name = "".join(ch for ch in name if ch.isprintable()).strip()[:MAX_PEER_NAME] if isinstance(name, str) else ""
    raw_id = message.get("id")
    peer_id = raw_id if isinstance(raw_id, str) and len(raw_id) == 9 and raw_id.isascii() and raw_id.isdigit() else ""
    return {"name": name, "id": peer_id}


def _clamp01(value: object) -> float | None:
    if not isinstance(value, (int, float)):
        return None
    return min(1.0, max(0.0, float(value)))


class HostSession:
    IDLE, CHALLENGED, AUTHENTICATED, AWAITING_CONSENT, STREAMING = (
        "idle", "challenged", "authenticated", "consent", "streaming")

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
        self._busy_guard = threading.Lock()  # zamanlayıcı ve alma thread'i aynı anda bırakmaya çalışabilir
        self._registered = False
        self._capture_factory = capture_factory
        self._injector_factory = injector_factory
        self._lock = threading.Lock()
        self._state = self.IDLE
        self._handshake: HostHandshake | None = None
        self._channel: SecureChannel | None = None  # el sıkışmadan sonra: tüm oturum mesajları şifreli
        self.peer_info: dict = {}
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

    def _acquire_busy(self) -> bool:
        with self._busy_guard:
            if not self._holding_busy and not self._busy.acquire(blocking=False):
                return False
            self._holding_busy = True
            return True

    def _release_busy(self) -> None:
        with self._busy_guard:
            if self._holding_busy:
                self._holding_busy = False
                self._busy.release()

    def _drop_channel(self) -> None:
        """self._lock altında çağrılır: kanalı kapatır, eski oturumun thread'leri artık gönderemez."""
        if self._channel is not None:
            self._channel.close()
        self._channel = None

    @staticmethod
    def _timer(delay_s: float, fn, *args) -> None:
        timer = threading.Timer(delay_s, fn, args)
        timer.daemon = True
        timer.start()

    # ---- ağ
    def _send(self, payload: dict | bytes, channel: SecureChannel | None = None) -> None:
        """Oturum mesajı: yalnızca şifreli kanal kuruluysa gider, yoksa atılır (şifresiz asla).

        channel: oturuma bağlı gönderenler (akış thread'i, imleç, pano / dosya) kendi oturumlarının kanalını
        verir; o oturum bitince kanal kapalıdır ve mesaj yeni oturuma sızmadan atılır.
        """
        ws = self._ws
        channel = channel or self._channel
        if ws is None or channel is None:
            return
        try:
            channel.send(ws.send, payload)
        except ConnectionClosed:
            log.info("Gönderim sırasında bağlantı kapandı")
        except SecureChannelError as exc:
            log.warning("Şifreli gönderim başarısız: %s", exc)

    def _send_plain(self, payload: dict) -> None:
        """Aracı sunucu ve el sıkışma mesajları (register, unpair, challenge, auth_failed, error)."""
        ws = self._ws
        if ws is None:
            return
        try:
            ws.send(json.dumps(payload))
        except ConnectionClosed:
            log.info("Gönderim sırasında bağlantı kapandı")

    def _run(self) -> None:
        self.cb.on_password(self.password)
        try:
            with self._link_factory() as ws:
                self._ws = ws
                self._registered = False
                self._send_plain({"type": "register", "id": self.machine_id})
                for message in ws:
                    self._handle_message(message)
        except (OSError, InvalidURI, WebSocketException, TimeoutError) as exc:
            log.warning("Host bağlantı hatası (%s): %s", self.name, exc)
        finally:
            self._end_session(notify_relay=False)
            self._ws = None
            if not self._stopped.is_set():
                self.cb.on_registered("")

    def _handle_message(self, message: str | bytes) -> None:
        """Tek bir gelen mesaj. Beklenmeyen bir hata yalnızca o anki oturumu kapatır; paylaşım (kayıt) sürer."""
        try:
            if isinstance(message, str):
                self._handle_plain(message)
            else:
                self._handle_secure(message)
        except Exception:
            log.exception("Gelen mesaj işlenemedi; o anki oturum kapatılıyor, paylaşım sürüyor")
            self._end_session(notify_relay=True)

    def _handle_plain(self, raw: str) -> None:
        """Şifresiz metin: aracı sunucu mesajları ve el sıkışma. Kanal kurulduktan sonra yalnız RELAY_CONTROL."""
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = None
        kind = data.get("type") if isinstance(data, dict) else None
        if self._channel is not None and kind not in RELAY_CONTROL:
            self._security_failure(f"el sıkışmadan sonra şifresiz mesaj ({kind!r})")
            return
        if kind == "registered":
            self._on_registered(data)
        elif kind == "peer_left":
            self._end_session(notify_relay=False)
        elif kind == "peer_joined":
            self._on_peer_joined()
        elif kind == "auth":
            self._on_auth(data)

    def _handle_secure(self, frame: bytes) -> None:
        channel = self._channel
        if channel is None:
            log.debug("Şifreli kanal kurulmadan ikili mesaj geldi (ör. yanlış şifreden sonra hello); yok sayıldı")
            return
        try:
            message = channel.open_message(frame)
        except SecureChannelError as exc:
            self._security_failure(str(exc))
            return
        if isinstance(message, bytes):
            self._handle_binary(message)
        else:
            self._dispatch(message)

    def _security_failure(self, reason: str) -> None:
        log.warning("Güvenlik denetimi başarısız, oturum kapatılıyor: %s", reason)
        self.cb.on_status("Güvenlik denetimi başarısız (doğrulanamayan mesaj): oturum kapatıldı.")
        self._end_session(notify_relay=True)

    def _dispatch(self, data: dict) -> None:
        """Şifreli kanaldan gelen, doğrulanmış JSON mesajı."""
        kind = data.get("type")
        if kind == "clipboard" or kind in FILE_TYPES:
            extras = self._extras
            if extras is not None and self._state == self.STREAMING:  # yalnızca onaylı oturumda
                extras.handle(data)
            return
        if kind == "hello":
            self._on_hello(data)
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
    def _on_registered(self, data: dict) -> None:
        """Aracı sunucunun kayıt cevabı: bağlantı başına bir kez ve hiçbir eş bağlı değilken.

        Aracı sunucu eşin JSON mesajlarını olduğu gibi iletir; eşleşmiş biri sahte "registered" yollayıp
        arayüzdeki ID'yi değiştiremesin.
        """
        if self._registered or self._state != self.IDLE:
            log.warning("Beklenmeyen 'registered' mesajı yok sayıldı (eşten gelmiş olabilir)")
            return
        self._registered = True
        self.cb.on_registered(str(data.get("id", "")))

    def _on_peer_joined(self) -> None:
        if not self._acquire_busy():
            self._send_plain({"type": "error", "message": "Karşı taraf şu an meşgul."})
            self._send_plain({"type": "unpair"})
            return
        handshake = HostHandshake()
        with self._lock:
            self._state = self.CHALLENGED
            self._generation += 1  # her bağlantı isteği yeni nesil: eski zamanlayıcılar / onaylar geçersiz
            generation = self._generation
            self._handshake = handshake
            self._drop_channel()
        self.cb.on_status("Bağlantı isteği geldi, şifre kontrol ediliyor…")
        self._send_plain(handshake.challenge())
        self._timer(HANDSHAKE_TIMEOUT_S, self._on_handshake_timeout, generation)

    def _reject(self, peer_message: str, status: str, generation: int, kind: str = "error") -> bool:
        """El sıkışma başarısız: oturum açılmaz, karşıya şifresiz hata gider. Bu nesil el sıkışmada değilse False."""
        with self._lock:
            if generation != self._generation or self._state not in (self.CHALLENGED, self.AUTHENTICATED):
                return False
            self._state = self.IDLE
            self._handshake = None
            self._drop_channel()
        self._release_busy()
        self._send_plain({"type": kind, "message": peer_message})
        self._send_plain({"type": "unpair"})
        self.cb.on_status(status)
        return True

    def _on_handshake_timeout(self, generation: int) -> None:
        if self._reject("Bağlantı isteği zaman aşımına uğradı.",
                        "Bağlantı isteği zamanında tamamlanmadı; reddedildi.", generation):
            log.warning("El sıkışma %s sn içinde tamamlanmadı; istek reddedildi", HANDSHAKE_TIMEOUT_S)

    def _on_auth(self, data: dict) -> None:
        with self._lock:
            if self._state != self.CHALLENGED or self._handshake is None:
                return
            handshake, self._handshake = self._handshake, None
            generation = self._generation
        try:
            channel = handshake.verify(self.password, data)
        except ProtocolVersionError:
            version = remote_version(data)
            self._reject(peer_version_problem(version),
                         "Bağlantı reddedildi: " + version_problem(version), generation)
            return
        except HandshakeError as exc:
            # Bozuk istek: şifre tahmini değildir, 5 hatalı deneme sayacına eklenmez (şifre yenilenmez)
            log.warning("Geçersiz el sıkışma reddedildi: %s", exc)
            self._reject("Geçersiz bağlantı isteği.", "Geçersiz bir bağlantı isteği reddedildi.", generation)
            return
        if channel is None:
            self._on_wrong_password(generation)
            return
        with self._lock:
            if self._state != self.CHALLENGED or generation != self._generation:
                channel.close()
                return
            self._state = self.AUTHENTICATED
            self._channel = channel
        self.cb.on_status("Şifre doğru. Bağlanan bilgisayar tanıtılıyor…")

    def _on_wrong_password(self, generation: int) -> None:
        if not self._reject("Şifre yanlış.", "Yanlış şifreyle bağlanma denemesi reddedildi.", generation,
                            kind="auth_failed"):
            return
        self._failures += 1
        if self._failures >= MAX_AUTH_FAILURES:
            self._failures = 0
            self.regenerate_password()
            self.cb.on_status("Çok fazla hatalı deneme: şifre yenilendi.")

    def _on_hello(self, data: dict) -> None:
        """Şifreli kanaldaki ilk mesaj: bağlanan bilgisayarın adı / ID'si. Ardından kullanıcıya sorulur."""
        with self._lock:
            if self._state != self.AUTHENTICATED:
                return
            self._state = self.AWAITING_CONSENT
            generation = self._generation
            self.peer_info = peer_identity(data)
        if self.cb.on_peer is not None:
            self.cb.on_peer(dict(self.peer_info))
        self.cb.on_status("Şifre doğru. Onayınız bekleniyor…")
        self.cb.ask_consent(lambda accepted: self._on_consent(accepted, generation))
        self._timer(CONSENT_BACKSTOP_S, self._on_consent, False, generation, True)

    def _on_consent(self, accepted: bool, generation: int, timed_out: bool = False) -> None:
        with self._lock:
            if self._state != self.AWAITING_CONSENT or generation != self._generation:
                return
            self._state = self.STREAMING if accepted else self.IDLE
            channel = self._channel
        if not accepted:
            message = ("Karşı taraf zamanında cevap vermedi; bağlantı reddedildi." if timed_out
                       else "Karşı taraf bağlantıyı reddetti.")
            self._send({"type": "denied", "message": message}, channel)  # şifreli
            with self._lock:
                if generation == self._generation:
                    self._drop_channel()
            self._release_busy()
            self._send_plain({"type": "unpair"})
            self.cb.on_status("Onay süresi doldu: bağlantı reddedildi." if timed_out else "Bağlantı reddedildi.")
            return
        self._failures = 0
        threading.Thread(target=self._stream, args=(generation, channel), name="host-stream", daemon=True).start()

    def _is_live(self, generation: int) -> bool:
        return self._state == self.STREAMING and generation == self._generation and not self._stopped.is_set()

    # ---- görüntü akışı
    def _stream(self, generation: int, channel: SecureChannel | None) -> None:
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
                        "encoder": source.label}, channel)
            self.cb.on_session(True)
            self.cb.on_status("Bağlı: ekranınız karşı tarafça görüntüleniyor.")
            self._extras = self._open_extras(channel)
            self._force_key.set()
            self._stream_loop(source, window, RateController(), generation, self._open_cursor(mon), channel)
        except Exception:
            log.exception("Görüntü akışı hatası")
            self._end_session(notify_relay=True)
        finally:
            window.close()
            if self._window is window:
                self._window = None
            source.close()

    # ---- pano + dosya aktarımı
    def _open_extras(self, channel: SecureChannel | None) -> SessionExtras | None:
        if self._extras_factory is None:
            return None

        def send(payload):  # bu oturumun kanalına bağlı: oturum bitince aktarım thread'leri sessizce susar
            self._send(payload, channel)

        try:
            return self._extras_factory(send, send, self._extras_event)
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

    def _send_cursor(self, tracker, channel: SecureChannel | None = None):
        """İmleç mesajlarını yollar. Hata olursa imleç kapanır (None döner), görüntü akışı sürer."""
        if tracker is None:
            return None
        try:
            if self._cursor_reset.is_set():
                self._cursor_reset.clear()
                tracker.reset()
            for message in tracker.poll():
                self._send(message, channel)
            return tracker
        except Exception:
            log.exception("İmleç okunamadı; bu oturumda imleç gönderimi kapatıldı")
            return None

    def _stream_loop(self, source: VideoSource, window: SendWindow, rate: RateController,
                     generation: int, cursor=None, channel: SecureChannel | None = None) -> None:
        """Saniyede TARGET_FPS kez: imleci yolla; pencerede yer varsa yakala, kodla, gönder."""
        seq = 0
        next_at = time.monotonic()
        while self._is_live(generation):
            delay = next_at - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            next_at = max(next_at + FRAME_INTERVAL_S, time.monotonic())
            cursor = self._send_cursor(cursor, channel)  # ekran değişmese de imleç hareketi gitsin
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
            self._send(pack_frame(seq, keyframe, payload), channel)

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
            self._handshake = None
            self._drop_channel()
            self.peer_info = {}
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
                self._send_plain({"type": "unpair"})
            self.cb.on_session(False)
            if not self._stopped.is_set():
                self.cb.on_status("Oturum sona erdi. Yeni bağlantı bekleniyor.")
