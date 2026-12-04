# UzakBağlan — Detailed usage and architecture

## Usage

1. Open `UzakBaglan.exe` on both computers (startup takes ~8 s because the 62 MB package is unpacked; on first run an antivirus scan can make it longer).
2. On the left, **Bu bilgisayar** (This computer): ID and password. Give these only to someone you trust. **↻ Yenile** (Refresh) changes the password.
3. On the right, **Uzak bilgisayara bağlan** (Connect to remote computer): the other side's ID and password → **Bağlan** (Connect).
4. A confirmation window appears on the sharing side. If **Evet** (Yes) is chosen, the session starts; it can be ended at any moment from the red banner at the top of the window.
5. If **Yalnızca ofis içi (internet kullanma)** (Office only, don't use the internet) at the bottom is ticked, the program does not connect to any external service.

When connecting, the office network is searched first (~1 s); if the peer is not found, the internet is tried (~3 s). Virtual network adapters (Hyper-V, WSL, Bluetooth, etc.) are excluded from address gathering; this speeds up the connection by ~10 s.

Testing on the same computer: copy the exe into **two separate folders** and open both (the ID is stored in `config.json` next to the exe; same folder = same ID).

## Architecture

```
                 Office (LAN)                                 Internet
 ┌──────────┐  UDP 47888 "who has ID?"   ┌──────────┐    ┌──────────┐   ntfy.sh (encrypted SDP) ┌──────────┐
 │ Viewer   │ ─────────────────────────► │ Host     │    │ Viewer   │ ◄───────────────────────► │ Host     │
 │          │ ◄── ws://ip:port (direct)  │(embedded │    │          │   STUN: stun.l.google.com │          │
 └──────────┘                            │ relay)   │    └──────────┘ ══ WebRTC data channel ══ └──────────┘
                                         └──────────┘                    (direct, DTLS)
```

| File | Role |
|---|---|
| `app.py` | Tkinter main window, confirmation window, warning banner |
| `channels.py` | On the sharing side, opens both channels at once; on the connecting side, "office first, then internet" |
| `host.py` | Sharing session: HMAC verification, approval, screen streaming (mss + JPEG), applying input (pynput) |
| `viewer.py` | Connecting session and the remote screen window |
| `lan.py` | Embedded relay server + UDP discovery |
| `p2p.py` | WebRTC (aiortc) + ntfy.sh introduction; exposes the same interface as websockets |
| `relay_server.py` | Relay that matches IDs (runs embedded in the office; can also run as a separate server if desired) |
| `common.py` | Password/HMAC, persistent ID, settings, key mapping, thread → UI bridge |

All channels carry the same message protocol (`register`, `peer_joined`, `challenge`, `auth`, `auth_ok`, `input`, `ack`, JPEG frames), so the session logic is independent of the channel.

## Security

- **Password:** never sent over the network. The sharing side sends a random *nonce*, and the connecting side returns `HMAC-SHA256(password, nonce)`.
- **Approval:** even with the correct password, there is no image/input until the user approves. Only one session at a time.
- **Attempt limit:** after 5 failed attempts the password is renewed automatically.
- **Input validation:** unknown keys/buttons are rejected, coordinates are clamped; when the session ends, any pressed keys are released.
- **ntfy.sh:** only introduction messages lasting a few seconds pass through it, encrypted with AES-GCM using a key derived from the ID. Image, input and password never go through it; the WebRTC channel is additionally encrypted with DTLS. Someone who knows the ID can open the introduction messages (they only see IP addresses); connecting still requires the password and approval.
- The **office** channel uses unencrypted `ws://` (the image travels in the clear on the local network).

## Known limitations

- A direct connection does not work on every network (roughly 1–2 in 10 attempts fail; symmetric NAT, CGNAT, some corporate firewalls). There is no relay (TURN) server.
- Office discovery only works within the same subnet (broadcasts do not cross VLANs).
- Primary screen only; the image is sent as JPEG frames (~5–15 FPS).
- No file transfer, clipboard sharing, chat or Ctrl+Alt+Del; input cannot be sent to UAC / administrator windows.
- The exe is unsigned: SmartScreen may show an "Unknown publisher" warning.
