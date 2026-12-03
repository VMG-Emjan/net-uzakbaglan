# UzakBağlan — Ayrıntılı kullanım ve mimari

## Kullanım

1. Her iki bilgisayarda `UzakBaglan.exe`'yi açın (62 MB'lık paket açıldığı için açılış ~8 sn sürer; ilk seferde antivirüs taraması bunu uzatabilir).
2. Solda **Bu bilgisayar**: ID ve şifre. Bunları yalnızca güvendiğiniz kişiye verin. **↻ Yenile** şifreyi değiştirir.
3. Sağda **Uzak bilgisayara bağlan**: karşı tarafın ID'si ve şifresi → **Bağlan**.
4. Paylaşan tarafta onay penceresi çıkar. **Evet** denirse oturum başlar; pencerenin üstündeki kırmızı şeritten istenildiği an kesilir.
5. Alttaki **Yalnızca ofis içi (internet kullanma)** işaretlenirse program hiçbir dış servise bağlanmaz.

Bağlanırken önce ofis ağında aranır (~1 sn); bulunamazsa internet üzerinden denenir (~3 sn). Sanal ağ kartları (Hyper-V, WSL, Bluetooth vb.) adres toplamadan ayıklanır; bu, bağlantıyı ~10 sn hızlandırır.

Aynı bilgisayarda deneme: exe'yi **iki ayrı klasöre** kopyalayıp ikisini de açın (ID, exe'nin yanındaki `config.json`'da saklanır; aynı klasör = aynı ID).

## Mimari

```
                 Ofis içi                                     İnternet
 ┌──────────┐  UDP 47888 "şu ID kimde?"  ┌──────────┐    ┌──────────┐   ntfy.sh (şifreli SDP)   ┌──────────┐
 │ Bağlanan │ ─────────────────────────► │ Paylaşan │    │ Bağlanan │ ◄───────────────────────► │ Paylaşan │
 │          │ ◄── ws://ip:port (doğrudan)│ (gömülü  │    │          │   STUN: stun.l.google.com │          │
 └──────────┘                            │  aracı)  │    └──────────┘ ══ WebRTC veri kanalı ══ └──────────┘
                                         └──────────┘                    (doğrudan, DTLS)
```

| Dosya | Görev |
|---|---|
| `app.py` | Tkinter ana pencere, onay penceresi, uyarı şeridi |
| `channels.py` | Paylaşan tarafta iki kanalı birden açar; bağlanan tarafta "önce ofis, sonra internet" |
| `host.py` | Paylaşan oturum: HMAC doğrulama, onay, ekran akışı (mss + JPEG), girdi uygulama (pynput) |
| `viewer.py` | Bağlanan oturum ve uzak ekran penceresi |
| `lan.py` | Gömülü aracı sunucu + UDP keşif |
| `p2p.py` | WebRTC (aiortc) + ntfy.sh tanışma; websockets ile aynı arayüzü sunar |
| `relay_server.py` | ID eşleştiren aracı (ofis içinde gömülü çalışır; istenirse ayrı sunucu olarak da) |
| `common.py` | Şifre/HMAC, kalıcı ID, ayarlar, tuş eşleme, thread → UI köprüsü |

Bütün kanallar aynı mesaj protokolünü taşır (`register`, `peer_joined`, `challenge`, `auth`, `auth_ok`, `input`, `ack`, JPEG kareleri), bu yüzden oturum mantığı kanaldan bağımsızdır.

## Güvenlik

- **Şifre:** ağda gönderilmez. Paylaşan rastgele *nonce* yollar, bağlanan `HMAC-SHA256(şifre, nonce)` döner.
- **Onay:** şifre doğru olsa bile kullanıcı onaylamadan görüntü/girdi yok. Aynı anda tek oturum.
- **Deneme sınırı:** 5 hatalı denemede şifre otomatik yenilenir.
- **Girdi doğrulama:** bilinmeyen tuş/düğme reddedilir, koordinatlar kırpılır; oturum bitince basılı tuşlar bırakılır.
- **ntfy.sh:** yalnızca birkaç saniyelik tanışma mesajları geçer, ID'den türetilen anahtarla AES-GCM ile şifrelidir. Görüntü, girdi ve şifre oradan geçmez; WebRTC kanalı ayrıca DTLS ile şifrelidir. ID'yi bilen biri tanışma mesajlarını açabilir (yalnızca IP adresleri görür), bağlanmak için yine şifre ve onay gerekir.
- **Ofis içi** kanal şifrelenmemiş `ws://` kullanır (görüntü yerel ağda açık gider).

## Bilinen sınırlar

- Doğrudan bağlantı her ağda tutmaz (kabaca 10 denemede 1–2; simetrik NAT, CGNAT, bazı kurumsal güvenlik duvarları). Aracı (TURN) sunucu yok.
- Ofis içi keşif yalnızca aynı alt ağda çalışır (VLAN'lar arası yayın geçmez).
- Yalnızca birincil ekran; görüntü JPEG kareleriyle gider (~5–15 FPS).
- Dosya aktarımı, pano paylaşımı, sohbet, Ctrl+Alt+Del yok; UAC / yönetici pencerelerine girdi gönderilemez.
- Exe imzasız: SmartScreen "Bilinmeyen yayımcı" uyarısı verebilir.
