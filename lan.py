"""Ofis içi (yerel ağ) bağlantı: sunucu ve internet gerekmez.

Paylaşan taraf kendi içinde küçük bir aracı sunucu açar ve UDP yayınıyla
"bu ID bende" diye cevap verir. Bağlanan taraf ağa "şu ID kimde?" diye sorar,
gelen cevaptaki adrese doğrudan bağlanır.

Yalnız yerel ağ: dinleyiciler 0.0.0.0'a değil, bu bilgisayarın özel (RFC 1918) IPv4
adreslerine ve 127.0.0.1'e bağlanır; özel ağ dışından gelen bağlantı ve keşif soruları
günlüğe yazılıp reddedilir. Ek ağlar config.json'daki "lan_networks" ile verilebilir.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import select
import socket
import threading
import time

from common import load_config
from relay_server import MAX_MESSAGE_BYTES, Relay

log = logging.getLogger("lan")

DISCOVERY_PORT = 47888
ASK = b"UZAKBAGLAN?"
TELL = b"UZAKBAGLAN!"
DISCOVERY_TIMEOUT_S = 1.2
DISCOVERY_REPEATS = 3
ADDRESS_REFRESH_S = 15.0   # ağ kartı / DHCP adresi değişirse dinleyiciler bu aralıkla güncellenir
SELECT_TIMEOUT_S = 0.5
REFUSAL_LOG_INTERVAL_S = 60.0
UPDATE_TIMEOUT_S = 5.0     # aracı sunucunun adres güncellemesini en fazla bu kadar bekle
LOOPBACK = "127.0.0.1"
POLICY_VIOLATION = 1008  # WebSocket kapanış kodu

Network = ipaddress.IPv4Network | ipaddress.IPv6Network
DEFAULT_LAN_NETWORKS: tuple[Network, ...] = tuple(
    ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8"))


# ---------------------------------------------------------------- yerel ağ süzgeci
def configured_networks(config: dict | None = None) -> tuple[Network, ...]:
    """Özel ağlar + config.json'daki isteğe bağlı "lan_networks" (ör. ["100.64.0.0/10"])."""
    extra = (load_config() if config is None else config).get("lan_networks", [])
    networks = list(DEFAULT_LAN_NETWORKS)
    for item in extra if isinstance(extra, list) else []:
        try:
            networks.append(ipaddress.ip_network(str(item), strict=False))
        except ValueError:
            log.warning("config.json 'lan_networks': geçersiz ağ yok sayıldı: %r", item)
    return tuple(networks)


def is_lan_address(ip: str, networks: tuple[Network, ...] = DEFAULT_LAN_NETWORKS) -> bool:
    try:
        address = ipaddress.ip_address(str(ip).split("%")[0])
    except ValueError:
        return False
    if address.version == 6 and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return any(address.version == net.version and address in net for net in networks)


def local_ipv4_addresses() -> list[str]:
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return []
    return sorted({info[4][0] for info in infos})


def lan_bind_addresses(networks: tuple[Network, ...] = DEFAULT_LAN_NETWORKS) -> list[str]:
    """Dinlenecek adresler: 127.0.0.1 (ilk) + bu bilgisayarın yerel ağdaki IPv4 adresleri."""
    others = [ip for ip in local_ipv4_addresses() if ip != LOOPBACK and is_lan_address(ip, networks)]
    return [LOOPBACK, *others]


class _BindFailures:
    """Açılamayan dinleyicileri günlüğe yazar: aynı adres aynı hatayla her denemede tekrar yazılmaz."""

    def __init__(self, what: str) -> None:
        self._what = what
        self._last: dict[str, str] = {}

    def failed(self, address: str, port: int, exc: OSError) -> None:
        if self._last.get(address) != str(exc):
            log.warning("%s %s:%d açılamadı (her %.0f sn yeniden denenecek): %s",
                        self._what, address, port, ADDRESS_REFRESH_S, exc)
        self._last[address] = str(exc)

    def succeeded(self, address: str) -> None:
        self._last.pop(address, None)


class _RefusalLog:
    """Reddedilen kaynakları günlüğe yazar (aynı adres için dakikada en fazla bir satır)."""

    MAX_TRACKED = 256

    def __init__(self) -> None:
        self._last: dict[str, float] = {}

    def __call__(self, what: str, ip: str) -> None:
        now = time.monotonic()
        last = self._last.get(ip)
        if last is not None and now - last < REFUSAL_LOG_INTERVAL_S:
            return
        if len(self._last) >= self.MAX_TRACKED:
            self._last.clear()
        self._last[ip] = now
        log.warning("%s reddedildi: %s yerel ağ adresi değil (yalnızca ofis ağı kabul edilir)", what, ip)


# ---------------------------------------------------------------- gömülü aracı sunucu
class EmbeddedRelay:
    """Uygulamanın içinde, arka plan thread'inde çalışan aracı sunucu (yalnız yerel ağ adreslerinde)."""

    def __init__(self, networks: tuple[Network, ...] = DEFAULT_LAN_NETWORKS) -> None:
        self.networks = networks
        self.port = 0
        self._ready = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._relay = Relay(allow_requested_id=True)
        self._servers: dict[str, object] = {}   # yalnızca aracı sunucunun asyncio thread'i değiştirir
        self._bound: tuple[str, ...] = ()        # diğer thread'ler için anlık görüntü
        self._failures = _BindFailures("Ofis içi dinleyici")
        self._refused = _RefusalLog()
        self.error: Exception | None = None

    @property
    def addresses(self) -> list[str]:
        """Gerçekten dinlenen adresler."""
        return list(self._bound)

    def start(self, timeout: float = 5.0) -> int:
        threading.Thread(target=self._thread, name="lan-relay", daemon=True).start()
        if not self._ready.wait(timeout) or self.error is not None:
            raise OSError(f"Ofis içi dinleyici başlatılamadı: {self.error}")
        return self.port

    def stop(self) -> None:
        if self._loop is not None and self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)

    def update_addresses(self, addresses: list[str]) -> list[str]:
        """İstenen adreslerde aynı portu dinle (açılamayanları yeniden dene), listede olmayanları
        bağlantılarıyla birlikte kapat. Bitmesini bekler ve gerçekten dinlenen adresleri döner."""
        if self._loop is None:
            return self.addresses
        future = asyncio.run_coroutine_threadsafe(self._bind(addresses), self._loop)
        try:
            future.result(UPDATE_TIMEOUT_S)
        except Exception as exc:  # zaman aşımı ya da beklenmeyen hata: bir sonraki turda yeniden denenir
            log.warning("Ofis içi dinleyici adresleri güncellenemedi: %r", exc)
        return self.addresses

    def _thread(self) -> None:
        try:
            asyncio.run(self._serve())
        except Exception as exc:
            self.error = exc
            self._ready.set()

    async def _serve(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        await self._bind(lan_bind_addresses(self.networks))
        if LOOPBACK not in self._servers:
            raise OSError(f"{LOOPBACK} dinlenemedi")
        self._ready.set()
        await self._stop.wait()
        for server in self._servers.values():
            server.close()
            await server.wait_closed()

    async def _bind(self, addresses: list[str]) -> None:
        from websockets.asyncio.server import serve

        for address in addresses:
            if address in self._servers:
                continue
            try:  # ilk adres (127.0.0.1) rastgele port seçer, diğerleri aynı portu kullanır
                server = await serve(self._guarded, address, self.port, max_size=MAX_MESSAGE_BYTES,
                                     compression=None)  # şifreli içerik sıkışmaz
            except OSError as exc:
                self._failures.failed(address, self.port, exc)
                continue
            self._failures.succeeded(address)
            if not self.port:
                self.port = server.sockets[0].getsockname()[1]
            self._servers[address] = server
            log.info("Ofis içi dinleyici: %s:%d", address, self.port)
        for address in [a for a in self._servers if a not in addresses and a != LOOPBACK]:
            server = self._servers.pop(address)
            server.close()  # o adresteki açık bağlantılar da kapanır (1001)
            await server.wait_closed()
            log.info("Ofis içi dinleyici ve bağlantıları kapatıldı (adres artık yok): %s", address)
        self._bound = tuple(self._servers)

    async def _guarded(self, ws) -> None:
        remote = ws.remote_address
        ip = str(remote[0]) if remote else ""
        if not is_lan_address(ip, self.networks):
            self._refused("Ofis içi bağlantı", ip)
            await ws.close(POLICY_VIOLATION, "yalnizca yerel ag")
            return
        await self._relay.handler(ws)


# ---------------------------------------------------------------- keşif
class DiscoveryResponder:
    """'Şu ID kimde?' sorularına cevap verir (yalnız yerel ağ adreslerinde dinler ve cevaplar)."""

    def __init__(self, machine_id: str, port: int, networks: tuple[Network, ...] = DEFAULT_LAN_NETWORKS) -> None:
        self.machine_id = machine_id
        self.port = port
        self.networks = networks
        self._socks: dict[str, socket.socket] = {}
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._failures = _BindFailures("Keşif portu")
        self._refused = _RefusalLog()

    @property
    def addresses(self) -> list[str]:
        with self._lock:
            return list(self._socks)

    def start(self, addresses: list[str] | None = None) -> None:
        self.update_addresses(lan_bind_addresses(self.networks) if addresses is None else addresses)
        if not self.addresses:
            raise OSError(f"Keşif portu {DISCOVERY_PORT} açılamadı (programın başka bir kopyası açık olabilir)")
        threading.Thread(target=self._run, name="lan-discovery", daemon=True).start()

    def update_addresses(self, addresses: list[str]) -> list[str]:
        """İstenen adreslerde dinle (açılamayanları yeniden dene), listede olmayanları kapat; dinlenenleri döner."""
        with self._lock:
            for address in addresses:
                if address not in self._socks:
                    sock = self._open(address)
                    if sock is not None:
                        self._socks[address] = sock
            for address in [a for a in self._socks if a not in addresses]:
                self._socks.pop(address).close()
            return list(self._socks)

    def _open(self, address: str) -> socket.socket | None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)  # Windows
        if exclusive is not None:  # başka bir yerel program aynı portu dinleyip sorulara cevap veremesin
            sock.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((address, DISCOVERY_PORT))
        except OSError as exc:
            sock.close()
            self._failures.failed(address, DISCOVERY_PORT, exc)
            return None
        self._failures.succeeded(address)
        return sock

    def stop(self) -> None:
        self._stopped.set()
        with self._lock:
            socks, self._socks = list(self._socks.values()), {}
        for sock in socks:
            sock.close()

    def _run(self) -> None:
        while not self._stopped.is_set():
            with self._lock:
                socks = list(self._socks.values())
            if not socks:
                self._stopped.wait(SELECT_TIMEOUT_S)
                continue
            try:
                readable, _, _ = select.select(socks, [], [], SELECT_TIMEOUT_S)
            except (OSError, ValueError):  # bir soket bu sırada kapatıldı
                continue
            for sock in readable:
                try:
                    data, addr = sock.recvfrom(256)
                except OSError:  # Windows: önceki cevaba ICMP "ulaşılamaz" (WSAECONNRESET)
                    continue
                self._answer(sock, data, addr)

    def _answer(self, sock: socket.socket, data: bytes, addr: tuple) -> None:
        if data != ASK + self.machine_id.encode("ascii"):
            return
        if not is_lan_address(addr[0], self.networks):
            self._refused("Keşif sorusu", addr[0])
            return
        reply = TELL + f"{self.machine_id}:{self.port}".encode("ascii")
        try:
            sock.sendto(reply, addr)
        except OSError as exc:
            log.warning("Keşif cevabı gönderilemedi: %s", exc)


def _broadcast_targets() -> list[str]:
    targets = {"255.255.255.255", LOOPBACK}
    # yönlendirilmiş yayın: 192.168.1.x → 192.168.1.255 (bazı ağlar 255.255.255.255'i geçirmez)
    for ip in local_ipv4_addresses():
        if not ip.startswith("127."):
            targets.add(ip.rsplit(".", 1)[0] + ".255")
    return sorted(targets)


def discover(machine_id: str, timeout: float = DISCOVERY_TIMEOUT_S,
             networks: tuple[Network, ...] | None = None) -> tuple[str, int] | None:
    """Yerel ağda ID'yi arar. Bulursa (ip, port) döner; yerel ağ dışından gelen cevap yok sayılır."""
    networks = configured_networks() if networks is None else networks
    question = ASK + machine_id.encode("ascii")
    answer_prefix = TELL + machine_id.encode("ascii") + b":"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(timeout / DISCOVERY_REPEATS)
        for _ in range(DISCOVERY_REPEATS):
            for target in _broadcast_targets():
                try:
                    sock.sendto(question, (target, DISCOVERY_PORT))
                except OSError:
                    continue
            try:
                while True:
                    data, (ip, _port) = sock.recvfrom(256)
                    if not data.startswith(answer_prefix):
                        continue
                    if not is_lan_address(ip, networks):
                        log.warning("Keşif cevabı yok sayıldı: %s yerel ağ adresi değil", ip)
                        continue
                    port = data[len(answer_prefix):].decode("ascii", "ignore")
                    if port.isdigit():
                        return ip, int(port)
            except (socket.timeout, OSError):
                continue
    return None
