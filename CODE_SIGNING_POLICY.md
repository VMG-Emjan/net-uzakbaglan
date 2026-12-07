# Code signing policy

Free code signing provided by [SignPath.io](https://about.signpath.io/), certificate by
[SignPath Foundation](https://signpath.org/).

> Status: application submitted to the SignPath Foundation (December 2026). Until it is approved, release
> files are unsigned.

## What is signed

Only the Windows executable `OfisUzaktanBaglanti.exe`, built from this repository by the GitHub Actions workflow
[`.github/workflows/release.yml`](.github/workflows/release.yml) (PyInstaller via [`exe_derle.py`](exe_derle.py)).
Every signed file comes from a tagged commit (`v<version>`) of <https://github.com/VMG-Emjan/net-uzakbaglan>;
nothing built on a developer's own computer is signed.

The other release files, [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) and [`LICENSE`](LICENSE), are text and
are not signed. Third-party components bundled inside the single exe (Python runtime, PyAV with FFmpeg, pynput,
`cryptography` and others, see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)) are not signed with our certificate
on their own; they are covered only as part of our executable.

## Team roles

| Role | Members |
|---|---|
| Committers and reviewers | [Emircan (VMG-Emjan)](https://github.com/VMG-Emjan) |
| Approvers (approve each signing request) | [Emircan (VMG-Emjan)](https://github.com/VMG-Emjan) |

Multi-factor authentication is required for all team members on GitHub and SignPath.

## Release process

1. Changes are committed to `main` on GitHub; no force pushes.
2. A maintainer pushes a tag `v<version>`; the version written into the exe's version resource is taken from that
   tag ([`tools/version_info.py`](tools/version_info.py)).
3. GitHub Actions ([`release.yml`](.github/workflows/release.yml)) builds the exe from that commit with
   `exe_derle.py` and prints the bundled package versions (`pip freeze`) in the log.
4. After the SignPath Foundation application is accepted, the unsigned artifact is submitted to SignPath (the
   signing step is already in the workflow as a disabled placeholder).
5. An approver reviews the signing request and approves it; the signed exe is published on the
   [Releases](https://github.com/VMG-Emjan/net-uzakbaglan/releases) page together with `THIRD_PARTY_NOTICES.md` and
   `LICENSE`.

## Privacy policy

The program makes no internet connections and has no telemetry, update check or account. While it is open it
answers LAN discovery requests for its own ID on its own (see the first item below); everything else happens only
when a user connects or accepts a session. Network traffic stays on the local network, happens only while the program is open, and uses
only this computer's private LAN addresses (10/8, 172.16/12, 192.168/16, plus any ranges the operator adds as
`lan_networks` in `config.json`) and 127.0.0.1; requests from any other address are refused. In particular:

- **Being findable (while the program is open):** it listens on UDP port 47888 and answers a LAN broadcast that asks
  for **this computer's exact 9-digit ID** with that ID and a TCP port number. Running the program is what makes the
  computer findable; closing it stops this.
- **Connection server (while the program is open):** a WebSocket server on a random TCP port. Nothing is sent until a
  peer connects; the password is never sent (it is proven in a challenge-response handshake). A connection request
  that does not finish the handshake within 10 seconds, or is not approved within 60 seconds, is refused.
- **Connecting (when you click Bağlan):** a UDP broadcast to 255.255.255.255, the local subnet broadcast addresses and
  127.0.0.1 on port 47888 containing the 9-digit ID you typed, then a connection to the computer that answers.
- **Session (only after the correct password and an explicit "Yes" from the person at the shared computer):** screen
  video, mouse pointer shape and position, mouse/keyboard input, clipboard text (both ways), files the users choose
  to send, and the connecting computer's name and ID (shown in the approval dialog). Everything in the session is
  encrypted with AES-256-GCM; only the handshake (random nonces, temporary X25519 public keys, a protocol version and
  a password proof) is sent in the clear.
- **Files kept on disk:** `config.json` (the computer ID and settings) and `uzakbaglan.log` next to the exe,
  `tani.txt` after `--tani`, and received files in `Downloads\Ofis Uzaktan Bağlantı`.
- **Optional internet mode (source only, off by default, not in the exe):** if a developer turns it on and builds it
  themselves, it would contact [ntfy.sh](https://ntfy.sh) (connection offers and answers encrypted with AES-256-GCM
  under a key derived from the session password with scrypt; the topic name is a hash of the computer ID, which
  does not hide the ID; anyone reading the topic could try to guess the password offline, so this protection is
  **not** strong and internet mode must stay off until it is replaced by a password-authenticated key exchange;
  [ntfy privacy policy](https://ntfy.sh/docs/privacy/)) and the Google STUN servers `stun.l.google.com` /
  `stun1.l.google.com` (to learn the public IP address;
  [Google privacy policy](https://policies.google.com/privacy)), and then send the session peer-to-peer over WebRTC
  (DTLS, plus the same session encryption).

---

**Türkçe özet.** Ücretsiz kod imzalama SignPath.io'dan, sertifika SignPath Foundation'dan (başvuru sürüyor; o zamana
kadar sürümler imzasız). Yalnız bu depodaki etiketli (`v<sürüm>`) commit'ten GitHub Actions'ın (`release.yml`)
derlediği `OfisUzaktanBaglanti.exe` imzalanır; geliştiricinin kendi bilgisayarında derlenen hiçbir şey imzalanmaz.
Her imza isteğini onaylayıcı (Emircan) onaylar. Program internete bağlanmaz, telemetri ve güncelleme denetimi yoktur;
yalnız ofis ağındaki özel adreslerinde dinler: kendi ID'si sorulunca ID'yi ve port numarasını söyler, "Bağlan"a
basınca yazılan ID'yi ağa yayınlar. Ekran görüntüsü, fare/klavye, pano metni ve seçilen dosyalar yalnız doğru şifre
ve ekranın başındaki kişinin onayından sonra, AES-256-GCM ile şifreli olarak karşı bilgisayara gider.
