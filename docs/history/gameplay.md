# Geliştirme günlüğü

[VoidMC](../../README.md) · [Güncel belge](../../GAMEPLAY_ROADMAP.md)

> Bu arşiv geliştirme sırasında tutulan notları içerir. Her bölümün sonuçları, varsayılanları ve açık işleri ilgili aşamaya aittir.

Ana hedef aktif: orijinal protokolün geniş bir kısmı ve temel oynanış; hızlı ve süslü dünya. Aşağıdaki ilk dilim bütün hedefin tamamlandığı iddiası değildir.

## Doğrulanan ilerleme

- [x] [Ender Gözü](../gameplay.md#ender-gözü). Java 26.1 hedef ve hareket örnekleri, yükleme sınırları, düşme ve kırılma, dokuz kalenin 108 çerçevesi ve doğal bir portalın TCP üzerinden açılarak End’e geçilmesi sınandı.

- [x] [Yeniden doğma çapası](../gameplay.md#yeniden-doğma-çapası). 30 Java 26.1 konum örneği, oyuncu ve dağıtıcıyla yükleme, yatağın yerini alma, son yük için yarış, iptal ve End dönüşü sınandı. Disk kaydı ve özel boyutlara ait yerel kural değişiklikleri kapsam dışında.

- [x] [Deniz tabanı](../world.md#deniz-tabanı). Yosun, deniz çayırı, mercan ve deniz hıyarları için 27 Java blok durumu doğrulandı. Tek blok ve chunk üretimi, sıvı sayıları, ışık ve su altında blok kırma sınandı.

- [x] Oyuncu konum çubuğu. Java 26.1 ile üretilen yedi paket örneği eşleşti. Blok, chunk ve yön geçişleri, gizlenme, yetkili kural değişikliği ve dünyalar arası ayrım TCP ile sınandı. [Kapsam ve sınırlar](../gameplay.md#oyuncu-konum-çubuğu).

- [x] Görüş alanı değişiklikleri TCP üzerinden sınandı. Sunucu sınırı ve istemcinin istediği uzaklık ayrı tutuluyor. Yeni chunk grubu ancak gönderildikten ve istemci onayladıktan sonra görünür oluyor.

- [x] Fener menüsünde tek eşya ile ödeme, piramit seviyesi, ışın engeli, birincil ve ikincil etki seçimi TCP üzerinden sınandı. Süreli etkiler için `StatusEffectsModule` gerekiyor. `AdvancedWorkstationsModule` varsayılan olarak en fazla 128 fenerin seçimini bellekte tutuyor. Fenerin bulunduğu chunk'ı onaylayan son oyuncu ayrıldığında yenileme duruyor. Işın rengi eşitlemesi ve seçimin diske kaydı henüz yok.

- [x] Redstone meşalesi. Yer ve duvar desteği, tersleyici çıkışı, kısa giriş darbesi, 60 tiklik sönüş penceresi, yanma efekti ve yeniden yanma sınandı.

- [x] Redstone tekrarlayıcısı ve karşılaştırıcı. Yönlü sinyal, ayarlanabilir gecikme, kısa darbe, yan kilit, iki analog mod, depo doluluğu ve yerleştirme ile mod tıklaması sınandı.

- [x] Huni. Beş yuvalı yerel menü, sekiz tiklik aktarım, sandık ve varil, fırın yüzleri, düşen eşyaların kısmi toplanması ve redstone kilidi. Chunk onayı, canlı pencere güncellemesi ve kırmada içerik korunması yerel TCP ile sınandı.

- [x] End portalı ve End adaları. Göz, End portalı blok varlığı, platform, ilk jenerik, yatak dönüşü ve bekleyen chunk onayında hedefin değişmesi doğrulandı. Ana ada, dış adalar, obsidiyen sütunları ve chorus bitkileri seed’den gelir.

- [x] Hafif Nether arazisi. Beş biyom, lav denizi ve düşen lav, mantar ormanları, kemik kalıntıları, bazalt kümeleri ve ışık. Sıvı başlığı ve biyomlar TCP paketinde, yeni portal çıkışının zemini ise canlı dünya verisinde sınandı.

- [x] İsteğe bağlı Nether portalları ve örnek dünyalar arası transfer. Ateşleme, iki eksen, Survival beklemesi, koordinat ölçeği, çıkış kurma ve geri dönüş TCP ile sınandı. `Respawn` baytları Java 26.1 ile eşleşti.
- [x] Yağmur ve karın yüzey etkileri. Blok ışığı, açık su kenarı, kar katmanı sınırı ve su/toz kar kazanı ayrımı. Biyom düzenlemesi, chunk onay sırası, sıvı sayısı ve kar üzerinde varlık yükseltme sınandı.

- [x] Yıldırım. Doğal ve programla seçilen çarpma, geçici entity ve ağdan kaldırma, darbe hasarı, yanma, paratoner, bakır oksitlenmesi ve başlangıç alevi. Geç katılım, dünya yalıtımı ve lambaya güç TCP ile sınandı.

- [x] Hava durumu. Dünya başına yağmur ve fırtına, ayrı süreler, oyun kuralıyla durdurma, uyku sonrası açılma ve fırtınada doğal zombi doğması. Geç katılım ve respawn TCP ile sınandı.

- [x] Ender Sandığı. Boyutlar arasında ve yeniden bağlanmada kişisel 27 yuva, sandık kırıldığında içeriğin korunması, kapak ve geç chunk onayı TCP ile sınandı.

- [x] Dünya sınırı. Java 26.1 paketleri ve kesirli kenarları doğrulandı. Bağlanma, yeniden doğma, hareket düzeltmesi, sınır dışı kazı ve daralan çapın hareketsiz oyuncuya verdiği hasar sınandı.

- [x] Çift sandık. Normal, tuzaklı ve bakır yarılar atomik birleşir. İki taraf 54 yuvayı paylaşır. Kırılan yarının düşen eşyası, eski pencere reddi, kapak ve tuzaklı sandık sinyali TCP ile sınandı.

- [x] Tabelalar ve ilk block entity aktarımı. Ayaklı, duvar tipi ve asılı yerleşim. Ön ve arka yüzde dört satır, düzenleme kilidi, boya, mürekkep ve balmumu. Geç katılım, ışıklı chunk ve ACK bekleyen metin TCP ile sınandı.

- [x] Temel redstone. Kol, düğme, basınç plakası, redstone bloğu, doğrudan güç ve tek iletken. Lambanın gecikmeli sönmesi, iki kapı yarısının eşzamanlı açılması ve su dolu tuzak kapısı. TCP testleri oyuncu basışını ve plaka temasını kapsar.
- [x] Redstone tozu. Survival ve Creative yerleştirme, yönlü bağlantılar, basamaklar, analog güç kaybı, iki kaynaklı devreler ve halkanın sönmesi. Geç chunk onayı alan oyuncuya telin ve lambanın son durumu gönderilir.
- [x] Dünya başına 19 etkili oyun kuralı. Java 26.1 ekranında yetkili okuma ve toplu düzenleme. Oyun saati, hava durumu, kar birikimi, rastgele tik hızı, uyku, ölüm ganimeti, iyileşme, doğal doğma, PvP, çevresel hasar, ateş yarıçapı ve kaynak dönüşümü güncellenir.
- [x] İsteğe bağlı ilerleme ağacı. Java 26.1’in üç ekran paketi, uygulama tanımları, AND/OR koşulları ve canlı sekme/yeniden bağlanma. Keşif Defteri gerçek yeme, içme ve zombi ölümlerine bağlanır.
- [x] İsteğe bağlı İstatistikler ekranı. Java 26.1’in dokuz sayaç kategorisi, değişen değerlerin aktarımı, sınırlı oturum profilleri ve üretim, kazı, eşya, ölüm, uyku ile balık işlemlerinden sayım.
- [x] İsteğe bağlı oyuncu havası ve boğulma. Göz hizası, akış yüksekliği, kabarcık sütunu, Respiration, üç koruyucu efekt ve iki iksir. Hava göstergesi, hasar, temiz yeniden doğma ve izleyici yayını TCP ile sınandı.
- [x] İsteğe bağlı yatak, uyku ve doğma noktası. İki yarının işgali, gündüz doğma kaydı, güvenli kalkış, oyuncu eşiği ve sabaha geçiş. Geç izleyici, yatak kaybı, eski chunk ACK’i sırasında değişen yatak ve Nether’dan yatağa dönüş TCP ile sınandı.
- [x] İsteğe bağlı balık avlama. İki el, şamandıra ve ısırma paketleri, açık su hazineleri, saklı kitap büyüleri ve eşya/XP teslimi. Yakalanan oyuncunun çekme paketi, dünya yalıtımı ve dolu kapasitede iptal TCP ile sınandı. Advancement entegrasyonu açık.
- [x] İsteğe bağlı doğal ekin ve kamış büyümesi ile tarla nemi. Onaylı simülasyon alanı, oyuncunun ektiği ve önceden üretilmiş bitkiler, ham ışık ve izleyiciye blok yayını sınandı.
- [x] Çapa, ekin ekimi, kemik tozu, sap ve meyve dönüşümü ile hasat. Ham ışık doğrulaması, kök eşyası, suya kapılma ve diğer istemciye efekt yayını TCP ile sınandı.
- [x] Nilüferin kaynak sıvı ışınıyla yerleştirilmesi, kamış ve ateş böceği çalısının uygun zemine dikilmesi, destek kaybı, su akışı ve ganimet. Kamış desteği bir tick sonra yeniden denetlenir. Ateş böceği çalısı kemik tozuyla çoğalır.

- [x] İnek, domuz ve tavukta 26.1 iklim görünümleri. Doğal doğma, yumurta, demo komutu ve çiftleşme. Koyun yününde 26.1 boya karışımı ve ebeveyn rengi. İlk paket, sonradan katılım, kapasite ve görünümlerin kaldırılması yerel TCP ile sınandı.
- [x] Doğal çiftlik hayvanı sürüleri. 26.1 biyom ağırlıkları, yerleşim, ham ışık ve iklime göre ilk koyun rengi. Onaylı görüş alanı, sınırlı nüfus ve dünya kaldırma temizliği. Doğal pembe koyunda ilk yayın, geç katılım ve kırkma TCP ile doğrulandı.
- [x] Gerçek 26.1 istemcisinde güncel giriş, seed 42 arazi/ışık/HUD ve demo zombisi. Görsel kontrolde saptanan göl üstü doğma noktası için sınırlı kıyı araması. Kuru zemin, başlangıç konumu ve chunk merkezi Python ve TCP ile doğrulandı.
- [x] On altı boya, iki el ve Creative/Survival tüketimi; native 128 etkileşim vakası. Seçilmiş koyunda chunk yüklenmesine bağlı otlama, yün uzaması ve zorlanmış bekleme eklemeyen yavru büyümesi. Native GoalSelector/EatBlockGoal 16 iz ile karşılaştırıldı. Yeme yönelme ve gezinme açık.
- [x] İnek ve mantar ineği sütü, mantar ineği çorbası, iki el ve Creative/Survival kap dönüşümü. Koyun kırkma, makas aşınması, renk ve kırkılma API’si, geç izleyici ve ölüm yünü eşleşmesi. Native ItemUtils ve 64 koyun durumu karşılaştırıldı. Kullanıcı boyası ve isteğe bağlı otlama ile yün uzaması eklendi. Mantar ineğinin özel davranışları açıktır.
- [x] Ekipmansız yavru zombi için native 12 XP; yetişkin 5 XP ve ganimetleri korunur. Binek ve yaratık ekipmanı ayrı işlerdir.

- [x] Yetişkin domuz, inek, mantar ineği, varsayılan koyun ve tavuk için native item/XP ganimeti, Looting ve pişmiş et; yavru guard’ı, son oyuncu kredisi ve dolu havuzda sınırlı teslim. Ağdan saldırı, item metadata’sı ve survival envanterine toplama sınandı. Sağma, kırkma ve yün rengi ürün bileşenine bağlandı; diğer türler açık.

- [x] Temel çiftlik türlerinde uygun yem, iki el ve Creative/Survival tüketimi, beslemeyle büyüme hızlandırma ve ek bekleme, yaklaşarak çiftleşme, yavru oluşturma ve sınırlı XP teslimi. Native tür nitelikleri ve besleme hesabı doğrulandı.

- [x] İsteğe bağlı canlıya sağ tıklama olayı, aynı tür yumurtayla yavru oluşturma, 42 native yavru boyutu ve metadata alanı. Yaş alan türler için yüklenmiş chunk süresine bağlı büyüme ve fizik gövdesi güncellemesi var.

- [x] İsteğe bağlı doğurma yumurtaları, iki el kullanımı, Creative ve Survival tüketim kuralları, kaynak sıvı hedeflemesi ve yarım blok/çit yüksekliği. Demo yumurtadan çıkan zombiyi fizik ve saldırıya bağlar. İptal, kapasite ve modül kaldırma testleri var.

- [x] Blok ve yaşayan varlık seçimi. 26.1 referansıyla 29.873 statik blok durumunun normal ve veri isteyen seçim sonuçları doğrulandı. Creative oluşturma, Survival slot değişimi, istemci görünürlüğü ve erişim sınırı TCP ile sınandı.

- [x] Normal ok ve yay, Power, Punch, Infinity ve isteğe bağlı Flame I. Flame vuruşları yanma süresi, su teması, kalkan, zırhın son dayanıklılık puanı ve ölüm ganimetiyle birlikte sınandı. Kuru mum, mumlu pasta ve kamp ateşi değişiklikleri izleyicilere yayımlanıyor.

- [x] Oyuncu sunucu itiş vektörü, native kuvvet hesabı ve Netherite slot direnci; kalkan çarpışması/darbe dokunulmazlığı sırası, native izleyici/sahip paket ayrımı, normal PvP ve zombi hasarı. İptal, geç yayın, teleport ve izleyici kilidi testleri eklendi. Tam player travel/yerçekimi/sürtünme ve mermi itişi tamamlanmadı.

- [x] İsteğe bağlı canonical oyuncu zırh koruması/aşınması, zırha özgü Kırılmazlık, hasar etiketi/Elytra/Netherite istisnaları, kask ön aşınması ve 49–52 kırılma efektleri. PvP, zombi saldırısı, ölüm ganimeti, dokunulmazlık farkı ve açık menü güncellemesi TCP ile sınandı. Özel component/attribute değişimleri, Breach/piercing ve yaratık ekipmanı açıktır.

- [x] Standart kalkanın ana/ikinci el kullanımı, 5 tick kaldırma gecikmesi, yön ve hasar etiketi, dayanıklılık ve balta cooldown'ı. Hasar iptali, geç ağ iptali, geç izleyici ve yemekle kullanım sahipliği TCP ile sınandı. Kalkan çarpışmasının oyuncu itişi eklendi; delici mermiler açıktır.

- [x] Canonical envanterle yakın dövüş silah aşınması, kırılma ve ana el efekti 47. Madencilikte ortak Kırılmazlık hesabı. Son vuruşta Looting korunması, hasar iptali, geç ağ iptali ve açık menü slotu TCP ile sınandı.

- [x] Yetişkin zombi ganimeti, öldürücü vuruşun Looting/Fire Aspect etkileri, yakın tarihli oyuncu hasarı için XP ve süreli ceset kaldırılmasında native 60 efekti. Saldırıdan yerdeki ganimeti toplamaya kadar TCP ile sınandı.

- [x] Kuru mağara ağı, yüzey ağızları ve odalarda kaya cepleri. Seed 42 örneğinde yüzeyden açık cevhere ve derin kata yürüyüş üretim çıktısında sınandı. Akiferler ve Vanilla mağara dağılımı ayrı konulardır.
- [x] Clientbound `world_event` (0x2E) ve oyuncu kazması için 2001 kırma efekti. İptal, eski blok durumu, alıcı ve mesafe sınırı TCP üzerinden sınandı.

- [x] Seed ile belirlenen yeraltı damarları ve derin kayrak tabakası. Survival kazmada cevher ganimeti, Silk Touch, Fortune ve isteğe bağlı XP küreleri. Doğal yapı üretimi ayrıca ele alınacak.

- [x] Oyuncu ölünce envanter ve XP aktarımı, Kaybolma Laneti ve `keep_inventory`. Aynı dünyadaki gözlemci, ayrı dünyaya yalıtım, yeniden doğma sonrası toplama ve bağlantı kesildikten sonra bekleyen eşyaların ortaya çıkması TCP ile doğrulandı.

- [x] Başlangıç mimari ve 37 test yeniden doğrulama.
- [x] 26.1 gameplay alanlarını sürüm kaynağından inceleme; kaynak SHA-256'ları saklama.
- [x] Creative oyuncu envanteri, hotbar ve offhand; yaygın click yolları.
- [x] Basit creative kırma/koyma, sequence ACK, authoritative correction, erişim/konum/gövde denetimleri.
- [x] Aynı instance ve görüş alanındaki oyunculara blok güncellemesi.
- [x] Deterministik 2D gürültü ve toplu bölüm yazımıyla süslü arazi. Çamurlu bataklık, kıyı bitkileri ve chunk sınırlarını aşan ağaç taçları.
- [x] Biyoma göre kaya ve devrilmiş gövde. Negatif chunk sınırı, tek blok sorgusu, palet kodlama, düzenleme sonrası cache ve gerçek TCP aktarımı sınandı.
- [x] 52 unittest/TCP testi; yerel terrain benchmark ve yeni demo üzerinde tam fake-client.

## Hedefin devamı

- [x] [End geçitleri](../gameplay.md#end-geçitleri), çift yönlü oyuncu ve inci geçişi, ejderha zaferinde açılan merkez portalı ve yeniden çağırma döngüsü.
- [x] Aynı End dünyasında canlıların, düşen eşyaların, deneyim kürelerinin ve iki yolculu canlı bineğin geçit kullanması.
- [x] Tekne, sal ve vagonlarla End geçişi, yolcu paketleri, izleyici değişimi ve park edilmiş araçların olayla uyandırılması. Blok hunisi ile vagon depoları çift yönlü çalışır.
- [ ] Ender Dragon karşılaşmasının kalan davranışları ve yaratıkların boyut geçişi.

- [x] Oyuncu görünürlüğü/Tab: instance izolasyonu, chunk ACK sonrası spawn, destroy/re-entry, kabul edilen hareket/rotasyon, el animasyonu, temel crouch/sprint ve ekipman senkronizasyonu (backend/TCP doğrulandı).
- [x] Yaygın placement state kuralları (yön, slab, stairs, log axis, waterlogged), atomik çok bloklu kapı/yatak; kapı/trapdoor/gate/lever kullanımı ve temel su/lava/powder snow bucket (unit/TCP doğrulandı).
- [ ] Özel placement/komşu şekilleri, tüm destek/outline kuralları ve kalan item kullanım davranışları.
- [x] Normal ve yapışkan pistonların blok hareketi, kısa darbesi, 12 blok sınırı ve geç katılım animasyonu (Java 26.1 ve TCP).
- [x] Pistonla oyuncu ve canlı itme, bal ile taşıma ve balçık hızı. Java 26.1 şekilleri ve oyuncu düzeltmesi TCP ile sınandı.
- [x] Normal ve parlayan eşya çerçevesi, yerleştirme, eşya döndürme ve yönlü karşılaştırıcı girişi. Java paketleri ve yerel TCP doğrulandı.
- [ ] Pistonla diğer varlık türlerinin hareketi.
- [x] Generic 9x1–9x6 ortak container ekranları; tek chest/barrel erişimi; revision/pencere kontrolü, iptal ve stale plan doğrulaması (creative sağlayıcı ile unit/TCP).
- [x] Ortak creative/survival/adventure envanteri; son game-mode'a göre clone/drag/fly kısıtları; armor filtresi; item tüketimi ve damage/block_state alt kümesi.
- [x] Player 2×2 / crafting-table 3×3, 1030 normal tarif, recipe book/autofill, doğru material/remainder/output commit ve shared screen/window kimliği.
- [x] Furnace/blast furnace/smoker: 107 cooking tarifi, 280 yakıt, paylaşılan üç slot, yanma/ilerleme, native kitap/display/property ve sınırlı autofill (unit/TCP).
- [ ] Tam item component verisi, özel crafting, sandık kilidi ve loot tabloları, block entity disk kaydı, furnace XP orb/çıktı ödülü, autofill taşma drop'u, huni vagonunun tüm emiş kuralları, campfire/stonecutter/trade/smithing.
- [x] İsteğe bağlı item entity, held/GUI throw, cursor/bucket taşması, dolu tek chest/barrel içerik düşürme, kısmi pickup, merge/expiry ve temel fizik (unit/TCP).
- [x] Temel survival kırma süresi, blok çatlama animasyonu, büyüsüz block loot, alet yıpranması ve atomik kaynak tüketimi.
- [ ] Değişen kazı koşullarında kalan ilerleme, büyülü/dynamic loot adaptörleri; vanilla item çevre/akış/hasar kurallarının tamamı.
- [x] İsteğe bağlı sağlık/hasar/iyileşme, food/XP durum API'si, ölüm ekranı ve aynı-instance respawn; ACK'li tam view/entity yeniden yükleme.
- [x] Temel player melee: hedef/menzil/gerçek collision ray, crouch, charge, ortak silah/zırh/toughness ve temel velocity knockback.
- [x] İsteğe bağlı XP küreleri, native value/count/merge/pickup, float32 seviye hesabı ve atomik furnace output/break ödülü (unit/TCP).
- [x] İsteğe bağlı oyuncu blok çarpışması, gerçek zemin doğrulaması, normal iniş hasarı; teleport/ACK/reset ve legal chunk geçişi (unit/TCP).
- [x] Saman/bal/yatak/slime/sivri damlataş iniş hasarı, Jump Boost güvenli mesafesi; native enchantment component taşıması, Protection/Feather Falling ve öncelikli hasar değiştiricileri (unit/TCP).
- [x] İsteğe bağlı ölüm envanteri ve XP kuralı, Kaybolma Laneti, gecikmeli toplama ve kapasite dolduğunda bekleyen eşya/XP.
- [ ] Tam native player travel/hız/yerçekimi/flight, entity çarpışması, özel blok yan etkileri, tam attribute/effect/enchantment sistemi; Mending, mob/ore XP kaynakları, tam combat/effect/özel silah/projectile davranışları.
- [x] Uygulamanın oluşturduğu saldırılabilir living entity: ACK/instance görünürlüğü, can/hasar/ölüm, açık hareket/kaldırma API'si, açık demo hedefi ve /spawn.
- [x] İsteğe bağlı temel su: level/falling/çekilme, kaynak dönüşümü, slope araması, bounded rezervasyon ve atomik kırılgan blok loot'u.
- [x] İsteğe bağlı lav akışı ve su teması. Overworld ve Nether gecikme ve menzili, bazalt, obsidyen, kırık taş ve taş tepkileri, kova iptali ve canlı paketler doğrulandı.
- [x] Nether su kovası buharlaşması, 26.1 dış hatlarıyla kova hedefi, değişimsiz başarılı kullanımlar, suyla sönen mum ve kamp ateşi. Aynı instance sesleri, envanter ve plan iptali TCP üzerinden doğrulandı.
- [x] Su, lav ve toz kar kazanlarına kova kullanımı, su ve cam şişe etkileşimi, Nether'da kazan suyu, 26.1 iksir bileşeni ve dolu envanter teslimi.
- [ ] Kalan doğal yaratıklar, AI, yaratık ekipmanı, ganimet, XP, kazan yağmuru ve damlataşı, yıkama, doğrudan kova ganimeti ve diğer oynanış paketleri.
- [x] Açık yetişkin zombi hedef/geri saldırı, bounded ground navigation, fizik üzerinden takip/sıçrama, native temel hasar/menzil/cooldown ve hasar kaynağı aktarımı (unit/TCP).
- [x] İsteğe bağlı doğal Overworld zombi doğması: native flag/biyom/ışık, bounded aday/pending/cap, atomic kaynak kontrolü, owned despawn; lazy saat ve ham ışık API'si (unit/TCP).
- [x] Normal iskelet için yay ekipmanı, görüş hattı, çekiş ve zorluk zamanlaması, ok isabeti, doğma ağırlığı ve temel ganimet. Java 26.1 referans çıktıları ve TCP senaryoları.
- [x] Creeper yaklaşması, fitil, siper, çakmak, ateş topu ve yıldırım. Java 26.1 patlama paketi, oyuncuya özel itme, dünya kuralları, blok ve ganimet işlemi ile doğal doğma.
- [x] TNT. Elle, redstone ve alevli okla ateşleme, kararsız blok, katı blok fiziği, geç katılım ve kısa fitilli zincir tepkime. Java 26.1 paketleri ve hareket örnekleri karşılaştırıldı.
- [ ] Diğer doğal mob türleri ve native population/ticket/pack/finalizeSpawn; tüm native mob goal/navigation davranışları, zombi güneş/kapı/dönüşüm/reinforcement, entity armor/loot/XP, mermi/patlama itişi, tam player travel/pose/effect kapsamı ve GUI.
- [x] Açıkça izlenen kara entity'lerinde bounded yerçekimi/gerçek blok çarpışması, uyku/uyandırma ve hasarla aynı commit'te melee geri itme; otomatik ve TCP kontrolü.
- [ ] Kara fiziğinin step-up, değişken yüzey sürtünmesi, yüzme/akış, düşme hasarı/attribute ve entity-entity collision kapsamı; doğal spawn ve tüm mob AI davranışları hâlâ açık.
- [x] Hızlı 2B kafes ve toplu sütun üretimi. On bir biyom, dört ağaç türü ve değiştirilebilir quart biyom deposu. Savanlarda akasya tacının komşu chunk'a taşması ve kuru bitkiler sınandı.
- [x] İsteğe bağlı skylight/blocklight, native state/face verisi, bounded coalesced relight ve üç native heightmap; ACK arası blok onarımı.
- [x] Canlı biyom düzenlemeleri ve `chunk_biomes` paketi. Onaylı görünüm, yükleme sırasında birleştirme, eşzamanlı düzenleme, yeniden doğma ve geç katılım TCP ile sınandı.
- [ ] Native incremental chunk/ticket fazları, ek arazi ve yeraltı çeşitliliği, gerçek GUI istemcisiyle dünya kontrolü.
- [x] Paket kapsam envanteri: codec-only, gerçek handler ve doğrulanan davranışlar ayrı sayılacak; sadece paket sınıfı bulunması destek sayılmayacak.

`SwingArm` ve `PlayerInput` görünürlük modülünde kullanılır. `PlayerAction` sprinti başlatıp durdurur. `UseItem` kova kullanımını, seçilmiş yiyecek ve içecekleri, kalkan kaldırmayı, yay çekmeyi ve olta kullanımını ilgili bileşene iletir. Yay, `PlayerDigging` paketindeki kullanımı bırakma eylemiyle ateşlenir. Kova hedeflemesi blok çarpışma kutularını kullanır.

Görünürlük aşaması: yeni entity codec'leri, PlayerPosition/View/Settings/Equipment/Flight olayları, async modül temizliği, ACK ilerleme sorgusu ve reconnect kimlik koruması eklendi. O aşamada 77 test doğrulandı. Yeni etkileşim/sampler aşamasında toplam 115 test geçer. Kayıtlı 80 codec / tabloda 257 kayıt, davranış kapsam yüzdesi değildir; PROTOCOL_COVERAGE.md her paket için sınırı gösterir.

Vanilla kuralları modül olarak kalacak; çıplak framework boşta simülasyon yapmayacak. Önceki hedefte ayrı bırakılan disk kaydı ve online-mode doğrulaması bu aşamada eklenmedi.

Kaynak: https://github.com/PrismarineJS/minecraft-data/tree/master/data/pc/26.1 (protocol.json, blocks.json, items.json); derleme aracı runtime bağımlılığı değildir.


Etkileşim aşamasında paylaşılan packed property/collision verisi, 64 değişiklik / 512 dependency sınırlı atomik set_blocks, iptal edilebilir son plan olayı, bir section'da toplu güncelleme ve chunk üretmeden çalışan örnek generator sampler'ları eklendi. Unit/TCP senaryoları iptal, eski plan, chunk sınırı/bütçe hatası, yarım yapı temizliği, waterlogged fluid count, gerçek collision kutuları, bucket ray ve modül kaldırma durumlarını içerir. Geniş vanilla hedefi aktif kalır; survival, entity/drop ve container aşamaları tamamlanmadı.


Container aşaması: 30 yeni codec/model/TCP testiyle toplam 145 test. İki oyuncunun aynı stack'i alma yarışı, callback sırasında menü/slot değiştirme, eski pencere/state, offhand gizli slot, drag, cursor dönüşü, yavaş izleyici, instance izolasyonu, lazy abonelik ve bağımlı modül temizliği kapsanır. Protokol kayıt sayısı 82/257'dir; davranış yüzdesi değildir. Geniş hedef aktif: nonempty anchor/drop ve taşma davranışları item entity aşamasıyla vanilla akışına geçirilecek; survival, sağlık/respawn, crafting ve görsel dünya/ışık eksikleri sürer.


Eşya aşaması: toplam 183 test (önceki 145 + 38 item codec/model/TCP senaryosu). 26.1 lpVec3 byte fixture'ları bağımsız upstream koduyla doğrulanır. Drop rezervasyonu ve final block effect; dolu container içeriği, bucket/cursor taşması, stale/cancel/capacity yarışı; kısmi pickup, iki oyuncu ve açık menu inventory senkronu; view ACK/instance izolasyonu, slow/cancelled writer ve cleanup; gerçek timer/worker ve budgeted swept AABB kapsanır. Codec kaydı 84/257'dir, davranış yüzdesi değildir. Mevcut sağlayıcı creative olduğundan survival tüketim/loot henüz yoktur. Önceki container aşamasındaki drop koruması, item modülü kurulduğunda atomik drop akışına dönüştü. Geniş hedef aktiftir: survival, combat/health/respawn, crafting, bileşenler, ışık/biyom ve GUI kontrolü sürer.


Sağlık/respawn/combat aşaması: önceki 183 + 33 yeni codec/model/TCP senaryosu, toplam 216 test. 12 yeni codec ile kayıt 96/257'ye çıkar; davranış tamamlanma yüzdesi değildir. Bağımsız 26.1 schema fixture'ları, registry sıralı hasar, sağlık/food/XP/attribute, creative/spectator immunity, iptal/reentrant/stale hook, uygun olmayan eylemlerin son commit'te reddi, eski/new chunk ACK ayrımı, UI/entity/item reset, tek respawn işi sınırı, slow client ve parent/child temizliği kapsanır. Sağlık/combat boşta tick açmaz. Runtime sağlayıcı inventory hâlâ creative'tir; survival blok loot, crafting, özel combat, çevresel simülasyon, disk kaydı ve ışık/biyom/GUI geniş hedefin devamıdır.


Survival aşaması: 41 yeni data/model/TCP senaryosu ve önceki 216 test birlikte doğrulanır. Ortak inventory sahipliği, creative uyumluluk cephesi, mode-aware container clone, component koruma ve ad lookup; süre/erken finish/abort, doğru alet, instant/unbreakable/fluid, durability, çok parçalı loot, source/capacity/cancel/stale kaynak atomikliği, bucket ve bağımlı cleanup kapsanır. Eklenen tek wire codec ile kayıt 97/257'dir; vanilla tamamlanma yüzdesi değildir. Bu ilerleme geniş hedefi tamamlamaz: crafting, food/çevre simülasyonu, XP orb, bileşenlerin bütünü, hareket solver'ı, ışık/biyom ve GUI kontrolü sürer.


Crafting aşaması: 31 yeni data/wire/model/TCP senaryosu; tüm 1030 normal tariften grid örneği, target-schema byte fixture'ları, bağımsız book decoder, 2×2/3×3 kaynak tüketimi, shift/drag/readonly output, autofill, remainder/drop/pending dönüş, stale/state/mode kaynakları, iki player ekranı, shared window counter, reentrant kaldırma, başarısız/pending open ve boşta kaynak temizliği kapsanır. Önceki temel 257 testlik kaynaktır; son tam doğrulama BENCHMARK.md'de tutulur. Codec kaydı 104/257'dir; vanilla tamamlanma yüzdesi değildir. Şimdiki book politikası bütün normal tarifleri açar; advancement keşfi değildir. 485 özel/processing tarifi ayrı serializer ve oyun kuralları gerektirir; yanlış normal tarife dönüştürülmez. Geniş hedef hâlâ açık: özel crafting, food/çevre/XP, processing, entity/hareket, ışık/biyom ve gerçek GUI kontrolü.


Entity/su aşaması: önceki 288 + 42 yeni unit/TCP senaryosu. Native 26.1 codec'leri
yeniden kullanılır; kayıt 104/257 kalır ve davranış yüzdesi değildir. Living tip
verisi 91 kayıttır; health/zırh vanilla registry istatistiği diye sunulmaz.
Su id/property/shape verisi 26.1, akış kontrolü için Paper 26.1.2 patch bağlamı
karşılaştırıldı; tam vanilla simülasyonu iddia edilmez. İki Kasım'da gerçek
vanilla istemcide login/terrain/HUD görüntüsü görüldü; yeni entity/su GUI
etkileşimi kontrol edilmedi. Geniş hedef aktif kalır.


- [x] Ayrı FoodModule/StatusEffectsModule/MetabolismModule: 43 default consumable,
  iptal/deadline/offhand/remainder atomikliği, 15 seçilmiş etki, saturation/food
  tüketimi, natural regen/starvation/peaceful ve native inventory düzeltmesi.
  Wire/TCP testleri otomatik kullanım ve late-viewer durumunu da denetler.
- [ ] Potion contents ve bütün component/effect/attribute kuralları, raid/trial
  tetikleyicileri, tam fluid/pose hareket tüketimi ve bu aşamanın GUI kontrolü.

Food aşaması geniş hedefi tamamlamaz. Processing/furnace, özel tarifler,
çevre/AI/hareket, XP, ışık/biyom ve hızlı arazinin görsel zenginliği devam eder.
Yeni protokol envanteri 109/257 codec'tir; vanilla tamamlanma yüzdesi değildir.

## Pişirme aşaması

Normal furnace, blast furnace ve smoker isteğe bağlı servis olarak eklendi.
Exact 26.1 native süre/yakıt, 107 tarif, 280 yakıt, üç slot ekranı, ortak kitap,
autofill/ghost, lit world state, kaynak/epoch/revision kontrolü, gecikmiş callback
bütçesi ve kesintili yayın onarımı uygulanır. Yeni wire codec yalnız property
paketidir; kayıt 110/257 olur ve vanilla tamamlanma yüzdesi değildir.
Native XP orb/ödül, component-aware autofill ve taşma drop'u henüz tamamlanmadı;
tarif adetleri kaybolmadan tutulur. Kalıcı kayıt ve native chunk ticking fazı
da ayrıca gerekir. Geniş hedef entity AI/doğal spawn, çevre/hareket/XP,
diğer processing/özel tarifler, attribute/component kapsamı, hızlı arazinin
ışık/biyom/görsel zenginliği ve gerçek GUI doğrulamasıyla devam eder.

Pişirme aşaması son doğrulaması: asıl klasörde 490 test 48.117s içinde geçti;
110 kayıtlı codec / 257 tablo girdisi. Ölçüm kapsamı ve kalan işler BENCHMARK.md
ve PROTOCOL_COVERAGE.md içindedir. GUI etkileşimi bu sonuca dahil değildir.

## XP aşaması

XP orb, birleştirilmiş share sayacı, native iki-tick pickup, float32 progress/
level, fırın output/break claim ve hazırlanmış XP/drop atomikliği eklendi.
Var olan codec'ler yeniden kullanılır; kayıt110/257 kalır, davranış yüzdesi değildir.
Mending, mob/ore XP kaynakları, ölüm/respawn XP politikası, özel surface/fluid/
pose/chunk simülasyonu hâlâ devam işleridir. Bounded award kapasitesini aşan
fırın bankı kaybolmaz; büyük banklar için parçalı payout politikası ayrıca gerekir.
Özel crafting/processing, tam components/attributes, entity AI/doğal spawn,
hareket/çevre simülasyonu ve hızlı dünyanın ışık/biyom/görsel zenginliği de açık.

XP aşaması son doğrulaması: asıl klasörde531 test 50.637s içinde geçti;
110 codec/257 tablo girdisi. Ölçüm sınırları BENCHMARK.md içindedir. Yeni GUI
etkileşimi bu sonuca dahil değildir; geniş hedef devam eder.

## Dünya çeşitliliği ve hızlı section kodlaması

On bir biyomun quart hücreleri, meşe, huş, ladin ve akasya sınırları,
soğuk ve sıcak yüzeyler, seyrek dekorlar bulunur. Dört köşe hash'i katman
başına 256 sütunu besler. Üretici küçük materyal tablosu, sınırlı örnekleme
önbelleği, değişmez biyom paletleri ve sıkı blok kodlaması kullanır.

Native26.1 statik kaynakları ve bağımsız wire writer'ı1..3/7 bit biyom,
4..8/15 bit blok paleti ve fluid-count sırasını doğrular. Gerçek TCP senaryoları
9-ID direkt biyom paletini, blok düzenlemesinden sonra cache invalidation'ı
ve ikinci oyuncunun yeni snapshot almasını denetler. Canlı biyom yayını için
`set_biome_live` ve `publish_biomes` metodları kullanılır. Üstten PNG, üretilen
blokların yaklaşık renklerle çizilmiş görünümüdür.

Bu adım geniş hedefi bitirmez. Işık/heightmap ve GUI yanında kalan gameplay:
AI/doğal spawn/geri saldırı, entity hareket/loot/XP, authoritative player
hareketi, death/ore/Mending XP, özel tarifler/processing, bütün components/
attributes, fluid/çevre ve native chunk simülasyonu sürer. Kalıcı sunucu kullanıcı
isteğiyle kapalı tutulur; doğrulama listener'ları yalnız test ömründe açılır.

Dünya aşaması son doğrulaması: asıl klasörde555 test 53.200s içinde geçti;110 codec/257 tablo girdisi. Ölçüm yöntemleri ve sınırları BENCHMARK.md içindedir. Yeni GUI/ışık doğrulaması açık, geniş hedef aktiftir.

Işık aşaması son doğrulaması: asıl kaynakta 595 test 77.099s içinde geçti; 111 codec/257 tablo girdisi. Ölçüm yöntemleri BENCHMARK.md içindedir. Gerçek GUI ve geniş oynanış hedefi sürer.

Kara fiziği son doğrulaması: asıl kaynakta 617 test 57.450s; 111 codec/257 tablo girdisi. Ölçüm kapsamı BENCHMARK.md içinde; yeni GUI ve geniş hedef sürer.

Zombi aşaması son doğrulaması: asıl kaynakta 642 test 60.207s; 111 codec/257 tablo girdisi. Ölçüm kapsamı BENCHMARK.md içinde; doğal spawn, yeni GUI ve geniş hedef sürer.

Doğma/saat aşaması: asıl kaynakta 685 test 151.007s; 111 codec/257 tablo girdisi. Ölçüm sınırları BENCHMARK.md içinde; yeni GUI ve geniş hedef sürer.
