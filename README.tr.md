# Store Panel

App Store ve Google Play sürümlerini bir yapay zekâ asistanına yaptır, anahtarların kendi sunucunda kalsın.

[English](README.md)

<p>
  <img src="docs/status.png" width="32%" alt="Durum sayfası: 2.4.0 sürümü Apple incelemesinde, Google Play kullanıcılarının yüzde 20'sinde">
  <img src="docs/keys.png" width="32%" alt="Anahtarlar sayfası: her mağaza sayfasına düğmesi olan numaralı adımlar">
  <img src="docs/settings.png" width="32%" alt="Ayarlar sayfası: uygulama kimliği ve anahtar formları">
</p>

Aynı anahtar klasörünü kullanan iki parçası var:

- **Panel**, şifreli küçük bir site. Uygulamanın iki mağazada ne durumda olduğunu görür, yorumları okur ve anahtarları girersin. Her anahtarın nereden alınacağı direkt linklerle adım adım yazıyor. Panelden sürüm yayınlanamaz.
- **MCP sunucusu**, Claude Code gibi bir asistana sürüm hazırlama ve gönderme araçlarını verir. Yalnızca Apple, Google ve Codemagic'in resmi API'leriyle konuşur.

> **Durum:** Testler sahte mağazalarla çalışıyor. Gerçek bir sürümü emanet etmeden önce, okuma araçlarını kendi anahtarlarınla dene.

## Paneli başlat

Docker ve HTTPS sağlayan bir proxy (Caddy, Traefik, nginx gibi) gerekiyor.

```sh
git clone https://github.com/krisis-code/store-panel.git
cd store-panel
mkdir keys && sudo chown 10001:10001 keys && sudo chmod 700 keys
docker compose up -d --build
docker compose exec panel python panel.py user ADIN
```

Son komut ilk şifreni yazar. Panel ilk girişte yenisini ister. Şifreni unutursan aynı komutu yeniden çalıştır.

Proxy'yi `127.0.0.1:8000` adresine yönlendir, giriş yap ve **Anahtarlar** sayfasını aç.

Asistanı bağlama, araç listesi, ayarlar ve güvenlik notları [İngilizce sayfada](README.md#connect-an-assistant).

## Bilmen gerekenler

- Anahtarlar yalnızca sahibinin okuyabildiği dosyalarda durur ama **şifrelenmez**. Sunucuda root yetkisi olan herkes okuyabilir.
- Dışarıdan görülen işler `confirm: true` ister. Bu, asistana önce sana sormasını hatırlatır ama bir kilit değildir. Kullandığın programın onay sorusunu da açık tut.
- Güvenlik açığı bildirmek için deponun Security sekmesindeki **Report a vulnerability** düğmesini kullan.

## Lisans

[MIT](LICENSE). Apple, Google ya da Codemagic ile bir bağı yoktur.
