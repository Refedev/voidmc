# Verdant ile VoidMC yönetimi

[VoidMC](../README.md) · [Başlatma seçenekleri](developer-guide.md#hemen-çalıştır)

Verdant 0.4 her sunucu için ayrı bir Python süreci açar. Sunucular aynı VoidMC kaynak kodunu kullanır. Ayarlar, oyuncular ve dünyalar her sunucunun kendi klasöründe kalır. PySide6 yalnızca Verdant tarafında gerekir.

## Şablon oluşturma

**VoidMC** şablonu zaten varsa **Instances** ekranından bu şablonla bir sunucu oluşturup başlatın. Konsolda `Verdant hazır` göründüğünde Minecraft Java 26.1 ile `127.0.0.1` adresine ve paneldeki porta bağlanın.

Yeni kurulumda Verdant’ta bir image oluşturun. **Sunucu dosyası → Seç** ile VoidMC projesindeki `run.py` dosyasını seçin. Verdant Python yolunu ve başlatma parametrelerini doldurur. Şablonu kaydedin. Kaynak kodu taşırsanız mevcut sunucunun ayarlarından **VoidMC run.py…** düğmesiyle yolu güncelleyin. Yeni sunucular için şablonu da düzenleyin.

### Elle kurulum

Eski panelde otomatik seçim yoksa VoidMC dizininde Python 3.15 ile çalıştırın.

```powershell
python tools/verdant_image.py
```

Verdant’ta yeni bir image oluşturun veya mevcut şablonu düzenleyin. Komutun yazdırdığı değerleri tırnaklar ve süslü parantezlerle birlikte aşağıdaki alanlara kopyalayın.

| Verdant alanı | Değer |
| --- | --- |
| Çalıştırılabilir dosya | `executable` |
| RAM parametresi | `memory_argument` satırının tamamı, `-E` ile başlayarak |
| Ek parametreler | `extra_args` |
| İçerik dizini | Boş bırakın |

Verdant RAM parametresini ilk argüman olarak gönderir. Bu yüzden Python seçenekleri ve `run.py` yolu da bu alandadır. Yerel yollar bilgisayara özeldir. Verdant deposunu paylaşırken `data/` ve `instances/` klasörlerini dışarıda tutun.

> [!IMPORTANT]
> Hazır komut yalnızca bu bilgisayardan bağlantı kabul eder ve otomatik operatör yetkisini kapatır. VoidMC çevrimdışı giriş kullanır. Oyuncu adları Mojang üzerinden doğrulanmaz.

## Ayarlar ve kayıtlar

- Verdant’ın yazdığı UTF-8 `server.properties` dosyasından `server-port`, `motd`, `max-players`, `gamemode`, `difficulty`, `view-distance` ve `simulation-distance` okunur. Zorluk için Vitals modülü gerekir.
- Başlangıçta açıkça verilen komut satırı seçenekleri önceliklidir. Ardından `server.properties`, sonra `--config` ile seçilen TOML dosyası ve varsayılanlar gelir. Örneğin `--world platform --cores 2` eklenebilir.
- Varsayılan kayıt konumu `instances/<ad>/world/` klasörüdür. Tüm boyutlar ve oyuncu verileri buradadır. Özel kayıt dizinlerini instance içinde tutun. Dışarıdaki dizinler panelden yedeklenmez.
- Canlı ZIP yedeği kayıt onayını bekler. Oyun sürerken dosyalar tekrar değişebilir. Tüm dosyaları aynı noktada yedeklemek için sunucuyu durdurun veya ayarlardan otomatik kapanış yedeğini açın.
- `save-all` kaydı hemen başlatır. `stop` kapanış kaydını da çalıştırır. Panelin giriş akışı kapanırsa süreç kapanışa geçer. `--no-commands` kullanıldığında panelden durdurma çalışmaya devam eder.
- Panelden `op Alex`, `deop Alex`, `kick Alex`, `time set day` ve `weather clear` gönderilebilir. OP değişikliği oturum içindir. Kalıcı başlangıç yetkisi için `--op Alex` kullanın.

## Canlı bağlantı

Güncel panel her başlatmada ayrı bir `VERDANT_SESSION` değeri üretir. VoidMC portu dinlemeye başladığında hazır bildirimi yollar. Panel bu bildirimden sonra sunucuyu çevrimiçi gösterir. Port ve bellek argümanları panelle çelişirse başlatma durur.

Panel ve sunucu aynı süreç akışlarından `@verdant/1/<oturum>` önekiyle haberleşir. Panel `probe` ve `backup` istekleri yollar. Sunucu `ready`, `pong`, `player`, `leave` ve `saved` bildirimlerini tek satırlık JSON olarak döndürür. Eski panelde oturum bilgisi olmadan standart giriş ve çıkış günlükleri kullanılmaya devam eder.

Oyuncu bilgileri ad, dünya, oyun modu, yetki düzeyi ve son keep-alive yanıt süresini içerir. İlk yanıt gelene kadar ping alanı beklemede kalır. Günlükteki sohbet metni oyuncu listesine eklenmez.

## Kaynaklar ve sınırlar

Verdant doğrudan Python sürecinin CPU ve yerleşik bellek (RSS) kullanımını izler. `--allocated-mem 2G` Windows’ta sürecin taahhüt edilen belleğine (commit), Linux’ta sanal adres alanına 2 GiB sınır koyar. Bunlar RSS’den farklı ölçümlerdir. Sistem sınır koyamazsa sunucu açılmaz. Sınıra ulaşan işlemde bellek ayırma hatası oluşabilir. Chunk, paket ve ışık önbelleklerinin toplam veri bütçesi ayrıca seçilen miktarın en fazla 1/16’sıdır.

VoidMC genel bir tick döngüsü çalıştırmaz. **Konsol yanıtı** kartı panelden sunucuya gönderilen isteğin gidiş dönüş süresini milisaniye cinsinden gösterir. Java eklentileri ve Vanilla dünya dosyaları desteklenmez.
