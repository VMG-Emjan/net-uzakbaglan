"""İnternet üzerinden doğrudan (P2P) bağlantı: WebRTC + ntfy.sh ile tanışma.

!!! UYARI — İNTERNET MODU KAPALI KALMALI (common.INTERNET_ENABLED = False) !!!
Bu tanışma şifrelemesi güçlü DEĞİLDİR ve internet modu, tanışma bir PAKE (CPace / SPAKE2) ya da
kimliği doğrulanmış geçici anahtar değişimiyle yeniden yazılana kadar açılmamalıdır:
  * Anahtar durağandır: scrypt(şifre, ID). ntfy konusunu okuyan HERKES (ntfy herkese açıktır)
    ele geçirdiği tek bir teklifle şifreyi çevrimdışı deneyebilir; 8 karakterlik şifre (~40 bit) ve
    scrypt bunu yalnızca yavaşlatır.
  * Konu adı ID'nin özetidir: 9 haneli ID kaba kuvvetle bulunabilir, yani konu ID'yi gizlemez.
Oturumun kendisi (secure.py) bundan etkilenmez, ama tanışmada IP adresleri ve SDP açığa çıkabilir.

Akış:
  1. Her iki taraf Google STUN ile dış adresini öğrenir (aiortc bunu kendisi yapar).
  2. Bağlanan taraf "teklif"ini (SDP) şifreleyip ntfy.sh'ta paylaşanın konusuna yazar.
  3. Paylaşan taraf cevabını, bağlananın rastgele cevap konusuna şifreli yazar.
  4. Modemlerde delik açılır, veri kanalı doğrudan iki bilgisayar arasında kurulur.

ntfy.sh yalnızca birkaç saniyelik, şifreli tanışma mesajlarını görür; görüntü,
fare/klavye ve şifre oradan geçmez (veri kanalı ayrıca DTLS ile, oturum da secure.py ile
uçtan uca şifrelidir).

Tanışma şifrelemesi (sinyal v2): anahtar = scrypt(oturum şifresi, tuz = makine ID'si),
AES-256-GCM. Yalnız ID'yi bilen biri artık anahtarı hesaplayamaz (v1'de anahtar ID'nin
SHA-256'sıydı), ama yukarıdaki uyarıdaki çevrimdışı şifre denemesi mümkündür.

Bu modüldeki Link sınıfları websockets'in senkron bağlantısıyla aynı arayüzü
sunar (send, iterasyon, close, with) ve aracı sunucunun mesajlarını taklit eder;
böylece HostSession / ViewerClient değişmeden çalışır.
"""
from __future__ import annotations

import asyncio
import base64
import functools
import hashlib
import json
import logging
import os
import queue
import secrets
import socket
import threading
import time
import urllib.parse
import urllib.request
import zlib
from typing import Callable, Iterator

log = logging.getLogger("p2p")

NTFY_BASE = os.environ.get("UZAKBAGLAN_NTFY", "https://ntfy.sh")
STUN_SERVERS = ("stun:stun.l.google.com:19302", "stun:stun1.l.google.com:19302")
TOPIC_PREFIX = "uzakbaglan-v2-"
SIGNAL_AAD = b"uzakbaglan-sinyal-v2"
SIGNAL_SCRYPT_N = 2**16  # ~0,2 s / 64 MB, şifre başına bir kez (önbellekte)
SIGNAL_SCRYPT_MAXMEM = 128 * 1024 * 1024
CHUNK_BYTES = 60_000
OFFER_MAX_AGE_S = 60
ANSWER_TIMEOUT_S = 30
CHANNEL_OPEN_TIMEOUT_S = 25
STREAM_READ_TIMEOUT_S = 90
RECONNECT_DELAY_S = 5
UNPAIR_GRACE_S = 0.5
HTTP_TIMEOUT_S = 10
USER_AGENT = "uzakbaglan/1.0"


from common import LinkError  # noqa: E402
from secure import normalize_password  # noqa: E402


# ---------------------------------------------------------------- adres ayıklama
# Sanal/bağlantısız kartlar (Hyper-V, WSL, Wi-Fi Direct, Bluetooth, 169.254.x) STUN'a
# ulaşamaz ve her biri adres toplamayı 5 sn zaman aşımına kadar bekletir.
VIRTUAL_ADAPTER_HINTS = ("hyper-v", "vethernet", "virtual", "vmware", "virtualbox", "wsl",
                         "bluetooth", "loopback", "npcap")
LINK_LOCAL_V4 = "169.254."


def primary_ipv4() -> str | None:
    """İnternete çıkılan yerel adres (paket göndermez, yalnızca yönlendirme tablosuna bakar)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        return None


def filter_host_addresses(adapters: list, candidates: list[str], primary: str | None) -> list[str]:
    """İşe yarayacak adresleri seçer. Asıl çıkış adresi hep kalır; hiçbiri kalmazsa hepsi döner."""
    keep: list[str] = []
    for adapter in adapters:
        virtual = any(hint in adapter.nice_name.lower() for hint in VIRTUAL_ADAPTER_HINTS)
        for ip in adapter.ips:
            address = ip.ip if isinstance(ip.ip, str) else ip.ip[0]
            if address not in candidates or address in keep:
                continue
            if address == primary or (not virtual and not address.startswith(LINK_LOCAL_V4)):
                keep.append(address)
    return keep or list(candidates)


def _install_address_filter() -> None:
    import aioice.ice
    import ifaddr

    original = aioice.ice.get_host_addresses
    if getattr(original, "_uzakbaglan", False):
        return

    def useful_host_addresses(use_ipv4: bool, use_ipv6: bool) -> list[str]:
        candidates = original(use_ipv4=use_ipv4, use_ipv6=use_ipv6)
        try:
            return filter_host_addresses(ifaddr.get_adapters(), candidates, primary_ipv4())
        except Exception:  # ayıklama hiçbir zaman bağlantıyı engellemesin
            log.exception("Adres ayıklama başarısız, tüm adresler kullanılacak")
            return candidates

    useful_host_addresses._uzakbaglan = True  # type: ignore[attr-defined]
    aioice.ice.get_host_addresses = useful_host_addresses


# ---------------------------------------------------------------- asyncio thread
class _Runtime:
    """Tüm WebRTC işleri için tek, arka planda çalışan asyncio döngüsü."""

    _instance: "_Runtime | None" = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        log.warning("İnternet modu deneysel: tanışma şifrelemesi PAKE kullanmıyor, açılmamalı "
                    "(p2p.py başındaki uyarıya bakın)")
        _install_address_filter()
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, name="p2p-loop", daemon=True).start()

    @classmethod
    def get(cls) -> "_Runtime":
        with cls._lock:
            if cls._instance is None:
                cls._instance = _Runtime()
            return cls._instance

    def submit(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def call(self, fn: Callable, *args) -> None:
        self.loop.call_soon_threadsafe(fn, *args)


# ---------------------------------------------------------------- şifreleme
def topic_for(machine_id: str) -> str:
    """ntfy konusu: ID'nin özeti (bağlanan taraf bulabilsin diye). Anahtarı vermez: anahtar şifreye bağlı."""
    digest = hashlib.sha256(f"uzakbaglan-konu-v2:{machine_id}".encode()).hexdigest()
    return TOPIC_PREFIX + digest[:32]


@functools.lru_cache(maxsize=8)
def signal_key(password: str, machine_id: str) -> bytes:
    """Tanışma anahtarı: scrypt(şifre, tuz = ID). Yalnız ID'den türetilemez; tahmin başına pahalı."""
    return hashlib.scrypt(normalize_password(password), salt=SIGNAL_AAD + b":" + machine_id.encode("ascii"),
                          n=SIGNAL_SCRYPT_N, r=8, p=1, maxmem=SIGNAL_SCRYPT_MAXMEM, dklen=32)


def seal(key: bytes, payload: dict) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = secrets.token_bytes(12)
    plain = zlib.compress(json.dumps(payload).encode("utf-8"), 9)
    cipher = AESGCM(key).encrypt(nonce, plain, SIGNAL_AAD)
    return base64.b64encode(nonce + cipher).decode("ascii")


def unseal(key: bytes, text: str) -> dict | None:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        raw = base64.b64decode(text, validate=True)
        plain = AESGCM(key).decrypt(raw[:12], raw[12:], SIGNAL_AAD)
        data = json.loads(zlib.decompress(plain))
    except (ValueError, InvalidTag, zlib.error, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------- ntfy
def ntfy_publish(topic: str, text: str) -> None:
    req = urllib.request.Request(
        f"{NTFY_BASE}/{topic}", data=text.encode("ascii"), method="POST",
        headers={"User-Agent": USER_AGENT, "Cache": "no", "Firebase": "no"},
    )
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
        resp.read()


class NtfyStream:
    """Bir konuyu dinler; gelen mesaj metinlerini on_message ile verir (kendi thread'inde)."""

    def __init__(self, topic: str, on_message: Callable[[str], None], since: str = "") -> None:
        self.topic = topic
        self._on_message = on_message
        self._since = since
        self._stopped = threading.Event()
        self._resp = None
        self.connected = threading.Event()

    def start(self) -> "NtfyStream":
        threading.Thread(target=self._run, name=f"ntfy-{self.topic[-6:]}", daemon=True).start()
        return self

    def stop(self) -> None:
        """Beklemeden durdurur.

        resp.close() başka thread okurken çağrılırsa, okuma bitene (ntfy'nin 45 sn'lik
        canlı-tut mesajına) kadar bekler. Bu yüzden soketi doğrudan kapatıyoruz.
        """
        self._stopped.set()
        resp, self._resp = self._resp, None
        if resp is None:
            return
        sock = getattr(getattr(resp.fp, "raw", None), "_sock", None)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        else:  # beklenmeyen yapı: kapatmayı ayrı thread'e bırak, çağıran beklemesin
            threading.Thread(target=resp.close, daemon=True).start()

    def _url(self) -> str:
        query = {"since": self._since} if self._since else {}
        suffix = "?" + urllib.parse.urlencode(query) if query else ""
        return f"{NTFY_BASE}/{self.topic}/json{suffix}"

    def _run(self) -> None:
        while not self._stopped.is_set():
            try:
                req = urllib.request.Request(self._url(), headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=STREAM_READ_TIMEOUT_S) as resp:
                    self._resp = resp
                    self.connected.set()
                    for line in resp:
                        if self._stopped.is_set():
                            return
                        self._handle_line(line)
            except (OSError, ValueError) as exc:
                if self._stopped.is_set():
                    return
                self.connected.clear()
                log.warning("ntfy bağlantısı koptu (%s), yeniden denenecek", exc)
                self._stopped.wait(RECONNECT_DELAY_S)

    def _handle_line(self, line: bytes) -> None:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return
        if event.get("event") != "message":
            return
        self._since = str(event.get("id", self._since))  # yeniden bağlanınca kaçırmamak için
        message = event.get("message")
        if isinstance(message, str):
            try:
                self._on_message(message)
            except Exception:
                log.exception("ntfy mesajı işlenemedi")


# ---------------------------------------------------------------- ortak bağlantı
def _rtc_config():
    from aiortc import RTCConfiguration, RTCIceServer

    return RTCConfiguration([RTCIceServer(url) for url in STUN_SERVERS])


class _ChannelLink:
    """Veri kanalı üzerinden websockets benzeri senkron arayüz."""

    def __init__(self) -> None:
        self.rt = _Runtime.get()
        self._inbox: queue.Queue = queue.Queue()
        self._pc = None
        self._channel = None
        self._parts: list[bytes] = []
        self._closed = threading.Event()

    # websockets arayüzü
    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def __iter__(self) -> Iterator[str | bytes]:
        while True:
            item = self._inbox.get()
            if item is None:
                return
            yield item

    def close(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        self._drop_peer()
        self._inbox.put(None)

    def _emit(self, payload: dict) -> None:
        self._inbox.put(json.dumps(payload))

    def _send_on_channel(self, message: str | bytes) -> None:
        channel = self._channel
        if channel is None or channel.readyState != "open":
            return
        if isinstance(message, str):
            self.rt.call(channel.send, message)
            return
        for start in range(0, max(len(message), 1), CHUNK_BYTES):
            part = message[start : start + CHUNK_BYTES]
            last = start + CHUNK_BYTES >= len(message)
            self.rt.call(channel.send, (b"\x01" if last else b"\x00") + part)

    def _on_channel_message(self, message: str | bytes) -> None:
        if isinstance(message, str):
            self._inbox.put(message)
            return
        if not message:
            return
        self._parts.append(message[1:])
        if message[:1] == b"\x01":
            self._inbox.put(b"".join(self._parts))
            self._parts = []

    def _drop_peer(self) -> None:
        pc, self._pc, self._channel = self._pc, None, None
        self._parts = []
        if pc is not None:
            self.rt.submit(pc.close())


# ---------------------------------------------------------------- paylaşan taraf
class HostP2PLink(_ChannelLink):
    """Paylaşan taraf: kendi konusunu dinler, gelen teklifleri (geçerli şifrenin anahtarıyla) cevaplar."""

    def __init__(self, machine_id: str, password: Callable[[], str]) -> None:
        super().__init__()
        self.machine_id = machine_id
        self._password = password  # şifre yenilenebilir: her teklifte güncel şifre kullanılır
        self._seen: set[str] = set()
        self._stream = NtfyStream(topic_for(machine_id), self._on_signal).start()

    def send(self, message: str | bytes) -> None:
        if isinstance(message, str):
            try:
                kind = json.loads(message).get("type")
            except (json.JSONDecodeError, AttributeError):
                kind = None
            if kind == "register":
                self._emit({"type": "registered", "id": self.machine_id})
                return
            if kind == "unpair":
                # Son mesajlar (ör. "şifre yanlış") karşıya ulaşsın diye kısa gecikmeyle kapat
                pc = self._pc
                self.rt.call(self.rt.loop.call_later, UNPAIR_GRACE_S, self._drop_if_current, pc)
                return
        self._send_on_channel(message)

    def _drop_if_current(self, pc) -> None:
        if pc is not None and self._pc is pc:
            self._drop_peer()

    def close(self) -> None:
        self._stream.stop()
        super().close()

    def _on_signal(self, text: str) -> None:
        key = signal_key(self._password(), self.machine_id)
        offer = unseal(key, text)
        if offer is None or offer.get("kind") != "offer":
            return
        nonce, reply = str(offer.get("nonce", "")), str(offer.get("reply", ""))
        sent_at = offer.get("ts")
        if (not nonce or nonce in self._seen or not reply.startswith(TOPIC_PREFIX)
                or not isinstance(sent_at, (int, float)) or abs(time.time() - sent_at) > OFFER_MAX_AGE_S):
            return
        self._seen.add(nonce)
        log.info("Teklif alındı")
        if self._pc is not None:
            self._publish_reply(reply, {"kind": "busy"}, key)
            return
        self.rt.submit(self._answer(offer, reply, key))

    def _publish_reply(self, reply_topic: str, payload: dict, key: bytes) -> None:
        try:
            ntfy_publish(reply_topic, seal(key, payload))
        except OSError as exc:
            log.warning("Cevap gönderilemedi: %s", exc)

    async def _answer(self, offer: dict, reply_topic: str, key: bytes) -> None:
        from aiortc import RTCPeerConnection, RTCSessionDescription

        pc = RTCPeerConnection(_rtc_config())
        self._pc = pc

        @pc.on("datachannel")
        def on_datachannel(channel) -> None:
            self._channel = channel
            channel.on("message", self._on_channel_message)
            channel.on("close", lambda: self._peer_gone(pc))
            self._emit({"type": "peer_joined"})

        @pc.on("connectionstatechange")
        async def on_state() -> None:
            if pc.connectionState in ("failed", "closed"):
                self._peer_gone(pc)

        try:
            await pc.setRemoteDescription(RTCSessionDescription(str(offer["sdp"]), "offer"))
            await pc.setLocalDescription(await pc.createAnswer())
        except Exception:
            log.exception("Teklif işlenemedi")
            self._peer_gone(pc)
            return
        answer = {"kind": "answer", "sdp": pc.localDescription.sdp}
        log.info("Cevap hazır, gönderiliyor")
        await asyncio.get_running_loop().run_in_executor(None, self._publish_reply, reply_topic, answer, key)

    def _peer_gone(self, pc) -> None:
        if self._pc is not pc:
            return
        had_channel = self._channel is not None
        self._drop_peer()
        if had_channel:
            self._emit({"type": "peer_left"})


# ---------------------------------------------------------------- bağlanan taraf
class ViewerP2PLink(_ChannelLink):
    """Bağlanan taraf: teklif gönderir (şifre + ID'den türeyen anahtarla), cevabı bekler, veri kanalını açar."""

    def __init__(self, password: str) -> None:
        super().__init__()
        self._password = password
        self._reply_stream: NtfyStream | None = None

    def send(self, message: str | bytes) -> None:
        if isinstance(message, str):
            try:
                data = json.loads(message)
            except json.JSONDecodeError:
                data = {}
            kind = data.get("type") if isinstance(data, dict) else None
            if kind == "connect":
                partner = "".join(ch for ch in str(data.get("id", "")) if ch.isdigit())
                self.rt.submit(self._connect(partner))
                return
            if kind == "unpair":
                self._drop_peer()
                self._emit({"type": "peer_left"})
                return
        self._send_on_channel(message)

    def close(self) -> None:
        if self._reply_stream is not None:
            self._reply_stream.stop()
        super().close()

    async def _connect(self, partner_id: str) -> None:
        try:
            await self._negotiate(partner_id)
        except LinkError as exc:
            self._emit({"type": "error", "message": str(exc)})
        except Exception:
            log.exception("P2P bağlantısı kurulamadı")
            self._emit({"type": "error", "message": "İnternet üzerinden bağlantı kurulamadı."})

    async def _negotiate(self, partner_id: str) -> None:
        from aiortc import RTCPeerConnection, RTCSessionDescription

        loop = asyncio.get_running_loop()
        answers: asyncio.Queue = asyncio.Queue()
        reply_topic = TOPIC_PREFIX + "r-" + secrets.token_hex(16)
        key = await loop.run_in_executor(None, signal_key, self._password, partner_id)

        def on_reply(text: str) -> None:
            data = unseal(key, text)
            if data is not None:
                loop.call_soon_threadsafe(answers.put_nowait, data)

        self._reply_stream = NtfyStream(reply_topic, on_reply).start()
        pc = RTCPeerConnection(_rtc_config())
        self._pc = pc
        channel = pc.createDataChannel("data", ordered=True)
        opened = asyncio.Event()
        channel.on("open", opened.set)
        channel.on("message", self._on_channel_message)
        channel.on("close", lambda: self._channel_closed(pc))

        await pc.setLocalDescription(await pc.createOffer())  # STUN ile adres toplama
        log.info("Teklif hazır, gönderiliyor")
        await loop.run_in_executor(None, self._reply_stream.connected.wait, HTTP_TIMEOUT_S)
        offer = {"kind": "offer", "sdp": pc.localDescription.sdp, "reply": reply_topic,
                 "nonce": secrets.token_hex(8), "ts": time.time()}
        try:
            await loop.run_in_executor(None, ntfy_publish, topic_for(partner_id), seal(key, offer))
        except OSError as exc:
            raise LinkError(f"Tanışma servisine ulaşılamadı: {exc}") from exc

        try:
            answer = await asyncio.wait_for(answers.get(), ANSWER_TIMEOUT_S)
        except asyncio.TimeoutError as exc:
            raise LinkError("Bu ID çevrim içi değil ya da cevap vermedi.") from exc
        finally:
            self._reply_stream.stop()
        log.info("Cevap alındı: %s", answer.get("kind"))
        if answer.get("kind") == "busy":
            raise LinkError("Karşı taraf şu an meşgul.")
        if answer.get("kind") != "answer":
            raise LinkError("Karşı taraftan geçersiz cevap geldi.")

        await pc.setRemoteDescription(RTCSessionDescription(str(answer["sdp"]), "answer"))
        log.info("Cevap uygulandı, kanal bekleniyor")
        try:
            await asyncio.wait_for(opened.wait(), CHANNEL_OPEN_TIMEOUT_S)
        except asyncio.TimeoutError as exc:
            raise LinkError("Doğrudan bağlantı kurulamadı: ağlardan biri buna izin vermiyor "
                            "(ör. kurumsal güvenlik duvarı ya da mobil hat).") from exc
        self._channel = channel
        self._emit({"type": "paired"})

    def _channel_closed(self, pc) -> None:
        if self._pc is pc and self._channel is not None:
            self._drop_peer()
            self._emit({"type": "peer_left"})
