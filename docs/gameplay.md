# Oynanış modülleri

[VoidMC](../README.md) · [Geliştirici rehberi](developer-guide.md) · [Dünya](world.md)

Bu rehberdeki örnekler `server` ve `instance` nesnelerinin hazır olduğunu varsayar. Kurulum için [kendi sunucunuzu oluşturun](developer-guide.md#kendi-sunucunu-yaz) veya [demo profilindeki sırayı](../mcserver/presets.py) izleyin.

| Konu | Bölümler |
| --- | --- |
| Oyuncu | [Görünürlük](#oyuncu-görünürlüğü-ve-tab) · [Konum çubuğu](#oyuncu-konum-çubuğu) · [Oyun kuralları](#oyun-kuralları) · [İstatistikler](#oyuncu-istatistikleri) |
| Bloklar | [Creative](#creative-oynanış-ve-hızlı-dünya) · [Survival](#ortak-envanter-ve-temel-survival) · [Su akışı](#saldırılabilir-entity-ve-su-akışı) · [Tabelalar](#tabelalar) |
| Eşyalar | [Depolar](#container-ekranları-ve-ortak-depolar) · [Crafting](#oyuncu-crafting-alanı-ve-çalışma-masası) · [Fırın](#fırın-yüksek-fırın-ve-tütsüleyici) · [XP](#xp-küreleri-ve-fırın-ödülleri) |
| Hayatta kalma | [Sağlık ve ölüm](#sağlık-ölüm-yeniden-doğma-ve-yakın-dövüş) · [Uyku](#yatak-uyku-ve-doğma-noktası) · [Çapa](#yeniden-doğma-çapası) · [Balıkçılık](#balık-avlama) |
| Mekanizmalar | [Redstone](#temel-redstone) · [Piston](#piston) · [Huni](#huni) · [TNT](#tnt) |
| Canlılar | [Çiftlik hayvanları](#doğal-çiftlik-hayvanları) · [Arılar](#arılar-ve-bal-hasadı) · [Düşmanlar](#doğal-düşman-doğması-ışık-sorgusu-ve-dünya-saati) · [Savaş](#ateş-savunma-ve-saldırı) |
| Doğal yaşam | [Yapılar ve spawner’lar](#yapı-canlıları-ve-spawnerlar) · [Kaplumbağalar](#kaplumbağalar-ve-yavrular) · [Canlıların değiştirdiği bloklar](#canlıların-değiştirdiği-bloklar) |
| Yolculuk | [Nether](#dünyalar-arası-geçiş-ve-nether-portalı) · [Ender Gözü](#ender-gözü) · [End portalı](#end-portalı) · [Geçitler](#end-geçitleri) · [Araçlar](#tekne-sal-ve-vagonlar) |

## Creative oynanış ve hızlı dünya

```python
from mcserver import LandscapeGenerator
from mcserver.modules.creative import CreativeModule

terrain = LandscapeGenerator(seed=42)
lobby = server.create_instance("landscape", terrain, spawn=terrain.spawn())
server.default_instance = lobby
server.install(CreativeModule())
```

`LandscapeGenerator` tepeler, sığ sular, mağaralar, cevher damarları ve
bitki örtüsü üretir. Ağaç taçları komşu chunk'a taşar. Seed ve koordinat
çıktıyı belirler. Boş gökyüzü ve tek değerli yeraltı bölümleri blok blok
doldurulmaz. Geçiş bölümlerinde `ChunkBlocks.set_section` toplu yazımı
kullanılır. Ayrıntılar [Hafif arazi](world.md#hafif-arazi-ve-değiştirilebilir-biyomlar)
bölümündedir.

`CreativeModule` yalnızca game_mode=1 oyuncularında çalışır:

- 46 slotlu oyuncu envanteri; başlangıç hotbar'ında yapı malzemeleri.
- Slot seçme, creative item seçimi, orta tuşla blok alma, offhand değişimi.
- Pickup/split/merge, shift taşıma, sayı tuşu, clone, throw, left/right/middle drag, double-click toplama. İstemcinin hash tahminleri doğrulanmış içerik yerine kullanılmaz; sunucu envanteri yetkilidir. Eski state ID talepleri tam içerikle düzeltilir.
- Creative anında kırma, yön/axis/half seçimi, slab birleşimi, stairs köşeleri, waterlogged state, kapı/yatak ve seçili çift bitkiler; dimension/görüş/erişim ve gerçek collision kutularıyla oyuncu gövdesi denetimi; 26.1 sequence ACK ve prediction düzeltmesi.
- Ahşap/bakır kapı, trapdoor, fence gate ve lever kullanımı. Destek kaybeden yaygın duvar/zemin eklentileri için sınırlı komşu güncellemesi. Bucket ile su/lava kaynak ve powder snow alma/koyma; slab gibi taşıyıcılara su ekleme/çıkarma.
- Değişiklik aynı instance ve ACK alınmış görüş alanındaki oyunculara tek hücre için `block_change`, aynı section içindeki grup için `multi_block_change` ile gönderilir. Client'ta zaten yüklü blok güncellenir. Bu yalnızca modülün işlediği etkileşimler içindir; doğrudan senkron `Instance.set_block` otomatik network yayını yapmaz.
- `BlockBreakEvent` ve `BlockPlaceEvent` hedef hücrelerde iptal edilebilir. Yerleştirme olayının `state` alanı değiştirilebilir. `BlockInteractEvent` son planı `(konum, eski_state, yeni_state)` girdileriyle sunar. `bucket_evaporate` ve kabul edilen değişimsiz kova kullanımları boş bir `changes` taşır ve iptal edilebilir. Callback sırasında okunan blok veya tutulan kova değişirse eski plan reddedilir.

Su ve lav kovaları hedefi bulmak için 26.1 blok dış hatlarını kullanır. Su
uygun taşıyıcıya dolar. Çömelirken komşu hedef denenir. Su alabilen mum ve
kamp ateşleri söner. Nether'da su geçerli bir hedefte buharlaşır. Survival'da
elde boş kova kalır, Creative'de dolu kova korunur. Su akışı modülü kurulmasa
da bu davranış çalışır. Kova sesi 16 blok içindeki diğer oyunculara gider.
Sönme sesi yakındaki kullanana da gider. Buharı oyuncunun istemcisi çizer.

`CreativeModule(rules=False)` gelişmiş block rules ve collision metadata'sını yüklemeden önceki basit tek blok davranışını seçer. Varsayılan `CreativeModule()` bu kuralları kurar; çıplak `Server` hiçbirini kurmaz. `interaction_data()` isteğe bağlı state/property yardımcısıdır: `data.by_name['oak_slab'].state(type='top', waterlogged=True)` diğer özellikleri koruyarak hedef 26.1 ID'sini üretir.

Kazana sağ tıklayarak su, lav ve toz kar eklenebilir. Boş kova, dolu kazandan
sıvıyı alır. Cam şişeyle su bir kat azalır, su şişesiyle bir kat artar.
Nether'da kazandaki su tutulur. Kazanın üstünde su varsa lav ve toz kar
kovası elde kalır. Bunlar Survival ve Creative'in blok etkileşimi açıkken
iki elle de kullanılabilir. `BlockInteractEvent` işlemi `cauldron` adıyla
bildirir. Kazan sesi, kullanan dahil 16 blok içindeki aynı dünya oyuncularına gider.

Su şişesi `inventory.item('potion', potion='water')` ile oluşturulabilir.
`ItemStack.is_potion('water')` yerel 26.1 eşlemesini kullanır. Renk veya
özel ad suyu değiştirmez. Ek efekt taşıyan şişe kazana su olarak dökülmez.

Kazanların [yağışla dolması](world.md#kar-buz-ve-kazanlar) hava durumu modüllerine bağlıdır. Damlataş, kalan sıvı
kuralları ve kırılgan hedeflerin doğrudan kova kullanımındaki ganimeti
[GAMEPLAY_ROADMAP.md](../GAMEPLAY_ROADMAP.md) içinde izlenir. Creative'de boş
kova korunur ve envanterde yoksa dolu kova eklenir. Yer yoksa isteğe bağlı
eşya modülü taşmayı yere bırakır. Rezervasyon başarısızsa eski kova ve dünya
durumu korunur. Creative throw/close-cursor ve toplama aynı eşya modülüne
bağlanır. Survival kırma süresi ve tüketim, crafting, sağlık ve temel PvP
kendi modüllerinde ele alınır.

Modüller `context.add_cleanup(callback)` ile senkron kaynak temizliği kaydedebilir. Kendi sağlayıcısını kuran CreativeModule kaldırılınca envanterleri bırakılır. Paylaşılan sağlayıcı kullanıldığında yalnızca creative politikası kaldırılır; sağlayıcı ayrı yaşar. Client'a ayrıca game-mode değişikliği gönderilmez.

Veri üretimi: `python tools/build_gameplay_data.py /path/to/minecraft-data/data/pc/26.1` ve `python tools/build_interaction_data.py /path/to/minecraft-data/data/pc/26.1`. Çalışma zamanında ağ erişimi gerekmez; küçük binary tablolar yalnızca generator/modül kullanılınca tembel yüklenir. SHA-256 kaynak özetleri `mcserver/data/gameplay.json` ve `mcserver/data/interactions.json` içinde tutulur. Property şemaları blok türleri arasında paylaşılır; collision verisi state başına nesne yerine uint16/uint32/float32 dizilerindedir.

## Oyuncu görünürlüğü ve Tab

```python
from mcserver.modules.creative import CreativeModule
from mcserver.modules.visibility import PlayerVisibilityModule

creative = CreativeModule()
server.install(creative)
visibility = PlayerVisibilityModule(equipment=creative.equipment)
handle = server.install(visibility)  # sunucu başına bir kez

# Çalışan sunucuya sonradan kurduysan:
# await visibility.refresh()
# Temiz kaldırmak için:
# await handle.aclose()
```

Demo bu modülü varsayılan kurar; `--no-visibility` kapatır. Çıplak `Server()` kurmaz.

- Tab profilleri yalnızca aynı instance içindedir. Bir oyuncunun profili, spawn paketinden önce gönderilir. Offline profil/default skin kullanılır; Mojang textures, imzalı chat session veya düzenli ping göstergesi henüz yoktur.
- Entity yalnızca izleyicinin chunk batch ACK'iyle onayladığı chunk'ta gösterilir. Görüş geçişinde kalan eski chunk'lar kullanılabilir; yeni alan, sıralı aktarımın tek sayılık ilerleme sınırıyla takip edilir. Kalıcı chunk koordinat kümesi ayrılmaz.
- Görüşten çıkan entity, chunk boşaltılmadan önce kaldırılır; geri girince bir kez oluşturulur. Tab aynı instance içinde görüş mesafesinden bağımsız kalır. Spectator entity'si creative/survival izleyicilere gösterilmez.
- `PlayerMoveEvent` ile iptal edilen konum yayınlanmaz. Yeni `PlayerPositionEvent` core konumu/rotasyonu uyguladıktan sonra gelir. Küçük hareketlerde göreli kısa paket, rotasyonda bakış/kafa paketi, teleport/büyük delta için mutlak senkronizasyon kullanılır. Alıcı bazında son gönderilen konum tutulur; eşzamanlı giriş/hareket iki kez delta uygulamaz. Uzak entity konumları 1/4096 blok ızgarasına hizalanır.
- Main/offhand ve dört zırh slotu güncellenir. Creative modülü `PlayerEquipmentEvent` üretir; özel envanter modülleri de altı canonical stack (`None` boş) içeren olayı kullanabilir. Başlangıç için provider parametresi verilir.
- Ana/yan el salınımı, eğilme/koşma görsel bayrakları, istemcinin skin katmanları ve ana el ayarı taşınır. Uçarken aşağı hareket tuşu crouch modeline dönüştürülmez. Bunlar fizik, stamina, hız doğrulaması, elytra veya yüzme simülasyonu değildir.
- Bağlantı ayrılınca entity ve profil kaldırılır. Kimlik, bütün ayrılma callback'leri bitene kadar ayrılmış kalır; eski oturumun temizliği yeni aynı UUID'li profili silemez.

`player.rotation`, `player.on_ground` ve `player.has_chunk(cx, cz)` uygulama API'sine eklendi. Chunk görüşü değişmiyorsa her hareket için boş chunk task'ı oluşturulmaz. Görünürlük modülü timer, tick, task, thread veya ayrı gönderim kuyruğu kurmaz; izleyici başına bir kilit ve oyuncu durum haritası tutar. Bu haritaların maliyeti aynı instance/görüşteki oyuncu çiftlerinin sayısıyla artar; girişler `max_players` ile sınırlıdır.

Ağdan temizlik gerektiren modül `context.add_async_cleanup(callback)` kaydeder. Böyle bir modülde senkron `uninstall()` açıklayıcı hata verir; `await handle.aclose()` abonelikleri kaldırıp client durumunu temizler. Normal sohbet/creative modüllerinin senkron yolu korunur. `Server.shutdown()` bütün modülleri async kapanış yolu ile kapatır. `setup` senkron kalmalı; async kaynaklar daha sonraki event callback'lerinde açılmalıdır.

Protokol kapsamını görmek için:

```bash
python tools/protocol_coverage.py --format markdown --output PROTOCOL_COVERAGE.md
python tools/benchmark_visibility.py --count 20 --steps 100
```

Kayıtlı codec sayısı tek başına vanilla desteği değildir. [PROTOCOL_COVERAGE.md](../PROTOCOL_COVERAGE.md) `codec_only`, `ack_only`, kısmi davranış ve uygulanmamış paketleri ayrı gösterir. 26.1 entity/metadata ID'leri sürüm verisinden `tools/build_visibility_data.py` ile üretilir; kaynak özetleri `data/visibility.json` içinde saklanır.


## Container ekranları ve ortak depolar

```python
from mcserver.modules.creative import CreativeModule
from mcserver.modules.containers import ContainerModule
from mcserver.protocol.packets.gameplay import ItemStack

creative = CreativeModule()
server.install(creative)
containers = ContainerModule(creative, max_containers=256)
handle = server.install(containers)
menu = containers.create(rows=3, title="Ortak depo")

async def show_menu(player):
    await containers.set_item(menu, 0, ItemStack(1, 12))
    await containers.open(player, menu)

# await handle.aclose()  # ekranları kapatır, kayıtları kaldırır
```

`ContainerModule` mevcut inventory sağlayıcısından sonra kurulur; PacketReceiveEvent kayıt sırasına bağımlı değildir. Demo ortak PlayerInventoryModule sağlayıcısından sonra bu modülü kurar; `--no-containers` kapatır. Çıplak Server kurmaz. Varsayılan sağlayıcı creative/survival/adventure envanterlerini yönetir; creative clone ve middle drag yalnızca güncel game_mode=1 için açıktır.

- 1–6 satır (9–54 slot) generic menü; altında canonical oyuncu envanterinin ana bölüm/hotbar 36 slotu görünür. Offhand F-key swap gizli bir işlem kaydıyla uygulanır; wire'a fazladan slot yazılmaz. Her oyuncunun cursor'u ayrıdır; depo içeriği ortaktır.
- Sol/sağ pickup/split/merge, shift transfer, hotbar/offhand swap, creative clone, drag ve double-click aynı ortak işlem kodunu kullanır. İstemcinin changedSlots/cursor hash tahmini state yerine geçmez.
- Pencere ID'si ve state kontrol edilir; gecikmiş eski click/close yeni ekranı değiştiremez. Await edilen hook sonrası slotlar, cursor ve revision yeniden karşılaştırılır. Yarışta kaybeden işlem düzeltilir; iki oyuncu aynı stack'i çoğaltamaz.
- Aynı depoyu açan oyunculara güncel içerik gider. İzleyici başına bir kilit open/content/close sırasını korur; yavaş izleyici yazma sınırında kapatılır. Ayrı arka plan kuyruğu yoktur.
- Normal, tuzaklı ve bakır sandıklar tekli veya çift açılır. Çift sandık iki yarıdan da aynı 54 yuvayı gösterir. Yakındaki oyuncular kapak hareketini ve sesini alır. Üstü iletken blokla kapanmış bir yarı tüm çiftin açılmasını engeller. Elinde eşya olan oyuncu çömelerek yerleştirmeye devam edebilir.
- Gemi enkazının harita sandığı bir pusula ve bölge haritası içerir. Harita elde tutulduğunda oyuncunun gördüğü, bellekte hazır olan chunk’lar çizilir. Özel eşya modülü kapalıysa veya harita sınırına ulaşılmışsa sandıktan boş harita çıkar. [Enkaz testi](../tests/test_shipwreck_maps.py)
- Ender Sandığı oyuncunun UUID'sine bağlı 27 kişisel yuva açar. Oyuncu aynı sunucunun başka bir instance'ına yeniden bağlandığında aynı eşyaları görür. Sandık kırıldığında kişisel yuvalar korunur. Normal kazmayla 8 obsidyen, İpeksi Dokunuş ile sandığın kendisi düşer.
- Tuzaklı sandık, RedstoneModule de kuruluysa menüyü açan oyuncu sayısı kadar güç verir. Güç 15 ile sınırlıdır. Çift sandıkta iki yarı da aynı gücü verir. Barrel `open` durumu ilk ve son izleyiciyle güncellenir.
- Sandığın konumu, erişilebilirliği ve onaylanmış chunk görünümü denetlenir. Birleşme veya ayrılma açık pencereleri kapatır. Bir yarı kırıldığında kalan yarı kendi 27 yuvasını korur.
- `ContainerOpenEvent` ve `ContainerClickEvent` iptal edilebilir. Click olayı önerilen `(UI slotu, eski stack, yeni stack)` değişikliklerini ve eski/yeni cursor'u taşır; liste yeniden yazılmaz. F swap'ta son gizli kayıt UI slot sayısına eşittir.

`containers.ender_items(player.uuid)`, kişisel yuvaların güncel kopyasını
verir. Ender depoları için varsayılan bütçe `max_ender_profiles=256`
kimlik ve `max_ender_bytes=4194304` bayt kodlanmış eşya verisidir.
İki sınır da dolu depolardaki eşyaları korur. Boş kayıt, son pencere
kapandığında bırakılır. Sandıkların görünümü için gereken boş blok
varlığı kaydı, ilk chunk paketinde gönderilir.

`container.items` tuple snapshot'ı, `get_item(slot)` ve `viewer_count` okunabilir. Yazmak için async `set_item` kullanılır; stack ID/count doğrulanır ve açık ekranlar yenilenir. `max_containers` modül genelindeki toplam depo sınırıdır (0–4096, varsayılan 256). Sınıra ulaşınca yeni depo reddedilir; içerik eviction ile kaybedilmez. `remove(container)` yalnızca boş ve izleyicisiz depoyu siler. Empty block container yalnızca ilk başarılı açma girişiminde ayrılır; dünya bloklarının tamamı için envanter nesnesi oluşturulmaz.

Salt özel menü için `ContainerModule(creative, block_access=False)` blok/collision metadata'sını yüklemez. Hareket/view/slot bildirimleri yalnızca bunlara ihtiyaç duyan ekran varken dinlenir. Ekran kapatmak, depoyu silmekten ayrıdır. Modül kaldırıldığında ekranlar kapanır ve Ender depoları bırakılır. Uygulamanın `create` ile oluşturduğu depolar modül nesnesinde kalır. Envanter sağlayıcısını ve bağımlı ekranları `await provider_handle.aclose()` ile kapatın.

Sandıklar oturum belleğinde tutulur. `max_containers` her fiziksel yarıyı ayrı sayar. Kilit, loot tablosu, kedi engeli ve kalıcı kayıt geliştirme kapsamındadır. Eşya modülü kuruluysa GUI Q/dışarı atma, kapanış cursor taşması ve kırılan yarının içeriği yere bırakılır. Blok ile içerik ve düşen eşya değişikliği birlikte kesinleşir. Bütçe dolduğunda ya da olay iptal edildiğinde blok ve içerik korunur. Eşya modülü kapalıyken modül dolu depoları ve envantere sığmayan cursor eşyasını korur. Uygulama doğrudan `Instance.set_block/reset_blocks` kullanıyorsa etkilenen depoları ayrıca yönetir.

`InventoryPacketEvent`, `InventoryChangeEvent` ve commit sonrası `BlocksChangedEvent` modüller arası taşıma noktalarıdır. Çalışma zamanında ağ/ek bağımlılık yoktur. Menü ID'leri 26.1 hedef verisinin etkinleştirdiği sürüm aralıklı prismarine-windows tanımıyla, ayrıca sabitlenmiş Minestom enum'u ile kontrol edilmiştir; alfabetik registry listesinin sırası ID sayılmaz. Kaynak özetleri `mcserver/data/containers.json` içindedir. Yeni bir veri kümesi hazırlamak için `tools/build_container_data.py` açıklamasındaki yerel referanslar gerekir.


Çalışan özel menü örneği: `python -m examples.containers`; oyunda `/menu` komutu ortak depoyu açar. Bu örnek block_access=False kullanır.


## Yerde eşya, atma ve toplama

```python
from mcserver.modules.items import ItemEntitiesModule
from mcserver.protocol.packets.gameplay import ItemStack

items = ItemEntitiesModule(creative, max_items=1024, max_visible=256)
item_handle = server.install(items)  # mevcut inventory sağlayıcısından sonra

async def reward(player):
    x, y, z = player.position
    return await items.spawn(player.instance, ItemStack(1, 8),
                             (x + 2, y + 1, z), (.05, .1, 0.))

# await items.teleport(item, (4.5, 65., 4.5))
# await items.remove(item)
# await item_handle.aclose()
```

Demo ortak envanter açıkken bu modülü kurar; `--no-items` eşya servisini ve ona bağımlı SurvivalModule'ü kapatır. Çıplak `Server()` kurmaz. PlayerInventoryModule veya eski CreativeModule sağlayıcısıyla kullanılabilir. `/drop` örneği: `python -m examples.item_drops`.

- Q / Ctrl-Q, player/container GUI throw, creative dış slot isteği ve dolu envanterde cursor/bucket taşması item entity oluşturur. Kırılan sandık, varil veya çift sandığın kırılan yarısı içeriğini aynı işlemde bırakır. Creative blok içeriğini düşürür.
- `ItemDropEvent` (`held_throw`, `inventory_throw`, `creative_clone`, `container_throw`, `inventory_close`, `container_close`, `bucket_overflow`, `cauldron_overflow`, `container_break`, `block_mining`) ve `ItemPickupEvent` iptal edilebilir. `stacks`, `reason`, `count` işlem bilgisidir; değiştirilmiş miktar desteklenmez. Drop servisi `batch` alanını doldurur; kaynak inventory/dünya hâlâ geçerliyse çağıran commit eder. Özel callback doğrudan envanteri düzenlerse eski plan tekrar yazılmaz.
- Birleşme stack sınırını korur; toplama gecikmesi varsayılan 0,5 saniye, ömür 300 saniyedir. Envanterde yalnızca kısmi yer varsa sığan miktar alınır. Toplama paketi ardından kalan metadata/kaldırma ve canonical envanter cevabı gönderilir; açık container'ın player slotları da güncellenir.
- Item entity'leri yalnızca aynı instance ve ACK alınmış chunk'larda gösterilir. İzleyici başına en yakın `max_visible` eşya seçilir; sınırdaki görünmez eşyalar authoritative depoda kalır. Yavaş istemciye yazma varsayılan 0,25 saniyeyle sınırlıdır. İptal edilmiş drain sonrasında olası spawn temizlenir ve göreli hareket mutlak konumla düzeltilir.
- Varsayılan fizik, gerçek collision kutularına karşı sınırlı swept AABB; yerçekimi, sürüklenme, zeminde durma, basit su kaldırması ve katı bloktan çıkma sağlar. Hareket birimi blok/tick'tir; giriş hızı eksen başına ±2 ile sınırlıdır. Her malzemenin vanilla sürtünmesi/akışı, lava/ateş hasarı, patlama, hopper veya netherite özel kuralı yoktur.

`max_items` 0–4096 arasında modül genelindeki entity + rezervasyon sınırıdır; varsayılan 1024. Bir batch en fazla 128 eşya alır. Her entity ve görünür izleyici çifti sınırlı durum tutar; blok başına nesne veya item başına task açılmaz. Dört blokluk 3D hücre dizini yakınlık sorgularını daraltır. Değişmeyen entity snapshot'ları ve aynı görüş/konumdaki izleyici seçimi sadece tek refresh sırasında paylaşılır.

Boş depoda görev/timer yoktur. Eşya varken en fazla bir ortak worker çalışır; hareketli eşyada 50 ms hedef, durağan eşyada gerçek birleşme/toplama/ömrün dolması zamanı veya hareket/inventory/blok bildirimi beklenir. Bir turda varsayılan en fazla 128 fizik adayı; `work_ms=4` fizik/birleşme/toplama için **yumuşak iş bütçesidir**, callback, generator ve ağ yazma dahil toplam gecikme sınırı değildir. Her eşya en fazla dört gecikmiş adımı telafi eder. Yoğunlukta simülasyon yavaşlayabilir. Uygulama kendi çağıracaksa `auto_tick=False` ve `await items.tick()`; fizik istemiyorsa `physics=False` seçebilir. Worker hatası `worker_error` ve log'a kaydedilir; sonsuz yeniden başlama yapılmaz.

Atomik uygulama işlemleri için `reserve(instance, drops)` kapasite ayırır; her drop `(ItemStack, position, velocity)` kaydıdır. `with batch:` içinde `prepare()` ID/nesneleri önceden hazırlar, `valid()` son kontrolü yapar, senkron `commit()` authoritative entity'leri ekler ve `await publish()` ağ görüntüsünü yollar. `abort()` yalnızca commit edilmemiş rezervasyonu bırakır. Commit sonrası ağ hatası entity/envanter değişikliğini geri almaz. `spawn` bu yolu tek eşya için kullanır. `BlockInteractEvent.add_effect` aynı sözleşmeyle önceden hazırlanmış `valid/commit/abort/publish` etkisi bağlar; commit senkron ve hata vermeden tamamlanmalıdır.

Doğrudan `Instance.set_block/reset_blocks` otomatik fizik bildirimi üretmez; uygulama `BlocksChangedEvent` ile destek değişimini bildirmeli veya item API'siyle durumu yönetmelidir. Kayıt yoktur; item/oyuncu envanteri sunucu kapanınca saklanmaz. `await item_handle.aclose()` worker/timer'ı durdurur, istemcilerdeki entity'leri kaldırır ve parent cleanup kaydını bırakır. Inventory sağlayıcısının async kapanışı bağımlı eşya modülünü de kapatır.

26.1 item type/metadata alanları `mcserver/data/item_entities.json` içinde sürüm kaynaklarının SHA-256 özetleriyle tutulur. `tools/build_item_data.py` hedef protocol/entities dosyalarını ve yerel `item-reference/lpVec3.js`, `item-reference/NetworkBufferTypeImpl.java` referanslarını alır. `lpVec3` byte dizileri upstream JavaScript koduyla bağımsız üretilmiş sabit fixture'larla, sabitlenmiş Minestom kaynağıyla ayrıca karşılaştırıldı. Runtime ağ/Node/Java bağımlılığı eklenmedi. Gerçek GUI kontrolü hâlâ gereklidir.


## Sağlık, ölüm, yeniden doğma ve yakın dövüş

```python
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.visibility import PlayerVisibilityModule
from mcserver.modules.combat import PlayerCombatModule

vitals = VitalsModule(max_health=20, hurt_interval=.5)
vital_handle = server.install(vitals)
server.install(PlayerVisibilityModule(health=vitals.status))
server.install(PlayerCombatModule(vitals))  # ayrı, isteğe bağlı PvP politikası

async def hit(player):
    await vitals.damage(player, 4, damage_type="minecraft:generic")
    await vitals.heal(player, 2)
    await vitals.set_food(player, 14, 3.0)
    await vitals.set_experience(player, .5, level=8, total=100)
    await vitals.set_max_health(player, 40, fill=True)

# Öldükten sonra bir respawn isteği kabul et:
# accepted = await vitals.respawn(player, position=(.5, 64., .5))
# await vital_handle.aclose()
```

Çıplak `Server()` bu modülleri kurmaz. Demo kurar; `--no-vitals` sağlık/ölüm/respawn ve PvP'yi, `--no-combat` yalnızca PvP'yi kapatır. Varsayılan creative/spectator hasara bağışıktır; uygulama özel durumlarda `bypass_immunity=True` kullanabilir. Sağlık servisi game mode'dan bağımsızdır; ortak PlayerInventoryModule sağlayıcısı survival/adventure envanterlerini de destekler. `python -m examples.combat_arena` iki adventure istemcisiyle yumruk dövüşü, ölüm ekranı ve yeniden doğmayı; `/hurt 4`, `/heal` komutları yalnızca o örnekte API'yi gösterir.

- `get(player)` küçük slotted sağlık durumunu verir; değişiklikler doğrulanan async API'lerle yapılmalıdır. `status(player)` visibility için `(health, dead)` sağlar. Varsayılan can 20, yiyecek 20, doygunluk 5, deneyim 0'dır. `set_max_health` hedef sürüm attribute ID'siyle kalp göstergesini de günceller. `set_food`/`set_experience` yalnızca açık durum değişikliğidir; otomatik açlık, yenilenme, XP kazanımı/orb veya yiyecek tüketimi eklenmedi.
- `PlayerDamageEvent.amount` ve `PlayerHealEvent.amount` değiştirilebilir/iptal edilebilir. Hasar kaynağının diğer alanları bilgi amaçlıdır. Hasar türü ID'si istemciye gerçekten gönderilen registry sırasından bulunur; sabit 34 gibi sayılar runtime'a yazılmaz. Varsayılan 0,5 saniyelik hasar aralığında yalnızca daha büyük vuruşun farkı uygulanır; süre monotonic karşılaştırmadır, timer açılmaz.
- `vitals.get(player).in_combat` oyuncunun savaşta olup olmadığını gösterir. Bir oyuncu veya canlı ilk kez can kaybına yol açtığında yalnızca hasar alan istemciye `EnterCombatEvent` gider. Mermilerde saldırgan olarak sahibini, `direct` olarak mermiyi verin. İptal edilen, engellenen veya tümü emilen hasar süreyi etkilemez.
- Savaş sırasında çevreden gelen hasar da son hasar zamanını yeniler. 26.1’deki `CombatTracker` gibi, yeni hasardan önce ve oyuncunun her 20 tick sınırında geçen süre kontrol edilir. Son can kaybının üzerinden 300 tick’ten fazla geçtiğinde `EndCombatEvent` ilk vuruştan beri geçen tick sayısını taşır. Ölümde bu paket ölüm ekranı paketinin ardından gelir. Totem oyuncuyu kurtarırsa savaş sürer.
- Süreler oyuncunun katılımından veya yeniden doğmasından itibaren saniyede 20 tick üzerinden hesaplanır. Bekleyen en fazla 16.384 savaş için tek ortak kuyruk kullanılır. Sınır dolduğunda hasar uygulanır, yeni süre takibi açılmaz. Özel bir saatle test için `VitalsModule(clock=clock, auto_combat=False)` kurup `await vitals.tick_combat()` ile her çağrıda en fazla 16 zaman aşımını işleyebilirsiniz.
- Commit edilmiş ölüm `PlayerDeathEvent` ile bildirilir; `message` ölüm ekranı yazısını değiştirebilir. Sağlık/ölüm metadata'sı, hasar/yön animasyonu ve entity status; visibility servisiyle yalnızca gerçekten spawn edilmiş aynı-instance izleyicilere gider. Visibility kurarken `health=vitals.status` verilmelidir. Sağlık sahibi kendi HUD paketlerini visibility olmadan da alır.
- Ölümde hareket, saldırı, blok ve envanter eylemleri ile toplama durur. Taşıma ACK, keep-alive ve sohbet akışı sürer. Sağlık modülü tek başına envanteri ve XP'yi korur. Demo, aşağıdaki ölüm politikasını da kurar.
- İstemcinin `ClientCommand.perform_respawn` isteği ve `vitals.respawn` aynı yolu kullanır. `respawn` kabul bilgisini döndürür. Oyuncu başına en fazla bir geçici görev mevcut chunk grubunun ACK’ini bekler. Ardından `Respawn` gönderilir ve hedef dünya yüklenmeye başlar. `PlayerRespawnEvent` hedef instance’ı, konumu ve bakış yönünü seçebilir veya işlemi iptal edebilir. `PlayerRespawnedEvent` taşıma sıfırlaması sonrasında, normal chunk onaylarından bağımsız gelir.
- Oyuncu kayıtlı doğma noktasının dünyasına dönebilir. Can ve yiyecek yenilenir. İstemci ölüm politikasından sonra kalan envanter ve XP'yi alır. Gözlemcilerde beden yenilenir ve chunk ACK'inden sonra yerdeki eşyalar görünür. Tab profilleri korunur.

Demo kurulumunda oyuncu ölünce taşıdığı eşyalar yere düşer. Zırh, ikinci el, imleç, bekleyen menü iadeleri ve kişisel üretim girdileri buna dahildir. Ortak sandıktaki eşyalar sandıkta kalır. Üretim önizlemesi eşya üretmez. Kaybolma Laneti taşıyan eşyalar yok olur. Yerdeki eşyalar iki saniye sonra toplanabilir. Oyuncunun deneyimi sıfırlanır ve normal seviyelerde toplam `min(seviye × 7, 100)` puan değerinde XP küreleri düşer. Seyirci veya `--keep-inventory` ile oynayan oyuncu eşyalarını ve deneyimini korur.

```python
from mcserver.modules.death import PlayerDeathModule

# Önce vitals, eşya ve varsa XP modülünü aynı sunucuya kurun.
server.install(PlayerDeathModule(vitals, items, experience=xp))
```

`keep_inventory` bir bool veya oyuncudan bool döndüren senkron bir kural olabilir. `PlayerDeathLootEvent` ile düşen eşyaları ve puanı değiştirebilirsiniz. Olayı iptal etmek ölen oyuncunun envanteriyle XP'sini korur. Dolu envanterde korunan üretim girdileri yer açılmasını bekler. Ölüm politikası yalnız envanter sağlayıcısının yönettiği oyunculara uygulanır. `--no-experience` ile ölüm politikası bakiyeyi sıfırlar, küre üretmez. `--no-items`, `--no-inventory` veya `--no-vitals` kullanıldığında demo ölüm politikasını kurmaz.

Entity sınırı dolduğunda düşecek eşyalar ve XP dünyaya ait bir kuyrukta bekler. Oyuncu ayrılsa da yer açıldıkça görünürler. Toplama gecikmesi ve dünyadaki ömür ölüm anından başlar. Kuyruğun giriş veya veri sınırı da doluysa oyuncu o ölümde envanterini ve XP'sini korur. Bekleyen kayıtlar bellektedir ve ilgili servis kapatıldığında silinir.

`PlayerCombatModule(vitals, equipment=provider.equipment)` isteğe bağlı altı canonical stack alır: main/offhand, boots/legs/chest/head. Sağlayıcı yoksa yumruk ve zırhsız durumdur. Ortak silahların hasar/saldırı hızı ve doğru slotta zırh/toughness değerleri hedef 26.1 default item component verisinden 1506 × 22 byte'lık paylaşılan binary tabloda saklanır. Hücum yükü, yaygın zırh azaltması, 3 blok ayarlanabilir menzil, en yakın hedef AABB noktası, gerçek blok collision ray'i, crouch göz yüksekliği ve temel knockback uygulanır. Callback sonrası mesafe/instance/equipment ve hasar commit guard'ı yeniden denetlenir. `PlayerAttackEvent.damage` değiştirilebilir/iptal edilebilir.

Bu, tam vanilla combat simülasyonu değildir: smash, kalan enchantment/effect davranışları, özel projectile/kalkan delme davranışları, özel spear/piercing/kinetic/extended-range silahlar ve tam server-side player travel ayrı işlerdir. Temel kritik, sprint, Sharpness/Smite/Knockback ve isteğe bağlı player velocity/collision yukarıdaki modüllerle sağlanır. Özel silahlar ortak kılıç gibi yorumlanıp uygulanmaz; desteklenmeyen özel attack component'leri reddedilir. Hareket sağlayıcısı bağlıysa kuvvet onun sunucu vektörüne commit edilir; bu bir tam hız anti-cheat uygulaması değildir. `base_damage/base_speed` uygulamanın server politikasıdır; özel base attribute UI değişikliklerini uygulama ayrıca gönderebilir.

Sağlık ve combat boşta worker/timer/tick açmaz. Durumlar bağlı oyuncularla sınırlıdır. En fazla bir respawn görevi/oyuncu vardır; tekrar istekleri kuyruk oluşturmaz, disconnect/kapanışta bırakılır. `VitalsModule` async kaldırılır; combat child önce kaldırılır. Sağ kalan client'ın sağlık/attribute/XP göstergesi varsayılana döner; ölü veya yarım respawn client, sahipsiz ölüm ekranında kalmaması için açıklayıcı mesajla ayrılır. Uygulama bağlantıyı koruyacaksa önce respawn tamamlanmalıdır.

`context.add_action_guard(predicate)` ucuz **senkron** bir eylem koşulu kaydeder; `player.can_interact` oyun modüllerinin son commit kontrolüdür. Varsayılan guard listesi yoktur; sağlık modülü kendi koşulunu kurar ve kaldırır. `context.on(..., priority=-100)` gibi öncelikler sadece kayıt sırasında sıralanır, her emit'te sıralama/tahsis yapılmaz. Aynı görev içinden yeniden `aclose()` çağrısı kendi kapanış future'ını beklemez; başka görevin eşzamanlı kapanışı tamamlanmayı bekler.

Geliştirme araçları: `tools/build_vitals_data.py`, `tools/build_vitals_fixtures.py` ve `tools/build_visibility_data.py`. Protokol/metadata/ölüm durum kodu ve default component kaynaklarının SHA-256 özetleri `mcserver/data/vitals.json` içinde, bağımsız hedef-schema wire fixture'ları `tests/data/vitals_wire.json` içindedir. Çalışma zamanında yeni bağımlılık veya ağ erişimi yoktur. Gerçek Minecraft GUI kontrolü hâlâ yapılmalıdır.


Sağlık modülünü çalışan oturumlara sonradan kurarsanız `await vitals.refresh()` çağırın. `refresh()` mevcut oturumların durumunu da yeniden yollar; tek oyuncu için `await vitals.sync(player)` kullanılır. Commit sonrası iptal edilmiş ağ yayını sağlığı geri almaz. Ölüm politika olayı ağ yazısından önce bildirilir; `sync` ölüm ekranını ve authoritative HUD/metadata'yı tekrar gönderebilir. Sağlık/hasar efekt yayını izleyici başına varsayılan 0,25 saniye sınırıyla en fazla 16 geçici writer birlikte çalıştırır; idle task veya kalıcı gönderim kuyruğu oluşturmaz. Normal hareket yayın yolu bu ek deadline görevlerini kullanmaz.


## Ortak envanter ve temel survival

```python
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.survival import SurvivalModule
from mcserver.modules.items import ItemEntitiesModule
from mcserver.modules.creative import CreativeModule

inventory = PlayerInventoryModule()  # varsayılan modlar 0, 1, 2; survival/adventure boş başlar
provider_handle = server.install(inventory)
items = ItemEntitiesModule(inventory)
server.install(items)
survival_handle = server.install(SurvivalModule(inventory, items))
server.install(CreativeModule(inventory=inventory))  # aynı sunucuda creative de gerekiyorsa

async def kit(player):
    await inventory.set_item(player, 36, inventory.item("iron_pickaxe", damage=12))
    remaining = await inventory.give(player, inventory.item("oak_log", 16))
    return remaining  # yer yoksa kalan stack döner; sessizce silinmez

# await survival_handle.aclose()  # ortak envanter ve item servisi yaşamaya devam eder
# await provider_handle.aclose() # bağımlı modülleri de kapatır
```

`CreativeModule()` eski kullanımda kendi yalnızca-creative sağlayıcısını kurmayı sürdürür. Ortak sağlayıcıyla creative ve survival aynı inventory nesnesine bakar; iki sağlayıcı kurmak reddedilir. Container/ItemEntities/Visibility/Combat bu sağlayıcının `equipment`/inventory verisini paylaşabilir. `--no-creative` yalnızca creative blok politikası ve başlangıç kitini kapatır; envanterin tamamı için `--no-inventory` kullanılır. `python -m examples.survival_server` survival örneğidir; `/kit` yalnızca bu örnekte geliştirici test eşyaları verir.

- Mining start/abort/finish sunucu tarafından takip edilir. Hedef hardness, tool speed ve doğru hasat aleti ayrı değerlendirilir; temel havada/su altında yavaşlama uygulanır. Air/bedrock/saf fluid kırılamaz. Erken finish kalan süreyi atlatmaz; bitiş paketi olmadan blok otomatik kırılmaz. Süre dolduktan iki saniye sonra tamamlanmamış istek bırakılır. Seçili alet, zemin/suya gömülme durumu değişirse veya erişim kaybolursa kazı iptal edilir; değişken hızla kaldığı yerden ilerleme henüz yoktur.
- Çatlak animasyonu aynı instance ve ACK alınmış chunk izleyicilerine gider. En fazla bir miner kaydı/oyuncu (`max_miners=1024`, üst sınır 4096), yalnızca aktif deadline varken ortak worker ve erken finish tamamlamasında en fazla bir geçici task/oyuncu bulunur. Heap tombstone'ları `2 * aktif + 64` sınırında toparlanır; son kazı bitince heap/worker boşalır. Kuyruk başına 128 deadline işlenir; genel dünya tick'i yoktur.
- 26.1'in 1085 blok loot tablosu, paylaşılan 32372 B program + 9344 B index olarak saklanır; kalıcı JSON ağacı yoktur. Varsayılan büyüsüz alet bağlamı, doğru alet, alternatif/şans, ürün olgunluğu, stack adetleri, çok parçalı kapı/yatak/bitki ve destek kaybıyla düşen parçalar ele alınır. Oyun RNG'si dünya-seed vanilla random sequence eşitliği iddia etmez. Büyü/şans bonusları ve block-entity component adaptörü henüz yoktur. Seçilen dynamic decorated-pot sherd dalı adaptör gerektirir; işlem reddedilir.
- `BlockLootEvent` konum, eski state, alet ve `stacks` tuple'ını taşır. İptal tüm dünya işlemini reddeder; tuple en fazla 128 doğrulanmış stack ile değiştirilebilir. `BlockInteractEvent` son planı hâlâ iptal edebilir. Eşya rezervasyonu, eski dünya/slot snapshot'ı ve kaynak sınırları son commit'te tekrar doğrulanır. Dünya, drop ve alet/yerleştirme tüketimi arada await olmadan uygulanır; başarısızlıkta yarım kaynak tüketimi olmaz.
- Survival yerleştirmesi main/offhand'den bir item harcar; kapı/yatak iki hücre için bir item'dır. Etkileşim aç/kapa tüketmez. Bucket doldurma/boşaltma canonical slotu değiştirir; stack empty bucket'ta bir adet harcanır, dolu bucket merge/taşma rezervasyonuna gider. Adventure varsayılan olarak blok kırma/koyma/bucket kullanmaz; kapı gibi etkileşimler ve inventory/menu kullanımı sürer. Creative blok loot'u üretmez ve item tüketmez.
- Hedef verideki `max_damage` ve `tool.damage_per_block` kullanılır; dayanıklılığı tükenen alet kaldırılır. `minecraft:damage`, `minecraft:block_state` ve `minecraft:suspicious_stew_effects` component patch'leri güvenli alt kümede tutulur. Click, container, drop, merge ve pickup bu bileşenleri korur; farklı bileşenli stack'ler birleşmez. Ortak armor slot filtresi ve shift auto-equip vardır. Kırılmazlık ve yakın dövüş aşınması uygulanır; diğer component/enchantment/repair davranışları açık işlerdir. Normal crafting ve tarif kitabı ayrı modüldedir.

`inventory.item(name, count, damage=..., block_state=...)` hedef 26.1 ad/ID tablosunu ilk çağrıda 39487 B ikili veri olarak yükler; 1506 ad için kalıcı Python sözlüğü kurmaz. `inventory.data.item_id(name)` / `item_name(id)` de kullanılabilir. Slot listesine doğrudan yazmak yerine `set_item/give` çağrıları revision ve replication'ı korur.

Yiyecek, metabolizma, ölümde envanter/XP ve XP küreleri ayrı modüllerdir. Özel crafting ve işlem ekranları, sıvı/fizik davranışları, disk kaydı ve GUI kontrolünde açık işler sürer.

Kaynaklar: [26.1 protocol/blocks/items](https://github.com/PrismarineJS/minecraft-data/tree/master/data/pc/26.1), [26.1-summary item component](https://github.com/misode/mcmeta/tree/26.1-summary/item_components), [26.1-data block loot](https://github.com/misode/mcmeta/tree/26.1-data/data/minecraft/loot_table/blocks). Kaynak hash'leri `mcserver/data/survival.json` ve bağımsız wire fixture'ında bulunur. `tools/build_survival_data.py`, `build_block_loot.py`, `build_survival_fixtures.py` yerel sürüm referanslarını derler; çalışma zamanı bağımlılığı değildir.


## Oyuncu crafting alanı ve çalışma masası

```python
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.crafting import CraftingModule

inventory = PlayerInventoryModule()
server.install(inventory)
crafting = CraftingModule(inventory, max_screens=1024)
crafting_handle = server.install(crafting)

async def workbench(player):
    return await crafting.open(player)  # konumsuz, özel 3×3 ekran

# await crafting.open(player, (2, 64, 0))  # gerçek crafting_table, görüş/erişim denetimi
# await crafting_handle.aclose()
```

Demo crafting'i açıkça kurar; `--no-crafting` kapatır. `Server()` kendiliğinden kurmaz. `--no-items` crafting'i kapatmaz; yere bırakma gerektiren işlem servis yoksa uygulanmaz, kapanış malzemeleri canonical inventory/pending dönüşte korunur. `CraftingModule(..., block_access=False)` yalnızca player 2×2/özel ekranları kullanır, blok sağ tıklamasını üstlenmez. `python -m examples.survival_server` artık odun → tahta → çalışma masası → temel alet akışını destekler; `/kit` yalnızca o örnekte deneme eşyaları verir.

26.1'deki **708 şekilli + 322 şekilsiz = 1030 normal tarif** ortak ikili veriden okunur. Şekillerin boş kenarları normalize edilir; çevrilmiş/yatay aynalanmış yerleşim ve tag seçenekleri desteklenir. Şekilsiz eşleşme çakışan malzeme grupları için her girdiyi bir kez kullanır. Anchor-item indeksi her tıklamada tüm JSON tariflerini taramaz; kalıcı per-recipe Python nesne ağacı tutulmaz. RecipeData `recipe(index)`, `by_name(name)`, `name(index)`, `match(grid, width)` ve `consume(grid, match)` ile ayrıca kullanılabilir.

- Player inventory slot 0 readonly sonuç; 1–4 malzemelerdir. Çalışma masasında slot 0 sonuç, 1–9 malzeme, 10–45 player main/hotbar alanıdır; offhand F swap için yalnızca içeride bir hidden slot vardır. İşlem açılan ekranın ID/state'sine bağlıdır. İstemcinin result/hash tahmini kaynak değildir.
- Sol/sağ sonuç alma bir tarif çıktısını tam alır. Shift en fazla 64 tarif uygular ve envanter yerinde durur; hotbar/offhand aktarımı, Q/Ctrl-Q, normal input drag/transfer ve creative-only middle clone işlenir. Sonuç slotuna item konmaz; double-click/drag ile preview alınamaz. Malzeme tüketimi, normal kap/bottle remainder'ları, çıktı ve gerekirse item rezervasyonu aynı senkron commit'te uygulanır. Drop miktarları stack limitine göre birleştirilir ve en fazla 128 stack'tir.
- `CraftEvent` yalnızca gerçek üretimden önce abonelik varsa ayrılır. `recipe` display ID'si, `result` tek tarifin çıktısı, `crafts` tekrar sayısı ve `window` bilgidir; sonuç/miktar yeniden yazma desteklenmez. `cancelled=True` bütün işlemi korur. Await sırasında yaşam, inventory, grid, game mode, instance, anchor veya ekran sahibi değişmişse eski plan yazılmaz.
- Tarif kitabı tek seferde bir veya mümkün olan en fazla sayıda üretim için malzemeleri yerleştirebilir. Eksik malzemeler ekranda soluk görünür. Otomatik yerleştirme yalnızca varsayılan bileşenli eşya yığınlarını kullanır. Özel eşyalar elle yerleştirilebilir.
- Bir module/provider için tek crafting servisi vardır. Container ve crafting aynı window counter/owner sözleşmesini kullanır; farklı ekranlarda gecikmiş eski click/close etkisiz kalır. 3×3 girdiler oturuma özeldir; aynı masayı açan oyuncular ayrı grid kullanır. Erişim kaybı, anchor kırılması, ölüm/respawn, leave ve kaldırma ekranı kapatır. Player 2×2 girdileri başka bir menü açılırken geri verilir.
- Kapanışta girdiler gerçek eşyalardır, sonuç yalnızca preview'dır. Dönüşler önce canonical provider'a aktarılır; sığmayan ve drop edilemeyenler en fazla 16 stack'lik `inventory.pending_items(player)` alanında tutulur. Yer açan inventory değişikliği dönüşü yeniden dener; `await inventory.flush_returns(player)` elle de çağrılabilir. Pending varken yeni çalışma masası açılmaz. Bu alan disk kaydı değildir; diğer player inventory gibi oturum/provider ömrüne bağlıdır. Açık ekranlar `max_screens` ile sınırlıdır (0–4096); bekleyen açılışlar da bütçeye dahildir.
- Crafting boşta tick/task açmaz. World position/view/block abonelikleri yalnızca açık 3×3 ekran varken vardır; UI kilitleri kullanım dışında WeakValueDictionary'den bırakılır. Paket yazıları 0.25 s ile sınırlıdır; modül kaldırırken en fazla 16 geçici player temizliği vardır. Kendi book yazısı içinden kaldırma bağlantıyı kapatarak yarım client UI ve kilit döngüsünü önler.

Çiçekli güveç çıktılarındaki `minecraft:suspicious_stew_effects` 26.1 ID/duration biçimiyle korunur; etki/yiyecek simülasyonu bu bileşeni saklamakla uygulanmış olmaz. Banner/book/map cloning, transmute/dye, firework, repair, pot/imbue, smithing ve cooking/stonecutting gibi özel tipler bu ilk crafting diliminde yoktur. Dışarıda kalan tiplerin adetleri `mcserver/data/crafting.json` içindedir; normal tarif gibi yanlış çıktı üretmezler. Gerçek Minecraft istemcisinde görsel kontrol bekliyor.

### Oyuncuya özel tarif kitabı

Üretim ve pişirme aynı kitabı paylaşır. Varsayılan olarak kurulu modüllerin bütün tarifleri açıktır.
Örneğin bir eğitim oyununda oyuncunun ilk aşamada yalnızca meşe tahta tarifini görmesi için şu kodu oyuncu katıldıktan sonra çalıştırabilirsiniz.

```python
book = crafting.book
await book.take(player, "*")
await book.give(player, "minecraft:oak_planks")
assert book.knows(player, "oak_planks")
```

`give` ve `take` değişen tarif sayısını döndürür. Tekrar edilen işlem sıfır döndürür ve paket göndermez.
Kapalı tarifler kitap üzerinden yerleştirilemez. Oyuncu malzemeleri elle dizebilir.
Yeni açılan tarif, istemci görüldüğünü bildirene kadar vurgulanır. Açılır bildirim gönderilmez.

Demo sunucusunda `voidmc.command.recipe` yetkisi veya 2. seviye operatör izniyle
`/recipe take @s oak_planks` ve `/recipe give @s *` kullanılabilir.
Özel kurulumda `CommandModule`, `inventory` adıyla sunulan envanter hizmetine erişmelidir.

Tarifler oturum boyunca geçerlidir. Oyuncu ayrıldığında kitap tercihleri ve tarife özel değişiklikler temizlenir.
Otomatik keşif ve diske kayıt henüz yoktur. Sunucu değişen tarifleri en fazla 64 kayıtlık gruplar halinde yollar.
Varsayılan kitap için oyuncu başına tarif listesi veya arka plan görevi oluşturulmaz.

Kaynaklar: [26.1 paket/item/effect verileri](https://github.com/PrismarineJS/minecraft-data/tree/master/data/pc/26.1), [26.1-data tarifleri](https://github.com/misode/mcmeta/tree/26.1-data/data/minecraft/recipe), [sabitlenmiş Minestom recipe kodu](https://github.com/Minestom/Minestom/tree/0b55f3c1759dcbb5bbcec01a0a3354dd0938b379/src/main/java/net/minestom/server/recipe). Kaynak hash'leri crafting.json ve bağımsız wire fixture'ında saklanır. `tools/build_crafting_data.py` protocol/blocks/items JSON, tags.json, crafting-reference/recipes/effects/source ve container-reference/InventoryType.java yerel referanslarıyla veriyi derler; `build_crafting_fixtures.py` projeyi import etmeden byte örnekleri üretir. Runtime Java/Node/ağ bağımlılığı yoktur.


## Saldırılabilir entity ve su akışı

`run.py` uygun zeminde spawn yakınına bir zombi koyar; ayrı fizik ve AI
modülleri açıksa zombi uygun oyuncuyu takip edip saldırır. `/spawn zombie`,
`/spawn pig`, `/spawn sheep` uygulama tarafından yeni varlık oluşturur;
`/spawn clear` bu instance'ın entity'lerini kaldırır. Doğal doğma açıksa uygun
koşullarda yeniden zombi oluşabilir; yalnız manuel hedef için `--no-spawning` kullan.
`--no-entities`, `--no-entity-physics`, `--no-ai` ve `--no-fluids` bileşenleri
ayrı kapatır. Aşağıdaki örnek depoyu ve sıvı davranışını seçer.

```python
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.fluids import WaterFlowModule

entities = LivingEntitiesModule(max_entities=1024, max_visible=256)
server.install(entities)
target = entities.create(lobby, "zombie", (3.5, 64., .5), max_health=20.)
# Mevcut oyunculara yayınlamak için: await entities.refresh()
# await entities.spawn(lobby, "pig", (5.5, 64., .5), max_health=10.)
# await entities.move(target, (4.5, 64., .5))
# await entities.damage(target, 4.) / await entities.heal(target, 2.)
# await entities.remove(target) / await entities.clear(lobby)

fluids = WaterFlowModule(items, lava=True)  # items None olabilir
server.install(fluids)
# PvP modülünü kurarken entities=entities verin:
# PlayerCombatModule(vitals, equipment=inventory.equipment, entities=entities)
```

91 living entity tipinin 26.1 ID ve temel boyutları ortak 2502-byte veri
dosyasındadır. Genel depoda max health uygulama ayarıdır; yetişkin zombi
attribute tablosu ayrı isteğe bağlı AI politikasına aittir. Özel tip/variant/
baby/slime boyutları, entity ekipmanı/zırhı ve loot/XP eksiktir. Kara fizik/
knockback ve zombi AI desteği ayrı modüllerle kurulur.
Entity'ler yalnızca aynı instance ve ACK alınmış chunk'taki izleyicilere,
oyuncu başına `max_visible` sınırıyla gönderilir. `create` senkron çalışır;
`spawn` oluşturup mevcut izleyicilere yayınlar. `remove_instance` öncesinde
`await entities.clear(instance)` çağırın. Modülü `await handle.aclose()` ile
kaldırın. Canlı durağan entity için tick/task yoktur; yalnızca ölümü bekleyen
gövdeler varken tek deadline görevi vardır.

Su modülü kaynak/1–7 yatay seviye, falling sütun, engel ve dört hücreye kadar
en yakın düşüş yönü araması, kaynak kaldırılınca çekilme ve destek üzerindeki
iki kaynaktan yeni kaynak oluşmasını uygular. Kaynak dönüşümü kapatılabilir.
Mevcut su tutan bloklar su yayarken korunur. Kuru taşıyıcılar kaynak suyla dolabilir.

`lava=True` ile lav düşer, eğime göre yayılır ve kaynağı alınınca çekilir.
Overworld’de taban gecikmesi 30 tick, Nether’da 10 tick’tir. Hızlı lav
kuralı dimension kaydından okunur. Düz zeminde Overworld’de kaynaktan üç,
Nether’da yedi blok ilerleyebilir. `lava_source_conversion=True`, sağlam
zeminde iki kaynağın yeni bir kaynak oluşturmasını seçer.

Yandan veya yukarıdan temas eden su kaynak lavı obsidyene, akan lavı
kırık taşa dönüştürür. Suya yukarıdan inen lav taş oluşturur. Ruh toprağı
üzerindeki lav mavi buzla temas edince bazalt oluşabilir. Kabul edilen kova
işleminde bloklar ve envanter tek işlemde güncellenir. Cızırdama yakındaki,
chunk'ı yüklediğini onaylamış oyunculara gider. Lavın yerini aldığı bitki
eşya düşürmez. Suyun sürüklediği uygun blokların ganimeti eşya sağlayıcısından
ayrılır. Nether'da kova buharlaşması blok etkileşimi sırasında, sıvı
kuyruğuna iş eklenmeden uygulanır.

Varsayılan ortak kuyruk 8192 iş girdisini ve hazırlanmış plan rezervasyonlarını
kapsar. Her iş adımı en çok 64 güncelleme işler ve planlar arasında 3 ms
bütçesini kontrol eder. Kararlı sıvılarda görev kapanır. Bütçe dolduğunda
işlenen konum korunur. Uygulama sorunu giderince `fluids.resume()` ile sürdürür.

Ham `Instance.set_block/set_blocks` yazısından sonra simülasyonu seçmek için
`fluids.wake(instance, (x, y, z))` çağırın. Tek hücrede
`await fluids.set_block(instance, (x, y, z), state)` yayın, temas tepkisi
ve zamanlamayı birlikte yapar. `FluidFlowEvent` bekleyen akış planını,
`BlockInteractEvent` oyuncu blok ve kova planını iptal edebilir.
`python tools/benchmark_entities_water.py --count 1000 --steps 100` viewer,
socket ve render olmadan yerel ölçüm yapar. Sonuçlar tracemalloc Python
tahsisleridir; toplam RAM veya gerçek oyuncu kapasitesi değildir.


## Yeme/içme, etkiler ve metabolizma

Üç servis ayrı kurulur; çıplak `Server()` bunları oluşturmaz. Demo hepsini
açıkça seçer. `--no-vitals` bağlı servisleri, `--no-inventory` tüketimi de kapatır.
Creative eşya tüketmez; survival/adventure son eşya sayısından bir adet harcar.

```python
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.effects import StatusEffectsModule
from mcserver.modules.metabolism import MetabolismModule
from mcserver.modules.food import FoodModule

inventory = PlayerInventoryModule()
server.install(inventory)
vitals = VitalsModule()
server.install(vitals)
effects = StatusEffectsModule(vitals)
server.install(effects)
metabolism = MetabolismModule(vitals, effects=effects)
server.install(metabolism)
food = FoodModule(inventory, vitals, effects=effects)
server.install(food)
# Görünürlük: PlayerVisibilityModule(..., extra_packets=food.entity_packets)
# Mining: SurvivalModule(inventory, items, exhaustion=metabolism.exhaust)
# Combat: PlayerCombatModule(vitals, effects=effects, exhaustion=metabolism.exhaust)
```

Birden fazla etkiyi tek seferde değiştirmek için
`await effects.try_update(player, (("regeneration", 0, 100, 6),), remove=("mining_fatigue",))`
kullanabilirsiniz. Her kayıt etki adını, sıfırdan başlayan güç değerini,
adım cinsinden süreyi ve görünürlük bayraklarını taşır. Kapasite doluysa
veya oyuncunun durumu değişmişse çağrı `False` döndürür. Değişiklik
olmadığında da sonuç `False` olur.

Totem oyuncuyu 1 canla kurtarır. Etki modülü kuruluysa önceki etkiler
tek işlemde Yenilenme II (45 sn), Emilim II (5 sn) ve Ateş Direnci (40 sn)
ile değiştirilir. Kapasite yetmezse önceki etkiler korunur. İksir içerken
aynı sınıra ulaşılırsa şişe tüketilmez ve diğer oyuncuların yemek işlemleri sürer.

26.1 varsayılan component verisi 40 yiyecek ve süt/sade potion/uğursuz şişe
olmak üzere 43 tüketilebilir eşya içerir. Balık kovalarının food alanı bulunur
ama consumable alanı yoktur; yemek sayılmazlar. Yiyecek kayıtları 774 B, ortak
etki programları 182 B compact veridir. Süre, açlık, **mutlak eklenen saturation**,
kâse/kova/şişe dönüşü, ana/offhand ve kullanım bırakma uygulanır. Süre dolmadan
eşya tüketilmez. Menü/el kaynağı değişimi, ölüm veya modül kaldırma iptal eder.
`ItemUseStartEvent` süreyi, `ItemConsumeEvent` besin/saturation miktarını değiştirebilir
veya işlemi iptal edebilir. `PlayerConsumedEvent` commit sonrası gelir.

Envanter, besin, etki ve taşan remainder drop'u aynı kaynak denetiminden sonra
yield olmadan commit edilir. Taşan şişe/kâse için kurulu eşya servisinin hazırlık
rezervasyonu gerekir; yer/servis yoksa yemek bütünüyle korunur. Ağ yayını iptal
olursa canonical kaynak korunur ve bounded sonraki adım mevcut durumu yeniden
gönderir. Harici menü açıkken görünmeyen offhand için native inventory slot 40
düzeltmesi de gönderilir; pencere slotu 45 ile karıştırılmaz.

Altın/enchanted elma etkileri, çürük et/tavuk olasılığı, örümcek gözü/pufferfish,
balın poison kaldırması, sütün etkileri temizlemesi ve crafted şüpheli güveç
component'i desteklenir. Koro meyvesi cooldown ve en fazla 16 güvenli konum
araması yapar; arama dimension tabanına iner, her 64 okumada event loop'a döner.
ACK alınmamış chunk'a zorla üretim yapmaz; mevcut blok collision ve sıvı
bayraklarını kullanır. Bu yol entity collision, riding, game-event/sensor,
world-border adaptörü veya özel entity boyutları sağlamaz.

`effects.apply(player, "poison", amplifier=0, duration=100)`, `effects.remove(player)`
await edilir. Süre tick, amplifier sıfır tabanlıdır; `duration=-1` sonsuzdur.
15 destekli etki: regeneration, poison, wither, saturation, hunger, absorption,
resistance, fire_resistance, nausea, blindness, night_vision, weakness, jump_boost,
strength, bad_omen. Hasar/regen/besin, emilim ve strength/weakness melee kuralı
sunucuda; görsel/hareket etkileri vanilla istemci paketleriyle taşınır. Diğer
native etkiler sessizce uygulanmış sayılmaz, açıkça reddedilir. Uğursuz şişe
component 63 seviyesi 0–4 ve native 120000-tick/icon-only Bad Omen listener'ı
uygulanır; köy/raid/trial tetikleyici simülasyonu henüz yoktur. Potion contents,
özel component override'ları ve tüm efekt/attribute davranışları sonraki işlerdir.

Metabolizma normal yürüyüşe bedel eklemez; sprint, zıplama, su içi hareket,
başarılı mining/attack ve native damage-type bedellerini toplar. Saturation önce
azalır; tüketim bütçesi 4'ü **aşınca** boşaltılır, 40'ta sınırlanır. Doğal hızlı/yavaş
yenilenme, zorluğa göre açlık hasarı ve barışçıl food/health/saturation toparlanması
ayrı deadline'lardır. Hunger, aktif/hidden katmanların gerçek süreleri üzerinden
hesaplanır; etki süresinin dışını tüketmez. `metabolism.exhaust(player, amount)` ve
`set_exhaustion(player, value)` senkrondur. Creative/spectator metabolizma kaydı tutmaz.

Hareket kabul edilmiş istemci pozisyonlarını kullanır; server-authoritative
hareket fiziği veya anti-cheat değildir. Su ölçümü gövde/baş hücre sorgusudur;
tüm yüzme/akışkan yüzey yüksekliği, pose ve collision ayrıntıları uygulanmış değildir.
20 Hz zaman grid'i sayısal hesaplanır; çalışan global tick yoktur. Event loop
gecikince kaçırılmış çok sayıda hasar/iyileşme aynı anda patlatılmaz. Bu zaman
politikası vanilla global tick fazıyla birebir eşdeğerlik iddiası taşımaz.

Varsayılan sınırlar: food 1024 aktör; effects 1024 aktör/4096 görünür etki/64
hazırlanmış işlem/etki başına en fazla 8 katman; metabolizma 1024 aktör. Kapasite
anahtarları hazırlık, aktif callback ve onarım işlerini de içerir. Her serviste
yalnızca deadline varken bir worker, en fazla 16 geçici callback vardır. Sağlıklı
normal oyuncu ve boş servislerde worker yoktur; barışçıl modda saturation henüz
20 değilse native toparlanma işi devam eder. Tekrarlanan hatalar `queue.error`
ile işi duraklatır; uygulama nedeni düzelttikten sonra `queue.resume()` çağırabilir.
Kaldırma: `await handle.aclose()`; üst servis kaldırılınca bağımlılar da temizlenir.

Kaynak kimliği: kurulu resmi 26.1 client SHA-256
`bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840`;
native sabitler JDK okuyucusuyla statik doğrulandı, oyun çalıştırılmadı. Wire alanları
[exact 26.1 protocol](https://github.com/PrismarineJS/minecraft-data/tree/master/data/pc/26.1),
component değerleri [26.1 summary](https://github.com/misode/mcmeta/tree/26.1-summary/item_components)
ile karşılaştırılır. Runtime bu kaynakları indirmez veya Java kullanmaz.

`python tools/benchmark_food.py --count 1000 --steps 100` ek Python tahsisini ve
yerel tamamlanma maliyetini ölçer. Socket/viewer/render ve gerçek kullanım süresi
beklemesi bu ölçümün dışında; tracemalloc toplam RAM veya oyuncu kapasitesi değildir.
Yeni yeme/içme/efekt GUI etkileşimi ayrıca kontrol edilmelidir. Geniş oynanış,
processing, çevre/AI, tam component, ışık/biyom ve hızlı arazi hedefi sürer.

## Fırın, yüksek fırın ve tütsüleyici

`ProcessingModule` açıkça kurulur; `Server()` oyun kurallarını kurmaz. Demo bu
modülü kurar; `--no-processing` kapatır. `--no-crafting` ile yalnız pişirme kitabı
kalabilir; `--no-inventory` bütün bağımlı envanter servislerini kapatır.
`examples.survival_server` içindeki `/kit` üç istasyonu, raw iron ve coal da verir.

```python
from mcserver.modules.player_inventory import PlayerInventoryModule
from mcserver.modules.processing import ProcessingModule

inventory = PlayerInventoryModule()
server.install(inventory)
processing = ProcessingModule(inventory, max_furnaces=256)
handle = server.install(processing)
furnace = processing.create('furnace', title='Forge')  # event loop öncesi de geçerli

# Async uygulama callback'i içinde:
await processing.set_item(furnace, 0, inventory.item('raw_iron', 8))
await processing.set_item(furnace, 1, inventory.item('coal'))
await processing.open(player, furnace)
```

Slotlar 0=girdi, 1=yakıt, 2=çıktıdır. `furnace.items` immutable snapshot,
`furnace.get_item(slot)` okuma; `set_item` güvenilir uygulamanın üç slotu da
değiştirmesine izin verir. Oyuncu ekranı çıktı yerleştirmesini reddeder,
yakıt filtresi ve tek boş bucket sınırını uygular. `create('blast_furnace')` ve
`create('smoker')` diğer türlerdir. Dünyadaki uygun bloğu kullanmak aynı instance
ve konumdaki ortak kaydı tembel oluşturur. İçerik snapshot/cache eviction ile
silinmez. Oyuncuların tamamı çıktıktan sonra boş, enerjisiz, kredisi olmayan
örtük blok kaydı kapasite gerektiğinde bırakılabilir; açık API handle'ı korunur.

Hedef 26.1'den 73 smelting, 25 blasting, 9 smoking tarifi ve 280 yakıt derlendi.
Tarife ait süreler, hızlı istasyonlarda yarıya inen yakıt süresi, yanma devamı,
soğuk ilerlemenin azalması, lava bucket kalanı ve wet sponge/bucket dönüşümü
uygulanır. Aynı girdi stack'ine ekleme ilerlemeyi korur. Yanma bloktaki `lit`
state'ine, dört ekran göstergesi de native property paketine bağlanır.

Crafting ve pişirme, envanter sağlayıcısında tek sıralı tarif kitabını paylaşır.
Birlikte 1.137, yalnız pişirmede 107 tarif sunulur. [Oyuncuya özel tarif kitabı](#oyuncuya-özel-tarif-kitabı)
`processing.book` üzerinden de yönetilebilir. Bir modül kaldırıldığında diğerinin
tarif erişimleri ve oyuncunun ekran tercihleri korunur. Sonradan kurulum sonrası
`await processing.refresh()` bağlı oyuncuların kitabını günceller.
Tarif seçimi input/output'u envantere geri taşır, fuel/cursor/offhand'i korur.
Taşacak dönüş şu an atomik reddedilir; native taşma drop'u henüz bağlı değildir.
Autofill yalnız component patch'i olmayan malzemeyi kullanır; normal slot
işlemleri korunmuş patch'leri kaybetmez. Eksik malzeme native ghost gösterir.

`FurnaceBurnEvent` yakma öncesi iptal veya 0..32767-tick süre değişikliği sağlar.
İptal işlemi kaynakları tüketmeden duraklatır; gerçek slot değişimi veya
`processing.resume(furnace)` yeniden dener. `FurnaceSmeltEvent` çıktı commit'inden
önce iptal/değişiklik; `FurnaceCookedEvent` başarılı commit sonrasında bildirimdir.
Event recipe kimliği 0..106 yerel cooking indeksidir; book display kimliği
`processing.processing.metadata['display_offset'] + index` olur.
Gecikmiş işlemde callback başına en fazla 32 anlamlı adım, servis başına en fazla
16 geçici callback vardır. Boşta worker/tick yoktur; her fırın bir task oluşturmaz.
İzleyici varken göstergeler varsayılan 0.25s aralıkla örneklenir. Hata bilgisi
`processing.queue.error` içindedir; nedeni düzeltip `processing.resume()` çağrılır.
Kaynaklar commit edildikten sonra kesilen yayın, mevcut durumdan tekrar gönderilir.

**XP bağlantısı:** `ProcessingModule(inventory, experience=xp)` seçilirse native
XP küreleri/çıktı alma ödülü uygulanır; sağlayıcı yoksa kazanılan tarif adetleri
`furnace.used_recipes` içinde kaybolmadan tutulur. Enerjili, dolu,
izlenen veya kazanılmış kredisi olan kayıt `remove` ile silinemez. Hazırlanmış
drop olmadan ham blok değişimi içeriği/krediyi sınırlı emanet kaydında tutar;
bu kayıt yeni fırın kapasitesinden düşer. XP politikası bağlıyken normal gameplay
kırma işlemi içerik ve XP ödülünü birlikte hazırlar; ham değişim için uygulama
`claim_experience` ve içerik kurtarmasını açıkça yönetmelidir.
Disk/block-entity kaydı, hoppers, native chunk-ticking/unload politikası,
campfire/stonecutter/trade/smithing ve tam item component davranışları yoktur.
Başlatılmış fırın uygulama kaldırana kadar zamanını ilerletir; vanilla chunk
yüklenme fazıyla birebir eşdeğer değildir. GUI etkileşimi ayrıca doğrulanmalıdır.

Runtime Java veya dış bağımlılık kullanmaz. Native davranış için kurulu resmi
26.1 jar'ı JDK `javap` ile **statik** incelendi, oyun kodu çalıştırılmadı;
17 sınıfın ve hedef packet/data kaynaklarının hash'leri `data/processing.json`
içindedir. Menü kimlikleri 14/10/22; `craft_progress_bar` 0x13, VarInt ekran
kimliği + iki short alanıdır. 26.1 section block-count/fluid-count sırası korunur.

## XP küreleri ve fırın ödülleri

`ExperienceModule` VitalsModule ile açıkça seçilir; inventory bağımlılığı yoktur.
Demo varsayılan olarak kurar, `--no-experience` kapatır; `--no-vitals` XP'yi de
kapatır. Çıplak Server hiçbir XP simülasyonu veya tick çalıştırmaz.

```python
from mcserver.modules.vitals import VitalsModule
from mcserver.modules.experience import ExperienceModule
from mcserver.modules.processing import ProcessingModule

vitals = VitalsModule()
server.install(vitals)
xp = ExperienceModule(vitals, max_orbs=1024, max_visible=256)
xp_handle = server.install(xp)
processing = ProcessingModule(inventory, experience=xp)
server.install(processing)

# Async uygulama callback'inde, XP küresi üret:
await xp.award(player.instance, 17, player.position)
# Küresiz, uygulama tarafından verilen puan:
await xp.give_points(player, 100)
```

26.1 XP küresi entity tipi 49, normal entity spawn ve metadata key8 VarInt
değeriyle yayınlanır. Native 1/3/7/17/37/73/149/307/617/1237/2477 parçalama,
40 ID grubu ile merge, ayrı count, genç yaşın korunması ve 6000-tick/300s ömür
uygulanır. Birleşik küre bir defada bütün sayacı vermez: oyuncu başına iki tick
aralıkla tek pay alınır, collect sayısı 1'dir. Spectator, ölü/respawn durumundaki
oyuncu, yanlış instance veya ACK verilmemiş chunk XP alamaz. Yakındaki adaylar
arasından native gibi rastgele bir küre seçilir. Fizik yerçekimi .03, çekim
yarıçapı 8, yansıma .4 ve paylaşılan gerçek blok şekillerini kullanır. Duran bir
oyuncuya yaklaşan küre de toplanır; yalnız hareket paketi gelmesine bağlanmaz.

Seviye ihtiyacı ve progress hesabı hedefin Java float32 işlemleriyle aynıdır;
22 bağımsız standalone Java sayısal beklentisi sınırları denetler. Minecraft
çalıştırılmış bir oracle değildir. Büyük doğrudan puan verme hesabı her 64 seviye
değişiminde event loop'a fırsat verir, canonical state'i tek kez commit eder.
Bu sırada oyuncu durumu değişirse eski plan uygulanmaz. XP ekranı bütün
Vitals/XP yazıcıları için sıralanır; iptal edilmiş veya eski yayın yeni bakiyeyi
kalıcı olarak geri getiremez. `ExperiencePickupEvent` iptal/değer politikası,
`ExperienceAwardEvent` hazırlanacak küre miktarı için isteğe bağlı hook'lardır.

Fırından çıktının bir kısmı bile alındığında bütün birikmiş recipe kredisi
native gibi ödüllendirilir ve temizlenir. Miktar tarif başına float32 çarpım +
olasılıklı küsurat ile hesaplanır; her tarifin orb parçaları ayrı korunur. Ödül
oyuncunun konumunda küre olarak çıkar; puan ancak toplayınca artar. Slot throw,
çıktı alma ve blok kırma, XP ve eşya kapasitesini commit'ten önce birlikte
hazırlar. İptal/stale/kaynak sınırında materyal ve kredi korunur. Recipe book'un
çıktıyı envantere geri taşıması XP alma sayılmaz. `await processing.claim_experience
(furnace, player)` açık uygulama payout API'sidir; anchored furnace için player
verilmezse blok merkezini kullanır. Sağlayıcı kaldırılırsa fırın krediyi saklar.

Varsayılan sınırlar 1024 orb/1024 collector kaydı/64 prepared işlem/256 görünür
entity'dir. Tek award işlemi en fazla 128 orb payı veya 128 ayrı miktar hazırlar;
aşan işlem MemoryError ile reddedilir, fırın kredisi silinmez. Rezervasyon ve
canlı kayıtlar aynı orb bütçesine girer. Viewer yazıları 16'lı gruplardır;
fizik/maintenance turu en fazla 128 kayıt ve 4ms yerel hesap bütçesi kullanır.
Küre başına task yoktur; servis yalnız gerçek iş/deadline varken tek worker
açar. Duran, oyuncusuz küre ilk gerekli merge kontrolünden sonra expire/olay
bekler. Son pickup cooldown'u bittikten sonra worker tamamen kapanır.
`worker_error` hatayı tutar; düzeltip `xp.resume()` çağrılır. `await xp_handle.aclose()`
yayınlanmış entity'leri kaldırır; Vitals kaldırılınca bağımlı XP de kapanır.

Mending ile eşya onarımı ve yaratık/cevher XP kaynakları henüz uygulanmadı.
Lava/hasar, bütün özel blok sürtünmeleri ve sıvı akışı,
tüm player pose/mounted hitbox kuralları ve native chunk ticking fazı tam
uygulanmış değildir. Fizik şu an normal .6-friction yüzeyleri ve standing player
ölçülerini kullanır; küçük hız eşiğinde uyuma ve gecikmede en fazla dört fizik
adımı framework iş bütçesidir. `physics=False` açık uygulama politikası olabilir.
GUI etkileşimi ayrıca doğrulanmalıdır. Bu kapsam geniş vanilla hedefini bitirmez.

## Temel redstone

Demo ve Survival örneği kolları, düğmeleri, basınç plakalarını ve
redstone bloklarını lamba, kapı, tuzak kapısı ve çit kapılarına bağlar.
Redstone tozu düz zeminde ve bir blokluk basamaklarda sinyal taşır.
15 güç veren bir kaynağa bitişik ilk toz 15 güç alır ve her ek tozda
güç bir azalır. Tek başına duran toza sağ tıklayarak nokta veya artı
şekli seçilebilir. Destek kırıldığında kurulu eşya modülü tozu düşürür.
Ahşap düğmeler okla basılı tutulabilir. Basınç plakaları türlerine göre oyuncu,
canlı, eşya ve ok temasına tepki verir. Demoda `--no-redstone` ile
modül kapatılabilir.

```python
from mcserver.modules.redstone import RedstoneModule

redstone = RedstoneModule()
handle = server.install(redstone)
```

Sağ tıklamayı kurulu Creative veya Survival bileşeni işler. Yaratık,
eşya ve ok teması için kurulu sağlayıcıları `entities`, `items` ve
`arrows` olarak geçirin. Yerleşik blok API'sinden yapılan değişiklikler
otomatik izlenir. Önceden üretilmiş bir devreyi kaydetmek için uygulama
`redstone.refresh_at(world, (x, y, z))` çağırabilir. `await handle.aclose()`
abonelikleri ve bekleyen işleri kaldırır.

## Tekrarlayıcı ve karşılaştırıcı

Redstone modülü iki bileşeni de çalıştırır. Tekrarlayıcı yalnız önüne
sinyal verir. Sağ tıklama gecikmeyi 2, 4, 6 ve 8 oyun tiki arasında
değiştirir. Yandan uygun yönde güç veren bir tekrarlayıcı veya karşılaştırıcı
mevcut çıkışı kilitler. Destek kırıldığında bileşen düşer.

Karşılaştırıcı, arkadaki sinyali yan sinyalle karşılaştırır. Sağ tıklama
karşılaştırma ile çıkarma arasında geçiş yapar. Sandık, varil, fırın ve
huni doluluğunu doğrudan veya arada tek bir redstone iletkeni varken
okuyabilir. Kek dilimleri ve kazan seviyesi gibi blok durumları da analog
giriş verir. Depo içeriği değiştikçe çıkış seviyesi güncellenir.

Önceden üretilmiş devredeki bloklar `redstone.refresh_at(world, position)`
ile devreye alınabilir. Karşılaştırıcı konum sınırı `max_pending` değerini
izler. Bağlı olan paket üreticisi bu konumların blok varlığı satırlarını
mevcut chunk paketine katar.

## Eşya çerçevesi

`ItemFrameModule(inventory)` normal ve parlayan çerçeveleri duvar,
zemin ve tavana yerleştirmeyi sağlar. Survival yerleştirirken ve
çerçeveye eşya koyarken bir eşya tüketir. Sağ tıkla çerçevedeki eşya
sekiz konum arasında döner. Saldırınca önce içerik, ikinci saldırıda
boş çerçeve çıkar. Destek kalkarsa eşya modülü, `entity_drops` dünya
kuralı açıksa çerçeveyi ve içeriğini düşürür.

Karşılaştırıcının arka tarafında tek bir iletken ve onun ötesinde
karşılaştırıcıyla aynı yöne bakan bir çerçeve varsa dönüş okunur.
Boş çerçeve 0, dolu çerçeve 1–8 arası sinyal verir. İletkenin
ötesindeki blok da değer sağlarsa yüksek olan okunur.

Demo ve Survival örneği modülü kurar. Demoda `--no-item-frames` ile
kapatılabilir. Uygulama `await frames.spawn(world, support, facing)`
ile bir çerçeve oluşturabilir. `facing` destekten çerçeveye doğru
protokol yönüdür. Sırasıyla 0–5 aşağı, yukarı, kuzey, güney, batı ve
doğu anlamına gelir.

## Redstone meşalesi

Meşale zemine veya duvara yerleştirilebilir. Bağlı olduğu blok güç
aldığında iki oyun tiki sonra söner. Güç kesilince iki tik sonra yeniden
yanar. Yanan meşale üstündeki bloğa doğrudan güç verir ve desteği dışındaki
komşulara sinyal taşır. Açık durumda blok ışığı 7’dir.

60 tik içinde sekizinci sönüşte meşale 160 tik bekler. Yakındaki, ilgili
chunk’ı onaylamış oyuncular yanma efektini alır. Süre dolduğunda destek
güçsüzse meşale yeniden yanar. Demo bu davranışı redstone modülüyle kurar.

## Piston

Normal ve yapışkan piston, redstone gücüyle yüzünün önünde en çok 12
blok taşır. Güç kesildiğinde yapışkan piston uygun blokları geri çeker.
Kısa darbede öne ittiği yükü bırakır. Bal ve balçık blokları uygun
komşularını taşır. Bu iki blok birbirine yapışmaz.

Önceden üretilmiş pistonları `redstone.refresh_at(world, position)` ile
etkinleştirebilirsiniz. Kurulu eşya modülü, pistonun kırdığı uygun
bloklardan ganimet çıkarır. Blok hareketi ve istemci animasyonu
desteklenir.

`PlayerMotionModule` pistonun oyuncuyu hareket ettirmesini sağlar. Canlılar
için `LivingEntitiesModule` sağlayıcısını redstone’a verin ve canlıyı
`LivingPhysicsModule.track` ile fiziğe bağlayın. Pistonun hareket eden
yüzü gövdeye çarptığında duvar ve dünya sınırı ilerlemeyi kısıtlar. Yere
basan gövdeler yatay ilerleyen bal bloğuyla taşınır. Balçık bloğu canlıya
ek hız verir ve oyuncunun mevcut hızını korur.

## Huni

Demo ve Survival örneği huniyi envanterle birlikte kurar. Çıkış ağzını
bir sandığa yöneltmek için sandığa eğilerek sağ tıkla. Huninin üstüne
bir sandık daha koyup üsttekine eşya bıraktığında eşya alttakine taşınır.
Huni üstündeki düşmüş eşyaları da toplar. Komşu redstone sinyali aktarımı
kilitler. Menü açıkken eşya değişiklikleri bütün izleyicilere gönderilir.
Demoda `--no-hoppers` yalnız huni menüsü ve aktarımını kapatır.

```python
from mcserver.modules.hoppers import HopperModule

hoppers = HopperModule(inventory)
handle = server.install(hoppers)

# Mevcut bir huni bloğunun deposuna erişin.
hopper = hoppers.create(world, (2, 64, 0))
await hoppers.set_item(hopper, 0, inventory.item('iron_ingot', 8))
```

`ContainerModule` sandık ve varilleri, `ProcessingModule` fırın türlerini,
`ItemEntitiesModule` düşen eşyaları, `RedstoneModule` güç sinyalini sağlar.
Fırına üstten malzeme, yandan yakıt girer. Alttaki huni pişmiş ürünü ve
varsa yakıt yuvasındaki boş veya su dolu kovayı çeker. Ürün çekilince
pişirme deneyimi fırında kalır.

Aktarım için huninin chunk’ı seyirci olmayan en az bir oyuncunun onaylı
simülasyon alanında olmalıdır. Bekleyen iş kalmadığında zamanlayıcı durur. Varsayılan
sınır 4.096 konum ve 512 eşya deposudur. Ham blok değiştirme eski depoyu
ayırır. Uygulamada eski depo tutamacıyla eşyalar okunabilir. Normal
oyuncu kazısı, eşya modülüyle içeriği yere bırakır. Huniler bu aşamada
bulundukları dünya oturumunda saklanır.

## Tabelalar

Demo ve Survival örneği ayaklı, duvar tipi ve asılı tabelaları düzenlemeye
açar. Yerleştirince ön yüz açılır. Yeniden sağ tıklayınca oyuncunun
bulunduğu taraftaki yüz açılır. Her yüz dört satır taşır. Boya, mürekkep kesesi ve parlayan
mürekkep kesesi yazılı yüzü değiştirir. Bal peteği tabelayı mumlayıp
düzenlemeyi kapatır. Survival kullandığı eşyayı tüketir, Creative korur.
Demoda `--no-signs` ile yazı ve düzenleme kapatılabilir.

```python
from mcserver.modules.signs import SignsModule

signs = SignsModule(inventory)
handle = server.install(signs)

# Konumda daha önce yerleştirilmiş bir tabela bulunmalı.
await signs.set_text(world, (2, 64, 1), ("Köye hoş geldin", "", "", ""))
front = signs.get(world, (2, 64, 1)).front.lines
```

`front=False` arka yüze yazar. Kurulu bir oyuncu envanteri vermeden
`SignsModule()` kullanınca uygulama aynı API ile yazı gönderebilir.
`PacketReceiveEvent` üzerinden `UpdateSign` iptal edilebilir. Metin
dünya ve sunucu oturumu boyunca bellekte tutulur. Tabelayı kırmak
veya ait olduğu düzenlenmiş chunk'ı sıfırlamak metni temizler.

## Oyuncu konum çubuğu

Demo profilinde oyuncu görünürlüğü açıksa konum çubuğu da açıktır.
Özel bir sunucuda `PlayerVisibilityModule(locator_bar=True)` ile etkinleştirin.
Mevcut görünürlük modülünün kurulumuna bu seçeneği eklemek yeterli.
Dünya başına geçiş için kurulu `GameRulesModule` üzerinde
`await rules.set(world, "locator_bar", False)` kullanın. Tekrar açmak için
`True` verin.

İzleyici aynı dünyadaki diğer oyuncuları görür. İstemcinin onayladığı
chunk içinde blok koordinatı, görüş dışında chunk koordinatı gönderilir.
Üç boyutlu mesafe 332 bloğu aşarsa yalnız yatay yön iletilir. Yön
değişikliği yarım dereceyi geçmedikçe yeni yön paketi gönderilmez.

Eğilen veya görünmez olan oyuncunun işareti kaldırılır. Baş yuvasındaki
oyulmuş balkabağı ve yedi kafa veya kafatası da işareti gizler.
Özel sunucuda ekipman için `equipment=inventory.equipment`, görünmezlik
için `extra_flags=effects.flags` sağlayın. Seyirciyi yalnız diğer seyirciler
görebilir. Oyun kuralını kapatma, dünya değişimi, bağlantı kesme ve
`await handle.aclose()` işaretleri temizler.

Bu aşama varsayılan oyuncu menzilini ve simgesini kullanır. Özel menzil
değiştiricileri, takım renkleri ve oyuncu dışı hedefler desteklenmiyor.
Yön açısı Python `math.atan2` ile hesaplanır. Java'nın yaklaşık açı
hesabıyla küçük farklar olabilir. Java 26.1 tarafından üretilmiş paketler
ve başlık listesi `tests/data/waypoints_native.json` içindedir.

## Oyun kuralları

`GameRulesModule` kuralları dünya başına uygular. Demo ve Survival
örneği bu modülü kurar. Demoda `--no-gamerules` ile kapatılabilir.
`python run.py --host 127.0.0.1 --local-rule-editor` yerel
bağlantılara Minecraft’ın Oyun Kuralları ekranını açma yetkisi verir.
Uygulamalar ağ erişimini `authorize(player)` ile seçebilir. Ekranın
hem okuma hem yazma istekleri bu yetkiyi kullanır.

```python
from mcserver.modules.gamerules import GameRulesModule

rules = GameRulesModule()
handle = server.install(rules)
await rules.update(world, {"keep_inventory": True, "spawn_monsters": False})
await rules.set(world, "advance_time", True)
keeps_items = rules.get(world, "minecraft:keep_inventory")
```

Kurulu oynanış modüllerindeki kurallar gün döngüsünü ve uyku eşiğini, doğal iyileşmeyi,
doğal yaratık doğmasını, kar birikimini, rastgele tik hızını, ölüm ganimetini, PvP’yi, oyuncunun çevresel
hasarını, koyunun blok değiştirmesini ve sıvı kaynağı oluşumunu
yönetir. `advance_time` çalışırken durdurulan saati eski hızından
devam ettirir. Saat baştan sabitse etkinleştirme onu normal hızda
başlatır. Kuralı kapatmak uyuyarak gece atlamayı da durdurur.
Bir uygulama başka bir yerleşik kuralı `extra_rules` ile açabilir
ve davranışını `GameRulesChangedEvent` ile uygulayabilir.

## İlerleme ekranı

Demo ve Survival örneğindeki **Keşif Defteri**, oyuncunun dünyaya
girişini, tamamlanan ilk yemeyi veya içmeyi ve ilk zombi galibiyetini
kaydeder. Son iki hedef ilgili oyun modülü kurulduğunda görünür.
Demo ağacı `--no-advancements` ile kapatılabilir.

```python
from mcserver.modules.advancements import AdvancementsModule
from mcserver.protocol.packets.advancements import Advancement, AdvancementDisplay

task = Advancement(
    "mygame:garden", (("planted",), ("watered", "rained")),
    display=AdvancementDisplay("Bahçıvan", "Bir bitki yetiştir.", inventory.item("wheat_seeds")),
)
advancements = AdvancementsModule((task,))
handle = server.install(advancements)
await advancements.grant(player, task.id, "planted")
```

Örnekte ekim koşuluna ek olarak sulama veya yağmurdan biri tamamlanınca
hedef biter. Alt hedefler `parent` ile bağlanır ve tanım sıralamasında
ebeveynlerinden sonra gelir. `revoke` bir koşulu geri alır.
`AdvancementCompletedEvent` uygulamaya XP veya eşya ödülü bağlama
noktası sağlar. Kurulumdan önce bağlanmış oyuncuya ağacı
`await advancements.sync(player)` ile gönderebilirsin.
Varsayılan sınırlar 256 oyuncu profili ve profil başına 1.024
tamamlanmış koşuldur. Profil bellekte kaldığı sürece oturumlar arasında
ilerleme sürer. `await handle.aclose()` canlı ekranı temizler.

## Oyuncu istatistikleri

Demo ve Survival örneği `StatisticsModule` ile Minecraft 26.1’in
İstatistikler ekranına oyun süresi, üretim, fırından alınan ürün, blok
yerleştirme, uygun aletle kazı, eşya toplama, atma ve bazı eşya kullanma
sayaçlarını gönderir. Ekran ayrıca ölüm, öldürme, uyku ve balık yakalama
sayaçlarını alır. Modülü demoda `--no-statistics` ile kapatabilirsin.

```python
from mcserver.modules.statistics import StatisticsModule

stats = StatisticsModule()
handle = server.install(stats)
# Uygulamanın doğruladığı bir hareket tamamlandığında
stats.add(player, "custom", "jump")
stone_mined = stats.value(player, "mined", "minecraft:stone")
```

`add`, `value` ve `reset` dokuz yerleşik kategoride ad veya kayıt kimliği
kabul eder. `add` ve `reset` işlemin sınırlara sığıp sığmadığını döndürür.
Varsayılan sınırlar 256 oyuncu profili ve profil başına 512 sayaçtır.
Sunucu çalışırken geri dönen oyuncu profili bellekte kaldıysa sayaçları
devam eder. Uygulama modülü `handle.uninstall()` ile kaldırabilir.

## Su altında nefes

Demo ve Survival örneği isteğe bağlı `BreathingModule` bileşenini kurar.
Oyuncunun gözleri suya girdiğinde istemcideki hava göstergesi azalır.
Normal nefes 15 saniye sürer. İlk boğulma hasarı bir saniye sonra gelir.
Yüzeye çıkınca veya bir kabarcık sütununda hava yeniden dolar. Kasktaki
`Respiration` büyüsü tüketimi yavaşlatır.

Survival örneğinde `/kit` Su Altında Nefes Alma iksiri verir. Normal ve
uzun iksirler sırasıyla 3 ve 8 dakika etki eder. Uygulama ayrıca
`StatusEffectsModule` ile `conduit_power` ya da `breath_of_the_nautilus`
efektini doğrudan verebilir. Demoda `--no-breathing` ile hava sayacı
kapatılabilir.

```python
from mcserver.modules.breathing import BreathingModule

breathing = BreathingModule(vitals, inventory=inventory, effects=effects,
                            visibility=visibility)
handle = server.install(breathing)
```

`vitals` önceden kurulur. Diğer sağlayıcılar büyü, durum efektleri ve
izleyicilere hava metadatası için isteğe bağlıdır. `breathing.air(player)`
sunucudaki hava değerini okur. Uygulama oyuncu kipini veya generator
ayarını oturum sırasında değiştirirse `breathing.refresh(player)`
ile su yüksekliğini yeniden örnekleyebilir.

## Yatak, uyku ve doğma noktası

Demo ve Survival örneği isteğe bağlı `SleepModule` bileşenini kurar.
Overworld’de sağlam ve erişilebilir bir yatağa sağ tıklamak gündüz de
doğma noktasını kaydeder. Gece yatak boşsa, üstü açıksa ve yakında
uyumayı engelleyen yaratık yoksa oyuncu uyuyabilir. Varsayılan ayarda
dünyadaki seyirci dışındaki oyuncuların hepsi beş saniye uyuyunca saat
sabaha geçer. İstemciden yataktan çıkılabilir.

Survival örneği dünya saatini ilerletir ve `/kit` bir yatak verir. Demoda
`--time 18000` gece başlatır, `--real-time` saati ilerletir ve
`--no-sleeping` yatak bileşenini kapatır.

```python
from mcserver.modules.sleep import SleepModule

sleep = SleepModule(inventory, vitals, visibility=visibility,
                    entities=entities, sleeping_percent=50)
handle = server.install(sleep)
```

`inventory` ve `vitals` önceden kurulur. `visibility` uyku görünümünü
diğer istemcilere iletir. `entities` kuruluysa doğrulanan yaygın yaratıklar
uykuya engel olur. `threatens(player, bed_head)` uygulamanın kuralını,
`darkness(instance)` ise örneğin fırtınadan kaynaklanan karanlığı sağlar.
`sleep.sleeping_at(player)` uyunan bloğu ve `sleep.spawn_point(player)`
kayıtlı yatağı okur. `PlayerBedUseEvent` uyuma ve doğma kaydından önce
iptal edilebilir. `await sleep.wake(player)` oyuncuyu uyandırır.

Doğma kayıtları sunucu çalıştığı sürece UUID’ye göre sınırlı bellekte
tutulur. Yeniden doğma aynı dünya içinde güvenli yatak konumunu seçer.
Yatak kullanılamazsa varsayılan doğma konumuna dönülür ve istemciye
bildirim gider. Doğma kayıtları diske yazılmaz.

## Yeniden doğma çapası

`PlayerInventoryModule` kurulduktan sonra `MechanismsModule(inventory)`
çapayı etkinleştirir. Ölümden dönüş için `VitalsModule` gerekir. Çapa
`SleepModule` olmadan da çalışır. İkisi birlikte kurulduğunda son kaydedilen
yatak veya çapa geçerlidir.

Nether’da bir çapaya ışık taşıyla en fazla dört yük ekleyin. Yüklü çapayı
boş elle kullanarak doğma noktanızı kaydedin. Dağıtıcı da her yeni
kızıltaş darbesinde bir yük ekleyebilir. Çapa doluysa eşya dağıtıcıda
kalır. Karşılaştırıcı sırasıyla 0, 3, 7, 11 ve 15 sinyal verir.

Ölümde oyuncunun eski chunk grubunu onaylaması beklenir. Çapa hâlâ
yüklüyse Java 26.1’in konum sırasıyla güvenli bir yer aranır. Başarılı
dönüş bir yük harcar. Son yük harcandıktan sonra çapa tekrar yüklenirse
kayıt kullanılabilir. Çapa kırılmışsa, boşsa veya çıkış kapalıysa oyuncu
normal başlangıç konumuna döner, geçersiz kayıt silinir ve istemciye
bildirim gider. End dönüşü yük harcamaz.

`max_spawn_points` varsayılan olarak 1.024 UUID ile sınırlıdır. Sınır
dolduğunda yeni kayıt mevcut bir yatağı veya başka oyuncunun kaydını
silmez. Kayıtlar bellektedir. Standart boyut kuralları kullanılır.
Nether dışındaki yüklü çapa kullanıldığında blok kaldırılır. Patlama
ve ateş etkileri için ilgili modüllerin kurulu olması gerekir.

## Balık avlama

Demo ve Survival örneği isteğe bağlı `FishingModule` bileşenini kurar.
Oltayı iki elden biriyle atın. Parçacıklar yaklaşmayı, ses ve şamandıra
hareketi ısırmayı gösterir. Isırma sırasında tekrar kullanmak ganimeti
şamandıradan oyuncuya doğru fırlatır. Deneyim sağlayıcısı bağlıysa yakında
1–6 puanlık bir küre oluşur. Hazine için Java 26.1’in açık su koşulu
geçerlidir. `Lure`, `Luck of the Sea` ve `Unbreaking` oltaya etki eder.
Survival örneğinde `/kit` olta verir. Demo `--no-fishing` ile kapatılabilir.

```python
from mcserver.modules.fishing import FishingModule

fishing = FishingModule(inventory, vitals, items, experience=experience,
                        entities=entities, visibility=visibility)
handle = server.install(fishing)
```

`inventory`, `vitals` ve `items` sunucuda önceden kurulmalıdır.
`visibility`, oltayı sahibini görmüş izleyicilere de gönderir. Yakalanan
canlıları hareket ettirmek için onları canlı varlık fiziğine bağlayın.
`await fishing.use(player, hand)` oyuncunun eldeki oltasını kullanır.
`fishing.hook(player)` etkin şamandıranın durumunu okumak içindir.
`FishingCastEvent` ve `FishingReelEvent` kesinleşmeden önce iptal edilebilir.
`await handle.aclose()` etkin oltaları temizler.

Hava durumu ve oyuncu şansı için `raining(instance, position)`,
`sees_sky(instance, position)` ve `luck(player)` sağlanabilir.
Varsayılan çatı denetimi hazır ışık verisi varsa onu kullanır.
Balıkçılık istatistikleri ve advancement entegrasyonu ayrı işlerdir.
Büyülü kitaplar `ItemStack.stored_enchantments` ile okunur ve
`inventory.item('enchanted_book', stored_enchantments={'mending': 1})`
ile oluşturulabilir.

## Çiftlik hayvanlarının görünümü

`FarmVariantsModule(entities)` inek, domuz ve tavuk için 26.1’in soğuk, ılıman ve sıcak görünümlerini kullanır. Doğal doğma, zemine kullanılan doğurma yumurtası ve `/spawn` hayvanın konumundaki biyomu okur. Aynı türe yumurtayla tıklandığında yavru ebeveyninin görünümünü alır. Çiftleşmede iki ebeveynden biri eşit olasılıkla seçilir.

`AnimalProductsModule` kuruluysa zemine kullanılan koyun yumurtası iklimden renk seçer. İki ebeveynin rengi için 26.1’in boya tarifine bakılır. Uygun tarif bulunamadığında yavru ebeveynlerden birinin rengini alır. Koyuna kullanılan yumurta rengi aktarır. Yavrunun yünü kırkılmamış başlar.

Kendi doğma akışınızda hayvanı `entities.create(...)` ile oluşturup ilk yayından önce `variants.initialize(entity)` çağırabilirsiniz. `variants.variant(entity)` görünümü okur. `await variants.set_variant(entity, "warm")` görünümü güncel izleyicilere iletir. `max_changed` görünümü ılımandan farklı hayvanların sayısını sınırlar. Demo ve survival örneği modülü kurar. Demo seçeneği `--no-animal-variants` iklim görünümlerini ve yavru renk aktarımını kapatır.

## Koyun boyama, otlama ve yün uzaması

`AnimalProductsModule` ile kırkılmamış koyun ana veya ikinci eldeki 16 boyayla boyanabilir. Aynı renk ve kırkılmış hedef kaynak tüketmez. Yavru boyanabilir. Survival kabul edilen boyamada bir boya tüketir; Creative korur. `AnimalProductEvent` boyamayı da iptal edebilir. Boya ve sağma sesi etkileşimi yapan istemcide yerel çalar; sunucu görünür diğer izleyicilere iletir.

`SheepGrazingModule(products, age)` isteğe bağlı otlama bileşenidir. Ürün ve büyüme sağlayıcılarını önce kurun, sonra `grazing.track(sheep)` ile davranışı seçin. Demo yumurtaları, çiftleşen koyunun yavrusunu ve `/spawn sheep` komutunu otomatik bağlar; doğrudan `entities.create/spawn` kullanan uygulama kendisi bağlar. `--no-grazing` yalnız bu davranışı kapatır.

Yetişkin için nominal her 0,1 saniyelik fırsatta 1/500, yavru için 1/25 başlangıç olasılığı, her fırsatta uyanmak yerine geometrik dağılımdan bir son tarih seçilerek uygulanır. Çim bloğu veya native yenilebilir bitki varsa animasyon başlar; 1,7 saniyede yiyecek yeniden kontrol edilip yenir ve 2 saniyede çevrim tamamlanır. Kırkılmış yün aynı renkte geri gelir; yavrunun büyümesi 60 saniye hızlanır. Bu hızlanma beslemedeki zorlanmış büyüme beklemesini artırmaz.

`mob_griefing=False` veya senkron `(entity, position) -> bool` sağlayıcısı, blok değişimini engellerken yün/büyüme etkisini korur. `AnimalGrazeEvent.cancelled=True` bütün öğünü, `change_block=False` yalnız arazi değişimini engeller. Varsayılan politika çiftleşmeye hazır koyunun otlamasını erteler. `can_eat=` uygulamanın ek davranış önceliğini seçer. İzleyicisiz chunk'ta süre durur. Tek sınırlı son tarih kuyruğu kullanılır; boşta veya yalnız yüklenmemiş koyunlar varken worker yoktur. Varsayılan en fazla 128 koyun izlenir.

Bu bileşen koyunların çim bulduğunda otlama kararını verir. Gezinme, yeme yönelme ve mantar ineği özel dönüşümleri açık işlerdir. Gerçek GUI doğrulaması açıktır.

## Yapı canlıları ve spawner’lar

`VillagePopulationModule` istemcinin onayladığı chunk içindeki sandıkları,
spawner’ları ve başlangıç canlılarını birlikte bulur. Sandık ya da başlangıç
canlısı olmayan chunk’lar tek seferlik içerik geçmişinde yer kaplamaz.
Varsayılan sınır 4.096 içerikli chunk’tır. Geçmişten düşen eski bir yapıda
başlangıç canlıları yeniden oluşabilir. Bu geçmiş diske yazılmaz.

Zindan ve kale spawner’ları ayrı bir bütçe kullanır. Varsayılan sınır 256'dır.
Spawner’ın chunk’ını onaylamış, seyirci olmayan bir oyuncu 16 blok yakına
geldiğinde görev başlar. Görev 12 saniyede bir uygun spawner’ları kontrol eder.
İki oyuncu aynı spawner’ı görürse tek deneme grubu çalışır. Spawner, 12 blok
yarıçap içinde kendi türündeki canlı sayısını altının üzerine çıkarmaz.
Doğacak canlının gövdesi bloklarla veya başka bir canlıyla çakışıyorsa o konum atlanır.

`WildlifeSpawningModule` seyirci uçuşunda doğal sürü ve arı yuvası taramasını
atlar. Balık, kalamar/yunus ve yeraltı su canlılarının kotaları ayrı tutulur.
Otomatik çalışma açıkken son oyuncu dünyadan ayrıldığında modül kendi geçici
canlılarını kaldırır. Kalıcı kara hayvanları ve uygulamanın ayrıca oluşturduğu
canlılar korunur.

Doğal doğma denemelerinde balıklar, kalamarlar, yarasalar ve tüccarın lamaları
da gövdelerine yetecek yer arar. Aynı sürüdeki ilk canlı bir konuma yerleşirse
sonrakiler o alanı boş saymaz. Su içinde doğabilen bir canlı için de katı
blokların çarpışma şekilleri geçerlidir. Uygulamanın doğrudan kullandığı
`LivingEntitiesModule.create()` konumu geliştiriciye bırakır.

## Kaplumbağalar ve yavrular

`WildlifeBehaviorsModule` açıkken birbirine en fazla sekiz blok uzaklıktaki
iki yetişkin kaplumbağayı deniz otuyla besleyin. Yumurta taşıyan kaplumbağa
yakınında üstü boş bir kum bloğu arar. Kum yoksa veya blok değişikliği için
yer kalmamışsa yumurtayı taşımaya devam eder. Deniz otuyla tekrar etkileşim
kurarak yeni bir deneme başlatabilirsiniz. Bu işlem ek yem tüketmez.

Yumurta bloğu 1–4 yavru içerir. Modül 30 saniyelik aralıklarla iki çatlama
aşamasını ve ardından çıkışı işler. Chunk’ı onaylamış oyuncu yoksa zamanı
gelen aşama ilk onayı bekler. Yeterli canlı kapasitesi veya çakışmayan alan
yoksa yumurta yerinde kalır. Yavrular birlikte çıktığında büyüme takibini
isteğe bağlı `EntityAgeModule` üstlenir.

Kurbağaların avlanması, sniffer’ların kazması ve zayıf gen taşıyan yavru
pandaların hapşırması da onaylı görüşe bağlıdır. Görüş dışında zamanı gelen
iş tekrarlanmaz. Chunk yeniden onaylandığında modül canlıları mevcut hücre
indeksinden bulur. Yalnızca bekleyen yumurtalar için kuyrukta yer ayrılır.
Etkin işler ve ayrılan yerler birlikte 512 ile sınırlıdır.

## Doğal çiftlik hayvanları

Landscape demo ve survival örneğinde uygun yerlerde koyun, domuz, inek ve tavuk sürüleri doğar. Mantar ineği, mantar adası biyomu ve miselyum bulunan uygulama dünyalarında doğabilir. 26.1 biyom ağırlıkları seçilecek türü belirler. Örneğin bir deneme at seçtiğinde bu uygulama at doğurana kadar o deneme boş geçer. Çim ve miselyum, türün gövde boşluğu ve 9 veya daha yüksek ham ışık kontrol edilir. Ham ışık kullanımı, açık gökyüzünde gece doğal hayvan doğmasına da izin verir.

`PassiveSpawningModule(entities, lighting, instance, products=products, activate=activate)` isteğe bağlıdır. `products=` başlangıçtaki koyun rengini biyomun iklimine göre belirler. `activate(entity)` fizik veya otlama gibi davranışları eşzamanlı bağlayabilir. Seçilen dünyalar Overworld türünde ve ışık sağlayıcısına bağlı olmalı. `NaturalSpawnEvent` ile bir aday iptal edilebilir. Elle denemek için `await policy.try_spawn(player, (x, y, z))` ya da `auto_tick=False` ile sürü denemeleri için `await policy.tick()` kullanılabilir.

Varsayılan sınırlar dünya başına 10 ilgili hayvan, bileşen genelinde 16 otomatik hayvan ve eşzamanlı 4 adaydır. Dünya sınırı elle eklenmiş ilgili türleri de sayar. Oyuncunun yüklenmesini onayladığı chunk'larda, oyunculardan 24 bloktan uzakta ve en yakın oyuncudan en fazla 128 blok uzakta arama yapılır. Yetişkin sürüler oyuncu ayrılsa da dünyada kalır. Dünya veya doğma bileşeni kaldırılınca otomatik sürüler temizlenir. `--no-animal-spawning` çiftlik hayvanlarının doğmasını, `--no-spawning` tüm doğal doğmayı kapatır.

Bu sürüm sınırlı yüzey araması ve sabit nüfus bütçesi kullanır. Vanilla'nın chunk ticket'larıyla ölçeklenen nüfus hesabı, dünya üretimindeki sürüler ve doğal doğmada yavru olasılığı sonraki işlerdir.

## Arılar ve bal hasadı

`WildlifeSpawningModule` doğal yuva konumlarında mevcut bloğu ve girişin
açık olup olmadığını kontrol eder. Arılar girişin önündeki boş hücrelerde
doğar. Grup başına en fazla üç arı, dünya başına kara hayvanı sınırının
üzerinde en fazla sekiz ek canlı için yer ayrılır. Kırılan bir yuva ilk
ziyarette arı üretmez. Bu sistem yuva içindeki arıları ayrı ayrı saklamaz.

`MechanismsModule` ile bal seviyesi 5 olan bir arı yuvası veya kovanı iki
elden biriyle ya da dispenser üzerinden hasat edebilirsiniz.

| Araç | Sonuç |
| --- | --- |
| Cam şişe | Son şişe kullanıldığı elde bal şişesine dönüşür. Yığında başka şişe varsa ürün envantere girer. Yer kalmadığında yere düşer. |
| Makas | Üç petek düşer. Creative dışında makasın dayanıklılığına Kırılmazlık uygulanır. |

Oyuncu hasadında yere düşecek ürünler `ItemDropEvent` üzerinden hazırlanır.
İşlem iptal edilirse veya ürün için yer ayrılamazsa bal ve araç korunur.
Yakındaki arıların tepki vermesi için canlı ve davranış modülleri gerekir.
Kamp ateşinin dumanı kontrol edilirken ilk beş blok taranır. Duman yolunu
bir blok keserse hemen altındaki yanan kamp ateşi de hesaba katılır.

`MobAbilitiesModule` ile arı, nektarı bıraktığında bal seviyesi bir artar.
Kovan doluysa veya dünya düzenleme sınırına ulaşıldıysa nektar arıda kalır.
Seviye değişikliği, kovanın bulunduğu chunk’ı yüklemiş oyunculara iletilir.
Arı çiçek ve kovan ararken altı saniyede en fazla 16 konum örnekler. Yakında
oyuncu yokken arama durur.

`MobRegistryModule` ve canlı yetenekleri birlikte kurulduğunda arı yalnızca
bir kez sokabilir. Zehir için efekt modülü gerekir. Sokma sonrasında 50–60
saniye içinde ölümcül hasar uygulanır. `EntityDamageEvent` üzerinden bu hasar
iptal edilirse aynı olay tekrar tekrar tetiklenmez.

## Canlıların değiştirdiği bloklar

Enderman, `mob_griefing` kapalıyken blok alamaz. Breeze’in rüzgâr saldırısı
tek işlemde en fazla 64 bloğu değiştirir. Kapıların iki yarısı birlikte
işlenir. Su içeren tuzak kapılarında sıvı bilgisi korunur.

Bu değişiklikler ve arıların bal bırakması `BlocksChangedEvent` üretir.
Bir dinleyici olay sırasında bloğu değiştirirse eski durum oyunculara
yeniden gönderilmez. [Davranış testleri](../tests/test_mob_abilities.py)
ve [iki istemcili kovan testi](../tests/test_hive_harvest.py) bu akışı sınar.

## Piglin ile takas

`MobAbilitiesModule` ve yerdeki eşyaları yöneten `ItemEntitiesModule` kuruluysa
yetişkin piglin, toplama gecikmesi dolmuş bir yığından tek altın külçesi alır.
Oyuncu envanteri ve canlı etkileşimi açıkken iki elden biriyle de takas
başlatabilirsiniz. Creative modunda elinizdeki külçe korunur.

Piglin külçeyi ikinci elinde varsayılan olarak altı saniye tutar. Bu sırada
yeni bir takas kabul etmez. Yerdeki eşya sınırına ulaşılırsa külçe korunur ve
bir saniye sonra tekrar yer aranır. Ödül yalnızca yer bulunduğunda seçilir.

Yakında oyuncu ve işlenecek mermi kalmadığında modülün düzenli güncellemeleri
durur. Bekleyen takaslar ve sokmuş arıların ölüm süreleri için modül tek bir
zamanlayıcı kurar. [Davranış testleri](../tests/test_mob_abilities.py)
oyuncunun bölgeden ayrılmasını da kapsar.

## Sağma, kırkma ve koyun durumu

`AnimalProductsModule(inventory, entities)` yetişkin inek ve mantar ineğine boş kovayla sağ tıklamayı süt kovasına dönüştürür. Mantar ineğine kaseyle tıklamak mantar çorbası verir. İki el desteklenir. Survival bir boş kap tüketir; dolu eşya önce ele veya envantere yerleşir, taşan eşya mevcut drop sağlayıcısıyla hazırlanır. Kapasite ayrılamazsa işlem kaynak tüketmez. Creative boş kabı korur ve elde olmayan ürünü envantere bir kez ekler; dolu envanterde ürün düşürmez.

Yetişkin ve kırkılmamış koyuna makasla tıklamak 1–3 ayrı yün düşürür. Makas bir dayanıklılık harcar; Creative ve Unbreaking ortak eşya hasarı kurallarını kullanır. İptal edilen veya kapasitesi yetersiz işlem koyunun durumunu ve makası korur. `AnimalProductEvent` sağma, çorba, kırkma ve boya planını iptal edebilir. Demo `--no-animal-products` ile bu modülü kapatır. Eşya sağlayıcısı kapalıyken taşma ve kırkma kaynak harcamadan reddedilir; envantere sığan süt/çorba yine çalışır.

`products.color(entity)`, `products.is_sheared(entity)`, `await products.set_color(entity, "red")` ve `await products.set_sheared(entity, False)` uygulamanın koyun durumunu yönetmesini sağlar. Durum yalnız varsayılandan farklı koyunlar için saklanır. Geç katılan oyuncu güncel rengi ve kırkılmayı alır. Ölüm ganimeti de bu durumu kullanır. Modül kaldırılırken kalan koyunlar varsayılan görünüme döner. Ot yeme ve yünün uzaması `SheepGrazingModule` bileşenindedir. Modül boşta görev başlatmaz.

## Çiftlik hayvanlarının ganimeti

`AnimalLootModule(entities, items=items, experience=xp)` yetişkin domuz, inek, mantar ineği, koyun ve tavuğun ölüm ödüllerini işler. Demo bu modülü kurar. Et, deri ve tüy miktarları 26.1 loot tablolarından gelir. Mevcut beyaz ve kırkılmamış koyun bir beyaz yün de düşürür. Looting, native float32 artış hesabını kullanır. Yanan veya doğrudan Fire Aspect darbesiyle öldürülen hayvan pişmiş et düşürür. Yanma sağlayıcısı `burning=fire.is_burning` ile bağlanır.

Hayvanı oyuncu öldürdüyse veya son beş saniyede oyuncudan kabul edilmiş hasar aldıysa 1–3 XP verir. Yavrular ve kaldırılan canlılar ödül vermez. `ExperienceAwardEvent` XP’yi değiştirebilir veya iptal edebilir. Dolu item/XP havuzlarında önceden belirlenmiş ödül sınırlı kuyrukta bekler; ceset kaldırıldıktan sonra da teslim edilir. Eşyalar yarım saniye sonra toplanabilir. Yalnız eşya veya yalnız XP sağlayıcısıyla da kurulabilir. Boşta çalışan görevi yoktur. `--no-animal-loot` demo modülünü kapatır.

Bu bileşen varsayılan çiftlik türlerini kapsar. `AnimalProductsModule` kuruluysa koyun rengi/kırkılması ölüm yününü de belirler. Yaratık ekipmanı, diğer türlerin özel ganimetleri ve yeme yönelme ayrı davranışlardır.

## Besleme ve çiftleşme

`FarmAnimalsModule(inventory, entities, age, motion=motion, experience=experience)` domuz, inek, mantar ineği, koyun ve tavuğun uygun yemle beslenmesini işler. Bu bileşen sağ tıklama ve büyüme sağlayıcılarıyla birlikte demoda kuruludur. Yemler ve temel nitelikler 26.1 kayıtlarından gelir. Creative modunda yem korunur, diğer etkin oyun modlarında kabul edilen besleme bir eşya tüketir.

Yetişkin, uygun yemle 600 simülasyon tick’i boyunca çiftleşmeye hazır olur. Aynı türden eş arar. Fizik sağlayıcısı verildiğinde mevcut sınırlı yol bulma ile yaklaşır. Yakın eşler 60 tick’lik yaklaşma aşamasının sonunda bir yavru oluşturur. Ebeveynlerin yeniden çiftleşme bekleme süresi 6.000 tick’e karşılık gelen beş dakikadır. XP sağlayıcısı açıksa 1–7 değerinde tek küre oluşturulur. Dolu havuzda ödül sınırlı teslim kuyruğunda bekler.

Yavru beslemek kalan büyüme süresini native yüzde 10 hesabıyla, tam saniye cinsinden kısaltır. Hızlandırılan süre büyüme sonrasında çiftleşme beklemesine eklenir. `AnimalFeedEvent` ve `AnimalBreedEvent` işlemleri iptal edebilir. `ExperienceAwardEvent` XP miktarını değiştirebilir. Fizik bedenlerinin ömrünü fizik sağlayıcısı yönetir.

Bu aşama temel çiftlik türlerini kapsar. Yeme yönelme, evcilleştirme ve diğer hayvanların özel davranışları sonraki mekaniklerdir. Koyun otlaması ayrı isteğe bağlı bileşendedir.

## Yaratığa sağ tıklama ve yavrular

`EntityInteractionModule(inventory, entities, vitals=vitals)` görünür ve erişilebilir canlıya sağ tıklamayı `PlayerEntityInteractEvent` olarak yayımlar. Olay ana veya ikinci eli, hedefe göre tıklama konumunu, eğilme durumunu ve eldeki eşyayı taşır. Uygulama işlemi `cancelled=True` ile reddedebilir veya kendi davranışını tamamlayıp `handled=True` yapabilir.

Doğurma yumurtası aynı türde ve yumurtayla yavru üretmeyi destekleyen bir yaratık üzerinde kullanıldığında o konumda yavru oluşturur. Gezgin tüccarın yumurtası bu işlemi yapmaz. Survival modunda kabul edilen işlem bir yumurta tüketir. Demo bu etkileşimi ve `EntityAgeModule(entities)` büyüme bileşenini kurar. Yaş alabilen yavru, chunk’ı istemci tarafından yüklenmişken geçen 20 dakikadan sonra yetişkin olur. Bu bileşen monotonik saati kullanır. Yüklenmiş izleyici kalmayınca süre durur. Büyümede metadata ve izlenen fizik gövdesi güncellenir. Yavru zombi gibi yaş almayan türler yavru kalır.

Uygulama `entities.create(..., baby=True)`, `await entities.set_baby(entity, False)` ve `age.track(entity)` ile bu durumu yönetebilir. Büyüme bileşeni besleme hızlandırmasını ve çiftleşme beklemesini de izler. Yüklenmiş izleyici kalmayınca bu süreler durur.

## Kedi, oselot ve kurtların düşmanlara etkisi

`TamingModule` ile ilgili düşmanın davranış modülünü birlikte kurun.
Hayvanın evcil olması gerekmez.

- Creeper, yakınındaki kedi ve oselotlardan uzaklaşır. Başlamış bir
  patlama geri sayımını kediyle durduramazsınız.
- Normal iskelet, 6 blok içindeki bir kurdu görünce yayını indirir ve
  kaçar. Kurt uzaklaştığında nişan almaya baştan başlar.
- Phantom, gövdesinden her yönde 16 blok uzanan alanda bir kedi varsa
  oyuncuya vurmadan uzaklaşır. Oselotlar bu etkiyi göstermez.

Uyku ve eşya modülleri açıksa, yakındaki evcil kediniz sabah uyandığınızda
hediye bırakabilir. Yerdeki eşya sınırı doluysa hediye atlanır ve diğer
oyuncular normal şekilde uyanır.

## Allay ile eşya toplama

Allay’e bir eşya verin. Elindeki örnekle aynı türdeki eşyaları 16 blok
içinde arar. İksirlerde içerik de eşleşmelidir. Örneği geri almak için
aynı oyuncuyla boş elle etkileşin. Örnek doğrudan o ele döner.

Yakınında bir nota bloğu çalarsanız Allay 30 saniye boyunca teslimatları
o bloğun üstüne yapar. Aynı bloğu çalmak süreyi yeniler. Bu sırada başka
bir nota bloğunu çalmak hedefi değiştirmez. Süre dolunca veya blok
kırılınca teslimatlar yeniden oyuncuya yönelir.

Allay yerdeki yığına uçar, yığını alır ve teslimat hedefine geri döner.
Uçuş sırasında yığın yerde görünmez. Oyuncular, huniler ve diğer
Allay’ler onu alamaz. Yığın aynı eşya kimliğini ve kapasitedeki yerini
korur. Uçuş sırasında da eşyanın ömrü azalır.

Oyuncu ayrılırsa, örneği geri alırsa veya Allay kaldırılırsa kalan
yığın Allay’in bulunduğu yere düşer. Allay kısa engellerin üstünden
veya yanından dolaşabilir. Cam panel ve çitler de uçuşu, eşya almayı
ve teslimatı engeller.

Bir adımda tüm Allay’ler için en fazla iki kısa rota araması yapılır.
Üç denemede geçiş bulunamazsa Allay taşıdığı yığını bulunduğu yere bırakır
ve aynı yığını tekrar almak için 5 saniye bekler. Bu yerel arama, uzun
duvarların arkasına ya da labirentlere giden bir yol bulmayı garanti etmez.

Teslimat için `TamingModule` ile `ItemEntitiesModule`, nota blokları için
ayrıca `MechanismsModule` gerekir. Oyuncusuz dünyalarda evcil hayvanların
otomatik hareketi durur.

## Aksolotllar

Hayatta kalma modunda aksolotl kovasını bir bloğun yüzünde kullanınca
yanındaki boşluğa su ve aksolotl yerleşir. Elinizde boş kova kalır.
Mevcut kaynak suyuna da bırakabilirsiniz. Su kovasıyla aksolotlu
geri aldığınızda renk varyantı korunur. Canlı veya evcil hayvan sınırı
doluysa kovadaki aksolotl ve hedef blok değişmez.

`TamingModule` tarafından izlenen aksolotllar 12 blok içindeki avları arar.
Aksolotlun kovaladığı canlıyı yakınındayken öldürürseniz Madenci Yorgunluğu
kalkar ve Yenilenme sürenize 5 saniye eklenir. Bu yolla süre en fazla
2 dakikaya çıkar. Yardım alanı, aksolotlun çarpışma kutusundan her yönde
20 blok uzanır. Kendi sunucunuzda bu ödül için `TamingModule` kurarken
`effects=` ile aynı oyunculara hizmet veren `StatusEffectsModule` örneğini verin.

## Doğurma yumurtaları

`SpawnEggModule(inventory, entities, vitals=vitals)` oyuncunun ana ve ikinci elindeki doğurma yumurtalarını işler. Demo bu bileşeni envanter ve canlı varlık sağlayıcıları açıkken kurar. Creative modunda yumurta korunur. Survival modunda kabul edilen doğma bir yumurta tüketir. Can ve Barışçıl zorluk kuralları 26.1 verisinden gelir.

Yaratık, tıklanan bloğun boş çarpışma alanında veya tıklanan yüzün yanındaki hücrede doğar. Yarım blok ve çit üzerinde doğma yüksekliği çarpışma kutularından hesaplanır. Suya bakarak kullanım kaynak sıvıyı hedefler. `PlayerSpawnEntityEvent` doğmayı iptal edebilir. Kapasite dolduğunda yumurta korunur.

`activate=` senkron callback’i, oluşturulan canlıyı uygulamanın davranış bileşenine bağlar. Demo zombi yumurtasını mevcut fizik ve saldırı bileşenlerine bağlar. Diğer yaratıkların gezinmesi, başlangıç ekipman çeşitleri ve spawner ayarlama sonraki mekaniklerdir. Gerçek istemci kontrolü henüz yapılmadı.

## Orta tuşla eşya seçimi

Envanter modülü orta tuşla blok seçimini işler. Aynı sunucuda `LivingEntitiesModule` kurulduğunda oyuncu, menzilindeki ve istemcisine gönderilmiş bir yaratığın doğurma yumurtasını veya zırh askısının eşyasını seçebilir. Survival ve Adventure modlarında eşyanın aynı bileşenlerle envanterde bulunması gerekir. Creative modunda mevcut yığın kullanılır, bulunamazsa tek eşya oluşturulur. Dolu hızlı erişim çubuğunda seçim büyüsüz slotu tercih eder.

Blok seçimi 26.1'deki blok durumunu dikkate alır. Buğdaydan tohum, duvar meşalesinden meşale, saksıdaki çiçekten çiçek seçilir. Creative modunda Ctrl ile orta tuş kullanıldığında kovanın bal seviyesi korunur. Kayıtlı blok varlığına bağlı içerikler ve desenler bu aşamanın dışında kalır.

## Ateş, savunma ve saldırı

İsteğe bağlı `FireModule` oyuncuların ve uygulamaya ait yaşayan varlıkların yanma süresini ve `on_fire` hasarını yönetir. Demoda Fire Aspect I/II, kabul edilen doğrudan ana ve süpürme vuruşlarında hedefi 4/8 saniye yakar. Kalkanın engellediği veya hasar olayının iptal ettiği darbe yakmaz. Fire Resistance hasarı engeller; süre ve görsel bayrak devam eder. Fire Protection, ekipman sağlayıcısıyla yanma süresini kısaltır; `ArmorEnchantmentsModule` ayrıca ateş hasarına kendi koruma puanlarını uygular.

```python
from mcserver.modules.fire import FireModule

# Aynı sunucuda vitals ve varsa entities/envanter sağlayıcılarını önce kurun.
fire = FireModule(vitals, entities=entities, equipment=inventory.equipment)
server.install(fire)
entities.extra_flags = fire.flags  # NPC'nin ilk/güncel metadata'sı
# PlayerVisibilityModule(..., extra_flags=fire.flags) ile oyuncu görselini bağlayın.
await fire.ignite(player, 4.0)
await fire.extinguish(player)
```

`remaining_ticks(actor)`, `is_burning(actor)` ve `flags(actor)` salt okunur sorgulardır. `ignite` süreyi yalnız uzatır ve değişiklik varsa `True` döner. Native float32 saniye×20 hesabı aşağı yuvarlanır; yaşayan varlığın `burning_time` çarpanı ardından yukarı yuvarlanır. Fire Protection bu attribute'a zırh slotları boyunca katkı verir; süresini sıfıra indirebilir. `burning_time=` senkron sağlayıcısı uygulamanın özel attribute hesabını seçer. Creative/spectator ve native ateşe bağışık türler için kalıcı yanma kaydı ayrılmaz. Bu kayıtlar yalnız yanan aktörlerde bulunur.

Bir tick bir native 1/20 saniyelik simülasyon adımıdır. Hasar, azaltılmadan önceki kalan tick sayısı 20'ye bölündüğünde denenir; yeni doğrudan darbenin dokunulmazlığı ilk ateş darbesini bastırabilir. Geciken event loop için birikmiş hasar darbeleri tekrar oynatılmaz. Boşta görev yoktur; yalnız yanma varken ortak, sınırlı deadline kuyruğu çalışır. Manuel kullanım `auto_tick=False` ve `await fire.tick()` ile mümkündür. Varsayılan sınırlar 1.024 yanan aktör ve 64 hazırlanmış tutuşturmadır. Fire Aspect için kapasite ana hasardan önce ayrılır; doluysa kaynak harcanmaz. İkincil hedefte doluluk önceden kabul edilmiş ana hasarı geri almaz.

Su teması gövde ve gerçek sıvı yüksekliğiyle denetlenir; waterlogged light parlaklığı su derinliği sayılmaz. `wet(actor)` sağlayıcısı ayrıca yağmur veya uygulamanın ıslaklık kuralını bildirebilir. Lavda normal `on_fire` darbesi uygulanmaz. Ölüm, ayrılma, dünya sıfırlaması ve modül kaldırma yanma kaydını temizler. NPC'lerde geç katılan izleyici de `extra_flags` üzerinden doğru bayrağı alır; oyuncularda `PlayerFlagsEvent` çömelme/koşma ile birleştirilmiş güncel görünüşü yayımlar. ZombieLoot'a `burning=fire.is_burning` bağlanır. Demo `--no-fire` ile bu bileşeni kapatır.

Flame I büyülü yay için aynı sunucuda `BowModule`, `ArrowsModule` ve `FireModule` kurulur. Ok uçuşta 2.000 tick boyunca yanabilir. Suya girince söner. Yanan ok, hasarı kabul eden uygun hedefi beş saniye tutuşturur. Fire Protection bu süreye isabet anındaki zırhla uygulanır. Kuru bir mum, mumlu pasta veya kamp ateşi vurulduğunda ilgili bloğun `lit` özelliği açılır. Uygulama, `ArrowsModule(..., can_light=...)` ile ok ve blok koordinatına göre bu değişikliği sınırlayabilir. `--no-fire` ile Flame yayı çekilemez.

Alevli ok, TNT modülü kurulduğunda TNT’yi tutuşturur. Ateş ve lav temasından yeni alev üretme, hava durumuyla ok söndürme ve güneşte zombi yanması açık geliştirme alanlarıdır.

Kılıçlar artık yere basan, yeterince dolmuş, kritik veya sprint darbesi yapmayan ve yavaş hareket eden oyuncuda süpürme alan hasarı uygular. Birincil hedefin genişletilmiş gövdesindeki, saldırganın ayak konumuna üç bloktan yakın diğer yaşayan hedefler etkilenir. İkincil hedefler için duvar ışını aranmaz; bu, 26.1 davranışıdır. Sweeping Edge I–III ve her hedefe ayrı Sharpness/Smite hesabı desteklenir. Alan darbesi silahı ve açlığı ikinci kez harcamaz; süpürme sesi, parçacığı ve itişi yayımlanır.

Bu davranış için mevcut `PlayerCombatModule`, eşleşen `PlayerMotionModule` ve varsa `entities=` sağlayıcısı kullanılır. `movement_speed=` senkron sağlayıcısı native temel 0,1 float32 hareket attribute'unu değiştirebilir; `allied(attacker, target)` ikincil dost hedefleri dışlayabilir. `PlayerSweepEvent` kabul edilmiş ana darbeden sonra alan darbesini iptal edebilir; ana hasar korunur. Olaydaki oyuncu, birincil hedef, adaylar, silah ve yük hazırlanmış bilgidir, değiştirilmez. Her ikincil hasar kendi normal hasar olayını da çalıştırır. Takım, binek ve özel yaratık savunmaları ayrıca uygulanmalıdır.

Ana elde **eşya türü** değişince saldırı yükü sıfırlanır. Aynı türde adet, dayanıklılık veya büyü değişmesi yükü sıfırlamaz. Canonical envanter bunu bildirir. Salt okunur `equipment=` sağlayıcısı değişiklik anında `PlayerEquipmentEvent(player, equipment)` yayımlamalıdır; bildirim yoksa ilk saldırıda fark edilen tür değişimi o anda sıfırlanır. İlk gözlemde saldırının hazır başlaması framework politikasıdır. Yeni kalıcı görev veya genel tick yoktur.

İsteğe bağlı yakın dövüş politikası artık düşüşten kritik vuruşu, koşarak saldırmanın ek itişini, Sharpness/Smite hasarını ve Knockback I/II'yi uygular. Kritik yalnız yeterince dolmuş saldırıda ve doğrulanmış düşüş sırasında gerçekleşir; yerde, suda, tırmanırken, körken veya koşarken uygulanmaz. Kritik taban hasarı 1,5 ile çarpar; yüke göre azaltılan büyü bonusu bunun ardından eklenir. Bu koşullar için eşleşen `PlayerMotionModule` ve gerektiğinde efekt sağlayıcısı bağlanır. Hareket modülü olmadan eski temel itiş yolu kullanılabilir; doğrulanmış düşüş kritiği oluşmaz.

26.1 koşma durumunu `PlayerAction.START_SPRINTING` (1) ve `STOP_SPRINTING` (2) taşır. Girişteki sprint tuşu niyeti bu durumla karıştırılmaz. Hareket ve açlık gözlemcileri görünürlük giriş paketini tüketmeden önce çalışır. Başarılı ek itiş saldırganın sunucu yatay hızını 0,6 ile çarpar ve koşmayı bitirir; ayrı `known_movement` değeri korunur. Kalkanın tümüyle reddettiği vuruş saldırganın hızını/koşmasını/silahını harcamaz. `PlayerSprintEvent` uygulamanın commit edilmiş koşma bildirimidir; görünürlük ve hareket/açlık politikaları bunu izler.

`PlayerCombatModule(..., max_players=1024)` savaş kayıtlarını sınırlar. Mevcut crouch/fly alanları ve yeni sprint durumu tek küçük flag değerinde tutulur. Saldırı yükü aritmetik 20 Hz zaman ızgarasında hesaplanır; genel tick, thread veya bekleyen oyuncu görevi eklenmez. İlk saldırı hazır başlar. Büyüler native normal üst seviyeleriyle sınırlıdır; desteklenmeyen özel seviyelerde atış/vuruş kaynağı harcanmaz. Bane yavaşlığı, özel silahlar ve tam player travel ayrı işlerdir.

Yay normal ok, spektral ok ve iksirli ok kullanır. En az 3 adım çekiş
gerekir. 20 adımda tam güce ulaşır. Ok bir bloğa saplandığında sarsılma
süresi bittikten sonra toplanabilir.

- **Sonsuzluk** yalnızca normal okları korur. Diğer eldeki özel ok
  önceliklidir ve hayatta kalma modunda her atışta bir tane harcanır.
- **Yaratıcı modda** mühimmatsız atış yapılabilir. Harcanmadan atılan
  oklar toplanırken envantere eklenmez.
- **Spektral ok** oyuncuya 10 saniye parlama verir. **İksirli ok**
  oyuncuya süreli etkiyi normal süresinin sekizde biri kadar uygular.
  Bu etkiler için `StatusEffectsModule` kurun. Diğer canlılarda anlık
  iyileştirme ve hasar desteklenir. Saplanan iksirli ok toplandığında
  iksir içeriği korunur.

Kendi oyununda `ArrowsModule(inventory, vitals, entities=entities)` ve ardından `BowModule(inventory, vitals, arrows)` kurulur (`mcserver.modules.arrows` / `mcserver.modules.bows`). Yaşayan varlık sağlayıcısı isteğe bağlıdır. `bow.entity_packets(player)` visibility'nin `extra_packets` sağlayıcısına eklenir. `PlayerShootEvent` atışı iptal edebilir veya sonlu, en çok 32 blok/tick hızını değiştirebilir. Demo `--no-bows` ile bu iki modülü kapatır; çıplak `Server` bunları kurmaz.

Güç, Yumruk ve Kırılmazlık büyüleri desteklenir. Alev büyüsü için
`FireModule` gerekir. Boş istemci adımı, atışa aktarılan hareketi sıfırlar.

Varsayılan ok sınırları: 128 kayıt, oyuncu başına 64 görünür ok, 1.024 oyunculuk çarpışma indeksi. Bir tur en çok 32 uçuş adımı ve yumuşak 3 ms CPU bütçesi kullanır. ACK edilmiş izleyicisi olmayan chunk'ta uçuş durur; bu framework'ün yük politikasıdır. Saplanmış ok için 7 tick sarsılma ve 1.200 tick'e denk gelen 60 saniyelik ömür kullanılır. Uçuş veya son tarih yokken worker yoktur; saplanmış oklar için sürekli 20 Hz döngü kurulmaz. Ham `instance.set_block` olay yaymaz; otomatik saplanma güncellemesi için `BlocksChangedEvent` yayımlanır veya `auto_tick=False` ile elle `tick()` çağrılır.

İsteğe bağlı `PlayerMotionModule(vitals, equipment=inventory.equipment)` artık oyuncunun sunucudaki itiş vektörünü de tutar. Normal PvP ve zombi darbelerinde hedefin mevcut yatay hızı, yerde/havada olması ve Netherite geri itilme direnci kullanılır. `velocity(player)` sunucu vektörünü okur; `await set_velocity(player, (vx, vy, vz))` uygulamanın belirlediği vektörü yayımlar. Sunucunun itiş vektörü konum paketlerinden türetilmez. Atışa devredilen kabul edilmiş hareket farkı ayrı `known_movement(player)` değeridir. Tam native travel/yerçekimi/sürtünme simülasyonu henüz yoktur; uygulamanın hız politikası bu vektörü güncelleyebilir. Demo `--no-player-motion` ile bu bileşeni kapatır.

26.1'in kalkan çarpışması kalkanı tutan oyuncuya uygulanır. İlk 0,5 kuvvetinden sonra, uygun darbe dokunulmazlığı durumunda normal darbe itişi de hesaplanır. Tam engellenen vuruş native `needsSync` yoluna uygun olarak yalnız önceden görünür izleyicilere hız paketi yollar; sahibine normal hasarın `hurtMarked` hız paketi gönderilmez. Temel PvP'deki `Player.causeExtraKnockback` yolu ise hız paketini yalnız hedefin sahibine yollar ve sunucunun önceki hız snapshot'ını korur. Normal okların itişi ve Punch artık desteklenir; delme ve tam native hareket motoru ayrıca uygulanmalıdır.

Demoda oyuncu zırhı, kabul edilen ham hasara göre parça başına en az 1, normalde `floor(hasar / 4)` dayanıklılık harcar. Kırılan parça envanterden kalkar ve diğer oyunculara güncellenir. Kırılmazlık zırha özgü olasılığı kullanır. Elytra darbeden aşınmaz; Netherite parçalar ateş hasarından aşınmaz. Kalkanın engellediği veya uygulamanın iptal ettiği darbe zırhı aşındırmaz.

Kendi oyununda `PlayerArmorModule(vitals, inventory)` kurulur (`mcserver.modules.player_armor`). Kurulduğunda `vitals.damage`, oyuncuya yönelen `PlayerAttackEvent.damage` ve `PlayerDamageEvent.amount` **zırhtan önceki ham miktarı** kullanır. Modül zırh indiriminin sahibidir; yakın dövüş ve zombi modülleri bunu ikinci kez uygulamaz. `ArmorEnchantmentsModule` ayrıca Protection/Feather Falling sağlar. Zırh modülü kurulmadan eski salt okunur ekipmanla yakın dövüş indirimi kullanılabilir. Demo seçeneği `--no-armor` yeni koruma/aşınma politikasını kapatır.

Zırh politikası görev, genel tick veya oyuncu başına kalıcı aşınma kaydı oluşturmaz. Hasar türünün zırhı atlaması, darbe dokunulmazlığı sırasında yalnız ham farkın kabulü, düşen blok/örs için ön kask aşınması, ateşe direnç, absorption ve Resistance/Protection sırası hedef 26.1 verisinden doğrulanır. Özel eşya component değiştirmeleri, Breach/piercing ve yaratık zırhı bu modülün kapsamına dahil değildir.

Demoda kalkan ana veya ikinci elde kullanılabilir. Kaldırıldıktan 0,25 saniye sonra önden gelen uygun hasarı engeller. Engellenen ham hasar en az 3 ise kalkanın dayanıklılığı `floor(1 + hasar)` kadar azalır; Kırılmazlık bu maliyeti azaltabilir. Balta kalkanı beş saniye devre dışı bırakır. Arkadan gelen veya hedef sürümün `bypasses_shield` etiketindeki hasar geçer. Engellenen vuruş saldırganın silahını aşındırmaz.

Kendi oyununda `ShieldModule(inventory, vitals)` kurulur. `entity_packets(player)` geç katılan izleyicilerin kullanım pozunu alması için visibility'nin `extra_packets` sağlayıcısına eklenir. Demo bunu kurar; `--no-shields` kapatır. Kalkan/yemek kullanımı aynı oyuncuda tek sahip üzerinden yönetilir. İtiş için eşleşen `PlayerMotionModule` kurulur. Mermi delme ve özel kalkan component'leri sonraki işlerdendir.

Survival ve adventure yakın dövüşünde silah dayanıklılığı azalır. Kılıçlar vuruşta 1, baltalar ve yaygın kazı aletleri 2 puan harcar. Kırılmazlık (Unbreaking) harcanan puanı hedef sürümün olasılığıyla azaltır. Creative oyuncu eşyasını aşındırmaz. Son vuruştaki büyülü silah zombi ganimetinde kullanılır, sonra kırılır. İptal edilen veya hasar vermeyen vuruş silahı aşındırmaz.

Kendi oyununda `PlayerCombatModule(vitals, inventory=inventory, entities=entities)` canonical envanteri de günceller. Yalnız `equipment=` ile bağlanan mevcut salt okunur ekipman sağlayıcısı desteklenir. Survival kazması aynı Kırılmazlık hesabını kullanır. Kırılan ana el eşyası için native 47 efekti ve envanter güncellemesi gönderilir. Tam kalkan/mızrak davranışları ayrıca uygulanmalıdır.

Demoda ekipmansız zombi öldüğünde çürük et düşebilir. Öldüren oyuncu veya son beş saniye içinde hasar vermiş bir oyuncu varsa yetişkin 5, yavru 12 XP verir. Uygun oyuncu dünyadaysa demir külçesi, havuç veya patates de çıkabilir (büyüsüz olasılık %2,5). Looting ganimeti artırır. Doğrudan Fire Aspect darbesi veya gerçek yanma durumu çıkan patatesi pişirir. Eşyalar yarım saniye sonra toplanabilir.

Kendi oyununda `ZombieLootModule(entities, items=items, experience=xp)` kurabilirsin. Sağlayıcılardan yalnız biriyle de çalışır. Demoda `--no-zombie-loot` bu ödülleri kapatır. Bu politika binitsiz ve ekipmansız yetişkin/yavru zombiyi kapsar. Ekipman ve binici ganimetleri ayrı mekaniklerdir. Uygulaman yanmayı izliyorsa `burning=` ile yaşayan varlığın yanma durumunu bildiren senkron bir fonksiyon verebilirsin.

Demo arazisinde iki derinlikte kuru mağara geçitleri, bazı bölgelerde bunları birleştiren inişler ve karaya açılan ağızlar bulunur. Odalarda tüf, kalsit veya damlataş bloklarına rastlanabilir. Örneğin `python run.py --gamemode 0 --seed 42` ile yaklaşık **X=-264, Y=66, Z=287** konumunda derin kata inilebilen bir ağız vardır. Damarları koruyup mağaraları kapatmak için `--no-caves` ya da `LandscapeGenerator(seed, caves=False)` kullanılır. Dağılım ve geçit şekilleri bu generator'a özgüdür.

Survival ve creative blok kırma işlemleri, aynı instance içinde chunk'ı onaylamış ve 64 bloktan daha yakında olan diğer oyunculara kırılan bloğun ses ve parçacık efektini gönderir.

Yeni `LandscapeGenerator` dünyalarında kömür, bakır, demir, altın, kızıltaş, lapis, elmas ve zümrüt damarları bulunur. Derin katmanlarda ana kayaç deepslate olur. Seed ve koordinatlar damarı belirler. Dağılım bu framework'e özgüdür. Var olan instance'ta generator değiştirilirse üretilmiş chunk'ları yenilemek için `instance.invalidate()` kullanılır.

Survival demosunda doğru kazmayla kırılan cevher ganimet verir. Silk Touch cevher bloğunu korur; Fortune cevher türüne göre eşya sayısını artırır. `SurvivalModule(inventory, items, experience=xp)` ödül veren cevherlerden XP küreleri de çıkarır. Ham metal cevherleri kazarken XP vermez. Eşya veya XP için yer yoksa blok kırılmaz ve kazma aşınmaz. Demo için `python run.py --gamemode 0` kullanabilirsiniz.

Demo zombisi yakındaki Survival ve Adventure oyuncularını sınırlı yol araması
ve mevcut fizikle takip eder, yakınken saldırır. Ayrı doğma modülü uygun
karanlık Overworld konumlarında yetişkin zombi, normal iskelet ve Creeper oluşturabilir.

```python
from mcserver.modules.zombies import ZombieModule

# entities, motion ve vitals aynı server'a kurulmuş sağlayıcılardır.
zombies = ZombieModule(motion, vitals, equipment=inventory.equipment)
server.install(zombies)
entity = entities.create(instance, 'zombie', (8.5, 64., .5))
zombies.track(entity)  # gerekiyorsa fizik takibini de kurar
await entities.refresh(instance=instance)
```

`equipment` isteğe bağlıdır; verilmezse oyuncu zırhsız kabul edilir.
`auto_tick=False` / `await zombies.tick()` uygulamanın sürdüğü yolu sağlar.
`forget(entity)` AI'yı bırakır, fizik devam eder. Ölüm/kaldırma/fizik takibini
bırakma beyni temizler; parent kaldırma AI'yı da kaldırır. Kaynak hatası ve
iptal tanısı `worker_error`, onarım sonrası `resume()` içindedir. Ham dünya
değişimleri anlık yol geçersizleştirme olayı üretmez; fizik engeli korur,
periyodik yeniden arama yolu onarır. Hareket eden hedef için mevcut arama
bitince yeni hedef koordinatları değerlendirilir; rota en çok bir saniye
sonra yeniden aranır. Bunlar native navigation motorunun tamamı değildir.

## İskeletler

```python
from mcserver.modules.skeletons import SkeletonModule, SkeletonLootModule

# motion, vitals ve entities kullanan arrows önceden kurulmuş olmalı.
skeletons = SkeletonModule(motion, vitals, arrows)
server.install(skeletons)
archer = entities.create(instance, 'skeleton', (0.5, 64.0, 8.5))
skeletons.track(archer)
await entities.refresh(instance=instance)

server.install(SkeletonLootModule(entities, items=items, experience=experience))
```

Normal iskeletler uygun görüşteki Survival ve Adventure oyuncularını hedefler.
20 tik boyunca yayı çeker. Atıştan sonra yeni çekişe Normal ve Easy'de 40,
Hard'da 20 tik sonra başlar. Peaceful'da hedef almaz. Yakındayken yan adım atar.
Oklar normal mermi fiziğini izler ve yerden toplanamaz. Ganimet modülü kemik
ve ok düşürür, oyuncu kredisi varsa 5 XP verir.

Demoda `/spawn skeleton` veya iskelet yumurtasıyla deneyebilirsiniz.
`--no-ai` ve `--no-bows` yay saldırılarını, `--no-skeleton-loot` ganimeti kapatır.
`auto_tick=False` ile uygulama `await skeletons.tick()` çağırabilir.
Sınırlı yol araması, düzenli iskelet davranışının bir parçasını uygular.
Güneşten kaçma, doğarken rastgele ekipman ve Stray/Bogged saldırıları bu modülün dışında.

## Creeper ve patlamalar

```python
from mcserver.modules.creepers import CreeperModule, CreeperLootModule
from mcserver.modules.explosions import ExplosionsModule

# vitals, entities, motion ve isteğe bağlı items önceden kurulur.
blasts = ExplosionsModule(vitals, entities=entities, items=items)
server.install(blasts)
creepers = CreeperModule(motion, blasts)
server.install(creepers)
actor = entities.create(instance, 'creeper', (4.5, 64., .5))
creepers.track(actor)
await entities.refresh(instance=instance)

server.install(CreeperLootModule(entities, items=items, experience=experience))
```

Creeper görüş hattındaki oyuncuya yaklaşır. Fitil üç bloktan yakında başlar
ve 30 tikte dolar. Siper veya yedi bloktan fazla uzaklık fitili geri sarar.
Çakmak ve ateş topu fitili elle ateşler. Yıldırım patlama yarıçapını üç
bloktan altıya çıkarır. Oyuncu öldürürse barut ve XP alabilir.

Demoda `/spawn creeper`, doğma yumurtası ve karanlık Overworld doğması
bu davranışı kullanır. `--no-explosions` patlama ve Creeper davranışını,
`--no-creeper-loot` ölüm ganimetini kapatır.

Uygulama `await blasts.explode(instance, (x, y, z), 3.)` ile patlama
başlatabilir. `ExplosionEvent` öneriyi iptal edebilir veya blok hasarını
kapatabilir. Creeper için `mob_griefing`, ganimet için `block_drops`
ve patlama türünün ganimet azalması kuralı uygulanır. Bölme tabanlı blok
güncellemeleri geç katılan oyuncunun chunk verisine de yansır.

Patlama işlemi aynı anda en fazla iki öneri, 64 hedef ve 2.048 hedef blok
planlar. Eşya veya değiştirilmiş chunk kapasitesi dolduğunda arazi korunur.
Kayıtlı blok varlıkları korunur. TNT modülü kurulduğunda etkilenen TNT
blokları zincire eklenir. Yaratık kafaları ve özel blok varlığı ganimeti açıktır.

## Dünyalar arası geçiş ve Nether portalı

```python
from mcserver.modules.nether_portals import NetherPortalModule

nether = server.create_instance(
    'nether', dimension='minecraft:the_nether', biome='minecraft:nether_wastes',
)
portals = NetherPortalModule(overworld, nether)
server.install(portals)

# Uygulama var olan obsidiyen çerçeveyi içeriden bir koordinatla ateşleyebilir.
frame = await portals.activate(overworld, (3, 64, 0))

# Oyun kuralı kendi transferini düzenleyebilir.
accepted = player.transfer(nether, position=(1.5, 64.0, 1.5))
```

`Player.transfer` başka bir instance’a geçişi sıraya alır ve kabul
bilgisi döndürür. Konum verilmezse hedefin doğma noktası kullanılır.
`PlayerWorldChangedEvent` üyelik ve konum kesinleştiğinde gelir.
İstemcinin yeni chunk’ları onayını `PlayerViewEvent` ile izleyin.
Canlı geçişte oyuncunun envanteri, sağlığı, XP’si ve etkileri taşınır.
Yaşam modülü ölümde başlangıç dünyasına dönüp kayıtlı yatağı değerlendirir.

`python run.py --nether --demo-portals` doğma noktasının yakınına bir portal yerleştirir
ve biyomlu Nether arazisini açar. Oyuncular 2×3 ile 21×21
arasında bir obsidiyen iç alanını çakmak veya ateş topuyla tutuşturabilir.
Survival’da bekleme varsayılan olarak 80 tik, Creative’de 0 tiktir.
Nether’a giderken yatay koordinatlar 8’e bölünür ve dönüşte 8 ile çarpılır.
Modül yakındaki kayıtlı portalları arar ve uygun boş alan bulursa çıkış
inşa eder. `NetherGenerator` ile ilk tercih iki tarafında yürünebilir alan
bulunan kuru bir zemindir. Böyle bir yer yoksa oyuncu için obsidiyen
platform kurulabilir. Dünya sınırı veya kapasite buna da izin vermiyorsa
oyuncu kaynak dünyada kalır.

`GameRulesModule(extra_rules=PORTAL_RULES)` portal girişine ve bekleme
sürelerine ait kuralları sunar. `--nether` bu kuralları demoda ekler.
Boyutlar ilk girişten önce oluşturulabilir. Çıkış araması sınırlı bir alanı tarar.

### Canlıların Nether yolculuğu

Demo, canlılar ve Nether açıkken iki yönlü geçişi etkinleştirir.
Kendi sunucunuzda kurulu `LivingEntitiesModule` örneğini portal modülünü
oluştururken verin. `entities` verilmezse yalnızca oyuncular taşınır.

```python
portals = NetherPortalModule(overworld, nether, entities=living)
server.install(portals)
```

Canlı gövdesi portal alanına girince geçiş sıraya alınır. Modül her
adımda en fazla 64 teması işler ve en fazla bir kez yeni çıkış yeri arar.
`auto_tick=False` kullanıyorsanız `await portals.tick()` çağırın.
Nether’a giriş kuralı canlılar için de geçerlidir. Oyuncuların bekleme
süreleri canlılara uygulanmaz.

Çıkışta canlının genişliği ve yüksekliği dikkate alınır. İki bloktan geniş
veya üç bloktan yüksek canlılar için yeterince büyük bir çıkışın önceden
açılmış olması gerekir. Canlılar için yeni çıkış açılırken mevcut yapılar
kazılmaz. Uygun alan bulunamazsa canlı kaynak dünyada kalır.
Ejderha, Wither ve oyuncu taşıyan binekler geçemez.

Çıkış portalında kalan canlı geri sıçramaz. Tekrar geçiş için portalı
terk edip 15 saniye beklemesi gerekir. Bu sırada portal modülü boşta
çalışmaz. Hedefteki oyuncu ilgili chunk grubunu onaylayınca canlıyı görür.

## Fırlatılan eşyalar

`ThrowablesModule` kartopu, yumurta, Ender incisi, deneyim şişesi,
fırlatılabilir iksir, kalıcı iksir, rüzgâr yükü ve Ender Gözü’nü yönetir.
Önce envanter ve sağlık modüllerini kurun. Canlılara isabet ve yumurtadan
civciv çıkması için aynı sunucudaki canlı modülünü de bağlayın.

```python
from mcserver.modules.throwables import ThrowablesModule

throws = ThrowablesModule(inventory, vitals, entities=entities, max_projectiles=128)
handle = server.install(throws)
shot = await throws.spawn_from(world, "snowball", (0.5, 70., 0.5), (1.5, 0., 0.))
```

`spawn_from` verilen konum ve hızla doğrudan atış oluşturur. Oyuncu
envanterini değiştirmez. Hız en fazla 32 blok/adım olabilir. Uçuş sınırı
dolduğunda çağrı `None` döndürür. Oyuncu bu sırada eşya kullanırsa
envanteri korunur, bekleme süresi başlamaz ve kullanım sayacı artmaz.

- Kartopu ve yumurta cam panel gibi ince yüzeylere de çarpar. Yumurta
  dört civciv çıkaracaksa tümü için boş yer gerekir.
- Ender incisi, çarpılan yüzeyin oyuncuya bakan tarafına sığacak yer
  arar. Oyuncu sığmazsa ışınlanmaz ve inci hasarı almaz.
- `PlayerMotionModule` ile ayağınıza doğru rüzgâr yükü atarak
  sıçrayabilirsiniz. Katı bir engelin arkasındaki hedef itilmez.
- Su iksiri yakındaki ateşi söndürür. `FireModule` kuruluysa yanan
  oyuncu ve canlıları da söndürür. Oyunculardaki süreli etkiler için
  `StatusEffectsModule`, deneyim şişeleri için `experience=` ile
  `ExperienceModule` bağlayın.
- Patlayıcı iksirlerde şişeyle hedefin çarpışma kutuları arasındaki
  mesafe arttıkça anlık hasar, iyileştirme ve süreli etkilerin süresi
  azalır. Hesaplanan süre 20 adım veya daha kısaysa etki uygulanmaz.
  Sonsuz süreli etkiler bu sınırdan muaftır. Anlık iyileştirme ve hasar
  için `VitalsModule` yeterlidir.

### Kalıcı iksirler

Etki taşıyan kalıcı iksir çarptığında şişenin yerini 3 blok yarıçaplı
bir bulut alır. Bulut 10 adım bekler, ardından her 5 adımda bir alanı
tarar. Aynı hedefe yeniden etki etmesi için 20 adım geçmesi gerekir.
Bulut zamanla daralır ve her uygulamada yarıçapı yarım blok daha azalır.
Kaybolana kadar `max_projectiles` sınırında bir yer tutar.

Süreli etkiler oyunculara normal sürenin dörtte biri kadar uygulanır.
Diğer canlılar için şimdilik yalnızca anlık iyileştirme ve hasar desteklenir.
Bu iki etki ölümsüz türlerde tersine döner. İksirin özel rengi varsa
bulut o rengi alır. Aksi hâlde görünür etkilerin renkleri, seviyelerine
göre ağırlıklandırılarak karıştırılır.

## Ender Gözü

`ThrowablesModule(inventory, vitals)` kurulu bir dünyada Ender Gözü’nü
havaya fırlatabilirsiniz. `LandscapeGenerator` üzerindeki en yakın doğal
kalenin portal odasını gösterir. Yakında hedefe doğru alçalır. Uzakta
12 blok ileri ve 8 blok yukarı yönelir. Göz çerçeveye bakarken havaya
fırlatılmaz. Boş çerçeveye göz takmak için ayrıca `EndPortalModule` ve
ilgili blok etkileşimi modülü gerekir.

Hedef bulunamadığında veya uçuş sınırı dolduğunda eşya harcanmaz.
Creative’de sayı korunur. Göz 81. adımda %20 olasılıkla kırılır.
Diğer durumda gözün toplanabilmesi için `ItemEntitiesModule` kurun.
Bu modül varsa uçuş başlamadan önce bir eşyalık yer ayrılır. Yer yoksa
envanter değişmez. İstatistik modülü başarılı kullanımı sayar.

## End portalı

`python run.py --end --demo-portals` doğma noktasının yakınında uygun alan bulursa bir çerçeve kurar.
Envanter açıkken dokuzuncu hızlı erişim yuvasındaki Ender Gözü’nü boş
çerçeveye takın ve halkanın ortasına atlayın. End’de iniş platformundan batıya
gidince dönüş portalı bulunur. İlk dönüşte Minecraft jeneriği açılır.
Jenerik kapanınca oyuncu geçerli çapasına, yatağına veya başlangıç noktasına döner.

```python
from mcserver.modules.end_portals import EndPortalModule

portals = EndPortalModule(overworld, end)
server.install(portals)
await portals.open_exit((92, 49, 0))
```

Uygulama `open_exit` ile dönüş portalının ne zaman açılacağını seçer.
On iki gözü olan içe bakan bir çerçeveyi `open_ring` ile de açabilir.
Survival’da göz harcanır ve portal alanındaki sıradan blokların ganimeti
kurulu eşya modülüyle düşer. Blok varlıkları korunur. İniş platformu
kapandığında oyuncu kaynak dünyada kalır.

### Canlıların End yolculuğu

Demo, canlılar ve End açıkken iki yönlü geçişi etkinleştirir. Kendi sunucunuzda
canlı modülünü portal modülüne bağlayın. `entities` seçeneğini boş bırakırsanız
portalı yalnızca oyuncular kullanır.

```python
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.end_portals import EndPortalModule

living = LivingEntitiesModule()
server.install(living)
portals = EndPortalModule(overworld, end, entities=living)
server.install(portals)
```

Canlı, açık portal yüzeyine gövdesiyle temas edince End platformuna gider.
Dönüş portalı onu Overworld’ün başlangıç noktasına getirir. Hedefte zemin
yoksa veya gövdesi blokların içine girecekse kaynak dünyada kalır.
Tekrar geçiş için 15 saniye beklenir. Ejderha, Wither ve üzerinde oyuncu
bulunan binekler bu portaldan geçmez. [Nether portalı](#canlıların-nether-yolculuğu)
ayrı olarak etkinleştirilebilir.

`await living.spawn(...)` ve `await living.move(...)` temasları kendi
yayınlarında işler. Çok sayıda canlıyı `living.create(...)` ile eklediğinizde
`await living.refresh(instance=overworld)` çağırın.

Bir oyun kuralı için konumu kendiniz belirlemek isterseniz
`await living.transfer(mob, hedef, (x, y, z))` kullanabilirsiniz.
Bu çağrı dünya ve koordinat sınırlarını denetler. Güvenli zemin seçimi
uygulamaya aittir. Başarılı geçişte kimlik, sağlık, yaş ve yön korunur.
Hız ve birikmiş düşüş mesafesi sıfırlanır.

## Ender Dragon ve Wither

Demo, End’e ilk girişte bir ejderha ve yedi kule kristali oluşturur.
Özel bir dünyada `EndGenerator(seed, bedrock_caps=True)` kullanırsanız
kristallerin altındaki bedrock doğrudan araziye eklenir. Böylece ilk
karşılaşmada yedi kule için blok deposunda ayrı chunk tutmak gerekmez.
Varsayılan üretici kulelerin tepesinde End çubuğu kullanır.

Ejderha merkezden 128 blok, Wither kendi konumundan 64 blok içinde
oyuncu varken hareket eder. Menzilden ayrıldığınızda sağlık çubuğu
kapanır. İzleyicisi olan bir karşılaşma veya uçan ateş topu kalmadığında
`BossesModule` otomatik simülasyonu durdurur. `auto_tick=False` seçerseniz
oyun kodunuz `await bosses.step()` ile karşılaşmaları ilerletebilir.

İlk zaferde dönüş portalının üstünde bir ejderha yumurtası belirir.
Ejderhayı tekrar çağırmak için açık portalın dört ana yönünde,
merkezden üç blok uzaktaki bedrock üzerine birer End kristali koyun.
Kristal olan bir yere tekrar tıklamak ikinci eşya harcamaz.
Oklar, önlerine bir blok veya canlı çıkmadığında ilk kristali kırar.

`BossesModule` varsayılan olarak tüm dünyalarda toplam 256 kristal tutar.
`max_crystals` ile bu sınırı değiştirebilirsiniz. Yeni ejderhaya veya
yenilenecek kule kristallerine yer yoksa dört kristal yerinde ve portal
açık kalır. Zafer anında blok deposuna sığmayan dönüş portalı, End’e bir
sonraki girişte yeniden denenir. XP ikinci kez verilmez.

## Ateş topları ve Wither kafatasları

Atışlar her adımda izledikleri yol üzerindeki ilk bloğa, oyuncuya veya
canlıya çarpar. Çitin taşan kısmı atışı durdurur. Kısa çim ve su durdurmaz.
İstemci ilgili chunk’ı onayladığında uçuşu o anki konumdan görür.
Ghast ateş topuna vurarak onu baktığınız yöne geri gönderebilirsiniz.
Katı blokların arkasındaki ateş toplarına ve End kristallerine vuramazsınız.

- `FireModule` kuruluysa Blaze’in küçük ateş topu hasar alan hedefi
  tutuşturabilir. Blok yüzeyinde ateş oluşması için `FirePhysicsModule`
  ve o yüzde ateşi destekleyen bir blok gerekir.
- `StatusEffectsModule` açıksa Wither kafatası isabeti, hasar alan oyuncuya
  200 oyun adımı boyunca Wither II uygular. İptal edilen hasar etki vermez.
- `mob_griefing` kapalıyken canlıların ateş topları blokları tutuşturmaz.
  Ghast ve Wither patlamaları blokları kırmaz.

`BossesModule.spawn_fireball` en fazla 32 blok/adım hız kabul eder.
Varsayılan `max_projectiles=128` sınırına ulaşıldığında çağrı `None` döndürür.
Atışlar en fazla 200 adım uçar. Geri yansıtma bu süreyi yeniden başlatır.

## End geçitleri

End açıkken demo, ejderha yenildiğinde merkezdeki dönüş portalını etkinleştirir
ve ana adanın çevresinde bir geçit açar. Dört kristalle ejderha yeniden
çağrılınca merkez portalı kapanır. Önceki dış geçitler açık kalır.
`/locate end_gateway` bulunduğunuz End dünyasına kayıtlı en yakın geçidi bulur.

Geçide girdiğinizde veya içinden Ender incisi attığınızda dönüş ucu ilk kez
üretilir. Oyuncu bakış yönünü ve hızını korur. İnci hedefte durur ve yere
değdiğinde sahibini taşır. Kullanılan uç 40 oyun adımı boyunca bekler.
İniş için çevredeki beş blok içinde güvenli zemin, ardından geçidin üstü
denenir. Güvenli alan bulunamazsa geçiş yapılmaz.

Özel bir End dünyasında iki boş konumu elle bağlayabilirsiniz. Bu örnek
yalın bir sunucuda, `end` oluşturulduktan sonra çalışır.

```python
from mcserver.modules.end_gateways import EndGatewayModule

gateways = EndGatewayModule(max_pairs=20)
handle = server.install(gateways)
opened = await gateways.open_pair(end, (16, 105, 16), (512, 105, 512))
```

Demo profilinde mevcut modüle `server.service("end_gateways")` ile erişin.
Her iki çerçevenin 3×5×3 alanı da boş olmalıdır. Konumlar çakışırsa,
dünya sınırı aşılırsa veya depoda yer kalmazsa `open_pair` hiçbir blok
değiştirmeden `False` döndürür. Bir uç silindiğinde bağlantı kaydı iki
yönde kalkar. Diğer uçtaki bloklar yerinde kalır.

Özel bağlantılar ve ejderhayla açılan geçitler aynı kapasiteyi paylaşır.
Bağlantılar bellekte tutulur. Boşta yinelenen ışın efekti henüz uygulanmadı.

### Canlılar ve eşyalar

Aynı End dünyasındaki iki uç arasında canlılar, düşen eşyalar ve deneyim
küreleri de geçebilir. Ejderha ve Wither geçemez. İniş yerinde varlığın
gövdesine göre boşluk aranır. Yön, hız, eşya miktarı, toplama gecikmesi,
kalan ömür ve deneyim değeri korunur. Geçişten sonra varlık için 300,
oyuncu taşıyan canlı binek için 10 oyun adımı beklenir. Geçidin kendi
40 adımlık bekleme süresi ayrıca uygulanır.

`VehiclesModule` kuruluysa canlı binek, sürücüsü ve varsa ikinci yolcusu
birlikte taşınır. Yolcular için de baş mesafesi kontrol edilir. Hedefte
bineği ilk kez gören istemci biniş sırasını da alır. Geçitler aynı End dünyasında çalışır.
Overworld ile End arasındaki yolculuk için [End portalı](#canlıların-end-yolculuğu) kullanılır.

`await living.spawn(...)` ve `await living.move(...)` geçişi kendi
yayınlarında tamamlar. `living.create(...)` ile toplu oluşturma yaparken
`await living.refresh(instance=end)` çağrısı bekleyen temasları işler.

### Tekne, sal ve vagonlar

`VehiclesModule` ile normal tekne ve sallara iki oyuncu, sandıklı olanlara
bir oyuncu binebilir. Binilebilir vagon tek kişiliktir. End geçidinden
geçen araç kendi kimliğini, hızını, yönünü, yükünü ve yolcu sırasını
korur. Tekne sürücüsü göreli hız ve dönüş paketi alır. İkinci yolcu ve
raylı vagon yolcusu mutlak değerleri alır. Kaynak tarafta kalan oyuncunun
araç menüsü kapanır. Hedefteki izleyiciler aracı yalnız ilgili chunk'ı
aldıklarını onayladıktan sonra görür.

```python
from mcserver.modules.vehicles import VehiclesModule

vehicles = VehiclesModule(inventory, items=items)
server.install(vehicles)
cart = await vehicles.spawn_vehicle(end, "chest_minecart", (3.5, 64.0, 5.5))
```

Örnekte `inventory` ve `items` önceden kuruludur. Hazır demoda mevcut
modüle `server.service("vehicles")` ile erişebilirsiniz. Blok hunileri
sandıklı vagon ve huni vagonunun gerçek envanterine erişir. Otomatik
aktarımda açık menüler aynı miktarı gösterir. Eski pencere durumu ile
gelen tıklamada istemci güncel içeriği tekrar alır.

Otomatik modda sabit araçlar hareket döngüsünden çıkar. Zemin veya ray
değişikliği, yakındaki düşen eşya ve sürücü girişi ilgili aracı yeniden
harekete geçirir. Kodunuz bekleyen bir araca doğrudan hız verdiğinde
`vehicles.wake(cart)` çağırın. `auto_tick=False` kullanan uygulama
`await vehicles.step()` çağrılarını kendisi yönetir.

Vagonlar rayın iki kenar orta noktası arasında ilerler. Dönüşte kalan
mesafeyi bağlı raya taşır, rampada yüksekliği konuma göre değiştirir.
Yatay harekette blokların çarpışma şekilleri ve aracın gövde ölçüleri
kullanılır. Sürücü tekneyi bir engelin arkasına taşımaya çalışırsa
sunucu son geçerli konumu geri gönderir. Araç sınırı dolduğunda
yerleştirme oyuncunun eşyasını tüketmez.

Boş tekneler merkezlerindeki su seviyesine göre yükselir veya alçalır.
Su seviyesi değiştiğinde ilgili tekne yeniden hareket eder. Dikey düşüşte
destek kontrolü aracın merkezini esas alır. Dönüşler düz çizgi parçalarıyla
yaklaşık hesaplanır. Akıntının tekneyi sürüklemesi, komut bloklu vagon ve
yaratık üreticili vagon desteklenmiyor.

## TNT

```python
from mcserver.modules.tnt import TntModule

tnt = TntModule(blasts)
server.install(tnt)
await tnt.prime(instance, (3, 64, 0))  # Bu konumda yerleştirilmiş TNT olmalı.
```

Yerleştirilmiş TNT’yi çakmak, ateş topu, redstone veya alevli ok
ateşleyebilir. Survival’da araç aşınması veya ateş topu tüketimi blok
değişikliğiyle birlikte kesinleşir. Kararsız TNT Survival’da kırıldığında
ateşlenir. Yeni ateşlenen TNT 80 tik sonra 4 blok yarıçaplı bir patlama
oluşturur. Zincire katılan TNT 10–29 tik bekler.

`tnt_explodes` ateşleme ve patlamayı denetler.
`tnt_explosion_drop_decay` varsayılan olarak kapalıdır. Demo bu kuralları
oyun kuralları ekranına ekler. `--no-tnt` modülü, `--no-explosions`
patlama altyapısını da kapatır. TNT, `--no-ai` ile de çalışır.
İstemci geç katıldığında TNT’nin kalan
fitil süresini alır. Sahibi ayrılırsa hasar kaydında TNT kimliği kalır.

Varsayılan bütçe 64 ateşlenmiş TNT’dir. Yer ayrılamayan zincir adayları
blok olarak kalır. Fizik havada ve katı bloklarda çalışır. Su akıntısıyla
itilme, portal geçişi ve dağıtıcıdan ateşleme açıktır.

## İsteğe bağlı canlı varlık fiziği

```python
from mcserver.modules.entities import LivingEntitiesModule
from mcserver.modules.living_physics import LivingPhysicsModule

entities = LivingEntitiesModule()
server.install(entities)
motion = LivingPhysicsModule(entities)
server.install(motion)
zombie = entities.create(instance, 'zombie', (2.5, 70., .5))
motion.track(zombie)
await entities.refresh(instance=instance)  # mevcut izleyicilere ilk gösterim
motion.knockback(zombie, (1., 0.), strength=.4)
```

`LivingEntity.position`, `velocity`, `on_ground` salt okunur. Yazım:
`entities.move` (teleport/reset), `motion.velocity` (blok/tick, eksen başına ±4)
ve `motion.knockback`. İzlenmeyen entity durağan kalır. Demo hedefi ve seçilmiş
kara türleri için `/spawn` fiziği açıkça seçer; `--no-entity-physics` kapatır.
AI/doğal spawn kurulmaz. Başarılı melee geri itmeyi hasarla aynı commit'te
kaydeder; iptal/eski plan itmez. Ağ iptalinde kaynak hasar/hız geri alınmaz.

Varsayılan sınırlar: 256 izlenen varlık, adımda 32 gövde ve yumuşak 3 ms iş,
ortak 2048 state cache'i, gövdede 4096 hücre/512 kutu. Genişlik ≤4, yükseklik ≤8.
Yoğunlukta adil sıra korunur, simülasyon zamanı yavaşlayabilir. İş varken tek
20 Hz hedefli worker; uyuyan gövdeler için timer yok. Kurulum sırasında track
edilen işler ilk oyuncu katılımında veya `resume()` ile başlar.
`auto_tick=False` ve `await motion.step()` uygulamanın sürdüğü yolu sağlar.

Gameplay blok değişimi yakındaki gövdeyi uyandırır; ham `set_block` olay
üretmez, ardından `motion.wake(zombie)` çağır. Kaynak hatası/worker iptalinde
sıra korunur; tanı `worker_error`, onarım sonrası `resume()`. `forget(entity)`
izlemeyi bırakır; kaldırılan/ölen varlık otomatik bırakılır. Instance kaldırmadan
önce uygulamaya ait entity'leri `await entities.clear(instance)` ile temizle.

İlk kara fiziğinin sınırları: yapılandırılabilir sabit sürtünme (varsayılan
0.6), buz/slime yüzey politikası değil. Step-up/zıplama, yüzme/akış,
entity-entity collision, düşme hasarı, effect/gravity attribute ve AI gerekir.
Dimension altından çıkan gövde kaldırılır; native void hasarı değildir.
Yeni GUI kontrolü yapılmadı.

## Doğal düşman doğması, ışık sorgusu ve dünya saati

Gece açık arazide denemek için demoyu şu ayarlarla başlatın.

```bash
python run.py --host 127.0.0.1 --seed 42 --gamemode 0 --time 18000
```

Varsayılan demo Creative modunda, saat 6000’de açılır. Overworld’de
doğal düşmanlar için Survival veya Adventure oyuncusu gerekir.
Creative’den `/gamemode survival` ile geçince oyuncunun hareket etmesini
beklemeden doğma kontrolleri başlar. Başlangıçtaki örnek zombi ayrı olarak
oluşturulur. Mağaralar da aday olduğu için oyuncu yüzeyde hemen düşman
görmeyebilir.

[Demo TCP testi](../tests/test_spawning_tcp.py) oyuncu hareket etmeden
oyun kipini değiştirir, savanda doğal zombi paketini ve ardından kıyıda
[su kovasının akışını](#saldırılabilir-entity-ve-su-akışı) kontrol eder.
Testte sütun seçimi ve ışık çekilişi sabittir. Normal oyunda bu seçimler
rastgeledir.

```python
from mcserver.modules.spawning import ZombieSpawningModule

# skeletons ve creepers isteğe bağlıdır.
natural = ZombieSpawningModule(zombies, lighting, instance, max_entities=8,
                               skeletons=skeletons, creepers=creepers)
server.install(natural)
await instance.set_time(18000, rate=0.)
sky, block = await lighting.levels(instance, 30, 64, 0)
```

`ZombieSpawningModule` zombi, iskelet ve creeper için 26.1 biyom
ağırlıklarını kullanır. En yakın oyuncu 24 bloktan uzakta ve en fazla
128 blok mesafede olmalıdır. Dünya doğma noktasının 24 blok çevresi
dışlanır. Aday yüksekliği, dünya tabanından en üst dolu bloğun hemen
üstüne kadar seçilir. İstemcinin onaylamadığı chunk’lar atlanır.

`WildlifeSpawningModule` içindeki ek Overworld düşmanları da boyutun
ışık sınırlarını ve aynı gece kararmasını kullanır. Gök gürültülü havada
gökyüzü ışığından 10 çıkarılır. Işık önbellekte yoksa modül hesaplamayı
bekler. Beklerken dünya değişirse o aday iptal edilir. Işık modülü
kapalıysa bu düşmanlar için doğal doğma denemesi yapılmaz.

Demo `--no-spawning` ile doğal doğmayı kapatır. `--no-ai`, `--no-vitals`,
`--no-entity-physics` veya `--no-lighting` ile `ZombieSpawningModule`
kurulmaz. Java’nın tüm grup oluşturma, ekipman ve chunk yükleme kuralları
henüz uygulanmamıştır.

Varsayılan üst sınırlar doğal olarak oluşturulan 8 varlık, instance başına
manuel oluşturulanlar dahil aynı türlerden 8 yaşayan varlık, 4 bekleyen
öneri ve turda 8 grup × 12 adaydır.
`work_ms=3` toplam tur sınırı değildir; gruplar/adaylar arasında cooperative
yield sağlar. Tek generator/collision çağrısı bunu aşabilir. Tek worker,
varsayılan 0.5s aralıkla yalnız uygun oyuncu veya kendi varlığı varken çalışır;
son oyuncu gidince kendi varlıklarını bırakır ve kapanır. Kendi varlıkları
128 bloktan uzaksa kaldırılır; manuel entity'ler temizlenmez. Native random
soft-despawn/persistence policy ayrıca gerekir. `auto_tick=False` ile
`await natural.tick()` uygulamadan sürülebilir.

`NaturalSpawnEvent` hazırlanmış öneriyi iptal eder; öneri alanlarını değiştirmek
onu geçersiz kılar. Callback sonrası kaynak, oyuncu/mesafe, cap, collision,
ışık revision'ı ve gün karanlığı yeniden doğrulanır. Bekleyen öneri kapasite
ayırır. Ağ iptalinde commit edilmiş entity geri alınmaz. Parent modüller
kaldırılınca doğma servisi de kapanır. Hata tanısı `worker_error`, onarım sonrası
`resume()`; callback temizliği modül handle'ına aittir.

`lighting.levels` ham sky/block0..15 döndürür, zaman kararması ayrı kuraldır.
Katman byte'ları kopyalanmadan okunur; mevcut sınırlı light cache/kuyruğu paylaşır.
`ChunkBlocks.get_height(x,z)` ilk havanın Y'sini verir; üç native air state'i
atlanır. Boş kolonda min_y döner; kalıcı256-cell height dizisi eklenmez.

`instance.time_of_day` ve `time_rate` ilk kurulumda kullanılabilir. Saatin mevcut
snapshot'ı `time_snapshot()` ile (ticks,partial,rate) gelir. Değişikliği mevcut
oyunculara yayınlamak için `await instance.set_time(ticks,rate=...)` kullan.
Donuk instance scalar tutar; hareketli saat lazy20Hz projeksiyonudur, task/timer
açmaz. Rate wire'daki float32 değerine normalize edilir; negatif rate mümkündür,
uygulama bütçe sınırı ±1024'tür. Signed64 tick hassasiyeti ve partial korunur.
Yeni oyuncu/respawn mevcut projeksiyonu alır. End gönderilen default_clock'ını
kullanır; Nether'da default_clock yoksa boş saat haritası gönderilir. Sunucu
oyun yaşı dinlerken projekte edilir, kapanışta donar; gün saati değişince
sıfırlanmaz. Bu bir native global simulation tick döngüsü değildir.

Runtime yalnız stdlib/Python; Java sadece geliştirme verisi çıkarmada kullanılır.
Yeni davranışların gerçek Minecraft GUI kontrolü henüz yapılmadı.


## Oyuncu hareketi, zemin ve iniş hasarı

Demo artık `PlayerMotionModule(vitals)` kurar. `Server()` kendiliğinden kurmaz.
Modül duvar/tavan içinden geçişi süpürülmüş gerçek blok şekilleriyle reddeder;
konum, bakış ve yalnız ground paketlerinde zemini blok desteğinden hesaplar.
Slab/stair gibi şekillerde istemcinin bildirdiği yükselme aynı süpürmede sınanır.
Önceki çakışmaya girilmişse yeni bir şekle girmeden çıkışa izin verilir.

```python
from mcserver.modules.player_motion import PlayerMotionModule

# vitals önceden aynı server'a kurulmuş VitalsModule örneğidir.
movement = PlayerMotionModule(vitals, max_players=1024)
movement_handle = server.install(movement)
distance = movement.fall_distance(player)
# Sağlık gerekmiyorsa PlayerMotionModule() yalnız hareket/zemin kontrolü yapar.
```

Düşüşte kabul edilen negatif Y farkları birikir. Normal inişte 26.1 hesabı
`max(0, floor((mesafe + 1e-6 - 3) * 1))` kullanılır; hasar `minecraft:fall`
ile mevcut cancellable can/ölüm sistemine gider. Normal blok üstüne 4.9 blok
düşüş 1 hasar verir. Suya girme, creative/spectator, yetkili uçuş ve uygulama
teleportu düşüşü sıfırlar. Reddedilen hareketin düzeltmesi düşüşü silmez.

Uygulama teleportu aynı konuma yapılsa bile reset üretir. `Player.movement_epoch`
network yayını öncesinde değişir; iptal edilen gönderi reseti geri alamaz.
Teleport onayı beklenirken dört hareket paketi türü de konumu/ground'u değiştirmez.
`PlayerMotionEvent` bütün istemci hareketleri için son değiştirilebilir öneridir;
mevcut `PlayerMoveEvent` konum önerisinden önce çalışmaya devam eder.

Varsayılan sınırlar 1024 kayıt, paket başına 10 blok yer değiştirme, süpürme
başına 2048 hücre ve 512 kutudur. ACK ile görünür olmayan chunk'a hareket dünya
okumasından önce reddedilir. Mesafe sınırı uygulama iş bütçesidir; native hız
denetiminin tamamı değildir. Kalıcı blok cache'i, hareket worker'ı veya tick yoktur.

Standing/crouching boyutları ve su içinde sprint için küçük gövde desteklenir;
native pose/travel/flight motoru tamamlanmış değildir. Entity çarpışması, tam
yerçekimi/hız doğrulaması, elytra/araç, yüzey sürtünmesi, özel blok yan etkileri, tam attribute/enchantment sistemi
ve tam fluid yüzey yüksekliği sonraki işlerdir. Su kontrolü küçük gövdenin
örtüştüğü water/waterlogged voxel'lerini kullanır. Gerçek GUI kontrolü açıktır.

`tools/fake_client.py` varsayılan olarak 100 blokluk geçersiz sıçramanın
düzeltilmesini test eder. Eski sentetik +54/-54 chunk testi için sunucuyu
`--no-player-motion`, fake client'ı `--unrestricted-movement` ile çalıştırın.
Fiziksel olarak geçerli yürüyüşle chunk sınırı geçişi ayrıca gerçek TCP testindedir.


## Özel inişler ve zırh büyüleri

Hareket modülü artık gerçek destek şeklini seçer: oyuncunun merkezi kenarın
dışındayken bile ayak izi altındaki blok kullanılır. Eşit uzaklıkta native
BlockPos Y/Z/X sırasındaki büyük koordinat seçilir; kalıcı support cache'i yoktur.

26.1 `fallOn` kuralları:

| Yüzey | Uygulanan iniş hasarı kuralı |
| --- | --- |
| Saman ve bal bloğu | Güvenli mesafe çıkarıldıktan sonraki hasar çarpanı float32 `0.2` |
| Yatak | Önce düşme mesafesi `0.5` ile çarpılır; sonra güvenli mesafe çıkarılır |
| Slime | Hedef 26.1 metodunda, crouch dahil düşme hasarı yok |
| Yukarı bakan sivri damlataş ucu | Mesafeye `2.5` eklenir, çarpan `2`, kaynak `minecraft:stalagmite` |

Native istemcinin bildirdiği slime yükselişi kabul edilir. Sunucu burada tam
bounce travel/yan etki/ses/partikül fiziği yürütmez; GUI doğrulaması açıktır.

`PlayerMotionModule(vitals, effects=effects)` aynı sunucuya önceden kurulmuş
`StatusEffectsModule` üzerinden Jump Boost seviyesini okur. Her seviye güvenli
düşme mesafesine 1 ekler; gizli katman/expiry mevcut etki sağlayıcısından gelir.
İsteğe bağlı saf senkron `attributes(player)` callback'i `(safe_distance_base,
fall_damage_multiplier_base)` döndürebilir. Native sınırlar `[-1024,1024]` ve
`[0,100]` aralıklarıdır. Bu callback sunucu hasar politikasıdır; genel attribute paket
yayını veya tüm ekipman modifier'ları sistemi değildir.

```python
from mcserver.modules.armor_enchantments import ArmorEnchantmentsModule

# vitals ve inventory aynı server'a önceden kurulmalıdır.
armor_handle = server.install(ArmorEnchantmentsModule(vitals, inventory))
boots = inventory.item('diamond_boots', enchantments={
    'feather_falling': 4, 'protection': 4,
})
await inventory.set_item(player, 8, boots)  # canonical player boots slot
```

`ItemStack.with_enchantments()` isim veya gönderilen registry'nin sayısal ID'lerini
kabul eder; `.enchantments` canonical `(id,level)` tuple'ları döndürür. Bileşen 13
gerçek native codec ile doğrulandı; count/ID/level/trailing-byte kontrolleri vardır.
En çok 43 benzersiz registry girdisi ve 0..255 seviyeleri taşınır; sıfır kaldırılır.
Creative upload, inventory, damage/count değişiklikleri ve slot echo büyüyü korur.
Bu taşıma bütün büyülerin server davranışının uygulandığı anlamına gelmez.

`ArmorEnchantmentsModule` yalnız Protection ve Feather Falling'i uygular.
Protection zırh slotlarında seviye başına 1, Feather Falling `is_fall` hasarlarında
seviye başına 3 koruma puanı ekler; native cap 20 ve float32 CombatRules hesabı
kullanılır. `bypasses_enchantments`/`bypasses_invulnerability` etiketleri korunur.
`VitalsModule.add_damage_modifier(..., priority=100)` ile bu aşama varsayılan
etki değiştiricilerinden sonra çalışır; eşit öncelik kayıt sırasını korur.
Modül oyuncu başına kayıt veya arka plan görevi oluşturmaz. Demo açıkça kurar;
`--no-enchantments` yalnız bu server politikasını kapatır, taşıma codec'ini korur.
