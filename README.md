# UzakBağlan

Alpemix / AnyDesk benzeri, ID + şifreyle çalışan, tek exe'lik uzak masaüstü programı (Python).

- Programı açan her bilgisayar kalıcı 9 haneli bir ID ve her açılışta yeni bir şifre alır; karşı tarafın ID'si ve şifresiyle bağlanılır.
- **Ofis içi:** sunucu ve internet gerekmez; ID yerel ağda UDP yayınıyla bulunur, bağlantı doğrudan kurulur.
- **İnternet:** kendi sunucunuz gerekmez; Google STUN ile dış adres öğrenilir, ntfy.sh üzerinden şifreli tanışılır, görüntü WebRTC ile doğrudan iki bilgisayar arasında akar.
- Şifre ağda gönderilmez (HMAC ile kanıtlanır); şifre doğru olsa bile ekranı paylaşan kişi **onay vermeden** görüntü gitmez, fare/klavye çalışmaz; oturum boyunca kırmızı uyarı şeridi görünür.

## Çalıştırma
```
pip install -r requirements.txt
python app.py              # uygulama
python -m pytest -q tests  # testler (internet testi ntfy.sh'a erişemezse atlanır)
python exe_derle.py        # tek exe: dist\UzakBaglan.exe
```

Ayrıntılı kullanım ve mimari: [BENIOKU.md](BENIOKU.md). Kaldığımız yer ve sıradaki işler: [DURUM.md](DURUM.md).
