# Sürüm notları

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

Güncel sürüm 0.3.0’dır. Bu bölüm GitHub’da yayımlanmış bir etiket veya
sürüm olduğunu belirtmez. Haftalık yayında doğrulanan değişiklikler tarihli
sürüm başlığına taşınır. Ayrıntılı kapsam `README.md`, `GAMEPLAY_ROADMAP.md`
ve `BENCHMARK.md` içindedir.
