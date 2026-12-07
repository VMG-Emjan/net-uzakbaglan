"""Güvenlik incelemesi sonrası sertleştirme testleri: bozuk el sıkışma, zaman aşımları, şifre biçimi,
sahte "registered", eski oturum mesajları, adres güncelleme, keşif portu ve uyarı şeridi."""
from __future__ import annotations

import json
import logging
import socket
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from websockets.exceptions import ConnectionClosed  # noqa: E402

import host as host_module  # noqa: E402
import lan  # noqa: E402
from common import PASSWORD_ALPHABET, PASSWORD_LENGTH, format_password, new_password  # noqa: E402
from secure import SCRYPT_N, HandshakeError, HostHandshake, normalize_password  # noqa: E402
from test_end_to_end import make_viewer, server_url, wait_for  # noqa: E402,F401
from test_security import BASE, RawHost, RawViewer, _host, channel_pair, open_ws  # noqa: E402

HEX64 = "00" * 32
GOOD = {"type": "auth", "v": 2, "nonce": "00" * 16, "pub": "11" * 32, "mac": HEX64}
MALFORMED = [
    {**GOOD, "mac": "é"},                      # ASCII dışı: compare_digest TypeError'ı (eski hata)
    {**GOOD, "mac": "é" * 64},
    {**GOOD, "mac": "00" * 31},                # kısa
    {**GOOD, "mac": "00" * 33},                # uzun
    {**GOOD, "mac": "zz" * 32},                # onaltılık değil
    {**GOOD, "mac": "00" * 31 + " 0"},         # araya boşluk
    {**GOOD, "mac": "AB" * 32},                # büyük harf (gerçek eş hep küçük harf yollar)
    {**GOOD, "mac": 5}, {**GOOD, "mac": None}, {**GOOD, "mac": ["00"]}, {**GOOD, "mac": {"a": 1}},
    {k: v for k, v in GOOD.items() if k != "mac"},
    {**GOOD, "nonce": 7}, {**GOOD, "nonce": None}, {**GOOD, "nonce": ["00"]},
    {**GOOD, "nonce": "00 " * 10 + "00"}, {**GOOD, "nonce": "٠" * 32}, {**GOOD, "nonce": "00" * 15},
    {**GOOD, "pub": 7}, {**GOOD, "pub": None}, {**GOOD, "pub": "11" * 31 + " 1"}, {**GOOD, "pub": "1" * 63},
    {**GOOD, "v": "2"}, {**GOOD, "v": True}, {**GOOD, "v": None},
]


# ---------------------------------------------------------------- H1: bozuk el sıkışma
@pytest.mark.parametrize("auth", MALFORMED)
def test_malformed_auth_raises_handshake_error_not_type_error(auth):
    with pytest.raises(HandshakeError):
        HostHandshake().verify("abcd2345", auth)


def test_host_keeps_serving_after_malformed_auth_burst(server_url):
    """Bozuk istekler ne host thread'ini düşürür ne de 5 hatalı deneme sayacına girer (şifre yenilenmez)."""
    host, state = _host(server_url)
    password = host.password
    try:
        for auth in MALFORMED[:8]:  # MAX_AUTH_FAILURES'tan fazla
            raw = RawViewer(server_url, state["id"], password)
            raw.ws.send(json.dumps(auth))
            reply = json.loads(raw.ws.recv(5))
            assert reply == {"type": "error", "message": "Geçersiz bağlantı isteği."}
            raw.wait_peer_left()  # aracı sunucu eşleşmeyi bozdu; sonraki istek "meşgul" almaz
            raw.ws.close()
        assert host.password == password
        client, vstate = make_viewer(server_url, state["id"], password)
        assert wait_for(lambda: len(vstate["frames"]) >= 3), vstate["errors"]
        client.close()
    finally:
        host.stop()


def test_unexpected_error_ends_only_the_current_session(server_url, monkeypatch):
    host, state = _host(server_url)
    original = host_module.HostSession._on_hello
    calls = []

    def broken_once(self, data):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("beklenmeyen")
        return original(self, data)

    monkeypatch.setattr(host_module.HostSession, "_on_hello", broken_once)
    try:
        first, first_state = make_viewer(server_url, state["id"], host.password)
        assert wait_for(lambda: first_state["closed"]), "ilk oturum kapanmadı"
        second, second_state = make_viewer(server_url, state["id"], host.password)
        assert wait_for(lambda: len(second_state["frames"]) >= 3), "host artık hizmet vermiyor"
        second.close()
    finally:
        host.stop()


def test_viewer_survives_malformed_challenge(server_url):
    raw = RawHost(server_url)
    client, vstate = make_viewer(server_url, raw.id, "abcd2345")
    try:
        raw.wait_joined()
        raw.ws.send(json.dumps({"type": "challenge", "v": 2, "nonce": "é" * 32, "pub": "11" * 32}))
        assert wait_for(lambda: vstate["errors"]) and wait_for(lambda: vstate["closed"])
        assert "Bağlantı kurulamadı" in vstate["errors"][0]
    finally:
        client.close()
        raw.ws.close()


# ---------------------------------------------------------------- M1: şifre biçimi ve scrypt
def test_password_is_eight_unambiguous_characters_shown_in_two_groups():
    password = new_password()
    assert len(password) == PASSWORD_LENGTH == 8 and set(password) <= set(PASSWORD_ALPHABET)
    assert not set("lo01") & set(PASSWORD_ALPHABET)
    assert format_password("abcd2345") == "abcd-2345"


@pytest.mark.parametrize("typed", ["abcd2345", "ABCD-2345", "abcd 2345", " AbCd-2345 ", "abcd\t-\t2345"])
def test_password_input_ignores_dash_space_and_case(typed):
    assert normalize_password(typed) == b"abcd2345"


def test_scrypt_cost_is_raised():
    assert SCRYPT_N == 2**16


def test_viewer_can_type_the_displayed_grouped_password(server_url):
    host, state = _host(server_url)
    typed = format_password(host.password).upper()  # ekranda görünen "abcd-2345", büyük harfle yazılmış
    client, vstate = make_viewer(server_url, state["id"], typed)
    try:
        assert wait_for(lambda: len(vstate["frames"]) >= 2), vstate["errors"]
    finally:
        client.close()
        host.stop()


# ---------------------------------------------------------------- M5: zaman aşımları
def test_silent_client_is_dropped_after_handshake_timeout(server_url, monkeypatch):
    monkeypatch.setattr(host_module, "HANDSHAKE_TIMEOUT_S", 0.5)
    host, state = _host(server_url)
    try:
        silent = RawViewer(server_url, state["id"], host.password)  # challenge alır, hiç cevap vermez
        reply = json.loads(silent.ws.recv(5))
        assert reply["type"] == "error" and "zaman aşımı" in reply["message"]
        silent.wait_peer_left()
        silent.ws.close()
        client, vstate = make_viewer(server_url, state["id"], host.password)  # paylaşan meşgul kalmadı
        assert wait_for(lambda: len(vstate["frames"]) >= 2), vstate["errors"]
        client.close()
    finally:
        host.stop()


def test_unanswered_consent_is_declined_and_stale_replies_are_ignored(server_url, monkeypatch):
    monkeypatch.setattr(host_module, "CONSENT_BACKSTOP_S", 0.6)
    replies: list = []
    host, state = _host(server_url)
    host.cb.ask_consent = replies.append  # onay penceresi hiç cevap vermiyor
    try:
        first, first_state = make_viewer(server_url, state["id"], host.password)
        assert wait_for(lambda: first_state["errors"])
        assert "zamanında cevap vermedi" in first_state["errors"][0]
        assert wait_for(lambda: first_state["closed"])
        threading.Event().wait(0.3)  # aracı sunucu paylaşanın "unpair"ını işlesin
        second, second_state = make_viewer(server_url, state["id"], host.password)
        assert wait_for(lambda: len(replies) == 2)
        replies[0](True)  # ilk (süresi dolmuş) isteğin geç gelen "evet"i ikinci oturumu açmamalı
        threading.Event().wait(0.3)
        assert second_state["frames"] == [] and not second_state["ready"]
        replies[1](True)
        assert wait_for(lambda: len(second_state["frames"]) >= 2)
        second.close()
    finally:
        host.stop()


# ---------------------------------------------------------------- L1: sahte "registered"
def test_spoofed_registered_from_peer_is_ignored_or_ends_session(server_url):
    host, state = _host(server_url)
    real_id = state["id"]
    try:
        before_auth = RawViewer(server_url, real_id, host.password)
        before_auth.ws.send(json.dumps({"type": "registered", "id": "999999999"}))  # el sıkışmadan önce: yok sayılır
        channel = before_auth.authenticate()
        assert before_auth.next_secure()["type"] == "auth_ok"
        assert state["id"] == real_id
        before_auth.ws.send(json.dumps({"type": "registered", "id": "888888888"}))  # oturumda: oturum kapanır
        assert wait_for(lambda: state["session"] is False)
        assert state["id"] == real_id
        assert channel is not None
        before_auth.ws.close()
    finally:
        host.stop()


# ---------------------------------------------------------------- L5: eski oturumun mesajları
def test_closed_channel_drops_sends():
    host_channel, _viewer = channel_pair()
    sent: list = []
    assert host_channel.send(sent.append, {"type": "x"}) is True
    host_channel.close()
    assert host_channel.send(sent.append, {"type": "y"}) is False
    assert len(sent) == 1


def test_stale_session_send_does_not_reach_new_session(server_url):
    host, state = _host(server_url)
    try:
        first, first_state = make_viewer(server_url, state["id"], host.password)
        assert wait_for(lambda: len(first_state["frames"]) >= 2)
        old_channel = host._channel
        first.close()
        assert wait_for(lambda: state["session"] is False)
        second, second_state = make_viewer(server_url, state["id"], host.password)
        assert wait_for(lambda: len(second_state["frames"]) >= 2)
        host._send({"type": "cursor", "id": 1, "x": 0.5, "y": 0.5, "visible": True}, old_channel)  # eski thread
        before = len(second_state["frames"])
        assert wait_for(lambda: len(second_state["frames"]) >= before + 3), "yeni oturum bozuldu"
        assert second_state["errors"] == []
        second.close()
    finally:
        host.stop()


# ---------------------------------------------------------------- M4: adres güncelleme
def _exclusive_tcp_blocker(address: str, port: int) -> socket.socket:
    sock = socket.socket()
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    sock.bind((address, port))
    sock.listen()
    return sock


def test_relay_retries_failed_binds_and_closes_removed_addresses(caplog):
    relay = lan.EmbeddedRelay()
    relay.start()
    try:
        blocker = _exclusive_tcp_blocker("127.0.0.2", relay.port)
        with caplog.at_level(logging.WARNING, logger="lan"):
            assert relay.update_addresses(["127.0.0.1", "127.0.0.2"]) == ["127.0.0.1"]
            assert relay.update_addresses(["127.0.0.1", "127.0.0.2"]) == ["127.0.0.1"]
        assert sum("127.0.0.2" in r.getMessage() for r in caplog.records) == 1  # aynı hata bir kez yazılır
        blocker.close()
        assert relay.update_addresses(["127.0.0.1", "127.0.0.2"]) == ["127.0.0.1", "127.0.0.2"]  # yeniden denendi
        ws = open_ws(f"ws://127.0.0.2:{relay.port}")
        ws.send(json.dumps({"type": "register", "id": "123123123"}))
        assert json.loads(ws.recv(5))["type"] == "registered"
        assert relay.update_addresses(["127.0.0.1"]) == ["127.0.0.1"]
        with pytest.raises(ConnectionClosed):
            ws.recv(5)  # kaldırılan adresteki açık bağlantı da kapandı
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.2", relay.port), timeout=1).close()
    finally:
        relay.stop()


def test_host_channels_refresh_follows_bound_addresses(monkeypatch):
    import channels
    from test_channels import start_channels

    host, _machine_id, state = start_channels(office_only=True)
    try:
        assert wait_for(lambda: state["ready"].get(channels.LAN))
        monkeypatch.setattr(channels, "lan_bind_addresses", lambda _n: ["127.0.0.1", "127.0.0.2"])
        assert host.refresh_addresses() == ["127.0.0.1", "127.0.0.2"]
        assert host._relay.addresses == ["127.0.0.1", "127.0.0.2"]
        monkeypatch.setattr(channels, "lan_bind_addresses", lambda _n: ["127.0.0.1"])
        assert host.refresh_addresses() == ["127.0.0.1"]
        assert host._relay.addresses == ["127.0.0.1"]
    finally:
        host.stop()


# ---------------------------------------------------------------- L6: keşif portu paylaşılmaz
@pytest.mark.skipif(not hasattr(socket, "SO_EXCLUSIVEADDRUSE"), reason="Windows'a özgü")
def test_discovery_port_cannot_be_taken_over_by_another_local_socket():
    first = lan.DiscoveryResponder("123456789", 5555)
    first.start(["127.0.0.1"])
    try:
        second = lan.DiscoveryResponder("987654321", 6666)
        with pytest.raises(OSError):
            second.start(["127.0.0.1"])
        intruder = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        intruder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with pytest.raises(OSError):
            intruder.bind(("127.0.0.1", lan.DISCOVERY_PORT))
        intruder.close()
    finally:
        first.stop()


# ---------------------------------------------------------------- M3 / M5: şerit ve onay penceresi
def _pump(root, seconds: float) -> None:
    deadline = threading.Event()
    timer = threading.Timer(seconds, deadline.set)
    timer.start()
    while not deadline.is_set():
        root.update()
        threading.Event().wait(0.02)


def _post_close(window) -> None:
    import ctypes

    ctypes.WinDLL("user32").PostMessageW(int(window.wm_frame(), 16), 0x0010, 0, 0)  # WM_CLOSE (X / Alt+F4)


def test_banner_cannot_be_dragged_and_returns_on_screen(tk_root, monkeypatch):
    import tkinter as tk

    import banner as banner_module

    monkeypatch.setattr(banner_module, "REASSERT_MS", 200)
    tk_root.deiconify()
    session_banner = banner_module.SessionBanner(tk_root, lambda: None)
    try:
        session_banner.show("⚠ deneme")
        _pump(tk_root, 0.3)
        top = session_banner.window
        home = session_banner.home_position()
        assert (top.winfo_x(), top.winfo_y()) == home
        label = next(w for w in top.winfo_children() if isinstance(w, tk.Label))
        label.event_generate("<ButtonPress-1>", x=5, y=5)
        label.event_generate("<B1-Motion>", x=-3000, y=-3000)
        label.event_generate("<ButtonRelease-1>", x=-3000, y=-3000)
        _pump(tk_root, 0.1)
        assert (top.winfo_x(), top.winfo_y()) == home, "şerit sürüklenebildi"
        top.geometry("+5000+5000")  # başka bir yolla ekran dışına itilse de
        tk_root.iconify()           # ve ana pencere küçültülse de
        _post_close(top)            # ve kapatılmaya çalışılsa da
        _pump(tk_root, 0.6)         # bir yeniden-üste-alma adımı
        x, y = top.winfo_x(), top.winfo_y()
        assert (x, y) == home and session_banner.visible
        assert 0 <= x and x + top.winfo_width() <= top.winfo_screenwidth() and 0 <= y < top.winfo_screenheight()
    finally:
        session_banner.destroy()
        tk_root.withdraw()


@pytest.mark.parametrize("action, expected", [("allow", True), ("deny", False), ("close", False),
                                              ("timeout", False)])
def test_consent_dialog_answers_once(tk_root, action, expected):
    from banner import ConsentDialog

    answers: list = []
    dialog = ConsentDialog(tk_root, "Bağlanmak isteyen: PC-1", answers.append, timeout_s=1)
    _pump(tk_root, 0.1)
    assert int(dialog.window.attributes("-topmost")) == 1
    if action == "allow":
        dialog.allow_button.invoke()
    elif action == "deny":
        dialog.deny_button.invoke()
    elif action == "close":
        _post_close(dialog.window)
    _pump(tk_root, 1.6 if action in ("close", "timeout") else 0.1)
    dialog.answer(not expected)  # ikinci cevap yok sayılır
    assert answers == [expected] and dialog.done


def test_base_constants_still_derive():
    # test_security.BASE ile türetme hâlâ çalışıyor (scrypt N değişti, maxmem yetiyor)
    from secure import derive_keys

    assert derive_keys(**BASE).auth
