"""Ofis içi ve internet (P2P) kanallarının uçtan uca testleri.

P2P testi gerçek ntfy.sh ve Google STUN kullanır: internet yoksa atlanır.
"""
from __future__ import annotations

import secrets
import sys
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from channels import INTERNET, LAN, HostChannels, viewer_link_factory  # noqa: E402
from host import HostCallbacks  # noqa: E402
from p2p import NTFY_BASE, filter_host_addresses, seal, signal_key, unseal  # noqa: E402
from test_end_to_end import FakeCapture, FakeInjector, make_viewer, wait_for  # noqa: E402

P2P_TIMEOUT = 60.0


def internet_available() -> bool:
    try:
        urllib.request.urlopen(f"{NTFY_BASE}/v1/health", timeout=5).read()
        return True
    except OSError:
        return False


def start_channels(office_only: bool, consent: bool = True):
    machine_id = str(100_000_000 + secrets.randbelow(900_000_000))
    state: dict = {"ready": {}, "session": None, "injectors": []}

    def injector_factory(monitor):
        inj = FakeInjector(monitor)
        state["injectors"].append(inj)
        return inj

    callbacks = HostCallbacks(
        on_status=lambda _s: None,
        on_registered=lambda _i: None,
        on_password=lambda _p: None,
        on_session=lambda a: state.__setitem__("session", a),
        ask_consent=lambda reply: reply(consent),
    )
    host = HostChannels(machine_id, callbacks, on_channels=lambda r: state.__setitem__("ready", r),
                        capture_factory=FakeCapture, injector_factory=injector_factory)
    host.start(office_only)
    return host, machine_id, state


def run_viewer(machine_id: str, password: str, office_only: bool):
    statuses: list[str] = []
    factory = viewer_link_factory(machine_id, office_only, statuses.append, password)
    client, vstate = make_viewer(factory, machine_id, password)
    return client, vstate, statuses


class _Ip:
    def __init__(self, ip):
        self.ip = ip


class _Adapter:
    def __init__(self, name, *ips):
        self.nice_name = name
        self.ips = [_Ip(ip) for ip in ips]


ADAPTERS = [
    _Adapter("Realtek PCIe GbE Family Controller", "169.254.1.2"),
    _Adapter("Hyper-V Virtual Ethernet Adapter", "172.17.208.1"),
    _Adapter("Intel(R) Wi-Fi 6E AX211 160MHz", "192.168.1.65"),
    _Adapter("Bluetooth Device (Personal Area Network)", "169.254.9.9"),
]
ALL = ["169.254.1.2", "172.17.208.1", "192.168.1.65", "169.254.9.9"]


def test_address_filter_drops_virtual_and_link_local():
    assert filter_host_addresses(ADAPTERS, ALL, "192.168.1.65") == ["192.168.1.65"]


def test_address_filter_keeps_primary_even_on_virtual_switch():
    # Hyper-V harici anahtarı: internete sanal kart üzerinden çıkılıyor
    assert filter_host_addresses(ADAPTERS, ALL, "172.17.208.1") == ["172.17.208.1", "192.168.1.65"]


def test_address_filter_falls_back_to_all_when_nothing_left():
    only_virtual = [_Adapter("vEthernet (WSL)", "172.21.32.1")]
    assert filter_host_addresses(only_virtual, ["172.21.32.1"], None) == ["172.21.32.1"]


def test_signal_encryption_roundtrip():
    key = signal_key("abc123", "123456789")
    sealed = seal(key, {"kind": "offer", "sdp": "x" * 500})
    assert unseal(signal_key("ABC123 ", "123456789"), sealed) == {"kind": "offer", "sdp": "x" * 500}
    assert unseal(signal_key("abc123", "987654321"), sealed) is None  # başka ID'nin anahtarıyla açılmaz
    assert unseal(signal_key("baska1", "123456789"), sealed) is None  # başka şifrenin anahtarıyla açılmaz
    assert unseal(key, "bozuk-veri") is None


def test_office_lan_discovery_and_session():
    host, machine_id, state = start_channels(office_only=True)
    try:
        assert wait_for(lambda: state["ready"].get(LAN)), "ofis içi kanal hazır olmadı"
        assert INTERNET not in state["ready"]
        client, vstate, statuses = run_viewer(machine_id, host.passwords.value, office_only=True)
        assert wait_for(lambda: vstate["ready"] == (800, 600)), vstate["errors"]
        assert wait_for(lambda: len(vstate["frames"]) >= 3)
        assert any("Ofis ağında bulundu" in s for s in statuses)
        client.send_input({"kind": "key", "token": {"c": "x"}, "down": True})
        assert wait_for(lambda: state["injectors"] and state["injectors"][0].events)
        client.close()
        assert wait_for(lambda: state["session"] is False)
    finally:
        host.stop()


def test_office_only_unknown_id_fails_fast():
    _client, vstate, _ = run_viewer("111222333", "x", office_only=True)
    assert wait_for(lambda: vstate["errors"])
    assert "ofis ağında bulunamadı" in vstate["errors"][0]


def test_lan_wrong_password_rejected():
    host, machine_id, state = start_channels(office_only=True)
    try:
        assert wait_for(lambda: state["ready"].get(LAN))
        _client, vstate, _ = run_viewer(machine_id, "yanlis1", office_only=True)
        assert wait_for(lambda: vstate["errors"])
        assert "Şifre yanlış" in vstate["errors"][0]
        assert state["injectors"] == []
    finally:
        host.stop()


@pytest.mark.skipif(not internet_available(), reason="internet / ntfy.sh erişimi yok")
def test_internet_p2p_session(monkeypatch):
    import channels

    # Ofis ağında bulunmasın: doğrudan internet yolunu sınayalım
    monkeypatch.setattr(channels, "discover", lambda *_a, **_k: None)
    host, machine_id, state = start_channels(office_only=False)
    try:
        assert wait_for(lambda: state["ready"].get(INTERNET), timeout=20), "internet kanalı hazır olmadı"
        client, vstate, statuses = run_viewer(machine_id, host.passwords.value, office_only=False)
        assert wait_for(lambda: vstate["ready"] == (800, 600), timeout=P2P_TIMEOUT), vstate["errors"]
        assert wait_for(lambda: len(vstate["frames"]) >= 3, timeout=20)
        assert any("İnternet üzerinden" in s for s in statuses)
        client.send_input({"kind": "move", "x": 0.25, "y": 0.75})
        assert wait_for(lambda: state["injectors"] and state["injectors"][0].events, timeout=10)
        assert state["injectors"][0].events[0] == ("move", 0.25, 0.75)
        client.close()
        assert wait_for(lambda: state["session"] is False, timeout=20)
    finally:
        host.stop()
