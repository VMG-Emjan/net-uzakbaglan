# Ofis Uzaktan Bağlantı — Detailed usage and architecture

> For now the program is used **only inside the office network**. The internet channel described below (STUN + ntfy.sh + WebRTC) is kept in the code but switched off (`INTERNET_ENABLED = False` in `common.py`) and is not included in the exe.

## Usage

1. Open `OfisUzaktanBaglanti.exe` on both computers, which must be on the same office network (startup takes ~8 s because the 60 MB package is unpacked; on first run an antivirus scan can make it longer).
2. On the left, **Bu bilgisayar** (This computer): ID and password. The password has 8 characters and is shown in two groups (`abcd-2345`); when typing it on the other computer, the dash, spaces and capital letters do not matter. Give these only to someone you trust. **↻ Yenile** (Refresh) changes the password.
3. On the right, **Uzak bilgisayara bağlan** (Connect to remote computer): the other side's ID and password → **Bağlan** (Connect).
4. A confirmation window appears on the sharing side. The dialog shows the name and ID that the connecting computer reports. If **Evet** (Yes) is chosen, the session starts: the program window is restored and flashes, and a small red **always-on-top banner** (at the top centre of the screen, can be dragged aside) stays visible for the whole session, even if the window is minimised. It has no close button; **Oturumu sonlandır** (End session) on it, or **Bağlantıyı kes** (Disconnect) in the window, ends the session at any moment.
5. The bottom line reads **Yalnızca ofis ağı · internete bağlanmaz** (Office network only · does not connect to the internet): the program does not contact any external service.

When connecting, the ID is searched for on the office network (~1 s). If it is not found, the program says so: check that the other computer has the program open and is on the same network (and the same subnet; broadcasts do not cross VLANs). On first launch Windows Firewall may ask for permission: allow it for **Private networks**.

*(When the internet channel is enabled again: if the peer is not found on the office network, the internet is tried (~3 s). Virtual network adapters (Hyper-V, WSL, Bluetooth, etc.) are excluded from address gathering; this speeds up the connection by ~10 s.)*

Testing on the same computer: copy the exe into **two separate folders** and open both (the ID is stored in `config.json` next to the exe; same folder = same ID). The discovery port can only be held by one program at a time, so the second copy says "Ofis içi kanal açılamadı": it can connect to the first one, but cannot be connected to.

## Architecture

```
                 Office (LAN)                                 Internet
 ┌──────────┐  UDP 47888 "who has ID?"   ┌──────────┐    ┌──────────┐   ntfy.sh (encrypted SDP) ┌──────────┐
 │ Viewer   │ ─────────────────────────► │ Host     │    │ Viewer   │ ◄───────────────────────► │ Host     │
 │          │ ◄── ws:// + AES-256-GCM    │(embedded │    │          │   STUN: stun.l.google.com │          │
 └──────────┘                            │ relay)   │    └──────────┘ ══ WebRTC data channel ══ └──────────┘
                                         └──────────┘                    (direct, DTLS)
```

| File | Role |
|---|---|
| `app.py` | Tkinter main window, confirmation window, in-window warning bar |
| `banner.py` | Always-on-top session banner (borderless, cannot be closed, **Oturumu sonlandır**), restoring and flashing the main window |
| `secure.py` | Protocol 2 handshake (X25519 + scrypt + HKDF-SHA256, HMAC proof) and AES-256-GCM message encryption with counters |
| `channels.py` | On the sharing side, opens both channels at once; on the connecting side, "office first, then internet" |
| `host.py` | Sharing session: handshake, approval, encrypted channel, 30 fps streaming loop, applying input (pynput) |
| `video.py` | Video pipeline: DXGI capture, H.264 encoder selection, frame header, send window, bitrate control, decoder |
| `cursor.py` | Remote mouse pointer: reads the pointer position and shape on the sharing side (Windows API), message validation for the viewer |
| `clipboard.py` | Two-way text clipboard (Windows API, change detection with the clipboard sequence number) |
| `transfer.py` | Two-way file transfer over the session connection: chunks, send window, SHA-256 check, safe file names |
| `extras.py` | Opens clipboard + file transfer for an approved session and closes them when it ends; Turkish status texts |
| `dragdrop.py` | Drag-and-drop of files onto a Tk window on Windows (`WM_DROPFILES`) |
| `diagnose.py` | `--tani` mode: measures capture + encode capacity, checks session encryption, writes `tani.txt` |
| `viewer.py` | Connecting session and the remote screen window |
| `lan.py` | Embedded relay server + UDP discovery, bound to private LAN addresses and 127.0.0.1 only, source-address filter |
| `p2p.py` | WebRTC (aiortc) + ntfy.sh introduction; exposes the same interface as websockets |
| `relay_server.py` | Relay that matches IDs (runs embedded in the office; can also run as a separate server if desired) |
| `common.py` | Password, persistent ID, settings, key mapping, thread → UI bridge |

All channels carry the same message protocol, so the session logic is independent of the channel. In the clear: the relay messages (`register`, `registered`, `connect`, `paired`, `peer_joined`, `peer_left`, `unpair`) and the handshake (`challenge`, `auth`, and `auth_failed` / `error` when it fails). Everything else is a binary AES-256-GCM message: `hello`, `auth_ok`, `denied`, `input`, `ack`, `keyframe`, `cursor_shape`, `cursor`, `clipboard`, `file_*`, H.264 frames and file chunks (see [Security](#security)). WebSocket compression is off: encrypted data does not compress, so deflate would only cost CPU.

## Video pipeline (30 fps)

```
Host:    DXGI capture (~8 ms) → scaling + colour conversion (~2 ms) → H.264 encode (NVIDIA ~7 ms)
         → [b"V" | flags | sequence no | H.264]  ── at most 4 frames in flight ──►
Viewer:  H.264 decode + scale to window size (~2 ms) → draw in Tk → ack (sequence no)
```

- **Only what changed is sent:** H.264 sends a full frame only at session start, when the bitrate changes, and when the viewer asks for one. A static screen sends no frames at all.
- **Encoder selection:** NVIDIA (`h264_nvenc`) → Intel (`h264_qsv`) → AMD (`h264_amf`) → software (`libx264`); the first one that produces a keyframe immediately on its first frame is chosen. Windows' own `h264_mf` encoder is left out because it delays output by 12 frames.
- **Flow control:** the host keeps at most 4 unacknowledged frames (keeps 30 fps up to ~130 ms round trip). If the window fills up often, the bitrate steps down through 8 → 4 → 2 → 1 Mbit/s and climbs back when the network calms down.
- **Measured (1080p, continuous scrolling, all on one computer):** office channel NVIDIA 30.3 fps / 4.0 Mbit/s, software 30.0 fps / 2.1 Mbit/s; internet (WebRTC) channel 30.0 fps / 4.0 Mbit/s; real Tk window at full screen 30–31 fps.
- The top bar of the viewer window shows the live frame rate, bandwidth and encoder.

**Remote mouse pointer:** DXGI images do not contain the pointer, so it travels separately:

- `{"type": "cursor_shape", "id", "hx", "hy", "png"}`: once per pointer shape (a few hundred bytes). The shape is drawn twice, on black and on white, and transparency is derived from the difference; this works for colour, monochrome and inverting pointers (e.g. the text cursor, which becomes black with a white edge so it shows on any background).
- `{"type": "cursor", "id", "x", "y", "visible"}`: only when the position, shape or visibility changes, at most 30 times per second, even when the screen itself does not change.
- When the viewer window opens (keyframe request), the shapes are sent again. Like the image, pointer data is sent only after approval. If reading the pointer fails, only the pointer is turned off; screen sharing continues.
- The viewer draws the pointer over the image with its hotspot at the exact position, at its real size even when the image is scaled down (it gets scaled up when the image is enlarged). Your own pointer becomes a small dot over the view so two arrows don't overlap.

**Diagnostics:** `OfisUzaktanBaglanti.exe --tani` measures how many fps capture + encoding can reach on this computer (if the screen is static, it forces full frames and measures the worst case) and writes the result to `tani.txt` next to the exe (it does not connect to the network).

## Clipboard sharing and file transfer

Both work in both directions and only inside an **approved** session (messages that arrive before approval are ignored).

**Clipboard (text):** each side watches its own clipboard with the Windows clipboard sequence number (the text is read only when it changes). Newly copied text is sent as `{"type": "clipboard", "text"}` and written to the other side's clipboard; text that came from the other side is not echoed back. Whatever was on the clipboard **before** the session started is not sent. Limit: 1,000,000 characters.

**Files:** drag files from Explorer onto the viewer window (or, on the sharing side, onto the main window during a session), or use **📁 Dosya gönder** (Send file) in the viewer's top bar or in the host's red banner. **✕ İptal** (Cancel) is enabled while a transfer is running: it empties the queue, stops the file being sent and refuses the file being received; the other side is told and deletes the partial file. **Alınan dosyalar** (Received files) opens the folder. Dropped folders are skipped (with a note); drag the files inside them instead.

Drag-and-drop uses Windows' own `WM_DROPFILES` message (no extra library, `dragdrop.py`). The window procedure only puts the dropped paths in a queue; Tk picks them up every 100 ms. Calling into Tk from inside the window procedure crashes Python, so this split is required.

```
file_start {id, name, size}  →  chunks  b"F" | id | ≤ 64 KB  →  file_end {id, sha256}
           ←  file_ack {id, received} per chunk            ←  file_done / file_error
```

- At most 8 chunks (~512 KB) are unacknowledged at a time, so a large file does not freeze the video (measured: video keeps flowing during a 5 MB transfer).
- Received files are written as `name.part` in `Downloads\Ofis Uzaktan Bağlantı` and renamed only if the size and SHA-256 match; existing files are never overwritten (`name (2).ext`). Nothing is opened automatically.
- The incoming name is cleaned: folder separators (`..\`, `C:\…`), forbidden characters and reserved Windows names (`CON`, `NUL`, …) cannot escape the folder. The transfer is refused if the disk does not have enough free space. If the session ends, unfinished `.part` files are deleted.

## Security

**Handshake (protocol 2, `secure.py`).** The password is never sent over the network.

```
host   → viewer   challenge {v: 2, nonce_h (16 B), pub_h (X25519)}            in the clear
viewer → host     auth      {v: 2, nonce_v (16 B), pub_v (X25519), mac}       in the clear
viewer → host     hello     {name, id}                                          encrypted (first message)
host   → viewer   auth_ok {width, height, encoder}  or  denied                  encrypted

transcript = SHA-256("uzakbaglan/v2" | nonce_h | nonce_v | pub_h | pub_v)
pw_key     = scrypt(password, salt = "uzakbaglan/v2/pw" | nonce_h | nonce_v, N = 2^16, r = 8, p = 1)
ikm        = pw_key | X25519(shared secret)
keys       = HKDF-SHA256(ikm, salt = nonce_h | nonce_v, info = label | transcript)
             labels: "auth", "host->viewer", "viewer->host"
mac        = HMAC-SHA256(auth key, "viewer-auth" | transcript)
```

- Both sides pick fresh random nonces and fresh X25519 keys for every connection, so every session, and each direction of it, has its own keys. Someone who only records the traffic cannot compute the keys, not even by guessing the password later, because the X25519 shared secret is missing. A wrong password gives a wrong `mac`: the host answers `auth_failed` and no session starts.
- The host proves that it knows the password implicitly: its first encrypted message (`auth_ok` or `denied`) only decrypts if both sides derived the same keys.
- The connecting computer sends its name and ID in `hello`; the host shows them in the approval dialog and on the banner. They are the other computer's own claim and are not verified.

**Encrypted session.** After the handshake every message, text or binary, on every channel (video, pointer, input, clipboard, files, control), is sent as one binary AES-256-GCM message:

```
wire  = counter (8 B, big-endian) | type (1 B: 0 = JSON, 1 = binary) | ciphertext | tag (16 B)
nonce = direction (1 B) | 0x000000 | counter (8 B)            (96 bits; separate key per direction)
AAD   = counter | type
```

- The receiver accepts only the exact next counter: a replayed, reordered, tampered, truncated or unencrypted session message closes the session immediately (host: the session ends and the relay is told; viewer: "Güvenlik denetimi başarısız" and disconnect). Before the first encrypted message the viewer accepts only the host's plaintext `auth_failed` / `error`. The relay's own `registered` message is accepted only once, at the start, while nobody is paired, so a connected peer cannot fake it.
- Handshake fields are checked strictly before any expensive work (exact-length lower-case hex; anything else, including non-ASCII text, is rejected as a malformed request). A malformed request gets "Geçersiz bağlantı isteği", does not count as a wrong password, and any unexpected error while handling a message ends only that session: the computer stays shareable.
- When a session ends, its channel is closed: messages still being sent by that session's threads (video, pointer, file transfer) are dropped and can never reach the next session.
- Sender threads (video, pointer, clipboard, file transfer, acks) encrypt and send under one lock, so counter order is always the order on the wire. Encryption writes straight into the output buffer (`AESGCM.encrypt_into`).
- **Measured cost** (this laptop, `cryptography` 50): encrypt + decrypt ~13 µs for a 16 KB frame, ~26 µs for a 64 KB file chunk, ~81 µs for a 250 KB keyframe; about 0.4 ms of CPU per second at 30 fps (both sides together). Handshake: ~0.16 s on each side (scrypt N = 2^16, 64 MB). The 1080p tests still reach 30 fps.
- **Versions:** an old program (protocol 1, plain HMAC) on either side gets a clear message instead of a broken session: "Karşı bilgisayardaki program eski sürüm … Lütfen karşı bilgisayardaki programı güncelleyin" or "Bağlanılan bilgisayardaki program daha yeni bir sürüm … Lütfen bu bilgisayardaki programı güncelleyin".

**LAN only.** The discovery responder (UDP 47888) and the embedded relay (random TCP port) bind only to 127.0.0.1 and this computer's IPv4 addresses in 10.0.0.0/8, 172.16.0.0/12 and 192.168.0.0/16, never to 0.0.0.0. The address list is checked every 15 s, so a new DHCP address or adapter is picked up without a restart. An address that cannot be opened is retried on every check (logged once per error), and when an address disappears its listener and open connections are closed. The discovery port is opened exclusively (`SO_EXCLUSIVEADDRUSE`), so another program on the same computer cannot take it over and answer in its place. Connections and discovery questions from any other source address are refused and logged (`… reddedildi: <ip> yerel ağ adresi değil`, at most once a minute per address); the viewer also ignores discovery answers from non-private addresses. Extra ranges (for example a VPN using 100.64.0.0/10) can be allowed in `config.json`: `"lan_networks": ["100.64.0.0/10"]`.

**Approval and visibility.**

- Even with the correct password, there is no image/input until the user approves. Only one session at a time.
- **Timeouts:** a connection request must finish the handshake (password proof and the computer's name/ID) within 10 s, and the approval question (**İzin ver** / **Reddet**) declines itself after 60 s (the host also declines on its own after 65 s if the question never answers). Until then the computer is "busy" for other viewers, so nobody can hold it busy indefinitely by connecting and staying silent.
- While a session runs, a borderless, always-on-top banner with the viewer's name/ID and **Oturumu sonlandır** stays at the top centre of the screen even if the main window is minimised; it has no close button, ignores Alt+F4, cannot be dragged (during the session the mouse is also in the viewer's hands), and is re-raised and put back in place every 1.5 s. When the session starts the main window is restored, brought to the front and flashed on the taskbar.
- **Attempt limit:** after 5 wrong passwords the password is renewed automatically (malformed requests do not count).
- **Input validation:** unknown keys/buttons are rejected, coordinates are clamped; when the session ends, any pressed keys are released.

**Internet mode (`p2p.py`, off and not in the exe).** Only introduction messages lasting a few seconds pass through ntfy.sh. Since signalling v2 they are encrypted with AES-256-GCM under `scrypt(session password, salt = "uzakbaglan-sinyal-v2:" + ID, N = 2^16)` (computed once per password); the ntfy topic is a hash of the ID that says nothing about the key. Knowing the ID alone is no longer enough to compute the key (in v1 the key was SHA-256 of the 9-digit ID), but this is still **not strong**: the key is static, so anyone reading the public ntfy topic can take one offer and guess the password offline, and the topic hash does not hide the ID (9 digits can be tried). **Internet mode must stay off until the introduction uses a PAKE or another authenticated ephemeral exchange** (warning at the top of `p2p.py`). Image, input and password never go through ntfy; the WebRTC channel is DTLS-encrypted and carries the same encrypted session.

**Known weakness: offline guessing by an active LAN attacker.** Someone who only records the traffic learns nothing (X25519). But a machine on the office LAN that answers discovery for your ID before the real computer does (it wins the discovery race) receives the connecting computer's `mac` and can then guess the password offline, without the 5-attempt limit. The password has 8 characters from 32 symbols (2^40 ≈ 1.1 × 10^12 possibilities) and each guess costs one scrypt with N = 2^16: measured ~0.16 s and 64 MB on the development laptop, about 5,700 CPU-core-years for the whole space (half that on average). Many cores or GPUs make it faster, so this is a cost, not a guarantee. The real fix is a password-authenticated key exchange (CPace / SPAKE2), which `cryptography` does not provide; it is the next security step in [DURUM.md](DURUM.md). Until then: keep the password private, renew it (**↻ Yenile**) after use, and trust only the approval dialog, not the name it shows (the name and ID are the connecting computer's own claim).

## Known limitations

- A direct connection does not work on every network (roughly 1–2 in 10 attempts fail; symmetric NAT, CGNAT, some corporate firewalls). There is no relay (TURN) server.
- Office discovery only works within the same subnet (broadcasts do not cross VLANs).
- Primary screen only. If the pointer moves to another monitor on the sharing side, it disappears from the view until it comes back.
- Clipboard sharing is text only (no images or copied files; drag files onto the window or use **📁 Dosya gönder**). Folders cannot be sent as a whole. No remote file browsing, chat or Ctrl+Alt+Del; input cannot be sent to UAC / administrator windows.
- Programs from before protocol 2 (unencrypted office channel) and this version cannot connect to each other; update both computers.
- The exe is unsigned: SmartScreen may show an "Unknown publisher" warning.
