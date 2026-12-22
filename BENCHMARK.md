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

## 0.11.0 sonrası · Keşif ve yapı belleği

21 Aralık 2026 · Windows 11 · CPython 3.15.2 · Yerel karşılaştırma

| Senaryo | Önce | Sonra |
| --- | ---: | ---: |
| Yapı içeriği olmayan 3.996 chunk için köy modülünde tutulan kayıt | 3.996 | 0 |
| Aynı karakola dönüşte yeniden oluşturulan yağmacı | 5 | 0 |
| Oyuncusuz dünyada 256 kayıtlı spawner için tek turda blok okuması | 256 | 0 |
| Kullanım sonrası bellekte kalan arazi üreticisi (24 örnek) | 24 | 0 |

İlk iki ölçümde seed 42 kullanıldı. Her iki eksende −32 ile 31 arasındaki
4.096 chunk tarandı. Sandık, spawner veya başlangıç canlısı içermeyen 3.996
chunk ayrı sayıldı. Karakol denemesinde kayıt sınırı 16'ya indirildi.
(-24, -6) konumundaki karakoldan sonra 16 boş chunk ziyaret edilip geri dönüldü.

Üretici denemesinde 0–23 arasındaki her seed için 1.024 sütun örneği ve
(0, 0) konumundaki yapı bilgisi sorgulandı. Örnek önbelleği üretici başına
512 KiB ve 1.024 girişle sınırlandı. Çöp toplama sonrasında canlı nesneler
`weakref` ile sayıldı. Bu sayım işlem RAM'ini ölçmez.

İlgili [yapı testleri](tests/test_village_population.py) ve
[canlı testleri](tests/test_wildlife_lifecycle.py) daha küçük örneklerle
aynı davranışları denetler.

## Doğma alanı kontrolü

```bash
python tools/benchmark_spawning.py --space --steps 200
```

22 Aralık 2026 · Windows · CPython 3.15.2

Boş bir dünyada, blok okumaları önbellekteyken bir ineğin doğacağı alanda
çakışma olup olmadığını ölçtük. Diğer canlıların tamamı en az 1.024 blok
uzaktaydı. İki sürümde de aynı ölçüm aracını kullandık. Her süreçte 200
kontrollük beş grubun medyanını aldık. Tablo her sürüm için üç ayrı süreçte
elde edilen sonuçların medyanını gösterir.

| Uzak canlı sayısı | 0.11.0 | Güncel kod |
| ---: | ---: | ---: |
| 0 | 8,75 µs | 8,44 µs |
| 32 | 26,75 µs | 9,35 µs |
| 256 | 151,60 µs | 9,22 µs |
| 1.024 | 567,21 µs | 9,27 µs |

Süreler tek bir alan kontrolü içindir. Arazi üretimi, dünya genelindeki canlı
sayımı ve ağ aktarımı kapsam dışıdır. Yakın hücrelerdeki canlı yoğunluğu sonucu
değiştirebilir. İki dünyaya dağıtılmış 133 canlıyla yapılan ayrı bir kontrolde
5.000 rastgele sorgu, tüm canlıları tarayan yöntemle aynı sonucu verdi.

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

### 0.11.0 ile yerel değişikliklerin karşılaştırması

```bash
python tools/benchmark_flight.py --workers 4 --seconds 15 --ack-ms 20 --warm 289 --settle 25
```

21 Aralık 2026 · Windows 11 · CPython 3.15.2 · Yerel TCP

İki sürümde de güncel ölçüm aracını kullandık. Her deneme ayrı bir süreçte,
289 chunk yüklendikten sonra başladı. Aynı 960 blokluk düz rotayı sırayla
eski, yeni, yeni, eski, eski, yeni kodla uçtuk. Tablo üçer koşunun medyanını
gösteriyor.

| Ölçüm | v0.11.0 | Yerel kod |
| --- | ---: | ---: |
| İlk yükleme | 9,27 sn | 6,85 sn |
| Uçuşta teslim edilen chunk | 444 | 1.002 |
| Chunk/sn | 29,60 | 66,80 |
| 17×17 görüş alanının ortalama doluluğu | %41,6 | %92,2 |
| Durduktan sonra eksik alanın tamamlanması | 5,48 sn | 0,22 sn |

Altı denemenin tamamında merkezdeki 3×3 alan her örnekte hazırdı. Kopma veya
boşaltılmadan tekrar gönderilen chunk görülmedi. Uçuşta görüş alanının tamamını
korumak için 68 chunk/sn gerekiyor. Uzak kenarlar hâlâ geride kalabiliyor.
Bu sonuçlar tek bir sentetik istemci içindir. Gerçek istemcinin çizim süresini
ve çok oyunculu sunucu kapasitesini ölçmez.

Yapı ve canlı takibi değişikliklerinden sonra aynı komutla bir kontrol
uçuşu daha yaptık. 960 blok boyunca 1.003 chunk geldi (66,87 chunk/sn).
3×3 alan her örnekte hazırdı. 17×17 alan ortalama %94,1 doluydu ve durduktan
188 ms sonra tamamlandı. Kopma ve tekrar gönderim görülmedi. Bu tek koşu
yukarıdaki medyanlara dahil edilmedi.

### Dönüş ve eksik alan kontrolü

```bash
python tools/benchmark_flight.py --route corner --seconds 8 --workers 4 --ack-ms 35 --settle 20
python tools/benchmark_flight.py --route return --seconds 8 --workers 4 --ack-ms 100 --settle 20
```

`corner` uçuşun yarısında 90° döner. `return` aynı yoldan başlangıç noktasına
döner. `distance` başlangıç ile bitiş arasındaki yatay uzaklıktır. İki rotada da
512 blok yol alınır. `--settle 20` hareket bittikten sonra en fazla 20 saniye
daha bekler. `settled_ms` hedefteki 17×17 alanın tamamlanması için geçen ek
süredir. Bu sırada gelen chunk’lar uçuş hızına dahil edilmez. İstemci bir
chunk’ı boşaltmadan tekrar alırsa veya süre dolduğunda hâlâ eksik chunk varsa
araç hata koduyla çıkar.

20 Aralık’ta 0.11.0 sonrası kodla iki denemede de bağlantı açık kaldı, tekrarlı
chunk sayısı sıfırdı. Görüş alanı 90° dönüşün ardından 5,85 saniyede, geri
dönüşün ardından 7,33 saniyede tamamlandı. Onay gecikmeleri farklıydı ve
arka planda testler çalışıyordu. Süreler rotaları kıyaslamak için kullanılamaz.

### 0.11.0 ölçümleri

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

## 0.11.0 sonrası · Işık hesabı

```bash
python tools/benchmark_lighting.py --solver --count 42
python tools/benchmark_lighting.py --solver --count 3 --memory
```

İlk komut seed 42 ile x ekseninde 1’den başlayarak dörder chunk ilerler.
Her x için z sırasıyla −4, 0 ve 4’tür. Her merkez için 3×3 komşuluk hazırlanır.
Ölçülen süre yalnızca tek işçinin senkron ışık hesabını ve paket için ışık
verisini hazırlamasını kapsar. Arazi üretimi, işçiler arası aktarım ve ağ
hariçtir. İkinci komut süre yerine her hesapta `tracemalloc` ile izlenen
Python tahsislerinin tepe değerini ölçer. Bu değer toplam işlem belleğini
veya oyuncu kapasitesini göstermez.

| Merkez | 0.11.0 tepe tahsisi | Yeni tepe tahsisi |
| --- | ---: | ---: |
| (1, −4) | 2.075.044 bayt | 1.408.189 bayt |
| (1, 0) | 2.078.756 bayt | 1.399.987 bayt |
| (1, 4) | 2.131.684 bayt | 1.376.058 bayt |

Gökyüzü ışığı paketlendikten sonra çalışma tamponu bırakılıyor. Blok ışığı
yalnızca komşulukta bir ışık kaynağı varsa hesaplanıyor. Üç örnekteki tepe
tahsisleri %32–35 azaldı. Tek kaynaklı veya tamamen boş sahnelerde aynı
oranda düşüş beklenmemeli.

Eski ve yeni çözücüye aynı girdiler verildi. Overworld’de iki seed ile 62,
Nether ve End’de yirmişer olmak üzere 102 merkezin ışık, yükseklik ve bölüm
verileri byte düzeyinde eşleşti. İlk 42 merkezin ışık verilerinin birleştirilmiş
SHA-256 özeti `84fe3b850714a14842c10a1b7b8fcabd733f2784c03d93be47dd6fc88346b4e6`.
21 Aralık’ta aynı araçla her sürümü bir kez çalıştırdık. İlk 42 merkez için
ortalama çözüm süresi 34,865 ms’den 7,786 ms’ye, medyan süre 30,127 ms’den
6,698 ms’ye düştü.

İşçiler, paylaşılan komşu önbelleği kullanıldığında yalnızca ışık hesabının
girdilerini alıyor. Bölüm ve yükseklik verileri ana yorumlayıcıda kalıyor.
Seed 42 ile (1, 0), (21, 0) ve (49, 0) merkezlerinin dokuzar chunk’lık
girdileri `pickle.dumps` ile ölçüldüğünde %34,6–37,6 daha az yer kapladı.
Bu, Python içindeki serileştirme boyutudur. İstemciye giden protokol
verileri değişmedi.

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

### 0.11.0 sonrası yerel kod

21 Aralık 2026’da Windows 11 ve CPython 3.15.2 ile **1.807 test** geçti
(854,607 saniye). TCP testleri kaplumbağaların beslenmesini, yumurtanın
çatlamasını ve çıkan yavruların oyuncuya görünmesini de kapsıyor.

```bash
python -m unittest discover -s tests -v
```

İki TCP istemcisinin aynı yöne uçtuğu ek denemede ilk istemci dört chunk’lık
grubu onaylamadan ayrıldı. Diğeri beş konum değişikliğinde beklenen tüm
chunk’ları aldı. Sunucu kapandıktan sonra açık bağlantı, çalışan işçi havuzu
veya bekleyen görev kalmadı.

Oynanış düzeltmelerinden sonra dört işçiyle 960 blokluk düz uçuş tekrarlandı.
15 saniyede 1.003 chunk ulaştı. Görüş ortalama %93,3 doluydu ve uçuş bittikten
203 ms sonra tamamlandı. Bu ek kontrol üç koşuluk medyana dahil edilmedi.

### 0.11.0 sürümü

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
