"""Ofis içi (yerel ağ) bağlantı: sunucu ve internet gerekmez.

Paylaşan taraf kendi içinde küçük bir aracı sunucu açar ve UDP yayınıyla
"bu ID bende" diye cevap verir. Bağlanan taraf ağa "şu ID kimde?" diye sorar,
gelen cevaptaki adrese doğrudan bağlanır.
"""
from __future__ import annotations

import asyncio
import logging
import socket
import threading

from relay_server import MAX_MESSAGE_BYTES, Relay

log = logging.getLogger("lan")

DISCOVERY_PORT = 47888
ASK = b"UZAKBAGLAN?"
TELL = b"UZAKBAGLAN!"
DISCOVERY_TIMEOUT_S = 1.2
DISCOVERY_REPEATS = 3


class EmbeddedRelay:
    """Uygulamanın içinde, arka plan thread'inde çalışan aracı sunucu."""

    def __init__(self) -> None:
        self.port = 0
        self._ready = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self.error: Exception | None = None

    def start(self, timeout: float = 5.0) -> int:
        threading.Thread(target=self._thread, name="lan-relay", daemon=True).start()
        if not self._ready.wait(timeout) or self.error is not None:
            raise OSError(f"Ofis içi dinleyici başlatılamadı: {self.error}")
        return self.port

    def stop(self) -> None:
        if self._loop is not None and self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)

    def _thread(self) -> None:
        try:
            asyncio.run(self._serve())
        except Exception as exc:
            self.error = exc
            self._ready.set()

    async def _serve(self) -> None:
        from websockets.asyncio.server import serve

        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        relay = Relay(allow_requested_id=True)
        async with serve(relay.handler, "0.0.0.0", 0, max_size=MAX_MESSAGE_BYTES) as server:
            self.port = server.sockets[0].getsockname()[1]
            self._ready.set()
            await self._stop.wait()


class DiscoveryResponder:
    """'Şu ID kimde?' sorularına cevap verir."""

    def __init__(self, machine_id: str, port: int) -> None:
        self.machine_id = machine_id
        self.port = port
        self._sock: socket.socket | None = None

    def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", DISCOVERY_PORT))
        self._sock = sock
        threading.Thread(target=self._run, name="lan-discovery", daemon=True).start()

    def stop(self) -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            sock.close()

    def _run(self) -> None:
        expected = ASK + self.machine_id.encode("ascii")
        while self._sock is not None:
            try:
                data, addr = self._sock.recvfrom(256)
            except OSError:
                return
            if data == expected:
                reply = TELL + f"{self.machine_id}:{self.port}".encode("ascii")
                try:
                    self._sock.sendto(reply, addr)
                except OSError as exc:
                    log.warning("Keşif cevabı gönderilemedi: %s", exc)


def _broadcast_targets() -> list[str]:
    targets = {"255.255.255.255", "127.0.0.1"}
    try:  # yönlendirilmiş yayın: 192.168.1.x → 192.168.1.255 (bazı ağlar 255.255.255.255'i geçirmez)
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                targets.add(ip.rsplit(".", 1)[0] + ".255")
    except OSError:
        pass
    return sorted(targets)


def discover(machine_id: str, timeout: float = DISCOVERY_TIMEOUT_S) -> tuple[str, int] | None:
    """Yerel ağda ID'yi arar. Bulursa (ip, port) döner."""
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
                    if data.startswith(answer_prefix):
                        port = data[len(answer_prefix):].decode("ascii", "ignore")
                        if port.isdigit():
                            return ip, int(port)
            except (socket.timeout, OSError):
                continue
    return None
