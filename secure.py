"""Oturum şifrelemesi (protokol 2): parola + iki tarafın rastgele nonce'u + X25519 → AES-256-GCM.

El sıkışma (sertifika yok, parola ağa hiç gitmez):

  host   → viewer  challenge {v, nonce_h (16 B), pub_h (X25519)}           (düz metin)
  viewer → host    auth      {v, nonce_v (16 B), pub_v, mac}                (düz metin)
  viewer → host    hello     {name, id}                                     (şifreli, ilk mesaj)
  host   → viewer  auth_ok / denied                                         (şifreli)

  transcript = SHA-256("uzakbaglan/v2" | nonce_h | nonce_v | pub_h | pub_v)
  pw_key     = scrypt(parola, salt = "uzakbaglan/v2/pw" | nonce_h | nonce_v, N = 2^16)  (tahmin başına pahalı)
  ikm        = pw_key | X25519(paylaşılan sır)
  anahtarlar = HKDF-SHA256(ikm, salt = nonce_h | nonce_v, info = etiket | transcript)
               etiketler: "auth", "host->viewer", "viewer->host" (yön başına ayrı anahtar)
  mac        = HMAC-SHA256(auth anahtarı, "viewer-auth" | transcript)

Her mesaj (metin ya da ikili, tüm kanallar) AES-256-GCM ile sarılır:

  kablo   = sayaç (8 B, big-endian) | tür (1 B: 0 = JSON, 1 = ikili) | şifreli metin | etiket (16 B)
  nonce   = yön (1 B) | 0x000000 | sayaç (8 B)      (96 bit)
  AAD     = sayaç | tür

Alıcı yalnızca tam olarak beklenen sayacı kabul eder (tekrar / sıra dışı → hata); etiketi
tutmayan, kısa ya da şifresiz mesaj da hata sayılır ve oturum kapatılır.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
from dataclasses import dataclass
from typing import Callable

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

PROTOCOL_VERSION = 2
NONCE_BYTES = 16
PUBLIC_KEY_BYTES = 32
KEY_BYTES = 32
TAG_BYTES = 16
COUNTER_BYTES = 8
HEADER_BYTES = COUNTER_BYTES + 1
MAX_COUNTER = 2**64 - 1

KIND_JSON = 0
KIND_BINARY = 1

DIR_HOST_TO_VIEWER = 1
DIR_VIEWER_TO_HOST = 2

# scrypt: tahmin başına ~0,2 sn / 64 MB; sahte bir paylaşanın ele geçirdiği tek kanıttan çevrimdışı
# parola denemesini yavaşlatır (gerçek çözüm PAKE: bkz. DURUM.md)
SCRYPT_N = 2**16
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_MAXMEM = 256 * 1024 * 1024
MAC_HEX_CHARS = 64
_SEPARATORS = re.compile(r"[\s\-]+")

_LABEL = b"uzakbaglan/v2"
_HAS_ENCRYPT_INTO = hasattr(AESGCM, "encrypt_into")


class HandshakeError(Exception):
    """El sıkışma mesajı bozuk ya da eksik."""


class ProtocolVersionError(HandshakeError):
    """Karşı taraf başka bir protokol sürümü kullanıyor; mesaj kullanıcıya gösterilir."""


class SecureChannelError(Exception):
    """Şifreli mesaj doğrulanamadı (bozuk etiket, tekrar, sıra dışı, şifresiz)."""


def normalize_password(password: str) -> bytes:
    """Büyük/küçük harf, boşluk ve tire önemsiz: "AB2C-D3EF", "ab2c d3ef" ve "ab2cd3ef" aynı şifredir."""
    return _SEPARATORS.sub("", password).lower().encode("utf-8")


def remote_version(message: dict) -> int:
    """Mesajdaki protokol sürümü; alan yoksa 1 (şifresiz eski sürüm)."""
    version = message.get("v", 1)
    return version if isinstance(version, int) and not isinstance(version, bool) else 0


def version_problem(version: int) -> str:
    """Sürüm uyuşmazlığında bu bilgisayarın kullanıcısına gösterilecek metin."""
    if version < PROTOCOL_VERSION:
        return ("Karşı bilgisayardaki program eski sürüm (şifresiz bağlantı). "
                "Lütfen karşı bilgisayardaki programı güncelleyin.")
    return ("Karşı bilgisayardaki program daha yeni bir sürüm. "
            "Lütfen bu bilgisayardaki programı güncelleyin.")


def peer_version_problem(peer_version: int) -> str:
    """Sürümü uymayan karşı tarafa (ör. eski izleyiciye) gönderilecek metin: onun bakış açısından."""
    if peer_version < PROTOCOL_VERSION:
        return ("Bağlanılan bilgisayardaki program daha yeni bir sürüm (şifreli bağlantı). "
                "Lütfen bu bilgisayardaki programı güncelleyin.")
    return ("Bağlanılan bilgisayardaki program eski sürüm. "
            "Lütfen o bilgisayardaki programı güncelleyin.")


# ---------------------------------------------------------------- anahtar türetme
@dataclass(frozen=True)
class SessionKeys:
    auth: bytes
    host_to_viewer: bytes
    viewer_to_host: bytes
    transcript: bytes


def transcript_hash(host_nonce: bytes, viewer_nonce: bytes, host_pub: bytes, viewer_pub: bytes) -> bytes:
    return hashlib.sha256(_LABEL + host_nonce + viewer_nonce + host_pub + viewer_pub).digest()


def password_key(password: str, host_nonce: bytes, viewer_nonce: bytes) -> bytes:
    return hashlib.scrypt(normalize_password(password), salt=_LABEL + b"/pw" + host_nonce + viewer_nonce,
                          n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, maxmem=SCRYPT_MAXMEM, dklen=KEY_BYTES)


def _hkdf(ikm: bytes, salt: bytes, label: bytes, transcript: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=KEY_BYTES, salt=salt,
                info=_LABEL + b"/" + label + b"/" + transcript).derive(ikm)


def derive_keys(password: str, host_nonce: bytes, viewer_nonce: bytes, host_pub: bytes,
                viewer_pub: bytes, shared_secret: bytes) -> SessionKeys:
    """Aynı girdiler → aynı anahtarlar; herhangi bir nonce / anahtar / parola değişirse hepsi değişir."""
    transcript = transcript_hash(host_nonce, viewer_nonce, host_pub, viewer_pub)
    ikm = password_key(password, host_nonce, viewer_nonce) + shared_secret
    salt = host_nonce + viewer_nonce
    return SessionKeys(
        auth=_hkdf(ikm, salt, b"auth", transcript),
        host_to_viewer=_hkdf(ikm, salt, b"host->viewer", transcript),
        viewer_to_host=_hkdf(ikm, salt, b"viewer->host", transcript),
        transcript=transcript,
    )


def auth_mac(keys: SessionKeys) -> str:
    return hmac.new(keys.auth, b"viewer-auth" + keys.transcript, hashlib.sha256).hexdigest()


def _hex_field(message: dict, name: str, size: int) -> bytes:
    """Tam olarak size bayt, küçük harf onaltılık (boşluk, büyük harf, ASCII dışı karakter yok)."""
    value = message.get(name)
    if not isinstance(value, str) or re.fullmatch(f"[0-9a-f]{{{size * 2}}}", value) is None:
        raise HandshakeError(f"El sıkışmada '{name}' alanı geçersiz.")
    return bytes.fromhex(value)


def _check_version(message: dict) -> None:
    version = remote_version(message)
    if version != PROTOCOL_VERSION:
        raise ProtocolVersionError(version_problem(version))


# ---------------------------------------------------------------- şifreli kanal
class SecureChannel:
    """Tek oturumun şifreli kanalı. seal/open tek başına thread-güvenli değildir; send() kilitlidir."""

    def __init__(self, send_key: bytes, recv_key: bytes, send_dir: int, recv_dir: int) -> None:
        self._send_aead = AESGCM(send_key)
        self._recv_aead = AESGCM(recv_key)
        self._send_prefix = bytes([send_dir, 0, 0, 0])
        self._recv_prefix = bytes([recv_dir, 0, 0, 0])
        self._send_counter = 0
        self._recv_counter = 0
        self._send_lock = threading.Lock()
        self._closed = False

    @classmethod
    def for_host(cls, keys: SessionKeys) -> "SecureChannel":
        return cls(keys.host_to_viewer, keys.viewer_to_host, DIR_HOST_TO_VIEWER, DIR_VIEWER_TO_HOST)

    @classmethod
    def for_viewer(cls, keys: SessionKeys) -> "SecureChannel":
        return cls(keys.viewer_to_host, keys.host_to_viewer, DIR_VIEWER_TO_HOST, DIR_HOST_TO_VIEWER)

    def seal(self, payload: bytes | bytearray | memoryview, kind: int) -> bytearray:
        """Tek tampon: başlık + şifreli metin + etiket (şifreleme doğrudan tampona yazılır)."""
        if self._send_counter >= MAX_COUNTER:
            raise SecureChannelError("Mesaj sayacı doldu; oturumu yeniden başlatın.")
        counter = self._send_counter
        self._send_counter += 1
        header = counter.to_bytes(COUNTER_BYTES, "big") + bytes([kind])
        nonce = self._send_prefix + header[:COUNTER_BYTES]
        if not _HAS_ENCRYPT_INTO:  # eski cryptography: bir kopya fazla
            return bytearray(header + self._send_aead.encrypt(nonce, bytes(payload), header))
        frame = bytearray(HEADER_BYTES + len(payload) + TAG_BYTES)
        frame[:HEADER_BYTES] = header
        self._send_aead.encrypt_into(nonce, payload, header, memoryview(frame)[HEADER_BYTES:])
        return frame

    def seal_json(self, message: dict) -> bytearray:
        return self.seal(json.dumps(message).encode("utf-8"), KIND_JSON)

    def open(self, frame: bytes | bytearray | memoryview) -> tuple[int, bytes]:
        """(tür, açık metin) döner; doğrulanamazsa SecureChannelError."""
        if isinstance(frame, str):
            raise SecureChannelError("Şifresiz mesaj alındı.")
        if len(frame) < HEADER_BYTES + TAG_BYTES:
            raise SecureChannelError("Şifreli mesaj çok kısa.")
        view = memoryview(frame)
        header = bytes(view[:HEADER_BYTES])
        counter = int.from_bytes(header[:COUNTER_BYTES], "big")
        if counter != self._recv_counter:
            raise SecureChannelError(f"Mesaj sırası bozuk (beklenen {self._recv_counter}, gelen {counter}): "
                                     "tekrar ya da sıra dışı mesaj.")
        kind = header[COUNTER_BYTES]
        if kind not in (KIND_JSON, KIND_BINARY):
            raise SecureChannelError("Bilinmeyen şifreli mesaj türü.")
        try:
            plain = self._recv_aead.decrypt(self._recv_prefix + header[:COUNTER_BYTES], view[HEADER_BYTES:], header)
        except InvalidTag as exc:
            raise SecureChannelError("Şifreli mesaj doğrulanamadı (değiştirilmiş ya da yanlış anahtar).") from exc
        self._recv_counter += 1
        return kind, plain

    def open_message(self, frame: bytes | bytearray | memoryview) -> dict | bytes:
        """JSON mesajı dict olarak, ikili mesajı bytes olarak döner."""
        kind, plain = self.open(frame)
        if kind == KIND_BINARY:
            return plain
        try:
            data = json.loads(plain)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SecureChannelError("Şifreli JSON mesajı çözülemedi.") from exc
        if not isinstance(data, dict):
            raise SecureChannelError("Şifreli JSON mesajı nesne değil.")
        return data

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        """Oturum bitti: bundan sonraki send() çağrıları sessizce atılır (eski oturumun thread'leri
        yeni oturuma mesaj sızdıramaz). Kilit almaz; sürmekte olan bir gönderimi beklemez."""
        self._closed = True

    def send(self, transmit: Callable[[bytearray], None], payload: dict | bytes | bytearray) -> bool:
        """Şifrele ve gönder; kanal kapalıysa göndermez ve False döner.

        Sayaç sırası = kablodaki sıra olsun diye şifreleme ve transmit aynı kilit altındadır. Bu kilit
        yalnızca burada alınır ve transmit (websockets send) bizim koda geri çağrı yapmaz, bu yüzden
        kilitlenme (deadlock) olmaz: en kötü durumda dolu bir sokette transmit, sokete yer açılana ya da
        bağlantı kapanana (ConnectionClosed) kadar bekler; bu, şifrelemeden önce de böyleydi.
        """
        with self._send_lock:
            if self._closed:
                return False
            frame = self.seal_json(payload) if isinstance(payload, dict) else self.seal(payload, KIND_BINARY)
            transmit(frame)
            return True


# ---------------------------------------------------------------- el sıkışma
class HostHandshake:
    """Paylaşan taraf: challenge üretir, auth'u doğrular, şifreli kanalı verir."""

    def __init__(self) -> None:
        self.nonce = secrets.token_bytes(NONCE_BYTES)
        self._private = X25519PrivateKey.generate()
        self.public = self._private.public_key().public_bytes_raw()

    def challenge(self) -> dict:
        return {"type": "challenge", "v": PROTOCOL_VERSION, "nonce": self.nonce.hex(), "pub": self.public.hex()}

    def verify(self, password: str, auth: dict) -> SecureChannel | None:
        """Parola doğruysa kanal, yanlışsa None. Sürüm farkı ProtocolVersionError, bozuk mesaj HandshakeError."""
        _check_version(auth)
        viewer_nonce = _hex_field(auth, "nonce", NONCE_BYTES)
        viewer_pub = _hex_field(auth, "pub", PUBLIC_KEY_BYTES)
        mac = _hex_field(auth, "mac", MAC_HEX_CHARS // 2)  # pahalı scrypt'ten önce biçim denetimi
        try:
            shared = self._private.exchange(X25519PublicKey.from_public_bytes(viewer_pub))
        except ValueError as exc:  # sıfır / küçük alt grup anahtarı
            raise HandshakeError("Karşı tarafın anahtarı geçersiz.") from exc
        keys = derive_keys(password, self.nonce, viewer_nonce, self.public, viewer_pub, shared)
        if not hmac.compare_digest(bytes.fromhex(auth_mac(keys)), mac):  # bayt karşılaştırması
            return None
        return SecureChannel.for_host(keys)


def viewer_respond(password: str, challenge: dict) -> tuple[dict, SecureChannel]:
    """Bağlanan taraf: challenge'a auth mesajı ve şifreli kanalla cevap verir."""
    _check_version(challenge)
    host_nonce = _hex_field(challenge, "nonce", NONCE_BYTES)
    host_pub = _hex_field(challenge, "pub", PUBLIC_KEY_BYTES)
    private = X25519PrivateKey.generate()
    viewer_pub = private.public_key().public_bytes_raw()
    viewer_nonce = secrets.token_bytes(NONCE_BYTES)
    try:
        shared = private.exchange(X25519PublicKey.from_public_bytes(host_pub))
    except ValueError as exc:
        raise HandshakeError("Karşı tarafın anahtarı geçersiz.") from exc
    keys = derive_keys(password, host_nonce, viewer_nonce, host_pub, viewer_pub, shared)
    message = {"type": "auth", "v": PROTOCOL_VERSION, "nonce": viewer_nonce.hex(),
               "pub": viewer_pub.hex(), "mac": auth_mac(keys)}
    return message, SecureChannel.for_viewer(keys)
