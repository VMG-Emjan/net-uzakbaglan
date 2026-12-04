# Status — where we left off and next steps

_Last updated: 2026-12-03_

## Done

- [x] Relay server, ID + password, HMAC verification, user approval, red warning banner
- [x] Screen streaming (mss + JPEG, rate control via ack), mouse / wheel / keyboard (Turkish characters, Ctrl shortcuts)
- [x] Persistent machine ID (`config.json`)
- [x] **Office channel:** embedded relay + UDP 47888 discovery, no server and no internet
- [x] **Internet channel:** aiortc (WebRTC) + Google STUN + ntfy.sh encrypted introduction, 60 KB chunked data channel
- [x] When connecting, office first, then internet; "Office only" option
- [x] Bug fix: closing the ntfy stream blocked the asyncio loop for up to 45 s (connection 50 s → 14 s)
- [x] Guard against the `stdout/stderr = None` crash in the windowed exe (top of `app.py`)
- [x] `exe_derle.py` → single exe `dist\UzakBaglan.exe` (62.5 MB, startup ~8 s)
- [x] **Exe verified:** connected to the running exe over both channels with a wrong password, and both returned "Şifre yanlış" (Wrong password) (the discovery + ntfy + WebRTC + HMAC chain works inside the exe)
- [x] **Faster connection:** virtual / link-local adapters (Hyper-V, WSL, Wi-Fi Direct, Bluetooth, 169.254.x) are excluded from ICE address gathering; the actual address used to reach the internet is always kept, and if no address remains it falls back to the full list. Address gathering 5.0 s → 0.2 s; internet connection in the exe 12.1 s → 2.6 s
- [x] Tests: 15/15 passing (~6 s; including the internet test with real ntfy.sh + STUN)

## Where we left off

The checks that can be done on a single computer are finished. **Next step: a manual test between two real computers.**

- **Office:** open the exe on two computers on the same network and connect with ID + password. Try the image, mouse, keyboard (Turkish characters, Ctrl+C/V) and the "Bağlantıyı kes" (Disconnect) button.
- **Internet:** two computers on different networks (e.g. office ↔ home, or a phone's mobile hotspot). If it cannot connect, note the error text and the `uzakbaglan.log` file on both sides.
- On first launch, Windows Firewall may ask for permission: allow it for "Private networks" (office discovery requires this).

## Next steps

1. **Test with two real computers** (see above).
2. **Exe size and startup time (~8 s):** `av` (PyAV, ~35 MB) is a required dependency of aiortc. Either PyInstaller `--onedir` + an installer (fast startup), or try leaving out unneeded codecs.
3. **Networks where a direct connection does not work:** an optional TURN server (e.g. coturn) or falling back to our own relay server (`relay_server.py` is ready).
4. **Smoother video:** a WebRTC video track (H.264/VP8) instead of JPEG frames; natural for the internet channel.
5. **Encrypt the office channel:** self-signed `wss://` instead of `ws://`, or frame encryption with a key derived from the HMAC.
6. Features: clipboard sharing, file transfer, multi-monitor selection, chat.
7. Distribution: a code-signing certificate (SmartScreen / antivirus warnings), version number and update check.
