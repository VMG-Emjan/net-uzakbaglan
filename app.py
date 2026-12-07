"""Ofis Uzaktan Bağlantı — ana pencere.

Sol: bu bilgisayarın ID'si ve şifresi (paylaşmak için).
Sağ: karşı tarafın ID'si ve şifresiyle bağlan.
"""
from __future__ import annotations

import logging
import os
import socket
import sys

# Pencereli (--noconsole) exe'de stdout/stderr yoktur (None); yazmaya çalışan
# kütüphaneler içe aktarılırken çöker. Diğer import'lardan ÖNCE boş çıktıya bağla.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115

import tkinter as tk  # noqa: E402
from tkinter import messagebox  # noqa: E402

from banner import ConsentDialog, SessionBanner, bring_to_front, peer_label  # noqa: E402
from channels import INTERNET, LAN, HostChannels, viewer_link_factory  # noqa: E402
from common import (  # noqa: E402
    APP_NAME,
    INTERNET_ENABLED,
    UiDispatcher,
    enable_dpi_awareness,
    format_id,
    format_password,
    load_config,
    machine_id,
    save_config,
)
from host import HostCallbacks  # noqa: E402
from extras import default_extras  # noqa: E402
from transfer import default_download_dir  # noqa: E402
from dragdrop import DropTarget  # noqa: E402
from viewer import CANCEL_REFRESH_MS, ViewerCallbacks, ViewerClient, ViewerWindow, drop_summary, open_folder  # noqa: E402
from video import unpack_frame  # noqa: E402

BG = "#f4f6f9"
ACCENT = "#1f6feb"
PANEL = "#ffffff"
MUTED = "#5b6573"


class App:
    def __init__(self) -> None:
        enable_dpi_awareness()
        self.root = tk.Tk()
        self.root.title(APP_NAME)
        self.root.geometry("760x420")
        self.root.configure(bg=BG)
        self.root.protocol("WM_DELETE_WINDOW", self._quit)
        self.ui = UiDispatcher(self.root)
        self.machine_id = machine_id(load_config())
        self.config = load_config()
        self.host: HostChannels | None = None
        self.viewer_window: ViewerWindow | None = None
        self._peer: dict = {}  # bağlanmak isteyen bilgisayarın beyanı (ad / ID)
        # pencere küçültülse de görünen, her zaman üstteki uyarı şeridi (oturum boyunca)
        self.session_banner = SessionBanner(self.root, on_end=self._end_host_session)
        self._build()
        self._start_host()
        # oturum sırasında ana pencereye bırakılan dosyalar izleyiciye gider
        self._drop = DropTarget(self.root, self._host_drop)
        self._refresh_host_cancel()

    # ---------------------------------------------------------------- arayüz
    def _panel(self, parent, title: str) -> tk.Frame:
        frame = tk.Frame(parent, bg=PANEL, padx=18, pady=14, highlightbackground="#dde2e8", highlightthickness=1)
        tk.Label(frame, text=title, bg=PANEL, fg=ACCENT, font=("Segoe UI", 12, "bold")).pack(anchor="w")
        return frame

    def _build(self) -> None:
        self.banner = tk.Frame(self.root, bg="#c62828")
        tk.Label(self.banner, text="⚠ Ekranınız şu an uzaktan görüntüleniyor ve kontrol ediliyor",
                 bg="#c62828", fg="white", font=("Segoe UI", 10, "bold")).pack(side="left", padx=10, pady=6)
        tk.Button(self.banner, text="Bağlantıyı kes", command=self._end_host_session).pack(side="right", padx=8)
        tk.Button(self.banner, text="Alınan dosyalar",
                  command=lambda: open_folder(default_download_dir())).pack(side="right", padx=2)
        tk.Button(self.banner, text="📁 Dosya gönder", command=self._host_send_files).pack(side="right", padx=2)
        self.host_cancel_btn = tk.Button(self.banner, text="✕ İptal", state="disabled",
                                         command=lambda: self.host and self.host.cancel_transfers())
        self.host_cancel_btn.pack(side="right", padx=2)

        body = tk.Frame(self.root, bg=BG, padx=14, pady=12)
        body.pack(fill="both", expand=True)
        body.columnconfigure((0, 1), weight=1, uniform="col")

        left = self._panel(body, "Bu bilgisayar")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 7))
        tk.Label(left, text="ID", bg=PANEL, fg=MUTED).pack(anchor="w", pady=(10, 0))
        self.id_var = tk.StringVar(value=format_id(self.machine_id))
        tk.Entry(left, textvariable=self.id_var, font=("Segoe UI", 22, "bold"), relief="flat",
                 state="readonly", readonlybackground=PANEL, width=14).pack(anchor="w")
        tk.Label(left, text="Şifre", bg=PANEL, fg=MUTED).pack(anchor="w", pady=(8, 0))
        row = tk.Frame(left, bg=PANEL)
        row.pack(anchor="w", fill="x")
        self.pw_var = tk.StringVar()
        tk.Entry(row, textvariable=self.pw_var, font=("Consolas", 18), relief="flat",
                 state="readonly", readonlybackground=PANEL, width=10).pack(side="left")
        tk.Button(row, text="↻ Yenile", command=self._regen_password).pack(side="left", padx=6)
        tk.Label(left, text="Bu bilgileri yalnızca güvendiğiniz kişiye verin.\nHer bağlantıda onayınız istenir.",
                 bg=PANEL, fg=MUTED, justify="left", font=("Segoe UI", 9)).pack(anchor="w", pady=(10, 0))

        right = self._panel(body, "Uzak bilgisayara bağlan")
        right.grid(row=0, column=1, sticky="nsew", padx=(7, 0))
        tk.Label(right, text="Karşı tarafın ID'si", bg=PANEL, fg=MUTED).pack(anchor="w", pady=(10, 0))
        self.partner_var = tk.StringVar()
        tk.Entry(right, textvariable=self.partner_var, font=("Segoe UI", 16)).pack(anchor="w", fill="x")
        tk.Label(right, text="Şifre", bg=PANEL, fg=MUTED).pack(anchor="w", pady=(8, 0))
        self.partner_pw_var = tk.StringVar()
        pw_entry = tk.Entry(right, textvariable=self.partner_pw_var, font=("Segoe UI", 16), show="•")
        pw_entry.pack(anchor="w", fill="x")
        pw_entry.bind("<Return>", lambda _e: self._connect())
        self.connect_btn = tk.Button(right, text="Bağlan", bg=ACCENT, fg="white", font=("Segoe UI", 11, "bold"),
                                     relief="flat", padx=20, pady=6, command=self._connect)
        self.connect_btn.pack(anchor="e", pady=(14, 0))

        bottom = tk.Frame(self.root, bg=BG, padx=14)
        bottom.pack(fill="x", pady=(0, 10))
        self.office_only_var = tk.BooleanVar(
            value=not INTERNET_ENABLED or bool(self.config.get("office_only", False)))
        if INTERNET_ENABLED:
            tk.Checkbutton(bottom, text="Yalnızca ofis içi (internet kullanma)", variable=self.office_only_var,
                           bg=BG, command=self._toggle_office_only).pack(side="left")
        else:
            tk.Label(bottom, text="Yalnızca ofis ağı · internete bağlanmaz", bg=BG, fg=MUTED).pack(side="left")
        self.channels_var = tk.StringVar()
        tk.Label(bottom, textvariable=self.channels_var, bg=BG, fg=MUTED).pack(side="right")
        self.status_var = tk.StringVar(value="Başlatılıyor…")
        tk.Label(self.root, textvariable=self.status_var, bg="#e8ecf1", fg="#333", anchor="w",
                 padx=10).pack(fill="x", side="bottom")

    def _set_status(self, text: str) -> None:
        self.ui.call(lambda: self.status_var.set(text))

    # ---------------------------------------------------------------- paylaşan taraf
    def _start_host(self) -> None:
        callbacks = HostCallbacks(
            on_status=self._set_status,
            on_registered=lambda _i: None,
            on_password=lambda p: self.ui.call(lambda: self.pw_var.set(format_password(p))),
            on_session=lambda active: self.ui.call(lambda: self._show_banner(active)),
            ask_consent=lambda reply: self.ui.call(lambda: self._ask_consent(reply)),
            on_peer=lambda info: self.ui.call(lambda: setattr(self, "_peer", info)),
        )
        self.host = HostChannels(self.machine_id, callbacks,
                                 on_channels=lambda ready: self.ui.call(lambda: self._show_channels(ready)),
                                 extras_factory=default_extras)
        self.host.start(self.office_only_var.get())

    def _show_channels(self, ready: dict[str, bool]) -> None:
        parts = []
        for name in ((LAN, INTERNET) if INTERNET_ENABLED else (LAN,)):
            if name in ready:
                parts.append(f"{name}: {'● hazır' if ready[name] else '○ bağlanıyor…'}")
            else:
                parts.append(f"{name}: kapalı")
        self.channels_var.set("   ".join(parts))
        if any(ready.values()):
            self.status_var.set("Hazır. ID ve şifreyi bağlanacak kişiye verin.")

    def _ask_consent(self, reply) -> None:
        """Onay sorusu; CONSENT_TIMEOUT_S içinde cevap yoksa kendiliğinden reddeder (ana thread'i bekletmez)."""
        self.root.deiconify()
        self.root.lift()
        ConsentDialog(
            self.root,
            "Biri doğru şifreyle bu bilgisayara bağlanmak istiyor.\n"
            f"Bağlanan bilgisayar (kendi bildirdiği): {peer_label(self._peer)}\n\n"
            "İzin verirseniz ekranınızı görebilir, fare ve klavyenizi kullanabilir.\n\nİzin veriyor musunuz?",
            reply)

    def _show_banner(self, active: bool) -> None:
        if active:
            self.banner.pack(fill="x", side="top", before=self.root.winfo_children()[1])
            self.session_banner.show("⚠ Ekranınız uzaktan görüntüleniyor ve kontrol ediliyor — "
                                     f"{peer_label(self._peer)}")
            bring_to_front(self.root)
        else:
            self.banner.pack_forget()
            self.session_banner.hide()

    def _end_host_session(self) -> None:
        if self.host:
            self.host.end_current_session()

    def _host_drop(self, files: list, folders: list) -> None:
        """Ana pencereye bırakılan dosyalar: bağlı oturum varsa izleyiciye gönder."""
        if not files and not folders:
            return
        if not files or self.host is None or not self.host.send_files(files):
            self.status_var.set("Dosya göndermek için önce bir oturum bağlı olmalı." if files
                                else drop_summary(files, folders))
            return
        self.status_var.set(drop_summary(files, folders))

    def _refresh_host_cancel(self) -> None:
        """İptal düğmesi yalnızca bir aktarım sürerken etkin (yarım saniyede bir bakılır)."""
        active = self.host is not None and self.host.transfer_active
        self.host_cancel_btn.configure(state="normal" if active else "disabled")
        self.root.after(CANCEL_REFRESH_MS, self._refresh_host_cancel)

    def _host_send_files(self) -> None:
        """Paylaşan taraftan, bağlı izleyiciye dosya gönder."""
        from tkinter import filedialog

        paths = filedialog.askopenfilenames(parent=self.root, title="Karşıya gönderilecek dosyalar")
        if not paths:
            return
        if self.host is None or not self.host.send_files(list(paths)):
            messagebox.showinfo("Dosya gönder", "Şu an bağlı bir oturum yok.", parent=self.root)
            return
        self.status_var.set(f"{len(paths)} dosya sıraya alındı…")

    def _regen_password(self) -> None:
        if self.host:
            self.host.regenerate_password()

    def _toggle_office_only(self) -> None:
        office_only = self.office_only_var.get()
        save_config({**load_config(), "office_only": office_only})
        if self.host:
            self.host.set_office_only(office_only)

    # ---------------------------------------------------------------- bağlanan taraf
    def _connect(self) -> None:
        partner = "".join(ch for ch in self.partner_var.get() if ch.isdigit())
        password = self.partner_pw_var.get().strip()
        if len(partner) != 9 or not password:
            messagebox.showwarning("Bağlan", "9 haneli ID ve şifreyi girin.")
            return
        if partner == self.machine_id:
            messagebox.showwarning("Bağlan", "Bu, bu bilgisayarın kendi ID'si.")
            return
        if self.viewer_window is not None:
            messagebox.showinfo("Bağlan", "Zaten bir uzak oturum açık.")
            return
        self.connect_btn.configure(state="disabled")
        holder: dict = {}

        def on_ready(_w: int, _h: int) -> None:
            def open_window() -> None:
                holder["window"] = ViewerWindow(self.root, client, self._viewer_closed, self.ui.call)
                self.viewer_window = holder["window"]
            self.ui.call(open_window)

        def on_frame(data: bytes) -> None:
            window = holder.get("window")
            if window is not None:
                window.push_frame(data)  # çözer, onaylar, çizimi sıraya alır
                return
            parsed = unpack_frame(data)  # pencere henüz açılmadı: onayla ve atla
            if parsed is not None:
                client.ack(parsed[0])

        def on_error(message: str) -> None:
            self.ui.call(lambda: messagebox.showerror("Bağlantı", message, parent=self.root))
            self._set_status(message)

        def on_transfer(kind: str, info: dict) -> None:
            window = holder.get("window")
            if window is not None:
                self.ui.call(lambda: window.show_transfer(kind, info))

        def on_cursor(message: dict) -> None:
            # Pencere açılmadan gelenler atlanır: pencere açılınca tam kare ister, paylaşan şekilleri yeniden yollar
            window = holder.get("window")
            if window is not None:
                window.push_cursor(message)

        def on_closed() -> None:
            def finish() -> None:
                window = holder.get("window")
                if window is not None:
                    window.close()
                self.connect_btn.configure(state="normal")
            self.ui.call(finish)

        link = viewer_link_factory(partner, self.office_only_var.get(), self._set_status, password)
        client = ViewerClient(link, format_id(partner), password,
                              ViewerCallbacks(self._set_status, on_ready, on_frame, on_error, on_closed,
                                              on_cursor=on_cursor, on_transfer=on_transfer),
                              extras_factory=default_extras,
                              identity={"name": socket.gethostname(), "id": self.machine_id})
        client.start()

    def _viewer_closed(self) -> None:
        self.viewer_window = None
        self.connect_btn.configure(state="normal")

    # ---------------------------------------------------------------- çıkış
    def _quit(self) -> None:
        self._drop.detach()
        self.session_banner.destroy()
        if self.host:
            self.host.stop()
        if self.viewer_window:
            self.viewer_window.close()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def setup_logging() -> None:
    fmt = "%(asctime)s %(name)s %(levelname)s %(message)s"
    if getattr(sys, "frozen", False):  # pencereli exe'de konsol yok: exe'nin yanına yaz
        from common import CONFIG_PATH

        logging.basicConfig(level=logging.INFO, format=fmt, encoding="utf-8",
                            filename=CONFIG_PATH.with_name("uzakbaglan.log"), filemode="w")
    else:
        logging.basicConfig(level=logging.INFO, format=fmt)
    logging.getLogger("aioice").setLevel(logging.WARNING)


if __name__ == "__main__":
    setup_logging()
    if "--tani" in sys.argv[1:]:
        import diagnose

        diagnose.run()
    else:
        App().run()
