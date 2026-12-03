# Durum — kaldığımız yer ve sıradaki işler

_Son güncelleme: 2026-12-03_

## Biten

- [x] Aracı sunucu, ID + şifre, HMAC doğrulama, kullanıcı onayı, kırmızı uyarı şeridi
- [x] Ekran akışı (mss + JPEG, ack ile hız ayarı), fare / tekerlek / klavye (Türkçe karakterler, Ctrl kısayolları)
- [x] Kalıcı makine ID'si (`config.json`)
- [x] **Ofis içi kanal:** gömülü aracı + UDP 47888 keşif, sunucusuz ve internetsiz
- [x] **İnternet kanalı:** aiortc (WebRTC) + Google STUN + ntfy.sh şifreli tanışma, 60 KB parçalı veri kanalı
- [x] Bağlanırken önce ofis, sonra internet; "Yalnızca ofis içi" seçeneği
- [x] Hata düzeltmesi: ntfy akışını kapatmak 45 sn'ye kadar asyncio döngüsünü kilitliyordu (bağlantı 50 sn → 14 sn)
- [x] Pencereli exe'de `stdout/stderr = None` çökmesine karşı koruma (`app.py` başı)
- [x] `exe_derle.py` → tek exe `dist\UzakBaglan.exe` (62,5 MB, açılış ~8 sn)
- [x] **Exe doğrulandı:** çalışan exe'ye iki kanaldan yanlış şifreyle bağlanıldı, ikisi de "Şifre yanlış" döndü (keşif + ntfy + WebRTC + HMAC zinciri exe içinde çalışıyor)
- [x] **Bağlantı hızlandı:** sanal / link-local kartlar (Hyper-V, WSL, Wi-Fi Direct, Bluetooth, 169.254.x) ICE adres toplamasından ayıklanıyor; internete çıkılan asıl adres hep korunuyor, hiç adres kalmazsa tam listeye dönülüyor. Adres toplama 5,0 sn → 0,2 sn; exe'de internet bağlantısı 12,1 sn → 2,6 sn
- [x] Testler: 15/15 geçiyor (~6 sn; gerçek ntfy.sh + STUN ile internet testi dahil)

## Kaldığımız yer

Tek bilgisayarda yapılabilecek doğrulamalar bitti. **Sıradaki adım: iki gerçek bilgisayar arasında elle deneme.**

- **Ofis içi:** aynı ağdaki iki bilgisayarda exe'yi açıp ID + şifreyle bağlan. Görüntü, fare, klavye (Türkçe karakter, Ctrl+C/V) ve "Bağlantıyı kes" düğmesini dene.
- **İnternet:** farklı ağlardaki iki bilgisayar (ör. ofis ↔ ev ya da telefonun mobil erişim noktası). Bağlanamazsa hata metnini ve iki taraftaki `uzakbaglan.log` dosyasını not et.
- İlk açılışta Windows Güvenlik Duvarı izin isteyebilir: "Özel ağlar" için izin ver (ofis içi keşif bunu gerektirir).

## Sıradaki işler

1. **İki gerçek bilgisayarla deneme** (yukarıda).
2. **Exe boyutu ve açılış süresi (~8 sn):** `av` (PyAV, ~35 MB) aiortc'nin zorunlu bağımlılığı. Ya PyInstaller `--onedir` + kurulum paketi (hızlı açılış), ya gereksiz codec'leri dışarıda bırakma denemesi.
3. **Doğrudan bağlantı tutmayan ağlar:** isteğe bağlı TURN sunucusu (ör. coturn) ya da kendi aracı sunucumuza geri düşme (`relay_server.py` hazır).
4. **Görüntü akıcılığı:** JPEG kareleri yerine WebRTC video izi (H.264/VP8); internet kanalında doğal.
5. **Ofis içi kanalı şifrele:** `ws://` yerine kendinden imzalı `wss://` ya da HMAC'ten türetilen anahtarla kare şifreleme.
6. Özellikler: pano paylaşımı, dosya aktarımı, çoklu monitör seçimi, sohbet.
7. Dağıtım: kod imzalama sertifikası (SmartScreen / antivirüs uyarıları), sürüm numarası ve güncelleme denetimi.
