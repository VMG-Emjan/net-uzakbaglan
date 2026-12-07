"""Gerçek aracı sunucu + sahte ekran/girdi ile uçtan uca testler."""
from __future__ import annotations

import asyncio
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from common import is_valid_token, key_token  # noqa: E402
from host import HostCallbacks, HostSession, Monitor  # noqa: E402
from relay_server import run  # noqa: E402
from video import unpack_frame  # noqa: E402
from viewer import ViewerCallbacks, ViewerClient  # noqa: E402

TIMEOUT = 5.0


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server_url() -> str:
    port = free_port()
    threading.Thread(target=lambda: asyncio.run(run("127.0.0.1", port)), daemon=True).start()
    deadline = time.time() + TIMEOUT
    while time.time() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return f"ws://127.0.0.1:{port}"
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("sunucu başlamadı")


class FakeCapture:
    """Sahte görüntü kaynağı: her çağrıda yeni bir "kare" üretir."""

    def __init__(self) -> None:
        self.monitor = Monitor(0, 0, 800, 600)
        self.label = "Sahte"
        self.n = 0
        self.keyframes: list[int] = []
        self.bitrates: list[int] = []

    def next_packet(self, force_keyframe: bool):
        self.n += 1
        if force_keyframe:
            self.keyframes.append(self.n)
        return b"FRAME-%d" % self.n, force_keyframe

    def set_bitrate(self, bitrate: int) -> None:
        self.bitrates.append(bitrate)

    def close(self) -> None:
        pass


class FakeInjector:
    def __init__(self, _monitor: Monitor) -> None:
        self.events: list = []

    def mouse_move(self, nx, ny):
        self.events.append(("move", nx, ny))

    def mouse_button(self, button, down):
        self.events.append(("button", button, down))

    def scroll(self, dy):
        self.events.append(("scroll", dy))

    def key(self, token, down):
        self.events.append(("key", token, down))

    def release_all(self):
        self.events.append(("release_all",))


def wait_for(predicate, timeout=TIMEOUT) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def make_host(url: str, consent: bool, injectors: list):
    state: dict = {"id": "", "session": None, "status": []}

    def injector_factory(monitor):
        inj = FakeInjector(monitor)
        injectors.append(inj)
        return inj

    callbacks = HostCallbacks(
        on_status=state["status"].append,
        on_registered=lambda i: state.__setitem__("id", i),
        on_password=lambda _p: None,
        on_session=lambda a: state.__setitem__("session", a),
        ask_consent=lambda reply: reply(consent),
    )
    host = HostSession(url, callbacks, capture_factory=FakeCapture, injector_factory=injector_factory)
    host.start()
    assert wait_for(lambda: state["id"]), "host kaydolamadı"
    return host, state


def make_viewer(url: str, partner: str, password: str, auto_ack: bool = True):
    st: dict = {"ready": False, "frames": [], "errors": [], "closed": False}

    def on_frame(data: bytes) -> None:
        seq, key, payload = unpack_frame(data)
        st["frames"].append((seq, key, payload))
        if auto_ack:
            client.ack(seq)

    cbs = ViewerCallbacks(
        on_status=lambda _s: None,
        on_ready=lambda w, h: st.__setitem__("ready", (w, h)),
        on_frame=on_frame,
        on_error=st["errors"].append,
        on_closed=lambda: st.__setitem__("closed", True),
    )
    client = ViewerClient(url, partner, password, cbs)
    client.start()
    return client, st


def test_auth_helpers():
    from secure import HostHandshake, viewer_respond

    for typed in ("abc123", "ABC123 "):  # büyük/küçük harf ve boşluk önemsiz
        handshake = HostHandshake()
        auth, _channel = viewer_respond(typed, handshake.challenge())
        assert handshake.verify("abc123", auth) is not None
    handshake = HostHandshake()
    auth, _channel = viewer_respond("yanlis", handshake.challenge())
    assert handshake.verify("abc123", auth) is None


def test_key_tokens():
    assert key_token("Return", "\r") == {"k": "enter"}
    assert key_token("c", "\x03") == {"c": "c"}  # Ctrl+C
    assert key_token("odiaeresis", "ö") == {"c": "ö"}
    assert key_token("Unknown_Key", "") is None
    assert is_valid_token({"k": "enter"})
    assert not is_valid_token({"k": "__class__"})
    assert not is_valid_token({"c": "ab"})


def test_correct_password_streams_and_controls(server_url):
    injectors: list = []
    host, hstate = make_host(server_url, consent=True, injectors=injectors)
    client, vstate = make_viewer(server_url, hstate["id"], host.password)
    try:
        assert wait_for(lambda: vstate["ready"] == (800, 600))
        assert wait_for(lambda: len(vstate["frames"]) >= 3), "kare akışı yok"
        assert hstate["session"] is True
        assert vstate["frames"][0][1] is True, "ilk kare tam kare olmalı"
        assert client.remote_info.get("encoder") == "Sahte"
        client.send_input({"kind": "move", "x": 0.5, "y": 2.0})  # 2.0 -> 1.0'a kırpılmalı
        client.send_input({"kind": "button", "button": "left", "down": True})
        client.send_input({"kind": "button", "button": "evil", "down": True})  # reddedilmeli
        client.send_input({"kind": "key", "token": {"c": "a"}, "down": True})
        assert wait_for(lambda: len(injectors[0].events) >= 3)
        assert injectors[0].events[:3] == [("move", 0.5, 1.0), ("button", "left", True), ("key", {"c": "a"}, True)]
    finally:
        client.close()
    assert wait_for(lambda: hstate["session"] is False), "host oturumu kapatmadı"
    assert ("release_all",) in injectors[0].events
    host.stop()


def test_wrong_password_rejected(server_url):
    injectors: list = []
    host, hstate = make_host(server_url, consent=True, injectors=injectors)
    client, vstate = make_viewer(server_url, hstate["id"], "yanlis1")
    assert wait_for(lambda: vstate["errors"])
    assert "Şifre yanlış" in vstate["errors"][0]
    assert vstate["frames"] == [] and injectors == []
    host.stop()


def test_user_denies_consent(server_url):
    injectors: list = []
    host, hstate = make_host(server_url, consent=False, injectors=injectors)
    client, vstate = make_viewer(server_url, hstate["id"], host.password)
    assert wait_for(lambda: vstate["errors"])
    assert "reddetti" in vstate["errors"][0]
    assert vstate["frames"] == [] and injectors == []
    host.stop()


def test_unknown_id(server_url):
    client, vstate = make_viewer(server_url, "123 456 789", "x")
    assert wait_for(lambda: vstate["errors"])
    assert "çevrim içi değil" in vstate["errors"][0]


def test_password_rotates_after_repeated_failures(server_url):
    host, hstate = make_host(server_url, consent=True, injectors=[])
    original = host.password
    for _ in range(5):
        client, vstate = make_viewer(server_url, hstate["id"], "yanlis1")
        assert wait_for(lambda: vstate["closed"])
    assert wait_for(lambda: host.password != original)
    host.stop()


def test_send_window_limits_frames_in_flight(server_url):
    """İzleyici onaylamazsa gönderen en fazla MAX_IN_FLIGHT kare yollar, onay gelince devam eder."""
    from host import MAX_IN_FLIGHT

    host, hstate = make_host(server_url, consent=True, injectors=[])
    client, vstate = make_viewer(server_url, hstate["id"], host.password, auto_ack=False)
    try:
        assert wait_for(lambda: len(vstate["frames"]) >= MAX_IN_FLIGHT)
        time.sleep(0.5)  # onay yokken yeni kare gelmemeli
        assert len(vstate["frames"]) == MAX_IN_FLIGHT
        client.ack(vstate["frames"][-1][0])
        assert wait_for(lambda: len(vstate["frames"]) >= 2 * MAX_IN_FLIGHT)
    finally:
        client.close()
        host.stop()


def test_keyframe_request_is_honoured(server_url):
    host, hstate = make_host(server_url, consent=True, injectors=[])
    client, vstate = make_viewer(server_url, hstate["id"], host.password)
    try:
        assert wait_for(lambda: len(vstate["frames"]) >= 5)
        assert [f[1] for f in vstate["frames"][1:5]] == [False] * 4  # yalnızca ilk kare tam
        before = len(vstate["frames"])
        client.request_keyframe()
        assert wait_for(lambda: any(f[1] for f in vstate["frames"][before:]))
    finally:
        client.close()
        host.stop()


def test_ack_with_bad_seq_is_ignored(server_url):
    host, hstate = make_host(server_url, consent=True, injectors=[])
    client, vstate = make_viewer(server_url, hstate["id"], host.password, auto_ack=False)
    try:
        assert wait_for(lambda: len(vstate["frames"]) >= 4)
        client.send({"type": "ack", "seq": "999"})   # tür yanlış
        client.send({"type": "ack", "seq": 10_000})  # gönderilmemiş kare
        time.sleep(0.4)
        assert len(vstate["frames"]) == 4
    finally:
        client.close()
        host.stop()
