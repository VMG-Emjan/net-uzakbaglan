# Ofis Uzaktan Bağlantı — Detailed usage and architecture

> For now the program is used **only inside the office network**. The internet channel described below (STUN + ntfy.sh + WebRTC) is kept in the code but switched off (`INTERNET_ENABLED = False` in `common.py`) and is not included in the exe.

## Usage

1. Open `OfisUzaktanBaglanti.exe` on both computers, which must be on the same office network (startup takes ~8 s because the 60 MB package is unpacked; on first run an antivirus scan can make it longer).
2. On the left, **Bu bilgisayar** (This computer): ID and password. Give these only to someone you trust. **↻ Yenile** (Refresh) changes the password.
3. On the right, **Uzak bilgisayara bağlan** (Connect to remote computer): the other side's ID and password → **Bağlan** (Connect).
4. A confirmation window appears on the sharing side. If **Evet** (Yes) is chosen, the session starts; it can be ended at any moment from the red banner at the top of the window.
5. The bottom line reads **Yalnızca ofis ağı · internete bağlanmaz** (Office network only · does not connect to the internet): the program does not contact any external service.

When connecting, the ID is searched for on the office network (~1 s). If it is not found, the program says so: check that the other computer has the program open and is on the same network (and the same subnet; broadcasts do not cross VLANs). On first launch Windows Firewall may ask for permission: allow it for **Private networks**.

*(When the internet channel is enabled again: if the peer is not found on the office network, the internet is tried (~3 s). Virtual network adapters (Hyper-V, WSL, Bluetooth, etc.) are excluded from address gathering; this speeds up the connection by ~10 s.)*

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
| `host.py` | Sharing session: HMAC verification, approval, 30 fps streaming loop, applying input (pynput) |
| `video.py` | Video pipeline: DXGI capture, H.264 encoder selection, frame header, send window, bitrate control, decoder |
| `cursor.py` | Remote mouse pointer: reads the pointer position and shape on the sharing side (Windows API), message validation for the viewer |
| `clipboard.py` | Two-way text clipboard (Windows API, change detection with the clipboard sequence number) |
| `transfer.py` | Two-way file transfer over the session connection: chunks, send window, SHA-256 check, safe file names |
| `extras.py` | Opens clipboard + file transfer for an approved session and closes them when it ends; Turkish status texts |
| `dragdrop.py` | Drag-and-drop of files onto a Tk window on Windows (`WM_DROPFILES`) |
| `diagnose.py` | `--tani` mode: measures capture + encode capacity and writes it to `tani.txt` |
| `viewer.py` | Connecting session and the remote screen window |
| `lan.py` | Embedded relay server + UDP discovery |
| `p2p.py` | WebRTC (aiortc) + ntfy.sh introduction; exposes the same interface as websockets |
| `relay_server.py` | Relay that matches IDs (runs embedded in the office; can also run as a separate server if desired) |
| `common.py` | Password/HMAC, persistent ID, settings, key mapping, thread → UI bridge |

All channels carry the same message protocol (`register`, `peer_joined`, `challenge`, `auth`, `auth_ok`, `input`, `ack`, `keyframe`, `cursor_shape`, `cursor`, `clipboard`, `file_*`, H.264 frames and file chunks), so the session logic is independent of the channel.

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

- **Password:** never sent over the network. The sharing side sends a random *nonce*, and the connecting side returns `HMAC-SHA256(password, nonce)`.
- **Approval:** even with the correct password, there is no image/input until the user approves. Only one session at a time.
- **Attempt limit:** after 5 failed attempts the password is renewed automatically.
- **Input validation:** unknown keys/buttons are rejected, coordinates are clamped; when the session ends, any pressed keys are released.
- **ntfy.sh:** only introduction messages lasting a few seconds pass through it, encrypted with AES-GCM using a key derived from the ID. Image, input and password never go through it; the WebRTC channel is additionally encrypted with DTLS. Someone who knows the ID can open the introduction messages (they only see IP addresses); connecting still requires the password and approval.
- The **office** channel uses unencrypted `ws://` (the image travels in the clear on the local network).

## Known limitations

- A direct connection does not work on every network (roughly 1–2 in 10 attempts fail; symmetric NAT, CGNAT, some corporate firewalls). There is no relay (TURN) server.
- Office discovery only works within the same subnet (broadcasts do not cross VLANs).
- Primary screen only. If the pointer moves to another monitor on the sharing side, it disappears from the view until it comes back.
- Clipboard sharing is text only (no images or copied files; drag files onto the window or use **📁 Dosya gönder**). Folders cannot be sent as a whole. No remote file browsing, chat or Ctrl+Alt+Del; input cannot be sent to UAC / administrator windows.
- The exe is unsigned: SmartScreen may show an "Unknown publisher" warning.
