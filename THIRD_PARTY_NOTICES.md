# Third-party components in the Windows executable

The source code of this repository is MIT-licensed (see [LICENSE](LICENSE)). The single-file Windows
executable built by `.github/workflows/release.yml` also bundles the following third-party packages.
Each keeps its own license; the executable as a whole must be distributed under terms compatible with all of them.

| Component | License | Source |
|---|---|---|
| websockets | BSD-3-Clause | https://github.com/python-websockets/websockets |
| mss | MIT | https://github.com/BoboTiG/python-mss |
| Pillow | MIT-CMU (HPND) | https://github.com/python-pillow/Pillow |
| pynput | LGPL-3.0 | https://github.com/moses-palmer/pynput |
| NumPy | BSD-3-Clause (and bundled licenses) | https://github.com/numpy/numpy |
| dxcam | MIT | https://github.com/ra1nty/DXcam |
| comtypes | MIT | https://github.com/enthought/comtypes |
| PyAV | BSD-3-Clause | https://github.com/PyAV-Org/PyAV |
| FFmpeg libraries shipped in the PyAV wheel, including libx264 and libx265 | GPL-2.0-or-later | https://ffmpeg.org/download.html, https://code.videolan.org/videolan/x264, https://bitbucket.org/multicoreware/x265_git |
| cryptography (session encryption: AES-256-GCM, X25519, HKDF), including the OpenSSL library linked into its wheel | Apache-2.0 OR BSD-3-Clause (OpenSSL: Apache-2.0) | https://github.com/pyca/cryptography, https://github.com/openssl/openssl |
| cffi (dependency of cryptography) | MIT | https://github.com/python-cffi/cffi |
| Python runtime (via PyInstaller) | PSF-2.0 | https://www.python.org/downloads/source/ |
| PyInstaller bootloader | GPL-2.0 with bootloader exception | https://github.com/pyinstaller/pyinstaller |

Because GPL-licensed FFmpeg components (x264, x265: GPL-2.0-or-later) are combined with Apache-2.0 code
(OpenSSL inside `cryptography`), which is compatible with GPLv3 but not with GPLv2, the combined executable is
distributed under GPL-3.0-or-later terms. The complete corresponding source for this project is this repository at the
release tag; the sources of the bundled components are at the links above, at the versions pinned by the
build (`pip freeze` of the release build is printed in the workflow log).
