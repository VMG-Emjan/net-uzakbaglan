"""Bağlantı kanallarını kurar: ofis içi (yerel ağ) ve internet (P2P).

Paylaşan taraf iki kanalda birden dinler; ikisi aynı ID'yi, aynı şifreyi ve
"aynı anda tek oturum" kilidini paylaşır. Bağlanan taraf önce ofis ağında arar,
bulamazsa (ve yalnızca-ofis modu kapalıysa) internet üzerinden dener.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import replace
from typing import Callable

from common import LinkError
from host import HostCallbacks, HostSession, PasswordBox, websocket_link
from lan import ADDRESS_REFRESH_S, DiscoveryResponder, EmbeddedRelay, configured_networks, discover, lan_bind_addresses

log = logging.getLogger("channels")

LAN, INTERNET = "Ofis içi", "İnternet"


class HostChannels:
    def __init__(self, machine_id: str, callbacks: HostCallbacks,
                 on_channels: Callable[[dict[str, bool]], None], **session_kwargs) -> None:
        self.machine_id = machine_id
        self._session_kwargs = session_kwargs  # testlerde sahte ekran/girdi vermek için
        self.cb = callbacks
        self._on_channels = on_channels
        self.passwords = PasswordBox()
        self.passwords.listeners.append(callbacks.on_password)
        self.busy = threading.Lock()
        self._ready: dict[str, bool] = {}
        self._sessions: dict[str, HostSession] = {}
        self._relay: EmbeddedRelay | None = None
        self._responder: DiscoveryResponder | None = None
        self._networks = configured_networks()
        self._listening: tuple = ((), ())
        self._stopped = threading.Event()

    # ---- kanal başlatma
    def start(self, office_only: bool) -> None:
        self._start_lan()
        if not office_only:
            self._start_internet()
        self.cb.on_password(self.passwords.value)

    def set_office_only(self, office_only: bool) -> None:
        if office_only:
            self._stop_session(INTERNET)
        elif INTERNET not in self._sessions:
            self._start_internet()

    def _session_callbacks(self, name: str) -> HostCallbacks:
        def on_registered(found_id: str) -> None:
            self._ready[name] = bool(found_id)
            self._on_channels(dict(self._ready))
        return replace(self.cb, on_registered=on_registered, on_password=lambda _p: None)

    def _make_session(self, name: str, link) -> None:
        session = HostSession(link, self._session_callbacks(name), password_box=self.passwords,
                              busy_lock=self.busy, machine_id=self.machine_id, name=name,
                              **self._session_kwargs)
        self._sessions[name] = session
        self._ready[name] = False
        self._on_channels(dict(self._ready))
        session.start()

    def _start_lan(self) -> None:
        self._networks = configured_networks()
        relay = EmbeddedRelay(self._networks)
        try:
            port = relay.start()
            responder = DiscoveryResponder(self.machine_id, port, self._networks)
            responder.start(relay.addresses)
        except OSError as exc:
            relay.stop()
            log.warning("Ofis içi kanal açılamadı: %s", exc)
            self.cb.on_status(f"Ofis içi kanal açılamadı: {exc}")
            return
        self._relay, self._responder = relay, responder
        self._listening = (tuple(relay.addresses), tuple(responder.addresses))
        log.info("Yalnız yerel ağ adreslerinde dinleniyor: %s (port %d); keşif: %s",
                 ", ".join(relay.addresses), port, ", ".join(responder.addresses))
        threading.Thread(target=self._watch_addresses, name="lan-addresses", daemon=True).start()
        self._make_session(LAN, websocket_link(f"ws://127.0.0.1:{port}"))

    def refresh_addresses(self) -> list[str]:
        """Bir tur: istenen yerel ağ adreslerinde dinle (açılamayanları yeniden dene, kaybolanları
        bağlantılarıyla kapat); keşfi yalnız aracı sunucunun gerçekten dinlediği adreslerde cevapla.
        Keşfin cevap verdiği adresleri döner."""
        relay, responder = self._relay, self._responder
        if relay is None or responder is None:
            return []
        bound = relay.update_addresses(lan_bind_addresses(self._networks))
        answering = responder.update_addresses(bound)
        listening = (tuple(bound), tuple(answering))
        if listening != self._listening:
            log.info("Yerel ağ dinleyicileri güncellendi: %s → aracı %s, keşif %s",
                     self._listening, bound, answering)
            self._listening = listening
        return answering

    def _watch_addresses(self) -> None:
        """Ağ kartı / DHCP adresi değişirse ya da bir adres önce açılamadıysa, her turda yeniden dener."""
        while not self._stopped.wait(ADDRESS_REFRESH_S):
            try:
                self.refresh_addresses()
            except Exception:  # izleyici hiç durmasın
                log.exception("Yerel ağ adresleri güncellenemedi")

    def _start_internet(self) -> None:
        from p2p import HostP2PLink  # yalnız internet açıkken yüklenir (exe'de WebRTC yok)

        # tanışma anahtarı şifreden türer: her teklifte güncel şifre okunur
        self._make_session(INTERNET, lambda: HostP2PLink(self.machine_id, lambda: self.passwords.value))

    def _stop_session(self, name: str) -> None:
        session = self._sessions.pop(name, None)
        if session is not None:
            session.stop()
        self._ready.pop(name, None)
        self._on_channels(dict(self._ready))

    # ---- işlemler
    def send_files(self, paths: list) -> bool:
        """Etkin (onaylı) oturumdaki izleyiciye dosya gönderir; oturum yoksa False."""
        return any(session.send_files(paths) for session in self._sessions.values()
                   if session.can_send_files)

    @property
    def transfer_active(self) -> bool:
        return any(session.transfer_active for session in self._sessions.values())

    def cancel_transfers(self) -> None:
        for session in self._sessions.values():
            session.cancel_transfers()

    def end_current_session(self) -> None:
        for session in self._sessions.values():
            session.end_current_session()

    def regenerate_password(self) -> None:
        self.passwords.regenerate()

    def stop(self) -> None:
        self._stopped.set()
        for name in list(self._sessions):
            self._stop_session(name)
        if self._responder is not None:
            self._responder.stop()
        if self._relay is not None:
            self._relay.stop()


def viewer_link_factory(partner_id: str, office_only: bool,
                        on_status: Callable[[str], None], password: str = "") -> Callable[[], object]:
    """ViewerClient için: önce ofis ağı, sonra internet (password: internet tanışma anahtarı için)."""

    def factory():
        on_status("Ofis ağında aranıyor…")
        found = discover(partner_id)
        if found is not None:
            ip, port = found
            on_status(f"Ofis ağında bulundu ({ip}), bağlanılıyor…")
            return websocket_link(f"ws://{ip}:{port}")()
        if office_only:
            raise LinkError("Bu ID ofis ağında bulunamadı. Karşı bilgisayarda program açık mı, "
                            "aynı ağda mısınız?")
        on_status("İnternet üzerinden bağlanılıyor (birkaç saniye sürebilir)…")
        from p2p import ViewerP2PLink  # yalnız internet açıkken yüklenir (exe'de WebRTC yok)

        return ViewerP2PLink(password)

    return factory
