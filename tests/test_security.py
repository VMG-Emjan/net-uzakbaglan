"""Güvenlik testleri: oturum şifrelemesi, el sıkışma, sürüm uyuşmazlığı, internet tanışma anahtarı,
yalnız yerel ağ dinleme ve oturum uyarı şeridi."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import secrets
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from websockets.exceptions import ConnectionClosed  # noqa: E402
from websockets.sync.client import connect  # noqa: E402

import lan  # noqa: E402
from host import HostCallbacks, HostSession, peer_identity  # noqa: E402
from p2p import seal, signal_key, topic_for, unseal  # noqa: E402
from secure import (  # noqa: E402
    HEADER_BYTES,
    PROTOCOL_VERSION,
    HandshakeError,
    HostHandshake,
    ProtocolVersionError,
    SecureChannel,
    SecureChannelError,
    derive_keys,
    viewer_respond,
)
from video import pack_frame  # noqa: E402
from test_end_to_end import FakeCapture, FakeInjector, make_viewer, server_url, wait_for  # noqa: E402,F401

PASSWORD = "abc123"
BASE = dict(password=PASSWORD, host_nonce=b"\x01" * 16, viewer_nonce=b"\x02" * 16,
            host_pub=b"\x03" * 32, viewer_pub=b"\x04" * 32, shared_secret=b"\x05" * 32)


def channel_pair() -> tuple[SecureChannel, SecureChannel]:
    keys = derive_keys(**BASE)
    return SecureChannel.for_host(keys), SecureChannel.for_viewer(keys)


# ---------------------------------------------------------------- anahtar türetme
def test_same_inputs_give_same_keys_and_password_is_normalized():
    assert derive_keys(**BASE) == derive_keys(**BASE)
    assert derive_keys(**BASE) == derive_keys(**{**BASE, "password": " ABC123 "})


@pytest.mark.parametrize("field, value", [
    ("host_nonce", b"\x11" * 16), ("viewer_nonce", b"\x12" * 16), ("host_pub", b"\x13" * 32),
    ("viewer_pub", b"\x14" * 32), ("shared_secret", b"\x15" * 32), ("password", "baska1"),
])
def test_any_changed_input_changes_every_key(field, value):
    a, b = derive_keys(**BASE), derive_keys(**{**BASE, field: value})
    assert a.auth != b.auth and a.host_to_viewer != b.host_to_viewer and a.viewer_to_host != b.viewer_to_host


def test_keys_are_separated_by_direction_and_purpose():
    keys = derive_keys(**BASE)
    assert len({keys.auth, keys.host_to_viewer, keys.viewer_to_host}) == 3
    host, viewer = channel_pair()
    frame = host.seal_json({"type": "x"})
    with pytest.raises(SecureChannelError):
        host.open(frame)  # paylaşanın kendi mesajı ona geri yansıtılırsa açılmaz
    assert viewer.open_message(frame) == {"type": "x"}


def test_handshake_gives_matching_channels_and_rejects_wrong_password():
    handshake = HostHandshake()
    challenge = handshake.challenge()
    assert challenge["v"] == PROTOCOL_VERSION and len(bytes.fromhex(challenge["pub"])) == 32
    auth, viewer = viewer_respond(PASSWORD, challenge)
    assert PASSWORD not in json.dumps(auth)  # şifre ağa gitmez
    host = handshake.verify(PASSWORD, auth)
    assert host is not None
    assert host.open_message(viewer.seal_json({"type": "hello"})) == {"type": "hello"}

    other = HostHandshake()
    wrong_auth, _ = viewer_respond("yanlis1", other.challenge())
    assert other.verify(PASSWORD, wrong_auth) is None


def test_each_session_gets_fresh_keys():
    frames = []
    for _ in range(2):
        handshake = HostHandshake()
        auth, viewer = viewer_respond(PASSWORD, handshake.challenge())
        frames.append((handshake.verify(PASSWORD, auth), viewer.seal_json({"type": "same"})))
    (host_a, frame_a), (host_b, frame_b) = frames
    assert frame_a != frame_b
    with pytest.raises(SecureChannelError):
        host_b.open(frame_a)  # bir oturumun mesajı başka oturumda geçersiz


@pytest.mark.parametrize("auth", [
    {"type": "auth", "v": PROTOCOL_VERSION, "nonce": "zz", "pub": "00" * 32, "mac": "x"},
    {"type": "auth", "v": PROTOCOL_VERSION, "nonce": "00" * 16, "pub": "00" * 31, "mac": "x"},
    {"type": "auth", "v": PROTOCOL_VERSION, "nonce": "00" * 16, "pub": "00" * 32},
    {"type": "auth", "v": PROTOCOL_VERSION, "nonce": "00" * 16, "pub": "00" * 32, "mac": "x"},  # sıfır anahtar
])
def test_malformed_auth_is_rejected(auth):
    with pytest.raises(HandshakeError):
        HostHandshake().verify(PASSWORD, auth)


# ---------------------------------------------------------------- şifreli mesajlar
def test_roundtrip_json_and_binary_both_directions():
    host, viewer = channel_pair()
    big = secrets.token_bytes(1_000_000)
    for sender, receiver in ((host, viewer), (viewer, host)):
        assert receiver.open_message(sender.seal_json({"type": "ack", "seq": 7, "ş": "ğ"})) == \
            {"type": "ack", "seq": 7, "ş": "ğ"}
        assert receiver.open_message(sender.seal(big, 1)) == big
        assert receiver.open_message(sender.seal(memoryview(bytearray(b"abc")), 1)) == b"abc"
        assert receiver.open_message(sender.seal(b"", 1)) == b""


def test_ciphertext_does_not_contain_plaintext():
    host, _viewer = channel_pair()
    frame = host.seal_json({"type": "clipboard", "text": "gizli-pano-metni"})
    assert b"gizli-pano-metni" not in frame and b"clipboard" not in frame


@pytest.mark.parametrize("position", [0, 7, HEADER_BYTES - 1, HEADER_BYTES, HEADER_BYTES + 5, -1])
def test_tampered_frame_is_rejected(position):
    host, viewer = channel_pair()
    frame = host.seal(b"x" * 64, 1)
    tampered = bytearray(frame)
    tampered[position] ^= 0x01
    with pytest.raises(SecureChannelError):
        viewer.open(bytes(tampered))
    assert viewer.open(bytes(frame)) == (1, b"x" * 64)  # sağlam mesaj hâlâ açılır


def test_replay_and_out_of_order_are_rejected():
    host, viewer = channel_pair()
    first, second, third = (host.seal_json({"n": n}) for n in range(3))
    assert viewer.open_message(first) == {"n": 0}
    with pytest.raises(SecureChannelError, match="sıra"):
        viewer.open(first)   # tekrar
    with pytest.raises(SecureChannelError, match="sıra"):
        viewer.open(third)   # atlama / sıra dışı
    assert viewer.open_message(second) == {"n": 1}
    assert viewer.open_message(third) == {"n": 2}


@pytest.mark.parametrize("bad", ['{"type": "input"}', b"", b"\x00" * 10])
def test_plaintext_or_short_frames_are_rejected(bad):
    _host, viewer = channel_pair()
    with pytest.raises(SecureChannelError):
        viewer.open(bad)


def test_concurrent_senders_keep_counter_order():
    """Görüntü, imleç, pano, dosya farklı thread'lerden gönderir: sayaç sırası = gönderim sırası olmalı."""
    host, viewer = channel_pair()
    wire: list = []
    lock = threading.Lock()

    def transmit(frame):
        with lock:
            wire.append(bytes(frame))

    def worker(n):
        for i in range(200):
            host.send(transmit, {"t": n, "i": i} if i % 2 else secrets.token_bytes(100))

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(wire) == 800
    for frame in wire:
        viewer.open(frame)


# ---------------------------------------------------------------- uçtan uca: gerçek host / viewer
def _host(url, consent=True, **callbacks):
    state: dict = {"id": "", "session": None, "status": [], "peer": None, "injectors": []}

    def injector_factory(monitor):
        state["injectors"].append(FakeInjector(monitor))
        return state["injectors"][-1]

    cbs = HostCallbacks(on_status=state["status"].append, on_registered=lambda i: state.__setitem__("id", i),
                        on_password=lambda _p: None, on_session=lambda a: state.__setitem__("session", a),
                        ask_consent=lambda reply: reply(consent),
                        on_peer=lambda info: state.__setitem__("peer", info), **callbacks)
    host = HostSession(url, cbs, capture_factory=FakeCapture, injector_factory=injector_factory, cursor_factory=None)
    host.start()
    assert wait_for(lambda: state["id"])
    return host, state


def open_ws(url: str):
    """Elle kapatılacak bağlantı (websockets 17: bağlam yöneticisine girilmeden kullanılmasın)."""
    return connect(url).__enter__()


class RawViewer:
    """Elle sürülen izleyici: el sıkışmayı secure.py ile yapar, sonra istediğimizi gönderir."""

    def __init__(self, url: str, host_id: str, password: str) -> None:
        self.ws = open_ws(url)
        self.ws.send(json.dumps({"type": "connect", "id": host_id}))
        assert json.loads(self.ws.recv(5))["type"] == "paired"
        self.challenge = json.loads(self.ws.recv(5))
        self.password = password

    def authenticate(self, hello: dict | None = None) -> SecureChannel:
        auth, channel = viewer_respond(self.password, self.challenge)
        self.ws.send(json.dumps(auth))
        channel.send(self.ws.send, {"type": "hello", **(hello or {})})
        self.channel = channel
        return channel

    def next_secure(self):
        while True:
            message = self.ws.recv(5)
            if isinstance(message, bytes):
                return self.channel.open_message(message)

    def wait_peer_left(self) -> None:
        """Aracı sunucu eşleşmeyi bozdu: bir sonraki bağlanan "meşgul" cevabı almaz."""
        while True:
            message = self.ws.recv(5)
            if isinstance(message, str) and json.loads(message).get("type") == "peer_left":
                return


def test_session_traffic_is_encrypted_and_identity_reaches_consent(server_url):
    host, state = _host(server_url)
    viewer = RawViewer(server_url, state["id"], host.password)
    try:
        channel = viewer.authenticate({"name": "MUHASEBE-PC" + "x" * 100, "id": "123456789"})
        auth_ok = viewer.next_secure()
        assert auth_ok["type"] == "auth_ok" and auth_ok["width"] == 800
        assert state["peer"] == {"name": ("MUHASEBE-PC" + "x" * 100)[:64], "id": "123456789"}
        frame = viewer.next_secure()
        assert isinstance(frame, bytes) and b"FRAME-" in frame  # görüntü yalnız şifreli kanaldan geldi
        channel.send(viewer.ws.send, {"type": "input", "kind": "key", "token": {"c": "a"}, "down": True})
        assert wait_for(lambda: state["injectors"] and state["injectors"][0].events)
    finally:
        viewer.ws.close()
        host.stop()


@pytest.mark.parametrize("attack", ["plaintext", "replay", "tamper"])
def test_host_closes_session_on_unauthenticated_input(server_url, attack):
    host, state = _host(server_url)
    viewer = RawViewer(server_url, state["id"], host.password)
    try:
        channel = viewer.authenticate()
        assert viewer.next_secure()["type"] == "auth_ok"
        key_a = {"type": "input", "kind": "key", "token": {"c": "a"}, "down": True}
        if attack == "plaintext":
            viewer.ws.send(json.dumps(key_a))
        else:
            frame = channel.seal_json(key_a)
            if attack == "replay":
                viewer.ws.send(frame)
                viewer.ws.send(frame)
            else:
                frame[-1] ^= 0x01
                viewer.ws.send(frame)
        assert wait_for(lambda: state["session"] is False), "oturum kapanmadı"
        assert any("Güvenlik denetimi" in s for s in state["status"])
        events = [e for e in state["injectors"][0].events if e[0] == "key"]
        assert events == ([("key", {"c": "a"}, True)] if attack == "replay" else [])  # tekrar uygulanmadı
    finally:
        viewer.ws.close()
        host.stop()


class RawHost:
    """Elle sürülen paylaşan: aracı sunucuya kaydolur."""

    def __init__(self, url: str) -> None:
        self.ws = open_ws(url)
        self.ws.send(json.dumps({"type": "register"}))
        self.id = json.loads(self.ws.recv(5))["id"]

    def wait_joined(self) -> None:
        assert json.loads(self.ws.recv(5))["type"] == "peer_joined"


def _secure_raw_host(url):
    raw = RawHost(url)
    client, vstate = make_viewer(url, raw.id, PASSWORD)
    raw.wait_joined()
    handshake = HostHandshake()
    raw.ws.send(json.dumps(handshake.challenge()))
    channel = handshake.verify(PASSWORD, json.loads(raw.ws.recv(5)))
    assert channel is not None
    assert channel.open_message(raw.ws.recv(5))["type"] == "hello"
    channel.send(raw.ws.send, {"type": "auth_ok", "width": 640, "height": 480, "encoder": "x"})
    assert wait_for(lambda: vstate["ready"] == (640, 480))
    return raw, channel, client, vstate


@pytest.mark.parametrize("attack", ["plaintext", "replay", "tamper"])
def test_viewer_disconnects_on_unauthenticated_message(server_url, attack):
    raw, channel, client, vstate = _secure_raw_host(server_url)
    try:
        if attack == "plaintext":
            raw.ws.send(json.dumps({"type": "cursor", "id": 1, "x": 0.5, "y": 0.5, "visible": True}))
        else:
            frame = channel.seal(pack_frame(1, True, b"x"), 1)
            if attack == "tamper":
                frame[HEADER_BYTES] ^= 0x01
            raw.ws.send(frame)
            if attack == "replay":
                raw.ws.send(frame)
        assert wait_for(lambda: vstate["errors"]), "izleyici bağlantıyı kesmedi"
        assert "Güvenlik denetimi" in vstate["errors"][0]
        assert wait_for(lambda: vstate["closed"])
    finally:
        client.close()
        raw.ws.close()


# ---------------------------------------------------------------- sürüm uyuşmazlığı
def test_old_viewer_gets_update_message(server_url):
    host, state = _host(server_url)
    old = RawViewer(server_url, state["id"], host.password)
    try:
        assert old.challenge["v"] == PROTOCOL_VERSION
        old.ws.send(json.dumps({"type": "auth", "mac": "00" * 32}))  # protokol 1: yalnız HMAC
        reply = json.loads(old.ws.recv(5))
        assert reply["type"] == "error"
        assert "güncelleyin" in reply["message"] and "bu bilgisayardaki" in reply["message"]
        assert wait_for(lambda: any("eski sürüm" in s for s in state["status"]))  # durum gönderimden hemen sonra
        assert state["injectors"] == []
    finally:
        old.ws.close()
        host.stop()


def test_new_viewer_reports_old_host():
    with pytest.raises(ProtocolVersionError, match="güncelleyin"):
        viewer_respond(PASSWORD, {"type": "challenge", "nonce": "ab" * 16})


def test_old_host_end_to_end_message(server_url):
    raw = RawHost(server_url)
    client, vstate = make_viewer(server_url, raw.id, PASSWORD)
    try:
        raw.wait_joined()
        raw.ws.send(json.dumps({"type": "challenge", "nonce": "ab" * 16}))  # protokol 1 paylaşan
        assert wait_for(lambda: vstate["errors"])
        assert "eski sürüm" in vstate["errors"][0] and "karşı bilgisayardaki programı güncelleyin" in vstate["errors"][0]
        assert wait_for(lambda: vstate["closed"])
    finally:
        client.close()
        raw.ws.close()


def test_wrong_password_fails_handshake_end_to_end(server_url):
    host, state = _host(server_url)
    client, vstate = make_viewer(server_url, state["id"], "yanlis1")
    try:
        assert wait_for(lambda: vstate["errors"])
        assert "Şifre yanlış" in vstate["errors"][0]
        assert state["peer"] is None and state["injectors"] == []
    finally:
        client.close()
        host.stop()


def test_peer_identity_is_sanitized():
    assert peer_identity({"name": "  PC\x07-1 ", "id": "123456789"}) == {"name": "PC-1", "id": "123456789"}
    assert peer_identity({"name": 5, "id": "12345"}) == {"name": "", "id": ""}
    assert peer_identity({"name": "x", "id": "١٢٣٤٥٦٧٨٩"}) == {"name": "x", "id": ""}  # yalnız ASCII rakam


# ---------------------------------------------------------------- internet tanışma anahtarı
def test_signal_key_needs_the_password_not_just_the_id():
    machine_id = "123456789"
    key = signal_key(PASSWORD, machine_id)
    offer = seal(key, {"kind": "offer", "sdp": "v=0"})
    assert key == signal_key(PASSWORD, machine_id)
    assert key != signal_key("baska1", machine_id) and key != signal_key(PASSWORD, "987654321")
    id_only_keys = [
        hashlib.sha256(f"uzakbaglan-sinyal:{machine_id}".encode()).digest(),  # v1 anahtarı
        hashlib.sha256(machine_id.encode()).digest(),
        hashlib.sha256(topic_for(machine_id).encode()).digest(),
        bytes.fromhex(topic_for(machine_id).rsplit("-", 1)[1] * 2),
    ]
    assert all(unseal(k, offer) is None for k in id_only_keys)
    assert unseal(key, offer) == {"kind": "offer", "sdp": "v=0"}
    assert key.hex() not in topic_for(machine_id)
    assert topic_for(machine_id) == topic_for(machine_id) and topic_for(machine_id) != topic_for("987654321")


# ---------------------------------------------------------------- yalnız yerel ağ
@pytest.mark.parametrize("ip, allowed", [
    ("10.1.2.3", True), ("172.16.0.1", True), ("172.31.255.255", True), ("192.168.1.5", True),
    ("127.0.0.1", True), ("::ffff:192.168.1.5", True),
    ("172.32.0.1", False), ("8.8.8.8", False), ("100.64.0.1", False), ("169.254.1.1", False),
    ("::ffff:8.8.8.8", False), ("2001:db8::1", False), ("fe80::1", False), ("bozuk", False), ("", False),
])
def test_lan_address_filter(ip, allowed):
    assert lan.is_lan_address(ip) is allowed


def test_extra_networks_from_config():
    networks = lan.configured_networks({"lan_networks": ["100.64.0.0/10", "bozuk"]})
    assert lan.is_lan_address("100.64.0.1", networks)
    assert not lan.is_lan_address("8.8.8.8", networks)


def test_bind_addresses_are_lan_only(monkeypatch):
    monkeypatch.setattr(lan, "local_ipv4_addresses",
                        lambda: ["10.0.0.5", "127.0.0.1", "169.254.3.3", "192.168.1.20", "8.8.4.4"])
    assert lan.lan_bind_addresses() == ["127.0.0.1", "10.0.0.5", "192.168.1.20"]


def test_embedded_relay_listens_only_on_lan_addresses():
    relay = lan.EmbeddedRelay()
    relay.start()
    try:
        assert relay.addresses[0] == "127.0.0.1"
        assert "0.0.0.0" not in relay.addresses and all(lan.is_lan_address(a) for a in relay.addresses)
        with connect(f"ws://127.0.0.1:{relay.port}") as ws:
            ws.send(json.dumps({"type": "register", "id": "123456789"}))
            assert json.loads(ws.recv(5))["type"] == "registered"
    finally:
        relay.stop()


def test_embedded_relay_refuses_sources_outside_allowed_networks(caplog):
    relay = lan.EmbeddedRelay(networks=(ipaddress.ip_network("10.0.0.0/8"),))  # 127.0.0.1 izinli değil
    relay.start()
    try:
        with caplog.at_level(logging.WARNING, logger="lan"), connect(f"ws://127.0.0.1:{relay.port}") as ws:
            with pytest.raises(ConnectionClosed) as info:
                ws.send(json.dumps({"type": "register"}))
                ws.recv(5)
        assert info.value.rcvd.code == lan.POLICY_VIOLATION
        assert any("reddedildi" in r.getMessage() and "127.0.0.1" in r.getMessage() for r in caplog.records)
    finally:
        relay.stop()


def test_discovery_answers_lan_and_refuses_other_sources(caplog):
    machine_id = str(100_000_000 + secrets.randbelow(900_000_000))
    responder = lan.DiscoveryResponder(machine_id, 5555)
    responder.start(["127.0.0.1"])
    try:
        assert lan.discover(machine_id, networks=lan.DEFAULT_LAN_NETWORKS) == ("127.0.0.1", 5555)
    finally:
        responder.stop()
    strict = lan.DiscoveryResponder(machine_id, 5555, networks=(ipaddress.ip_network("10.0.0.0/8"),))
    strict.start(["127.0.0.1"])
    try:
        with caplog.at_level(logging.WARNING, logger="lan"):
            assert lan.discover(machine_id, timeout=0.6, networks=lan.DEFAULT_LAN_NETWORKS) is None
        assert any("Keşif sorusu reddedildi" in r.getMessage() for r in caplog.records)
    finally:
        strict.stop()


# ---------------------------------------------------------------- oturum uyarı şeridi
def test_session_banner_stays_on_top_and_cannot_be_closed(tk_root):
    import ctypes
    import tkinter as tk

    from banner import SessionBanner, bring_to_front, peer_label

    root = tk_root
    root.deiconify()
    ended: list = []
    banner = SessionBanner(root, lambda: ended.append(True))
    try:
        banner.show("⚠ Ekranınız uzaktan görüntüleniyor — " + peer_label({"name": "PC-1", "id": "123456789"}))
        root.update()
        top = banner.window
        assert banner.visible and int(top.attributes("-topmost")) == 1 and top.overrideredirect()
        root.iconify()  # ana pencere küçültülse de şerit görünür kalır
        ctypes.WinDLL("user32").PostMessageW(int(top.wm_frame(), 16), 0x0010, 0, 0)  # WM_CLOSE
        for _ in range(20):
            root.update()
            threading.Event().wait(0.02)
        assert banner.visible, "şerit kapatılabildi ya da küçültülen pencereyle kayboldu"
        next(w for w in top.winfo_children() if isinstance(w, tk.Button)).invoke()
        assert ended == [True]
        banner.hide()
        root.update()
        assert not banner.visible
        bring_to_front(root)
        root.update()
        assert root.state() == "normal"
    finally:
        banner.destroy()
        root.withdraw()


def test_peer_label():
    from banner import peer_label

    assert peer_label({"name": "PC-1", "id": "123456789"}) == "PC-1 (ID 123 456 789)"
    assert peer_label({"id": "123456789"}) == "ID 123 456 789"
    assert peer_label({}) == "bilinmeyen bilgisayar"


def test_diagnose_reports_working_encryption():
    import diagnose

    line = diagnose.encryption_line()
    assert line.startswith("Oturum şifrelemesi: çalışıyor") and "AES-256-GCM" in line
