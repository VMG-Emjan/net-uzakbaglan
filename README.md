<div align="center">

<img src="docs/assets/logo.svg" alt="Ofis Uzaktan Bağlantı logo" width="120">

# Ofis Uzaktan Bağlantı (Office Remote Connection)

**Remote desktop inside the office: ID + password, approval first, encrypted session, and the screen never leaves the network.**

A single-exe remote desktop program (Python) for use **inside an office network**, in the style of Alpemix / AnyDesk, working with an ID + password. (Formerly *UzakBağlan*.)<br />
No server, no internet: peers find each other by UDP broadcast and connect directly.

[![Python](https://img.shields.io/badge/Python-single%20exe-3776ab?style=flat-square&logo=python&logoColor=white)](exe_derle.py)
[![Tests](https://img.shields.io/badge/tests-192%20passed-2ea44f?style=flat-square)](#quality)
[![Video](https://img.shields.io/badge/video-1080p%2030%20fps%20H.264-f4c430?style=flat-square)](BENIOKU.md#architecture)
[![Encryption](https://img.shields.io/badge/session-AES--256--GCM-2ea44f?style=flat-square)](#security)
[![Network](https://img.shields.io/badge/network-office%20LAN%20only-24292f?style=flat-square)](BENIOKU.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f?style=flat-square)](LICENSE)

<sub>**English** · [Türkçe sürüm (Releases)](https://github.com/VMG-Emjan/net-uzakbaglan/releases/tag/turkce)</sub>

> 🇹🇷 **Türkçe sürüm:** Bu projenin Türkçe belgeli hâli [Releases → Türkçe sürüm](https://github.com/VMG-Emjan/net-uzakbaglan/releases/tag/turkce) altında. *(A Turkish-language edition is available under Releases.)*

<a href="#get-started"><img alt="Get started" src="https://img.shields.io/badge/Get%20started-4493F8?style=for-the-badge" height="40"></a> <a href="BENIOKU.md"><img alt="Usage and architecture" src="https://img.shields.io/badge/Usage%20%26%20architecture-24292f?style=for-the-badge" height="40"></a> <a href="DURUM.md"><img alt="Status" src="https://img.shields.io/badge/Status%20%26%20next%20steps-24292f?style=for-the-badge" height="40"></a> <a href="#code-signing-policy"><img alt="Code signing policy" src="https://img.shields.io/badge/Code%20signing%20%26%20privacy-24292f?style=for-the-badge" height="40"></a>

<br />

<img src="docs/assets/hero.svg" alt="The viewer enters ID and password and proves the password without sending it; the ID is found on the office LAN by UDP broadcast on port 47888 and a direct, AES-256-GCM encrypted session is made; the host must approve and shows an always-on-top banner while streaming 1080p 30 fps H.264." width="1000" />

<sub>Discovery, proof, consent, then encrypted pixels.</sub>

<img src="docs/assets/readme/screen-pytest.jpg" alt="Terminal: an earlier run of the test suite gives 45 passed, 1 skipped; two encoder benchmarks print 1080p scrolling at 30.0 fps, 4.0 Mbit/s on NVIDIA and 30.0 fps, 2.1 Mbit/s in software." width="1000" />

<sub>Real output of an earlier run of the test suite on Windows (before the clipboard, file transfer and security updates). Outbound HTTP was blocked for the run, so the internet-mode test skipped. Current numbers: [Quality](#quality).</sub>

</div>

## What it does

- Every computer that opens the program gets a permanent 9-digit ID and a new 8-character password on every launch, shown as `abcd-2345` (when typing it, the dash, spaces and capital letters do not matter); you connect using the other side's ID and password.
- **Office network only:** no server and no internet needed; the ID is found on the local network via UDP broadcast and the connection is made directly. The program listens **only on this computer's private LAN addresses** (10/8, 172.16/12, 192.168/16) and 127.0.0.1, never on 0.0.0.0, and refuses connections and discovery questions from any other address. It does not contact any external service, and the screen never leaves the local network.
- **Video: 1080p, 30 fps, ~2–4 Mbit/s.** GPU screen capture via DXGI, H.264 encoding (NVIDIA → Intel → AMD → software; the first one that works), and a stream that adapts itself to the network (at most 4 frames in flight, bitrate steps 8 → 4 → 2 → 1 Mbit/s). The remote mouse pointer is shown in its real shape (arrow, text cursor, hand…).
- **Clipboard sharing and file transfer, both ways:** text copied on one side can be pasted on the other; files go over the same connection — **drag them onto the window** or use **📁 Dosya gönder** (Send file), stop them any time with **✕ İptal** (Cancel) — and land in `Downloads\Ofis Uzaktan Bağlantı`, checked with SHA-256 and never opened automatically. A large file does not freeze the video.
- **Encrypted session:** after the password check, every message of the session (video, pointer, mouse/keyboard, clipboard, files, control) is encrypted and authenticated with AES-256-GCM under per-session, per-direction keys. The password itself is never sent. See [Security](#security).
- **Consent first:** even if the password is correct, no image is sent and mouse/keyboard do not work until the person sharing the screen **gives approval** (the dialog shows the name and ID the connecting computer reports). For the whole session an **always-on-top banner** stays on screen, even when the program window is minimised, with an **Oturumu sonlandır** (End session) button; the program window is also restored and flashed when a session starts.
- **Internet mode (disabled, must stay off for now):** the code for connecting across networks (Google STUN + ntfy.sh introduction + WebRTC, `p2p.py`) stays in the repository, but it is switched off (`INTERNET_ENABLED = False` in `common.py`) and not included in the exe. Its introduction encryption is not strong enough (anyone reading the public ntfy topic could try to guess the password offline); it must not be turned on before that is replaced by a password-authenticated key exchange.

## Get started

### Running
```
pip install -r requirements.txt
python app.py                       # application
python -m pytest -q tests           # tests (the internet test is skipped if ntfy.sh is unreachable)
python exe_derle.py                 # single exe: dist/OfisUzaktanBaglanti.exe
OfisUzaktanBaglanti.exe --tani      # 30 fps capacity + encryption self-test (result: tani.txt)
```

**Download:** [github.com/VMG-Emjan/net-uzakbaglan/releases](https://github.com/VMG-Emjan/net-uzakbaglan/releases) (unsigned until the SignPath application is accepted). Both computers need the same protocol version: a version from before the encrypted session cannot connect to a newer one and shows "update the other computer" instead.

## Showcases

### Connect inside the office network

<img src="docs/assets/readme/connect.svg" alt="The main window shows this computer's ID and password and a connect panel; the host gets an approval dialog and an always-on-top banner; the ID is found by UDP broadcast, the password is proven with X25519 and scrypt and the session is encrypted with AES-256-GCM." width="800" />

<sub>`tests/test_end_to_end.py`, `tests/test_channels.py` and `tests/test_security.py` run a real host and viewer over localhost, including tampered, replayed and unencrypted messages. The app window itself was not opened for this README (desktop app; no remote session was started).</sub>

### 1080p at 30 fps on ordinary PCs

<img src="docs/assets/readme/video.svg" alt="DXGI capture feeds the first working H.264 encoder (NVIDIA, Intel, AMD, software), a send window and bitrate control; measured 30.0 fps at 4.0 Mbit/s on NVIDIA and 30.0 fps at 2.1 Mbit/s in software." width="800" />

The fps figures come from `tests/test_video.py` on this machine; they stay the same with session encryption on (2026-12-07: 30.0 fps / 4.0 Mbit/s NVIDIA, 30.0 fps / 2.1 Mbit/s software).

## Security

| | |
|---|---|
| **Handshake** | The host sends a random 16-byte nonce and an ephemeral X25519 public key; the viewer answers with its own nonce, X25519 key and an HMAC-SHA256 proof. Keys come from HKDF-SHA256 over `scrypt(password, both nonces)` (N = 2¹⁶: ~0.16 s and 64 MB per guess) plus the X25519 shared secret, with both nonces as salt and a hash of the whole handshake in the info. The password never travels; someone who only listens cannot derive the keys even if they later guess the password (forward secrecy from the ephemeral X25519 keys). |
| **Session** | Every WebSocket message after the handshake, text or binary, on every channel (video, pointer, input, clipboard, files, control), is AES-256-GCM: separate keys per direction, 96-bit nonce = direction byte + 64-bit counter, header authenticated. Tampered, replayed, out-of-order or unencrypted messages close the session at once. Measured cost: ~13 µs per 16 KB frame and ~81 µs per 250 KB keyframe (encrypt + decrypt), under 0.1 % of one core at 30 fps. |
| **Versions** | Protocol version 2. An older program on either side gets a clear "update the program on the other / this computer" message instead of connecting. |
| **LAN only** | Discovery (UDP 47888) and the session server (random TCP port) bind only to the computer's private IPv4 addresses and 127.0.0.1, follow address changes every 15 s, and refuse (with a log line) anything from a non-private source. Extra ranges can be allowed with `"lan_networks": ["100.64.0.0/10"]` in `config.json`. |
| **Consent** | No image and no input before the person at the computer says yes; the question declines itself after 60 s, and a request that does not finish the handshake within 10 s is dropped, so nobody can keep the computer "busy". One session at a time; after 5 wrong passwords the password is renewed (malformed requests do not count). An always-on-top banner with **Oturumu sonlandır** stays at the top centre for the whole session; it cannot be closed or dragged away. |

**Known weakness (offline guessing by an active LAN attacker).** Someone who only listens learns nothing. But a machine on the office LAN that answers discovery for your ID before the real computer does (it "wins the race") receives your computer's password proof and can then try passwords offline, without the 5-attempt limit. The password has 8 characters from 32 symbols (2⁴⁰ ≈ 1.1 × 10¹²), and each guess costs one scrypt (N = 2¹⁶): measured ~0.16 s and 64 MB on the development laptop, about 5,700 CPU-core-years for the whole space. Many cores or GPUs make this faster, so it is a cost, not a guarantee. The real fix is a password-authenticated key exchange (CPace / SPAKE2), planned as the next step ([DURUM.md](DURUM.md)). The computer name and ID in the approval dialog are what the connecting computer reports; they are not verified. Details: [BENIOKU.md → Security](BENIOKU.md#security).

## How it works

Usage steps, the LAN/internet architecture diagram and the role of each file: [BENIOKU.md](BENIOKU.md).

## Quality

- `python -m pytest -q tests`: **192 passed, 1 skipped** (2026-12-07, after the session encryption, LAN-only binding, always-on-top banner and a security review; outbound network blocked on purpose, so the internet test skipped). `tests/test_security.py` (63) covers key derivation, round trips, tampering, replay and out-of-order messages, plaintext after the handshake (both sides), wrong password, protocol-version mismatch, the internet signalling key, the LAN address filter and the banner; `tests/test_hardening.py` (50) covers malformed handshakes (the host keeps serving), handshake and consent timeouts, the password format, spoofed relay messages, messages from an ended session, listener retries and removal, the exclusive discovery port, and the banner and consent dialog.
- Two separate processes (host + viewer) on one computer: discovery, session, input and a recorded copy of the traffic: after the handshake only binary ciphertext is on the wire; none of the frame contents, input, clipboard text, computer name or password appear in it.
- Earlier runs: 80 passed (clipboard, file transfer, drag-and-drop), 45 passed / 1 skipped (the screenshot above).

## Known limitations

- Office network only: broadcasts do not cross VLANs or subnets.
- Internet mode is switched off and not in the exe.
- Windows only (DXGI capture, Windows API pointer).
- Programs from before protocol 2 cannot connect to this version (and the other way round).

## Code signing policy

Free code signing provided by [SignPath.io](https://about.signpath.io/), certificate by [SignPath Foundation](https://signpath.org/)
(application pending — current releases are unsigned). Only `OfisUzaktanBaglanti.exe`, built by GitHub Actions from a tagged
commit of this repository, will be signed. Full [code signing policy](CODE_SIGNING_POLICY.md).

İmzalama politikası: [CODE_SIGNING_POLICY.md](CODE_SIGNING_POLICY.md)

### Privacy policy

The program makes **no internet connections**, has no telemetry, update check or account. On the office LAN it answers
discovery questions for its own ID, and sends the screen, input, clipboard text and chosen files only in a session that the
person at the computer approved, encrypted with AES-256-GCM. Every connection is listed in the
[full privacy policy](CODE_SIGNING_POLICY.md#privacy-policy).

## License

The source is MIT-licensed ([LICENSE](LICENSE)). The Windows executable also bundles third-party components (including GPL FFmpeg codecs, LGPL pynput and `cryptography`), so the executable as a whole is distributed under GPL-3.0-or-later terms (the Apache-2.0 OpenSSL inside `cryptography` is compatible with GPLv3, not with GPLv2): see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Documentation

| Document | Contents |
|---|---|
| [BENIOKU.md](BENIOKU.md) | Detailed usage, architecture, video pipeline, clipboard and file transfer, security |
| [DURUM.md](DURUM.md) | Where we left off and next steps |
| [Code signing policy / İmzalama politikası](CODE_SIGNING_POLICY.md) | What is signed, who approves, release process, full privacy policy |
| [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) | Licenses of the components bundled in the exe |
| [LICENSE](LICENSE) | MIT license of the source code |
