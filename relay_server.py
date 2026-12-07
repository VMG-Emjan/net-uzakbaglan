"""Aracı (relay) sunucu.

Paylaşan bilgisayar (host) kayıt olur ve 9 haneli bir ID alır.
Bağlanan bilgisayar (viewer) bu ID ile eşleşir; sunucu iki taraf arasındaki
mesajları olduğu gibi iletir. Şifre denetimi ve onay host tarafında yapılır:
sunucu şifreyi hiç görmez.

Çalıştırma:  python relay_server.py --host 0.0.0.0 --port 8765
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import secrets

from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

MAX_MESSAGE_BYTES = 8 * 1024 * 1024
ID_MIN = 100_000_000
ID_SPAN = 900_000_000

log = logging.getLogger("relay")


def normalize_id(raw: object) -> str:
    return "".join(ch for ch in str(raw) if ch.isdigit())


class Relay:
    def __init__(self, allow_requested_id: bool = False) -> None:
        # Gömülü (ofis içi) sunucuda makine kendi kalıcı ID'sini kullanır
        self.allow_requested_id = allow_requested_id
        self.hosts: dict[str, ServerConnection] = {}
        self.peers: dict[ServerConnection, ServerConnection] = {}

    def _new_id(self, requested: str = "") -> str:
        if self.allow_requested_id and len(requested) == 9 and requested not in self.hosts:
            return requested
        while True:
            candidate = str(ID_MIN + secrets.randbelow(ID_SPAN))
            if candidate not in self.hosts:
                return candidate

    async def _send_json(self, ws: ServerConnection, payload: dict) -> None:
        try:
            await ws.send(json.dumps(payload))
        except ConnectionClosed:
            pass

    async def _unpair(self, ws: ServerConnection) -> None:
        other = self.peers.pop(ws, None)
        if other is not None:
            self.peers.pop(other, None)
            await self._send_json(other, {"type": "peer_left"})

    async def _handle_text(self, ws: ServerConnection, raw: str, state: dict) -> None:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            log.warning("Geçersiz JSON alındı, yok sayıldı")
            return
        if not isinstance(data, dict):
            return
        kind = data.get("type")

        if kind == "register":
            if state["id"] is None:
                state["id"] = self._new_id(normalize_id(data.get("id", "")))
                self.hosts[state["id"]] = ws
                log.info("Host kaydoldu: %s", state["id"])
            await self._send_json(ws, {"type": "registered", "id": state["id"]})
        elif kind == "connect":
            await self._connect(ws, normalize_id(data.get("id", "")))
        elif kind == "unpair":
            await self._unpair(ws)
        else:
            other = self.peers.get(ws)
            if other is not None:
                await self._send_json(other, data)

    async def _connect(self, ws: ServerConnection, target_id: str) -> None:
        target = self.hosts.get(target_id)
        if target is None:
            await self._send_json(ws, {"type": "error", "message": "Bu ID çevrim içi değil."})
        elif target is ws:
            await self._send_json(ws, {"type": "error", "message": "Kendinize bağlanamazsınız."})
        elif target in self.peers or ws in self.peers:
            await self._send_json(ws, {"type": "error", "message": "Karşı taraf şu an meşgul."})
        else:
            self.peers[ws] = target
            self.peers[target] = ws
            await self._send_json(ws, {"type": "paired"})
            await self._send_json(target, {"type": "peer_joined"})
            log.info("Eşleşme: %s", target_id)

    async def handler(self, ws: ServerConnection) -> None:
        state: dict = {"id": None}
        try:
            async for message in ws:
                if isinstance(message, bytes):
                    other = self.peers.get(ws)
                    if other is not None:
                        try:
                            await other.send(message)
                        except ConnectionClosed:
                            pass
                else:
                    await self._handle_text(ws, message, state)
        except ConnectionClosed:
            pass
        finally:
            if state["id"] is not None:
                self.hosts.pop(state["id"], None)
                log.info("Host ayrıldı: %s", state["id"])
            await self._unpair(ws)


async def run(host: str, port: int) -> None:
    relay = Relay()
    async with serve(relay.handler, host, port, max_size=MAX_MESSAGE_BYTES, compression=None) as server:
        log.info("Aracı sunucu dinliyor: ws://%s:%d", host, port)
        await server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="Ofis Uzaktan Bağlantı aracı sunucusu")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(run(args.host, args.port))


if __name__ == "__main__":
    main()
