# Geliştirici rehberi

[VoidMC](../README.md) · [Oynanış](gameplay.md) · [Dünya](world.md)

[Kurulum](#hemen-çalıştır) · [Sunucu](#kendi-sunucunu-yaz) · [Olaylar](#olaylar) · [Modüller](#modül-yazma) · [Generator](#generator-yazma) · [Blok deposu](#blok-okuma-ve-değiştirme) · [Kaynak sınırları](#kaynak-sınırları)

## Hemen çalıştır

Proje kökünde Python 3.15 veya üstüyle çalışın. Demo için ek paket kurulumu gerekmez.

```bash
python run.py --host 127.0.0.1
```

Minecraft Java 26.1 ile `localhost:25565` adresine bağlanın. Terminalde `Ctrl+C` ile durdurabilirsiniz. Demo çevrimdışı çalışır. Komut satırından ayar dosyası olmadan başlatıldığında yerel oyuncuya otomatik yönetici yetkisi verilebilir. Bunu kapatmak için `--no-auto-op-local` kullanın.

### Ayarları dosyada tutma

```bash
python run.py --init-config voidmc.toml
python run.py --config voidmc.toml --host 127.0.0.1
```

İlk komut yeni bir dosya oluşturur ve mevcut dosyanın üzerine yazmaz.
İkinci komut dosyayı okur. Açıkça verilen komut satırı ayarları önceliklidir.
Dosya adı tek başına otomatik yüklemeyi etkinleştirmez.

| Amaç | Komuta eklenecek seçenek |
| --- | --- |
| Survival ve gece başlangıcı | `--gamemode 0 --time 18000` |
| Saati ilerletmek | `--real-time` |
| Dünya ve oyuncu kayıtlarını açmak | `--save-dir world-data` |
| Başlangıca yakın örnek portallar kurmak | `--demo-portals` |
| Sade bir platform denemek | `--world platform --no-nether --no-end` |
| Üretim yükünü azaltmak | `--view-distance 4 --no-structures` |
| Ayrıntılı tanılama | `--log-level DEBUG --log-dir logs` |

Tüm seçenekleri `python run.py --help` ile listeleyin.
Varsayılan görüş üst sınırı 8 chunk’tır. İstemci ayarı da en az 8 ise başlangıç alanı 17 × 17 olur. Yarıçap 4 ile bu alan 9 × 9 olur.

## Kendi sunucunu yaz

```python
import asyncio
from mcserver import Server, ServerConfig, PlatformGenerator
from mcserver.modules.chat import ChatModule

server = Server(ServerConfig(host="127.0.0.1", view_distance=4))
lobby = server.create_instance("lobby", PlatformGenerator(radius=8))
server.default_instance = lobby
server.install(ChatModule())  # isteğe bağlı

asyncio.run(server.run())
```

Proje kökünde bu kod doğrudan çalışır. Başka bir projeden kütüphane olarak kullanmak için bu klasörde `python -m pip install -e .` çalıştırılabilir; pip/build aracı kurulum aşamasına aittir, sunucunun çalışma zamanı bağımlılığı yoktur.

Çalışan örnekler:

```bash
python -m examples.custom_server
python -m examples.two_instances
```

## Olaylar

`server.events.on(EventType, callback)` bir kaldırma fonksiyonu döndürür. Callback normal veya `async` olabilir. Callback'ler varsayılan olarak kayıt sırasında, aynı event loop üzerinde çalışır; `priority` verilirse küçük değer önce çalışır, eşit öncelikte kayıt sırası korunur; abonelik yoksa özellikle hareket ve paket hook'ları için event nesnesi oluşturulmaz.

| Olay | Kullanım |
| --- | --- |
| `PlayerLoginEvent` | `instance`, `spawn`, `game_mode` seç; `cancelled` ve `reason` ile girişi reddet |
| `PlayerJoinEvent` | Giriş paketleri gönderilmiş oyuncuya mesaj/uygulama davranışı ekle; chunk yüklemesi henüz sürebilir |
| `PlayerLeaveEvent` | Oyuncunun uygulama verisini temizle |
| `PlayerMoveEvent` | Hareketi iptal et veya hedef konumu değiştir |
| `PlayerPositionEvent` | Kabul edilip uygulanmış konum/rotasyon/zemin değişimini izle; teleport bilgisi `teleported` |
| `PlayerViewEvent` | Görüş geçişi veya chunk batch ACK sonrası `player.has_chunk(cx, cz)` sorgula |
| `PlayerSettingsEvent` | Uygulanan istemci ayarlarını izle |
| `PlayerEquipmentEvent` | İsteğe bağlı modülden canonical el/zırh tuple'ı |
| `PlayerFlightEvent` | İsteğe bağlı uçuş durum bildirimi; fizik/anti-cheat sağlamaz |
| `ChatEvent` | Mesajı işle, değiştir veya iptal et |
| `CommandEvent` | Kendi komutlarını işle; komut ağacı henüz sağlanmıyor |
| `PacketReceiveEvent` | Çözülmüş bir paketi çekirdekten önce incele/iptal et |
| `RawPacketEvent` | Decoder'ı uygulanmamış paketi `connection.state`, `packet_id`, `body` ile işle |

```python
from mcserver import PlayerLoginEvent, PlayerMoveEvent

arena = server.create_instance("arena", PlatformGenerator(radius=16))

def choose_instance(event):
    if event.player.username.startswith("A"):
        event.instance = arena
        event.spawn = (0.5, 70.0, 0.5)

server.events.on(PlayerLoginEvent, choose_instance)
```

`RawPacketEvent` içinde işlemi tamamlayınca `event.handled = True` yapın. Paket ID'leri duruma göre farklıdır; tek başına ID ile karar vermeyin. Daha yapısal bir decoder eklemek için mevcut `protocol.packet.register` ve `Packet.read()` API'si kullanılabilir, ardından `PacketReceiveEvent` ile yakalanabilir.

## Modül yazma

Modül keşfi, otomatik import veya dosya taraması yoktur. Uygulama modülü açıkça kurar:

```python
from mcserver import PlayerJoinEvent

class GreetingModule:
    def setup(self, context):
        async def greet(event):
            await event.player.send_message("Merhaba!")
        context.on(PlayerJoinEvent, greet)

handle = server.install(GreetingModule())
# handle.uninstall()  # bu modülün olay aboneliklerini kaldırır
```

`setup` senkron olmalıdır; async işler olay callback'lerinde yapılır. `context.on()` ile kurulan abonelikler modül kaldırılırken temizlenir; setup hata verirse kayıtlar geri alınır. Modülün kendi açtığı dosya/görevlerin ömrünü uygulama yönetir.

`ChatModule` sohbeti yalnızca aynı instance'a yayınlar. Sohbet filtresini bu modülden **önce** kaydedin; callback sırası belirleyicidir. `server.broadcast_message()` açıkça tüm instance'lara mesaj gönderir.

## Generator yazma

Generator `generate(cx, cz, encoder)` içinde yeni bir `ChunkBlocks` döndürür; boş chunk için `None` kullanılabilir. Eski immutable section `bytes` çıktıları da desteklenir.

```python
from mcserver import ChunkBlocks

class MyGenerator:
    def generate(self, cx, cz, encoder):
        if (cx, cz) != (0, 0):
            return None
        chunk = ChunkBlocks(encoder.min_y, encoder.height)
        chunk.set_block(0, 63, 0, 1)  # yerel x/z, dünya y, 26.1 taş state ID
        return chunk
```

İsteğe bağlı `get_block(x, y, z, encoder)` generator metodu dünya koordinatında `generate()` ile aynı state'i döndürmelidir. Düzenlenmiş veya önbelleğe alınmış görüntü varsa bu metot kullanılmaz. `EmptyGenerator`, `PlatformGenerator` ve `LandscapeGenerator` bu yolu sağlar: birkaç blok sorgusu için bütün chunk üretilmez. Native blok okuması da ağda gönderim gerekene kadar section kodlamaz. Generator ayarını değiştirince eski görüntüler için `invalidate()` çağrılmalıdır.

Özel generator’ın senkron çağrısı olay döngüsünde çalışabilir. Ağır hesapları ve disk okumalarını önceden hazırlayın. Yerleşik üreticiler toplu aktarımlarda [işçi havuzlarını](../ARCHITECTURE.md#kaynak-kullanımı) kullanabilir. Bir generator çıktısı ilk düzenlemede chunk düzeyinde kopyalanır; başka chunk/instance'a ait şablon değiştirilmez.

## Blok okuma ve değiştirme

```python
state = lobby.get_block(-1, 63, -1)  # dünya koordinatları, int state ID
changed = lobby.set_block(-1, 63, -1, 1)  # değiştiyse True, aynıysa False
lobby.set_block(-1, 63, -1, 0)  # hava
lobby.set_block(0, 63, 0, 86, fluid=True)  # 26.1 su state ID; sıvı bilgisi açık
```

- Koordinatlar tam sayı olmalı; y dimension sınırlarının dışındaysa `ValueError` oluşur. Negatif x/z desteklenir. State aralığı 26.1 verisinden doğrulanan 0–29872'dir.
- Sıvı ve waterlogged state'ler için `fluid=True` verilmelidir. Varsayılan `False` kuru blok anlamındadır; framework state ID'den sıvı davranışı çıkarmaz. Bu bilgi generator ve uygulamanın sorumluluğudur.
- Boş section örtüktür. Tek değerli section'da blok dizisi yoktur; karışık section 1/2/4/8/16 bit palette indeksleri kullanır. Son blok hava yapılınca section kaldırılır. Bölüm tek değere dönünce indeks dizisi bırakılır. Palette boş slotları yeniden kullanılır.
- İlk düzenleme generator chunk'ının o andaki tam görüntüsünü tutar. Sonraki generator değişiklikleri bu chunk'ı etkilemez. Düzenlenmemiş chunk'lar sınırlı önbellekten atılabilir ve yeniden üretilir.
- `invalidate(cx, cz)` / `invalidate()` yalnızca üretilmiş veri önbelleğini temizler; düzenlemeleri korur. `reset_blocks(cx, cz)` / `reset_blocks()` düzenlemeleri **siler** ve generator'a döner. `modified_chunk_count` düzenlenmiş chunk sayısını verir.
- `ServerConfig(block_store_chunks=1024)` instance başına düzenlenmiş chunk sınırıdır. Yeni bir chunk düzenlemesi sınırı aşarsa `MemoryError` oluşur; eski düzenlemeler sessizce atılmaz. `0` düzenlemeyi kapatır. Bu bir byte/RAM sınırı değildir.
- `set_block` senkrondur ve sunucunun event loop'unda kullanılmalıdır. Sonraki chunk gönderimleri yeni içeriği taşır; zaten yüklenmiş istemci chunk'larına canlı güncelleme gönderilmez.

Birden fazla hücre tek işlemde değiştirilebilir:

```python
changed = lobby.set_blocks(
    [(-1, 63, -1, 1, False), (0, 63, -1, 1, False)],
    expected={(-1, 63, -1): 0, (0, 63, -1): 0},
)
```

`set_blocks` en çok 64 `(x, y, z, state, fluid)` kaydı alır; son tekrar kazanır. En çok 512 konumlu `expected` okunan state'leri kontrol eder. Uyumsuzlukta `False` döner ve hiçbir hücre yazılmaz. Hatalı veri, düzenlenmiş chunk sınırı veya legacy sıvı düzenleme hatasında da tüm işlem korunur. Aynı değerleri yazmak `False` döner. Değişen chunk'lar birer kez kopyalanır; tüm hazırlık bitince commit ve cache invalidation birlikte yapılır. Bu API de olay veya ağ yayını üretmez.

`ChunkBlocks.fill_section(section_index, state, fluid=False)` dimension'ın en altından başlayan bir bölümün tamamını tek değer yapar. Generator için toplu doldurma yoludur. Generator'ın kendi hazırladığı nesnede yapılan değişiklikler instance için yine `invalidate` gerektirir; en güvenli sözleşme her üretimde yeni nesne döndürmektir.

Encoder ağda tek değer, 4–8 bit yerel palette ve 256'dan çok state için 15 bit global palette üretir. 26.1 `block count` ardından `fluid count` short alanları korunur. Boş veri paylaşılır. Biyom/ışık simülasyonu eklenmez.

Eski `encoder.encode_blocks(blocks, fluid_counts=...)` yardımcısı korunur. Legacy `bytes` içindeki biyomlar ve sıvı toplamları taşınır. Yalnızca toplam sıvı sayısını içeren legacy **ıslak section** üzerinde tek blok düzenlemesi `ValueError` verir: sıvının konumu bilinmediğinden sayı tahmin edilmez. Böyle generator'lar per-block `fluid` bilgili `ChunkBlocks` çıktısına geçirilmelidir. Kuru section'lar düzenlenebilir.

## Oyun sırasında görüş ve simülasyon

Açık sunucuda sınırları değiştirmek için iki asenkron metodu kullanın.

```python
await server.set_view_distance(8)
await server.set_simulation_distance(4)
```

Sunucu görüş sınırını tüm oyunculara bildirir. Görüş ayarı 5 olan oyuncu
bu örnekte 5 chunk yarıçapında veri alır. Ayarını 12'ye yükseltirse
yarıçap 8 olur. Bir grup yoldayken oyuncu görüşünü daraltırsa sunucu
önce o grubun onayını bekler. Sonra görünümden çıkan chunk'ları kaldırır.

Kendi modülünüzde `ServerDistancesChangedEvent` olayına abone
olabilirsiniz. `event.active_radius` iki sunucu sınırının küçüğüdür.
Oyuncunun bir chunk'ı aldığını ayrıca `player.has_chunk(cx, cz)`
ile kontrol edin. Yalnızca oyuncunun kişisel ayarı değiştiğinde
`PlayerSettingsEvent` yayımlanır. Huni, doğal büyüme, yağış ve yıldırım
modülleri sunucu mesafeleri değiştiğinde zamanlamalarını yeniler.

## Kaynak sınırları

| Ayar | Varsayılan | Kapsam |
| --- | --- | --- |
| `view_distance` | 8 | Görüş yarıçapı üst sınırı (2–32 chunk) |
| `simulation_distance` | 5 | Simülasyon yarıçapı (1–32 chunk) |
| `worker_cores` | 4 | `--cores 1` ile tüm özel işçi havuzları kapanır |
| `chunk_workers` / `network_workers` / `physics_workers` | 2 / 1 / 1 | Chunk ve ışık, sıkıştırma, fizik |
| `chunk_prefetch_batches` | 2 | Gönderilecek grubun önünde hazırlanan ek grup sayısı (0–8) |
| `chunk_batch_size` | 16 | Onay bekleyen tek grubun üst sınırı. Merkez değişirken en fazla 4 chunk gönderilir |
| `block_store_chunks` | 1024 | Instance başına düzenlenmiş chunk üst sınırı; veri atılmaz, aşım hata verir |
| `chunk_cache_bytes` | 16 MiB | Her instance'ın kodlanmış veri + native blok görüntüsü önbelleği |
| `chunk_cache_entries` | 1024 | Aynı önbelleğin giriş sayısı üst sınırı |
| `frame_cache_bytes` | 16 MiB | Sunucu genelindeki ortak chunk paket çerçeveleri; anahtarda tutulan veri de bütçeye dahil edilir |
| `frame_cache_entries` | 1024 | Aynı çerçeve önbelleğinin giriş sayısı üst sınırı |
| `compression_level` | 1 | Daha az CPU karşılığında daha büyük sıkıştırılmış çıktı olabilir |
| `write_timeout` | 10 saniye | Yavaş istemciye yazarken bekleme sınırı |
| `log_dir` | `None` | Varsayılan dosya log'u yok |

Byte bütçesi toplam işlem RAM sınırı değildir. Python nesneleri, socket buffer'ları, registry verisi ve kullanıcı modülleri ayrıca bellek tüketir. Instance sayısı arttıkça instance önbellek bütçeleri de toplanır. İki cache'in byte sınırı `0` yapılabilir. Boş chunk'lar için koordinat başına cache girişi oluşturulmaz.

### Hızlı uçuş ve bağlantı tanılama

Görüş merkezi değiştiğinde sunucu yarım saniye boyunca en fazla dört chunk’lık
gruplar kullanır. Merkez tekrar değişirse süre yeniden başlar. Bu sırada istemci
onayı beklenirken en fazla bir sonraki grup hazırlanır. `--chunk-prefetch 0`
bu hazırlığı kapatır. Hazırlık sırasında bir blok değişirse sunucu paketi
göndermeden önce dünya ve ışık verilerinin güncelliğini kontrol eder.
Önceki merkeze göre hazırlanmış gruptan hâlâ görüşte kalan chunk’lar gönderilir.
Aktarım bitmeden bir sonraki merkeze geçilirse önce oyuncunun bulunduğu chunk,
ardından hareket yönündeki yakın komşular yüklenir. Uzak ışınlanmada bu öncelik uygulanmaz.
İstemci onayı gelmeden `player.has_chunk` bunları yüklenmiş saymaz.

Yerel oyunda daha fazla işlemci kullanmak için `python run.py --host 127.0.0.1 --cores 6 --chunk-workers 4`
ile deneyebilirsiniz. Ek işçiler kendi Python yorumlayıcılarını ve önbelleklerini kullanır.
[Uçuş ölçümü](../BENCHMARK.md#seyirci-uçuşu) gerçek TCP üzerinden hız ve bekleme sürelerini raporlar.

Demo ayarlarında canlı, eşya, deneyim, sağlık, üretim ve HUD güncellemeleri yazma sırasını
en fazla bir saniye bekler. `write_timeout` daha kısaysa o sınır kullanılır.
Bir modül bağlantıyı doğrudan kapatırsa `PLAY bağlantısı kapatıldı` satırı
modül adını, kod konumunu, varsa hata türünü ve chunk onayı beklenip beklenmediğini gösterir.

## Test ve ölçüm

```bash
python -m unittest discover -s tests -v
python tools/benchmark_memory.py --count 1000 --radius 8
python -m tools.benchmark_view_plans
python tools/benchmark_redstone_dust.py
python tools/benchmark_signs.py
python tools/benchmark_double_chests.py
```

Bir olay alanını veya servis metodunu değiştirdiğinizde
`python -m unittest discover -s tests -p test_module_contracts.py -v` ile modülleri hızlıca tarayabilirsiniz.
Bu test, demo sunucusuna kaydedilen dinleyicilerin kullandığı alanları ve tanıyabildiği servis
çağrılarını gerçek tanımlarla karşılaştırır. Dinamik çağrılar ve oyun içi davranışlar için
tam test paketini de çalıştırın.

Demo çalışırken ayrı bir terminalde TCP istemcisini başlatabilirsiniz.

```bash
python tools/fake_client.py
```

Fake client demo sohbetini bekler; `--no-chat` ile bu testin sohbet kısmı geçmez. Görüş alanı, batch ACK, compression açık/kapalı, instance sohbet izolasyonu, hareket iptali, kapanış temizliği, cache sınırları, fluid count ve ham paket hook'ları test edilir.

## Kaydedilen dünyalar ve uyumluluk

Demo kayıt dizini belirtilmedikçe bellekte çalışır. `--save-dir` ile açılan [kayıt modülü](../mcserver/modules/persistence.py) düzenlenen chunk’ları ve desteklenen oyuncu verilerini saklar. Yeniden açarken aynı seed ve dünya ayarlarını kullanın. Yeni sürüm denemeden önce dizini yedekleyin.

Oyuncular [dünyalar arasında aktarılabilir](gameplay.md#dünyalar-arası-geçiş-ve-nether-portalı). Hedef protokol 775’tir. [Desteklenen davranışları ve eksikleri inceleyin](../GAMEPLAY_ROADMAP.md).
