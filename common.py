"""Ortak yardımcılar: şifre, kalıcı ID, tuş eşleme, ayarlar (el sıkışma ve şifreleme: secure.py)."""
from __future__ import annotations

import json
import logging
import queue
import secrets
import string
import sys
from pathlib import Path
from typing import Callable

# .exe olarak çalışırken ayar dosyası exe'nin yanında durur (geçici klasörde değil)
_APP_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
CONFIG_PATH = _APP_DIR / "config.json"

APP_NAME = "Ofis Uzaktan Bağlantı"
# Şimdilik yalnızca ofis içi (yerel ağ) kullanım: internet kanalı (ntfy.sh + STUN + WebRTC,
# p2p.py) kodda duruyor ama kapalı; program hiçbir dış servise bağlanmaz.
# UYARI: p2p.py'deki tanışma şifrelemesi bir PAKE kullanana kadar bu açılmamalı (bkz. p2p.py, DURUM.md).
INTERNET_ENABLED = False
# Karışmayan 32 karakter (l, o, 0, 1 yok); 8 karakter = 40 bit, "abcd-2345" diye gösterilir
PASSWORD_ALPHABET = string.ascii_lowercase.replace("l", "").replace("o", "") + "23456789"
PASSWORD_LENGTH = 8
PASSWORD_GROUP = 4
# Onay sorusu bu süre içinde cevaplanmazsa bağlantı reddedilir (paylaşan taraf meşgul kalmasın)
CONSENT_TIMEOUT_S = 60

log = logging.getLogger("uzakbaglan")


class LinkError(Exception):
    """Bağlantı kurulamadığında kullanıcıya gösterilecek hata."""


def machine_id(config: dict) -> str:
    """Bu bilgisayarın kalıcı 9 haneli ID'si (ilk açılışta üretilip saklanır)."""
    current = str(config.get("machine_id", ""))
    if len(current) == 9 and current.isdigit():
        return current
    new_id = str(100_000_000 + secrets.randbelow(900_000_000))
    save_config({**config, "machine_id": new_id})
    return new_id


# ---------------------------------------------------------------- şifre / auth
def new_password() -> str:
    return "".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(PASSWORD_LENGTH))


def format_password(raw: str) -> str:
    """Gösterim: "abcd2345" → "abcd-2345". Girişte tire / boşluk / büyük harf önemsizdir (secure.normalize_password)."""
    return "-".join(raw[i : i + PASSWORD_GROUP] for i in range(0, len(raw), PASSWORD_GROUP))


def format_id(raw: str) -> str:
    digits = "".join(ch for ch in raw if ch.isdigit())
    return " ".join(digits[i : i + 3] for i in range(0, len(digits), 3))


# ---------------------------------------------------------------- ayarlar
def load_config() -> dict:
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("Ayar dosyası okunamadı: %s", exc)
        return {}


def save_config(config: dict) -> None:
    try:
        CONFIG_PATH.write_text(json.dumps(config, indent=2), encoding="utf-8")
    except OSError as exc:
        log.warning("Ayar dosyası yazılamadı: %s", exc)


def enable_dpi_awareness() -> None:
    """Windows'ta ölçekli ekranlarda koordinatların doğru olması için."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        log.debug("DPI farkındalığı ayarlanamadı")


# ---------------------------------------------------------------- thread → UI
class UiDispatcher:
    """Arka plan thread'lerinden Tk ana thread'ine güvenli çağrı."""

    POLL_MS = 8  # 30-60 fps çizim için: 40 ms çizimi ~20 fps ile sınırlıyordu

    def __init__(self, root) -> None:  # root: tkinter.Tk
        self._root = root
        self._queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._poll()

    def call(self, fn: Callable[[], None]) -> None:
        self._queue.put(fn)

    def _poll(self) -> None:
        while True:
            try:
                fn = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:  # UI geri çağrısı hatası uygulamayı düşürmesin
                log.exception("UI çağrısı başarısız")
        self._root.after(self.POLL_MS, self._poll)


# ---------------------------------------------------------------- tuş eşleme
# Tk keysym -> pynput Key adı
SPECIAL_KEYS: dict[str, str] = {
    "Return": "enter", "KP_Enter": "enter", "BackSpace": "backspace", "Tab": "tab",
    "Escape": "esc", "Delete": "delete", "Insert": "insert", "Home": "home",
    "End": "end", "Prior": "page_up", "Next": "page_down", "Left": "left",
    "Right": "right", "Up": "up", "Down": "down", "space": "space",
    "Shift_L": "shift", "Shift_R": "shift_r", "Control_L": "ctrl_l",
    "Control_R": "ctrl_r", "Alt_L": "alt_l", "Alt_R": "alt_gr", "Super_L": "cmd",
    "Super_R": "cmd_r", "Win_L": "cmd", "Win_R": "cmd_r", "Caps_Lock": "caps_lock",
    "Num_Lock": "num_lock", "Print": "print_screen", "App": "menu", "Menu": "menu",
    **{f"F{i}": f"f{i}" for i in range(1, 13)},
}
ALLOWED_SPECIAL = frozenset(SPECIAL_KEYS.values())


def key_token(keysym: str, char: str) -> dict | None:
    """Viewer tarafında Tk olayını ağ üzerinden gönderilecek tuşa çevirir."""
    if keysym in SPECIAL_KEYS:
        return {"k": SPECIAL_KEYS[keysym]}
    if char and len(char) == 1 and char.isprintable():
        return {"c": char}
    if len(keysym) == 1:  # Ctrl+C gibi durumlarda char kontrol karakteridir
        return {"c": keysym.lower()}
    return None


def is_valid_token(token: object) -> bool:
    if not isinstance(token, dict):
        return False
    if "k" in token:
        return token["k"] in ALLOWED_SPECIAL
    char = token.get("c")
    return isinstance(char, str) and len(char) == 1 and char.isprintable()
