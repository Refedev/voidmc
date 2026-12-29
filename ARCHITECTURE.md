# VoidMC mimarisi

[Başlangıç](README.md) · [API rehberi](docs/developer-guide.md) · [Performans](BENCHMARK.md) · [Mimari kararlar arşivi](docs/history/architecture.md)

`Server` ağ bağlantılarını, dünyaları ve modülleri bir arada tutar.
Her `Instance` kendi oyuncu grubuna, generator’a ve blok değişikliklerine sahiptir.
[Demo profili](mcserver/presets.py) oyun kurallarını bu çekirdeğin üzerine kurar.

## Kodda yolunuzu bulun

| Sorumluluk | Başlangıç noktası |
| --- | --- |
| Dinleme, kapanış ve modül ömrü | [Server](mcserver/server.py) · [Olaylar](mcserver/events.py) |
| Bağlantı ve protokol aşamaları | [Connection](mcserver/connection.py) · [Handler’lar](mcserver/handlers) · [Paketler](mcserver/protocol/packets) |
| Görüş alanı ve istemci onayı | [Play](mcserver/handlers/play.py) · [ChunkTracker](mcserver/world/chunk_tracker.py) |
| Dünya okuma, yazma ve kodlama | [Instance](mcserver/world/instance.py) · [Depo](mcserver/world/blocks.py) · [Kodlayıcı](mcserver/world/encoding.py) |
| Üretim ve ışık | [Arazi](mcserver/world/landscape.py) · [İşçiler](mcserver/workers.py) · [Işık modülü](mcserver/modules/lighting.py) |
| Oyun kuralları ve disk kaydı | [Modüller](mcserver/modules) · [Kayıt](mcserver/modules/persistence.py) |

## İstemci bağlandığında

1. Bağlantı yalnızca geçerli protokol aşamasının işleyicisini oluşturur. Durum sorgusu ile oyuna giriş ayrı yollardan ilerler.
2. Girişten sonra istemciye kayıt tabloları aktarılır. Oyun aşamasında oyuncu bir dünyaya yerleşir.
3. Görüş alanı merkez ve yarıçapla tanımlanır. Sunucu chunk’ları gruplar halinde gönderir ve sonraki gruptan önce istemcinin onayını bekler.
4. Hareket sırasında görünüm değişirse yalnızca gerekli alan yüklenir veya kaldırılır. İstemcinin aldığı alan `player.has_chunk(cx, cz)` ile sorgulanır.

## Blok değiştiğinde

- Değişiklik yoksa üreticinin tek blok örnekleyicisi veya önbellekteki bölüm kullanılabilir. Boş bölümler için blok başına nesne ayrılmaz.
- Düzenlenmiş chunk’lar ayrı depoda tutulur. `set_blocks` ile en fazla 64 değişiklik atomik uygulanır. Depo dolduğunda eski düzenlemeler sessizce atılmaz.
- Düzenleme, ilgili chunk’ın önbelleğini ve ışık hesabına katılan komşuları geçersiz kılar. Toplu üretim sırasında değişen önbellek girdileri de yeniden kontrol edilir.
- Işık hesabı merkez chunk ile sekiz komşusunu birlikte okur. Her yatay adımda ışık en az bir seviye zayıfladığı için merkeze ulaşamayacak ışığın yayılımı durdurulur. [Işık testleri](tests/test_lighting_engine.py) bu sonucu tüm komşuları tarayan bir hesapla karşılaştırır.
- Java 26.1 bölüm başlığında blok sayısını sıvı sayısı (`fluid count`) izler. İki alan da 16 bittir. [Deniz tabanı testleri](tests/test_oceans.py) su içeren blokları da sınar.

[Blok API’si](docs/developer-guide.md#blok-okuma-ve-değiştirme) ham düzenleme ile oyunculara güncelleme göndermenin farkını örneklerle gösterir.

## Kaynak kullanımı

Varsayılan işçi dağılımı chunk ve ışık için iki, ağ sıkıştırması için bir, fizik için bir işçidir. Havuzlar iş geldiğinde kurulur. `--cores 1` bu üç havuzu kapatır. Yoğun üretimde tek çekirdek seçimi olay döngüsünü geciktirebilir.

Çekirdeğin zorunlu bir oyun tick döngüsü yoktur. Etkin modüller aboneliklerini ve zamanlanmış işlerini yönetir. Ağ temizliği gerektiren modüller `await handle.aclose()` ile kaldırılır.

Doğal doğma ve spawner kontrolleri, [canlı modülünün](mcserver/modules/entities.py)
mevcut chunk indeksini paylaşır. Her canlının merkezi tek hücrede tutulur.
Sorgu, kayıtlı en geniş türün yarıçapı kadar komşu alanı da kapsar ve ardından
adayların güncel gövde ölçülerini karşılaştırır. Büyük bir canlı sınırı geçtiğinde
aynı kimliği birden fazla hücreye yazmak gerekmez.

[End portalı](docs/gameplay.md#canlıların-end-yolculuğu) açıldığında modül,
mevcut indeksten yakın canlıları bulur. Sonraki hareketler yalnızca gövdenin
dokunduğu chunk’larda portal arar. Her canlı için en fazla bir temas bekler.
Canlı modülü yayından önce teması doğrular ve iki dünyanın indeksini tek
adımda günceller. Aynı yayında iniş kontrolü en fazla 64 farklı gövde ve
konum için paylaşılır. Blok değişince eski sonuç kullanılmaz. Son portal
kapanınca temas takibi durur.

[Nether portalı](docs/gameplay.md#canlıların-nether-yolculuğu) oyuncular ve
canlılar için aynı görevde çalışır. Tek adımda en fazla 64 canlı teması
işlenir. Başarısız çıkış araması, kuyruk boşalana kadar aynı hedef ve
arazi sürümü için paylaşılır. Modül en son başarısız aramayı tutar.
Chunk işçileri etkinse çıkış için gereken en fazla dört arazi parçası
blok ve sıvı verileriyle hazırlanır. Kaynak temas, dünya sınırı ve beklenen
blok durumları yazmadan önce yeniden doğrulanır. Bu sırada değişmiş bir
chunk için güncel blok deposu kullanılır.

[Kaynak sınırları](docs/developer-guide.md#kaynak-sınırları) · [İşçi ve görünüm ölçümleri](BENCHMARK.md) · [Modül yazma](docs/developer-guide.md#modül-yazma)
