<div align="center">

<img src="docs/assets/logo.svg" alt="Ofis Uzaktan Bağlantı logo" width="120">

# Ofis Uzaktan Bağlantı (Office Remote Connection)

**Remote desktop inside the office: ID + password, approval first, and the screen never leaves the network.**

A single-exe remote desktop program (Python) for use **inside an office network**, in the style of Alpemix / AnyDesk, working with an ID + password. (Formerly *UzakBağlan*.)<br />
No server, no internet: peers find each other by UDP broadcast and connect directly.

[![Python](https://img.shields.io/badge/Python-single%20exe-3776ab?style=flat-square&logo=python&logoColor=white)](exe_derle.py)
[![Tests](https://img.shields.io/badge/tests-80%20passed-2ea44f?style=flat-square)](#quality)
[![Video](https://img.shields.io/badge/video-1080p%2030%20fps%20H.264-f4c430?style=flat-square)](BENIOKU.md#architecture)
[![Network](https://img.shields.io/badge/network-office%20LAN%20only-24292f?style=flat-square)](BENIOKU.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f?style=flat-square)](LICENSE)

<sub>**English** · [Türkçe sürüm (Releases)](https://github.com/VMG-Emjan/net-uzakbaglan/releases/tag/turkce)</sub>

> 🇹🇷 **Türkçe sürüm:** Bu projenin Türkçe belgeli hâli [Releases → Türkçe sürüm](https://github.com/VMG-Emjan/net-uzakbaglan/releases/tag/turkce) altında. *(A Turkish-language edition is available under Releases.)*

<a href="#get-started"><img alt="Get started" src="https://img.shields.io/badge/Get%20started-4493F8?style=for-the-badge" height="40"></a> <a href="BENIOKU.md"><img alt="Usage and architecture" src="https://img.shields.io/badge/Usage%20%26%20architecture-24292f?style=for-the-badge" height="40"></a> <a href="DURUM.md"><img alt="Status" src="https://img.shields.io/badge/Status%20%26%20next%20steps-24292f?style=for-the-badge" height="40"></a> <a href="#code-signing-policy"><img alt="Code signing policy" src="https://img.shields.io/badge/Code%20signing%20%26%20privacy-24292f?style=for-the-badge" height="40"></a>

<br />

<img src="docs/assets/hero.svg" alt="The viewer enters ID and password and proves the password with HMAC; the ID is found on the office LAN by UDP broadcast on port 47888 and a direct connection is made; the host must approve and shows a red banner while streaming 1080p 30 fps H.264." width="1000" />

<sub>Discovery, proof, consent, then pixels.</sub>

<img src="docs/assets/readme/screen-pytest.jpg" alt="Terminal: the test suite gives 45 passed, 1 skipped; two encoder benchmarks print 1080p scrolling at 30.0 fps, 4.0 Mbit/s on NVIDIA and 30.0 fps, 2.1 Mbit/s in software." width="1000" />

<sub>Real output of the test suite on Windows. Outbound HTTP was blocked for the run, so the internet-mode test skipped; the 45 office-mode and video tests passed.</sub>

</div>

## What it does

- Every computer that opens the program gets a permanent 9-digit ID and a new password on every launch; you connect using the other side's ID and password.
- **Office network only:** no server and no internet needed; the ID is found on the local network via UDP broadcast and the connection is made directly. The program does not contact any external service, and the screen never leaves the local network.
- **Video: 1080p, 30 fps, ~2–4 Mbit/s.** GPU screen capture via DXGI, H.264 encoding (NVIDIA → Intel → AMD → software; the first one that works), and a stream that adapts itself to the network. The remote mouse pointer is shown in its real shape (arrow, text cursor, hand…).
- **Clipboard sharing and file transfer, both ways:** text copied on one side can be pasted on the other; files go over the same connection — **drag them onto the window** or use **📁 Dosya gönder** (Send file), stop them any time with **✕ İptal** (Cancel) — and land in `Downloads\Ofis Uzaktan Bağlantı`, checked with SHA-256 and never opened automatically. A large file does not freeze the video.
- The password is never sent over the network (it is proven with HMAC); even if the password is correct, no image is sent and mouse/keyboard do not work until the person sharing the screen **gives approval**; a red warning banner stays visible for the whole session.
- **Internet mode (currently disabled):** the code for connecting across networks (Google STUN + encrypted ntfy.sh introduction + WebRTC, `p2p.py`) stays in the repository and is tested, but it is switched off (`INTERNET_ENABLED = False` in `common.py`) and not included in the exe.

## Get started

### Running
```
pip install -r requirements.txt
python app.py                       # application
python -m pytest -q tests           # tests (the internet test is skipped if ntfy.sh is unreachable)
python exe_derle.py                 # single exe: dist/OfisUzaktanBaglanti.exe
OfisUzaktanBaglanti.exe --tani      # is this computer fast enough for 30 fps? (result: tani.txt)
```

## Showcases

### Connect inside the office network

<img src="docs/assets/readme/connect.svg" alt="The main window shows this computer's ID and password and a connect panel; the host gets an approval dialog and a red banner; the ID is found by UDP broadcast and the password is proven with HMAC." width="800" />

<img src="docs/assets/readme/screen-pytest.jpg" alt="The same test run: 45 passed, 1 skipped, including the end-to-end host and viewer tests." width="800" />

<sub>Real test output. `tests/test_end_to_end.py` and `tests/test_channels.py` run a real host and viewer over localhost. The app window itself was not opened for this README (desktop app; no remote session was started).</sub>

### 1080p at 30 fps on ordinary PCs

<img src="docs/assets/readme/video.svg" alt="DXGI capture feeds the first working H.264 encoder (NVIDIA, Intel, AMD, software), a send window and bitrate control; measured 30.0 fps at 4.0 Mbit/s on NVIDIA and 30.0 fps at 2.1 Mbit/s in software." width="800" />

The two fps lines in the screenshot above come from `tests/test_video.py` on this machine.

## How it works

Usage steps, the LAN/internet architecture diagram and the role of each file: [BENIOKU.md](BENIOKU.md).

## Quality

- `python -m pytest -q tests`: 80 passed (2026-12-07, after adding the remote pointer, clipboard sharing, file transfer, drag-and-drop and cancel; the internet test ran because outbound HTTP was allowed).
- Earlier run for the screenshots in this README: 45 passed, 1 skipped (internet test; outbound HTTP blocked on purpose).

## Known limitations

- Office network only: broadcasts do not cross VLANs or subnets.
- Internet mode is switched off and not in the exe.
- Windows only (DXGI capture, Windows API pointer).

## Code signing policy

> The source is MIT-licensed. The Windows executable also bundles third-party components (including GPL FFmpeg codecs and LGPL pynput), so the executable as a whole is distributed under GPL-2.0-or-later terms: see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Free code signing provided by [SignPath.io](https://signpath.io), certificate by [SignPath Foundation](https://signpath.org)
(application pending — current releases are unsigned).

- Committers and reviewers: [VMG-Emjan](https://github.com/VMG-Emjan)
- Approvers: [VMG-Emjan](https://github.com/VMG-Emjan)
- Build: every release binary is built from this repository's source by GitHub Actions
  ([`.github/workflows/release.yml`](.github/workflows/release.yml), PyInstaller via [`exe_derle.py`](exe_derle.py)) and each release is approved manually.

**Download:** [github.com/VMG-Emjan/net-uzakbaglan/releases](https://github.com/VMG-Emjan/net-uzakbaglan/releases).
This project uses SignPath Foundation for code signing once its application is accepted; until then the exe is unsigned.

### Privacy policy

The released exe makes **no internet connections**: internet mode is switched off (`INTERNET_ENABLED = False` in
[`common.py`](common.py)) and its code (`p2p.py`, `aiortc`, `cryptography`) is excluded from the exe. There is no
telemetry, no update check and no account. Network traffic stays on the local network and happens only while the
program is open:

| Connection | When | What is sent |
|---|---|---|
| UDP port 47888, listening on all interfaces | while the program is open | it answers a LAN broadcast that asks for **this computer's exact 9-digit ID** with that ID and a TCP port number |
| UDP broadcast to 255.255.255.255:47888 and 127.0.0.1 | when *you* click connect | the 9-digit ID you typed |
| WebSocket server on a random TCP port, all interfaces | while the program is open | nothing until a peer connects; the password is never sent (HMAC challenge only) |
| WebSocket session between the two computers on the LAN | only after the correct password **and** an explicit "Yes" from the person at the shared computer | screen video, mouse pointer shape, mouse/keyboard input, clipboard text (both ways) and files the users choose to send |

Note: the LAN session is plain WebSocket (`ws://`), not TLS: other devices on the same network segment could observe
the session traffic. Use it only on a network you trust.

Files kept on disk: `config.json` (the computer ID and settings) and `uzakbaglan.log` next to the exe, `tani.txt`
after `--tani`, and received files in `Downloads\Ofis Uzaktan Bağlantı`.

Optional internet mode (source only, off by default, not in the exe): if a developer turns it on and builds it
themselves, it would contact [ntfy.sh](https://ntfy.sh) (AES-GCM-encrypted connection offers/answers, topic derived
from the computer ID; [ntfy privacy policy](https://ntfy.sh/docs/privacy/)) and Google STUN servers
`stun.l.google.com` / `stun1.l.google.com` (to learn the public IP address; [Google privacy policy](https://policies.google.com/privacy)),
and then send the session peer-to-peer over WebRTC (DTLS-encrypted).

## Documentation

Detailed usage and architecture: [BENIOKU.md](BENIOKU.md). Where we left off and next steps: [DURUM.md](DURUM.md). Code signing and privacy: [Code signing policy](#code-signing-policy). License: [MIT](LICENSE).
