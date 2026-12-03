# Durum — kaldığımız yer ve sıradaki işler

_Son güncelleme: 2026-12-03_

## Biten

- [x] Aracı sunucu, ID + şifre, HMAC doğrulama, kullanıcı onayı, kırmızı uyarı şeridi
- [x] Ekran akışı (mss + JPEG, ack ile hız ayarı), fare / tekerlek / klavye (Türkçe karakterler, Ctrl kısayolları)
- [x] Kalıcı makine ID'si (`config.json`)
- [x] **Ofis içi kanal:** gömülü aracı + UDP 47888 keşif, sunucusuz ve internetsiz
- [x] **İnternet kanalı:** aiortc (WebRTC) + Google STUN + ntfy.sh şifreli tanışma, 60 KB parçalı veri kanalı
- [x] Bağlanırken önce ofis, sonra internet; "Yalnızca ofis içi" seçeneği
- [x] Testler: 12/12 geçiyor (gerçek ntfy.sh + STUN ile internet testi dahil, ~13 sn)
- [x] Hata düzeltmesi: ntfy akışını kapatmak 45 sn'ye kadar asyncio döngüsünü kilitliyordu (bağlantı 50 sn → 14 sn)
- [x] Pencereli exe'de `stdout/stderr = None` çökmesine karşı koruma (`app.py` başı)
- [x] `exe_derle.py` → tek exe `dist\UzakBaglan.exe` (62,5 MB)

## Kaldığımız yer

**Derlenmiş exe'nin uçtan uca denemesi yarım kaldı.**

- Python'dan çalıştırınca iki kanal da testlerle doğrulandı.
- Exe derleniyor ve açılıyor, ama ilk açılışı 15 sn'den uzun sürüyor (62 MB paket açılıyor + antivirüs taraması). İlk denemede bu yüzden "çöktü" sanıldı; aslında geç açılmıştı.
- Henüz yapılmadı: exe açıkken Python'dan yanlış şifreyle iki kanal üzerinden bağlanıp "Şifre yanlış" cevabının gelmesi. Bu, exe içinde keşif + ntfy + WebRTC zincirinin çalıştığını kanıtlar. Deneme betiği mantığı: `tests/test_channels.py` içindeki `run_viewer(id, "yanlis1", office_only)`.
- Ardından iki gerçek bilgisayar arasında (ofis içi ve farklı ağlardan) elle deneme.

## Sıradaki işler

1. **Exe doğrulaması** (yukarıdaki yarım iş): açılışı ≥30 sn bekle, iki kanalı yokla, sonra iki gerçek bilgisayarla dene.
2. **Exe boyutu ve açılış süresi:** `av` (PyAV, ~35 MB) aiortc'nin zorunlu bağımlılığı. Ya PyInstaller `--onedir` + kurulum paketi (hızlı açılış), ya gereksiz codec'leri dışarıda bırakma denemesi.
3. **Adres toplama süresi (~5 sn / taraf):** Hyper-V / WSL sanal kartları STUN'a ulaşamayıp zaman aşımına düşüyor. Sanal arayüzleri ICE'tan hariç tutmak bağlantıyı ~5 sn'ye indirebilir.
4. **Doğrudan bağlantı tutmayan ağlar:** isteğe bağlı TURN sunucusu (ör. coturn) ya da kendi aracı sunucumuza geri düşme (`relay_server.py` hazır).
5. **Görüntü akıcılığı:** JPEG kareleri yerine WebRTC video izi (H.264/VP8) — internet kanalında doğal.
6. **Ofis içi kanalı şifrele:** `ws://` yerine kendinden imzalı `wss://` ya da HMAC'ten türetilen anahtarla kare şifreleme.
7. Özellikler: pano paylaşımı, dosya aktarımı, çoklu monitör seçimi, sohbet.
8. Dağıtım: kod imzalama sertifikası (SmartScreen / antivirüs uyarıları), sürüm numarası ve güncelleme denetimi.
