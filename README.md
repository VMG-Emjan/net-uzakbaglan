# UzakBağlan

> 🇹🇷 **Türkçe sürüm:** Bu projenin Türkçe belgeli hâli [Releases → Türkçe sürüm](https://github.com/VMG-Emjan/net-uzakbaglan/releases/tag/turkce) altında. *(A Turkish-language edition is available under Releases.)*

A single-exe remote desktop program (Python) in the style of Alpemix / AnyDesk, working with an ID + password.

- Every computer that opens the program gets a permanent 9-digit ID and a new password on every launch; you connect using the other side's ID and password.
- **Office (local network):** no server and no internet needed; the ID is found on the local network via UDP broadcast and the connection is made directly.
- **Internet:** no server of your own needed; the public address is learned via Google STUN, the two sides are introduced through ntfy.sh (encrypted), and the screen streams directly between the two computers over WebRTC.
- **Video: 1080p, 30 fps, ~2–4 Mbit/s.** GPU screen capture via DXGI, H.264 encoding (NVIDIA → Intel → AMD → software; the first one that works), and a stream that adapts itself to the network.
- The password is never sent over the network (it is proven with HMAC); even if the password is correct, no image is sent and mouse/keyboard do not work until the person sharing the screen **gives approval**; a red warning banner stays visible for the whole session.

## Running
```
pip install -r requirements.txt
python app.py              # application
python -m pytest -q tests  # tests (the internet test is skipped if ntfy.sh is unreachable)
python exe_derle.py        # single exe: dist\UzakBaglan.exe
UzakBaglan.exe --tani      # is this computer fast enough for 30 fps? (result: tani.txt)
```

Detailed usage and architecture: [BENIOKU.md](BENIOKU.md). Where we left off and next steps: [DURUM.md](DURUM.md).
