# Geliştirici rehberi

[VoidMC](../README.md) · [Oynanış](gameplay.md) · [Dünya](world.md)

Kurulum ve temel API için [Hemen çalıştır](#hemen-çalıştır),
[Kendi sunucunu yaz](#kendi-sunucunu-yaz) ve [Olaylar](#olaylar)
bölümlerine bakın.

Çekirdek protokolü, bağlantıyı, oyuncu oturumunu ve chunk aktarımını yönetir. Instance, generator ve modüller uygulama tarafından seçilir. Survival simülasyonu, mob, redstone veya otomatik bir oyun tick döngüsü çalıştırılmaz. Çalışma zamanı yalnızca Python standart kütüphanesini kullanır. Güncel geliştirme ve test hedefi Python 3.15’tir.

Bu sürüm framework temelidir. Tam Minecraft davranışı veya Minestom'un API/performans eşdeğerliği iddia etmez. Ayrıntılar: [mimari hedefi](../ARCHITECTURE.md), [ölçüm yöntemi ve sonuçları](../BENCHMARK.md).

Güncel dünya desteği on bir biyomlu hızlı araziyi, değiştirilebilir blok ve biyom
deposunu ve isteğe bağlı fiziksel ışık ile heightmap üretimini içerir. Aşama notlarındaki eski
test sayıları tarihseldir; en son doğrulama ve ölçüm kapsamı BENCHMARK.md'nin son
bölümündedir. Seed 42'nin gölü, ağaçları ve yüzey ışığı gerçek 26.1 istemcisinde görüntülendi.

## Hemen çalıştır

```bash
python run.py
```

Minecraft Java **26.1**, protokol **775**, adres `localhost:25565`. Chunk section başlığındaki `fluid count` alanı korunur. 19 Kasım'da kurulu vanilla 26.1 istemcisinde giriş, arazi, hotbar ve demo zombisi görüldü. Kıyıdaki yeni doğma noktası Python ve TCP ile doğrulandı. Su akışı ve survival etkileşimlerinin görsel kontrolü daha sonra yapılacak.

Demo ve survival örneği, açılışta yakın çevrede su seviyesinin üstünde sağlam zemin ve iki blok boşluk arar. Seed 42'de oyuncu göl kıyısında başlar. `terrain.find_dry_spawn(instance.encoder, x, z, radius=64)` aynı aramayı uygulamaya sunar. Uygun sütun bulunamazsa `None` döner. Örnekler bu durumda `terrain.spawn()` konumunu kullanır.

`run.py` örnek uygulamadır: süslü/hızlı araziyi, creative ve temel survival oynanışını, ortak envanteri, 2×2/çalışma masası crafting ve tarif kitabını, isteğe bağlı container ve furnace/blast furnace/smoker ekranlarını, eşya entity/toplama, sağlık/ölüm/respawn, yeme/içme, açlık/yenilenme, etkiler ve yakın dövüş modüllerini, saldırılabilir hedefleri, zombi fizik/takip/saldırı ve doğal doğma politikasını, su akışını, oyuncu görünürlüğünü/Tab listesini, sohbeti ve karşılama modülünü açıkça kurar. `Server()` bunları kendiliğinden kurmaz.

```bash
python run.py --seed 42
python run.py --no-containers  # sandık/varil ve container ekranlarını kapat
python run.py --no-items  # yerde eşya, atma ve toplama modülünü kapat
python run.py --no-vitals  # sağlık/ölüm/respawn, XP ve yakın dövüşü kapat
python run.py --no-experience  # XP kürelerini/fırın XP ödülünü kapat
python run.py --gamemode 0 --keep-inventory  # ölünce envanteri ve deneyimi koru
python run.py --no-death-drops  # ölümde eşya ve XP aktaran modülü kapat
python run.py --no-food  # yeme/içme politikasını kapat
python run.py --no-metabolism  # açlık tüketimi ve doğal yenilenmeyi kapat
python run.py --no-player-motion  # oyuncu blok çarpışması/zemin/düşme politikasını kapat
python run.py --no-enchantments  # Protection/Feather Falling zırh politikasını kapat
python run.py --no-armor  # yeni canonical zırh indirimi/aşınması politikasını kapat
python run.py --no-effects  # durum etkileri ve etki gerektiren yiyecek/içecekleri kapat
python run.py --no-combat  # oyuncu ve entity yakın dövüşünü kapat
python run.py --no-entities  # demo hedefini ve /spawn komutlarını kapat
python run.py --no-entity-physics  # hedefi koruyup yaratık fiziğini kapat
python run.py --no-ai  # zombi takip/saldırı ve ona bağlı doğal doğmayı kapat
python run.py --no-spawning  # AI açıkken yalnız doğal doğmayı kapat
python run.py --gamemode 0 --time 18000  # donuk gece, survival, doğal zombi doğması
python run.py --real-time  # istemci ve sunucuda birlikte ilerleyen saat
python run.py --no-fluids  # su ve lav akışını kapat
python run.py --no-lava    # yalnız su akışını çalıştır
python run.py --gamemode 0  # boş survival envanteri, süreli kırma/loot ve eşya tüketimi
python run.py --no-survival  # envanteri koruyup survival blok davranışını kapat
python run.py --no-crafting  # player/workbench crafting modülünü kapat
python run.py --no-processing  # furnace/blast furnace/smoker modülünü kapat
python run.py --no-inventory  # envanter ve ona bağlı creative/survival/crafting/eşya/container modüllerini kapat
python run.py --world platform --no-creative --no-visibility  # önceki küçük platform demosu
python run.py --world empty --no-creative
```

```bash
python run.py --no-platform --no-chat --no-welcome
python run.py --view-distance 8 --batch-size 8
python run.py --chunk-cache-kib 0 --frame-cache-kib 0
python run.py --log-level DEBUG --log-dir logs --file-log-level TRACE
python run.py --help
```

Varsayılan görüş mesafesi 4 chunk'tır: başlangıçta 81 chunk. Eski 8 chunk ayarı 289 chunk gönderiyordu. Birebir karşılaştırma için `--view-distance 8` kullanın.

## Kendi sunucunu yaz

```python
import asyncio
from mcserver import Server, ServerConfig, PlatformGenerator
from mcserver.modules.chat import ChatModule

server = Server(ServerConfig(view_distance=4))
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

Generator event loop üzerinde senkron çalışır; pahalı CPU/disk işi önceden hazırlanmalıdır. Yeni thread, task veya global tick eklenmez. Bir generator çıktısı ilk düzenlemede chunk düzeyinde kopyalanır; başka chunk/instance'a ait şablon değiştirilmez.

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

## Kaynak sınırları

| Ayar | Varsayılan | Kapsam |
| --- | --- | --- |
| `view_distance` | 4 | Oyuncuya gönderilecek görüş alanı; 2–32 |
| `chunk_batch_size` | 16 | Bir defada gönderilen chunk sayısı; sonraki grup için istemci onayı beklenir |
| `block_store_chunks` | 1024 | Instance başına düzenlenmiş chunk üst sınırı; veri atılmaz, aşım hata verir |
| `chunk_cache_bytes` | 128 KiB | Her instance'ın kodlanmış veri + native blok görüntüsü önbelleği |
| `chunk_cache_entries` | 128 | Aynı önbelleğin giriş sayısı üst sınırı |
| `frame_cache_bytes` | 256 KiB | Sunucu genelindeki ortak chunk paket çerçeveleri; anahtarda tutulan veri de bütçeye dahil edilir |
| `frame_cache_entries` | 128 | Aynı çerçeve önbelleğinin giriş sayısı üst sınırı |
| `compression_level` | 1 | Daha az CPU karşılığında daha büyük sıkıştırılmış çıktı olabilir |
| `write_timeout` | 10 saniye | Yavaş istemciye yazarken bekleme sınırı |
| `log_dir` | `None` | Varsayılan dosya log'u yok |

Byte bütçesi toplam işlem RAM sınırı değildir. Python nesneleri, socket buffer'ları, registry verisi ve kullanıcı modülleri ayrıca bellek tüketir. Instance sayısı arttıkça instance önbellek bütçeleri de toplanır. İki cache'in byte sınırı `0` yapılabilir. Boş chunk'lar için koordinat başına cache girişi oluşturulmaz.

## Test ve ölçüm

```bash
python -m unittest discover -s tests -v
python tools/benchmark_memory.py --count 1000 --radius 8
python tools/benchmark_redstone_dust.py
python tools/benchmark_signs.py
python tools/benchmark_double_chests.py
```

Demo çalışırken ayrı terminalde:

```bash
python tools/fake_client.py
```

Fake client demo sohbetini bekler; `--no-chat` ile bu testin sohbet kısmı geçmez. Görüş alanı, batch ACK, compression açık/kapalı, instance sohbet izolasyonu, hareket iptali, kapanış temizliği, cache sınırları, fluid count ve ham paket hook'ları test edilir.

## Mevcut sınır

Bu sürümde creative envanter, yaygın placement ve blok kullanım kuralları isteğe bağlı modülle bulunur. Oyuncu görünürlüğü ve instance içi Tab listesi de ayrı modülle bulunur. Tam survival simülasyonu, tam item bileşenleri, canlı instance değiştirme, disk üzerinde dünya kaydı, vanilla fizik ve Mojang online-mode doğrulaması henüz yoktur. Birden fazla instance giriş sırasında seçilebilir; oyuncu grupları ve modül sohbetleri ayrıdır. Paket tabloları 26.1 içindir; sadece sürüm adını değiştirerek farklı protokoller desteklenmez.
