# Ofis Uzaktan Bağlantı (Office Remote Connection)

> 🇹🇷 **Türkçe sürüm:** Bu projenin Türkçe belgeli hâli [Releases → Türkçe sürüm](https://github.com/VMG-Emjan/net-uzakbaglan/releases/tag/turkce) altında. *(A Turkish-language edition is available under Releases.)*

A single-exe remote desktop program (Python) for use **inside an office network**, in the style of Alpemix / AnyDesk, working with an ID + password. (Formerly *UzakBağlan*.)

- Every computer that opens the program gets a permanent 9-digit ID and a new password on every launch; you connect using the other side's ID and password.
- **Office network only:** no server and no internet needed; the ID is found on the local network via UDP broadcast and the connection is made directly. The program does not contact any external service, and the screen never leaves the local network.
- **Video: 1080p, 30 fps, ~2–4 Mbit/s.** GPU screen capture via DXGI, H.264 encoding (NVIDIA → Intel → AMD → software; the first one that works), and a stream that adapts itself to the network. The remote mouse pointer is shown in its real shape (arrow, text cursor, hand…).
- The password is never sent over the network (it is proven with HMAC); even if the password is correct, no image is sent and mouse/keyboard do not work until the person sharing the screen **gives approval**; a red warning banner stays visible for the whole session.
- **Internet mode (currently disabled):** the code for connecting across networks (Google STUN + encrypted ntfy.sh introduction + WebRTC, `p2p.py`) stays in the repository and is tested, but it is switched off (`INTERNET_ENABLED = False` in `common.py`) and not included in the exe.

## Running
```
pip install -r requirements.txt
python app.py                       # application
python -m pytest -q tests           # tests (the internet test is skipped if ntfy.sh is unreachable)
python exe_derle.py                 # single exe: dist/OfisUzaktanBaglanti.exe
OfisUzaktanBaglanti.exe --tani      # is this computer fast enough for 30 fps? (result: tani.txt)
```

Detailed usage and architecture: [BENIOKU.md](BENIOKU.md). Where we left off and next steps: [DURUM.md](DURUM.md).
