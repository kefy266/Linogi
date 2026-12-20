# Linogi

POP Mouse ve POP Icon Keys ile Windows 11’deki Logi Options+ cihaz ekranları incelenerek hazırlanan bağımsız bir Linux uygulaması. Linogi’nin kendi HID++ motoru bu iki modelde pil, DPI, Fn, Easy-Switch ve tuş atamalarını `/dev/hidraw` üzerinden yönetir. Diğer modeller için kuruluysa Solaar’ın model ve ayar tanımları uyumluluk katmanı olarak kullanılır.

## CachyOS / Arch Linux

```sh
sudo pacman -S --needed libadwaita python-gobject python-cairo python-evdev python-pyudev v4l-utils
sudo install -Dm644 udev/60-linogi.rules /etc/udev/rules.d/60-linogi.rules
sudo udevadm control --reload-rules
python app.py
```

USB alıcısını bir kez çıkarıp yeniden tak. Bluetooth kullanıyorsan cihazı yeniden bağla. Uygulamayı normal kullanıcı olarak aç. Windows VM’ye geçirilmiş bir USB alıcısının önce Linux’a dönmesi gerekir. Diğer modeller için isteğe bağlı uyumluluk: `sudo pacman -S --needed solaar`.

**Bolt eşleştirme:** Linogi’de **Cihaz ekle → Logi Bolt → Eşleştir** yolunu izle. Cihazın eşleştirme düğmesini ışık hızlı yanıp sönene kadar basılı tut, listeden cihazı seç ve istenirse cihaz üzerinde gösterilen doğrulama adımını tamamla. Bolt için Solaar gerekmez; Unifying eşleştirmesi Solaar üzerinden yapılır.

Uygulama menüsüne eklemek için proje dizininden `desktop-file-install --dir="$HOME/.local/share/applications" --set-key=Exec --set-value="/usr/bin/python3 -B \"$PWD/app.py\"" io.github.Linogi.desktop` çalıştır. `assets/io.github.Linogi.svg` dosyasını `~/.local/share/icons/hicolor/scalable/apps/` dizinine kopyala.

Ana sayfadaki cihazlar tek yatay sırada gösterilir. Dar veya kısa pencerede kartlar küçülür; sığmayan kartlara yan oklarla veya yatay kaydırmayla ulaşılır. **Model kataloğu** 285 ürün görseli içerir. Görseller gerektiğinde indirilip yerelde saklanır. Brio 100 gibi USB kameraların görüntü ayarları V4L2 ile yapılır. Bazı manuel ayarlar, karşılık gelen otomatik mod kapatıldıktan sonra görünür.

Cihaz sayfasında pil ve cihazın HID++ üzerinden sunduğu ayarlar gösterilir. Bir ayarı değiştirmek için değerini seçip **Uygula**’ya bas. Uyuyan bir aygıtı uyandırdıktan sonra **Yenile**’yi kullan. DPI, kaydırma, tuş ve düğme eşlemeleri, Fn, aydınlatma ve Easy-Switch kanal durumu modelin bildirdiği özelliklere göre görünür. Kanal değiştirmek için cihazın üzerindeki düğmeyi kullan. KDE Plasma’da ayrıca masaüstüne ait kaydırma yönü, kaydırma hızı ve işaretçi ivmesi ayarlanabilir.

## Kısayollar ve eylemler

1. Cihazı açıp **Kısayollar ve eylemler** bölümündeki tuşu düzenle.
2. Hazır bir eylem veya açılacak uygulama seç. Özel kombinasyon için `Ctrl+Shift+S`, sıralı eylem için `Ctrl+A; wait:250; Ctrl+C` gibi bir değer yaz. Sıralı eylemlerde `mouse:middle` gibi fare eylemleri ve `app:org.kde.dolphin.desktop` gibi uygulama başlatma adımları da kullanılabilir.
3. KDE Plasma’da **Profil** listesinden belirli bir uygulamayı seçerek genel atamayı yalnız o uygulamada geçersiz kılabilirsin.

Profil ve atamalar kullanıcı hesabına kaydedilir. Sistem tepsisinde Linogi simgesi görünür; pencereyi kapattığında Action Ring çalışmaya devam eder. Tepsi simgesinden ayarları yeniden açabilir veya **Tamamen çık** ile Linogi’yi ve kısayolları durdurabilirsin. Solaar’ın kural arayüzü aynı tuşları yönetiyorsa yalnızca bir uygulamadan atama yap.

Linogi’nin pencere açmadan girişte başlaması için proje dizininden:

```sh
desktop-file-install --dir="${XDG_CONFIG_HOME:-$HOME/.config}/autostart" \
  --set-key=Exec --set-value="/usr/bin/python3 -B \"$PWD/app.py\" --background" \
  --set-key=StartupNotify --set-value=false io.github.Linogi.desktop
```

## Halka, galeri ve paylaşım

- Üst çubuktaki **Action Ring** sekiz eylemi şeffaf bir halkada simgelerle gösterir. KDE’de atanmış tuşa başka bir uygulamadayken bastığında halka, imlecin çevresinde ve o uygulamanın önünde açılır. Ortadaki **Ayar menüsü** üzerinden halkayı düzenleyebilir veya desteklenen bir fare ya da klavye tuşuna atayabilirsin.
- **Sesi kapat / aç** simgesinin üstünde tekerleği yukarı kaydırarak sesi artır, aşağı kaydırarak azalt. Kaydırırken halka açık kalır.
- Ortadaki **Atanan uygulamalar** simgesi, konumlara ve cihaz tuşlarına atanmış uygulamaları tek tıkla açar. **Uygulamalar → Hızlı erişim uygulamaları** bölümüne birden fazla uygulama ekleyebilirsin; bunlar halka konumu kullanmaz. Halka düzenleyicisi Linogi’nin ana penceresindedir.
- **Cihaz tuşuna ata → Tuşu algıla** ile cihaz seçmeden klavye, fare, dokunmatik yüzey veya oyun kolundaki bir tuşa basarak atama yapabilirsin. Bu yöntemde tuş kendi işlevini de sürdürür. İlk kullanımda aktif yerel oturuma erişim vermek için `sudo install -Dm644 udev/60-linogi-ring.rules /etc/udev/rules.d/60-linogi-ring.rules`, `sudo udevadm control --reload-rules` ve `sudo udevadm trigger --subsystem-match=input --action=change` komutlarını çalıştır.
- **Eylem galerisi** hazır kısayollar ve makrolar içerir. Logitech Marketplace’e bağlanmaz.
- **Bilgisayarlar arası paylaşım** fare, klavye ve pano için Deskflow’u açar. Deskflow’u karşı bilgisayarda da kurup eşleştir. Erişilebilir ve eşleştirilmiş KDE Connect cihazlarına dosya veya pano gönderebilirsin. Bu, Logitech Flow ağına bağlanmaz.

HID++ uygulaması için [Solaar](https://github.com/pwr-Solaar/Solaar) protokol referansı olarak kullanıldı. Üretici görselleri [OpenLogi varlık kataloğundan](https://assets.openlogi.org/index.json) eşleştirilir ve ayrı olarak indirilir; uygulama kaynak kodunun GPL lisansı ürün fotoğraflarını kapsamaz.

`qemu_control.py`, Windows referans VM’sini açmak ve ekranını denetlemek için kullanılan ayrı araçtır.
