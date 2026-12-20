# Testler ve performans

[VoidMC](README.md) · [Mimari](ARCHITECTURE.md) · [Ayrıntılı ölçüm arşivi](docs/history/benchmarks.md)

## 0.11.0 · Bellek

20 Aralık 2026 · Windows 11 · CPython 3.15.2

```bash
python tools/benchmark_memory.py --count 1000 --radius 8
```

| Örnek | Tutulan Python tahsisi |
| --- | ---: |
| Sunucu ve tek dünya | 489.472 bayt |
| Bekleyen sahte bağlantı başına | 1.404,9 bayt |
| Ayrı ölçülen görüş takipçisi başına | 121,8 bayt |

`tracemalloc` yalnızca izlenen Python tahsislerini ölçer. İçe aktarmalar
ve gerçek soketler kapsam dışıdır. Bu değerlerden toplam işlem belleği veya
gerçek oyuncu kapasitesi hesaplanamaz.

## Seyirci uçuşu

```bash
python tools/benchmark_flight.py
python tools/benchmark_flight.py --warm 289 --seconds 15 --ack-ms 20
python tools/benchmark_flight.py --warm 289 --seconds 15 --ack-ms 20 --workers 4
```

Araç `127.0.0.1` üzerinde geçici bir port açar, demo modüllerini kurar ve
seyirci modunda saniyede 20 konum paketi gönderir. Seed 42, görüş yarıçapı
8 ve uçuş hızı saniyede 64 bloktur. Varsayılan koşu ilk 16 chunk’tan sonra,
`--warm 289` ise ilk 17×17 kare yüklendikten sonra hareketi başlatır.
`--ack-ms` her grubun onayına sabit bir gecikme ekler.

İlk 16 chunk’tan hemen sonra başlayan uçuşta önceki kod, 640 blok boyunca
yeni bir grup teslim edemedi. Merkez değiştikçe hazırlanmış grup iptal oluyordu.
Artık yeni görüşle kesişen bölüm korunuyor. Küçük gruplarda arazi ve ışık
işçileri komşu verilerini aydınlatma modülünün sınırlı önbelleği üzerinden paylaşır.

Windows 11, CPython 3.15.2 ve yerel TCP ile her komutu bir kez çalıştırdık.
İlk satırda 640 blok, diğer iki satırda 960 blok yol alındı. Yüzdeler uçuş sırasında
ölçüldü. İlk yükleme süresi bağlantı ve ilk onayları da içerir.

| İşçi | Başlangıç | İlk yükleme | Uçuşta gelen | Chunk/sn | Merkez hazır | 3×3 eksiksiz | 17×17 ortalama |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | 16 chunk, ek gecikme yok | 1,00 sn | 232 | 23,2 | %99 | %79 | %17,9 |
| 2 | 289 chunk, 20 ms | 15,82 sn | 312 | 20,8 | %100 | %98 | %32,4 |
| 4 | 289 chunk, 20 ms | 8,22 sn | 436 | 29,1 | %100 | %100 | %41,1 |

Son iki koşuda hazır bir grubun sıkıştırılıp taşıyıcıya yazılması ortalama
1,20 ve 1,18 ms sürdü. Gruplar arası en uzun boşluklar 511 ve 396 ms oldu.
Bu hızda düz uçuş saniyede dört chunk sınırı geçer. 17×17 karenin tamamını
korumak için saniyede 68 yeni chunk gerekir. İki ayarda da uzak arazi geride kaldı.

20 Aralık’ta dört işçili denemeyi tam test paketi çalışırken tekrarladık.
960 blok boyunca bağlantı kesilmedi. 15,01 saniyede 444 chunk geldi
(29,59 chunk/sn). Örneklerin tamamında 3×3 alan hazırdı. 17×17 alanın
ortalama %41,3’ü yüklendi. Eşzamanlı yük nedeniyle bu koşu hız karşılaştırmasına
dahil edilmedi.

`center_received_pct`, hareket örneklerinin kaçında oyuncunun hedef chunk’ının
istemciye önceden ulaştığını gösterir. `complete_3x3_pct` çevredeki dokuz chunk’ın
tamamının hazır olduğu örneklerin oranıdır. `mean_view_pct` her örnekte hedef görüş
karesinin istemciye ulaşan kısmının ortalamasıdır. `max_gap_ms` uçuş sırasında tamamlanan
gruplar arasındaki en uzun boşluğu, uçuşun başını ve sonunu da kapsayarak ölçer.
`mean_frame_write_ms` hazırlanmış paketlerin çerçevelenmesi, sıkıştırılması ve
taşıyıcıya yazılması için geçen ortalama süredir. `mean_ack_flush_ms` yazımdan
onay ve bekleyen blok güncellemelerinin işlenmesine kadar geçen süreyi kapsar.
Bu iki ortalamaya başlangıç aktarımı da dahildir. Test istemcisi aynı olay döngüsünde
çalışır. Bu sonuçlar Minecraft’ın çizim süresini veya FPS’yi ölçmez.

## 0.11.0 · Overworld üretimi

```bash
python tools/benchmark_terrain.py --layout biomes --count 150 --seed 42 --digest
```

Aynı 150 koordinatı Windows 11 ve CPython 3.15.2 üzerinde her sürümle üç kez
ürettik. Karşılaştırmada yalnızca `landscape.py`, `geology.py` ve `caves.py`
değişti. Önceki kod `31c7cb6` sürümünden alındı. Her koşu yeni bir Python
sürecinde çalıştı. Koşu sırası eski, yeni, yeni, eski, eski, yeni şeklindeydi.

| Sürüm | 1. koşu ortalaması | 2. koşu ortalaması | 3. koşu ortalaması | P95 medyanı |
| --- | ---: | ---: | ---: | ---: |
| Önceki | 14,743 ms | 13,797 ms | 14,223 ms | 19,581 ms |
| Toplu kaya ve mağara hesabı | 10,073 ms | 9,782 ms | 9,931 ms | 12,904 ms |

Üç koşunun chunk başına ortalama sürelerinin medyanı **%30,2 azaldı**.
Son sütun her koşudaki P95 süresinin medyanıdır. Süreler yalnızca sıralı
üretimi kapsar. `Instance` önbelleği, ışık, kodlama, sıkıştırma, özet hesabı
ve ağ aktarımı ölçüme dahil edilmedi. Makine yükü sonuçları etkiler.

`--digest` her chunk için önce dört baytlık uzunluğu (büyük bayt önce),
ardından sıkıştırılmamış bölüm verisini aynı SHA-256 hesabına ekler.
Hız karşılaştırmasının altı koşusunda sonuç `05dc0fb22279343c5598be17f45bf223ce54b841b9aa08e5ceec987eee9f1f6a` oldu.

Ardından [kiraz ağaçlarındaki yuva yerleşimi](tests/test_bee_nests.py)
düzeltildi. Yukarıdaki komutun güncel özeti
`e61a5c08f3ac4106f60b771fc42e99c3122ab36c65fcd7ad38c87b34027bd513`.
Aynı 150 chunk’ın blok karşılaştırmasında sekiz yuva yer değiştirdi.
Eski konumların altısı havaya, ikisi kiraz kütüğüne döndü. Başka blok
farkı bulunmadı.

Yuva düzeltmesinden önce altı seed ve deniz seviyesi birleşiminde 240 chunk’ın
kodlanmış bölümleri eşleşti. 384 mağara örneğinde 199.533 boşluk aralığı
aynı sırayla üretildi. [Mağara testleri](tests/test_caves.py) toplu hesabı
tekil blok ve yoğunluk sorgularıyla da karşılaştırır.

## 0.11.0 · Savaş takibi

`python tools/benchmark_vitals.py --count 1000 --steps 100`

CPython 3.15.2 ile 1.000 hazır oyuncu nesnesi üzerinde 100 saldırı ve iyileşme
çifti çalıştırıldı. Sanal saat her adımda 0,6 saniye ilerledi. Son vuruştan
sonra saat 16 saniye daha ilerletildi. Görev sayısına ölçümün kendisi dahildir.

| Aşama | Bekleyen savaş bitişi | asyncio görevi |
| --- | ---: | ---: |
| İlk saldırıdan önce | 0 | 1 |
| 100. saldırıdan sonra | 26 | 2 |
| Son süre dolduğunda | 0 | 1 |

İlk sağlık eşitlemesinden ve geçici verilerin bırakılmasından sonra `tracemalloc`
1.000 sağlık oturumu için 288.249 bayt ek Python tahsisi ölçtü. Bu ölçüm
savaşlardan önce alındı. Önceden oluşturulan bağlantılar ve oyuncular, gerçek
soketler ve görüntüleme kapsam dışı. Bu değerlerden toplam RAM kullanımı veya
oyuncu kapasitesi çıkarılamaz.

## 0.11.0 · Doğma yüksekliği

Seed 42’de başlangıç kıyısının çevresindeki 25 chunk için birer `WORLD_SURFACE`
sorgusu yapıldı. Windows 11 ve CPython 3.15.2 ile tek koşuda bütün sonuçlar eşleşti.

| 25 sütunun tamamı | Geçen süre | Blok önbelleğine eklenen veri |
| --- | ---: | ---: |
| Yerel blok verisini yeniden üretip yükseklik okuma | 261,569 ms | 633.374 bayt |
| Önceden hazırlanmış ışık paketindeki yüksekliği okuma | 0,089 ms | 0 bayt |

İki yöntemde de ışık önbelleği dolu, ayrı blok önbelleği başlangıçta boştu.
Chunk koordinatları X için −2…2, Z için −3…1, her chunk içindeki konum
`(8, 8)` idi. İlk üretim ve ışık hesabı süreye dahil edilmedi. Bayt sütunu
`Instance.cache.bytes_used` farkını gösterir. Bu ölçüm yalnızca yükseklik
okumasını kapsar. [Karşılaştırma testi](tests/test_performance_optimization.py)
ışık önbelleği boşaldıktan sonra da üç yükseklik türünü denetler.

## 0.10.0 ölçümleri

16 Aralık 2026 · Windows 11 · CPython 3.15.2

### Chunk üretimi

```bash
python tools/benchmark_terrain.py --layout biomes --count 150 --seed 42
```

Aynı bilgisayarda, aynı 150 koordinatta mağara hesabı değiştirilmeden hemen önce ve sonra birer koşu yapıldı. Her satır bir chunk’ın üretim süresini gösterir.

| Üretim | Ortalama | Medyan | P95 |
| --- | ---: | ---: | ---: |
| Her noktayı ayrı hesaplayan sürüm | 12,443 ms | 12,015 ms | 14,287 ms |
| Beş yatay noktayı birlikte hesaplayan sürüm | 10,351 ms | 10,021 ms | 11,912 ms |

Bu koşuda ortalama süre yaklaşık %17 azaldı. Üretim sıralıydı ve `Instance` önbelleği kullanılmadı. Işık hesabı, ağ aktarımı, bölüm kodlaması ve sıkıştırma bu sürenin dışındadır.
Tekrarlar arasında donanım yükü değişebilir.

Dört ayrı seed ve deniz seviyesi birleşiminde toplam 40 chunk’ın kodlanmış bölüm verisinin SHA-256 özetleri değişmedi. [Mağara testleri](tests/test_caves.py) altı gürültü katmanının toplu ve tekil sonuçlarını ayrıca karşılaştırır.

### Bellek

```bash
python tools/benchmark_memory.py --count 1000 --radius 8
```

| Örnek | Tutulan Python tahsisi |
| --- | ---: |
| Sunucu ve tek dünya | 489.472 bayt |
| Bekleyen sahte bağlantı başına | 1.404,9 bayt |
| Ayrı ölçülen görüş takipçisi başına | 121,7 bayt |

`tracemalloc` bu ölçümde içe aktarmaları ve gerçek soketleri kapsamıyor. Bu değerlerden toplam süreç RAM’i veya oyuncu kapasitesi hesaplanamaz.

### Boşta işlemci kullanımı

```bash
python -m tools.benchmark_vehicle_idle --count 100 --seconds 10
```

50 tekne ve 50 vagon park halindeyken 10,007 saniyede **0 hareket adımı** çalıştı. Süreç CPU sayacı 0,015625 saniye ilerledi. Ölçüm oyuncu, ağ ve arazi üretimi yükü içermiyor. [Deney koşulları](docs/history/benchmarks.md#16-aralık-2026--park-edilmiş-araçlar) sayaç çözünürlüğünü ve elle güncelleme karşılaştırmasını içerir.

### 0.10.0 doğrulaması

| Kontrol | Sonuç |
| --- | --- |
| Python 3.15.2 tam test koşusu | 1.709 test geçti, 741,138 saniye |
| Creative, varsayılan işçi düzeni | 81 chunk, keep-alive ve uyumsuz protokol kontrolü geçti |
| Survival, `--cores 1` | 81 chunk, keep-alive ve uyumsuz protokol kontrolü geçti |
| Tek tek kapatılan seçenekler | 62 ayrı `--no-…` seçeneğiyle platform profilinin hazırlığı ve kapanışı geçti |

TCP denemeleri yerel geçici portlarda, seed 42 ve görüş yarıçapı 4 ile yapıldı. İki demoda da bağlantılar ve özel işçi havuzları kapandı. Tam test koşusu sırasında ayrı kontroller de çalıştığı için toplam süre performans karşılaştırmasına uygun değildir.

## Doğrulama

20 Aralık 2026 · 0.11.0 · Windows 11 · CPython 3.15.2

| Kontrol | Sonuç |
| --- | --- |
| Tam test koşusu | 1.771 test geçti, 789,444 saniye |
| Creative ve Survival, `--cores 4` | İki modda da bağımsız TCP istemcisi geçti |
| Creative, `--cores 6 --chunk-workers 4` | Normal konsolda `run.py` ve TCP istemcisi geçti |
| 24 ardışık seyirci bağlantısı | Görüş yarıçapı 2 ile oturumların yarısı ilk gruptan sonra kapatıldı. Çöp toplama sonrası bu oturumlardan `Player` veya `Connection` nesnesi kalmadı |
| Platform dünyası | 62 ayrı `--no-…` seçeneği tek tek denendi. Kapanışta bekleyen görev veya açık işçi havuzu kalmadı |
| Overworld, seed 42 | 150 chunk’ın bölüm özeti [beklenen değerle](#0110--overworld-üretimi) eşleşti |

TCP denemelerinde sunucunun görüş yarıçapı 8, istemcinin talebi 4 chunk’tı.
İstemci giriş, chunk aktarımı, geçersiz hareketin düzeltilmesi, sohbet,
keep-alive ve uyumsuz protokol sürümünün reddedilmesini kontrol etti.
Tam test sırasında başka kontroller de çalıştığı için toplam süre sürümler
arasında hız karşılaştırması yapmak için uygun değildir.

```bash
python -m unittest discover -s tests -v
```

İstemci denemesi için ilk terminalde demoyu başlatın. İkinci terminalde `python tools/fake_client.py` çalıştırın. Denemeden sonra sunucuyu `Ctrl+C` ile durdurun.

```bash
python run.py --host 127.0.0.1 --seed 42
```

Gerçek Minecraft istemcisiyle görsel doğrulama ayrıca yapılmalıdır. [Açık kontroller](GAMEPLAY_ROADMAP.md#10-öncesi-açık-işler) listelenmiştir.

## Ek ölçümler

- [Çok çekirdekli üretim ve çalışma kümesi](docs/history/benchmarks.md#090-sonrası-çok-çekirdekli-chunk-üretimi)
- [İlk chunk onayının bellek maliyeti](docs/history/benchmarks.md#i̇lk-chunk-onayını-bekleyen-koordinat-planı)
- [End geçitleri](docs/history/benchmarks.md#16-aralık-2026--end-geçitleri)
