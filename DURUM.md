# Status — where we left off and next steps

_Last updated: 2026-12-07 (office-only)_

## Done

- [x] Relay server, ID + password, HMAC verification, user approval, red warning banner
- [x] Mouse / wheel / keyboard (Turkish characters, Ctrl shortcuts)
- [x] Persistent machine ID (`config.json`)
- [x] **Office channel:** embedded relay + UDP 47888 discovery, no server and no internet
- [x] **Internet channel:** aiortc (WebRTC) + Google STUN + ntfy.sh encrypted introduction, 60 KB chunked data channel
- [x] When connecting, office first, then internet; "Office only" option
- [x] Bug fix: closing the ntfy stream blocked the asyncio loop for up to 45 s (connection 50 s → 14 s)
- [x] Guard against the `stdout/stderr = None` crash in the windowed exe (top of `app.py`)
- [x] **Faster connection:** virtual / link-local adapters (Hyper-V, WSL, Wi-Fi Direct, Bluetooth, 169.254.x) are excluded from ICE address gathering; the actual address used to reach the internet is always kept, and if no address remains it falls back to the full list. Address gathering 5.0 s → 0.2 s; internet connection in the exe 12.1 s → 2.6 s
- [x] **Exe verified:** connected to the running exe over both channels with a wrong password, and both returned "Şifre yanlış" (Wrong password) (the discovery + ntfy + WebRTC + HMAC chain works inside the exe)
- [x] **30 fps video pipeline (`video.py`),** replacing JPEG (5–10 fps, 98 KB per frame):
  - GPU screen capture via DXGI (dxcam, without OpenCV; falls back to GDI/mss if DXGI is unavailable)
  - H.264 encoding with the encoder chain NVIDIA → Intel → AMD → software (no output delay, IDR on request; `h264_mf` removed because it delays output by 12 frames)
  - Instead of "send, wait for ack": at most 4 frames in flight (acks carry a sequence number), bitrate steps of 8/4/2/1 Mbit/s depending on the network
  - The viewer decodes and scales to the window size, draws into Tk with `paste`; the top bar shows fps · Mbit/s · encoder
  - `UiDispatcher` polling 40 ms → 8 ms (it was capping drawing at ~20 fps)
  - **Measured (1080p continuous scrolling, all on one computer):** office NVIDIA 30.3 fps / 4.0 Mbit/s; software 30.0 fps / 2.1 Mbit/s; internet (WebRTC) 30.0 fps / 4.0 Mbit/s; real Tk window at full screen 30–31 fps
  - Real screen on this laptop: DXGI 8.5 ms + NVIDIA 6.7 ms → capacity ~45–65 fps
- [x] `--tani` mode (`diagnose.py`): writes to `tani.txt` whether capture + encoding on a computer is fast enough for 30 fps; verified inside the exe
- [x] **Renamed to "Ofis Uzaktan Bağlantı" and switched to office-only use** (2026-12-07): window title, messages and exe (`OfisUzaktanBaglanti.exe`) renamed; the internet channel is off (`INTERNET_ENABLED = False`), the "Office only" checkbox is replaced by a fixed note, `p2p.py` is imported only when the internet channel is on, and WebRTC (aiortc, aioice, pylibsrtp, cryptography) is left out of the exe. Exe 65.9 MB → 60.4 MB; verified in the exe: office discovery + wrong-password rejection, and no ntfy / STUN / WebRTC activity in the log
- [x] `--tani` on a static screen now forces full frames and measures the worst case (it previously measured a single frame)
- [x] Single exe 60.4 MB; tests 30/30 (~16 s)

## Where we left off

Every measurement that can be done on a single computer meets the target (30 fps). **Next step: a test between two real computers on the office network.**

- First run `OfisUzaktanBaglanti.exe --tani` on the other computer: see which encoder is chosen and whether it says "30 fps için: YETERLİ" (sufficient for 30 fps).
- Connect two computers on the same office network. Check the fps / Mbit/s values in the top bar, the mouse, keyboard (Turkish characters, Ctrl+C/V) and the "Bağlantıyı kes" (Disconnect) button. If something goes wrong, keep the `uzakbaglan.log` file from both sides.
- On first launch, Windows Firewall may ask for permission: allow it for "Private networks" (office discovery requires this).

## Next steps

1. **Test with two real computers on the office network** (see above).
2. **Remote mouse pointer:** DXGI does not draw the pointer into the image. The pointer position and shape should be sent separately and drawn in the viewer.
3. **An even faster path (if needed):** dxcam's zero-copy view (`grab_view`) and passing D3D11 textures straight to NVENC to remove CPU copies; optional 60 fps.
4. **Lower resolution on low bandwidth:** encode 720p instead of 1080p at the 1 Mbit/s step.
5. **Exe size and startup time (~8 s):** PyInstaller `--onedir` + an installer, or leaving out unused codecs.
6. **Internet mode (later, if needed):** set `INTERNET_ENABLED = True`, put WebRTC back into the exe (`exe_derle.py`), test across networks, and for networks where a direct connection does not work add an optional TURN server or a fallback to our own relay server (`relay_server.py` is ready).
7. **Encrypt the office channel:** self-signed `wss://` instead of `ws://`, or frame encryption with a key derived from the HMAC.
8. Features (from the Alpemix comparison): clipboard sharing, file transfer, chat, unattended access, multiple monitors.
9. Distribution: a code-signing certificate (SmartScreen / antivirus warnings), version number and update check.
