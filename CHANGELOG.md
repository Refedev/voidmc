# Sürüm notları

[VoidMC](README.md) · [Sürüm politikası](RELEASE_POLICY.md) · [Bilinen eksikler](GAMEPLAY_ROADMAP.md)

## 0.12.0 — 2027-01-01

- [Verdant desteği](docs/verdant.md) eklendi. `--verdant` ile panelden sunucuyu yönetebilir, dünya ve oyuncu bilgilerini izleyebilir, işlem belleğini sınırlayabilir ve kayıt onayından sonra yedek alabilirsiniz.
- Windows’ta panel komut beklerken chunk işçilerinin başlamasını engelleyen sorun giderildi. İlk chunk grubu panelden komut gelmeden de yükleniyor.
- `Player.latency_ms` son keep-alive yanıtının gidiş dönüş süresini milisaniye cinsinden verir. İlk yanıta kadar değeri `None` olur. `await server.wait_closed()` modüllerin ve işçilerin kapanmasını bekler.
- [Kedi, oselot ve kurtlar](docs/gameplay.md#kedi-oselot-ve-kurtların-düşmanlara-etkisi) yakınlarındaki düşmanların davranışını etkiliyor. Kaçış yönünü hesaplarken yalnızca ilgili chunk’lar taranıyor. Kedinin sabah hediyesi için yer kalmadığında uyku kuyruğu çalışmaya devam ediyor.
- [Allay](docs/gameplay.md#allay-ile-eşya-toplama) topladığı yığını oyuncuya veya nota bloğuna uçarak geri getiriyor. Eşyanın ömrü ve kapasitedeki yeri korunuyor. Evcil hayvanların otomatik hareketi oyuncusuz dünyalarda duruyor.
- Allay kısa engelleri aşabiliyor. Geçit bulamazsa yükünü duvarın önünde bırakıyor.
- [Aksolotllar](docs/gameplay.md#aksolotllar) yakındaki avları arıyor. Avına yardım ettiğiniz aksolotl artık Yenilenme süresini uzatıyor. Kovadan bırakırken su ve eşya kaybına yol açabilen kapasite hatası düzeltildi.
- Etki kapasitesi dolduğunda iksir oyuncuda kalıyor ve diğer yemek işlemleri devam ediyor.
- Totem etkileri tek işlemde uygulanıyor. Durum etkileri için yer kalmadığında totem yine kurtarıyor, canlı saldırıları ve su kanalı işlemleri devam ediyor.
- Yay artık spektral ve iksirli ok atabiliyor. Sonsuzluk büyüsü yalnızca normal mühimmatı koruyor. Geçersiz süreli iksirler içilmeden veya atılmadan önce reddediliyor.
- Patlayıcı iksirlerin hasarı, iyileştirmesi ve etki süresi artık hedefe uzaklığa göre azalıyor. Husk ve iskelet at gibi eksik türlerde iyileştirme ile hasarın ters çalışması düzeltildi.
- [Kalıcı iksirler](docs/gameplay.md#kalıcı-iksirler) çarptıkları yerde iksirin renginde, giderek küçülen bir bulut oluşturuyor. Alana sonradan giren oyuncular da bulutu görüyor ve etkilenebiliyor.
- [Fırlatılan eşyalar](docs/gameplay.md#fırlatılan-eşyalar) için uçuş sınırı dolduğunda eşya ve bekleme süresi korunuyor. Kartopları ince bloklara çarpıyor, inciler oyuncuyu duvar içine bırakmıyor. Rüzgâr yükleriyle dikey sıçrama ve su iksiriyle canlıları söndürme eklendi. [Kartopu ölçümü](BENCHMARK.md#kartopu-uçuşu)
- [Ender Dragon ve Wither](docs/gameplay.md#ender-dragon-ve-wither) oyuncular uzaklaşınca bekliyor. Sağlık çubuğu yalnızca değer değiştiğinde güncelleniyor. Kristale ok isabeti, aynı yere iki kez kristal koyma ve ejderhayı yeniden çağırma düzeltildi.
- [Ateş topları](docs/gameplay.md#ateş-topları-ve-wither-kafatasları) artık uçuş yolundaki ilk hedefe çarpıyor ve görüş alanına sonradan giren oyunculara da görünüyor. Wither kafatasının eksik durum etkisi düzeltildi. [Çarpışma ölçümleri](BENCHMARK.md#ateş-topu-çarpışmaları)
- Hızlı uçuşta istemci onayı beklenirken sıradaki küçük chunk grubu hazırlanıyor. Işık hesabı daha az geçici bellek kullanıyor. [Uçuş ve ışık ölçümleri](BENCHMARK.md#seyirci-uçuşu)
- Yapı önbellekleri artık kullanılmayan arazi üreticilerini bellekte tutmuyor. Boş chunk’lar karakol ve köylerin başlangıç kayıtlarını silmiyor.
- Spawner’lar yalnızca yakındaki uygun oyuncular için çalışıyor. Canlıların doğma alanı komşu chunk’lar da hesaba katılarak kontrol ediliyor. Su canlıları türlerine uygun kotayı kullanıyor.
- Kaplumbağa yumurtaları yavruların tamamı için yer açılana kadar korunuyor. Kurbağa, sniffer ve yavru panda davranışları görüş dışında bekliyor.
- Arıların bal bırakması ve sokması, Enderman’ın blok taşıması ve Breeze’in blok etkileşimleri düzeltildi. [Oynanış ayrıntıları](docs/gameplay.md#canlıların-değiştirdiği-bloklar)
- [End](docs/gameplay.md#canlıların-end-yolculuğu) ve [Nether](docs/gameplay.md#canlıların-nether-yolculuğu) portalları isteğe bağlı olarak canlıları iki yönde taşıyor. Oyun kodu `LivingEntitiesModule.transfer` ile hedef dünyayı ve konumu seçebiliyor.
- Nether kalelerinin konumu artık kale blokları oluşturulmadan bulunuyor. Yeni portal çıkışları için gereken araziyi mevcut chunk işçileri hazırlayabiliyor.
- [Vagonlar](docs/gameplay.md#tekne-sal-ve-vagonlar) dönüşlerde rayı izliyor ve rampalarda kademeli yükseliyor. Tekneler su seviyesine göre dengeleniyor. Araç kapasitesi dolduğunda yerleştirme eşya tüketmiyor.

## 0.11.0 — 2026-12-20

### Dünya ve bağlantı

- Hızlı uçuşta görüş merkezi değiştiğinde hazırlanmış gruptaki hâlâ görünür chunk’lar gönderiliyor. Küçük gruplarda ışık hesabı için gereken komşu verileri işçiler arasında paylaşılıyor.
- Overworld üretiminde kaya ve mağara hesapları toplu yapılıyor. Kiraz ağaçlarında arı yuvasının konumu düzeltildi.
- Gömülü hazine haritası hazırlanırken ve domuza doğurma yumurtasıyla tıklanırken bağlantıyı kesen iki modül hatası giderildi. Sunucu günlüğü artık bağlantının nasıl sonlandığını gösteriyor.

### Oynanış

- Tarif kitabı oyuncuya özel durumu ve `/recipe give` ile `/recipe take` komutlarını destekliyor.
- Dolu kovanlardan ve arı yuvalarından elle veya dispenser ile bal şişesi ve petek alınabiliyor.
- Yetişkin piglin yerden bir seferde bir külçe alıyor. Ödül için yer açılana kadar takas bekliyor. Oyuncular uzaklaştığında bekleyen takaslar ve arı sokması sonrası ölüm için tek zamanlayıcı kullanılıyor.
- Gece doğumları, oyun modu değişiklikleri ve savaş takibi düzeltildi. Modüllerdeki uyumsuz alan ve metot kullanımlarını yakalamak için [testler](tests/test_module_contracts.py) eklendi.

### Doğrulama ve sınırlar

Yerel [seyirci uçuşu ölçümünde](BENCHMARK.md#seyirci-uçuşu) dört işçiyle merkezdeki 3×3 alan hazır kaldı. Saniyede 64 blok hızla ilerlerken 17×17 alanın tamamı hâlâ yetişmiyor. Bu sürümün görsel kontrolü gerçek Minecraft istemcisinde yapılmadı.

## 0.10.0 — 2026-12-16

### Dünya ve oynanış

- Ender Gözü ile kale arama, ejderha karşılaşması sonrasında açılan End geçitleri ve dönüş noktaları geliştirildi. Araç, yolcu ve yük birlikte taşınabiliyor.
- Tekne, sal ve vagon desteği 25 türe ulaştı. Blok hunileri ile vagon envanterleri aynı yuvaları kullanıyor. Park edilen araçlar hareket işini durduruyor.
- Sıcak denizlere resifler, diğer kıyılara deniz çayırı ve yosun eklendi. Su altı bitkileri kırıldığında su korunuyor.
- Konum çubuğu, fener menüsü, yeniden doğma çapası ve çalışan sunucuda görüş ve simülasyon mesafesini değiştirme desteği genişletildi.

### Performans ve düzeltmeler

- Chunk işçileri ışık hesabındaki komşu verilerini sınırlı önbellekte yeniden kullanıyor. Yapı şablonları sıkıştırıldı. İlk istemci onayını bekleyen görüş planının bellek kullanımı azaltıldı.
- Mağara hesabı beş yatay örneği birlikte işliyor. [Ölçüm koşulları ve sonuçlar](BENCHMARK.md) yayımlandı.
- Başka bir chunk üretilirken düzenlenen bir önbellek girdisinin eski haliyle gönderilmesi düzeltildi.
- `--cores 1` artık varsayılan işçi sayılarıyla da özel havuzları kapatıyor.

### Yükseltirken

Varsayılan simülasyon mesafesi 6’dan 5’e indi. İşçi ayarları 4 çekirdek, 2 chunk, 1 ağ ve 1 fizik işçisine ayarlandı. Eski otomatik dağılım için `--cores 0 --chunk-workers 0 --network-workers 0 --physics-workers 0` kullanabilirsiniz.

Yeni dünya üretimi, kayıtlı ve yeni chunk’ların birleştiği yerlerde görünüm farkı oluşturabilir. Mevcut kayıtlarınızı yedekleyin. Gerçek 26.1 istemcisinde bu sürümün uçtan uca kontrolü bekliyor.

## Önceki sürümler

<details>
<summary>0.9.0 ve öncesinin ayrıntılı notlarını göster</summary>

## 0.9.0 — 2026-12-07

- **Klasik Overworld Yapıları & Ganimetler (`classic_structures.py`, `structures.py`, `villages.py`, `commands.py`)**: `desert_pyramid` (TNT/basınç plakası tuzağı, 4 sandık, `suspicious_sand` arkeoloji çukuru), `jungle_temple` (tuzak ipleri, 16 oklu `dispenser`, 3 şalterli bulmaca ve gizli oda sandıkları), `woodland_mansion` (`evoker`, `vindicator`, kafesli `allay`, sandıklar), `pillager_outpost` (`pillager`, demir golem kafesi, hedef bloğu, `crossbow`/`goat_horn`/`ominous_bottle` sandığı), `igloo` (%50 gizli bodrum, `brewing_stand`, kazan, köylü/zombi köylü, `golden_apple` + zayıflık iksiri), `trail_ruins` (`suspicious_gravel`), `ocean_monument` (su altı `elder_guardian`/`guardian` + sünger/altın hazine odası), `shipwreck` (okyanus & sahil varyantları, harita/erzak/hazine sandıkları), `ocean_ruin` (sıcak/soğuk varyant + `drowned`), `buried_treasure` (`heart_of_the_sea`) ve `dungeon` (canavar spawner’ı + 2 sandık) eklendi; `/locate` 17 yapının tamamını destekler.
- **Doğal Dünya Döngüsü & Eksik Blok Etkileşimleri (`world_cycle.py`, `trees.py`, `crops.py`, `mechanisms.py`, `hoppers.py`)**: Tüm ağaç türleri için (`oak`→`pale_oak`, `mangrove`, `azalea`, dev mantar & Nether mantarı) `grow_tree_changes`, genişletilmiş `bone_meal` desteği (`sweet_berry_bush`, `bamboo`, `cave_vines`, `grass_block`, `moss_block`), `WorldCycleModule` (oduna bağlı `1..7` mesafe yaprak çürümesi ve fidan/çubuk/elma düşürme, çimen/miselyum yayılımı, bambu/kelp/kaktüs/sarmaşık/chorus/amethyst/dripstone büyümesi ve kazan damlatma, ışık yanında buz/kar erimesi, Sünger 65 blok BFS emme + Nether’da kurutma, Su Kazanıyla deri/kurt zırhı/Shulker Box/Sancak yıkama ve yanan oyuncu söndürme, Silk Touch arı kovanı & kovan kırınca arı öfkelendirme) eklendi; `MechanismsModule` & `HopperModule` içine `composter` / `jukebox` huni otomasyonu, `minecraft:jukebox_song` kayıt dizini, 16 enstrümanlı + kafa taklitli `Note Block` (`BlockAction`) ve sol tıkla çalma eklendi.
- **Canlı Davranışları, Deve & Gezgin Tüccar (`wildlife_behaviors.py`, `wildlife.py`, `taming.py`, `vehicles.py`)**: Sniffer tohum kazması (`torchflower_seeds`/`pitcher_pod`), Kurbağa küçük slime/magma cube yemesi ve biyoma göre `froglight` düşürmesi, Kaplumbağa `seagrass` çiftleşmesi/yumurta çatlaması/`turtle_scute`, Panda 7 Mendel geni/senkronize genetik metadata & hapşırık, Deve (`camel`) kaktüsle besleme/2 binici + ileri atılma (`dash`) ve Gezgin Tüccar 2 bağlı lama (`AttachEntity`), akşam görünmezlik iksiri/sabah süt ve 2400sn süre sonu eklendi.

## 0.8.0 — 2026-12-07

- **Silahlar, Ulaşım & Özel Eşyalar (`special_gear.py`, `special_items.py`, `player_motion.py`, `combat.py`, `crossbows.py`, `arrows.py`)**: Elytra süzülme (`FALL_FLYING`), havai fişek roketi itişi ve `Crossbow` roket/multishot atışı, Trident (`Riptide`, fırlatma, `Impaling`, `Channeling`, `Loyalty`), Mace (`Density`, `Breach`, `Wind Burst`), İksirli & Spektral Ok, Spyglass, 8 enstrümanlı Goat Horn, Arkeoloji Fırçası (`suspicious_sand`/`gravel`), Bundle arayüzü, Lead & Leash Knot, Name Tag, Yazılabilir/Yazılı Kitap (`EditBook`/`OpenBook`), 128×128 Harita render & yakınlaştırma, Lodestone & Recovery Compass eklendi.
- **Mob Özel Davranışları & Evcil Hayvan/Binek Derinliği (`mob_abilities.py`, `taming.py`, `vehicles.py`)**: Slime/Magma Cube bölünmesi (`4→2→1`), Enderman bakış & ışınlanma, Warden titreşim algısı/Karanlık aurası/Sonic Boom, Shulker mermisi, Evoker fangs & vex, Witch iksirleri, Guardian/Elder Guardian ışını & `mining_fatigue`, Breeze `wind_charge` blok etkileşimi, arı tozlaşma/bal dolumu/iğneleme, yıldırım dönüşümleri, Piglin altın/takas, Kurt tasma & zırhı, Kedi kaçışı/hediyesi, Papağan omuza konma, Tilki/Aksolotl kovası/Allay, `OpenHorseWindow` binek çantası ve sandıklı tekne / sandık-huni-TNT-fırın vagonları eklendi.
- **Bloklar, Depolama & Redstone (`containers.py`, `decor_blocks.py`, `sculk_conduit.py`, `hazards.py`, `copper.py`, `special_recipes.py`)**: 17 renk Shulker Box (yuvalanma engeli, kırılma/yerleştirmede içerik koruması, huni & komparatör), Armor Stand, 51 varyantlı Painting, Flower Pot, Decorated Pot, 6 yuvalı Chiseled Bookshelf, Lectern kitap/sayfa UI + redstone darbesi, Sculk Sensor / Calibrated Sculk Sensor / yün yalıtımı / Sculk Shrieker / Conduit, Powder Snow donması (`Skeleton→Stray`), bakır mumlama/kazıma/oksitlenme ve 13 dinamik üretim tarifi eklendi.

## 0.7.0 — 2026-12-06

- **Çift yönlü canlı itme & Entity Cramming (`mcserver/world/physics_blocks.py`, `mcserver/modules/living_physics.py`)**: Oyuncuların hayvanları ve mobları itebilmesi (`PlayerPositionEvent` -> vanilya `Entity.push` formülü), mobların oyuncuları ve diğer mobları simetrik itebilmesi, Spectator/merdiven/binilen at istisnaları ve `max_entity_cramming` (varsayılan `24`) sıkışma hasarı (`minecraft:cramming`) eklendi.
- **Vanilya blok, sıvı, bal & merdiven fiziği (`mcserver/world/living_physics.py`, `item_physics.py`, `experience_physics.py`, `player_motion.py`, `presets.py`)**: Otomatik basamak çıkma (`step_height` 0.6 / at-golem-strider 1.0), yüzey kayganlığı ve hız çarpanları (`ice`, `blue_ice`, `slime_block`, `soul_sand`, `honey_block`), slime & yatak sekmesi, bal bloğu duvar kayması, `cobweb` / `sweet_berry_bush` / `powder_snow` yavaşlatması, tırmanılabilir bloklar (`ladder`, sarmaşıklar, `scaffolding`), su/lav akıntısı, kaldırma kuvveti, `soul_sand` / `magma_block` kabarcık sütunları, tavuk yavaş düşüşü (`slow_fall`), canlı iniş politikaları (`hay_block`, `pointed_dripstone`) ile oyuncu/eşya/XP küresi fizik eşliği sağlandı.

## 0.6.0 — 2026-12-05

- **Boss dövüşleri, Golem yapımı & ateş topu fiziği (`mcserver/modules/bosses.py`, `arrows.py`, `mob_registry.py`)**: Ender Dragon uçuş fazları (orbit/strafe/charge/perch), BossBar, End Crystal iyileştirmesi ve patlaması (okla kırılabilir), Exit Portal, Dragon Egg + tıklayınca ışınlanma, End Gateway + dış End adasına geçiş ve 4 kristalle Ejderha yeniden doğurma eklendi. T-şeklinde Wither kurulumu, doğuş patlaması, Wither Armor + yarı canlılıkta ok bağışıklığı, `wither_skull` fırlatma ve `nether_star` ganimeti uygulandı. Kar/Demir Golem blok kurulumu ile Blaze (`small_fireball`) / Ghast (`fireball`) menzilli saldırıları ve oyuncu yumruğuyla ateş topu geri yansıtma eklendi.
- **Stronghold, Nether Kalesi, Eye of Ender & Spawnerlar (`structures.py`, `nether_fortress.py`, `nether.py`, `villages.py`, `throwables.py`)**: Yeraltı Stronghold halkaları (12 içe dönük `end_portal_frame`, kütüphane/koridor ganimetleri, `silverfish` spawner), Nether Kalesi (köprüler, Blaze kulesi/spawner, Nether Wart avlusu, sandık ganimetleri, `blaze`/`wither_skeleton` garrison), en yakın Stronghold’a uçup %80 düşen / %20 kırılan Eye of Ender ve çevrimiçi oyuncu yokken sıfır görevle bekleyen `Monster Spawner` döngüsü eklendi. `/locate` komutu `stronghold`, `fortress`, `exit_portal` ve `end_gateway` ile genişletildi.
- **Araçlar (`VehiclesModule`, `protocol_extra.py`)**: `ServerboundVehicleMove`, `ClientboundVehicleMove` ve `SteerBoat` paket codec’leri eklendi; tüm 10 ahşap tekne + `bamboo_raft`, raylar üzerinde `minecart` (`powered_rail`, `detector_rail`, `activator_rail`), `SetPassengers`, konum doğrulama/geri alma ve eğilerek inme desteklendi.
- **Evcil hayvanlar, Totem, Mending & Crossbow (`taming.py`, `vitals.py`, `experience.py`, `crossbows.py`)**: `wolf`, `cat` ve `horse`/`donkey`/`mule` için evcilleştirme, besleme, oturma, sahip takibi, kurt savunması, eyer ve binme eklendi. `Totem of Undying` (boşluk dışı ölümcül hasardan 1.0 HP ve yenileme/emilim/ateş direnci ile kurtarma), XP küresi toplarken `Mending` eşya onarımı ve `Quick Charge` / `Multishot` destekli `Crossbow` kullanımı eklendi.

## 0.5.0 — 2026-12-05

- **Büyük mağaralar, yüzeye açılan girişler & vanilla cevher dağılımı**: `mcserver/world/caves.py` toplu 3B örnekleme (`_fill_lattice_octave`) ile dev cheese mağaraları, spaghetti tünelleri, derin kanyonlar (ravines), bölge başına 1–2 yürünebilir yüzey mağara ağzı (`nearest_cave_entrance`), `Y <= -55` lav gölleri, ametist jeotları, sarkıt/lush mağaraları ve yeraltı maden şaftlarıyla yenilendi. `mcserver/world/geology.py` vanilya cevher bantları (kömür, bakır + `raw_copper_block`, demir + `raw_iron_block`, altın, redstone, lapis, elmas, biyoma özel zümrüt/altın), harmanlı stone→deepslate geçişi ve kaya cepleriyle güncellendi. Overworld 21 biyoma genişletildi (`jungle`, `flower_forest`, `cherry_grove`, `meadow`, `dark_forest`, `badlands`, `warm_ocean`, `cold_ocean`, `mushroom_fields`) ve ağaçlara doğal arı kovanları (`bee_nest`) eklendi.
- **Çok binalı biyom köyleri & 13 meslekli köylü ticareti**: `mcserver/world/structures.py` 5 biyom stili (`plains`, `desert`, `savanna`, `taiga`, `snowy`), yollar, kuyu + çan meydanı, demirci (`chest` ganimeti + lav), kütüphane, kilise, sulamalı tarlalar, kasap ağılı ve zanaatkâr evleriyle yenilendi (`witch_hut` eklendi). `VillagePopulationModule` köy moblarını (köylüler, `iron_golem`, `cat`, çiftlik hayvanları) ve sandık ganimetlerini doğurur; `TradingModule` 13 mesleğin tamamında 5 seviye teklif, iş istasyonu algılama, büyülü kitaplar (`stored_enchantments`), XP seviye atlama ve stok yenileme sağlar. `/locate <village|ruined_portal|watchtower|desert_well|witch_hut|cave>` OP komutu eklendi.
- **Vanilla 26.1 doğal canlı & su altı spawn sistemi**: `WildlifeSpawningModule` ve genişletilmiş `MobRegistryModule` ile kovan çevresinde arılar, suda balıklar (`cod`, `salmon`, `tropical_fish`, `pufferfish`, `tadpole`), `squid`/`glow_squid`, `dolphin`, `axolotl`, `bat`, 15 kara biyomu canlısı (`wolf`, `fox`, `rabbit`, `horse`, `donkey`, `llama`, `goat`, `polar_bear`, `armadillo`, `parrot`, `panda`, `ocelot`, `frog`, `turtle`), genişletilmiş Overworld düşmanları (`husk`, `stray`, `bogged`, `slime`, `witch`, `spider`, `enderman`), Nether (`piglin`, `zombified_piglin`, `hoglin`, `ghast`, `magma_cube`, `strider`, `skeleton`) & End canlıları ve `wandering_trader` eklendi.
- **Tamamlanan Redstone & otomasyon mekanikleri**: `MechanismsModule` tüm Dispenser davranışlarını (ok, fırlatılabilir iksir/kartopu/ender incisi/`wind_charge`, çakmak/ateş topu, TNT, su/lav/kar/balık kovaları, boş kova doldurma, cam şişe, makasla koyun/kovan kırkma, kemik tozu gübreleme, spawn yumurtaları), Dropper ve otomatik `Crafter` arayüzü/üretim/konteyner itişini, Huni ↔ Dispenser/Dropper/Crafter aktarımını, 8 `Copper Bulb` T-flip-flop devresini, ok hassasiyetli `Target` bloğunu, tembel `Daylight Detector`, `Tripwire Hook`/`Tripwire`, `Detector Rail`, `Bell`, quasi-connectivity ve doğru `Observer` yönlendirmesini sağlar.

## 0.4.0 — 2026-12-04

- `ServerWorkers` (`mcserver/workers.py`) ile tembel (boşta sıfır iş parçacığı) çok çekirdekli çalışma zamanı eklendi: chunk üretimi ve ışıklandırma için Python 3.15 `InterpreterPoolExecutor` (2×2 uzamsal karo gruplama ve işçi başına `PreparedChunk` LRU), `zlib` paket sıkıştırma için ayrı ağ iş parçacığı havuzu (`voidmc-net`) ve canlı çarpışma adımları için ayrı fizik iş parçacığı havuzu (`voidmc-phys`).
- Işıklandırma çözücüsü (`mcserver/world/lighting.py`) saf C arama tabloları (`bytes.translate`, `re` blok ışığı taraması), `deque` tabanlı satır içi 6-komşu BFS, daralan heightmap taraması ve senkron hızlı yol (`prepare_chunk_sync`, `LightEngine.solve_sync`) ile hızlandırıldı; birebir bayt eşliği korundu.
- Yüksek hızlı harita dolaşımı için chunk akışı (`PlayHandler._stream_chunks`) yenilendi: paralel toplu `Instance.chunks_async` / `LightingModule.chunks`, ACK beklerken arka planda `chunk_prefetch_batches` ön yükleme (revizyon doğrulamalı), uçuş sırasında eski görünümü yarıda kesip yeni konuma geçme (`_partial_loaded`), tek `drain()` ile birleştirilmiş `UnloadChunk` ve chunk batch gönderimi (`Connection.send_packets`) ve kabul edilen soketlerde `TCP_NODELAY`.
- `voidmc.toml` (`[threading]` bölümü ve `[server]` anahtarları), `ServerConfig` ve CLI bayraklarına (`--cores`, `--chunk-workers`, `--network-workers`, `--physics-workers`, `--view-distance`, `--simulation-distance`, `--chunk-prefetch`, `--lighting-cache-kib`, `--lighting-prepared-kib`) çekirdek bütçesi, işçi sayıları, görüş/simülasyon mesafesi ve büyütülmüş varsayılan önbellekler (`view_distance=8`, `simulation_distance=6`, `chunk_batch_size=16`, `chunk_prefetch_batches=2`, 16 MiB chunk/frame, 32 MiB lighting) eklendi.
- `LivingPhysicsModule`, 4 ve üzeri gövde içeren adımları salt-okunur blok anlık görüntüleriyle (`_SnapshotWorld`) fizik havuzuna devreder; pistondan etkilenen veya revizyonu değişen gövdeleri ana döngüde güvenle işler.
- Çalışma zamanında görüş/simülasyon mesafesi güncelleme (`Server.set_view_distance`, `Server.set_simulation_distance`) ve `/viewdistance`, `/simdistance`, `/threads` (`/perf`) OP komutları eklendi.

## 0.3.0 — 2026-12-03

- `FirePhysicsModule` ile tam blok ateş fiziği eklendi: yönlü duvar ateşi (`compute_fire_state`), yayılma/yanma, yağmurda sönme, lav tutuşturma, `netherrack`/`magma_block`/End `bedrock` sonsuz ateşi, `fire_spread_radius_around_player` kuralı ve TNT ateşleme.
- Nether/End boyutları ve `clear` hava durumu varsayılan olarak etkinleştirildi (`--no-nether`, `--no-end`, `--demo-portals`); Nether portalı temas/çıkış/ateşleme düzeltmeleri ve Nether/End yatak patlamaları eklendi.
- Tüm 40 yerel 26.1 durum efekti (`EntityAttributes` senkronizasyonu, `invisibility`/`glowing` bayrakları, `infested`/`oozing`/`weaving`/`wind_charged`), 46 iksir, `splash_potion`, `lingering_potion` ve `wind_charge` eklendi.
- `AdvancedWorkstationsModule` (Enchanting Table, Brewing Stand, Beacon, Loom, Cartography Table) ve `MechanismsModule` (Observer, Dispenser, Dropper, Note Block, Composter, Jukebox, Respawn Anchor, ray kıvrım/eğim ve güç yayılımı) eklendi.
- `structures.py` ile deterministik Overworld yüzey yapıları (`desert_well`, `village_house`, `watchtower`, `ruined_portal`) eklendi.
- Kaktüs fiziği ve hasarı (`CactusModule`), yerçekimli bloklar (`FallingBlocksModule`), çevresel tehlikeler (`HazardsModule`), `ToolActionsModule`, `TradingModule`, `ThrowablesModule`, kritik vuruş/knockback düzeltmeleri ve hızlı A\* zombi takibi eklendi.
- `WorkstationsModule` eklendi: kamp ateşi (Campfire / Soul Campfire) pişirme zamanlayıcıları, Örs (Anvil) eşya adlandırma/onarım/büyü birleştirme, Stonecutter kesim menüsü ve yeni masalar için genişletilebilir `register_block_handler` kaydı sağlandı; eşya bileşeni `minecraft:custom_name` desteği eklendi.
- `MobRegistryModule` eklendi: tek tablo tanımıyla genişletilebilir mob yapay zekâsı, ganimet, XP ve etkileşim altyapısı (`spider`, `cave_spider`, `husk`, `drowned`, `wither_skeleton`, `enderman`, `zombified_piglin`, `iron_golem` ve `villager` hazır tanımlarıyla) kuruldu.
- `HudModule` ve 26.1 HUD paketleri eklendi: BossBar, Title/Subtitle/ActionBar, Tab listesi üst/alt başlık ve Scoreboard (yan pano/liste/isim altı) yönetimi ile `/title` ve `/bossbar` komutları eklendi.
- `CommandModule`, `PermissionsModule` ve Brigadier protokol paketleri (`declare_commands`, `tab_complete`) eklendi: OP 0–4 yetki düzeyi, izin düğümleri, dinamik sekme tamamlama ve 20+ yerleşik komut sağlandı; `ChatModule` biçimlendirme ve kapsam seçenekleriyle genişletildi.
- `PersistenceModule` ve `DirectoryStorage` eklendi: değişen chunk blok/biyom verileri, dünya kuralları, konteynerler/fırınlar/huniler/tabelalar ve oyuncu verileri için atomik JSON/zlib disk kaydı ile eklenti kayıt kancaları eklendi.
- Servis kaydı (`Server.service`), `VanillaPreset`, `MobActivatorRegistry`, saf standart kütüphane `voidmc.toml` yapılandırma yükleyicisi ve Velocity Modern Forwarding (HMAC-SHA256) desteği eklendi.

- Normal ve parlayan eşya çerçeveleri yerleştirilebilir, doldurulabilir ve döndürülebilir. Karşılaştırıcı dönüşten 1–8 arası sinyal alır. Saldırı ve destek kaybında eşya ganimeti kullanılır.

- Overworld üretimi bölüm tamponlarına doğrudan sütun indeksiyle yazar. Altı tohumda chunk üretim süresi kısaldı ve karşılaştırılan 360 chunk’ın paket verisi birebir eşleşti.

- Pistonlar isteğe bağlı fizik modülleriyle oyuncuları ve takip edilen canlıları iter. Bal bloğu yere basan gövdeleri taşır, balçık bloğu canlılara hız verir. Duvar ve dünya sınırı itişi kısıtlar.

- Redstone modülü normal ve yapışkan pistonları çalıştırır. Bal ve balçıkla zincir hareketi, kısa darbe, 12 blok sınırı ve chunk üzerinden hareket animasyonu eklendi.

- Yer ve duvar redstone meşaleleri bağlı bloktan güç okur. İki tiklik açılıp kapanma, sık anahtarlamada yanma efekti ve 160 tiklik bekleme eklendi.

- Redstone tekrarlayıcısı ayarlanabilir gecikme, kısa darbe ve yan kilidi destekler. Karşılaştırıcı iki modda çalışır ve sandık, fırın, huni ile diğer desteklenen kaynaklardan analog sinyal alır.

- `HopperModule` beş yuvalı huni menüsü, yönlü eşya aktarımı, fırın yüzleri, düşen eşya toplama ve redstone kilidi sağlar. Demo modülü envanterle birlikte kurar ve `--no-hoppers` ile kapatabilir.

- `EndPortalModule` içe bakan End çerçevelerini gözle tamamlar ve oyuncuları 26.1 iniş platformuna taşır. İlk dönüşte jenerik akışı ve yatak konumu desteklenir. `--end` demosu adaları ve açık bir dönüş portalını ekler.

- `NetherGenerator`, beş biyom, lav denizi, tavan kaynakları ve biyoma özgü dekor üretir. `--nether` demosu bu dünyayı açar ve yeni portal çıkışını yürünebilir zemine yerleştirir.

- Oyuncular `Player.transfer` ile dünyalar arasında geçebilir. İsteğe bağlı Nether portalı obsidiyen çerçevesini ateşler, yakın çıkışa bağlanır ve gerekirse çıkış kurar. Ölümde oyuncunun başlangıç dünyası ve kayıtlı yatağı kullanılır.
- TNT çakmak, ateş topu, redstone ve alevli okla ateşlenir. Fitil, hareket ve 10–29 tiklik zincir tepkimeler Java 26.1 akışına bağlandı. Kapasite doluysa sıradaki TNT blokları korunur.
- Creeper yakınındaki oyuncuyu takip eder ve görüşü kaybedince fitili söner. Çakmak, ateş topu ve yıldırım tepkileri eklendi. Java 26.1 patlama paketi sesi, parçacıkları ve oyuncuya özel itmeyi taşır. Blok hasarı ile ganimet dünya kurallarını izler.
- Normal iskeletler yay taşır, oyuncuyu görüş hattından izler ve zorluğa göre ok atar. Demo, karanlık Overworld alanlarında doğal iskelet doğmasını ve kemik, ok ile XP ganimetini destekler.
- Yağışla kar katmanı ve kazan dolumu, soğuk kenarlarda suyun donması. Blok ışığı engeli, kar katmanı sınırı ve rastgele tik hızı oyun kurallarıyla çalışır.
- Doğal ve programla başlatılan yıldırım. Hasar ve yanma, yönlü paratoner darbesi, bakır temizliği ve başlangıç alevi. Demo fırtınasında doğal yıldırımlar etkinleşir.
- Dünya başına yağmur ve fırtına. Java 26.1 seviyeleri, otomatik döngü, geç katılım ve yeniden doğma eşitlemesi. Uyku yağışı bitirir ve doğal zombi doğması fırtına ışık koşulunu kullanır.
- Ender Sandığı. Oyuncuya özel 27 yuva, ortak kapak ve ses, bağlantı sonrasında eşyalara erişim ve Java 26.1 kazı düşüşleri. Sandıkların chunk içindeki görünüm kayıtları da aktarılır.
- İsteğe bağlı dünya sınırı. Altı Java 26.1 paketi, hareketli çap, kenar düzeltmesi, sınır dışı blok işlemlerinin reddi ve yaşam modülüyle hasar.
- İsteğe bağlı temel redstone. Kol, düğme, basınç plakası ve redstone bloğu, komşu ya da bir iletken üzerinden lamba ve kapıları sürer. Düğme ve lamba zamanlamaları Java 26.1 davranışını izler.
- Redstone tozu düz hatlar, dallanmalar ve basamaklar boyunca güç taşır. Oyuncular tozu yerleştirebilir, tek başına duran telin şeklini değiştirebilir ve desteği kırılınca düşen tozu toplayabilir.
- Ayaklı, duvar tipi ve asılı tabelalar. Oyuncular iki yüzü düzenleyebilir, boyayabilir, parlatabilir ve mumlayabilir. Metin hem yüklenen chunk'larda hem canlı güncellemelerde aktarılır.
- Normal, tuzaklı ve bakır çift sandıklar. Ortak 54 yuva, kapak animasyonu, yerel ses ve kırılan yarının eşya düşürmesi. Tuzaklı sandıklar izleyici sayısına göre redstone gücü verir.
- Dünya başına oyun kuralları ve Minecraft 26.1’in Oyun Kuralları ekranı. Yetkili toplu işlemler yaşam, saat, uyku, ganimet, doğma ve sıvı sistemlerini günceller.
- İsteğe bağlı ilerleme ağacı, sekme seçimi ve oyun içi tamamlanma bildirimleri. Demo Keşif Defteri giriş, tüketim ve zombi galibiyetini kaydeder.
- İsteğe bağlı İstatistikler ekranı. Seyrek ve sınırlı oturum profilleri, Java 26.1 sayaç paketleri ve tamamlanan üretim, kazı, eşya, uyku, balık ile ölüm işlemlerinden güncellemeler.
- Su altında hava göstergesi, boğulma, yüzeye çıkınca dolum, Respiration ve iki Su Altında Nefes Alma iksiri. Yüksekliği değişen akış ve aynı dünyada geç izleyici desteği.
- Biyoma göre taş çıkıntıları, yosunlu ve karlı yüzeyler, devrilmiş yatay gövdeler. Üretim ile tek blok sorgusu ortak planı kullanır. 2D örnekleme ve bölüm paleti sayımı kısaldı.
- İsteğe bağlı yatak, uyku ve doğma noktası. Java 26.1 gece eşiği, uyku pozu, güvenli kalkış ve oyuncu çoğunluğuyla sabaha geçiş. Eski chunk onayından sonra yatak yeniden doğrulanır.

- İsteğe bağlı olta atma, ısırma, yakalama ve çekme. Açık su hazineleri, uygulanan ve saklı büyüler, XP ve olta aşınması. İptal ile kapasite hataları kaynakları korur.

- Onaylı simülasyon alanında doğal ekin ve kamış büyümesi, meyve oluşumu ve tarla nemi. Bir sonraki blok seçimi seyrek bölüm indeksinden zamanlanır.

- Çapayla tarla açma, yedi ekim eşyası, kemik tozu, balkabağı ve karpuz meyvesi, ateş böceği çalısının çoğalması ve Survival hasadı. Kök ganimeti ve alet aşınması blok işlemiyle birlikte kesinleşir.

- Nilüfer, kamış ve ateş böceği çalısı için 26.1 dikim ve dayanak kuralları. İsteğe bağlı kamış kontrolü tek tick gecikmeyle çalışır. Su kaynağı ve akış değişiklikleri kıyı bitkilerini etkiler.

- Sığ bataklık biyomu, geniş taçlı meşeler ve kıyıda kamış, nilüfer, mavi orkide ile ateş böceği çalıları. Arazi üreticileri blok paletini ve yazım dizilerini paylaşır.
- Kazanlarda su, lav ve toz kar kovaları, su şişeleri ve 26.1 iksir bileşeni. Değişiklik aynı işlemde envantere, bloğa ve varsa taşan eşyaya uygulanır.
- Nether'da su kovası buharlaşması, suyla sönen mumlar ve kamp ateşleri, 26.1 kova hedefleri ve ses yayını.
- Su kuyruğunda isteğe bağlı lav akışı, dimension'a göre hız ve menzil, 26.1 su ve buz temasları. Kova tepkisinde tek blok işlemi ve cızırdama yayını.
- Bağlı oyuncular için canlı biyom düzenleme ve toplu `chunk_biomes` yayını. Yükleme sırasında değişen biyomlar chunk onayından sonra iletilir.
- Hızlı arazi üreticisine savan, kuru ot kümeleri ve chunk sınırını aşan eğri akasyalar.
- İnek, domuz ve tavuk için iklime göre görünüm ve yavru kalıtımı. Koyun yavrusunda 26.1 boya karışımları ve ebeveyn rengi.
- İsteğe bağlı doğal çiftlik hayvanı sürüleri, biyoma uygun ilk koyun rengi ve dünya kaldırıldığında sürü temizliği.
- Landscape demo ve survival örneği yakın kuru zemin arayarak başlar. Demo zombisi doğarken su hücrelerini atlar.
- Koyuna 16 boyayla sağ tıklama; isteğe bağlı otlama, yün uzaması ve yavru büyüme hızlanması.
- Yüklenmemiş chunk'ta otlama süresinin durması, sınırlı ortak son tarihler ve hücre değişim aboneliği.
- Sağma/boya sesinin yerel istemcide iki kez çalmasını önleyen izleyici yayını; büyüme bildiriminde yeniden yavruya dönüşün korunması.

- İnek sütü, mantar ineği çorbası ve koyun kırkma; sparse renk/kırkılma durumu ve ölüm yünü eşleşmesi.
- İsteğe bağlı metadata sağlayıcıları ve güncel durum yayını. Yavru zombi XP’si 5’ten native 12’ye düzeltildi.

- Çiftlik hayvanları için et, deri, tüy, varsayılan yün ve XP; ortak sınırlı ganimet teslimi.
- Normal okta eldeki Fire Aspect’in pişirme sayılması ve NPC’nin oyuncu öldürme kredisi alması düzeltildi.

- Canlıya sağ tıklama, doğurma yumurtalarıyla yavru oluşturma ve büyüme.
- Domuz, inek, mantar ineği, koyun ve tavuk için besleme ve çiftleşme.
- Haftalık toplu commit ve 0.x sürüm düzeni, 1.0 doğrulama ölçütleri.
- Python çalışma ve test hedefi 3.15+.

</details>
