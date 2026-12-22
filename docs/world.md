# Arazi ve dünya

[VoidMC](../README.md) · [Geliştirici rehberi](developer-guide.md) · [Oynanış](gameplay.md)

- [Arazi ve biyomlar](#hafif-arazi-ve-değiştirilebilir-biyomlar)
- [Örnek haritalar](#örnek-haritalar)
- [Yeraltı kaleleri](#yeraltı-kaleleri)
- [Işık ve yükseklik](#işık-ve-yükseklik-haritası)
- [Nether arazisi](#nether-arazisi)
- [End adaları](#end-adaları)
- [Yüzey ayrıntıları](#arazi-yüzeyi)
- [Deniz tabanı](#deniz-tabanı)
- [Dünya sınırı](#dünya-sınırı)
- [Hava durumu](#hava-durumu)
- [Kar, buz ve kazanlar](#kar-buz-ve-kazanlar)
- [Yıldırım](#yıldırım)

## Örnek haritalar

Bu haritaları `LandscapeGenerator` çıktısından oluşturabilirsiniz. Araç en üstteki bloğu ve yüksekliğini kullanır. `--seabed` ile suyun altındaki bitkiler ve mercanlar görünür. Renkler yaklaşık değerlerdir.

| Kıyı | Orman | Resif |
| --- | --- | --- |
| ![Kıyı](maps/spawn.png) | ![Orman](maps/forest.png) | ![Resif](maps/reef.png) |

```bash
python tools/preview_terrain.py --seed 42 --x -96 --z -96 --size 192 --scale 2 --output spawn.png
python tools/preview_terrain.py --seed 42 --x -1744 --z -2112 --size 192 --scale 2 --output forest.png
python tools/preview_terrain.py --seed 42 --x 0 --z -80 --size 128 --scale 3 --seabed --output reef.png
```

## Nether arazisi

`python run.py --nether` biyomlu Overworld’ü doğal bir Nether’a bağlar.
Nether’da geniş boşluklar, kaya çıkıntıları, alçak geçitler, lav denizleri,
lav şelaleleri ve cevher damarları üretilir. Üst ve alt bedrock
katmanları arasındaki bölüm Y=0–127’dir. Lav denizinin yüzeyi Y=31’dir.

Nether Wastes, Soul Sand Valley, Crimson Forest, Warped Forest ve
Basalt Deltas’ın malzemeleri değişir. İki orman büyük mantarlar, kökler
ve shroomlight taşır. Soul Sand Valley’de kemik kalıntıları ve soul fire,
Basalt Deltas’ta bazalt ve blackstone kümeleri bulunur. Glowstone ve lavın
blok ışığı demo ışık modülüyle hesaplanır.

```python
from mcserver import NetherGenerator

terrain = NetherGenerator(seed=42)
nether = server.create_instance(
    'nether', terrain, dimension='minecraft:the_nether',
    biome='minecraft:nether_wastes',
)
spawn = terrain.find_dry_spawn(nether.encoder)
if spawn is not None:
    nether.spawn = spawn
```

`seed` dünya şekillerini ve dekoru belirler. `get_block`, `get_biome`
ve `generate` aynı koordinatlarda tutarlı sonuç verir.
`--world platform --nether` hızlı denemeler için iki tarafta platform kullanır.

## Yeraltı kaleleri

`LandscapeGenerator` birinci halkaya üç, ikinciye altı kale yerleştirir.
Tohumdan hesaplanan dokuz merkezin yalnızca sınırları ve koordinatları
aranır. `/locate stronghold` ve [Ender Gözü](gameplay.md#ender-gözü)
aynı portal odasını bulur. Arama, kalenin bloklarını veya hedef chunk’ı
üretmez. Düzen VoidMC’ye özgüdür. Aynı seed ile Vanilla’daki kaleler farklı
konumlarda olabilir.

Seed 42’de başlangıca en yakın portalın merkezi `833 -15 -26` olur.
Bu koordinat çerçeve düzlemindedir ve altında lav bulunur.
`structures=False` veya `--no-structures` ile doğal kaleler de kapanır.
Önceden kaydedilmiş veya elle düzenlenmiş chunk’lar kendiliğinden yenilenmez.

## End adaları

`python run.py --end` seed’den üretilen End adaları açar. Ana adada
obsidiyen sütunları ve iniş kıyısına bağlanan bir yol bulunur. Bölge
beş biyom paleti kullanır. Dış adalarda chorus bitkileri, eğik taş
yamaçlar ve etrafa dağılmış küçük adalar görülür. İniş platformunun
ortası `(100.5, 49, 0.5)` olur.

```python
from mcserver import EndGenerator

end = server.create_instance(
    'end', EndGenerator(seed=42), dimension='minecraft:the_end',
    biome='minecraft:the_end', spawn=(100.5, 49.0, 0.5),
)
```

Üretici end stone katmanlarını düşey aralıklar halinde yazar. Boş
koridorda blok bölümü ayrılmaz. `get_block` ve chunk üretimi aynı sütun
hesabını kullanır. Demo End’ini açan portal kuralları ayrı modüldedir.

[End geçitleri](gameplay.md#end-geçitleri) ana adada 96 blok yarıçaplı
bir halka üzerinde açılır. Sıra, tohumun Java rastgele sayı üretecinde
kullanılan 48 bitine bağlıdır. Arazi hesabı eskisi gibi 32 bit kullanır.
Dış dönüş noktası için yaklaşık 1.024 blok uzaktaki doğrultunun çevresinde
en fazla dokuz ada merkezi incelenir. İlk uygun adada yüzeyin on blok
üstüne geçit kurulur. Bu seçim VoidMC'nin ada düzenine özgüdür. Aradaki
boş chunk'ların üretilmesine gerek kalmaz.

## Hava durumu

Demoda `python run.py --weather rain` yağmurlu, `--weather thunder`
fırtınalı bir dünya açar. `--weather-cycle` otomatik değişimleri etkinleştirir.
Minecraft istemcisi, aldığı yağış yoğunluğunu biyoma göre yağmur veya
kar olarak gösterir.

```python
from mcserver.modules.weather import WeatherModule

weather = WeatherModule()
handle = server.install(weather)
await weather.set_weather(world, "rain", duration_ticks=20 * 60)
print(weather.snapshot(world).rain)
```

`set_weather` hedefi `clear`, `rain` veya `thunder` olarak alır.
`duration_ticks` dolunca hava açılır. `cycle=True` ile otomatik döngü
ardından devam eder. Ani değişim için `immediate=True` kullanın.
`WeatherChangedEvent` işlenen hava güncellemesinde yağmur veya
fırtına eşiği değiştiğinde yayılır. `snapshot` o anki seviyeleri verir.

`advance_weather` oyun kuralı otomatik sayaçları ve süreli geçişlerin
sayaçlarını durdurabilir. Başarılı uyku, bu kural açıkken yağışı
sona erdirir. Fırtına sırasında doğal zombi doğma kontrolü Java
26.1’in gök ışığı sınırını kullanır.

## Kar, buz ve kazanlar

Hava durumu etkin demoda kar, uygun soğuk yüzeylere katman olarak
yerleşir. Su kaynağı, açık bir kenarı varsa açık havada da buz tutabilir.
Donma ve kar birikmesi için blok ışığı 10’un altında olmalıdır. Yağmur
kazanlara su, kar ise toz kar ekler. Üstü örtülü kazanlar yağış almaz.
`python run.py --seed -31 --weather rain` demoyu karlı ovada başlatır.

```python
from mcserver.modules.precipitation import PrecipitationModule

cold = server.create_instance("winter", terrain, biome="minecraft:snowy_plains")
precipitation = PrecipitationModule(weather, cold)
server.install(precipitation)
await weather.set_weather(cold, "rain")
```

`max_snow_accumulation_height` en çok kaç kar katmanı birikeceğini seçer.
`random_tick_speed=0` doğal yüzey denemelerini durdurur. Modül tik başına
bir chunk için en çok 64 deneme kullanır. `sample_column` tek
sütunda bir deneme yapar. `raining_at` yağmurun bir konuma ulaşıp
ulaşmadığını döndürür. Demo bu sorguyu balıkçılığa ve tarla nemine, yağmur
temasını da canlıların yanma süresine bağlar.

Işık modülü takılı olduğunda ham blok ışığı okunur. Işık modülü
olmadan chunk’lar sıfır blok ışığıyla işlenir. Var olan karın ve buzun
ışıkla erimesi sonraki geliştirme aşamasındadır.

## Yıldırım

Demo, hava durumu seçildiğinde yıldırım modülünü de kurar.
`python run.py --weather thunder` fırtınayı başlatır. Yıldırım, görüşü
onaylanmış simülasyon alanında yağmur alan bir sütuna düşebilir. Yakındaki
açık paratoner önceliklidir. Şimşek ve ses, 26.1 istemcisinde yıldırım
entity’siyle birlikte çalışır.

```python
from mcserver.modules.lightning import LightningModule

lightning = LightningModule(weather=weather, vitals=vitals, entities=entities, fire=fire)
handle = server.install(lightning)
await lightning.strike(world, (4.5, 65.0, -2.5))
```

`weather` doğal çarpmaları, `vitals` ve `entities` oyuncu ve yaratık hasarını,
`fire` canlıların yanma süresini bağlar. Bu sağlayıcıların her biri isteğe
bağlıdır. `visual_only=True` darbe hasarını ve tutuşturmayı kapatır.
Paratoner darbesi ve bakırın temizlenmesi bu kipte de işlenir.

Paratoner sekiz tik boyunca sinyal verir. Redstone modülü sinyali toza ve
alıcılara iletir. Başlangıç alevi `fire_spread_radius_around_player` kuralına
ve zorluğa bağlıdır. Kuralda `-1` mesafe denetimini kaldırır. Alevin zamanla
yayılması ve sönmesi, yıldırımın yaratık dönüşümleri ve iskelet atı tuzağı
sonraki geliştirme alanlarıdır.

## Hafif arazi ve değiştirilebilir biyomlar

`LandscapeGenerator(seed=42)` 21 yüzey biyomu kullanır. Bunlar arasında ova, orman, huş ormanı, tayga, karlı ova, çöl,
sahil, okyanus, nehir, taşlık tepeler, savan ve bataklık bulunur. Meşe, huş, ladin ve
akasya taçları chunk sınırından devam eder. Savanlarda eğri gövdeli seyrek
akasyalar, geniş taçlar ve kuru ot kümeleri bulunur. Kıyıda kum ve çakıl,
soğuk bölgelerde kar ve podzol, taşlık tepelerde seyrek kömür ve demir görünür.
Sığ bataklıklarda çamur, kil, nilüferler ve geniş taçlı meşeler bulunur.
Su kenarlarında kamışlar, bataklık kıyılarında mavi orkideler ve ateş böceği
çalıları görülür. İsteğe bağlı ışık modülü çalının yerel ışığını hesaplar.

Chunk üretilirken taban kayası ve derin kayrak dağılımı bir seferde
16 × 16 blokluk bir katman için hesaplanır. Mağara sınırlarında 4 × 4
sütun birlikte taranır. Bir sütun kayadan boşluğa veya boşluktan kayaya
geçtiğinde aralığın sınırı kaydedilir. Gürültü katmanlarının geçici verileri
aşamalar arasında serbest bırakılır. Tek blok sorguları aynı
dağılımı bağımsız olarak hesaplar. [Ölçümler ve doğrulama](../BENCHMARK.md#0110--overworld-üretimi)

Meşe, huş ve kiraz ağaçlarında doğal arı yuvaları bulunabilir. Kiraz
ağaçlarında eğik dalların altındaki yuva gövdenin yanına bağlanır.
`generator.bee_nests_in_chunk(cx, cz)` üretimdeki aday konumları verir.
[Arılar ve bal hasadı](gameplay.md#arılar-ve-bal-hasadı) bölümü oyuncu
düzenlemelerinin bu konumları nasıl etkilediğini açıklar.

Nilüferi su kaynağına veya uygun buza bakarak, kamışı yanından su geçen
uygun zemine ya da başka bir kamışa, ateş böceği çalısını uygun toprağa
dikebilirsiniz. Survival'da başarılı dikim bir eşya tüketir. Creative
eşyayı korur. Su kaynağı kovaya alındığında üstündeki nilüfer kırılır.
Eşya modülü kuruluysa nilüfer toplanabilir. Akan su nilüferi ve çalıyı
sürükleyebilir. Kamış kendi hücresine sıvı akışını engeller.

Demo ve survival örneği isteğe bağlı `SugarCaneSupportModule(items)`
bileşenini kurar. Doğrudan komşu değişikliğinden sonra dayanağı olmayan
kamış bir tick gecikmeyle yeniden kontrol edilir. Kendi dünya politikanız
canlı bloğu doğrudan değiştiriyorsa sonrasında
`cane.wake(instance, (x, y, z))` çağrısıyla aynı kontrolü tetikleyebilir.
Kemik tozu ateş böceği çalısını uygun bir bitişik hücreye çoğaltabilir.
Seed `-681` için `X=-19, Y=63, Z=-56` sığ bir bataklık ve nilüfer örneğidir.
Üretici biçimleri ve yerleşimleri seed ve koordinattan belirler. Yeniden
üretilen düzenlenmemiş kıyılarda yeni biyom ve bitkiler görülebilir.

### Ekinler ve çapa

Creative ve Survival blok kuralları çimenli blok, toprak ve toprak yolu
üzerinde tarla açar. Kaba toprak önce normal toprağa döner. Köklü toprak
işlendiğinde eşya modülü asılı kök bırakır. Survival başarılı çapalamada
alet aşınmasını uygular.

Buğday, pancar, havuç, patates, balkabağı sapı ve karpuz sapı tarlaya
ekilir. Nether yumrusu ruh kumuna ekilir. Işık modülü bağlı dünyalarda
buğday, pancar, havuç ve patates için dikim anında en az 8 ham ışık gerekir.
Kemik tozu ekinleri olgunlaştırır. Olgunlaşan balkabağı ve karpuz sapı
uygun komşu hücrede meyve verebilir. Hasat, var olan Survival ganimet
tablolarını kullanır.

Geliştirici `BlockInteractEvent.action` içinde `till` ve `fertilize`
eylemlerini izleyebilir veya iptal edebilir.

Demo ve Survival örneği isteğe bağlı `NaturalGrowthModule` bileşenini
kurar. Ekinler, meyve sapları, şeker kamışı ve tarla toprağı oyuncunun
onayladığı simülasyon alanında doğal olarak güncellenir. Su yakındaki
tarlayı nemlendirir. Su ve yağmur kesilince tarla kurur. Üzerinde tarla
toprağını koruyan blok bulunmayan kuru tarla normal toprağa dönebilir.
Kamış doğal olarak üç kata kadar uzar.

Demo için `--no-natural-growth` büyümeyi kapatır. Geliştirici kurulumunda
`NaturalGrowthModule(world, random_tick_speed=3)` tek dünyayı seçer.
`raining(instance, position)` uygulamanın yağmur politikasını sağlar.
Modül yerleşik bir hava durumu döngüsü gerektirmez. Canlı kurulum veya
uygulama tarafından sıfırlanan bir alan için
`await growth.refresh_chunk(world, cx, cz)` onaylı chunk'ı yeniden
indeksler. `max_chunks` ve `max_sections` kapasite sınırlarıdır.
`growth.skipped` kapasite veya okunamayan veri yüzünden atlanan işlemleri
sayar.

Yüzey için aynı chunk’taki sütunlar 2B kafes örneklerini paylaşır.
Mağaralar dört blok aralıklı 3B kafeste hesaplanır. Beş yatay örnek tek
tamsayıya sığar. Her eksendeki yuvarlama tek blok sorgusuyla aynıdır.
Tek malzemeli taş bölümleri bir değerle saklanır. Boş üst bölümler ayrılmaz. Üreticiler aynı salt okunur blok paletini ve yazım dizilerini paylaşır.
Tekil `get_block` ve `get_biome` okumaları chunk oluşturmaz.
Üreticinin tembel koordinat önbelleği varsayılan 16 KiB / 128 girişle sınırlı;
`sample_cache_bytes=0` ile kapatılabilir. Seed/deniz seviyesi ataması bu
önbelleği bırakır. Konfigürasyonu değiştirince instance'ın eski üretilmiş
görüntüleri için yine `instance.invalidate()` çağırın; düzenlenmiş chunk'lar
korunur, onları silmek ayrı `reset_blocks()` işlemidir.

```python
from mcserver import BiomeSection, ChunkBlocks, LandscapeGenerator

world = server.create_instance("land", LandscapeGenerator(seed=42))
forest = world.encoder.biome_ids["minecraft:forest"]
world.get_biome(-1, 64, 0)           # Configuration'da gönderilen registry ID'si
world.set_biome(-1, 64, 0, forest)   # Native 4×4×4 blok hücresini değiştirir

# Kendi generator'ınızda tek bölüm veya bütün sütun için ortak değer:
blocks = ChunkBlocks()
blocks.set_biomes(forest)            # Bütün dikey bölümlerde aynı biyom
blocks.set_biomes(BiomeSection([forest] * 64), section=0)
```

`set_biome` sonraki chunk gönderimlerinde kullanılacak hücreyi bellekte düzenler.
`await world.set_biome_live(-1, 64, 0, forest)` aynı düzenlemeyi yapar ve
güncel biyom paletlerini chunk'ı yüklemeyi onaylamış oyunculara gönderir.
İletim sırasındaki düzenlemeler ilgili chunk grubu onaylandığında iletilir.
Aynı hücre zaten istenen biyomdaysa yöntem `False` döndürür.

Birden çok hücreyi `set_biome` ile düzenleyip paletleri
`await world.publish_biomes([(-1, 0), (0, 0)])` ile toplu gönderebilirsiniz.
Liste blok konumu yerine chunk koordinatları alır. Çağrı en fazla 64 çift
kabul eder. Yalnız düzenlenmiş chunk'ları kapsar. Yayın iptal olursa düzenleme
bellekte kalır. `publish_biomes` ile güncel paleti tekrar gönderebilirsiniz.

`ChunkBlocks.get_biome(..., default=encoder.biome_id)` örtük biyomu çözer;
`Instance.get_biome` varsayılanı kendi sağlar. Generator'ın isteğe bağlı
`get_biome(x, y, z, encoder)` sampler'ı üretilen quart hücresiyle aynı olmalıdır.

Immutable `BiomeSection` tek ID veya 64 hücre için ortak palet + byte indeks
tutar; chunk kopyalarında paylaşılır. Ağda 1–3 bit yerel palet veya gönderilen
65 girişli registry için 7 bit doğrudan palet kullanılır. Fresh blok paletleri
compact depodan doğrudan kodlanır; sıvı alias/dead slot/global paletler güvenli
genel yolu kullanır. 26.1 block-count ardından fluid-count short sırası korunur.

Fiziksel skylight, blocklight ve heightmap üretimi aşağıdaki LightingModule ile
seçilebilir. Yeni arazinin ve canlı biyom güncellemesinin GUI kontrolü açıktır.

Ölçüm ve üstten blok tanısı:

```bash
python tools/benchmark_terrain.py --count 64
python tools/benchmark_terrain.py --count 200 --layout biomes
python tools/benchmark_terrain_memory.py --count 128
python tools/preview_terrain.py --output terrain.png --size 256
```

Önizleme yaklaşık renkli blok/yükseklik tanısıdır; Minecraft ekran görüntüsü
değildir. Bellek aracı tracemalloc Python tahsislerini ölçer; toplam RAM veya
oyuncu kapasitesi olarak yorumlanmamalıdır.


## Işık ve yükseklik haritası

```python
from mcserver.modules.lighting import LightingModule

world = server.create_instance("land", LandscapeGenerator(seed=42))
lighting = LightingModule(world, work_ms=3, coalesce_delay=0.05)
lighting_handle = server.install(lighting)

# Uygulamanın async callback'inde; normal ağ aktarımı bunu kendi çağırır:
packet = await world.chunk_async(0, 0)
# world.chunk() ışık cache'inde hazır veri varsa senkron çalışır.

# Ham düzenleme gelecekteki gönderimleri geçersiz kılar:
world.set_block(0, 64, 0, some_state_id)
# Bağlı oyuncular için block update yayınını da uygulama yapar; yalnız
# ışık yayını isteniyorsa sonrasında:
lighting.notify(world, ((0, 64, 0),))

# Aynı server'da sonradan açılan dünya açıkça bağlanır:
lighting.attach(other_world)
await lighting_handle.aclose()
```

Bu örnekte `server`, `other_world` ve `some_state_id` uygulamanın kendi
nesneleri/değerleridir. Gameplay modüllerinin normal blok yayınları ışığı
kendileri bildirir. `Server()` hizmeti otomatik kurmaz; demo kurar ve
`python run.py --no-lighting` ile kapatılabilir. Hizmet varken senkron
`world.chunk()` cache miss'te yanlış ışık döndürmek yerine async API ister.

Gerçek 26.1 state'lerinin zayıflatma/parlama değerleri ve karşılıklı yüz
örtüşmeleri kullanılır; collision kutusu ışık şekli sayılmaz. Su, yaprak,
yarım blok, yönlü merdiven ve lit/level gibi state özellikleri ortak compact
tablolardadır. 29.873 state için toplam 90.202 byte binary veri, 46 yüz ve
53 örüntü vardır. Bunlar geliştirme sırasında kurulu 26.1 blok kayıtlarından
derlenmiştir; Python sunucusu Java veya Minecraft process'i çalıştırmaz.

Işık hesabı merkez chunk ile sekiz komşusunu kullanır. Hesap, merkezdeki
ışığı etkileyebilecek hücrelerle sınırlıdır. Gökyüzü ışığı paketlenince
geçici tampon serbest bırakılır ve blok ışığı hesaplanır.
Bu veri kümesinde `has_skylight` End için açık, Nether için kapalıdır.
[Süre ve bellek ölçümlerini karşılaştırın](../BENCHMARK.md#0110-sonrası--işık-hesabı).

`WORLD_SURFACE`, `MOTION_BLOCKING` ve `MOTION_BLOCKING_NO_LEAVES` yükseklik
haritaları dolgulu `long` dizileriyle gönderilir. Her chunk bölümünün
başlığında blok sayısından hemen sonra `fluid count` alanı gelir.
İki alan da `short` türündedir.

Varsayılan sınırlar: 64 instance, 64 istek, 256 bekleyen çağrı, 2048 kirli
koordinat. Sonuç cache'i 256 KiB / 32 giriş, hazırlanmış veri cache'i
256 KiB / 64 girişle sınırlıdır. Aynı hedef istekleri birleşir. Kirli kuyruk
taşması sınırlı görüş taramasıyla onarılır; ACK'i gelmeyen chunk'a ışık
gönderilmez. Kaynak hesap/yayın sırasında değişirse eski sonuç bırakılır ve
güncel veri hesaplanır. İş bitince worker/timer kalmaz.

Normalizasyon, ışık ve async bölüm kodlama aralarında event loop'a kontrol
verir; generator/kopya/tek bölüm callback'i senkrondur. `work_ms` sert gecikme
garantisi değildir. Işığı değiştirmeyen state değişimlerinde gereksiz relight
atlanır; fizik veya dünya tick'i eklenmez.

Ham depolama ve ağ yayını ayrıdır. Gameplay yayınıyla chunk ACK'i arasındaki
blok değişiklikleri bağlantı başına geçici kuyrukta birleştirilir; ACK'den
sonra güncel dünya değerleri yollanır. Kuyruk yalnız gerektiğinde ayrılır ve
boşalınca bırakılır. `ServerConfig.pending_block_updates` varsayılan 512'dir;
sınırı aşan bağlantı sessiz veri kaybı yerine kapatılır. Kalıcı görüş koordinat
kümesi veya blok başına task eklenmez.

Worker hatası `lighting.worker_error` içinde görülür; kaynak/bütçe düzeltildikten
sonra `lighting.resume()` kalan işi yeniden dener. Native dünya light
engine/ticket/chunk fazları aynen taklit edilmez; çözüm sınırlı halo'yu
yeniden hesaplar. Gerçek GUI doğrulaması ve geniş vanilla oynanış kapsamı sürer.

```bash
python tools/benchmark_lighting.py --scene landscape --count 16
python tools/benchmark_lighting.py --scene landscape --count 4 --memory
```

İlk araç tüm ilk-gönderim ışık hattını ölçer; yalnız arazi üretimi değildir.
İkincisi tracemalloc tahsislerini ölçer; toplam RAM/oyuncu kapasitesi değildir.


## Arazi yüzeyi

`LandscapeGenerator` kıyı ve yamaçlara biyomla uyumlu taş çıkıntıları,
uygun kuru alanlara devrilmiş gövdeler ve kütük dipleri ekler. Kıyıda
andezit ve diyorit, çölde kumtaşı, bazı ormanlarda yosun ve karlı biyomda
kar örtüsü görülür. Gövdelerin yatay ekseni blok durumunda saklanır.

Seed 42’de kıyı kayasını `-5 64 -17` civarında, karlı arazideki yatay ladin
gövdesini `106 68 -208` civarında bulabilirsiniz. Dekorları kapatmak için
`python run.py --no-surface-details` veya
`LandscapeGenerator(seed=42, surface_details=False)` kullanın.

## Deniz tabanı

Sıcak okyanuslarda beş renk mercan, mercan yelpazeleri ve ışık veren
deniz hıyarları bulunur. Normal ve soğuk okyanuslarda kısa ve uzun deniz
çayırlarının arasından yosunlar yükselir. Soğuk suda daha sık yosun çıkar.
Nehir tabanında seyrek kısa deniz çayırı vardır. En üstteki su katmanı
üretim sırasında açık bırakılır.

Seed 42 ile `54 58 -47` yakınında deniz hıyarı, `-1152 55 -2048` yakınında
yosun bulunur. `--no-surface-details` su altı süslemesini de kapatır.
Mevcut dünyada kaydedilmiş veya değiştirilmiş chunk'lar ile yeni üretimin
sınırında bitki dağılımı farklı olabilir.

Oyuncu bir yosunu ortadan kırdığında alt kısmın ucu yenilenir, üstü suya
döner. Uzun deniz çayırının iki yarısı birlikte kalkar. Yosun dikmek için
kaynak su ve geçerli bir taban gerekir. Bu davranışlar isteğe bağlı blok
etkileşimleriyle çalışır. Mercanların kuruması ve tüm Vanilla büyüme ve
ganimet kuralları bu çalışmanın kapsamı dışındadır.

Aşağıdaki komut üretilen blokların üstten görünümünü PNG olarak yazar.
`--seabed` düz suyu gizler ve derinliğe göre yaklaşık renk uygular.
İstemcideki dokular ve ışıklandırma için gerçek oyunda kontrol gerekir.

```powershell
python tools/preview_terrain.py --seed 42 --x 0 --z -80 --size 128 --scale 4 --seabed --output reef.png
```

## Dünya sınırı

`python run.py --border-diameter 160` demoda doğma noktası çevresine
160 blok çapında bir sınır koyar. Java 26.1 istemcisi renkli kenarı ve
yakınlık uyarısını kendi görüntüler. Sunucu, kenardaki hareketi sınırlar
ve sınır dışındaki blok işlemlerini reddeder. İzleyici modunda oyuncu
kenarı geçebilir.

```python
from mcserver.modules.world_border import WorldBorderModule

border = WorldBorderModule()  # Oyuncu hasarı için kurulu VitalsModule verilebilir.
handle = server.install(border)
await border.configure(world, center=(0.5, 0.5), diameter=160)
await border.configure(world, diameter=80, duration_ticks=20 * 30)
print(border.size(world))  # Güncel çap ve kalan tik
```

`warning_blocks` ve `warning_ticks` görsel uyarıyı ayarlar.
`damage_buffer` ve `damage_per_block` kurulu yaşam modülüyle kullanılır.
`await border.clear(world)` ilgili dünyayı varsayılan sınıra döndürür.
