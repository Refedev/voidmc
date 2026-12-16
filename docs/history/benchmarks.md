# Ölçüm günlüğü

[VoidMC](../../README.md) · [Güncel belge](../../BENCHMARK.md)

> Bu arşiv geliştirme sırasında tutulan notları içerir. Her bölümün sonuçları, varsayılanları ve açık işleri ilgili aşamaya aittir.

## 31 Ekim 2026 · Bellek ölçümü

Bu dosya ardışık aşamaların tarihsel ölçümlerini korur. Güncel doğrulama ve
ölçüm kapsamı en son bölümdedir; eski test sayıları güncel destek sayısı değildir.



Linux, CPython 3.12.14, aynı makine ve aynı betik. Eski kaynak kullanıcı tarafından verilen ZIP; yeni kaynak framework 0.2.0. Her sürüm ayrı Python işleminde ölçüldü. Importlar tamamlandıktan sonra `tracemalloc` başlatıldı; örneklerden önce `gc.collect()` çağrıldı.



**Bu sayılar toplam işlem RAM'i, gerçek oyuncu başına maliyet veya kapasite testi değildir.** Gerçek socket/OS buffer'ları, import edilmiş kod ve bir oyunun modülleri bu ölçümde kapsam dışındadır.



Her iki sunucuda bir platform dünyası/instance ve görüş mesafesi 8 kullanıldı. Bekleyen bağlantılar mock writer + StreamReader ile yalnızca HANDSHAKE aşamasında oluşturuldu. Tracker ölçümü 1000 ayrı görüş alanı ve yarıçap 8 içindir; listeler çağrı sonunda serbest bırakıldı.



| Tutulan Python tahsisi | Önce | Sonra | Azalma |

| --- | ---: | ---: | ---: |

| Server + tek platform dünyası/instance | 2.015.963 B | 571.558 B | %71,6 |

| 1000 bekleyen bağlantı; yukarıdaki server hariç | 5.422.568 B | 1.361.328 B | %74,9 |

| 1000 görüş alanı takipçisi; server/connection hariç | 26.472.888 B | 112.888 B | %99,6 |



Server durumundaki farkın büyük bölümü kodlanmış registry byte'larıyla birlikte ikinci bir tam JSON/NBT ağacının tutulmamasından gelir. HANDSHAKE farkının büyük bölümü kullanılmayan handler'ların oluşturulmamasıdır. Tracker farkı kalıcı koordinat setinin kaldırılmasıdır. Bu kazançlar tam oynayan bir bağlantının aynı oranla küçüleceği anlamına gelmez.



Yeni sürümü tekrar ölçmek için proje kökünde:



```bash

python tools/benchmark_memory.py --count 1000 --radius 8

```



Eski sürümün açılmış klasörünü karşılaştırmak için:



```bash

python tools/benchmark_memory.py --project-root /path/to/original/mc-void-server --count 1000 --radius 8

```



Import yolu ölçüm başlamadan seçilir. Sonuç JSON olarak yazılır. Toplam süreç RAM'i için ayrıca aynı oyuncu ve oyun senaryosunda RSS/PSS ölçülmelidir; bu çalışma Minestom ile karşılaştırma içermez.



## Doğrulama



- 20 unittest: TCP giriş/çıkış, ACK bekleme, küçük batch'ler, compression açık/kapalı, instance sohbet izolasyonu, hareket iptali, run iptalinde açık bağlantıların kapanması, cache sınırları, 26.1 bölüm sayımları ve palette kodlama.

- Demo üzerinde TCP fake client: status/ping, 28 registry + tags, giriş, 81 başlangıç chunk'ı, hareketle 54 yükleme/54 boşaltma, sohbet, keep-alive ve yanlış protokol reddi.

- Gerçek Minecraft GUI istemcisi bu ortamda çalıştırılmadı. Kullanıcının 26.1 istemcisiyle son bağlantı kontrolü hâlâ gereklidir.



## Blok deposu aşaması: yerel yeniden ölçüm



31 Ekim 2026, Windows, CPython 3.14.6. Yukarıdaki Linux/3.12 sonuçlarıyla doğrudan performans karşılaştırması değildir. Aynı yerel Python ile önce/sonra, `--count 1000 --radius 8`:



| Tutulan Python tahsisi | Başlangıç | Blok deposuyla |

| --- | ---: | ---: |

| Server + tek instance | 575024 B | 575334 B |

| 1000 bekleyen bağlantı | 1412664 B | 1412664 B |

| 1000 görüş takipçisi | 120856 B | 120856 B |



`python tools/benchmark_blocks.py`: importlar ve server kurulumu hariç; cache kapalı, boş generator, 1000 ayrı chunk.



- 1000 boş chunk okuması sonrası net: 64 B (kalıcı chunk girdisi yok).

- Her chunk'a bir blok yazıldıktan sonra ek tutulan tahsis: 1371784 B.

- `reset_blocks()` sonrası başlangıca göre kalan: 248 B.



Bunlar tracemalloc tahsisleridir; toplam işlem RAM'i veya gerçek oyuncu kapasitesi değildir. Yeni blok deposu maliyetini ayrı gösterir; ilk ölçüm aracı blok değişiklik yükü içermez.



Başlangıç 20 test geçti. Blok deposuyla 37 test geçti: palette genişlikleri/global palette, uniform/boş bölüm, negatif koordinatlar, yükseklik sınırları, fluid count, legacy biyom/sıvı koruma, snapshot sahipliği, instance izolasyonu, cache kapalıyken değişiklik koruma, düzenlenmiş chunk sınırı ve hata atomikliği, içerik anahtarlı çerçeve cache'i ve düzenlenen chunk'ın gerçek TCP aktarımı dahil. GUI istemcisi kontrolü hâlâ yapılmadı.



Tam demo fake-client testi de geçti: status/ping, 28 registry, 81 ilk chunk, hareketle +54/-54 chunk, sohbet, keep-alive ve yanlış protokol reddi. Test sunucusu ayrı geçici yerel portta çalıştırılıp kapatıldı.



## Creative + Landscape aşaması



Windows 11 / CPython 3.14.6. `python tools/benchmark_terrain.py --count 64 --seed 42`, 64 farklı koordinatta sıralı/cache'siz bölüm üretimi:



| İş | Ortalama | p95 |

| --- | ---: | ---: |

| Arazi üretimi | 5.021 ms | 5.703 ms |

| Section kodlama | 3.745 ms | 4.252 ms |

| Section verisini zlib level 1 sıkıştırma | 0.014 ms | 0.019 ms |



Ortalama section byte boyutu 5678 B. Bunlar tek yerel koşunun mikro ölçümleridir; network throughput/gerçek oyuncu kapasitesi değildir. Paket framing/ışık verisi/snapshot kopyalama bu zamanların dışında; ilk gerçek gönderim ayrıca bunları içerir. Generator hâlâ senkrondur; küçük maliyet hedeflenir, ağır uygulama generator'ları için worker çözümü ayrı aşamadır.



Aynı `benchmark_memory.py --count 1000 --radius 8` (platform instance, gameplay metadata yüklenmeden): server+instance 575322 B; bağlantılar 1412664 B; tracker'lar 120856 B. Bu tracemalloc ile tutulan tahsistir; toplam RAM değildir ve dolu terrain dünyası maliyetini ölçmez.



52 test: eski 37 test + 15 gameplay/terrain testi başarılı. Gerçek TCP'de iki oyuncuya blok değişikliği, iptal/reach düzeltmesi, envanter slotu/yerleştirme, gövde çakışması ve modül kaldırma; unit testlerde envanter işlemleri, 26.1 slot formatı/border alanı, bulk section ve seed/chunk sınırları doğrulandı. Gerçek Minecraft GUI testi henüz yoktur.



Yeni varsayılan Landscape + Creative demo üzerinde tam fake-client testi de geçti: canonical 46 slot envanter, 81 terrain chunk, +54/-54 hareket aktarımı, sohbet ve keep-alive doğrulandı.



## Görünürlük / Tab aşaması



`python tools/benchmark_visibility.py --count 20 --steps 100`, Windows CPython 3.14.6. Mock discard writer'lar, gerçek socket veya client rendering yok; bütün oyuncular aynı ACK'li görüşte. Var olan bağlantı/handler'lar kurulduktan sonra visibility kurulumu için tracemalloc başlatıldı:



- 20 katılımcı, 380 görünür yönlü oyuncu çifti; yaklaşık 0.50 MB ek tutulan Python tahsisi.

- Bir oyuncunun aynı chunk içindeki 100 küçük hareketi: 19 izleyiciye 1900 paket, toplam 19000 wire byte. Ortalama yaklaşık 0.29 ms, p95 0.36 ms (ilk yerel koşu).

- Benchmark'ta kalıcı görev sayısı işlem öncesi/sonrası 1/1 (benchmark'ın kendi ana coroutine'i). Üretim sunucusunun mevcut keep-alive görevlerini veya gerçek TCP tamponlarını bu ölçüm temsil etmez.



Bunlar oyuncu kapasitesi, toplam süreç RAM'i veya gerçek network throughput değildir. Görünür haritalar oyuncu çifti sayısıyla büyür; framework tek bir instance/oyun kuralı maliyetiyle karıştırmaz.



`benchmark_memory.py --count 1000 --radius 8` yeni kaynakta: server+instance yaklaşık 575328 B, 1000 HANDSHAKE bağlantı 1412664 B, tracker'lar 120856 B. Değişiklikler PLAY/opt-in görünürlük durumundadır; bekleyen bağlantı ve tracker bütçesi büyütülmedi. Küçük server sayısı farkları allocator/koşu farkıdır, performans kazancı iddiası değildir.



77 test kapsamında önceki 52 test ve 25 görünürlük/lifecycle testi: wire field sırası, sıfır lpVec3 velocity, profile-before-spawn, chunk ACK, instance/spectator izolasyonu, iptal/redirect/teleport, göreli konum tabanı ve eşzamanlı giriş, görüş mesafesi değişimi, equipment/skin/ana el, crouch/sprint/flight görünümü, el animasyonu, disconnect/async uninstall/late refresh, yavaş izleyici izolasyonu, aynı UUID yeniden giriş koruması ve gereksiz chunk task'ı oluşmaması.



Varsayılan demo fake-client testi Tab ve 26.1 metadata ayrıştırması eklenerek geçti; 81 terrain chunk, +54/-54 hareket, sohbet, keep-alive ve yanlış sürüm reddi korunuyor. Gerçek Minecraft GUI testi henüz yoktur.



Aynı aracın asıl proje klasöründeki son koşusu: 499555 B ek visibility tahsisi, ortalama 0.540 ms / p95 0.752 ms; yine 1900 paket / 19000 byte ve 1/1 görev. İlk koşuyla süre farkı, mikro benchmark'ın ortam yüküne duyarlı olduğunu gösterir; tek en iyi sayı kapasite veya sabit gecikme garantisi olarak sunulmamalıdır. Son HANDSHAKE ölçümü: server+instance 575104 B; bağlantılar 1412664 B; tracker 120856 B.





## Blok etkileşimleri / sparse okuma aşaması



Windows / CPython 3.14.6, `python tools/benchmark_interactions.py --count 100`. Ölçüm oyun olayı callback'leri, socket ve ağ yayını içermez. Metadata yüklendikten sonra tracemalloc durdurulur; süreler tracing kapalıyken ölçülür. Sabit seed 42 Landscape üzerinde 6 blok erişimli bucket planı, ardından platform üzerinde kapı planı + atomik yazma + kırma tekrarı kullanılır.



| İş | Ortalama | p95 |

| --- | ---: | ---: |

| Bucket planı (100 tekrar) | 1.946 ms | 1.998 ms |

| Kapı planı | 0.236 ms | 0.257 ms |

| Kapı atomik commit | 0.148 ms | 0.153 ms |



Bu son yerel koşuda ilk soğuk bucket planı 2.155 ms; ara bir koşuda 1.262 ms idi. Optimizasyon öncesi aynı senaryo birkaç blok okumak için dört native chunk üretip kodluyor, yaklaşık 74 ms sürüyordu. Doğrudan generator sampler'ı chunk üretimini kaldırır; native blok okuması kodlamayı ilk gönderime erteler. İlk düzenleme için gereksiz ikinci kopya/encode kaldırıldı. Tek değerli section'ın ilk palette dizisi zaten sıfırdır; genişlik iki katına çıkınca en çok üç çift 256-byte lookup tablosu ve byte translate kullanılır. Blok başına unpack/put döngüsü yapılmaz.



Yalnızca isteğe bağlı interaction/property/collision metadata'sı için ek tutulan tracemalloc tahsisi bu koşuda **878184 B**. Bütün oyuncular paylaşır; blok başına allocation değildir. Bu değer toplam süreç RAM'i, oyuncu başına maliyet veya oyuncu kapasitesi değildir. Atomik yazma kopyası, generator üretimi, callback ve broadcast senkron maliyetleri farklı iş yükünde ayrıca ölçülmelidir. Süreler ortam yüküne duyarlıdır; tek en iyi sayı gecikme garantisi değildir.



Test kapsamı 115'e çıktı (önceki 77 + 33 interaction + 5 sampler/cache testi). Eski fluid-count başlığı, tüm compact/global palette genişlikleri ve snapshot sahipliği korunur. Yeni senaryolar: cross-chunk kapı/yatak bütçesi/hata atomikliği, iptal/override/eski plan, waterlogging, slab/stairs, destek, gerçek şekil çakışması, bucket source/ray/offhand ve modül kaldırılırken commit engeli. Sampler üretilen arazi, su, gövde/yaprak/çiçekler, negatif sınırlar ve farklı dimension yüksekliğiyle karşılaştırılır. 26.1 GUI istemcisi kontrolü hâlâ yapılmadı.



Asıl proje klasöründe son doğrulama: **115/115 test**, 52.943 saniye; ardından varsayılan demo üzerinde tam TCP fake-client geçti. HANDSHAKE ölçümü: server+instance 575104 B, 1000 bağlantı 1412664 B, tracker'lar 120856 B. Blok ölçümü: 1000 boş okuma 64 B, 1000 tek bloklu düzenleme ek 1371784 B, reset sonrası 248 B.

Asıl klasördeki son interaction koşusunda soğuk plan 2.22 ms; bucket ortalama 2.944 ms / p95 12.137 ms / maksimum 27.383 ms; kapı planı ortalama 0.277 ms / p95 0.262 ms; atomik commit ortalama 0.142 ms / p95 0.148 ms. Bucket uç değerleri, ortam yükünün bu mikro ölçümleri etkilediğini gösterir; önceki daha düşük koşular sabit gecikme garantisi olarak alınmamalıdır. Metadata tahsisi yine 878184 B. Bunlar tracemalloc/sentetik yerel iş ölçümleridir, RSS veya kapasite değildir.


## Container aşaması

`python tools/benchmark_containers.py --count 1000 --viewers 20 --steps 100`, Windows / CPython 3.14.6. Mock discard writer'lar; gerçek socket, client rendering, importlar ve var olan player inventory maliyeti hariçtir. Container modülü block_access=False ile salt generic UI kullanır; blok/collision metadata'sı yüklenmez. Tracing sadece tahsis bölümünde açıktır, click sürelerinde kapalıdır.

İlk yerel koşu: modül kurulumu ve küçük paylaşılan menü metadata'sı 4735 B; 1000 boş 27-slot container ek 625656 B; 20 açık pencere ek 17694 B tutulan Python tahsisi. Bunlar RSS, oyuncu başına maliyet veya kapasite değildir. Blok erişimi açıkken collision metadata'sı daha önce yüklenmediyse ayrıca bir kez yüklenir; önceki interaction ölçümündeki ortak veri bütün katılımcılar arasında paylaşılır.

20 izleyicili depoda 100 pickup/place click: ortalama 0.913 ms, p95 1.327 ms; 2000 içerik paketi, toplam 181150 wire byte. Ölçüm callback veya client render süresi içermez; iş yükü ve sistem yüküne duyarlıdır. Boşta ve işlem sonunda görev sayısı 1/1 (benchmark'ın ana coroutine'i). Tüm pencereler kapanınca session ve dinamik watcher sayısı 0; child kaldırılınca provider async cleanup kaydı 0. Container modülü timer/global tick veya background task başlatmaz.

Test kapsamı 145'e çıkarıldı: önceki 115 + 30 container codec/model/TCP testi. Özellikle varint window ID, anonymous NBT başlık, canonical player/offhand mapping, 1–6 satırlı layout, paylaşılan pickup/shift/drag, stale state/old-window close, async callback sonrası eski plan, aynı stack'i alan iki oyuncu, yavaş izleyici, instance ayrımı, dolu depo koruması, cursor dönüşü ve cleanup/subscription ömrü doğrulanır. Gerçek Minecraft GUI testi hâlâ yapılmadı.


Asıl proje klasöründe son kaynak üzerinde **145/145 test** 38.257 saniyede geçti. Yeni varsayılan demo tam TCP fake-client testi de geçti (81 ilk chunk, +54/−54 hareket, envanter/Tab, sohbet, keep-alive, sürüm reddi). Son düzeltme reddedilen drop işleminin eski drag seçimini temizler; son tam test koşusu bunu da içerir. Python 3.10 sözdizimi ayrıca kontrol edildi; çalıştırmalar yerel CPython 3.14.6 üzerindedir.

Asıl klasörde container ölçümü: kurulum 4735 B, 1000 boş depo 625656 B, 20 pencere 17694 B ek tutulan Python tahsisi. 100 click için ortalama 0.826 ms / p95 1.135 ms; 2000 paket / 181150 byte. Task 1/1; kapanış sonrası watcher/session ve child kaldırıldıktan sonra provider cleanup sayısı 0. Son HANDSHAKE benchmark: server+instance 575104 B, 1000 bağlantı 1412605 B, tracker'lar 120856 B. Tahsisler toplam RAM/kapasite değildir; gerçek TCP buffer/GUI ve import maliyetleri kapsam dışıdır.


## Eşya entity / drop / pickup aşaması

Asıl proje klasöründe son kaynak: **183/183 unittest/TCP testi**, 50.744 saniye. Önceki 145 + 38 yeni item codec/model/TCP senaryosu. 26.1 lpVec3 bağımsız upstream fixture'ları, metadata Slot/Boolean alanları; rezervasyon/epoch/bütçe; gerçek AABB slab/duvar/zemin; merge/pickup/expiry; cancelled/slow writer; iki oyuncu/stale callback; cursor/bucket/container taşması ve atomik dolu container kırılması doğrulandı. Gerçek timer/worker'ın ilerlemesi, durağan durumda periyodik tick olmaması, son entity sonrası görev/timer'ın durması ve callback hatasında sonsuz restart olmaması da kapsanır.

Varsayılan yeni demo üzerinde tam baseline TCP fake-client geçti: status/ping, offline login, 28 registry, player envanteri/Tab, 81 terrain chunk, hareketle +54/−54, sohbet, keep-alive ve yanlış sürüm reddi. CLI fake-client eşya manipüle etmez; item ağ senaryoları ayrı unittest TCP istemcileriyle yürütüldü. Minecraft GUI istemcisi henüz denenmedi. Yerel CPython 3.14.6; Python 3.10 sözdizimi kontrolü geçti, gerçek 3.10 runtime denenmedi. Codec sayısı 84/257; vanilla davranış yüzdesi değildir.

`python tools/benchmark_items.py --count 1000 --viewers 20 --steps 100 [--moving]` ve hareketli `--count 100` karşılaştırması. PlatformGenerator, mock discard writer, aynı konum/görüşte 20 viewer, full stack'ler (birleşerek nüfus azalmaz), manual clock/tick ve 0,25 saniyelik writer timeout. Importlar, önceden kurulmuş Server/player inventory, gerçek socket buffer ve render hariç. Kurulum satırı tembel ortak item/physics verisini içerir; timing sırasında tracing kapalıdır. Görünür eşya sayısı varsayılan en fazla 256/viewer.

| Yerel iş yükü | Setup/ortak veri | Item deposu | Viewer durumu | Ortalama / p95 / max tur | Son hareketli item |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1000 durağan / 20 viewer | 8261 B | 718542 B | 715091 B | 1.763 / 4.642 / 4.866 ms | 0 |
| 100 hareketli / 20 viewer | 945696 B | 76950 B | 309038 B | 5.521 / 20.711 / 42.089 ms | 0 |
| 1000 hareketli / 20 viewer | 945696 B | 751049 B | 715215 B | 6.814 / 21.58 / 26.875 ms | 1000 |

Durağan manual çağrılarda 0 ek paket / 0 wire byte; bu senaryo gerçek worker'ın boşta CPU ölçümü değildir. Ayrı test durağan worker'ın deadline/olay beklediğini doğrular. 1000 hareketli senaryoda 5120 görünür ilişki, 19340 paket / 200420 byte; 100 çağrı sonunda 1000 item hâlâ hareketlidir. İş bütçesi nedeniyle bu dense senaryoyu gerçek zamanlı 1000-item simülasyonu veya kapasite olarak sunmuyoruz. Süreler callback/ağ/render garantisi değildir; sistem yükünden etkilenir.

Bütün iş yüklerinde görev sayısı benchmark ana coroutine'i dahil 1/1; manual mode ek worker oluşturmaz. Kapanış sonrası item/cell/viewer/watcher ve provider child cleanup kayıtları 0. Ayrı otomatik deadline senaryosunda worker başlar ve son item silinince durur. Fizik açık gerçek motion senaryosu ayrıca testte çalışır. Boş depoda worker/timer yoktur; modül çekirdeğe zorunlu tick eklemez.

İstenen `python tools/benchmark_memory.py --count 1000 --radius 8`: server + bir instance 575104 B; 1000 bekleyen HANDSHAKE bağlantısı 1412664 B; tracker'lar 120856 B. **Bütün byte sayıları tracemalloc tutulan Python tahsisidir; toplam süreç RAM'i, oyuncu başına maliyet veya gerçek oyuncu kapasitesi değildir.** Tam JSON `outputs/item-olcumleri.json` raporundadır. Önceki fluid-count ve compact blok deposu doğrulamaları bu tam test koşusuna dahildir.


## Sağlık / respawn / combat aşaması

Asıl kaynakta **216/216 unittest/TCP testi**, 76.275 saniye; önceki 183 + 33 yeni senaryo. Yeni 12 codec ile kayıt 96/257; vanilla davranış yüzdesi değildir. 14 bağımsız hedef-schema wire fixture'ı; registry sıralı damage, immunity/differential, heal/food/XP/max-health, corpse/ölüm ekranı, ACK sınırında tam respawn, aynı konumda yeni beden, item/UI yeniden gönderimi, callback sırasında ölüm/move/equipment değişimi, iptal edilmiş ölüm publish'i, slow client ve tek operation task sınırı kapsanır. Önceki fluid-count/compact storage/terrain testleri bu tam koşuya dahildir.

Yeni varsayılan demoda tam baseline TCP fake-client geçti: status/ping, offline login, configuration/28 registry, inventory/Tab/health metadata, 81 ilk chunk, +54/−54 hareket, chat, keep-alive ve yanlış sürüm reddi. CLI fake-client PvP/respawn yapmaz; bu davranışlar ayrı TCP unittest istemcileriyle sınandı. Gerçek Minecraft GUI kontrolü henüz yapılmadı. Yerel CPython 3.14.6; 3.10 syntax kontrolü geçti, gerçek 3.10 runtime ayrıca denenmedi.

`python tools/benchmark_vitals.py --count 1000 --steps 100`: önceden oluşturulmuş mock Server/Connection/player nesneleri ve importlar hariç; visibility pair matrix, socket ve render yok. Timing'de tracing kapalı, knockback=0 ve uygulama clock'ı her attack/heal çifti için 0,6 saniye ilerler. Bütün sağlık oturumları önceden kurulur; sonra 100 kaynak oyuncu ilk kez melee durumuna girer. Bu değerler end-to-end oyun gecikmesi/kapasite değildir.

| Ölçüm | Sonuç |
| --- | ---: |
| Sağlık modülü / küçük ortak veri | 11079 B |
| 1000 ilk HUD akışı sonunda, sonraki loop turundan önce ek tahsis | 2414960 B |
| Sonraki loop turu ve GC sonrası 1000 sağlık oturumu / ilk IO ek tahsisi | 255385 B |
| Loop turunda bırakılan geçici fark | 2159575 B |
| İlk combat / paylaşılan item-property-collision veri kurulumu | 1016985 B |
| Attack + heal çifti ortalama / p95 / maksimum | 0.369 / 0.432 / 0.686 ms |
| 100 çift için paket / wire byte | 400 / 3600 B |
| Görev sayısı önce / sonra (ana coroutine dahil) | 1 / 1 |
| Bekleyen respawn / idle health değişimi | 0 / False |

CPython 3.14'te hemen biten await yolları iptal edilmiş timeout kayıtlarını bir sonraki loop turuna kadar tutabilir. İlk akış sonu değeri bu kayıtları içerir; kalıcı health state diye sunulmaz. Sonraki tur/GC farkı ayrıca ölçülür; bu yöntem ayrımı büyük bir runtime RAM optimizasyonu iddiası değildir. Boş vuruş zamanının immutable sentinel'i ayrıca paylaşılır. Health state satırı ilk IO'nun kalan Python tahsislerini de içerir; slot nesnesinin saf boyutu değildir. Combat satırı ilk yüklenen ortak block/property/collision ve 33132 B item tablosunu içerir; oyuncu başına tekrarlanmaz. Sonraki 100 fighter nesnesi sağlık snapshot'ının kapsamında değildir.

Health/combat boşta task/timer/tick başlatmaz. 50 ms beklemede health revision değişmedi; bu bir idle CPU yüzde ölçümü değildir. Yalnızca respawn sırasında en fazla bir geçici iş/oyuncu; yaşam/efekt ağ yayını sırasında en fazla 16 geçici viewer yazarı vardır. Benchmark kapanışında health/fighter/respawn/action-guard/dependent cleanup sayıları 0. Generic callback, fizik, gerçek socket, görünür oyuncu çiftleri ve render bu küçük iş yükünde yoktur.

İstenen `benchmark_memory.py --count 1000 --radius 8`: server+instance 575104 B; 1000 bekleyen HANDSHAKE bağlantısı 1412664 B; tracker'lar 120856 B. **Byte sayıları tracemalloc Python tahsisidir; toplam süreç RAM'i, oyuncu başına maliyet veya gerçek oyuncu kapasitesi değildir.** Tam sonuçlar `outputs/vital-olcumleri.json` raporundadır.


## Ortak envanter ve survival aşaması — 2 Kasım 2026

Asıl proje klasöründe **257/257 unittest/TCP testi**, 75.429 saniye; önceki 216 + 41 yeni data/model/TCP senaryosu. Varsayılan demo tam TCP fake-client (keep-alive dahil), `--gamemode 0` demo hızlı TCP kontrolü geçti: status/ping, offline login, configuration/28 registry, 81 terrain chunk, hareket +54/−54, inventory/Tab/health, sohbet ve yanlış sürüm reddi. CLI mining yapmaz; mining/loot/mode ayrımı ayrı TCP unittest senaryolarındadır. Gerçek Minecraft GUI kontrolü yapılmadı. 99 Python dosyasında 3.10 syntax kontrolü geçti; runtime CPython 3.14.6, gerçek 3.10 runtime denenmedi. Codec kaydı 97/257; vanilla tamamlanma yüzdesi değildir.

`python tools/benchmark_survival.py --count 1000`: 1000 önceden oluşturulmuş mock Server/Connection/player oturumu; birbirinden ayrık ACK görünüşleri, ağ socket'i/render/izleyici yayını/drop/fizik/chunk üretimi yok. Importlar ve var olan oturum nesneleri tracing dışında; ilk inventory yayını ve sonraki loop/GC snapshot'ı ayrıdır. İptal süresi tracing kapalı ölçülür.

| Ek Python tahsisi / yerel sonuç | Değer |
| --- | ---: |
| Inventory kurulumu ve ortak basit metadata | 116311 B |
| 1000 inventory, ilk akış bitişi | 1005076 B |
| Sonraki loop/GC sonrası 1000 inventory ve kalan IO | 578497 B |
| İlk akıştaki geçici fark | 426579 B |
| Items/Survival kurulumu + ilk ortak property/collision/mining/loot verileri | 963650 B |
| 1000 aktif miner + heap kayıtları | 461667 B |
| Aktif miner / heap | 1000 / 1000 |
| Görev: boşta / kazıda / tümü iptal sonrası (ana coroutine dahil) | 1 / 2 / 1 |
| 1000 kazı iptali | 553.583 ms |

Son kazı sonrası miner/heap/completion job/worker sıfır; provider kapanışında inventory sıfır ve bağımlı survival kapalı. 50 ms'lik ilk deadline öncesi beklemede stage değişmedi; bu idle CPU yüzde ölçümü değildir. Otomatik worker testi yalnızca deadline uyku/temizliğini gösterir; bu testte ilerleyen süre manuel clock ile sürülür. Yayın instance oyuncularını tarar; çok izleyicili gerçek ağ kapasitesi bu sayılardan çıkarılamaz. İlk inventory akışı CPython 3.14'ün geçici timeout kayıtlarını içerir; sonraki snapshot farkı bir runtime RAM optimizasyonu iddiası değildir. Ortak metadata oyuncu başına tekrarlanmaz. Item ad tablosu bu ölçümde hiç yüklenmedi; çağrılırsa paylaşılan 39487 B bytes eklenir.

Loot: 1085 kaynak tablo, 32372 B program + 9344 B index. Mining block/tool verileri 7008/9796 B; item metadata 10542 B. Bunlar dosya/veri payload boyutlarıdır; Python nesne başlıkları ve ortak parser/context maliyetiyle karıştırılmamalıdır. Kaynak/version/hash bilgisi `mcserver/data/survival.json` içindedir.

İstenen temel `python tools/benchmark_memory.py --count 1000 --radius 8`: server+instance 575104 B, 1000 bekleyen HANDSHAKE bağlantısı 1412664 B, tracker'lar 120856 B. **Byte değerleri tracemalloc Python tahsisidir; toplam işlem RAM'i, gerçek oyuncu başına maliyet veya oyuncu kapasitesi değildir.** Tam sonuçlar teslimdeki `survival-olcumleri.json` dosyasındadır.


## Crafting ve ortak ekran aşaması — 2 Kasım 2026

Asıl klasörde **288/288 unittest/TCP testi**, 69.344 saniye; önceki 257 + 31 yeni senaryo. Bütün 1030 normal tarif için malzeme grid'i; bağımsız 26.1 byte fixture'ları ve book ayrıştırıcısı; 2×2/3×3 kaynak/cursor/shift/drag/readonly output, book autofill, remainder/drop/pending dönüş, eski window/state, iki player izolasyonu, reentrant kaldırma, açık/bekleyen ekran sınırı ve başarısız yazı temizliği doğrulandı. Önceki fluid-count, compact depo, generator/cache, item, health ve respawn testleri tam koşuya dahildir.

Varsayılan demo tam baseline TCP fake-client (keep-alive dahil), `--gamemode 0` demo hızlı baseline TCP kontrolü geçti: 28 registry, 81 ilk chunk, hareket +54/−54, inventory/Tab/health, sohbet ve yanlış sürüm reddi. CLI crafting yapmaz; crafting ayrı TCP unittest istemcileriyle çalıştırıldı. Gerçek Minecraft GUI görsel kontrolü yok. Runtime CPython 3.14.6, 107 dosyada Python 3.10 syntax kontrolü; gerçek 3.10 runtime ayrıca denenmedi. Codec kaydı 104/257, vanilla davranış yüzdesi değildir.

`python tools/benchmark_crafting.py --count 1000 --steps 100`: önceden oluşturulmuş mock Server/Connection/Player ve inventory nesneleri/importlar tracing dışında. Gerçek socket, compression, player görünürlük matrisi, terrain, render ve item servisi yok. İlk book IO ve sonraki loop/GC ayrı ölçülür; süre ölçümünde tracing kapalıdır. Transport/writer sayaçlarının değişmesi de snapshot'a dahildir; yalnızca saf crafting state boyutu değildir.

| Ek Python tahsisi / yerel ölçüm | Değer |
| --- | ---: |
| Crafting kurulumu + ilk ortak recipe/book/index verisi | 172146 B |
| 1000 book başlangıç akışı, hemen sonrası | 85708 B |
| Sonraki loop/GC, kalan IO/sayaç tahsisleri | 65292 B |
| Geçici IO farkı | 20416 B |
| 1000 açık workbench + provider screen state | 466022 B |
| Görev boşta / ekranlar açık / kapanış sonrası (ana coroutine dahil) | 1 / 1 / 1 |
| 50 ms idle aralığında yeni paket | 0 |
| Grant + autofill + 64 shift craft, ortalama / p95 / maksimum | 1.208 / 1.323 / 1.378 ms |

Her zamanlanan işlem 64 odunu 256 tahtaya dönüştürür; toplam 100 işlem. API/network-wrapper maliyetleri dahildir, gerçek TCP decode/ağ/gecikme/render yükü hariçtir. Açık 1000 ekran için 3 ortak world aboneliği, 0 canlı UI kilidi ve 0 book-preference kaydı ölçüldü. Boşta world aboneliği yok; CPU yüzde ölçülmedi. Recipe ad bankası snapshot anında açılmadı. Kapanışta session/lock/writer/book-writer/watcher/pending dönüş/aktif screen owner 0. 1000 geçmiş window counter kaydı eski ID'nin tekrar kullanılmasını önlemek için provider'da kalır; disconnect sonrası onlar da 0 olur.

Book veri dosyası 59922 B, recipe record'ları 25750 B, ingredient/candidate/patch/display dosyaları 6124/8338/6262/39116 B'dir; bunlar payload/dosya boyutlarıdır. Ad bankası ayrıca tembel 22666 B'dir. 1030 kalıcı Python recipe ağacı yerine ortak bytes/index tutulur. İlk IO farkı runtime RAM optimizasyonu iddiası değildir. Sıkıştırılmamış sentetik wire ölçümü 60014500 B/21400 paket; gerçek kapasite/bant genişliği sonucu olarak sunulmaz.

İstenen temel `python tools/benchmark_memory.py --count 1000 --radius 8`: server+instance 575104 B, 1000 HANDSHAKE bağlantısı 1412664 B, tracker'lar 120856 B. **Byte değerleri tracemalloc Python tahsisidir; toplam işlem RAM'i, gerçek oyuncu başına maliyet veya oyuncu kapasitesi değildir.** Tam sonuçlar teslimdeki `crafting-olcumleri.json` içindedir.


## Entity ve su akışı aşaması — 3 Kasım 2026

Asıl kaynakta **330/330 unittest/TCP testi**, 74.245 saniye (önceki 288 + 42 yeni).
Yaşayan entity tip/boyut/metadata, ACK/instance/sınırlı viewer, spawn iptali ve
yeniden kurma, saldırı/hasar/callback guard/ölüm/kaldırma, demo komutu, ölüm
deadline'ı ve reentrant kaldırma doğrulandı. Su tarafında 7 seviye, falling,
en yakın düşüş, kaynak çekilmesi/dönüşümü, yüz engeli, waterlogged taşıyıcı,
bağımsız bölüm fluid-count başlığı, stale/iptal, kuyruk rezervasyonu, chunk/eşya
bütçesi, loot, instance ayrımı ve worker temizliği kapsanır.

Varsayılan demo tam fake-client (keep-alive dahil), `--gamemode 0` ve
`--no-entities --no-fluids` hızlı baseline fake-client kontrolleri geçti.
Yerel geçici test sunucuları kapatıldı. Bu CLI hareket/registry/chunk/chat gibi
temel akışı sınar; yeni entity/su işlemleri ayrıca TCP unittest'lerde sınandı.
2 Kasım'daki vanilla GUI kontrolü login/terrain/HUD içindi; yeni entity/su
görsel etkileşimi henüz GUI'de denenmedi. CPython 3.14.6;
115 Python dosyasında 3.10 syntax kontrolü;
gerçek 3.10 runtime yok. Codec kaydı 104/257, vanilla tamamlanma oranı değildir.

`python tools/benchmark_entities_water.py --count 1000 --steps 100`: var olan
Server/Instance, importlar ve ortak block/item metadata tracing dışında. İlk
living tip registry açılışı ayrıca ölçüldü. 1000 durağan entity, 0 viewer;
socket/compression/render/item drop yok. Water allocation ölçümü sahte saat ve
elle sınırlı adımla yapılır; step adedi gerçek zamanlı süre değildir. Süre
ölçümünde tracing kapalıdır ve scheduler/network hariçtir.

| Yerel ölçüm | Değer |
| --- | ---: |
| Entity + su modülü kurulumu | 17009 B |
| İlk ortak 91 living tip registry'si | 18250 B |
| 1000 durağan entity + 16 chunk hücre index'i | 489379 B |
| Boşta task sayısı, ana coroutine dahil | [1, 1] |
| 113 kararlı su hücresi / düzenlenmiş chunk | 113 / 4 |
| Su + blok deposu + ortak şekil cache'i, ek tutulan tahsis | 48842 B |
| Su planları dahil geçici tepe tahsisi | 101529 B |
| Kaynak çekilmesi sonrası fluid hücresi / heap / bilet | 0 / 0 / 0 |
| Çekilme sonrası kalan blok/cache/ölçüm tahsisi | 40582 B |
| WaterRules plan + atomic commit, ortalama / p95 / max | 1.826 / 1.941 / 2.350 ms |

100 ölçüm farklı, birbirinden ayrı kaynak noktalarındadır. 50 ms boşta aralıkta
planlama görevi yoktu; CPU yüzdesi ölçülmedi. Kapanışta entity/cell/viewer,
fluid pending/bilet ve her iki worker 0. Tutulan kararlı su blokları için ayrı
fizik nesnesi yoktur; bellek değeri gerçek blok deposu/cache tahsisini içerir.
Trace açıkken queue örneklemelerinde spread/retract en çok
52/68
pending giriş görüldü; bu örneklenen değerler genel üst sınır veya kapasite
kanıtı değildir. Varsayılan sert kuyruk sınırı 8192 farklı konumdur.

İstenen `python tools/benchmark_memory.py --count 1000 --radius 8`:
server+instance 575104 B; 1000 HANDSHAKE
bağlantısı 1412664 B; tracker'lar
120856 B. **Bütün byte değerleri tracemalloc Python
tahsisidir; toplam süreç RAM'i, gerçek oyuncu başına maliyet veya oyuncu
kapasitesi değildir.** Detaylar `entities-water-olcumleri.json` içindedir.


## Yeme/içme ve metabolizma aşaması

Asıl proje klasöründe **418/418 unittest/TCP testi**, 84.230 saniye;
önceki 330 test + 88 yeni senaryo. 5 yeni wire codec ile kayıt **109/257**;
bu vanilla tamamlanma yüzdesi değildir. Native inventory/offhand düzeltmesi,
32/16/40-tick tüketim, release/slot/menu iptali, creative/survival farkı,
remainder rezervasyonu, etki/food/drop commit atomikliği, iptal edilmiş ağ
yayını ve tekrar gönderim, native etki katmanları/expiry, shield/resistance,
churn sırasında effect repair, hunger katmanları, regen/starvation/peaceful,
melee/mining maliyeti ve callback sırasında kaynak değişimi kapsanır.

Yeni 4 TCP testi gerçek socket üzerinden otomatik kelp süresini, offhand
release/finish/native slot 40 düzeltmesini, late-viewer use/effect/absorption
snapshot'ını ve golden apple/milk paketlerini denetler. Bağımsız schema
fixture'ları ve önceki fluid-count/compact-block testleri tam koşuya dahildir.
Default demo keep-alive dahil, survival ve food/effects/metabolism opt-out ile
no-vitals demoları hızlı fake-client kontrolünden geçti. CLI fake-client temel
login/configuration/chunk/movement akışıdır; tüketim ayrı TCP testlerindedir.
Geçici test listener'ları kapatıldı. Yeni oynanışın GUI kontrolü yapılmadı.

`python tools/benchmark_food.py --count 1000 --steps 100`, CPython 3.14.6.
Var olan Server/Connection/player, inventory/health durumları, importlar,
ortak game-data ve ilk IO hariç; mock writer, sıfır socket/viewer/render.
Yeni food/effect/metabolizma setup verileri dahildir. Memory aktif kullanımda
otomatik worker'ı içerir; deterministik finish bölümü manuel deadline adımlarıdır.
Timing tracing kapalı, bir meal completion + callback/ağ-yazma coroutine
maliyetidir; gerçek kullanım süresi beklemesi ve begin bu timing'e dahil değildir.

| Ölçüm | Sonuç |
| --- | ---: |
| Üç yeni servis + soğuk food/effect/metabolizma verisi | 105832 B |
| 1000 metabolizma kaydı, var olan health/envanter hariç | 361808 B |
| 1000 aktif tüketimin kayıt ve ilk yayın sonrası ek tahsisi | 604027 B |
| Tüketim sonunda ilk kayıtlara göre kalan ek tahsis | 88494 B |
| Boşta task önce/sonra, ana coroutine dahil | [1, 1] |
| Boşta food/effect/metabolizma worker'ı | [False, False, False] |
| Aktif tüketimde gözlenen task, ana coroutine dahil | 2 |
| 100 finish ortalama / p95 / maksimum | 0.137 / 0.147 / 0.198 ms |

Boş use/pending/key sözlüklerinin her biri aynı 1000-use iş yükünde
36952 B'dan 64 B'a indi; üç boş tablo toplam **110664 B** shallow tahsis
bıraktı. Bu değer bir Python dictionary ölçümüdür; toplam süreç RAM kazancı
değildir. Önceki ve sonraki ham ölçüm teslim raporunda saklanır. Finish sonrası
kalan tahsis yeni canonical item sayımları, health değerleri ve IO/diğer küçük
tabloları da içerir; saf scheduler maliyeti değildir. Başlangıçta tek immutable
apple stack'in paylaşılması da bu küçük iş yükünün bir özelliğidir.

Kapanışta use/dirty/effect/metabolizma kayıtları, kuyruk anahtarları ve worker'lar
0; bütün öğünler yalnızca bir eşya harcadı. Idle health revision değişmedi;
bu bir CPU yüzde ölçümü değildir. 43 compact consumable row 774 B ve ortak
program 182 B'dır; JSON metadata/setup bunun dışında ve yukarıdaki setup'a dahildir.

İstenen `benchmark_memory.py --count 1000 --radius 8`: server+instance
575104 B; 1000 bekleyen HANDSHAKE bağlantısı
1412664 B; tracker'lar 120856 B.
**Bütün byte değerleri tracemalloc Python tahsisidir; toplam işlem RAM'i veya
gerçek oyuncu kapasitesi değildir.** Python 3.10 syntax kontrolü
133 dosyada geçti; runtime 3.14.6, gerçek 3.10 runtime
denenmedi. Tam ölçümler `outputs/food-olcumleri.json` teslim raporundadır.

## Pişirme aşaması ölçümleri

Asıl proje klasöründe **490/490 unittest/TCP testi**, 48.117s;
önceki 418 + 72 yeni senaryo. Yeni tek codec `craft_progress_bar` ile kayıt
**110/257**; bu vanilla davranışının tamamlanma yüzdesi değildir. Bağımsız
schema/recipe/fuel beklentileri, 107 tarif/280 yakıt, native süre/energy sınırları,
lava/wet sponge, slot/state filtreleri, iki izleyici yarışı, callback sonrası
kaynak değişimi, cancel/exception/capacity, reentrant kaldırma, gerçek otomatik
worker kapanışı, empty-block cache ve kesilen content/lit yayın onarımı kapsanır.

Dört yeni gerçek TCP senaryosu birleşik 1137 display kitabını, paylaşılan çıktı
alma yarışını, property paketlerini, autofill/ghost'u, native blok kullanımı ve
lit güncellemesini, kaldırmada kalan kitabı ve processing-only ekranı denetler.
Default demo keep-alive dahil; survival, no-processing, no-crafting ve
no-inventory demoları hızlı fake-client kontrolünden geçti. CLI fake-client
temel configuration/login/chunk/movement akışını doğrular, fırın davranışı ayrı
TCP testlerindedir. Test listener'ları kapatıldı. Yeni GUI kontrolü yapılmadı.

`python tools/benchmark_processing.py --count 1000 --steps 100`, CPython
3.14.6. Tracing öncesinde Server/inventory provider ve ortak game-data
hazırdır. Yeni processing servisinin soğuk compact verileri dahildir. Dünya,
chunk, oyuncu, izleyici, socket, sıkıştırma veya render maliyeti yoktur. Aktif
ölçümde gerçek otomatik worker gözlenir; toplu settle manuel clock/deadline
adımlarıyla yapılır. Timing tracing kapalı, tek sanal fırında sayısal enerji
sıfırlaması timing dışında; ignition+tek completion+bildirim yoludur. Malzeme
yerleştirme ve gerçek 10s bekleme timing'e dahil değildir.

| Ölçüm | Sonuç |
| --- | ---: |
| Servis + soğuk processing tabloları | 36600 B |
| 1000 boş üç-slot kayıt + kapasite lease'leri | 758544 B |
| 1000 aktif kaydın boş kayıtlara göre ek tahsisi | 279407 B |
| Çıktı/recipe kredisi ile settle sonrası ek tahsis | 364555 B |
| Boşta task önce/sonra, main dahil | [1, 1] |
| Aktif gözlenen task, main dahil | 2 |
| Settle sonrası pending / worker | 0 / False |
| Yerel ignition+completion ortalama / p95 / maksimum | 0.022 / 0.029 / 0.063 ms |

1000 fırının tamamı tek çıktı ve tek recipe kredisi üretir, yakıt enerjisi sona
erer. Kapasite lease'leri fırınlar yaşadığı için kalır; kaldırma sonrası
pending/keys/sessions sıfır ve worker yoktur. Boşta worker/tick çalışmaz.
Bu sayılar **tracemalloc Python tahsisidir; toplam işlem RAM'i veya gerçek
oyuncu/fırın kapasitesi sonucu değildir**.

İstenen çekirdek ölçüm `python tools/benchmark_memory.py --count 1000 --radius 8`:
Server+instance 575104 B; 1000 handshake connection
toplam 1412664 B; 1000 tracker
120856 B. Gerçek socket ve oyun yükü kapsam dışıdır.
149 Python dosyası 3.10 AST sözdizimiyle kontrol
edildi; gerçek 3.10 runtime kurulumu test edilmedi. Runtime stdlib/asyncio'dur.

Native XP orb/çıktı ödülü, autofill overflow drop'u, tüm components ve diğer
processing aileleri eksiktir. Testlerin yeşil olması bu kapsamların tamamlandığı
anlamına gelmez. Broad protocol/gameplay ve hızlı zengin dünya hedefi aktiftir.

## XP küresi ve fırın ödülü ölçümleri

Asıl proje klasöründe **531/531 unittest/TCP testi**, 50.637s;
önceki490 +41 yeni senaryo. Yeni codec eklenmedi, kayıt **110/257** kalır;
bu vanilla tamamlanma yüzdesi değildir. 22 standalone Java float32 beklentisi
normal/seviye sınırları/büyük grant ve Java int toplam taşmasını denetler.
Bu bir çalışan Minecraft oracle'ı değildir; exact26.1 static bytecode'dan alınan
sayısal işlem sırasının bağımsız Java karşılaştırmasıdır. Testler runtime Java
çalıştırmaz; fixture'lar önceden hazırlanmıştır.

Reserve/abort/merge kapasitesi, 40 ID grubu, count ve iki-tick pickup, iki oyuncu,
stale/cancelled hook, büyük grant sırasında state değişimi, expiry ve gerçek
worker kapanışı; HUD writer sıralaması/cancel repair/reentrant kaldırma; fırın
partial/shift/throw/break, kredi/çıktı/drop atomikliği, kapasite ve per-recipe
parçalama kapsanır. Regresyonlar: silinmiş orb'da merge, maintenance adaleti ve
duran oyuncuya yaklaşan orb toplaması da test edilir. Ortaklaştırılan taşıma ve
shape clip için önceki eşya/fırın testlerinin tamamı tam koşuya dahildir.

Üç yeni gerçek TCP senaryosu type49 generic spawn + value-key8/VarInt metadata,
collect1-before-remove, native XP HUD alanları, iki instance izolasyonu,
uninstall temizliği ve fırın award→orb→pickup→XP sırasını denetler. Default demo
keep-alive dahil; survival, no-experience, no-vitals ve no-inventory hızlı
fake-client kontrolleri geçti. CLI fake-client temel login/configuration/chunk/
movement akışıdır; yeni XP davranışı ayrı TCP testlerindedir. Listener'lar
kapatıldı; yeni native GUI etkileşimi doğrulanmadı.

`python tools/benchmark_experience.py --count 1000 --steps 100`. CPython3.14.6.
Tracing öncesinde Server/Vitals ve importlar hazırdır; yeni XP servisinin soğuk
metadata/RNG/kapasite altyapısı dahildir. **Bu senaryoda fizik kapalıdır**;
socket, chunk üretimi, oyuncu/izleyici veya render yoktur. Aktif ölçüm gerçek
otomatik worker'ı gözler; expiry deterministik clock ile worker durdurulduktan
sonra manuel adımlanır. Timing tracing kapalı, tek7-XP share pickup + canonical
balance/collect/remove/HUD ve mock writer'dır; spawn, fizik, socket ve gerçek
bekleme timing dışındadır.

| Ölçüm | Sonuç |
| --- | ---: |
| Servis + soğuk XP metadata | 9679 B |
| 1000 statik orb kaydı ve indeksinin ek tahsisi | 793620 B |
| Expiry sonrası kurulu servise göre kalan ek tahsis | 10139 B |
| Boşta task önce/sonra, main dahil | [1, 1] |
| Aktif gözlenen task, main dahil | 2 |
| Yerel pickup ortalama / p95 / maksimum | 0.114 / 0.133 / 0.181 ms |

Expiry/kaldırma sonrası orb/cell/prepared/reserved/pending-XP sıfır, worker yok.
Boş dict backing tabloları64B, set'ler216B ölçüldü. Kalan ek tahsis bütün
Python/asyncio/RNG/ölçüm yollarını içerir; tek başına leak veya oyun kapasitesi
diye yorumlanamaz. **Tracemalloc toplam işlem RAM'i veya oyuncu kapasitesi değildir.**

İstenen `python tools/benchmark_memory.py --count 1000 --radius 8` sonucu:
Server+instance 575104 B; handshake connection'lar
toplam 1412664 B; tracker'lar
120856 B. Socket/oyun yükü/importlar kapsam dışıdır.
160 Python dosyası3.10 AST ile denetlendi;
gerçek3.10 runtime testi yapılmadı. Mending, ölüm/mob/ore XP ve bütün özel
surface/fluid/pose/chunk kuralları tamamlanmış değildir. Geniş protokol/oynanış
ve hızlı zengin dünya hedefi sürer; fluid-count header korunur.

## On biyomlu arazi ve compact section ölçümleri

Asıl proje klasöründe **555/555 unittest/TCP testi**, 53.200s.
Önceki531 +24 yeni test:9 biyom,8 dünya/sampler,5 bağımsız section writer ve
2 gerçek TCP senaryosu. Var olan ağaç sınırı testi artık meşe/huş/ladin için
pozitif/negatif sınırları ayrı doğrular. Mevcut bütün gameplay/XP testleri bu
tam koşuya dahildir. Codec kaydı **110/257**; vanilla davranış yüzdesi değildir.

Native26.1 Strategy$2 ve PalettedContainer$Data dahil14 sınıf ordinary JDK
javap ile statik incelendi; Minecraft çalıştırılmadı. Gönderilen65 biyom için
direkt palet7 bit, yerel palet1..3 bit; fixed-long dizisine eski uzunluk alanı
eklenmez. Bağımsız writer4..8/15 bit blok paletini, native/global/alias/dead slot
yollarını ve iki section short'unu byte düzeyinde karşılaştırır. TCP testleri
gerçek zlib framing/ACK içinde biyom hücrelerini, fluid-count'u, blok düzenlemesi
sonrasında cache invalidation'ı ve ikinci izleyicinin yeni verisini ayrıştırır.

Windows/CPython3.14.6, seed42, aynı64 koordinat; üç ayrı önce/sonra süreç çifti.
Eski531-test kaynak hash'leri baseline ile doğrulanır. Aşağıdaki değerler her
koşunun64-chunk ortalamasının üç koşu arasındaki **medyanıdır**; birleştirilmiş
örneklerin p95'i değildir. Instance cache'i kullanılmaz; yeni generator'ın
bounded sparse cache'i ısınabilir. Tracing, ağ, tam ışık, oyuncu ve render yoktur.

| Yerel CPU adımı | Önce | Sonra |
| --- | ---: | ---: |
| Chunk üretimi | 5.499 ms | 4.228 ms |
| Section kodlama | 4.033 ms | 0.126 ms |
| zlib level1 | 0.025 ms | 0.019 ms |

`python tools/benchmark_terrain.py --count 200 --layout biomes`: on biyom
çevresindeki200 koordinat. Üretim ortalama/p95/maksimum
4.500/6.031/7.590 ms;
kodlama 0.126/0.179/0.549 ms.
Ortalama section yükü 6039 B. Bunlar socket/oyuncu
kapasitesi veya Minestom/vanilla karşılaştırması değildir. Terrain artık farklı
olduğu için hız, aynı koordinatlarda eski/yeni uygulama maliyetidir.

`python tools/benchmark_terrain_memory.py --count 128`: importlar ve hazır
Server/registry tracing dışında; soğuk generator metadata'sı, yeni instance
encoder'ı, eğriler, sampler ve snapshot cache dahil. İki kaynak ayrı süreçlerde
ölçülür. Eski generator'ın gameplay metadata'sını açması da kapsama girer;
bütün demo o tabloyu diğer modüller için ayrıca yükleyebilir.

| Tracemalloc Python tahsisi | Önce | Sonra |
| --- | ---: | ---: |
| Soğuk generator + instance | 166245 B | 62403 B |
| 128 chunk sonrası tutulan | 288348 B | 245187 B |
| Ölçülen tepe | 344961 B | 368693 B |
| Snapshot invalidation sonrası | 167381 B | 127519 B |

Tepe tahsis yeni sürümde daha yüksektir; ek2D alan/dekor çalışma buffer'ları da
ölçülür. Tutulan veri veya tepe tek başına RSS/leak/kapasite kanıtı değildir.
Yeni snapshot cache'i128 KiB /128 giriş sınırını korudu; gözlenen en yüksek
byte/giriş 131041 B /
11. Son sampler cache'i
16320 B /68 giriş;
sınır16 KiB /128. Invalidation sonrası snapshot ve modified chunk0; ek task0.
Bu bir CPU yüzde/boşta OS işlemi ölçümü değildir.

İstenen `python tools/benchmark_memory.py --count 1000 --radius 8`:
Server+instance 575160 B;1000 handshake connection
1412664 B;1000 tracker 120856 B.
**Bütün byte sonuçları tracemalloc Python tahsisidir; toplam işlem RAM'i veya
gerçek oyuncu kapasitesi değildir.**

Default demo keep-alive dahil; survival, platform, empty ve no-inventory hızlı
fake-client kontrolleri geçti. Test listener'ları kapatıldı; kalıcı sunucu açılmadı.
168 Python dosyası3.10 AST ile denetlendi;
gerçek3.10 runtime kurulumu denenmedi. Yeni üstten PNG gerçek üretilen bloklardan
yaklaşık renklerle oluşturuldu; native GUI ekran görüntüsü değildir.
Fiziksel skylight/blocklight/relight, heightmap, canlı biyom yayını ve geniş
gameplay kapsamının kalanları açıktır. Yeni arazinin gerçek GUI kontrolü yapılmadı.
Fluid-count ve compact blok deposu korunur; geniş hedef aktif kalır.

## Fiziksel ışık, heightmap ve ACK onarımı

Asıl proje klasöründe **595/595 unittest/TCP testi**, 77.099s.
Önceki 555 teste 40 senaryo eklendi: 4 native veri/wire, 12 engine,
15 queue/lifecycle/kaynak yarışı, 4 gerçek TCP, 4 deferred block transport ve
1 fake-client keep-alive socket testi. Bütün önceki gameplay/XP testleri dahil.
Yeni update_light codec'i ile kayıt **111/257**; davranış tamamlanma yüzdesi değildir.

Native kaynak: 26.1 client JAR SHA256
`bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840`.
Geliştirme aracı yalnız registry bootstrap ve state metadata predicate/shape
işlemlerini çalıştırdı. 537714 komşuluk
native getLightBlockInto ile karşılaştırıldı. Bu bir native dünyada çalışan
light engine oracle'ı veya GUI doğrulaması değildir. Python runtime Java kullanmaz.
29873 state, 46 yüz, 53 örüntü; binary payload 90202 B (Python/RSS tahsisi değildir).

Testler water dampening, lit/level/count emisyonu, slab yönleri, asılı çatı
gölgesinin aşağı devamı, negatif chunk sınırı, üst/alt light section, üç ayrı
height predicate ve 729 hücrelik bağımsız voxel referansını kapsar. Veri setinin
has_skylight değeri izlenir: End açık, Nether kapalı. Her section'ın block-count
ardından fluid-count short sırası korunur.

Gerçek TCP testleri ilk chunk'ın heightmap/ışık maskelerini, API'den meşale
ekleme/kaldırma yayınını, instance izolasyonunu, ACK arası blok+ışık onarımını
ve journal kapasite ret/kapanışını denetler. Bireysel istemci iptali, stale build,
publish sırasında değişim, overflow sonrası ACK/resync, reentrant kaldırma,
worker iptali/resume, disabled cache ve event-loop ilerlemesi ayrıca sınanır.
1 MiB scratch sahibi nesnenin hata tanısı yüzünden tutulmadığı weakref/GC ile
doğrulandı; bu OS RAM'inin geri verildiği iddiası değildir.

Tam koşuda yerel namespace ile kurulu üçüncü taraf tools paketi çakışması
giderildi; proje araçları açık paket oldu. Daha yavaş chunk aktarımı fake-client'ın
yükleme sırasında keep-alive'ı tüketip yanıtlamadığını ortaya çıkardı. Araç tüm
PLAY okumalarında yanıtlar; sıkıştırmalı/sıkıştırmasız ve negatif ID'li socket
regresyonu eklendi. Server timeout ayarı değiştirilmedi.

`python tools/benchmark_lighting.py`: CPython 3.14.6, Windows, tek süreç/scene,
seed 42. İlk gönderim **generator + metadata normalizasyonu + section kodlama +
heightmap + sky/block light** işidir. Bounded cache ısınabilir. Ağ, socket,
oyuncu ve render yoktur; timing tracing kapalıdır.

| Sahne / chunk | Ortalama | p95 | Maksimum |
| --- | ---: | ---: | ---: |
| Landscape / 16 | 46.309 ms | 72.138 ms | 102.028 ms |
| Asılı platform / 9 | 55.435 ms | 73.411 ms | 74.937 ms |
| Boş / 16 | 0.218 ms | 0.256 ms | 0.607 ms |

Hazır aynı chunk'a 100 paket API çağrısı ortalama
0.0009 ms; compression/IO içermez.
Synthetic sleep(0) monitor gözlenen en uzun event-loop aralığı
11.204 ms. Main/monitor/worker ile gözlenen
task sayısı 3; boşta main dahil
[1, 1]. Bu bir CPU yüzdesi, production
gecikme garantisi veya sert work_ms sınırı değildir. Generator, deepcopy,
legacy byte decode ve tek bölüm callback'i senkrondur.

Işık kurulmayan `benchmark_terrain.py --count 64`: yalnız üretim
4.302 ms, section kodlama
0.132 ms. Koordinat düzeni ve kapsam farklıdır;
bu değerler tam ışık hattıyla eş iş yükü önce/sonra karşılaştırması değildir.

`benchmark_lighting.py --scene landscape --count 4 --memory`: importlar ve
önceden oluşturulmuş Server/instance/encoder/generator tracing dışında;
soğuk ortak ışık tablosu ve hizmet dahildir. Timing bu modda raporlanmaz.

| Tracemalloc Python tahsisi | Sonuç |
| --- | ---: |
| Soğuk hizmet + ışık tabloları | 98178 B |
| 4 chunk + cache-hit sonrası tutulan | 565185 B |
| Arazi ölçülen tepe | 1079526 B |
| Hizmet kapandıktan sonra baseline üstü | 168001 B |
| Ayrı tek platform senaryosunun tepesi | 1348645 B |

Dünya/generator yaşamaya devam eder; ortak immutable ışık tabloları, eğri/
sampler cache'i ve boş metadata kapanıştan sonra kalabilir. Kalan tahsis tek
başına leak veya oyun kapasitesi kanıtı değildir. Son result cache
178715 B / 4 giriş;
prepared 260668 B / 16
giriş; ikisi de 262144 B sınırını korudu. Kapanışta iki cache, pending/dirty ve
worker sıfır. Daha büyük boyut/ışık iş yükünün tepesi bu küçük senaryoyla kanıtlanmaz.

İstenen `python tools/benchmark_memory.py --count 1000 --radius 8`:
Server+instance 575184 B; 1000 handshake bağlantısı
1412664 B; tracker'lar 120856 B.
**Tracemalloc toplam işlem RAM'i veya gerçek oyuncu kapasitesi değildir.**

Default keep-alive dahil; survival, platform, empty, no-lighting ve no-inventory
demoları geçti. Geçici listener'lar kapandı; kalıcı sunucu açılmadı.
183 dosya Python 3.10 AST kontrolünden geçti;
gerçek 3.10 runtime denenmedi. Yeni ışığın/oynanışın native GUI kontrolü açıktır.
Sayısal kesit PNG, elle açılmış test tüneli ve bir meşale içerir; doğal mağara
üretimi veya Minecraft ekran görüntüsü değildir. Native incremental chunk/
ticket fazları ve geniş gameplay hedefi sürer.

## Canlı varlık fiziği ve atomik geri itme

Asıl klasörde **617 test 57.450s** içinde geçti: önceki 595 + 22
yeni senaryo (5 saf solver, 13 lifecycle/model, 4 gerçek TCP). Yeni paket codec'i
eklenmedi; 111/257 kaydı davranış yüzdesi değildir. Native 26.1 JAR SHA256
`bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840` için LivingEntity/Entity/Direction statik
javap çıktıları kaynak alındı. Hareketten sonra gravity/drag, knockback ve
eksen sırası incelendi; native dünyada fizik oracle'ı veya GUI çalıştırılmadı.

Testler gerçek slab/duvar/tavan/negatif koordinat, source failure retry,
adil sıra/kapasite, destek değişince uyanma, uyuyan gövdede worker yokluğu,
kurulumdan sonra ilk join, ilk instruction öncesi iptal/resume, reentrant
parent/child kaldırma, hasar iptalinde itme olmaması, yayın iptalinde hasar/hız
commit'inin korunması ve ACK sonrası yeni hareket/spawn snapshot'ını kapsar.
Yalnız konum değişirken health metadata tekrar gitmez. Fluid-count alanı ve
önceki oynanış/ışık testleri korunur.

`python tools/benchmark_living_physics.py --count 128`: tracing kapalı,
45 sınırlı adım, en çok 32 gövde/adım;
ortalama/p95/maksimum 2.084/
3.078/3.278 ms.
Socket/izleyici/AI yok; server tick veya production latency garantisi değil.
work_ms yumuşaktır; tek sampler/collision ve network turu uzatabilir.

`python tools/benchmark_living_physics.py --count 1000 --memory` ayrı tracing
koşusudur. Importlar, önceden oluşturulmuş varlıklar/dünya ve ısıtılmış ortak
collision/type metadata hariçtir; fizik hizmeti/gövdeleri ve ilerleyen dünya
cache'leri dahildir. İzlemeye alma 211082 B,
uykuda tutulan 264491 B, tepe 468579 B,
fizik kaldırıldıktan sonra baseline üstü 55289 B.
Dünya/store ve değişmiş entity revision'ları yaşamaya devam eder; kapanış
farkı tek başına sızıntı kanıtı değildir. Son boş depo/deque backing bırakılır.
Task sayısı main dahil [1, 1]; uykuda worker yok.
**Tracemalloc toplam işlem RAM'i veya gerçek oyuncu kapasitesi değildir.**

Default keep-alive, survival, no-entity-physics ve no-entities fake-client
kontrolleri geçti. Tüm geçici listener'lar kapandı; kalıcı sunucu açılmadı.
187 Python dosyası 3.10 AST kontrolü geçti;
gerçek runtime 3.14.6, 3.10 kurulumu denenmedi. GUI açık iş olarak kaldı.
AI/doğal spawn/geri saldırı, yüzey sürtünmesi, step-up, yüzme, düşme hasarı,
entity-entity collision ve diğer geniş gameplay hedefi tamamlanmış sayılmaz.

## Zombi takip, yol arama ve mob saldırısı

Asıl kaynakta **642 test, 60.207s**: önceki 617 + 25 yeni
senaryo (3 navigation, 19 model/lifecycle, 3 gerçek TCP). Yeni codec eklenmedi;
111/257 kayıt davranış yüzdesi değildir. Runtime yalnız stdlib/Python'dur.

26.1 JAR SHA256 `bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840`.
Registry/attribute bootstrap ile yetişkin zombi sağlık 20, hız 0.23000000417232513,
hasar 3, takip 35, armor 2, gravity .08, jump .41999998688697815, step .6, eye 1.74
alındı. Armor değeri kanıttır; bu aşama mob armor politikasını uygulamaz.
MeleeAttackGoal 20 tick cooldown, Mob saldırı kutusu/menzili ve setSpeed,
Player difficulty scaling statik bytecode ile incelendi. Dünya/AI/physics
native oracle'ı veya GUI çalıştırılmadı; REA Evidence değil ordinary JDK kanıtı.

Testler hedef/ACK/instance/creative/spectator/peaceful seçimi, menzil/duvar/
dikey hitbox, iptal/stale/değişen zırh/kaynak, modifier sırasında kaynak kaldırma,
geç network iptalinde cooldown+hasar commit'i, retaliation yalnız post-commit,
fizikle duvar etrafından yaklaşma ve tek blok yükseltiye sıçrama, dinamik spawn,
kapasite/clear, parent kaldırma, worker error/resume/ilk instruction öncesi
iptal ve ilgisiz oyuncu olayında bütün popülasyonu taramama durumlarını kapsar.
Gerçek TCP native mob_attack registry index'ini, cause/direct entity ID+1'i,
health/hareket yayınını ve kaynak hook'undan sonra reddi ayrıştırdı.

`python tools/benchmark_zombies.py --count 32 --steps 80`: tracing kapalı,
brain API turu ortalama/p95/maksimum 2.795/
3.231/3.293 ms.
Sonraki physics.step bu süreye dahil değildir. Tek süreç içi invulnerable mock
oyuncu, anında boş writer; socket/render/GUI yok. Bu production latency veya
sert 3 ms garantisi değildir. Yoğunlukta simülasyon/adil sıra yavaşlayabilir.

Ayrı `--memory` koşusu: mevcut entities/physics/vitals, importlar ve ısıtılmış
ortak metadata hariç; zombi JSON/hizmet/beyin/search dahildir. İzleme sonrası
15617 B, 80 tur sonra tutulan 1078760 B,
tepe 1105569 B, kapanış sonrası baseline üstü 16606 B.
Dünya/entities/physics yaşamaya devam eder. Ölçüm aracı kendi job gözlem
referanslarını close öncesi bırakır. Bu kalan fark tek başına leak kanıtı değil.
Gözlenen en çok 32 eşzamanlı search,
38 node/search ve
256 block-cache/search. Yapılandırılmış
sınırlar 32 beyin, 128 node/512 heap/256 cache; turda max 4 beyin/yumuşak 3 ms.
Manuel scheduling task sayısı main dahil [1, 1];
gerçek worker'ın oyuncu yokluğunda kapanması unit testinde ayrıca denetlendi.
**Tracemalloc toplam işlem RAM'i veya gerçek oyuncu kapasitesi değildir.**

İstenen core memory 1000/radius8 yeniden çalıştırıldı; yöntem imports/realsocket
hariç Python tahsisidir. Default keep-alive, survival, no-entity-physics,
no-entities, no-ai ve no-vitals demo fake-client geçti; listener'lar kapandı.
Kalıcı sunucu açılmadı. 192 Python dosyası 3.10 AST;
runtime 3.14.6, gerçek 3.10 kurulumu denenmedi. Fluid-count ve mevcut oyun/ışık
testleri korundu. Yeni GUI kontrolü açık; doğal spawn/native AI'nin bütünü,
mob armor/loot/XP/knockback, step-up/yüzey/fluid/pose/effect ve geniş hedef sürer.

## Doğal zombi doğması, ham ışık sorgusu ve pasif saat

Asıl kaynakta **685 test 151.007s** içinde geçti: önceki 642 + 43
senaryo. 9 clock/model/wire, 6 spawn-data/light-reader, 21 height/spawn lifecycle,
7 gerçek TCP testi eklendi. Native section block-count ardından fluid-count
short sırası korunur. Codec kaydı 111/257 kalır; davranış yüzdesi değildir.

Native 26.1 JAR SHA256 `bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840`.
29873 state'in isValidSpawn/isValidEmptySpawnBlock predicate'i EmptyBlockGetter/
ZERO context'inde yürütüldü; bootstrap'ın bağlamadığı prevent-spawn/fire tag'leri
aynı JAR'dan tamamlandı. 65 biome monster ağırlığı okundu. KeyframeTrackSampler
ile 24000 gün tick'i için skyDarken gerçekten örneklendi; eski sinüs formülü
kullanılmadı. İki immutable binary payload toplam 53873 B'dir (Python/RSS tahsisi
değil). Native level/world/spawner/GUI çalıştırılmadı; world oracle iddiası yok.

Doğma testleri daylight/torch/biome/fluid/tag/collision, player/spawn 24 ve
player 128 mesafe sınırları, ACK/instance/creative/peaceful, veto/değişen öneri,
callback sırasında saat/ışık/kaynak değişimi, pending rezervasyonu/kapasite
yarışı, iptal-before/after-commit, manuel entity'nin korunması, owned removal/
death/despawn, reentrant writer ve parent close, erken worker iptalini kapsar.
TCP doğma/removal, gündüz frame olmaması ve source-instance değişimini ayrıştırdı.
Saat testleri fraction/freeze/rate/reverse/signed64 hassasiyeti, yeni yayının
eskiyi geçmesi, geç join ve oyun yaşının gün saati değişiminde sıfırlanmamasını
denetler. End kendi default_clock'ı, Nether boş clock map'i ile chunk+login
TCP yolunda doğrulandı. Test client'ın 24 sabit section varsayımı parametre oldu.

`python tools/benchmark_spawning.py --steps 160`: seed 42, tracing kapalı,
tek süreç içi mock oyuncu, frozen 18000 platform. Gerçek socket/render/GUI yok.
Oluşan doğal zombi 2; Native Y aralığına rastgele aday aranır,
başarı elde etmek için yüzeye zorlanmaz. Manuel scheduler kullanılır.
Tur süresi ortalama/p95/maksimum 25.262/
7.822/841.079 ms. Bunlar await edilen
soğuk light build ve yayın dahil tam turdur; physics.step hariçtir. Uzun tur
event loop'un bu süre boyunca bloklandığı anlamına gelmez. Synthetic sleep(0)
monitor en uzun aralık 5.152 ms gözledi;
production latency, CPU yüzdesi veya sert 3 ms garantisi değildir.

Ayrı --memory: entities/physics/vitals/zombie ve paylaşılan collision/light
metadata önceden kurulu; cold spawning tabloları+hizmet dahildir. Cold
79056 B, warm 672769 B, tepe 1885400 B,
doğma servisi kapandıktan sonra baseline üstü 664383 B.
Kapanışta own/pending/worker/entity/brain/body sıfır; dünya ve bounded source/
light cache'leri, ortak spawn tabloları yaşamaya devam eder. Bu kalan fark
tek başına leak kanıtı değildir. Son source cache 100875 B/
75 giriş; light result 229032 B/
6; prepared 257600 B/
28. Mevcut byte/giriş sınırları korundu.
**Tracemalloc toplam işlem RAM'i veya gerçek oyuncu kapasitesi değildir.**

İstenen core benchmark 1000/radius8: Server+instance 575184 B,
handshake bağlantıları 1412664 B, tracker'lar
120856 B. Importlar/realsocketler hariç Python tahsisidir.
Default keep-alive, survival, no-entity-physics, no-entities, no-ai, no-vitals,
night, no-spawning, real-time, no-lighting demo fake-client kontrolleri geçti;
bütün geçici listener'lar kapandı, kalıcı sunucu açılmadı.
201 Python dosyası 3.10 AST kontrolü geçti;
actual runtime 3.14.6, gerçek 3.10 kurulumu denenmedi.

Bu ilk doğal yetişkin Overworld zombi politikasıdır. Diğer mob'lar, native
category/ticket/pack/finalizeSpawn, baby/ekipman/weather/border ve persistence
eşitliği yoktur. Mob armor/loot/XP/knockback/sunburn, step-up/fluid/pose/effects,
authoritative player movement ve geniş protokol/oynanış hedefi devam eder.
Yeni GUI kontrolü henüz yapılmadı.


## Oyuncu çarpışması ve düşme — güncel aşama

- Asıl Masaüstü kaynağında 724 test / 109.278 saniye, 6 demo TCP, 207 Python 3.10 sözdizimi kontrolü. Önceki 685 test korunur;
  yeni 39 test geometri, yaşam döngüsü, iptal/reset ve 6 gerçek TCP senaryosudur.
- CPython 3.14.6; gerçek 3.10 runtime çalıştırılmadı.
- Altı demo: default (keep-alive dahil), survival, no-player-motion, no-vitals,
  no-inventory, gece. Geçici dinleyiciler kapandı. GUI çalıştırılmadı.
- 1000 mock oyuncu / 2000 kontrol, aynı süreç platformu, bütün kontroller kabul:
  mean/p95/max 0.1188/0.1385/0.3038ms.
  Socket/GUI/fall damage yayını/gerçek istemci ve üretim yükü kapsam dışıdır.
- Ayrı tracemalloc çalışması: soğuk modül+ortak metadata
  1002108 B; 1000 kayıtla
  1143028 B; tepe 1550031 B; kapatma sonrası
  1057382 B. Import/server/world/mock oyuncular dışarıda,
  soğuk optional metadata içeride; globals/world/module/ölçüm listesi yaşar.
  Son kayıt sayısı 0; bu leak ispatı, RSS veya oyuncu kapasitesi değildir.
- Çıplak çekirdek için `python tools/benchmark_memory.py --count 1000 --radius 8`
  ölçümü aynı JSON'dadır.
- Çalıştırma: `python tools/benchmark_player_motion.py --count 1000 --steps 2000`;
  ayrı tahsis ölçümüne `--memory` eklenir. Traced süreler normal süreyle kıyaslanmaz.
- Protokol inventory'si 111/257 codec olarak kalır; bu davranış tamamlanma yüzdesi
  değildir. Blok-count sonrası fluid-count short başlığı değiştirilmedi.


## Özel inişler ve enchantment — güncel aşama

- Asıl projede **760 test / 111.486 saniye, 8 demo TCP, 214 Python 3.10 sözdizimi kontrolü**. Önceki 724 üzerine 36 yeni test:
  8 codec, 8 support/matematik, 14 modül/lifecycle, 6 gerçek TCP.
- Gerçek Python 3.14.6; 3.10 için syntax kontrolü var, o runtime çalıştırılmadı.
- Default(keepalive),survival,no-player-motion,no-vitals,no-inventory,night,
  no-enchantments,no-effects demoları geçti; geçici dinleyiciler kapandı. Test
  betiğinde yanlış CLI adı düzeltildi; başarılı 760 test/ölçümler korunarak yalnız
  kalan demolar devam ettirildi. Oynanış kaynak hash'leri değişmedi.
- Altı hazır yüzeyde 2000 destek+iniş+12 puan indirim sorgusu mean/p95/max:
  0.0623/0.0690/0.2509ms. Socket/GUI/cold
  generator/Vitals/callback/yayın dışarıda; üretim gecikmesi/CPU garantisi değildir.
- Ayrı PlayerMotion 1000 mock/2000 kontrol tracemalloc: cold modül+paylaşılan metadata
  1022262 B, 1000 kayıtla 1163123 B,
  peak 1570181 B, close 1077477 B; kayıt 0. Import/server/
  world/mocklar dışarıda, cold metadata içeride; global tablolar/ölçüm listesi yaşar.
  Armor modülünün tam demo maliyeti bu ölçüm değildir; modül oyuncu kaydı tutmaz.
  Bunlar RSS, gerçek oyuncu kapasitesi veya leak ispatı değildir.
- Çıplak core ölçümü aynı yöntemle 575184/1412664/120856 B (server/1000 bekleyen/
  1000 tracker). Kapsam genişlemediği için kapasite çıkarımı yapılmaz.
- `python tools/benchmark_landing.py --steps 2000` yeni sorgu ölçümüdür.
  Genel bellek komutu `python tools/benchmark_memory.py --count 1000 --radius 8`.
- 111 codec/257 tablo girdisi davranış yüzdesi değildir. Section block-count
  sonrası fluid-count short ve bounded chunk/cache/ACK düzeni korunmuştur.

## Ölümde eşya ve XP değişikliği

Asıl proje klasöründe CPython 3.14.6 ile `python tools/benchmark_memory.py --count 1000 --radius 8` çalıştırıldı. Import sonrasında başlayan `tracemalloc` ölçümünde sunucu ve bir instance için 575.184 bayt, 1.000 bekleyen sahte bağlantı için ek 1.412.664 bayt, yarıçapı 8 olan 1.000 görüş takipçisi için ek 120.856 bayt tutuldu. Ölçüm çıplak çekirdeği kapsar. Ölüm modülü, gerçek soketler ve işletim sistemi tamponları kapsam dışındadır.

Asıl kaynakta 801 test 121,623 saniyede geçti. Ölüm aktarımı için eklenen 41 testin 7'si TCP üzerinden bağlanır. Varsayılan demo ve envanter korumalı survival demosunda sahte istemci chunk aktarımını, hareketi ve sohbeti doğruladı. Beş ek modül seçeneğinde kurulum ve durum sorgusu sınandı. Bu aşamadaki ölüm ve yeniden doğma ekranının gerçek Minecraft istemcisiyle görsel kontrolü açık.

## Yeraltı damarları ve palet paketleme

`python tools/benchmark_terrain.py --seed 42 --count 96 --layout biomes` ile aynı koordinatlar ölçüldü (Windows, CPython 3.14.6, her sürüm ayrı işlem). Üretimde chunk önbelleği kullanılmadı.

| Ölçü | Önce | Damarlar ve yeni palet paketleme |
| --- | ---: | ---: |
| Ortalama chunk üretimi | 3,896 ms | 2,489 ms |
| Üretim p95 | 4,676 ms | 3,688 ms |
| Ortalama section kodlama | 0,104 ms | 0,171 ms |
| Ortalama sıkıştırılmamış section verisi | 5.985 B | 13.537 B |

Çok değerli yeraltı bölümleri daha fazla yer tutuyor. Ayrı `benchmark_terrain_memory.py --count 96` koşusunda 128 KiB sınırındaki snapshot önbelleğinde son chunk'tan sonra önce 11, yeni sürümde 5 giriş kaldı. Yeni sürümde gözlenen en yüksek önbellek yükü 130.599 bayttı. Bu koşuda `tracemalloc` tepe tahsisi 364.324 bayttan 365.820 bayta çıktı. Ölçüm importlar ve Server kurulduktan sonra başlar, gerçek soket veya oyuncu içermez.

## Kuru mağaralar ve blok kırma efekti

Aynı makinede CPython 3.14.6 ile önceki ve yeni sürüm sırayla üçer kez çalıştırıldı. Her koşuda `tools/benchmark_terrain.py --seed 42 --count 96 --layout biomes` aynı 96 chunk'ı üretti. Aşağıdaki süreler üç koşunun medyanıdır.

| Chunk başına | Önce | Mağaralı |
| --- | ---: | ---: |
| Ortalama üretim | 2,110 ms | 2,425 ms |
| Üretim p95 | 2,453 ms | 2,927 ms |
| Ortalama section kodlama | 0,143 ms | 0,145 ms |
| Ortalama sıkıştırılmamış section verisi | 13.537 B | 14.991 B |

Ayrı 96 chunk bellek ölçümünde izlenen tepe Python tahsisi 365.820 bayttan 381.602 bayta çıktı. 128 KiB sınırlı snapshot önbelleğinde gözlenen en yüksek yük 130.996 bayttı. Ölçüm sonunda iki sürümde de 5 snapshot, sıfır düzenlenmiş chunk ve sıfır arka plan görevi vardı. Çıplak çekirdekte 1.000 sahte bekleyen bağlantı için ek 1.412.664 bayt ölçüldü. Bunlar `tracemalloc` değerleridir, toplam işlem RAM'i veya oyuncu kapasitesi ölçümü değildir.

Asıl projede 811 test 127,328 saniyede geçti. Gerçek TCP testleri mağaradaki boşluğun, sonradan eklenen bloğun ve 2001 kırma efektinin istemciye gönderilen verisini denetledi. Gerçek Minecraft GUI istemcisinde yeni efektin ve mağaranın kontrolü açıktır.

## Zombi ganimeti ve ölüm parçacığı

CPython 3.14.6 ile asıl kaynak klasöründe 821 test 126,531 saniyede geçti. TCP istemcisi saldırı paketini gönderdi, ölüm ve kaldırma sırasını aldı, çürük eti topladı ve XP göstergesi güncellendi. Demo yedi modül bileşiminde geçici portlarda açılıp kapandı. Survival bileşiminde sahte istemci play aşamasına kadar bağlandı. Bu aşamada gerçek Minecraft istemcisinde görsel kontrol yapılmadı.

1.000 yetişkin zombiye birer ölümcül olmayan oyuncu vuruşu uygulanan ayrı bir ölçümde ganimet politikası 1.000 hasar kaydı tuttu. Sunucu, envanter, zombiler ve sentetik saldırgan hazırlandıktan sonra `tracemalloc` başlatıldı. Tahsis konumu `zombie_loot.py` veya `world_loot.py` olan ve bellekte kalan Python nesnelerinde kurulum 4.664 bayt, 1.000 vuruş sonrası kurulumun üzerine 122.200 bayt ölçüldü. Bu durumda ganimet için çalışan görev yoktu. Modül kaldırılınca hasar kaydı sayısı sıfıra indi. Ölçüm ağ bağlantısı, oyuncu kapasitesi veya toplam işlem RAM'i hakkında sonuç vermez.

Çıplak çekirdek ölçümü (`tools/benchmark_memory.py --count 1000 --radius 8`) sunucu ve bir instance için 575.184 bayt, 1.000 bekleyen sahte bağlantı için ek 1.412.664 bayt, 1.000 görüş takipçisi için ek 120.856 bayt gösterdi.

## Yakın dövüş ve kazma dayanıklılığı

Asıl kaynak klasöründe CPython 3.14.6 ile 829 test 116,796 saniyede geçti. Yeni testler, native silah aşınma maliyetlerini, Kırılmazlık eşiklerini, son vuruşta Looting ile kırılma sırasını, PvP hasar iptalini, Creative muafiyetini, geç ağ iptalini ve açık üretim ekranında ana el yuvasının güncellenmesini kapsar. Demo yedi bileşimde geçici portlarda açılıp kapandı; survival bileşiminde sahte istemci play aşamasına bağlandı. Gerçek Minecraft GUI istemcisinde yeni kırılma efektinin kontrolü açık.

Silahın aşınma maliyeti 1.506 baytlık paylaşılan tabloda tutulur. Kabul edilen saldırıdaki eşya planı geçicidir; oyuncu başına kalıcı aşınma kaydı veya zamanlayıcı eklenmez. Madencilik aynı saf hesabı kullanır.

`python tools/benchmark_memory.py --count 1000 --radius 8` koşusunda çıplak sunucu ve bir instance için 575.184 bayt, 1.000 sahte bekleyen bağlantı için ek 1.412.664 bayt, 1.000 görüş takipçisi için ek 120.856 bayt ölçüldü. Bu `tracemalloc` kapsamına savaş modülleri ve gerçek ağ tamponları dahil değildir. Toplam işlem RAM'i ve gerçek oyuncu kapasitesi bu ölçümle belirlenmez.

## Kalkan ve kullanım sahipliği

CPython 3.14.6 ile asıl kaynak klasöründe 839 test 120,510 saniyede geçti. Kalkan gecikmesinin iki tarafı, ham hasar/zırh sırası, balta cooldown'ı, hasar etiketi, bırakma, kapasite, kaldırma, geç izleyici ve yemekten kalkan kullanımına geçiş gerçek TCP istemcileriyle sınandı. Demo sekiz bileşimde geçici portlarda açılıp kapandı. Gerçek Minecraft istemcisinde kalkan sesi/pozu henüz görsel olarak kontrol edilmedi.

1.000 etkin kalkan için tek `policy-deadlines` çalışanı gözlendi. Sunucu, kayıtlar, oyuncu taklitleri, envanter ve kalkanlar önceden hazırlanıp sonra `tracemalloc` başlatıldı. Tahsis konumu yalnız `modules/shields.py` ve `deadlines.py` dosyalarına atfedilen, bellekte kalan nesnelerde kurulum 4.976 bayt; 1.000 kullanımla kurulumun üzerine 459.728 bayt ölçüldü. Kaldırma sonrası kullanım kayıtları ve çalışanı boştu. Bu yöntem başka dosyalara atfedilen tahsisleri, gerçek soketleri ve toplam işlem RAM'ini kapsamaz. Gerçek oyuncu kapasitesi sonucu değildir.

Çıplak çekirdekte `tools/benchmark_memory.py --count 1000 --radius 8` sunucu/instance için 575.184 bayt, 1.000 bekleyen taklit bağlantı için ek 1.412.664 bayt, 1.000 görüş takipçisi için ek 120.856 bayt gösterdi.

## Oyuncu zırhı ve aşınma

Asıl proje klasöründe CPython 3.14.6 ile `python -m unittest discover -s tests -v` çalıştırıldı: **856 test 128,566 saniyede geçti**. Yeni 17 testin 15'i gerçek TCP bağlantısı kullanır. Ham hasar farkına dayanan darbe dokunulmazlığı, zırha özgü Kırılmazlık, kırılan parçada büyü sırası, kask ön aşınması, Netherite/Elytra/ateşe direnç, absorption, PvP ve zombi saldırısı, ölümde aşınmış zırhın düşmesi, geç ağ iptali ve açık menünün gizlediği zırh slotları kapsanır.

Demo sekiz bileşimde geçici portlarda açılıp kapandı: varsayılan, survival, zırh kapalı, envanter kapalı, sağlık kapalı, zırh büyüleri kapalı, yakın dövüş kapalı ve kalkan kapalı. Survival bileşiminde sahte istemci play aşamasına kadar bağlandı. Her bileşim sonunda listener, bağlantılar ve sunucunun görevleri boştu. Python dosyaları 3.10 sözdizimiyle ayrıca ayrıştırıldı; bu, gerçek Python 3.10 çalışma zamanı testi değildir. Yeni zırh efektlerinin gerçek Minecraft GUI istemcisinde kontrolü açıktır.

Zırh politikası oyuncu başına kalıcı durum veya çalışan görev eklemez. Paylaşılan flag tablosu 1.506 bayttır; hasar etiketleri/istisnaları ayrı kompakt veridir. Hasar planı yalnız devam eden işlem süresince yaşar. Bu yapısal özellikler toplam özellik RAM'inin ölçümü olarak sunulmaz.

Asıl kaynakta `python tools/benchmark_memory.py --count 1000 --radius 8` yeniden çalıştırıldı. Import sonrasında izlenen çıplak sunucu/instance için 575.184 bayt, 1.000 bekleyen sahte bağlantı için ek 1.412.664 bayt ve 1.000 görüş takipçisi için ek 120.856 bayt tutuldu. Ölçüm yeni zırh modülünü, gerçek soketleri ve işletim sistemi tamponlarını içermez; toplam işlem RAM'i veya gerçek oyuncu kapasitesi değildir. Section başlığında block-count sonrası fluid-count short korunur.

## Oyuncu itişi ve kalkan çarpışması

Son asıl kaynakta CPython 3.14.6 ile `python -m unittest discover -s tests -v` çalıştırıldı: **872 test 136,529 saniyede geçti**. Yeni 16 testin 13'ü gerçek TCP bağlantısı kullanır. Native kuvvet hesabı, yerde/havada düşey hız, dört Netherite slotunun direnci, kalkan çarpışması/dokunulmazlık sırası, PvP'nin yalnız hedef sahibine giden hız paketi, zombi hasarının hız yayını, iptal edilen hasar, creative geçişi, modül kaldırma, geç IO iptali, teleport ve kilitte bekleyen eski izleyici yayını kapsanır. Chunk'ını ACK etmemiş istemciye hız gitmediği, soketi barrier paketine kadar okuyarak sınandı. İlk 872 testlik koşu 135,081 saniyede geçmişti; son koşu PvP alıcı ayrımı düzeltmesinden sonradır.

Demo sekiz bileşimde geçici portlarda açılıp kapandı: varsayılan, survival, oyuncu hareketi kapalı, envanter kapalı, sağlık kapalı, zırh büyüleri kapalı, yakın dövüş kapalı ve kalkan kapalı. Survival bileşiminde sahte istemci play aşamasına bağlandı. Her bileşim listener, bağlantı ve sunucu görevlerinin boşaldığını kontrol eder. Python 3.10 sözdizimi ayrıca denetlenir; çalıştırılan yorumlayıcı 3.14.6'dır. Gerçek Minecraft GUI kontrolü hâlâ açıktır. Tam player travel/yerçekimi/sürtünme, sprint/büyü kaynaklı ek itişler ve mermi/patlama itişi tamamlanmış sayılmaz.

Hareket modülünün mevcut oyuncu kaydına bir hız slotu eklendi. Importlar ve 1.000 sahte oyuncu hazırlandıktan sonra başlayan ayrı ölçümde yalnız 1.000 `_Motion` kaydı ve onları tutan liste izlenir. Önce 112.856, sonra 120.856 bayt tutuldu: fark kayıt başına **8 bayt**. `sys.getsizeof` bir kayıtta 104'ten 112 bayta çıktı. Yeni boş kayıtların tamamı aynı sıfır vektörünü paylaştı. Modül kurulumu, tablolar, RNG, aktif kuvvet/plan nesneleri, envanter, socket ve toplam işlem RAM'i bu karşılaştırmanın dışında kalır. Yeni tick veya görev eklenmedi.

Asıl kaynakta `python tools/benchmark_memory.py --count 1000 --radius 8` çıplak çekirdekte yine sunucu/instance için 575.184 bayt, 1.000 bekleyen sahte bağlantı için ek 1.412.664 bayt, 1.000 görüş takipçisi için ek 120.856 bayt gösterdi. Bu import sonrası `tracemalloc` ölçümü hareket/zırh modülünü ve gerçek ağ tamponlarını kapsamaz. Toplam işlem RAM'i veya gerçek oyuncu kapasitesi çıkarımı yapılmaz. Üretim, blok deposu, section kodlama ve fluid-count short bu aşamada değiştirilmedi.

## Normal yay, ok ve ayrı raporlanan hareket

Asıl kaynak klasöründe CPython 3.15.2 ile `python -m unittest discover -s tests -v` eşdeğeri tam discovery çalıştırıldı: **912 test 179,284 saniyede geçti**. Yeni 40 testin 35'i gerçek yerel TCP bağlantısı kullanır; beş saf test native JVM matematik probunu, hasar hesabını ve değişmez tick codec'ini sınar. Güncel doğrulama hedefi Python 3.15'tir; kullanıcı isteğiyle devam eden tam 3.10 kontrolü durduruldu ve tamamlanmış bir doğrulama olarak raporlanmaz. Yorumlayıcı değiştiği için önceki aşamaların süre/bellek değerleriyle bir hız veya RAM kazancı kıyası yapılmaz.

TCP kapsamı: çekiş süresi, el ve mühimmat önceliği, Infinity/creative, son atışta kırılma, Power/Punch, kanca vetosu ve eski envanter/duruş, kapasite rezervasyonu, kabul edilen hareketin ayrı tutulması, atış paketinin yönü, hava/su sırası, blok şekli ve duvar gölgelemesi, oyuncu/yaratık hasarı, kalkan geri sektirmesi, pickup/ömür, sahibin ölmesi/ayrılması, modül kaldırma ve geç ağ iptalinde ok/eşya çoğalmaması. Native fixture, yalnız statik BowItem/Mth/AABB JVM çağrılarıdır; çalışan native dünya karşılaştırması veya Minecraft GUI testi değildir.

Demo dokuz bileşimde geçici yerel portlarda açılıp kapandı: varsayılan, survival, oyuncu hareketi kapalı, yaylar kapalı, envanter kapalı, sağlık kapalı, zırh büyüleri kapalı, yakın dövüş kapalı ve kalkan kapalı. Survival istemcisi play aşamasına bağlandı. Her bileşim listener, bağlantılar ve sunucunun görevlerinin temizlendiğini doğruladı. Kalıcı demo sunucusu başlatılmadı. Gerçek Minecraft GUI kontrolü hâlâ açıktır. Alevli/özel oklar, arbalet, delme, özel yaratık savunmaları ve tam native player travel tamamlanmış sayılmaz.

Asıl kaynakta `python tools/benchmark_memory.py --count 1000 --radius 8` yeniden çalıştırıldı:

| Import sonrası izlenen çıplak çekirdek | Tutulan Python tahsisi |
| --- | ---: |
| Sunucu ve bir instance | 489,061 B |
| 1.000 bekleyen sahte bağlantı, sunucu hariç | 1,396,856 B |
| 1.000 görüş takipçisi | 120,856 B |

Bu `tracemalloc` kapsamına importlar, yay/ok modüllerinin kurulumu, gerçek socket ve işletim sistemi tamponları dahil değildir. Toplam işlem RAM'i ve gerçek oyuncu kapasitesi ölçülmez.

Ayrı `python tools/benchmark_projectiles.py --count 1000` yalnız başlangıç kayıtlarını ve onları tutan listeyi izler. 1.000 `_Motion` kaydı için 137,056 B, 1.000 `Arrow` kaydı için 549,480 B tutuldu. Nesnenin `sys.getsizeof` değeri sırasıyla 128 ve 320 B idi; bu tek başına nesnenin tüm referanslarının belleği değildir. Boş raporlanan hareket vektörü paylaşılır. Arrow ölçümü UUID ve başlangıç alanlarının izlenen tahsislerini kapsar; ortak instance/eşya/girdi, modül kurulumu, aktif uçuşun değişen koordinatları, çarpışma scratch'i, yayın, ağ ve RSS kapsam dışıdır. Bu bir 1.000 oyuncu/aktif ok kapasite testi değildir; varsayılan canlı ok sınırı hâlâ 128'dir.

Çekirdeğe bağımlılık, global tick veya gereksiz thread eklenmedi. Ok işçisi yalnız uçuş/son tarih varken yaşar. Var olan dünya üretimi, blok deposu, section kodlama ve packet ID dosyaları önceki kaynakla byte düzeyinde aynıdır; block-count sonrası fluid-count short korunur.

## Kritik, sprint ve ortak yakın dövüş büyüleri

Asıl kaynak klasöründe CPython 3.15.2 ile tam unittest discovery çalıştırıldı: **938 test 142,159 saniyede geçti**. Yeni 26 testin beşi saf, 21'i gerçek yerel TCP bağlantısı kullanır. Python 3.10 kontrolü çalıştırılmadı.

Yeni kapsam: gerçek native yöntemlerle yük/ölçek ve kritik koşul karşılaştırması; action 1/2 ile koşma durumu; görünürlük paketi tüketmeden hareket/açlık gözlemi; kritik + Sharpness sırası; Smite tag'i; Knockback II + sprint + direnç; yeni/eski hurt penceresinde hız alıcıları ve restore; kalkan reddi; saldırgan yavaşlaması; geç sağlık IO iptali; eski duruş; kapasite/kaldırma; su yüzeyi ve waterlogged light parlaklık/seviye ayrımı. Okun waterlogged light su temasını da bir TCP testi sınar.

`MeleeMathProbe.java` 24 gerçek native saldırı yükü/ölçek girdisi, 64 kritik çevre maskesi, sıfır düşüş ve gerçek sprint enum ordinal'larını üretir. Native Player yöntemleri constructor çalıştırılmadan, yalnız çevre sorguları kontrollü override edilerek çağrılır. Bu, çalışan bir native dünya veya tam Player.attack karşılaştırması değildir. JAR/probe/output SHA-256 değerleri fixture'da tutulur. Minecraft GUI kontrolü hâlâ açıktır.

Dokuz demo bileşimi geçici yerel portlarda açılıp kapandı: varsayılan, survival, oyuncu hareketi kapalı, yaylar kapalı, envanter kapalı, sağlık kapalı, zırh büyüleri kapalı, yakın dövüş kapalı ve kalkan kapalı. Survival istemcisi play aşamasına ulaştı. Her koşu listener, bağlantı ve sunucu görevlerini temizledi. Kalıcı oyun sunucusu başlatılmadı.

Savaş kaydı crouch/fly/sprint için tek küçük int kullanır. Aynı yorumlayıcıda importlardan sonra izlenen yalnız 1.000 başlangıç `_Fighter` kaydı ve onları tutan listede önce 73.000, sonra 65.000 bayt tutuldu: kayıt başına 8 bayt azalma. `sys.getsizeof` 64'ten 56 bayta indi. Kurulum, tablolar, oyuncular, kayıt haritası, ekipman, aktif saldırı planları, socket, RSS ve gerçek oyuncu kapasitesi bu ölçümün dışındadır. Yeni sprint alanı için ek kayıt/worker/tick kurulmadı; sıfır hızda gereksiz bir yavaşlama planı da oluşturulmaz.

Asıl kaynakta `python tools/benchmark_memory.py --count 1000 --radius 8` import sonrası çıplak sunucu ve bir instance için 489.120 bayt, 1.000 sahte bekleyen bağlantı için ek 1.396.856 bayt, 1.000 görüş takipçisi için ek 120.856 bayt gösterdi. Bu `tracemalloc` kapsamı yakın dövüş/hareket modüllerinin kurulumunu, gerçek ağ tamponlarını ve toplam işlem RAM'ini içermez; gerçek oyuncu kapasitesi sonucu değildir.

Mevcut terrain generator, blok deposu, section kodlama ve packet ID dosyaları önceki kaynakla byte düzeyinde aynı kaldı; block-count sonrası fluid-count short korunur. Sweep alan hasarı, eşya türü değişiminde native cooldown sıfırlaması, kalan silah/yaratık efektleri ve tam player travel bu aşamada tamamlanmış sayılmaz.

## Kılıç süpürmesi ve eşya türü yük sıfırlaması

Asıl Masaüstü proje klasöründe CPython 3.15.2 ile tam unittest discovery: **957 test 156.832 saniyede geçti**. Yeni 19 testin üçü saf, 16'sı gerçek geçici yerel TCP bağlantısı kullanır. Python 3.10 kontrolü çalıştırılmadı. Dokuz demo bileşimi açılıp kapandı: varsayılan, survival, oyuncu hareketi kapalı, yaylar kapalı, envanter kapalı, sağlık kapalı, zırh büyüleri kapalı, yakın dövüş kapalı ve kalkan kapalı. Survival sahte istemcisi play aşamasına ulaştı; tüm listener/bağlantı/görevler kapandı. Kalıcı oyun sunucusu başlatılmadı. Gerçek Minecraft GUI kontrolü açıktır.

Yeni kapsam: sweep şartları, kesin üç blok mesafe sınırı, ikincil hedefte duvar ışını aranmaması, Sweeping Edge + Sharpness sırası, dost hedef ve hasar vetosu, bütün alan vetosu, taze ikincil oyuncunun sahibine hız ve kalıcı sunucu vektörü, son kılıç vuruşunda tüm ölümlere Looting, geç ana/ikincil sağlık IO iptalinde commit'lerin korunması, kancada taşınan hedef, kabul edilmiş alan darbesinde el değişimi, ışınlanmanın devamı durdurması ve çocuk context'inin silahı bırakması. Hotbar eşya türü değişimi yükü sıfırlar; aynı türde dayanıklılık/büyü değişimi sıfırlamaz. Eski tam güçlü darbe testlerine ekipman değişiminden sonraki açık bekleme süresi eklendi; ham hasar/zırh/kalkan beklentileri azaltılmadı.

`SweepMathProbe.java`, sürüme sabit 26.1 JAR içindeki gerçek private `Player.isSweepAttack` yönteminden 80 kontrollü koşul/hareket girdisini ve native particle/base movement attribute değerlerini üretir. Gerçek SWORDS tag üyeliği kontrollü sağlanır. Bu tam dünya veya Player.attack oracle'ı değildir. JAR ve probe SHA-256 fixture'da; sword tag, Sweeping Edge component ve protocol/items kaynak SHA-256 değerleri `sweep.json` içindedir. Sweep parçacığı 67'dir; wire fixture runtime codec'i import etmeden şemadan üretilir. Registry 113 codec içerir.

Aynı CPython 3.15.2 yorumlayıcısında yalnız 1.000 başlangıç savaş kaydı ve onları tutan liste ölçüldü. Önce 65.000, sonra 81.000 bayt: eşya türü ve revision için kayıt başına **16 bayt ek tahsis**. `sys.getsizeof` 56'dan 72 bayta çıktı. Importlar, kurulum, kayıt haritası, oyuncu/ekipman, aktif saldırı/context/aday planları ve değişen revision int'leri, socket ve RSS bu karşılaştırmanın dışındadır. Sweep mevcut spatial hücreleri kullanır; yeni kalıcı indeks, tick, thread veya görev yoktur.

Asıl kaynakta `python tools/benchmark_memory.py --count 1000 --radius 8` import sonrası çıplak sunucu ve bir instance için 489.120 bayt, 1.000 sahte bekleyen bağlantı için ek 1.396.856 bayt, 1.000 görüş takipçisi için ek 120.856 bayt gösterdi. Bu **tracemalloc ile izlenen Python tahsisleridir**; combat/hareket modüllerinin kurulumunu, gerçek ağ tamponlarını veya toplam işlem RAM'ini kapsamaz ve gerçek oyuncu kapasitesi değildir.

Mevcut terrain generator, blok deposu, section kodlama ve packet ID dosyaları önceki aşamayla byte düzeyinde aynıdır; block-count sonrası fluid-count short korunur. Bane yavaşlığı, Fire Aspect sürekli yanması, özel yaratık savunmaları, kalan özel silah/mermi mekanikleri, tam player travel ve GUI doğrulaması açık işlerdir.

## İsteğe bağlı yanma ve Fire Aspect

Asıl Masaüstü proje klasöründe CPython 3.15.2 ile tam unittest discovery: **989 test 149.388 saniyede geçti**. Yeni 32 testin dördü saf, 28'i gerçek geçici yerel TCP bağlantısı kullanır. Python 3.10 kontrolü çalıştırılmadı. On bir demo bileşimi açılıp kapandı: varsayılan, survival, oyuncu hareketi kapalı, yaylar kapalı, envanter kapalı, sağlık kapalı, zırh büyüleri kapalı, yakın dövüş kapalı, kalkan kapalı, yanma kapalı ve görünürlük kapalı. Survival sahte istemcisi play aşamasına ulaştı. Bütün listener/bağlantı/görevler ve fire kuyruğu temizlendi; boş yanma politikasında worker yoktu. Kalıcı oyun sunucusu başlatılmadı. Gerçek Minecraft GUI kontrolü açıktır.

Yeni kapsam: native ignition saniye/attribute yuvarlama matrisi; 29.873 sıvı kodunun mevcut sabitlenmiş blok şemalarıyla çapraz kontrolü; ilk ateş darbesi, 20 adımlı bir saniye, süre uzatma/kısaltmama, gecikmede hasar catch-up yapılmaması; Fire Resistance ve bağışık türler; creative; sığ su, waterlogged light ve lav ayrımı; uygulama yağmur sağlayıcısı; oyuncu bayraklarının sahibi/izleyicide birleşmesi; geç NPC katılımı; reset/removal/close; hazırlanmış kapasite; Fire Protection süre/slot yığılması/EPF; ana ve sweep Fire Aspect; kalkan/hasar vetosu; son kılıç dayanıklılığı; geç ana/pulse sağlık IO iptali; kancada fire modülü kaldırma; dolu kapasitede sağlık/silahın korunması; o darbede kırılan Fire Protection zırhının süreyi kısaltmaması; eski sönme yayınının kilit altında yeni yanmayı okuması; ölüm temizliği; yalnız aktif yanmada worker; bir kapanış callback'i hata verse de diğer görünüşlerin temizlenmesi.

`FireMathProbe.java` gerçek native Entity.igniteForSeconds, LivingEntity.igniteForTicks ve Player abilities clamp yöntemlerini constructor/world çalıştırmadan çağırır: 28 saniye/attribute vakası, mevcut sürenin kısa ignite ile azalmaması, invulnerable clamp ve registry'den 15 fire-immune tür. Bu **baseTick, tam hasar veya çalışan dünya oracle'ı değildir**. Damage aralığı/azaltma sırası pinned Entity bytecode'undan, Fire Aspect doğrudan post-attack ve Fire Protection attribute/EPF kuralları JAR component'lerinden doğrulandı. Native sweep kabul edilen ikincilde post-attack effects de uygular. Fire Protection float32 girdileri korunur: tek IV parçada 8 saniye 64 tick olur. JAR/resource/class/probe/output SHA-256 değerleri veride ve fixture'da tutulur. Runtime Java/ağ/ek paket gerektirmez.

Fire-only kurulum önce ihtiyaç duymadığı bütün interaction/gameplay tablolarını yüklüyordu. Aynı yorumlayıcıda importlar, çıplak Server ve Vitals hazırlandıktan sonra başlayan **soğuk optional fire kurulumunun izlenen Python tahsisi** 1.000.191 bayttan 44.485 bayta indi. Önce her iki büyük veri cache'i yüklendi; son sürümde ikisi de yüklenmedi. Yerine 29.873 baytlık ortak `fire_fluids.bin` okunur: blok durumu başına bir byte kuru/su/lav ve sekiz yükseklik kodunu taşır. Aktif body sorgusunda property sözlüğü oluşturulmaz. Bu bir toplam işlem RAM'i veya genel sunucu hız kıyası değildir.

Asıl kaynakta `python tools/benchmark_fire_memory.py --count 1000` soğuk kurulum için 44.485 bayt, ortak fire verileri önceden yüklenmiş boş modül/context/callback'leri için 6.888 bayt gösterdi. Yalnız 1.000 başlangıç `_Burn` nesnesi ve onları tutan liste 49.056 bayt; `sys.getsizeof` bir kayıt için 40 bayttır. Yanmayan oyuncuya/native living kaydına yeni alan eklenmez. Record ölçümü actor/harita/kuyruk/aktif tick int'leri, shared veri/kurulum, socket ve RSS'yi içermez; tam yanan varlık maliyeti veya 1.000 oyuncu kapasitesi değildir.

`python tools/benchmark_memory.py --count 1000 --radius 8`, import sonrası çıplak sunucu ve bir instance için 489.120 bayt, 1.000 sahte bekleyen bağlantı için ek 1.396.856 bayt, 1.000 görüş takipçisi için ek 120.856 bayt gösterdi. Bu **tracemalloc ile izlenen Python tahsisidir**; modüllerin kurulumu, gerçek ağ tamponları ve toplam işlem RAM'i dışarıdadır. Gerçek oyuncu kapasitesi ölçülmez.

Mevcut generator, blok deposu, section kodlama ve packet ID dosyaları önceki aşamayla byte düzeyinde aynıdır; block-count sonrası fluid-count short korunur. Yeni global tick/thread yoktur; deadline worker yalnız yanan aktör varken yaşar. Flame projectile entegrasyonu, ateş/lav bloğuyla temas ve güneşten tutuşma, ateşin bloklara yayılması, kalan silah/yaratık/mermi mekanikleri, tam player travel ve GUI doğrulaması açık işlerdir.

## Flame okları ve Python 3.15 ölçümü

15 Kasım 2026 tarihinde asıl proje klasöründe CPython 3.15.2 ile 998 test 197,511 saniyede geçti. Dokuz yeni TCP senaryosu arasında alıcıya giden ham metadata, su üzerinden atış, kalkan, zırh kırılması, ölüm ganimeti ve kuru blokların aydınlatılması var. On bir demo profili geçici yerel portlarda açılıp kapandı. Survival profilinde yapılandırma, chunk aktarımı, hareket ve sohbet de sınandı. Gerçek Minecraft istemcisindeki görsel kontrol açık.

`python tools/benchmark_memory.py --count 1000 --radius 8` sunucu ve bir dünya için 489.120 bayt, 1.000 bekleyen sahte bağlantı için ek 1.396.856 bayt ve 1.000 görüş takipçisi için ek 120.856 bayt ölçtü. Bunlar import sonrasında tracemalloc tarafından izlenen Python tahsisleridir. Toplam işlem belleği ile gerçek bağlantı ve oyuncu yükü bu ölçümün dışında kalır.

`python tools/benchmark_projectiles.py --count 1000` ile tek ok kaydının sığ boyutu 320 bayttı. Başlangıçtaki 1.000 kayıt, UUID’leri ve bunları tutan liste için izlenen toplam tahsis 549.620 bayttı. Ateş durumu okun paylaşılan metadata değerini ve mevcut uçuş yaşını kullanır.

`python tools/benchmark_terrain.py --count 40 --layout biomes` ile seed 42 için 40 chunk üretiminde medyan 2,818 ms, yüzde 95 değeri 4,658 ms oldu. Section kodlama medyanı 0,203 ms, zlib seviye 1 sıkıştırma medyanı 0,032 ms idi. Bu tek koşuda dünya chunk önbelleği devre dışıydı. Generator’ın sınırlı örnekleme önbelleği ısınabiliyordu.

## Orta tuşla blok ve varlık seçimi

CPython 3.15.2 ile asıl proje klasöründeki 1009 unittest ve TCP testi 187,555 saniyede geçti. Bu aşama beş veri ve envanter testi ile altı TCP senaryosu ekledi. On bir demo profili de geçici yerel portlarda açılıp kapandı. Gerçek Minecraft arayüzünde orta tuş kontrolü ayrıca yapılmalı.

26.1 JAR dosyasının SHA-256 özeti `bc6194c61566b587f196090d730698f2191170f7580adb143e4ff839939d3840`. Java doğrulaması kayıtlı blok varlığı bulunmayan bir dünya okuyucusuyla 29.873 durumu iki veri seçeneğinde çalıştırdı. Python testindeki sonuç dizisi bu 59.746 sonucun sayısını, eşya kimliğini ve blok durumu özelliklerini denetler. Mevcut durum tablosuna eklenen dosya 205 aralık ve özellik değerleriyle 2.735 bayt. Canlı varlık seçim tablosu 310 bayt. Bunlar disk üzerindeki veri boyutlarıdır.

`python tools/benchmark_memory.py --count 1000 --radius 8` çıplak sunucu ve bir dünya için 489.120 bayt, 1.000 sahte bekleyen bağlantı için ek 1.396.856 bayt ve 1.000 görüş takipçisi için ek 120.856 bayt gösterdi. Tracemalloc bu deneyde import sonrası Python tahsislerini izler. Toplam işlem RAM’i ve gerçek oyuncu kapasitesi ölçümün dışında kalır.

## Doğurma yumurtaları ve kaynak sıvı hedefleme

15 Kasım 2026 tarihinde CPython 3.15.2 ile asıl proje klasöründe 1027 test 195,831 saniyede geçti. On sekiz yeni test, yumurta tüketimi, iki el, kaynak sıvı, outline engeli, çarpışma yüksekliği, doğma iptali, kapasite, kaldırma ve zombi saldırısını kapsar. On dört demo profili geçici localhost portlarında açılıp kapandı. Envanter ve varlık modülleri açık profillerde gerçek istemci paketiyle zombi yumurtası kullanıldı.

87 yumurtanın tür, temel can ve Barışçıl uygunluk kayıtları 783 baytlık dosyada tutulur. Kaynak sıvı hedefleme için 622 paylaşılan outline farkı, 29.873 durumun 16 bit indeksleriyle 113.024 bayttır. Outline dosyası ilk sıvı hedeflemesinde yüklenir. Bunlar dosya boyutlarıdır.

`ExportSpawnEggs.java` gerçek 26.1 JAR özetini kontrol eder, kayıtları yükler ve item bileşenlerini bağlar. 29.873 statik outline sonucu ile 262 konuma bağlı offset örneği fixture karşılaştırmasına girer. Dünya okuyucusu komşuları hava, blok varlıklarını boş sağlar. Komşuya bağlı özel şekiller ve yaratık doğmasının bütün başlangıç çeşitleri bu deneyin dışında kalır. Minecraft GUI kontrolü henüz yapılmadı.

`python tools/benchmark_memory.py --count 1000 --radius 8` import sonrası çıplak sunucu ve bir dünya için 489.120 bayt, 1.000 sahte bekleyen bağlantı için ek 1.396.856 bayt ve 1.000 görüş takipçisi için ek 120.856 bayt ölçtü. Tracemalloc ile izlenen Python tahsisleri toplam işlem RAM’ini veya gerçek oyuncu kapasitesini göstermez.

## Canlıya sağ tıklama, yavru boyutları ve büyüme

17 Kasım 2026 tarihinde asıl proje klasöründe CPython 3.15.2 ile 1045 unittest ve TCP testi 176,729 saniyede geçti. On sekiz yeni test, sağ tıklama paketini, el ve konum bilgisini, yavru metadata’sını, tüketimi, büyümeyi, iptali ve görünürlük değişimlerini sınar. Bekleyen yayın sırasında büyüme ve iptal edilen büyüme yayınının yeniden denenmesi de denetlendi.

On dört demo profili geçici localhost portlarında açılıp kapandı. Envanter ve canlı sağlayıcısı bulunan profillerde gerçek ağ paketiyle yavru zombi ve domuz oluşturuldu. Açık olan fizik ve saldırı bileşenleri yavruyu da izledi. Büyüme son tarihinin modül kapanırken temizlendiği doğrulandı. Gerçek Minecraft GUI kontrolü henüz yapılmadı.

Native veri çıkarımı 42 türün boyut, göz yüksekliği ve metadata alanını derler. Kontrollü Entity/Mob alanlarıyla boyut yöntemi çalıştırılır. Biyom gerektiren zombi köylünün native sabit boyutu doğrudan okunur. Bu kontrol çalışan dünya, kalıtım veya tam native yaratık simülasyonu kapsamaz. Gezgin tüccar gibi yavru oluşturma yöntemi doğrudan boş sonuç veren türlerin yöntem gövdeleri de denetlenir. JAR, kaynak, exporter ve çıktı SHA-256 özetleri `baby_entities.json` içinde tutulur.

Büyüme bileşeni yalnız yaş alabilen yavrular için kayıt ve son tarih tutar. Yüklenmiş izleyici varken geçen monotonik süreyi nominal 20 dakika olarak sayar. Görünür chunk alanından çıkışta durur, yeniden yüklenince kalan süreyi tamamlar. Bu, framework’ün ACK ile yüklenen chunk politikasıdır. Boş kurulumda bu bileşenin çalışan arka plan görevi yoktur.

`python tools/benchmark_memory.py --count 1000 --radius 8` import sonrası çıplak sunucu ve bir dünya için 489.120 bayt, 1.000 sahte bekleyen bağlantı için ek 1.396.856 bayt ve 1.000 görüş takipçisi için ek 120.856 bayt ölçtü. Bunlar tracemalloc tarafından izlenen Python tahsisleridir. Toplam işlem RAM’i ve gerçek oyuncu kapasitesi bu ölçümün dışında kalır.

## Besleme, çiftleşme ve haftalık sürüm düzeni

19 Kasım 2026 tarihinde asıl proje klasöründe CPython 3.15.2 ile 1062 unittest ve TCP testi 376,200 saniyede geçti. Bu aşamadaki 17 yeni test, uygun yem ve iki el, Creative/Survival tüketimi, yavru büyümesini hızlandırma ve ek bekleme, eş arama ve fizik üzerinden yaklaşma, yavru oluşturma ve tek XP küresini sınar. İptal, bekleyen kancada iki oyuncunun beslemesi, modül kaldırma, başarısız davranış bağlantısı, hasarla hazır durumun temizlenmesi ve dolu XP havuzunda sınırlı teslim de kapsanır.

On dört CLI profili ve bağımsız survival örneği geçici yerel portlarda doğrulandı. Envanter ve canlı sağlayıcısı bulunan profillerde ağ üzerinden yumurta kullanımı, yavru besleme ve iki yetişkinden yavru oluşturma çalıştırıldı. Sağlık, AI ve fizik kapalı seçenekler de ayrı profillerde sınandı. Bütün listener, bağlantı ve sunucu görevleri kapandı. Hayvan, ödül ve büyüme kuyrukları temizlendi. Survival örneğinde sağlayıcıların tanımlanmadan kullanıldığı kurulum sırası düzeltildi. Gerçek Minecraft GUI kontrolü henüz yapılmadı.

`ExportFarmMath.java` gerçek 26.1 kaydından beş türün hız, can, basamak ve sıçrama niteliklerini ve gerçek AgeableMob besleme yönteminden 12 yuvarlama örneğini üretir. Testler bu nitelikleri ve besleme sonuçlarını karşılaştırır. Yem ve klasik domuz yeme sesi kayıtları sabitlenmiş JAR içinden alınır. Animal/BreedGoal sabitleri bytecode üzerinden incelenir. JAR, sınıf, kaynak, exporter ve çıktı özetleri saklanır. Bu karşılaştırma tam native dünya/AI veya kalıtım oracle’ı değildir.

`python tools/benchmark_farm_memory.py --count 1000`, importlar ve sunucu/envanter/canlı/büyüme sağlayıcıları hazırlandıktan sonra soğuk hayvan politikası için 21954 bayt, ortak verileri yüklenmiş boş politika için 13640 bayt izledi. Boş kurulumda hayvan ve ödül worker’ı yoktu. Yalnız 1.000 başlangıç hazır-hayvan kaydı ve bunları tutan liste 96856 bayt tuttu. Kayıt başına sığ boyut 88 bayt. Aktörler, harita/kuyruk girdileri, yol bulma, etkin sayaçlar ve ağ bu kayıt ölçümünün dışındadır. Varsayılan aktif hayvan sınırı 64’tür; bu deney 1.000 hayvan kapasitesi iddiası değildir.

`python tools/benchmark_memory.py --count 1000 --radius 8`, çıplak sunucu ve bir dünya için 489120 bayt, 1.000 sahte bekleyen bağlantı için ek 1396856 bayt ve 1.000 görüş takipçisi için ek 120856 bayt gösterdi. Bunlar tracemalloc tarafından izlenen Python tahsisleridir. Toplam işlem RAM’i ve gerçek oyuncu kapasitesi bu ölçümlerin dışında kalır.

Generator, blok deposu, section kodlama ve packet ID dosyaları önceki aşamayla byte düzeyinde aynıdır. Blok sayısından sonraki fluid-count short korunur. Çekirdeğe görev, genel tick, thread veya paket bağımlılığı eklenmedi. Codec envanteri 115/257 olarak kalır; oyun tamamlanma oranı değildir.

GitHub kaynağı BestMarker/voidmc olarak bağlandı. Mevcut geliştirme sürümü 0.2.0’dır. Pazar 20.00 (Europe/Istanbul) haftalık toplu commit görevi kuruldu. Özellik başına sürüm artırılmaz. Haftalık 0.x yayını ve 1.0 kanıt ölçütleri RELEASE_POLICY.md içindedir. Bu çalışma henüz GitHub’a gönderilmiş bir commit veya yeni sürüm etiketi değildir.

## Yetişkin çiftlik hayvanlarının ölüm ganimeti

19 Kasım 2026 tarihinde asıl proje klasöründe CPython 3.15.2 ile 1085 unittest ve TCP testi 315,057 saniyede geçti. Bu aşama 23 test ekledi: üç veri/matematik testi, 15 model/ödül işlemi testi ve beş gerçek yerel TCP senaryosu. Önceki zombi, ateş, yay, çiftleşme ve envanter testleri tam discovery kapsamındadır.

Yeni testler beş türün et/deri/tüy ve varsayılan yününü, Looting 255 ile yığın bölmeyi, pişmiş eti, yavru guard’ını, son oyuncu hasarının beş saniyelik kredisini, NPC/çevre ölümü ayrımını, iptal/XP değişimini, tam havuzda cesetten bağımsız teslimi, geç yayın iptalini ve modül kaldırmayı sınar. TCP senaryoları gerçek saldırıdan ham item metadata’sı ve XP paketine, oradan survival envanterine toplamaya gider. Başka instance’ın ganimeti izleyiciye gönderilmez.

On sekiz CLI profili ve bağımsız survival örneği geçici yerel portlarda açılıp kapandı. Yeni no-animal-loot, no-items, no-experience ve iki ödül sağlayıcısının da kapalı olduğu seçenekler bu kapsamdadır. Uygun profillerde ölüm API’siyle domuz öldürülüp ganimet sağlayıcısının çalışması kontrol edildi. Ham saldırı paketi beş TCP unittest senaryosundadır. Bütün listener, bağlantı ve sunucu görevleri, büyüme/çiftleşme ve ganimet kuyrukları temizlendi. Gerçek Minecraft GUI kontrolü henüz yapılmadı.

`ExportAnimalLootMath.java`, sabitlenmiş 26.1 JAR içinde gerçek EnchantedCountIncreaseFunction’ı Looting 0/1/2/3/255 ve kontrollü float girdileriyle 60 kez çalıştırır. Sıfırdan başlayan ItemStack’in yeniden büyümesi de bu kontrolün içindedir. Gerçek UniformGenerator’ın sekiz dahilî aralık örneği, Animal’ın üç XP sonucu ve yavrunun loot/XP reddi de çalıştırılır. Native alanları kontrollü sağlanan bir inek kullanılır. Bu tam dünya, gamerule veya LootTable değerlendirmesi ve Java/Python seed dizisi eşitliği iddiası değildir. Loot tabloları ve dört fırın tarifi doğrudan JAR’dan doğrulanarak derlenir. JAR, kaynak, prob ve çıktı özetleri veride tutulur.

AnimalLootModule ve ZombieLootModule ortak sınırlı ölüm ödülü altyapısını kullanır. Doğrudan kaynak bildirimi, normal oku oyuncunun elindeki Fire Aspect kılıcından ayırır. NPC hasarı oyuncu öldürme kredisi üretmez. Bu iki düzeltme zombi politikası için de test edildi. Yeni entity alanı veya hasar bildirimi nesnesi eklenmedi; genişletilmiş abonelik yalnız bir tuple taşır. Politika başına mevcut giriş/byte limitleri ve tek gecikmeli teslim kuyruğu korunur.

`python tools/benchmark_animal_loot_memory.py`, sunucu ve envanter/canlı/item/vitals/XP sağlayıcıları hazırlandıktan sonra soğuk modül için 17326 bayt, ortak verileri yüklenmiş boş modül için 10104 bayt izledi. Boş kurulumda eklenen görev sayısı sıfırdı. Etkin hayvanlar, kredi haritası, bekleyen ganimet, gerçek ağ ve RSS bu kapsamın dışındadır. Derlenmiş animal_loot.json dosyası 3.479 bayttır; dosya boyutu runtime bellek tüketimi değildir.

`python tools/benchmark_memory.py --count 1000 --radius 8`, çıplak sunucu ve bir dünya için 489120 bayt, 1.000 sahte bekleyen bağlantı için ek 1396856 bayt ve 1.000 görüş takipçisi için ek 120856 bayt gösterdi. Bunlar tracemalloc tarafından izlenen Python tahsisleridir; toplam işlem RAM’i ve gerçek oyuncu kapasitesi değildir.

Generator, blok deposu, section kodlama ve packet ID dosyaları önceki aşamayla byte düzeyinde aynıdır. Blok sayısından sonraki fluid-count short korunur. Codec sayısı 115/257 olarak kalır. Sürüm 0.2.0’dır; özellik başına commit veya sürüm etiketi oluşturulmadı. Haftalık yayın politikası korunur. Koyun rengi/kırkılması, sağma, yeme yönelme, diğer türlerin özel ganimetleri ve GUI doğrulaması açık işlerdir.

## Sağma, kırkma ve sparse koyun durumu

19 Kasım 2026 tarihinde asıl proje klasöründe CPython 3.15.2 ile 1106 unittest ve TCP testi 194,716 saniyede geçti. Yeni 21 testin ikisi veri/plan, ikisi metadata/model, 17’si gerçek yerel TCP kullanır. Süt/çorba, iki el, Creative ve dolu envanter, tek/çok kap, ayrı yün entity’leri, renk/kırkılma, makas aşınması ve kırılması, Unbreaking, iki oyuncunun aynı koyun üzerindeki yarışı, iptal, geç yayın kesilmesi, geç katılım, güncel metadata ve kaldırma denetlendi. Koyun ölüm ganimetinin kırkılmış duruma uyması ve yavru zombinin 12 XP’si de ağ üzerinden sınandı.

On dokuz CLI profili ve bağımsız survival örneği geçici loopback portlarında açılıp kapandı. Uygun profillerde sağ tıklama paketiyle inekten süt alındı ve sunucudan kırmızı yapılan koyun kırkıldı. Eşya sağlayıcısı kapalı profilde kırkma kaynak harcamadan reddedilirken süt envantere yerleşti. Yeni no-animal-products seçeneği de sınandı. Listener, bağlantı ve sunucu görevleri, ürün pending/state haritaları, metadata abonelikleri, çiftleşme/büyüme/ganimet kuyrukları kapandı. Gerçek Minecraft GUI kontrolü henüz yapılmadı.

`ExportAnimalProducts.java`, gerçek ItemUtils.createFilledResult’ı 16 kombinasyonda çalıştırır. Kontrollü inventory add/contains/drop uçları, native boş kap tüketimi, Creative tekrar eklememe ve taşma dalını ayrı ayrı gözler. Gerçek Sheep renk/kırkılma/getter ve readyForShearing yöntemleri 64 durumda sınanır. Native metadata key 18 ve byte serializer 0, 16 renk, makasın temel dayanıklılığı ve ses kayıtları da okunur. Ekipman slotları boş ve taban XP girdisi 5 olan kontrollü Zombie, yetişkin 5/yavru 12 sonucunu üretir; Monster’ın XP izni yaşla kapanmaz. Bu bir native dünya, gerçek Inventory.add yerleştirme algoritması, otlama veya tam etkileşim oracle’ı değildir. Aynı sürüm JAR/sınıf/kaynak/prob/çıktı SHA-256 değerleri derlenmiş veride tutulur. Java yalnız geliştirme doğrulamasında gerekir.

Yeni isteğe bağlı AnimalProductsModule zamanlayıcı veya dünya tick’i kurmaz. Varsayılan dışındaki koyunlar tek küçük int ile sınırlı haritada tutulur. 32 metadata tuple’ı ve immutable ürün/yün stack’leri modül içinde paylaşılır. LivingEntity ve izleyici kayıtlarının alanları değişmedi. Metadata abonelik listesi yalnız sağlayıcı varken ayrılır. Varsayılan dışındaki koyun sayısı varsayılan 1.024, bekleyen oyuncu işlemi 64 ile sınırlıdır. Drop kapasitesi ayrılmadan kaynak tüketilmez.

`python tools/benchmark_animal_products_memory.py --count 1000`, sunucu/dünya/envanter/canlı sağlayıcıları hazırlandıktan sonra soğuk ürün modülü için 28159 bayt, ortak verileri yüklenmiş boş modül için 12112 bayt izledi. Önceden oluşturulmuş 1.000 koyunu turuncuya çevirmenin izlenen ek tahsisi 36888 bayt; hepsini varsayılana döndürünce 32 bayt kaldı. Ek boş görev sıfırdı. Aktörlerin kendileri/liste, izleyiciler, aktif sağma/kırkma ve düşen eşya, ağ tamponları ve RSS bu kapsamın dışındadır. Bu tüm koyun maliyeti veya 1.000 oyuncu kapasitesi değildir.

`python tools/benchmark_memory.py --count 1000 --radius 8`, çıplak sunucu ve bir dünya için 489120 bayt, 1.000 sahte bekleyen bağlantı için ek 1396856 bayt ve 1.000 görüş takipçisi için ek 120856 bayt gösterdi. Bunlar tracemalloc tarafından izlenen Python tahsisleridir; toplam işlem RAM’i veya gerçek oyuncu kapasitesi değildir.

Generator, blok deposu, section kodlama ve packet ID dosyaları önceki aşamayla byte düzeyinde aynıdır. Blok sayısından sonraki fluid-count short korunur. Codec sayısı 115/257, geliştirme sürümü 0.2.0 olarak kaldı. Özellik için commit, push veya sürüm etiketi oluşturulmadı; haftalık yayın politikası korunur. Doğal otlama/yün uzaması, kullanıcı boyası, renk kalıtımı, brown mooshroom özel çorbası/dönüşümleri ve GUI doğrulaması açık işlerdir.


## Koyun boyama, otlama ve yün uzaması

19 Kasım 2026 tarihinde asıl proje klasöründe CPython 3.15.2 ile 1131 unittest ve TCP testi 216.239 saniyede geçti. Yeni 25 test; 128 native boya kombinasyonunu gerçek TCP etkileşimiyle, iki eli, iptali, kapasiteyi, sağma sesinin diğer izleyiciye aktarımını, boya–kırkma–otlama–yeniden kırkma çevrimini, dört yenilebilir bitkiyi ve karlı çim efektini kapsar. Blok koruma ile bütün öğünü iptal etme ayrı sınandı. Güncel konuma taşınmış koyun, kancada değişmiş yiyecek, view/unload, fizik ile chunk sınırı geçişi, durmuşken yavruya geçiş, yeniden girilen büyüme bildirimi, kapasite hatasından devam ve geç ağ iptalinin aynı büyümeyi iki kez vermemesi de denetlendi. İlk tam koşuda bulunan büyüme yayını iptalinde yaş kaydının erken silinmesi düzeltildi; mevcut yeniden deneme testi ve zorlanmış büyüme beklemesini koruyan yeni regresyon testi geçti. Uygulamanın bildirim içinde kaldırdığı kaydın eski beklemeyle tekrar oluşturulmaması da sınandı.

Yirmi CLI profili ve bağımsız survival örneği geçici loopback portlarında açılıp kapandı. Uygun profillerde gerçek sağ tıklama paketleriyle süt alındı, koyun boyanıp kırkıldı, ardından seçilmiş koyun otlayarak aynı renk yününü geri kazandı. Doğurma yumurtasının demo koyununu otlama politikasına bağlaması ve no-grazing seçeneği sınandı. Bağımsız survival örneği ayrıca gerçek sağ tıklama paketleriyle iki koyunu besleyip çiftleştirdi; yavrunun büyüme ve otlama sağlayıcılarına bağlanması doğrulandı. Kapanışta listener, bağlantılar, sunucu görevleri, otlama kayıtları/kuyruğu ve hücre aboneliği temizlendi. Gerçek Minecraft GUI kontrolü yapılmadı.

`ExportSheepGrazing.java`, sabit SHA-256 değerli 26.1 JAR'ından gerçek GoalSelector/EatBlockGoal ve Sheep.ate yöntemlerini kontrollü dünya, navigation, RNG ve gamerule uçlarıyla çalıştırır. Yetişkin/yavru, yiyecek yok/bitki/çim/karlı çim ve mobGriefing kombinasyonları 16 iz üretir. Her ikinci sunucu adımındaki AI fırsatı, 34. frame'de tüketim (1,7s), animasyon sayacının 38. frame'de sıfırlanması ve 40. frame'deki çevrim sonu görülür. Dört native edible_for_sheep block state'i ve iki çim state'i çıkarılır. Gerçek Player.interactOn, ItemStack ve DyeItem; 16 renk, kırkılma, yavru ve Creative eksenlerinde 128 vaka üretir. Bu kontrollü etkileşim ucu gerçek Inventory.add algoritması veya bütün native dünya/goal rekabeti değildir. Toplam 171 çıktı satırı, prob ve sekiz sınıf/tag kaynağının SHA-256 değerleri fixture ve derlenmiş veride tutulur. Java yalnız geliştirmede gerekir.

Yeni otlama bileşeni varsayılan 128 açıkça seçilmiş koyunla sınırlıdır. Nominal 0,1s aralıkta 1/500 yetişkin ve 1/25 yavru olasılığının geometrik bekleyişi tek son tarihe indirgenir. Bu aynı dağılımdır; aynı native RNG dizisi/seed eşitliği değildir. Native tam goal seçimi, gezinme ve yeme yönelme uygulanmış sayılmaz. Boşta veya yalnız yüklenmemiş koyunlar varken worker yoktur; her aktöre task veya global tick eklenmez. Aynı hücrede hareket set ayırmaz. LivingEntity ve izleyici kayıtlarının alanları değişmedi. `EntityBabyChangedEvent` kesinleşmiş bildirimi ve yaş kaydı kimlik koruması, olay içinden tekrar yavru yapmanın yeni büyüme kaydını korur.

`python tools/benchmark_sheep_grazing_memory.py --count 1000`, sunucu/dünya/envanter/canlı/ürün/büyüme sağlayıcıları hazır ve ortak koyun verisi yüklüyken boş otlama modülü için 13104 bayt izledi. Önceden oluşturulmuş 1.000 yetişkin koyunun ACK'li izleyicisiz, duraklatılmış otlama kayıtları ek 196888 bayt tuttu; forget sonrası 32 bayt kaldı. Ek boş görev sıfırdı. Bu ölçüm koyun nesneleri/liste, çalışan son tarihler, yavru yaşı, fizik, aktif öğünler, ağ veya RSS içermez; toplam koyun maliyeti veya oyuncu kapasitesi değildir.

Ürün bellek ölçümü yeni ortak boya/otlama verisiyle soğuk modülde 33728 bayt, ısınmış boş modülde 12112 bayt gösterdi. Önceden oluşturulmuş 1.000 koyunun renk haritası 36888 bayt; varsayılana dönüş sonrası 32 bayt kaldı. Kapsam önceki ürün ölçümüyle aynıdır. Çıplak sunucu ölçümünde server+instance 489120 bayt, 1.000 sahte bekleyen bağlantı ek 1396856 bayt ve 1.000 görüş takipçisi ek 120856 bayttır. Hepsi tracemalloc tarafından izlenen Python tahsisidir; toplam işlem RAM'i veya gerçek oyuncu kapasitesi değildir.

Mevcut generator, blok deposu, section kodlama ve packet ID dosyaları önceki aşamayla byte düzeyinde aynıdır. Blok sayısından sonraki fluid-count short korunur. Codec sayısı 115/257, geliştirme sürümü 0.2.0 olarak kaldı. Özellik için commit, push veya sürüm etiketi oluşturulmadı; Pazar 20.00 haftalık yayın politikası korunur. Renk kalıtımı, yeme yönelme/gezinme, doğal pasif doğma, özel mooshroom davranışları, kalan protokoller ve bu etkileşimlerin GUI doğrulaması açık işlerdir.

İlk görsel giriş kontrolünde kurulu Minecraft Java 26.1 vanilla istemcisi geçici yerel portta 775 handshake, offline login, configuration ve play'e geçti. Beş chunk görüş mesafesinde dokuz görünüm onayı ve beş kabul edilmiş konum bildirimi gözlendi. Seed 42 gölü, kumsal, huş ağaçları, ışık, hotbar ve görünür demo zombisi ekranda çizildi. Varsayılan doğma noktasının gölün üstünde olduğu da bu kontrolde görüldü. İstemci menüden ayrıldıktan sonra listener, bağlantı ve sunucu görevleri kapandı.


## Kuru doğma noktası ve arazi kontrolü

19 Kasım 2026'da kurulu Minecraft Java 26.1 vanilla istemcisi geçici portta 775 protokolüyle giriş yaptı. Seed 42 gölü, kumsal, huş ağaçları, yüzey ışığı, Creative hotbar ve demo zombisi ekranda göründü. Oyuncu ve ilk zombi göl kıyısı yerine suya bakan sığ bölümde başlamıştı. Kuru zemin araması eklendi. Seed 42 için başlangıç `(0.5, 64, -11.5)` ve ilk zombi `(0.5, 63, -8.5)` olarak seçilir. Güncel konum ve chunk yayını TCP üzerinden doğrulandı. Yeni doğma konumunun, su akışının ve survival etkileşimlerinin görsel doğrulaması sonraya bırakıldı. Geçici GUI test sunucusu temiz kapandı.

Asıl proje klasöründe CPython 3.15.2 ile 1.134 test 211,665 saniyede geçti. Üç yeni test seed 42 için chunk üretmeden kuru zemin aramasını, zombi konumunda sıvı engelini ve ilk teleport ile chunk merkezini doğruladı. Yirmi CLI profili ve bağımsız survival örneği yerel portlarda açılıp kapandı. Başlangıç zemini denetlendi. Envanter ve canlı sağlayıcıları birlikte açık profillerde demo zombisinin kuru konumu da sınandı.

Windows ve CPython 3.15.2'de 0–255 seed örnekleminde, varsayılan 64 blokluk arama 256/256 kuru nokta buldu. Ortanca 0,071 ms, yüzde 95'lik dilim 1,57 ms, ölçülen en uzun süre 2,686 ms. Ölçüm yalnız açılıştaki skaler aramayı kapsar. Seyrek örneklenen kıyılar veya büyük sular için arama `None` döndürebilir. Örnekler önceki konumu yedek olarak kullanır.

`python tools/benchmark_terrain.py --count 64 --seed 42` ardışık bölüm üretiminde 2,037 ms ortanca ve 2,641 ms yüzde 95 değeri verdi. Bölüm kodlamasının ortancası 0,134 ms, zlib seviye 1 sıkıştırmanın ortancası 0,015 ms. Ölçüm hazır tutulmuş ağ çerçeveleri yerine yeni chunk'ların üretimini, kodlanmasını ve sıkıştırılmasını kapsar. Chunk section blok ve fluid count alanları korunur. 26.1 packet tablosunda 257 giriş için 115 codec kayıtlıdır.

`python tools/benchmark_memory.py --count 1000 --radius 8` ile tutulan Python tahsisleri çıplak sunucu ve tek instance için 489120 bayt, 1.000 bekleyen mock bağlantı için ek 1396856 bayt ve 1.000 görüş takipçisi için ek 120856 bayt ölçüldü. Toplam süreç RAM'i ve oyuncu kapasitesi ayrı ölçümler gerektirir.


## Doğal çiftlik hayvanları

CPython 3.15.2 ile asıl proje klasöründe 1.153 test 237,308 saniyede geçti. 19 yeni test yerel 26.1 verisi, ham ışığın alt sınırı, biyom ağırlıklarının korunması, çarpışma, onaylı chunk, iki aşamalı hazırlık, kapasite, geç katılım, dünya kaldırma ve temiz kapanışı kapsar. TCP testinde doğal pembe koyun ilk ve sonradan katılan istemcide pembe göründü. Kırkma pembe yün verdi. Aktivasyon sınırı dolduğunda doğma paketi veya yarım hayvan kaydı oluşmadı.

Geçici yerel portlarda 23 CLI seçenek profili, otomatik Landscape denemesi ve bağımsız survival örneği geçti. Otomatik denemelerde seed 42 arazisinde TCP istemcilerinin chunk onaylarından sonra doğal domuz doğma paketleri alındı. Tekrar edilebilir RNG dizisi kullanıldı. İlk otomatik kontrolde test okuyucusu sıfır hız bekliyordu. Hareketli varlığın lpVec3 alanını okuyacak biçimde güncellendikten sonra iki otomatik deneme de geçti. Minecraft GUI kontrolü daha sonraki bir oturuma bırakıldı.

Geliştirme aracı, sabit SHA-256 değerli kurulu 26.1 arşivinde gerçek `SpawnPlacements` ve `SheepColorSpawnRules` çağrılarını kontrollü zemin, ışık, iklim ve RNG girdileriyle çalıştırdı. 240 yerleşim vakası ve 300 ilk renk çekilişi ölçüldü. Ortak renk dalında son iki çekiliş de sınandı. Desteklenen beş tür aynı 29.873 durumluk boş hücre bit tablosunu verdi. Tablo 3.735 bayttır. Derlenen biyom verisi 27 biyomu kapsar. Java yalnız veri üretiminde kullanılır.

Varsayılan bütçe bileşen genelinde 16 otomatik hayvan, dünya başına kategoride 10 yaşayan hayvan ve 4 bekleyen adaydır. Bir turda üç sürü için, sürü başına en fazla sekiz aday sorgulanır. İki saniye arayla çalışan görev kapasite dolunca veya uygun oyuncu kalmayınca durur. Ham ışık ve yükseklik mevcut dünya sağlayıcılarından gelir. Bu değişiklik arazi üretim döngüsüne girmez. Section blok ve fluid count alanları korunur.

`python tools/benchmark_passive_memory.py` sonucunda, önceden kurulmuş dünya, canlı ve ışık sağlayıcılarının üstüne eklenen boş modül 85.366 bayt (ilk ortak veri yüklemesi) ve 11.488 bayt (ortak veri hazırken) Python tahsisi tuttu. Oyuncu ve hayvan yokken ek görev sayısı sıfırdı. Çekirdek `--count 1000 --radius 8` ölçümü tek dünya için 489.120 bayt, bekleyen mock bağlantılar için ek 1.396.856 bayt ve görüş takipçileri için ek 120.856 bayt gösterdi. Bunlar tracemalloc farklarıdır. Toplam süreç RAM'i ve oyuncu kapasitesi bu ölçümlerin kapsamı dışındadır.

## Çiftlik hayvanlarının görünümü

Sabit SHA-256 değerli 26.1 arşiviyle gerçek `SynchedEntityData.DataValue` yazma ve okuma yolunda dokuz görünüm sınandı. `VariantUtils.selectVariantToSpawn` ile dokuz iklim seçimi ve üç türün kendi `getBreedOffspring` çağrısıyla 54 ebeveyn seçimi denendi. `DyeColor.getMixedColor` ile 256 sıralı renk çiftinin iki rastgele seçim dalı sınandı. 18 sıralı çiftte tarif kullanıldı. Boya karışımı tablosu 256 bayt tutar.

Windows ve CPython 3.15.2 ile `python tools/benchmark_farm_variants_memory.py --count 1000` çalıştırıldı. Dünya, canlı sağlayıcısı ve 1.000 domuz ölçüme başlamadan önce hazırdı. Görünüm modülü ilk kurulumda 17.756 bayt, ortak veriler hazırken 9.784 bayt Python tahsisi tuttu. Tüm hayvanlar soğuk görünüme alınınca ek 36.920 bayt ölçüldü. Ilıman görünüm her hayvan için ortak varsayılanı kullanır. Modül boşta görev açmadı. Ölçüm tracemalloc farkını kapsar. Süreç RAM'i ve gerçek oyuncu kapasitesi için ayrı ölçüm gerekir.

`python tools/benchmark_memory.py --count 1000 --radius 8` tek instance için 489.120 bayt, sahte bekleyen bağlantılar için ek 1.396.856 bayt ve görüş takipçileri için ek 120.856 bayt Python tahsisi ölçtü. Görünüm sağlayıcısı bu çekirdek denemesinde kurulmaz.

Asıl proje klasöründe CPython 3.15.2 ile 1.166 test 251,830 saniyede geçti. 13 yeni test iklim seçimini, kalıtımı, paket baytlarını, geç katılımı, kapasite ve iptal senaryolarını kapsar. 24 CLI profili, otomatik Landscape sürüsü ve bağımsız survival örneği geçici portlarda doğrulandı. CLI denemeleri sıcak görünüm ve yumurtadan kalıtımı kontrol etti. Survival örneğinde kırmızı ve beyaz koyunun yavrusu pembe yünle yayımlandı. Minecraft GUI doğrulaması ertelendi.

## Canlı biyom ve savan

26.1'in gerçek PLAY kodlayıcısı `chunk_biomes` paketinin 0x0D kimliğini ve
negatif chunk koordinatlarının sırasını doğruladı. Java örneği tek değerli,
2 bit yerel ve 7 bit doğrudan biyom paletlerini üretip geri okudu. Python
çıktısı aynı baytları verdi. Akan chunk'ın onayından önce ve sonra ayrı
TCP kontrolü yapıldı. Gecikmiş gönderim güncel veriyi yazdı. Alıcılar aynı
dünyada ve onaylı görüş alanı içinde kaldı. Işık açıkken
bir kaynak su bloğunun bölümdeki block ve fluid count değerlerinin ikisi de
bir olarak okundu.

Windows ve CPython 3.15.2 ile `python tools/benchmark_terrain.py --count 256 --seed 42`
üçer kez dönüşümlü çalıştırıldı. Önceki kaynakta üretim ortancaları
1,939–1,962 ms, yeni kaynakta 1,952–1,994 ms aralığındaydı. Yeni yüzde 95
değerleri 2,297–2,477 ms aralığındaydı. Yeni bölüm kodlama ortancaları
0,131–0,133 ms. Deneme doğrudan generator ve encoder kullanır. Sıkıştırma
ayrı ölçülür. Işık hesabı, ağ ve istemci
çizimi bu sürelere girmez.

Seed 42 ile `(-96, -32)` başlangıçlı 128×128 blokluk üstten önizlemede
8.592 sütun savan biyomuna denk geldi. Üst yüzeyde 468 akasya yaprağı,
785 kısa ve 385 uzun kuru ot görüldü. Negatif chunk sınırındaki bir ağacın
gövdesi ve tacı komşu iki chunk ile tek blok sorgularında doğrulandı. Üstten
önizleme yaklaşık renkler kullanır. Minecraft istemcisiyle görsel kontrol
sonraya bırakıldı.

Dört seed'de savan yakınındaki 26 chunk'ta yer üstündeki 9.360 blok konumu,
tek blok sorgusu ile toplu üretim arasında eşleşti. `benchmark_terrain_memory.py
--count 128` depo önbelleğinde en çok 130.910 bayt ve 5 giriş ölçtü. Örnekleme
önbelleği son durumda 16.320 bayt ve 68 giriş tuttu. Düzenlenmiş chunk ve ek
arka plan görevi sıfırdı.

`python tools/benchmark_memory.py --count 1000 --radius 8` tek instance
için 489.120 bayt, 1.000 bekleyen sahte bağlantı için ek 1.396.856 bayt ve
görüş takipçileri için ek 120.856 bayt Python tahsisi ölçtü. Her iki ölçüm
tracemalloc kapsamındadır. Süreç RAM'i ve oyuncu kapasitesi ayrı ölçüm gerektirir.

Asıl proje klasöründe CPython 3.15.2 ile 1.176 test 292,927 saniyede geçti.
Dokuz yeni canlı biyom testi ve bir akasya sınır testi eklendi. Eski örnekleme
testi savandaki akasyayı da kapsayacak şekilde güncellendi. 24 CLI profili,
otomatik Landscape ve bağımsız survival örneği yerel portlarda doğrulandı.
Canlı biyom düzenlemesinin uygulanabildiği 24 demo senaryosunda güncel palet
TCP istemcisinde okundu. Kapanışta dinleyici ve bağlantılar temizlendi.

## Lav akışı ve temas

Sabitlenmiş 26.1 arşivinde 248 kontrollü durum çalıştırıldı. Bunlar su ve lav
seviyelerini, iki taban süreyi, yana ve aşağı akış hesabını, sekiz düşüş yönü
senaryosunu, 40 gecikme seçimini ve su ile buzun temas sırasını kapsıyor.
Gerçek `canHoldFluid` çağrısı 29.873 blok durumunun 3.379'unu lav için
kabul etti. Python çalışırken bu sonuç 3.735 baytlık bir bit tablosundan okunur.
Java ile karşılaştırma kontrollü dünya girdileriyle yapılır.

Odaklı testlerde Overworld yatay seviyeleri 2, 4 ve 6, Nether seviyeleri 1–7
olarak oluştu. Kaynak kaldırılınca akış çekildi. Eski bir su beklemesi,
sonradan konan lavı erkenden ilerletmedi. Survival istemcisi lav kovasını
boş kovayla değiştirdi ve son blok olarak obsidyeni aldı. İptal, arada
değişen komşu ve dolu kuyruk kovayı korudu. Sonradan bağlanan istemci
reaksiyon bölümünde iki blok ve bir sıvı okudu.

Asıl proje klasöründe CPython 3.15.2 ile 17 yeni lav senaryosu dahil 1.193 test
299,803 saniyede geçti. 26 CLI profili, otomatik Landscape ve survival örneği
yerel TCP üzerinden doğrulandı. 24 senaryoda istemci obsidyen güncellemesini
ve 1501 temas efektini aldı. `--no-lava` senaryosunda su modülü çalışırken lav
kaynak olarak kaldı. `--no-fluids` profilinde sıvı modülü kurulmadı.
Kapanışta demo dinleyicileri ve bağlantıları temizlendi. Minecraft istemcisi
kapalı tutuldu. Görsel kontrol sonraya bırakıldı.

Ortak su verisi önceden yüklüyken modül kurulumu, yalnız suda 8.976 bayt,
lav verisi ilk yüklendiğinde 13.404 bayt ve aynı veri tekrar kullanıldığında
9.176 bayt Python tahsisi tuttu. Üç kurulumda da boşta ek görev sıfırdı.
`python tools/benchmark_memory.py --count 1000 --radius 8` çekirdek ve tek
instance için 489.120 bayt, 1.000 bekleyen sahte bağlantı için ek 1.396.856 bayt
ve görüş takipçileri için ek 120.856 bayt ölçtü. Bunlar tracemalloc ile ölçülen
Python tahsisleridir. Toplam süreç RAM'i ve oyuncu kapasitesi için ayrı ölçüm
gerekir.

## Su ve lav kovası

Sabitlenmiş Minecraft 26.1 arşivinde 29.873 blok durumu, normal su, sıcak
ortamda su ve lav hedefi olarak ayrı ayrı sınandı. Su 24.278 ve lav 4.546
durumda kabul edildi. Su eklenince sönen mum ve kamp ateşi 84 ek durum
geçişi verdi. Hedef tablosu 14.937 bayttır. 80 kontrollü etkileşimde hedef,
son blok ve ses kaydedildi. İki ek ışında 26.1 çitin gövdesine çarptı ve
çitin üst boşluğundan su kaynağına ulaştı.

Yerel TCP testlerinde Nether'da boş kova envantere yazıldı ve yakındaki
diğer oyuncuya buharlaşma sesi ulaştı. Farklı instance ve 16 blok dışındaki
oyuncular sesi almadı. Creative kovası korundu. İptal edilen veya hedefi
değişen işlem kovayı tüketmedi. Sıcak ortamda kamp ateşi yanmaya devam etti.
Overworld'de aynı kullanım kamp ateşini söndürüp suyla doldurdu. Buharlaşma
chunk önbelleğini geçersizleştirmedi ve sıvı kuyruğuna iş eklemedi.

Asıl proje klasöründe CPython 3.15.2 ile 12 yeni kova testi dahil 1.205 test
307,724 saniyede geçti. 26 CLI profili, otomatik Landscape ve survival örneği
yerel TCP üzerinden çalıştı. Varsayılan demo ve `--no-fluids` profili geçici
Nether instance'ında buharlaşma sesini aktardı ve Creative kovasını korudu.
Test dinleyicileri ve bağlantılar kapandı. Minecraft istemcisi kapalı tutuldu.

İlk kova kullanımı için ortak hedef, geçiş ve ses verisi 29.086 bayt Python
tahsisi tuttu. Mevcut dış hat tablosu daha önce yüklenmemişse 113.585 bayt
daha ayrıldı. Düz örnek dünyada veriler yüklendikten sonra 400 kova planının
ortancası 127,7 mikrosaniyeydi. Bu plana ağ, envanter yayını ve istemci çizimi
dahil değildir. Boşta ek görev oluşmadı.

`python tools/benchmark_memory.py --count 1000 --radius 8` çekirdek ve bir
instance için 489.120 bayt, 1.000 bekleyen sahte bağlantı için ek 1.396.856 bayt
ve görüş takipçileri için ek 120.856 bayt ölçtü. Bellek sayıları tutulan Python
tahsislerini gösterir. Süreç belleği ve oyuncu kapasitesi ayrı ölçülür.

## Kazan ve su şişesi

Sabitlenmiş 26.1 arşivinde 832 kontrollü kazan etkileşimi çalıştırıldı.
Sekiz kazan durumu ve 13 eşya girdisi, Creative ve Survival envanteriyle,
üstte su varken veya yokken sınandı. Sıcak ve normal ortamların 416
eşleşmesinde sonuçlar aynıydı. Bu sonuçlardan 33 kazan ve eşya geçişi
çıkarıldı. Üstteki su için paylaşılan sıvı verisi 29.873 blok durumunda
yerel su etiketiyle eşleşti.

Altı yerel codec örneğinde iksir içeriği, sunucudan giden eşya ve istemciden
gelen uzunluklu eşya baytları doğrulandı. Testler 46 kayıtlı iksir kimliğini
ve özel efekt zincirinin 26.1 ile aynı biçimde normalleştirilmesini kapsar.
Yerel TCP'de ikinci elle su doldurma ve şişe alma, kısmi ve tam kazan,
çömelme, Creative çıktısı, yağışsız Nether, dolu envanter ve iptal sınandı.
Sonradan bağlanan istemci, su dolu kazanın bölümünde bir blok ve sıfır
sıvı kaydı okudu.

Asıl proje klasöründe CPython 3.15.2 ile 12 yeni senaryo dahil 1.217 test
289,059 saniyede geçti. 26 CLI profili, otomatik Landscape ve survival
örneği geçici TCP bağlantıları kullandı. Varsayılan demo ve `--no-fluids`
profili Nether'da kazana su koydu ve aynı kazandan su şişesi aldı.
İki profilde de kazan ve şişe sesi diğer oyuncuya ulaştı. Test sonunda
bağlantılar ve dinleyiciler kapandı. Minecraft istemcisi kapalı tutuldu.

İlk kullanımda iksir kaydı 3.596 bayt, kazan eşlemeleri 10.684 bayt Python
tahsisi tuttu. Küçük örnek dünyada önceden yüklenmiş verilerle 400 kazan
planının ortancası 47,0 mikrosaniyeydi. Ağ ve envanter yayını bu süreye
dahil değildir. Boşta ek görev oluşmadı.

`python tools/benchmark_memory.py --count 1000 --radius 8` çekirdek ve tek
instance için 489.120 bayt, 1.000 bekleyen sahte bağlantı için ek 1.396.856 bayt
ve görüş takipçileri için ek 120.856 bayt ölçtü. Bellek sayıları tracemalloc ile
ölçülen Python tahsisleridir. Toplam süreç belleği ve oyuncu kapasitesi ayrı ölçülür.

## Bataklık ve kıyı bitkileri

Sabitlenmiş Minecraft 26.1 arşiviyle on blok durumu ve 720 bitki desteği
örneği doğrulandı. Seed `-681` için `(-144, -80)` köşeli 224×224 blokluk
üstten önizlemede 14.832 sütun bataklık biyomuna denk geldi. Üst yüzeyde
942 nilüfer, 226 kamış, 484 ateş böceği çalısı ve 810 mavi orkide görüldü.
Önizleme, üretilen blokları yaklaşık renklerle gösterir.

Windows ve CPython 3.15.2 ile `benchmark_terrain.py --count 256` her seed ve
her kaynak için üç kez çalıştırıldı. Aynı 256 chunk eski ve yeni kaynakta
dönüşümlü üretildi. Seed 42 için üretim ortancaları 1,923–1,945 ms'den
1,995–2,021 ms'ye, bataklıklı seed `-681` için 2,026–2,064 ms'den
2,124–2,171 ms'ye çıktı. Yeni kaynağın yüzde 95 süreleri sırasıyla
2,319–2,398 ms ve 2,508–2,615 ms idi. Kodlama ortancaları 0,129–0,136 ms
aralığındaydı. Ölçüm generator ve bölüm kodlayıcısını doğrudan çağırır.
Işık hesabı, ağ ve istemci çizimi bu sürelere girmez.

Ortak veriler önceden yüklüyken 1.000 boş `LandscapeGenerator` nesnesi ve
bunları tutan liste eski kaynakta 4.575.856 bayt, yeni kaynakta 176.856 bayt
Python tahsisi tuttu. Üreticiler palet ve yazım dizilerini paylaşır. Bu
tracemalloc ölçümüne chunk, bağlantı ve toplam süreç belleği dahil değildir.

Dört seed'de 24 chunk'ın üretimi ve skaler okuması karşılaştırıldı. Yüzey
çevresindeki 72.104 blok ve biyom sorguları eşleşti. Asıl proje klasöründe
CPython 3.15.2 ile yedi yeni senaryo dahil 1.224 test 269,301 saniyede geçti.
TCP istemcisi biyom paletlerini, nilüferin altındaki suyu, ateş böceği
çalısının blok ışığını ve section başlığındaki blok ve sıvı sayılarını okudu.

128 chunk'lık arazi bellek ölçümünde soğuk üretici ve instance kurulumu
65.633 bayt Python tahsisi tuttu. Snapshot önbelleği en fazla 130.679 bayt,
skaler örnekleme önbelleği 16.320 bayt tuttu. Ölçüm sırasında değiştirilmiş
chunk ve arka plan görevi oluşmadı. Çekirdek bellek ölçümünde tek instance
ile sunucu 489.120 bayt, 1.000 bekleyen sahte bağlantı 1.396.856 bayt,
görüş takipçileri 120.856 bayt tuttu. Bu sayılar tracemalloc ile ölçülmüş
Python tahsisleridir.

27 CLI profili, otomatik Landscape ve survival örneği geçici TCP
bağlantılarıyla geçti. Seed `-681` ilk yüklemede 12 bataklık biyomlu chunk
gönderdi. Başlangıç zombisi, yakındaki kuru zeminde doğurma yumurtası,
canlı biyom güncellemesi ve su-lav teması doğrulandı. Geçici dinleyiciler
kapandı. Minecraft GUI istemcisi kapalı tutuldu.

## Kıyı bitkilerinin dikimi ve dayanakları

Sabitlenmiş 26.1 arşivinden 720 dayanak örneği, on komşu güncellemesi,
beş bitkinin su ve lavla etkileşimi ve üç eşya kimliği alındı. Ray ve dayanak
hesabının kullandığı sıvı türleri 29.873 blok durumunun tamamında yerel
sonuçla eşleşti. Java örneği altı doğrudan komşuya bildirim yapıldığını ve
dayanağı yok olan kamışın bir tick sonrası için sıraya girdiğini gösterdi.

Önceden yüklenmiş kural verileriyle kurulan boş `SugarCaneSupportModule`
3.360 bayt Python tahsisi tuttu ve görev başlatmadı. Üç parçalı kamışın
ardışık kontrolleri tek kuyruk yuvası kullandı. Son parçadan sonra sıra
boşaldı. Çekirdek `--count 1000 --radius 8` ölçümünde tek instance ile
sunucu 489.120 bayt, 1.000 bekleyen sahte bağlantı 1.396.856 bayt, görüş
takipçileri 120.856 bayt tuttu. Bunlar tracemalloc Python tahsisleridir.

Asıl proje klasöründe CPython 3.15.2 ile 13 yeni denetim dahil 1.237 test
272,832 saniyede geçti. Üç yeni TCP testi iki el, envanter tüketimi,
iptal, dayanak kaybı, eşya ve izleyici yayınını sınadı. Yeni bir test aynı
su durumu yeniden yazılınca eksik sıvı bilgisinin onarıldığını ve section
başlığındaki ikinci short değerini doğruladı.

27 CLI profili, otomatik Landscape ve survival örneği yerel TCP üzerinden
geçti. Varsayılan demo, `--no-fluids` ve seed `-681` örnekleri nilüferi
yerleştirdi ve dayanağı kaldırılan kamışın eşyasını aldı. Geçici
dinleyiciler kapandı. Minecraft GUI istemcisi kapalı tutuldu.

## Çapa, ekim, kemik tozu ve hasat

Kurulu ve sabitlenmiş Java 26.1 arşivinden yedi ekim eşyası, yedi çapa,
30 çapalama girdisi, 192 kemik tozu kullanımı ve 63 ışık ve dayanak
örneği alındı. İki meyvenin 16, ateş böceği çalısının 16 ve nem ile
komşuluk hesabının 40 örneği yerel Java sonuçlarıyla karşılaştırıldı.

Asıl proje klasöründe CPython 3.15.2 ile on iki yeni denetim dahil
1.249 test 281,351 saniyede geçti. Altı yeni TCP testi çapalamadan hasada
kadar envanter ve blok güncellemelerini, diğer istemciye efektleri,
pancar istisnasını, kök ganimeti kapasitesini, aydınlatmayı ve suyla
sürüklenen ekinin düşürdüğü tohumu sınadı. Varsayılan, Survival ve
bataklık demo profilleri ekim ve hasat zincirini çalıştırdı. 29 geçici
demo ve örnek senaryosu başarıyla kapandı. Minecraft GUI istemcisi
kapalı tutuldu.

Ortak blok verileri önceden yüklüyken ekin kural tablosu 8.141 bayt Python
tahsisi tuttu. 1.000 kural nesnesi aynı tabloyu kullandı. Ekim ve kemik
tozu zamanlayıcı başlatmaz. Çekirdek `--count 1000 --radius 8` ölçümünde
tek instance ile sunucu 489.061 bayt, 1.000 bekleyen sahte bağlantı
1.396.856 bayt ve görüş takipçileri 120.856 bayt tuttu. Bu sayılar
tracemalloc Python tahsisleridir.

## Doğal büyüme ve tarla nemi

Sabitlenmiş Java 26.1 arşiviyle 90 ekin, 24 kamış ve 30 tarla denemesi
karşılaştırıldı. Bölüm başına varsayılan üç denemenin seçim sıklığı korunur.
Modül kendi rastgele sayı üretecini kullanır. `Landscape` üreticisi ve chunk
kodlayıcısının özeti önceki aşamayla aynı. Her bölüm blok sayısından sonra
`fluid_count` short değerini gönderir.

Asıl proje klasöründe CPython 3.15.2 ile 1.262 test 273,840 saniyede geçti.
On üç yeni denetimden ikisi yerel TCP kullandı. İlk test, chunk önbelleği
kapalıyken kamışın ilk onaydan sonra uzamasını ve iletilen sıvı sayısını
doğruladı. İkincisi, oyuncunun çapaladığı toprağın nemlenmesini ve ektiği
buğdayın büyümesini doğruladı. 28 CLI profili ve iki örnek çalışması
tamamlandı. Survival profili otomatik büyüme paketini aldı. Minecraft GUI
istemcisi kapalı tutuldu.

Önceden kodlanmış chunk'larda yalnız aday araması ölçüldü. Her seed için
256 Landscape chunk'ı tarandı. Sürelere üretim, aydınlatma ve ağ dahil değil.

| Seed | Adaylı chunk | Aday yok medyanı | Aday var medyanı |
| --- | ---: | ---: | ---: |
| `42` | 92 | 65,85 µs | 479,75 µs |
| `-681` | 54 | 63,55 µs | 513,45 µs |

Kurallar önceden yüklüyken boş modül 9.376 bayt Python tahsisi tuttu ve
hiçbir iş zamanlamadı. Bir sahte izleyiciyle her birinde tek aday bölüm
bulunan 1.000 chunk, 757.806 bayt ek Python tahsisi tuttu. Son izleyici
ayrıldığında indeks ve bekleyen işler temizlendi. `--count 1000 --radius 8`
çekirdek ölçümünde tek instance ile sunucu 489.120 bayt, 1.000 bekleyen
sahte bağlantı 1.396.856 bayt ve görüş takipçileri 120.856 bayt tuttu.
tracemalloc yalnız Python tahsislerini ölçtü. Gerçek soket kullanılmadı.

## Olta, av ve hazine

Sabitlenmiş Java 26.1 arşivinden 64 açık su düzeni ve 144 hazine büyüsü
seçimi aktarıldı. Açık su sınıflandırması 29.873 blok durumunu 7.469
baytta tutar. Şamandıra metadata baytları ve saklı kitap büyüsünün
bileşen ID’si doğrudan 26.1 kodlayıcısı ve kayıt defteriyle doğrulandı.

Asıl proje klasöründe CPython 3.15.2 ile 1.277 test 324,196 saniyede geçti.
15 yeni denetimden dokuzu yerel TCP kullandı. Isırma, çekme, eşya ve XP,
izleyiciye doğma sırası, iki el, dolu XP havuzunda iptal ve ham blok
değişikliği sınandı. 29 demo seçeneği ve iki örnek senaryosu tamamlandı. Survival
demo profili ve Survival örneğinde otomatik ısırma ve av denendi.
Minecraft GUI testi açık.

Önceden yüklü blok ve eşya tablolarına ek olarak olta kuralları
57.341 bayt ortak Python tahsisi tuttu.
Bu kurallar yüklendikten sonra modülün boşta ek tahsisi
16.512 bayt. Ortak çarpışma sorgusu
ayrılmadan önce aynı kurulumda 196.287
bayt tutuluyordu. Boşta zamanlanan iş yok. Yalnız kendi şamandırasını gören
64 sahte izleyici ve 64 etkin olta için ek tahsis
147.217 bayt.
tracemalloc ölçümü Python tahsislerini kapsar. Gerçek soket kullanılmadı.

Çekirdek `--count 1000 --radius 8` ölçümünde tek instance ile sunucu
489.120 bayt, 1.000 bekleyen sahte bağlantı
1.396.856 bayt ve görüş takipçileri
120.856 bayt tuttu. Chunk kodlayıcısının ve
arazi üreticisinin dosya özetleri önceki doğrulamayla eşleşti. Her bölüm,
blok sayısından sonra `fluid_count` short değerini taşır.

## Yatak, uyku ve yeniden doğma

Sabitlenmiş Java 26.1 arşivinden 64 güvenli kalkış düzeni ve 36 uyku
çoğunluğu örneği alındı. Modül 29.873 blok durumuna ait çarpışma ve
yeniden doğma bayraklarını durum başına dört bitle, 14.937 baytta tutar.
Yatma ve uyanma bilgisi, animasyon, eksik yatak bildirimi ve eylem
çubuğu metni doğrudan 26.1 kodlayıcısının ürettiği baytlarla karşılaştırıldı.

Asıl proje klasöründe CPython 3.15.2 ile 1.290 test 318,886 saniyede geçti.
13 yeni testten 10'u yerel TCP bağlantısı kullandı. Gündüz doğma noktası
kaydetme, hasarla uyanma, seyircinin uyku hesabından çıkarılması, yeniden
bağlanma ve chunk onayı beklenirken yatağın kaldırılması sınandı.
30 demo seçeneği ve iki örnek çalıştı. Survival demo profili ve Survival
örneği ayrı ayrı otomatik sabaha geçişi ve yatakta yeniden doğmayı
tamamladı. Minecraft GUI testi sonraya kaldı.

Önceden yüklü blok ve eşya tablolarına ek olarak ortak uyku verileri
44.153 bayt Python tahsisi tuttu.
Bu veriler yüklendikten sonra boşta modülün ek tahsisi
14.736 bayttı. Önceden ayrılmış
1.000 sahte oyuncu kimliğiyle tutulan doğma kayıtları
92.920 bayt ek tahsis
gerektirdi. Boşta zamanlanan iş sayısı sıfırdı. tracemalloc ölçümü Python
tahsislerini kapsadı. Gerçek soket kullanılmadı.

Çekirdek `--count 1000 --radius 8` ölçümünde sunucu ve tek instance
489.120 bayt, 1.000 bekleyen sahte bağlantı
1.396.856 bayt ve görüş takipçileri
120.856 bayt tuttu. Chunk kodlayıcısı ve
arazi üreticisinin dosya özetleri önceki doğrulamayla eşleşti. Her chunk
bölümü, blok sayısının ardından `fluid_count` short alanını taşıyor.

## Yüzey oluşumları ve üretim süresi

Seed 42’de 352 × 352 blokluk bölgede 48 kaya kesiti ve
11 devrilmiş gövde görüldü. Sabitlenmiş 26.1 arşivinin
blok kayıt defteri 15 yeni blok durumunu, yatay eksenleri ve bu
durumların sıvı içermediğini doğruladı. Olağan ve uç deniz seviyelerinde
tek blok sorgusu iki üretim sırasıyla eşleşti. Oluşumlar kapalıyken
üç seed ve iki uç deniz seviyesinden 780 chunk’ın bölüm baytları,
örneklenen bloklar ve başlangıç konumları önceki çıktıyla eşleşti.

CPython 3.15.2’de her satır için seed 42 ile aynı 512 chunk üretimi
beşer kez çalıştırıldı. Tablo koşuların ortanca değerlerini milisaniye
olarak verir. Süre saf chunk üretimini kapsar. Sıkıştırma ve ağ
aktarımı ayrı aşamalardır.

| İş yükü | Önce ortanca | Sonra ortanca | Önce p95 | Sonra p95 |
| --- | ---: | ---: | ---: | ---: |
| Ardışık chunk’lar | 2,075 | 1,915 | 3,009 | 2,285 |
| Farklı biyom bölgeleri | 2,204 | 2,116 | 2,754 | 2,724 |

128 chunk çalıştırıldıktan sonra elde tutulan Python tahsisi
265.064 bayttan 269.459 bayta çıktı.
Ölçüm, tracemalloc başlamadan önceki içe aktarımları kapsam dışı bıraktı.
İlk prototip planlayıcıyı ilk chunk’ta yükledi ve 670.735 baytlık
tepeye ulaştı. Son sürüm plan kaydını sadeleştirir ve planlayıcıyı başlangıçta
yükler. Yeni üretim tepe değeri 353.240 bayttır
ve önceki arazide 350.893 bayttı. Bunlar tracemalloc
ile ölçülen Python tahsisleridir. Gerçek soket kullanılmadı.

Çekirdek `--count 1000 --radius 8` ölçümünde sunucu ve tek instance
489.336 bayt, 1.000 bekleyen sahte bağlantı
1.396.856 bayt ve görüş takipçileri
120.856 bayt tuttu.

Asıl proje klasöründe 1.296 test 338,449 saniyede geçti.
33 demo ve örnek senaryosu yerel TCP ile çalıştı. Sınırdaki oluşumu
düzenledikten sonra yeni izleyici güncel blokları aldı. Chunk başlığı
blok sayısının ardından `fluid_count` short alanını taşımaya devam ediyor.
Arazi önizlemesi üretilen blokları yaklaşık renklerle gösterir.
Minecraft GUI denemesi sonraya kaldı.

## Su altında nefes, iksir ve boğulma

Java 26.1 arşivinden 11 dolum ve hasar eşiği, 40 Respiration çekilişi,
8 efekt birleşimi ve 48 sıvı yüzeyi örneği alındı. Aynı çalışma 29.873
blok durumundaki sıvı miktarlarının mevcut tabloyla bayt bayt eşleştiğini
gösterdi. Hava metadatası, boğulma kabarcığı ve iki iksirin etki süresi
yerel kayıt ve kodlayıcılarla doğrulandı.

Asıl proje klasöründe CPython 3.15.2 ile 1.312 test 273,294 saniyede geçti.
16 yeni testin 12'si yerel TCP kullandı. Havanın ilk boğulma hasarına
kadar 320 tick ilerlemesi, hasarın 20 tick sonra tekrarlanması, gerçek
göz hizası, ham su değişikliği, iksir içme ve boş şişe, geç izleyici ve
yeniden doğma sınandı. 34 demo ve örnek senaryosu geçti. Her iki Survival
giriş noktasında gerçek zamanlayıcıyla hava kaybı ve dolum ölçüldü.
Minecraft GUI testi sonraya kaldı.

Paylaşılan sıvı tablosu önceden yüklüyken ortak nefes kuralları
4.380 bayt Python tahsisi tuttu.
Boş kurulum 12.344 bayt tuttu.
Ayrı sütunlara yerleştirilen önceden ayrılmış 1.000 sahte oyuncuyu
karada izlemek 250.320 bayt ek tahsis
gerektirdi. Sütun başına küme ayrıldığında aynı deney
466.320 bayt tutuyordu. Karada
zamanlanan iş sıfırdı. Aynı sahte oyuncuların su altına alınması ve
son tarihlerinin ayrılması 266.608
bayt daha tuttu. Ölçüm kapsamı tracemalloc Python tahsisleridir.
Gerçek soket kullanılmadı.

Çekirdek `--count 1000 --radius 8` ölçümünde sunucu ve tek instance
489.120 bayt, 1.000 bekleyen sahte bağlantı
1.396.797 bayt ve görüş takipçileri
120.856 bayt tuttu. Arazi ve chunk kodlayıcısı
önceki dosya özetiyle eşleşti. Bölüm başlığı blok sayısından sonra
`fluid_count` short alanını taşıyor.

## Oyuncu istatistikleri

Java 26.1 kodlayıcısıyla iki paket kimliği, dokuz sayaç kategorisi,
9.089 kayıt kimliği ve örnek yanıtın baytları doğrulandı. Asıl proje
klasöründe CPython 3.15.2 ile 1.318 test 298,441 saniyede geçti.
35 demo senaryosu yerel TCP üzerinden tamamlandı. İstek yanıtları,
kapalı modül seçeneği, uyku ve balık sayaçları demo ile Survival
örneğinde sınandı. Gerçek Minecraft istemcisiyle kontrol sonraya kaldı.

CPython 3.15.2 ile istatistik modülü 26.541 bayt ortak ve boş kurulum
tahsisi tuttu. Önceden ayrılmış 1.000 sahte oyuncuya profil başına
40 sayaç girildiğinde ilk yanıttan önce 4.829.958 bayt tutuldu.
Yanıt işlendikten sonra bildirim kümesinin ayırdığı alan bırakılır ve
tutulan ek tahsis 2.782.030 bayta iner. Bu düzenleme aynı deneyde
ilk yanıtın ardından 2.048.000 bayt alanı geri verdi. Ölçüm tracemalloc
ile tutulan Python tahsislerini kapsar. İstatistik modülü zamanlanan
görev oluşturmadı.

Çekirdek `--count 1000 --radius 8` ölçümünde sunucu ve tek instance
489.120 bayt, 1.000 bekleyen sahte bağlantı 1.396.856 bayt ve görüş
takipçileri 120.856 bayt tuttu.

## İlerleme ağacı

Java 26.1’in üç paket kimliği ve sekiz örnek paket gövdesi yerel
kodlayıcılarla doğrulandı. Örnekler ebeveyn, görüntü, simge
miktarı, VE/VEYA grupları, boş koşul, tamamlanma zamanı, ağaç
sıfırlama, bildirim ve sekme seçimini kapsar.

Asıl proje klasöründe CPython 3.15.2 ile 1.325 test 289,471
saniyede geçti. Yedi yeni test iki istemci arasındaki ilerleme
yalıtımını, yeniden bağlanmayı, görünümün canlı kaldırılmasını,
iptalden sonra güvenli yeniden gönderimi ve Keşif Defteri’nin
gerçek tüketim ile zombi galibiyetinden güncellenmesini kapsar.
36 demo ve örnek senaryosu yerel TCP ile tamamlandı. Sekme seçimi,
modülün kapatılması, varsayılan demo ve Survival örneği sınandı.
Chunk bölüm başlığındaki `fluid_count` alanı korundu.
Gerçek Minecraft istemcisiyle kontrol sonraya kaldı.

CPython 3.15.2 ile üç ortak tanım ve boş kurulum 5.619 bayt tuttu.
Önceden ayrılmış 1.000 sahte oyuncunun üçer tamamlanmış koşulu
1.264.952 bayt ek Python tahsisi tuttu. Oturumlar kapandığında
saklanan profiller için 967.262 bayt kaldı. Ölçüm tracemalloc ile
yapıldı. Modül zamanlanan görev oluşturmadı.

Çekirdek `--count 1000 --radius 8` ölçümünde sunucu ve tek instance
489.120 bayt, bekleyen sahte bağlantılar 1.396.856 bayt ve görüş
takipçileri 120.856 bayt tuttu.

## Oyun kuralları

Java 26.1 dosyasından 59 yerleşik kuralın adları, türleri, varsayılan
değerleri ve sayı sınırları çıkarıldı. Dört paket kimliği, kural
isteği, okuma ve yazma örneği, izin işaretleri ve dört oyuncu hasar
grubu doğrulandı. Demo 15 kuralı çalışan oynanış modüllerine bağlar.

Asıl proje klasöründe CPython 3.15.2 ile 1.335 test 321,202 saniyede
geçti. On yeni test yerel TCP üzerinden okuma ve yazma yetkisini,
iki ayrı dünyanın yalıtımını, toplu doğrulamayı, saat kesrini ve
oynanış işlemlerine canlı geçişi kapsar. Envanter ve XP, yaratık
ganimeti, çevresel hasar, iyileşme ve kaynak oluşumu test edildi.
38 demo ve örnek senaryosu yerel TCP ile tamamlandı. Varsayılan
demoda, kapalı modülde ve Survival örneğinde kural isteği izin
almadı. `--local-rule-editor` ile değerler okundu ve dünya ayarları
değişti. Chunk bölüm başlığındaki `fluid_count` alanı doğrulandı.
Gerçek Minecraft istemcisiyle kontrol sonraya kaldı.

CPython 3.15.2 ile ortak sözlük ve boş modül 17.996 bayt tuttu.
Önceden oluşturulmuş 1.000 sahte dünyaya dörder özel değer
verildiğinde 221.104 bayt ek Python tahsisi tutuldu. Varsayılan
değerler geri yüklenince 432 bayt ek tahsis kaldı. Ölçüm
tracemalloc ile yapıldı. Modül zamanlanmış görev oluşturmadı.

Çekirdek `--count 1000 --radius 8` ölçümünde sunucu ve tek instance
489.002 bayt, 1.000 bekleyen sahte bağlantı 1.396.856 bayt ve görüş
takipçileri 120.856 bayt tuttu.

## Temel redstone

Java 26.1 dosyasından 420 kontrol durumu, 54 kapı ve çit kapısı
türü, lamba durumları ve 2.849 iletken durum doğrulandı. Basınç
plakası desteği ve iletkenlik için toplam 7.470 baytlık iki bit
dizisi kullanılıyor.

Asıl proje klasöründe CPython 3.15.2 ile 1.347 test 300,977 saniyede
geçti. 12 yeni test düğme süresini, plaka temasını, iki kapı
yarısını, su dolu tuzak kapısını, chunk sınırındaki sinyali ve
bekleyen ağ güncellemelerinin sırasını kapsar. Chunk bölümündeki
`fluid_count` alanı doğrulandı.

39 demo ve örnek senaryosu yerel TCP ile geçti. Varsayılan demo
ve Survival örneğinde lamba açıldı ve gecikmeli söndü.
`--no-redstone` seçeneğinde lamba pasif kaldı. Gerçek Minecraft
istemcisiyle doğrulama sonraya kaldı.

Ortak blok verileri önceden yüklenmişken tracemalloc, paylaşılan
redstone verisi ve boş modüle 71.664 bayt Python tahsisi ölçtü.
Önceden yerleştirilmiş 1.000 boşta plakanın temas takibi 219.639
bayt ek tahsis tuttu. Denetimler tamamlanınca zamanlayıcı görevi
kalmadı.

Çekirdek `--count 1000 --radius 8` ölçümünde sunucu ve tek instance
489.120 bayt, 1.000 bekleyen sahte bağlantı 1.396.856 bayt ve görüş
takipçileri 120.856 bayt tuttu.


## Redstone tozu — 24 Kasım 2026

CPython 3.15.2 ile asıl projedeki 1.359 test 292,941 saniyede
geçti. Toza özgü 12 test arasında Survival tüketimi, ağırlıklı basınç plakası,
destek kaybı, iki kaynaklı halka ve chunk onayı bekleyen oyuncu bulunur.
Java 26.1 dosyasından alınan 112 komşuluk örneği ile üç devrenin toplam
15 aşaması aynı bağlantı, güç seviyesi ve çıkışları verdi.

39 demo ve örnek senaryosu yerel TCP ile geçti. Varsayılan demoda ve
Survival örneğinde iki toz sırasıyla 15 ve 14 güç iletti, lamba yandı
ve kaynak kaldırılınca söndü. `--no-redstone` ile aynı hat pasif kaldı.
Gerçek Minecraft istemcisiyle görsel kontrol sonraya bırakıldı.

`python tools/benchmark_redstone_dust.py` önceden yerleştirilmiş 32×32
tel ızgarasını kullanır. Ortak eşya ve blok tabloları önceden yüklenir.
Tracemalloc, paylaşılan redstone verisiyle boş modül için 86.124
bayt, dört bölümde 1.024 telin takibi için ek 10.485 bayt tuttu.
Süreler tracemalloc durdurulduktan sonra ölçüldü.

| 1.024 telli ızgara | Güncelleme grubu | Toplam süre | En uzun grup |
| --- | ---: | ---: | ---: |
| Ortadaki kaynak 421 teli besliyor | 94 | 80,81 ms | 1,77 ms |
| Kaynak kaldırılıyor ve tüm teller sönüyor | 201 | 190,62 ms | 1,79 ms |

Ayrı bir devrede otomatik zamanlayıcının hem açılma hem sönme sonrasında
kapandığı doğrulandı. `python tools/benchmark_memory.py --count 1000 --radius 8`
ile çekirdeğin tek dünyası 489.120 bayt, 1.000 bekleyen sahte
bağlantı 1.396.856 bayt ve 1.000 görüş takipçisi
120.856 bayt Python tahsisi tuttu. Ölçümün kapsamı
Python'da tutulan tahsislerdir. İşletim sisteminin ağ tamponları ve
oyunun gerçek oyuncularla süreç belleği bu deneyin dışındadır.


## Tabelalar ve block entity paketleri — 24 Kasım 2026

Asıl proje klasöründe CPython 3.15.2 ile 1.375 test
253,559 saniyede geçti. Tabelaya özgü 16 test Java 26.1 paket
baytlarını, UTF-16 uzunluk sınırını, 200 dayanak örneğini, envanter tüketimini,
yerleştirme sırasını ve chunk onayı beklerken gelen son metni kapsar.
Gerçek Minecraft istemcisinde görsel doğrulama sonraya bırakıldı.

Yerel TCP ile 40 demo ve örnek senaryosu geçti. Varsayılan demo ile
Survival örneğinde tabela düzenleme ekranı paketi ve güncellenmiş yazının
geç katılan oyuncuya chunk içinde ulaşması doğrulandı. `--no-signs`
profilinde düzenleme ekranı açılmadı.

`python tools/benchmark_signs.py` ortak blok tablolarını önceden yükler.
6 chunk içindeki önceden yerleştirilmiş 1.000 tabela için
tracemalloc sonuçları aşağıdadır.

| Tutulan Python tahsisi | Bayt |
| --- | ---: |
| Boş tabela modülü ve ortak verisi | 6.452 |
| 1.000 boş tabelanın okunmasından sonra ek | 32 |
| Her tabelanın ilk satırı doldurulunca ek | 568.885 |
| Yukarıdaki yazılı tabela tahsisine dahil önceden kodlanmış NBT | 170.000 |

Ölçümde tabela modülü arka planda görev açmadı.
`python tools/benchmark_memory.py --count 1000 --radius 8` çalıştırıldığında
çekirdek ve tek instance 489.120 bayt,
1.000 bekleyen sahte bağlantı 1.396.856 bayt,
1.000 görüş takipçisi 120.856 bayt tuttu. Bu deney
tutulan Python tahsislerini ölçer. Gerçek soketler ve toplam işlem belleği
ölçüm kapsamının dışındadır.


## Çift sandık ve kapak paketleri — 24 Kasım 2026

Asıl proje klasöründe CPython 3.15.2 ile 1.384 test
256,873 saniyede geçti. Dokuz yeni çift sandık testi iki
chunk'a yayılan 54 yuvayı, canlı eşya aktarımını, geciken pencere
isteğini, kırılmada düşen yığını ve tuzaklı sandık gücünü sınadı.
Java 26.1'den alınan 264 yerleşim örneği, 40 kapak paketi ve
yedi izleyici sayısının sinyal çıktıları eşleşti.

41 demo ve örnek profili yerel TCP ile geçti. Varsayılan demo
ve Survival örneği iki yarıdan aynı 54 yuvayı açtı. Kapak
paketleri her iki yarıyı da içerdi. `--no-containers` profilinde
kapak ve ekran paketi gönderilmedi. Gerçek Minecraft istemcisiyle
görsel kontrol sonraya kaldı.

`python tools/benchmark_double_chests.py` mevcut 256 çift sandığı,
ortak blok verisi önceden yüklenmiş bir dünyada ölçer.
Boş modül için 8.051 bayt, 512 fiziksel yuva
deposu için 398.888 bayt ek Python tahsisi tutuldu.
Bu depolara bağlanan 256 ortak görünüm 112.672 bayt daha
tuttu. Görünümler fiziksel yuva listelerini paylaştı. Açık ekran ve
arka plan görevi olmadan ölçüm tamamlandı.

Çekirdek ölçümünde tek instance ile sunucu 489.120 bayt,
1.000 bekleyen sahte bağlantı 1.396.856 bayt ve
1.000 görüş takipçisi 120.856 bayt Python tahsisi tuttu.
Tracemalloc ölçümü gerçek soketleri ve toplam işlem belleğini kapsamaz.

## Dünya sınırı ve tik hesabı

Java 26.1 referansı 12 paket örneği ve 16 blok koordinatı
üretti. On yeni test, canlı sınır güncellemelerini, geç katılımı,
yeniden doğmayı, kesirli kenarda yürümeyi, izleyici hareketini,
kazı onayını ve hareketsiz oyuncuya doğru daralan sınırı sınadı.
Asıl proje klasöründe 1.394 test 257,799 saniyede tamamlandı.
Varsayılan demo, sınır açık demo ve sınır açıkken yaşam modülü
kapalı demo yerel TCP ile doğrulandı.

CPython 3.15.2 ve tracemalloc ile, sunucu, yaşam modülü ve 64
boş instance önceden hazırlanarak ölçüm yapıldı. Sınır modülü
kurulduğunda 10.256 bayt Python tahsisi tutuldu. Oyuncusu
olmayan 64 hareketli sınır 25.272 bayt daha tuttu. Bu durumda
bekleyen hasar kaydı veya çalışan sınır görevi oluşmadı.

`python tools/benchmark_memory.py --count 1000 --radius 8` ile
çekirdek ölçümü tekrarlandı. Tek instance ile sunucu 489.120
bayt, 1.000 bekleyen sahte bağlantı 1.396.856 bayt ve
1.000 görüş takipçisi 120.856 bayt Python tahsisi tuttu.

## Ender Sandığı ve chunk görünüm kayıtları

CPython 3.15.2 ile asıl projede 1.403 test 308,464 saniyede geçti.
Java 26.1 karşılaştırmasında 11 boş blok varlığı kaydı, 32 yerleşim
örneği, kapak paketleri ve yerelleştirilmiş ekran başlığı doğrulandı.
Varsayılan demo, sandıkları kapalı demo, dünya sınırı açık demo ve
Survival örneği yerel TCP ile çalıştı. Aynı bağlantı yöntemiyle
README'deki kısa Python örneği de sınandı.

Tracemalloc ölçümü modül kurulumunda 8.611 bayt Python tahsisi
gösterdi. Önceden yüklenmiş ortak taş değerinden bir eşya tutan
256 kayıt için 183.352 bayt daha ayrıldı. Bu ölçümde etkin pencere
ve arka plan görevi yoktu.

Önceden kodlanmış 25 arazi chunk'ında 5.000 palet seçimi yapıldı.
Sandık içermeyen bir chunk'ın paletlerini inceleme medyanı
107,40 mikrosaniyeydi. Islak, kuru ve boş örneklerin section
baytları önceki kodlayıcıyla eşleşti. Islak örnekte iki blok ve
bir sıvı sayısı ayrı short alanlarından okundu.

## Hava durumu

Java 26.1 yağmur başlangıcı, açılma geçişi ve kuru gök
gürültüsü için 309 örnek üretti. Testler iki float32 kanalı,
yağış ve fırtına eşiklerini ve dört paket kodunu karşılaştırdı.
Varsayılan demo, yağmur, Survival fırtınası ve otomatik döngü
yerel TCP ile doğrulandı.
CPython 3.15.2 ile tam test paketi 300,726 saniyede
1.413 testi geçti.

CPython 3.15.2 ve tracemalloc ile boş modül kurulumunda
7.080 bayt Python tahsisi tutuldu. Önceden oluşturulmuş 64
instance'a sabit yağmur vermek 11.960 bayt daha tuttu.
64 hava geçişi ve her biri için sıradaki süre kaydı
23.840 bayt ekledi. Ölçüm elle adımlanan zamanlayıcı
ve oyuncusuz dünyalarla yapıldı.

## Yıldırım

Kurulu Java 26.1 arşivinden yıldırımın doğma ve kaldırma
paketleri, 154 tiklik yaşam örneği, 192 paratoner durumu ve
290 biyom sıcaklığı örneği alındı. Python sıcaklık değerleri
float32 düzeyinde eşleşti. Yerel TCP testleri hasar, geç
katılım, dünya yalıtımı, paratoner hedefi ve lamba darbesini
kapsadı. Dört CLI profilinden biri doğal yıldırım üretti.
CPython 3.15.2 ile asıl proje klasöründe 1.426 test
286,735 saniyede geçti.

CPython 3.15.2 ve tracemalloc ile ortak tablolar hazırken
yıldırım modülü 12.856 bayt Python tahsisi tuttu. Önceden
kurulmuş ve oyuncusuz 64 fırtınalı dünya yıldırım kuyruğuna
iş eklemedi. Elle adımlanan kuyrukta 64 aktif yıldırım
44.264 bayt daha tuttu. Önceden hazırlanmış 64 arazi
chunk'ında 640 paratoner paleti taramasının ortancası 91,05 µs idi.
Bu süre arazi üretimini, kodlamayı ve ağ aktarımını kapsamaz.

Çekirdek `--count 1000 --radius 8` ölçümünde tek instance
489.120 bayt, sahte bekleyen bağlantılar ek 1.396.856 bayt
ve görüş takipçileri ek 120.856 bayt Python tahsisi tuttu.
Bu ölçümler tracemalloc farklarını gösterir. Chunk bölüm
başlığındaki `fluid_count` alanı korunur.

## Kar, buz ve kazanlar

Java 26.1’in gerçek sütun denemeleri 188 sonuç verdi. Sekiz ayrı
`tickChunk` denemesi, rastgele tik hızı kadar 48’de bir seçim yapıldığını
doğruladı. Sıcaklık, blok ışığı, su kenarı, kar desteği ve kazan
durumları Python ile karşılaştırıldı. Chunk ACK’inden önce eklenen bir
kazan, onaydan sonra zamanlayıcıya girdi. Altı CLI profili yerel TCP ile
sınandı. Açık havada donma, kar birikmesi, kazan dolumu ve açıkta duran
oyuncunun alevinin yağmurda sönmesi gerçek demo girişinden doğrulandı.
Seed `-31` için başlangıç konumu karlı ova biyomundaydı.
CPython 3.15.2 ile asıl proje klasöründe 1.439 test
316,989 saniyede geçti.

CPython 3.15.2 ile ortak veri tabloları hazırken modül 13.592 bayt tuttu.
64 soğuk chunk indekslendiğinde ek 9.912 bayt Python tahsisi ölçüldü.
Oyuncu yokken bu kayıtlar için zamanlayıcıya iş eklenmedi. Seed 42 ile
önceden hazırlanmış 64 arazi chunk’ında 640 palet taramasının ortancası
94,60 µs oldu. Bu örnekte hiç yağış etkisi adayı yoktu. Süreyi ölçerken
chunk üretimi, paket kodlaması ve ağ aktarımı önceden tamamlanmıştı.

Çekirdek `--count 1000 --radius 8` deneyinde tek instance 489.120 bayt,
sahte bekleyen bağlantılar ek 1.396.856 bayt ve görüş takipçileri ek
120.856 bayt Python tahsisi tuttu. Ölçüm tracemalloc farklarını kapsar.
Su buza döndüğünde section’daki sıvı sayısı bir azalır. Blok ve sıvı
sayıları iki ayrı short alanından okunur.

## Normal iskeletler

Java 26.1 JAR'ından üç senaryoda 390 yay davranışı adımı, dört zorlukta
ok fırlatma örneği, ekipman ve metadata paketleri alındı. Zombi ve
iskelet için 29.873 blok durumunun zemin ve boşluk kontrolleri eşleşti.
14 yeni test bunları ve TCP üzerinden doğma, görüş engeli, hasar,
ganimet, geç katılım ile modül temizliğini doğruladı.
Asıl proje klasöründe CPython 3.15.2 ile 1.453 test 318,198 saniyede
geçti. Beş CLI profili TCP ile sınandı. Platform demosunda komut ve
doğma yumurtasıyla oluşan iskeletler zamanlayıcı üzerinden ok attı ve
oyuncuya hasar verdi.

CPython 3.15.2 ile ortak servisler hazırken iskelet modülünün kurulumu
107.691 bayt, fizikte zaten kayıtlı 32 iskeletin davranış kaydı ek
12.465 bayt tuttu. Oyuncu bulunmadığında iskelet işçisi başlamadı.
`--count 1000 --radius 8` çalışmasında her sahte bekleyen bağlantı
1.396,9 bayt, her görüş takipçisi 120,9 bayt tuttu. Bu değerler
`tracemalloc` ile tutulan Python tahsisleridir. Gerçek soket,
istemci yükü ve işlem belleği ölçümün kapsamı dışındadır.

## Creeper ve patlamalar

Java 26.1 kaynağıyla altı ışın alanındaki etkilenen konumların tamamı,
on iki siper ve hasar örneği, 16 fitil koşulu, iki patlama paketi ve Creeper
metadata paketi karşılaştırıldı. Direnç tablosu 29.873 blok durumunu 35
seviyeye eşler. Blok ganimeti 1.085 Java 26.1 tablosundan derlendi.
16 yeni test ile beş TCP demo profili geçti. Çakmak, ateş topu, yıldırım,
su içinde blokların korunması, dünya kuralları ve dolu eşya kapasitesi
bu senaryolarda sınandı.
Asıl proje klasöründe CPython 3.15.2 ile 1.469 test 317,545 saniyede
geçti. Arazi ve chunk sıvı sayımı TCP testleri dahil edildi.

Sentetik toprak ve taş duvar dünyasında, her yarıçapta 12 çalışmanın
ortancası yalnız ışın hesabı için normal patlamada 10,01 ms ve yüklü
patlamada 17,89 ms oldu. Hesap varsayılan 2 ms çalışma dilimleriyle
yürüdü. Paket, chunk kodlama, ışık, canlı hedef ve ganimet bu ölçümün
kapsamı dışındadır. Geçici hücre dizisinin veri boyutu sırasıyla 13.718
ve 59.582 bayttı. Paylaşılan ışın adımları 32.448 bayt tuttu.

`--count 1000 --radius 8` ölçümünde tek instance 489.120 bayt, sahte
bekleyen bağlantı başına 1.396,9 bayt, görüş takipçisi başına 120,9 bayt
Python tahsisi tutuldu. Bu değerler `tracemalloc` farklarıdır.

## TNT

Java 26.1 varlık oluşturma ve metadata paketleri byte düzeyinde eşleşti.
Havadaki ve taş zemindeki 32 hareket adımı karşılaştırıldı. 14 yeni test
elle ve redstone ile ateşleme, alevli ok, kararsız blok, kapalı oyun kuralı,
dolu kapasite, kısa fitil, geç katılım ve ayrılmış sahip senaryolarını kapsadı.
Beş gerçek demo profili yerel TCP’de geçti. Bunlarda Survival zincir
tepkimesi ve envanter bileşeni kapalıyken redstone ateşlemesi de sınandı.
Asıl proje klasöründe CPython 3.15.2 ile 1.483 test 324,781 saniyede
geçti. Arazi aktarımı ve chunk bölümündeki sıvı sayımı da doğrulandı.

CPython 3.15.2 ile hazırlanan platformda 32 TNT’nin 40 hareket ve fitil
adımının ortancası 1,99 ms oldu. Kurulum sırasında TNT kaynak dosyalarına
atfedilen 5.696 bayt, 32 ateşlenmiş kayıt eklenince 12.296 bayt ek Python
tahsisi tutuldu. Bu tahsisler `tracemalloc` ile ölçüldü.

`--count 1000 --radius 8` çekirdek ölçümünde sahte bekleyen bağlantı
başına 1.396,9 bayt ve görüş takipçisi başına 120,9 bayt Python tahsisi
tutuldu.

## Dünyalar arası geçiş ve Nether portalı

`tools/ExportNetherPortals.java`, kurulu Java 26.1 JAR’ından `Respawn`
paketini üretir. Paket numarası ve gövdesi Python ile bayt düzeyinde
eşleşti. Yerel karşılaştırma ayrıca portal durumlarını, altı çerçeve
ölçüsünü, iki yönlü koordinat ölçeğini ve portal sayaçlarını kapsadı.

16 odaklı testten 11’i gerçek TCP bağlantısı kullanır. Kaynak chunk
onayı, hedefin kaldırılması, geçiş sırasında ölüm, envanter ve etkiler,
Tab görünümü, Nether’dan yatağa yeniden doğma ve atomik ateşleme sınandı.
Dört demo profili geçti. Platform ile biyomlu dünyada Creative gidiş
dönüşü ve platformda yaklaşık dört saniyelik Survival geçişi doğrulandı.
Gerçek Minecraft arayüzü ayrı doğrulama gerektirir.

Asıl proje klasöründe CPython 3.15.2 ile
`python -m unittest discover -s tests -v` komutunda 1.499 test 344,941
saniyede geçti. Chunk bölümü sıvı sayısı ve arazi aktarımı da tam pakete
dahil edildi.

CPython 3.15.2 üzerinde `--count 1000 --radius 8` ölçümünde sunucu ve
bir instance 489.133 bayt tuttu. Sahte bekleyen bağlantı başına 1.396,9
bayt, görüş takipçisi başına 120,9 bayt ölçüldü. Sonuçlar `tracemalloc`
ile ölçülen Python tahsisleridir.

## Nether arazisi

Kurulu Java 26.1 JAR’ının Nether gürültü ayarlarında üretim yüksekliği
128 ve deniz seviyesi 32 olarak doğrulandı. Dekor seçimi beş biyomun
sürüm verileriyle karşılaştırıldı. İstemcinin boyut yüksekliği 256’dır.
11 yeni test, negatif koordinatları, biyom paletlerini, kaya çıkıntılarını,
alçak geçitleri, canlı lav düzenlemesini ve zeminli portal çıkışını kapsadı.
TCP’de `map_chunk` paketi düşen lavı, kaynak lavı ve shroomlight ışığını
taşıdı. Üç seed’de 33 Overworld chunk’ı bayt düzeyinde aynı kaldı.
Seed 0–127 arasında her başlangıç örneğinde, `(0, 0)` çevresindeki
48 blokluk arama zemini ve baş boşluğu uygun bir konum buldu.

CPython 3.15.2 ve Windows’ta
`python tools/benchmark_terrain.py --dimension nether --layout biomes --count 96 --seed 42`
tek koşuda şu süreleri verdi.

| İşlem | Ortanca | Yüzde 95 |
| --- | ---: | ---: |
| Chunk üretimi | 1,793 ms | 2,074 ms |
| Section kodlama | 0,110 ms | 0,154 ms |
| Zlib seviye 1 | 0,019 ms | 0,027 ms |

Ölçümde instance chunk önbelleği kullanılmadı ve sütun örnekleme
önbelleği etkin kaldı. Işık, aktarım ve ACK süreleri demo profillerinde
ayrı ölçüldü. Altı TCP demo profili geçti. Görüş mesafesi 4 olan ışıklı
Creative Nether geçişinde `Respawn` 0,070 saniyede ulaştı ve 81 chunk
5,481 saniyede onaylandı. Survival geçişinde `Respawn` 4,072 saniyede
ulaştı. Görsel kontrol, üretilen blokların renkli kesitini kapsadı.

Asıl proje klasöründe CPython 3.15.2 ile
`python -m unittest discover -s tests -v` komutu 1.510 testi
338,077 saniyede tamamladı. Gerçek Minecraft arayüzüyle görsel kontrol
bekliyor.

`--count 1000 --radius 8` çekirdek ölçümünde `tracemalloc`, sunucu ve bir
instance için 489.192 bayt Python tahsisi gösterdi. Sahte bekleyen bağlantı
başına 1.396,9 bayt ve görüş takipçisi başına 120,9 bayt ölçüldü.

## End portalı ve adalar

`tools/ExportEndPortals.java`, kurulu Java 26.1 JAR’ında doğru çerçeveyi,
eksik gözü, dışa bakan çerçeveyi ve 5×5 iniş tabanını sınadı. Göz, portal
açılışı, jenerik ve portal blok varlığı için Java’nın ürettiği paketler
Python çıktısıyla bayt düzeyinde eşleşti. Java istemcisinin jenerik
ekranı ve dönüş komutu da incelendi.

CPython 3.15.2’de 1.520 test 337,594 saniyede geçti.
10 yeni test, canlı blok varlığı kaydı, geç katılım, envanter ve ganimet,
korunan sandık, yatağa dönüş, iniş alanı değişirken bekleyen chunk onayı,
ada geometrisi ve beş seed’de yürünebilir iniş yolunu kapsadı.
Yedi yerel TCP demo profili geçti. Görüş mesafesi 4 olan Creative
geçişinde 81 ışıklı End chunk’ı 5,444 saniyede onaylandı. Adalar,
üretilen blokların renkli haritasında incelendi. Gerçek Minecraft
arayüzüyle görsel kontrol bekliyor.

CPython 3.15.2 ve Windows’ta
`python tools/benchmark_terrain.py --dimension end --layout biomes --count 96 --seed 42`
tek koşuda şu süreleri verdi.

| İşlem | Ortanca | Yüzde 95 |
| --- | ---: | ---: |
| Chunk üretimi | 0,449 ms | 0,791 ms |
| Section kodlama | 0,051 ms | 0,076 ms |
| Zlib seviye 1 | 0,006 ms | 0,010 ms |

96 örneğin 57’si ada, 39’u boşluk içerdi. Bunları ayrı gruplayan
ikinci koşuda ada chunk’larının üretim ortancası 0,555 ms oldu.
Aynı kaynakta `--count 1000 --radius 8` ile `tracemalloc`, sahte bekleyen
bağlantı başına 1.396,9 bayt ve görüş takipçisi başına 120,9 bayt Python
tahsisi gösterdi.

## Huni aktarımı

`tools/ExportHoppers.java`, Java 26.1 JAR’ından menü ve blok varlığı türünü,
on blok durumunu, eşya toplama hacmini, fırın yuva sırasını ve boş huninin
aktarım beklemesini çıkardı. Açılış paketi Python ile bayt düzeyinde eşleşti.
CPython 3.15.2’de tam paket 1.533 testi 332,548 saniyede tamamladı.
13 yeni test içinde 12 yerel TCP senaryosu geçti. Chunk onayı, aktarım
sekiz tiki, çift sandık, fırın ürünü ve deneyimi, kısmi eşya toplama,
redstone kilidi, menü yarışı ve dolu kapasitede eşya korunması sınandı.

Dört CLI demo profili geçti. Creative ve Survival oyuncu paketleriyle
sandık ve huni yerleştirildi. Survival’da yerleştirme eşya tüketti.
Açık sandık menüsü yaklaşık 0,40 saniye arayla iki aktarım aldı. Aktarım
tamamlandığında huni zamanlayıcısı durdu. Huni ve envanter kapalı
seçenekleri ayrı çalıştırıldı. Gerçek Minecraft arayüzüyle huni kontrolü
bekliyor.

Aynı kaynakta End demo kontrolünde 81 ışıklı chunk 5,413 saniyede
onaylandı ve oyuncu dönüş portalıyla başlangıç dünyasına döndü.

CPython 3.15.2 ve Windows’ta, önceden hazırlanmış iki chunk içindeki 512
huni konumunu indekslemek `tracemalloc` ile konum başına ortalama 113,4
bayt tuttu. Aynı 512 konumda `HopperModule.create` ile boş depoları
ayırmanın ek maliyeti depo başına 523,6 bayttı. Ölçüm boyunca kuyrukta
bekleyen zaman kaydı ve çalışan huni zamanlayıcısı sayısı sıfırdı.

Huni konumları, giden chunk’ın blok varlığı satırlarıyla aynı palet
taramasında bulunur. Seed 42 ile üretilmiş hunisiz 49 Overworld chunk’ında
14 ölçüm turu yapıldı. Önceden kodlanmış chunk başına huni işlemi ortancası
iki taramayla 180,27 mikrosaniye, tek taramayla 86,01 mikrosaniye oldu.

Çekirdek ölçümü `python tools/benchmark_memory.py --count 1000 --radius 8`
ile tekrarlandı. `tracemalloc`, bir sunucu ve tek instance için 489.192
bayt, sahte bekleyen bağlantı başına 1.396,9 bayt ve görüş takipçisi
başına 120,9 bayt Python tahsisi gösterdi.

## Tekrarlayıcı, karşılaştırıcı ve redstone meşalesi

Java 26.1’den 64 tekrarlayıcı durumu, 512 karşılaştırma ve çıkarma
vakası ile 72 depo doluluk ölçümü alındı. Meşalenin on durumundaki yönlü
sinyaller, ışık ve yanma olayı paketi Java referansıyla eşleşti. Yer ve
duvar desteği, 29.873 blok durumu için 5.948 baytlık tabloda saklanır.

Altı yerel TCP demo profili geçti. Creative ve Survival’da ayar 3 olan
tekrarlayıcı lambayı sırasıyla 0,267 ve 0,276 saniyede yaktı. Huni dolunca
karşılaştırıcının önündeki tozun seviyesi 1’den 3’e çıktı. Creative
meşale denemesinde yanma olayı görüldü ve meşale 7,978 saniye sonra
yeniden yandı. Her devre denemesinde işler bitince kuyruk durdu.

CPython 3.15.2’de 512 boş karşılaştırıcı konumunu kaydetmenin ek
`tracemalloc` maliyeti konum başına ortalama 117,2 bayttı. Oturmuş
devrede bekleyen zaman kaydı, saklanan analog çıkış ve çalışan redstone
zamanlayıcısı sayısı sıfırdı. `--count 1000 --radius 8` çekirdek
ölçümünde sahte bekleyen bağlantı başına 1.396,9 bayt ve görüş takipçisi
başına 120,9 bayt Python tahsisi gözlendi.

Python 3.15.2’de bu aşamanın 1.554 testi 421,489 saniyede geçti.

## Piston blok hareketi

Piston tepkisi 29.873 blok durumu için paylaşılan 2.454 baytlık tabloda
saklanır. 178 hareket planı, üç blok eylemi ve geçici hareket etiketi
yerel Java 26.1 örnekleriyle karşılaştırıldı. TCP testinde hareket
sırasında bağlanan istemci başlık ve yükün blok varlığı satırlarını
aldı. Chunk onayı hareketin sonuna kadar bekletildiğinde istemci onay
sonrası son blokları aldı. Bir pistonun açık hareketi tek zaman kuyruğu
yuvası kullanır.

Yerel TCP demolarında kol kullanımından son blokların gelmesine kadar
Creative uzamada 0,138 s ve çekilmede 0,148 s ölçüldü. Survival için
değerler 0,154 s ve 0,149 s oldu. `--no-redstone` ile piston yerinde
kaldı. Hareket bitince zaman kuyruğu ve hareket kayıtları boşaldı.

512 hareketsiz pistonu izlemek, konum başına ortalama 139,7 bayt
`tracemalloc` tahsisi tuttu. Ölçümde bloklar önceden dünyadaydı. Bekleyen
iş, geçici blok varlığı ve çalışan piston görevi sayısı sıfırdı.
`--count 1000 --radius 8` çekirdek ölçümü yine sahte bekleyen bağlantı
başına 1.396,9 bayt, görüş takipçisi başına 120,9 bayt gösterdi.

Python 3.15.2’de sekiz yeni piston testiyle birlikte tüm 1.562 test
402,286 saniyede geçti.

## Pistonla oyuncu ve canlı hareketi

Java 26.1’den altı yönü, geri çekilen başlığı, bal ve balçığı içeren
22 çarpışma örneği alındı. İki itme adımındaki konum ve hız ile üç
aşamadaki çarpışma hacmi eşleşti. Yerel TCP istemcisi iki konum
düzeltmesini de aldı. Paketteki hız bileşenleri Java ile eşleşti.
Duvar, seyirci ve ayrı dünya davranışı ayrıca sınandı.

Creative ve Survival demoları gerçek kol kullanımından sonra oyuncunun
iki konum paketini ve canlının son konumunu ikinci TCP izleyicisine
ulaştırdı. Fizik seçenekleri kapalıyken dünya blokları hareket etti,
oyuncu ve canlı yerinde kaldı. `--count 1000 --radius 8` ile bekleyen
sahte bağlantı başına 1.396,9 bayt ve görüş takipçisi başına 120,9 bayt
Python tahsisi ölçüldü.

Piston fiziği eklendikten sonra Python 3.15.2’de 1.567 test
358,190 saniyede geçti.

## Overworld sütun yazımı

Üretici, geçici bölüm tamponlarını bölüm numarasıyla doğrudan bulur ve
sütunu tek yerel indeksle yazar. Kuru sütunlar için su yazma çağrısı
oluşmaz. Hız ölçümü Windows’ta Python 3.15.2 ile her sırada 360 farklı
chunk üzerinden yapıldı. Altı tohum ve deniz seviyesi, mağara ve dekor
ayarlarının çeşitli birleşimleri kullanıldı. Her sürüm için üç
tekrardaki ortanca üretim süreleri karşılaştırıldı.

Tohum 42 için ortanca üretim 2,061 ms’den 1,967 ms’ye düştü. Altı
ayarda düşüş %4,6 ile %6,5 arasındaydı. 360 chunk’ın kodlanmış bölüm
verisi birebir eşleşti. 96 chunk’lık ayrı `tracemalloc` denemesinde
önbellek ısındıktan sonra Python tahsisi her iki ölçümde 269.313 bayttı.

Arazi ve piston için 50 odaklı test geçti. Paket kontrolleri bölümdeki
sıvı sayısını ve sonraki blok değişikliklerinin yeni chunk’a yansımasını
da doğruladı.

## Eşya çerçeveleri

Java 26.1’den normal ve parlayan çerçeve için altı yönde 12 doğma
paketi ve çarpışma kutusu çıkarıldı. Eşya ve yön verisiyle sekiz
dönüş için 16 paket ve analog değer Python çıkışıyla eşleşti.
29.873 blok durumu için destek bayrakları 7.469 baytlık tabloda
saklanır.

Dokuz odaklı testte Creative ve Survival yerleştirme, ikinci elden
tüketim, dönüş, saldırı ganimeti, doğru karşılaştırıcı yönü, dünya
yalıtımı ve chunk onayından sonra güncel eşyanın gelmesi doğrulandı.
Tek yuvalı ganimet sağlayıcısı çerçeve ve içeriğini sırayla düşürdü.

Creative ve Survival demo denemelerinde karşılaştırıcı, yerel TCP
sağ tık paketinden sonra 0,088–0,111 saniye içinde yeni seviyeye geçti.
`--no-item-frames` profilinde yerleştirme envanteri tüketmedi.

İzleyici bağlanmadan, aynı yükü taşıyan 512 hareketsiz çerçeveyle
yapılan `tracemalloc` ölçümünde çerçeve başına tutulan Python
tahsisi 1.109,9 bayttan 693,8 bayta indi. Yön geometrisi paylaşılır,
bir hücredeki çerçeveler küçük bir tuple ile indekslenir. Boşta
bekleyen destek işi veya çalışan çerçeve görevi yoktu.

Python 3.15.2’de tam paket 1.576 testi 358,820 saniyede geçti.
Kayıt küçültüldükten sonra çerçeve, redstone ve orta tuş davranışı
41 odaklı test ile yeniden doğrulandı.


## 0.9.0 sonrası çok çekirdekli chunk üretimi

Proje kökünde Python 3.15 ile çalıştırın.

```bash
python -m tools.benchmark_chunk_workers --workers 4 --areas 4
```

Windows 11, CPython 3.15.2, 12 mantıksal işlemci, dört alt yorumlayıcı.
Creative profilinde seed 42 ile dört ayrı 8×8 alanda 256 ışıklı Overworld
chunk'ı üretildi. Mağaralar, yapılar ve yüzey detayları açıktı. Her
grupta 16 chunk vardı, sonraki iki grup önden hazırlandı. Süreye ilk
işçi açılışı ve veri özetleri dahildir. Socket, gerçek oyuncu, ACK,
ağ sıkıştırması ve disk kaydı bu ölçümün dışında kaldı.

| Ölçüm | b2fc8d1 | Düzenleme sonrası |
| --- | ---: | ---: |
| Üretim süresi | 8,991 sn | 6,471 sn |
| Üretim sonrası Windows çalışma kümesi | 270,7 MiB | 173,8 MiB |
| En yüksek çalışma kümesi | 279,4 MiB | 176,3 MiB |
| Üretim sonrası özel taahhüt edilen bellek (PrivateUsage) | 263,5 MiB | 166,2 MiB |

Tablo, aynı koşullarda ayrı süreçlerde yapılan iki ölçümü gösterir.
Son koşuda üretim için 24,953 saniye işlemci zamanı harcandı.
Bu süre, 6,471 saniyelik üretim boyunca ortalama 3,86 mantıksal
işlemcinin tam yüküne denk gelir. Üretimden sonraki iki saniyede
süreç 0,0312 saniye işlemci zamanı kullandı. Bu kısa aralık
uzun süreli boşta çalışma için yeterli bir örneklem değildir.

Ara düzenlemelerdeki ek koşularda 6,497–6,918 saniye ve
173,4–174,7 MiB çalışma kümesi gözlendi. Bölüm, ışık ve yükseklik
haritalarının ayrı SHA-256 özetleri ilk ve son koşuda eşleşti.
Her veri parçasının önüne dört baytlık big-endian uzunluğu eklendi.
Bu sonuçlar uzun süreli bellek artışını veya oyuncu kapasitesini ölçmez.

Ayrı çekirdek ölçümünde `python tools/benchmark_memory.py --count 1000 --radius 8`
ile bekleyen sahte bağlantı başına 1.404,9 bayt ve görüş takipçisi
başına 120,9 bayt kalıcı Python tahsisi görüldü. Bu tracemalloc
ölçümüne içe aktarmalar ve gerçek socket'ler dahil değildir.

### İşçi sayısının etkisi

Aynı 256 chunk için yalnızca `--workers` değeri değiştirildi.
Her satır ayrı bir sürecin tek koşusudur.

| İşçi | Geçen süre | İşlemci zamanı | Üretim sonrası çalışma kümesi |
| ---: | ---: | ---: | ---: |
| 4 | 6,471 sn | 24,953 sn | 173,8 MiB |
| 6 | 6,265 sn | 33,719 sn | 225,2 MiB |
| 8 | 6,491 sn | 48,000 sn | 276,3 MiB |

Üç koşunun da bölüm, ışık ve yükseklik özetleri eşleşti. Altı
işçi bu örnekte 0,206 saniye kazandırdı ve 51,4 MiB ek çalışma
kümesi gerektirdi. Süre farkı tekrarlar arasındaki değişim aralığında
kaldı. Bu makinede otomatik seçim dört işçiyle çalışmaya devam ediyor.

### İlk chunk onayını bekleyen koordinat planı

`python -m tools.benchmark_view_plans` aynı merkezde 20 ayrı planı
bekletip plan başına kalıcı Python tahsisini `tracemalloc` ile ölçer.
Bir grupta 16 chunk vardır ve iki ek grup önceden hazırlanır.
Karşılaştırma için eski yaklaşımın tam koordinat listesi ve grup
dilimleri aynı araçta yeniden oluşturulur.

| Yarıçap | Tam liste ve dilimler | Sırayla üretilen gruplar |
| ---: | ---: | ---: |
| 2 | 3.188 B | 2.948 B |
| 8 | 33.964 B | 6.492 B |
| 16 | 126.716 B | 6.492 B |
| 32 | 510.364 B | 6.524 B |

CPython 3.15.2 ölçümü yalnızca koordinatları ve grup oluşturma
verisini içerir. Paylaşılan sıra dizisi önceden ısıtılır. Ağ paketleri,
asenkron görevler, socket ve arazi verisi ölçümün dışındadır.
Kesintiye uğrayan aktarımda kullanılan ayrı bit dizisinin veri alanı
32 yarıçapında 529 bayttır. Bu sonuçlardan sunucu RAM'i veya oyuncu
kapasitesi çıkarılamaz.

### Deniz tabanı ve kaya geçişleri · 15 Aralık 2026

Windows, CPython 3.15.2, seed 42. Aşağıdaki komut aynı 100 chunk'ı
sırayla üretir. Merkezler blok koordinatlarıyla (-832, -2048),
(-1152, -2048), (-256, -2048) ve (48, -48). Her merkezin çevresinde
5×5 chunk kullanılır. Bunlar kıyıları ve komşu kara biyomlarını da kapsar.

```powershell
python tools/benchmark_terrain.py --layout coasts --count 100 --seed 42
python -m tools.benchmark_chunk_workers --workers 4 --areas 4
```

| 100 chunk, tek işlemde art arda üç tur | Önce | Su altı ve toplu kaya geçişleri sonrası |
| --- | ---: | ---: |
| Tur başına ortalama üretim süresi (ms/chunk) | 13,390 / 12,846 / 12,835 | 13,768 / 12,724 / 12,702 |
| Bu üç ortalamanın ortancası (ms/chunk) | 12,846 | 12,724 |
| Sıkıştırılmamış ortalama bölüm verisi (bayt/chunk) | 18.922,34 | 19.284,52 |
| Üçüncü turun ardından Windows çalışma kümesi | 51,0 MiB | 51,2 MiB |

“Önce” sütunundaki değerler su altı eklenmeden hemen önceki yerel sürüme aittir.
Her iki ölçümde aynı koordinatlar ve işlem başına bir generator kullanıldı.
Süre yalnız `generate` çağrısını içerir. Her çağrıdan sonra bölüm verisi
kodlandı. Üç turun ardından çöp toplama çalıştırılarak işlem belleği
ölçüldü. Tek komut bir tur çalıştırır. Süre farkı turlar arasındaki
değişimden küçük, bölüm verisi yaklaşık %1,9 arttı.

Resifler eklendikten sonra taş ve taban kayası geçişleri bölüm sıkıştırma
öncesine taşındı. Sadece bu optimizasyonun öncesinde ve sonrasında iki
seed, on deniz seviyesi, mağaralar açık ve kapalı, sekiz konumdan
toplam 320 chunk için kodlanmış bölüm verilerinin grup özetleri eşleşti.

Dört işçili ayrı testte 256 ışıklı chunk 8,684 ve 8,516 saniyede üretildi.
Son çalışma kümeleri 177,1 ve 175,3 MiB, tepe değerleri 178,2 ve 176,7 MiB
oldu. Önceki 6,471 saniyelik ölçüm bu oturumda tekrarlanamadı.
Aynı oturumda yüzey ayrıntılarının tamamı kapatılınca tek koşu 8,686
saniye sürdü. Bu kontrol kayaları ve devrik gövdeleri de kapattığından
yalnız resiflerin maliyetini göstermez. Ağ ve oyuncu yükü ölçülmedi.

### Ender Gözü hedef araması · 15 Aralık 2026

CPython 3.15.2 ile `LandscapeGenerator(42)` ve başlangıç koordinatları
`(0, 0)` kullanıldı. İlk arama merkezleri hazırladıktan sonra
`timeit.repeat` ile beş kez 10.000 arama yapıldı.

```python
from timeit import repeat
from mcserver.world import structures
from mcserver.world.landscape import LandscapeGenerator

g = LandscapeGenerator(42)
def locate():
    return structures.nearest_structure(g, 0, 0, kind="stronghold")

print(locate())
print([t * 1_000_000 / 10_000 for t in repeat(locate, number=10_000, repeat=5)])
```

Arama başına süreler 1,816 / 1,817 / 1,836 / 1,833 / 1,820 µs.
Ayrı başlatılan işlemde `_stronghold_centers` bir kayıt tuttu.
`_build_stronghold` ve `_chunk_structures_cached` için çağrı sayısı
sıfır kaldı. Bu ölçüme oyuncunun baktığı bloğun kontrolü, gözün uçuşu,
ağ ve varış yerindeki dünya üretimi dahil değildir.

`python tools/benchmark_memory.py --count 1000 --radius 8` ölçümünde
bekleyen sahte bağlantı başına 1.404,9 bayt, ayrı ölçülen takipçi
başına 121,7 bayt ayrıldı. Bu değerler `tracemalloc` tarafından izlenen
Python tahsisleridir. Uçan gözlerin maliyetini, toplam süreç belleğini
veya oyuncu kapasitesini göstermez.

## 16 Aralık 2026 · End geçitleri

Windows, CPython 3.15.2, tohum 42. `python -m tools.benchmark_end_gateways`
boş bir End dünyasında sırayla 20 geçit açar ve her birini iki yönde kullanır.
Ölçüm öncesinde paylaşılan güvenli iniş verisi yüklenir.

| İşlem | Ortanca | En yüksek |
| --- | ---: | ---: |
| Ana adada geçit açma | 1,091 ms | 2,209 ms |
| İlk kullanım ve dış geçidi kurma | 3,600 ms | 6,589 ms |
| Hazır bağlantıdan dönüş | 1,371 ms | 2,344 ms |

40 uç için değiştirilen chunk sayısı 52 oldu. Oyuncu, ışık modülü, ağ,
istemciye dünya aktarımı ve ejderha savaşı bu ölçüme dahil değildir.
Aynı sırada tam testler ayrı bir süreçte çalışıyordu. Tek koşu cihazlar
arası bir performans garantisi vermez.

Standart `python tools/benchmark_memory.py --count 1000 --radius 8`
ölçümü bekleyen sahte bağlantı başına 1.404,9 bayt ve ayrı ölçülen görüş
takipçisi başına 121,7 bayt verdi. Bunlar `tracemalloc` ile izlenen Python
tahsisleridir. Geçit başına bellek, toplam süreç RAM'i veya gerçek oyuncu
kapasitesi bu ölçümden çıkarılamaz.

Canlı ve binek desteği eklendikten sonra aynı araç 20 çift için yine 52
değiştirilmiş chunk bildirdi. Ortancalar sırasıyla 1,089 ms, 3,585 ms ve
1,253 ms oldu. Senaryo geçit konumunu çözer. Canlı hareketi ve yolcu paketleri
bu sürelerin dışındadır. Ayrı bir doğruluk testinde aynı anda bir geçide
100 canlı, komşu geçide bir canlı kondu. İlk geçit iki aday tuttu. İlk aday
kaldırıldığında ikinci aday ve komşu geçitteki canlı geçebildi. Yayın
tamamlandığında bekleyen temas kalmadı.

## 16 Aralık 2026 · Park edilmiş araçlar

`python -m tools.benchmark_vehicle_idle --count 100 --seconds 10` ile
Windows üzerinde CPython 3.15.2 kullanıldı. Düz platformda 50 tekne ve
50 vagon hazırlandı. İki koşul da aynı güncel kodu kullanır.

| Koşul | Duvar saati | Süreç CPU süresi | Araç adımı |
| --- | ---: | ---: | ---: |
| Otomatik, tüm araçlar park halinde | 10,0071 sn | 0,015625 sn | 0 |
| Elle saniyede 20 adım | 10,0095 sn | 0,218750 sn | 200 |

Park senaryosunda çalışan araç görevi yoktu. Tek bir destek bloğu
kaldırıldığında yalnız üzerindeki araç uyandı ve alt zemine oturunca görev
yeniden sonlandı. Karşılaştırma elle güncellemenin maliyetini gösterir.
Önceki sürümle hız farkı bu koşudan çıkarılamaz. Ayrı bir süreçte testler
çalışıyordu. İşlemci sayacının çözünürlüğü düşük ve sonuç tek koşuya ait.
Gerçek oyuncu, ağ ve dünya üretimi yükü dahil edilmedi.
