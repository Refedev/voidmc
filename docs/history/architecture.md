# Mimari kararlar

[VoidMC](../../README.md) · [Güncel belge](../../ARCHITECTURE.md)

> Bu arşiv geliştirme sırasında tutulan notları içerir. Her bölümün sonuçları, varsayılanları ve açık işleri ilgili aşamaya aittir.

## Hava durumu

`WeatherModule` yalnız yapılandırılmış instance'lar için yağmur ve
gök gürültüsü seviyesi tutar. Geçişler 26.1'in float32 tik adımlarını
kullanır. Uç değerler ortak geçiş tablolarını paylaşır. Sabit hava
iki sayı ile tutulur. Yağmur ve gök gürültüsü sayaçları
`advance_weather` kuralına göre birlikte durur ve kaldığı yerden devam eder.

Her instance için en çok bir sonraki süre bekler. Oyuncusuz
dünyadaki yumuşak geçiş yalnız bitişte işlenir. Bağlanma, yeniden doğma
ve modül kapanışında bağlantı, güncel seviyeleri yazma kilidi altında
aynı sırayla alır. Geçişler yalnız hava durumu paketleriyle taşınır.

`LightningModule` isteğe bağlıdır. Bir fırtına, uygun oyuncu varken tek
zaman kaydı tutar. Geometrik seçim, her onaylı simülasyon chunk'ı için
tik başına uygulanan 100.000'de bir denemenin boş geçecek kısmını atlar.
Çakışan oyuncu alanlarında chunk'ı ilk uygun oyuncu temsil eder. Fırtına
dışında açık yıldırımlar ve paratoner darbeleri bitince kuyruk boşalır.
Görünüm kayıtları yalnız aktif yıldırımlar için ayrılır. Çarpma,
paratoner ve bakır değişimlerini tek blok işlemiyle kesinleştirir ve
mevcut chunk önbelleği geçersizleştirme yolunu kullanır.

`PrecipitationModule`, gönderilmekte olan bölüm paletlerinden ve biyomlardan
kar, donma veya kazan adayı olabilecek chunk’ları seçer. İndekste her aday
chunk için bir bit maskesi tutulur. Karar anında hareketi engelleyen en
yüksek blok ve güncel biyom okunur. Kuşkulu blok ışığı, kurulu ışık
modülünden doğrulanır. Dünya başına tek zaman kaydı, `random_tick_speed`
kadar 48’de bir denemeyi geçerli chunk’lara dağıtır. ACK gelmeden ve
simülasyon mesafesi dışındayken aday işlenmez. Blok veya biyom düzenlemesi,
mevcut önbellek geçersizleştirmesi üzerinden adayı yeniden değerlendirir.

## Dünya sınırı

`WorldBorderModule` yalnız yapılandırılmış instance'lar için bir
değişmez durum tutar. Çap geçişi, monoton saatten 20 Hz'lik tik
hesabıyla okunur. Java 26.1'de hareketli sınırın sunucu çarpışması
bir önceki tikin kenarlarını kullanır. İstemciye güncel çap, hedef çap
ve kalan tik sayısı gönderilir. Gönderim yazma sırasına geldiğinde
durum yeniden okunur. İlk giriş ve dünya yenilemesi tam kurulum alır.

Kenar düzeltmesi kabul edilmiş hareketi ve düşüş takibini sürdürür.
Oyuncunun blok işlem planı kesinleşirken etkilenen koordinatlar tekrar
denetlenir. Vitals verilen kurulumda, daralan sınırın hareketsiz bir
oyuncuya ulaşacağı an tek bir süre kaydıyla hesaplanır. Yalnız hasara
maruz kalan oyuncular için kısa aralıklı işlem yapılır. Boşta çalışan
bir sınır döngüsü yoktur.

## Ender Sandığı

Her oyuncu UUID'si için en çok bir kişisel depo bulunur. Boş depolar
ortak 27 elemanlı tuple kullanır. İlk eşya girdiğinde yuva listesi
açılır. Açık pencere, fiziksel sandığın konumunu ayrı tutar. Kapak
sayısı konuma göre hesaplanır. İçerik yalnız ilgili oyuncunun
pencerelerine gönderilir.

Ender penceresi varken blok commit aboneliği kaldırılan bir sandığı
eşzamanlı olarak işaretler. Bir click olayı beklerken sandık kaldırılıp
yeniden yerleştirilse bile eski pencereyle işlem kesinleşmez. Depolama
sınırları, eşya ve oyuncu envanteri birlikte değiştirilmeden önce
denetlenir. Bağlantı kesilince dolu depo UUID ile erişilebilir kalır.

Sandıklar ve bakır varyantları, giden chunk paletinde seçilen blok
durumlarından boş blok varlığı kaydı alır. Eşleşmeyen paletlerde
4.096 blok indeksi atlanır. Aynı okuma yordamı düz, fiziksel ışıklı
ve eski byte generator görünümünü destekler.

## Çift sandık

İlk açılışta her fiziksel yarı için 27 yuvalı bir depo açılır. Çift sandık görünümü
iki depoya bağlanır. İlk 27 yuva Java 26.1'in `right` olarak
işaretlediği yarıya gider. Sağ ve sol yarı içerik revizyonlarını ayrı
artırır. Ortak pencere bir düzenleme kesinleşmeden önce iki revizyonu da
denetler. Birleşme sırasında dünya işlemi iki blok durumunu birlikte
yazar. Ayrılınca ortak pencere kapanır. Kalan yarıya yeniden tıklayan
oyuncu o yarının 27 yuvasını görür.

Etkin sandık kapakları chunk başına seyrek tutulur. Kapak paketi yayımlanmadan
önce güncel blok türü ve izleyici sayısı okunur. Geç gelen bağlantı,
ilgili chunk'ı onayladığında açık kapağı alır. Normal ve bakır kapak
sesleri yerel yakınlığa göre iletilir. Tuzaklı sandığın açık izleyici
sayısı, kurulu redstone modülünü komşular için uyandırır. Her yarı en
fazla 15 güç verir ve doğrudan altında duran iletkeni besler.

## Huni

`HopperModule` blok konumlarını chunk anahtarına göre indeksler. Var olan
huniler, giden chunk’ın blok varlığı satırları hazırlanırken keşfedilir.
Oyuncu menüyü açınca veya ilk eşya yerleşince depo ayrılır. Boş depolar ortak
beş yuvalı tuple kullanır. Blok, komşu depo, eşya veya onaylı görüş
değiştiğinde yalnız ilgili huniler bir kez zamanlanır. Dolu ya da kapalı
hat, bir sonraki ilgili değişikliğe kadar kuyruktan çıkar.

Aktarım önce çıkışa, sonra üstten içeri denenir. Kaynak ve hedef yuvaları
tek event-loop adımında güncellenir. Menü ve eşya paketleri commit'ten
sonra mevcut yayın yollarından geçer. Fırın yüzleri, pişirme hesabı ve
sayaçları aynı fırın deposunu kullanır. Ham blok değişimi eski huniyi
eşzamanlı olarak ayırır ve bekleyen tıklamaların o konuma yazmasını önler.

## Tabelalar ve block entity aktarımı

`SignsModule` içeriği dünya ve chunk anahtarı altında seyrek tutar.
Değiştirilmemiş tabelalar ortak boş değeri kullanır. Metin, renk,
parlama ve balmumu değiştiğinde iki yüzün Java 26.1 NBT etiketi
bir kez üretilir. Varsayılan sınırlar sunucu başına 4.096 kayıt ve
4 MiB etiket, chunk başına 256 kayıt ve 128 KiB etikettir. 256 eşzamanlı
düzenleme kilidi için bir zamanlayıcıya ihtiyaç duyulmaz. Oyuncu
uzaklaştığında, ayrıldığında veya tabela değiştiğinde kilit bırakılır.

`Server.provide_block_entities(provider)` bir sağlayıcıya chunk
satırlarını ve güncel blok verisini sağlama imkânı verir. Chunk
paketi önbelleğinin anahtarı etiketleri de içerir. Fiziksel ışık
açıkken aynı satırlar ışıkla hazırlanmış pakete eklenir. Genel
taşıma sınırı chunk başına 1.024 satır ve 1 MiB etiket yüküdür.
ACK bekleyen blok durumu ve metin değişiklikleri bir konum girdisini
paylaşır. Önce son blok durumu, ardından yazma sırası geldiğinde
okunan güncel etiket gider.

## Temel redstone

Redstone meşalesi yalnız bağlandığı bloğu giriş olarak okur. Güç değişimi,
diğer devre elemanlarıyla paylaşılan kuyrukta iki tiklik iş açar. Sönmüş
meşale için son sönüş tikleri konuma göre seyrek tutulur. Eski kayıtlar
sonraki meşale işleminde ayıklanır. Yanma sonrası uyanma da aynı konumun
tek kuyruk kaydını kullanır. Yer ve duvar desteği için 26.1’in sıkıştırılmış
durum tablosu kullanılır.

Tekrarlayıcı ve karşılaştırıcı aynı sınırlı zaman kuyruğunu kullanır.
Tekrarlayıcının geçişi giriş değiştiğinde yazılır. Kısa darbe sona erse de
yazılan geçiş çalışır. Yan kilit geçiş anında yeniden örneklenir. Aynı oyun
tikine düşen geçişler Java öncelik sırasına göre işlenir.

Karşılaştırıcı blok tipi, modu ve yönü chunk durumunda bulunur. Dünya
başına seyrek kayıtta yalnız sıfırdan büyük analog çıkış tutulur. Depo
yuvaları değişince doğrudan veya bir iletken arkasındaki karşılaştırıcı
uyandırılır. Çift sandığın iki yarısı aynı toplam doluluğa katkı verir.
Analog seviye değişirken blok durumu aynı kalabilir. Bu durumda toz ve
ön komşular yine güncellenir. Blok varlığı satırları yalnız karşılaştırıcı
konumu kayıtlı chunk’ların paletinde aranır.

Eşya çerçevesi blok deposuna yazılmaz. Kapasiteli varlık deposu konuma
ve yöne göre seyrek indeks tutar. Paylaşılan varlık yayını çerçeveyi
chunk onayından sonra gönderir. Çerçevenin içeriği veya dönüşü değişince
yalnız ilgili karşılaştırıcılar uyandırılır. Destek ve boşluk,
yakındaki bloklar değiştiğinde denetlenir. Düşen eşya kapasitesi
yetmiyorsa mevcut sıra boş yer açıldığında tekrar dener.

Piston her hareketi en çok 12 blokluk bir bağımlılık planı olarak çözer.
Başlangıç ve bitiş, blok deposuna iki atomik işlem olarak yazılır.
İki geçiş aynı konumun tek zaman kuyruğu yuvasını kullanır. Geçici
hareket satırları yalnız hareket süresince ilgili chunk’larda tutulur.
Mevcut izleyiciler blok eylemini, hareket sırasında chunk alanlar ise
ilgili blok varlığı verisini alır. Kuyruk boşken piston için görev çalışmaz.

Pistonun iki çarpışma adımı da aynı kuyruk yuvasını kullanır. Geçici
şekiller yalnız hareket eden blokların chunk indeksinden okunur.
Oyuncu düzeltmesi hızı ve hareket oturumunu korur. Takip edilen
canlılar konum ve hızını mevcut fizik sağlayıcısından yayımlar.
Bir gövdeye tek tikte aynı eksende toplam en çok 0,51 blokluk piston
hareketi uygulanır. Bu sayaçlar hareket bitince temizlenir.

`RedstoneModule`, eski ve yeni blok durumlarını isteğe bağlı commit
aboneliğinden alır. Eski biçimi kullanan dinleyicilere dört alan gider.
Yerleşik kontrol durumları, doğrudan güç ve komşu gücü, iletkenlik,
plaka desteği ve temas kutuları kurulu Java 26.1 dosyasından çıkarılır.
İletkenlik ve plaka desteği iki bit dizisiyle paylaşılır.
Kontrol ve alıcı kayıtları, ortak durum tablosu üzerinden blok türü
başına bir kez tutulur. Aynı yönlere güç gönderen durumlar sinyal
dizisini paylaşır.

Sinyal değişikliği yalnızca komşu alıcıları ve doğrudan beslenen
iletkenin komşularını kuyruğa alır. Modül iki kapı yarısını birlikte
kesinleştirir ve trapdoor değişikliğinde su durumunu korur. Lamba
gücünü kaybettikten dört tick sonra söner. Düğme ve plaka yeniden
kontrolleri türlerine göre zamanlanır. Mesafe ve temas taraması
etkin hücreler ve sağlayıcıların var olan entity indeksleriyle
sınırlıdır.

Toz, güç seviyesini ve dört bağlantı yönünü dünyanın mevcut blok durumunda
tutar. Java 26.1'den çıkarılan 9.512 baytlık tablo destek yüzeylerini,
bağlantı kurallarını ve tozun 1.296 durumunun sinyal özelliklerini içerir.
Her 16×16×16 bölüm için izlenen teller bir bit dizisiyle tutulur. İş
bekleyen bölümlerde ek diziler, gücü ve bağlantı şeklini yeniden
hesaplamak gereken konumları işaretler. Sıradaki bölümden en fazla
20 konum tek blok işleminde güncellenir. İletkenlerden gelen harici
güç hesabı tozun kendi çıkışını dışarıda bırakır. Böylece son kaynağı
kaldırılan bir halka söner.

Varsayılan sınırlar 2.048 zamanlanmış anahtar, 1.024 temas
sensörü ve tel içeren 1.024 bölümdür. Tüm teller güncelleme için
bir ek zamanlayıcı anahtarını paylaşır. Bekleyen iş bitince çalışan görev
kapanır. Düğme etkileşimi blok commitinden önce süre için yer ayırır. Sınır
dolduğunda `capacity_hits` artar. Ham blok API'siyle eklenen
sensör ve alıcılar için yer açıldığında uygulama `refresh_at`
ile yeniden kontrol isteyebilir. Yayın, bağlantının yazma kilidini
alınca güncel blok durumunu okur ve mevcut blok paketlerini kullanır.

## Oyun kuralları

`GameRulesModule` 26.1’in yerleşik değer tiplerini kullanır. Ekrana
uygulanmış 16 kural ve uygulamanın açıkça üstlendiği ek kurallar
gider. Yerleşik değerlerden ayrılan ayarlar dünya başına seyrek
bir sözlükte, durdurulmuş saatlerin hızı da aynı dünya sınırı içinde
saklanır. Modül kurulunca kendi varsayılanları ve `defaults` ayarları
etkin olur. Çekirdek bu modülü ve oyun kuralı verisini kendiliğinden
yüklemez.

Ağdan gelen bir paketteki bütün değerler önce doğrulanır. Geçersiz,
tekrarlı ya da ayarlanamayan giriş bütün düzenlemeyi durdurur.
Kurallar ve varsa saat hızı birlikte kesinleşir. Tek
`GameRulesChangedEvent` sonrasında uyku, iyileşme ve doğal doğma
planları yeniden değerlendirilir. Bekleyen bir akış işlemi, kaynak
kuralı değişirse güncel kuralla tekrar planlanır. Saat güncellemesi
var olan sürüm kontrolüyle yayınlanır. Ek bir genel tick döngüsü
veya zamanlayıcı kurulmaz.

İstemci menü yetkisini yerleşik entity durum paketinden alır.
Sunucu okuma, yazma ve paketi gönderme anında uygulamanın
yetki kararını kontrol eder. `refresh_editor_access(player)` açık
bağlantının yetkisini günceller. Modül kaldırılırken menü yetkisi
geri alınır. Varsayılan sınırlar 64 değişiklik içeren dünya ve
32 yetkili bağlantıdır.

## İlerleme ağacı

`AdvancementsModule` uygulamanın tanımlarını bir kez kodlayıp
oyuncular arasında paylaşır. Ebeveyni bulunan kayıtlar ebeveynden
sonra tanımlanır. Her koşul grubu kendi içinde VEYA, gruplar birlikte
VE olarak değerlendirilir. Oyuncu başına yalnızca tamamlanmış koşulların
milisaniye zaman damgaları saklanır. Çevrimdışı profiller sınırlı bir
kuyrukta kalır. Aynı UUID’nin ilerleme sahibi tek bağlantısı vardır.

İlk paket ağacı ve mevcut ilerlemeyi aktarır. Sonraki paketler değişen
hedefleri içerir. Yazma kilidi alınırken güncel değerler okunur.
Bir hedefin tamamlanma bildirimi, son gönderilen durum ile güncel
durum arasındaki ilk tamamlanma geçişinde açılır. İptal edilen
yazımın ilerlemesi bir sonraki senkronizasyona kalır. Ekran sekmesi
istekleri görüntüsü olan kökleri seçer. Modül kaldırılırken bağlı
istemcilerin ağacı sıfırlanır. Arka plan döngüsü veya disk işi yoktur.

`tools/build_advancement_fixtures.py` Java 26.1’in üç paket kimliğini
ve sekiz örneği doğrular. Simgenin `ItemStackTemplate` alan sıralaması
kimlik, miktar ve bileşen yamasıdır.

## Oyuncu istatistikleri

`StatisticsModule` kurulduğunda 26.1’in `ClientCommand.REQUEST_STATS`
isteğini karşılar. Her yanıt, değişmiş sayaçların kategori kimliğini,
ilgili kaydın kimliğini ve güncel toplamı VarInt üçlüleriyle taşır.
Değişiklik yoksa boş istatistik paketi gönderir. Paket yazma kilidi
alındığında güncel değerleri örnekler. Başarılı yazımdan sonra yalnızca
gönderilen değeri hâlâ taşıyan sayaçların bildirimini temizler. Kalan
bildirim yoksa kümenin ayırdığı geçici alanı geri verir.

Her profil tek bir tamsayı anahtara paketlenen sayaçları seyrek bir
sözlükte tutar. Değişen sayaçların kümesi bağlantıya aittir. Oturum
açıkken profil düşürülmez. Kapasite dolduğunda en eski ayrılmış profil
çıkarılır. Ayrılmış profil kalmadığında yeni bağlantının istatistik
isteğine boş cevap verilir. Aynı UUID için bir bağlantı profili tutar.

Oyun süresi sunucunun monoton 20 Hz zamanından okuma, uyku, ölüm,
yeniden doğma ve ayrılma sırasında hesaplanır. Modül görev veya tick
döngüsü oluşturmaz. Envanter, dünya ve eşya değişiklikleri oyun
modüllerinin mevcut işlemlerinde kesinleşir. Sayaçlar aynı işlemin
bitiminde güncellenir. `tools/build_statistics_data.py` sabitlenmiş
26.1 dosyasından iki paket kimliğini, dokuz sayaç kategorisini ve
paylaşılan blok/eşya kayıtlarının sırasını doğrular.

## Oyuncu havası

`BreathingModule` oyuncunun göz koordinatını, pozunu ve bulunduğu
sütunun gerçek su yüksekliğini birleştirir. Akış seviyesi ve üst hücre
hesaba girer. Ateş ve nefes bileşenleri aynı kompakt sıvı tablosunu ve
yükseklik hesabını kullanır. Bir oyuncu aynı göz hücresinde kaldığında
su yüzeyi değeri saklanır. Ham blok değişimi göz hücresini veya bir
üstünü etkilerse yalnız ilgili sütun yeniden örneklenir.
Sütundaki ilk oyuncu doğrudan saklanır. Oyuncular aynı sütunu
paylaştığında küçük bir küme kullanılır.

Modül, ayarlanan sayıda oyuncu izler ve aynı anda en fazla dört işi
yürütür. Hava azalırken veya dolarken her vade bir oyun tick’i işler.
Gecikmiş ağ yazımı birikmiş hasar turu üretmez. İlk oyuncuyla bağlanan
blok gözlemcisi son oyuncuyla kaldırılır. Eşya bileşeninden okunan
Respiration seviyesi kask değişene kadar saklanır.

Sahibin hava metadatası yazma kilidinde yeniden doğrulanır. Varsa
görünürlük bileşeni aynı durumu chunk’ı onaylamış ve oyuncuyu görmüş
istemcilere iletir. Sonradan katılan izleyici o anki hava değerini
oyuncu entity’siyle alır. Boğulma sağlık işlemi, konum veya su değişirse
geçerliliğini yeniden denetler. Dünya sıfırlaması ve ölüm izlemeyi
kaldırır. Yeniden doğmada hava 300’den başlar.

## Seyrek yüzey oluşumları

`LandscapeGenerator` 32 × 32 blokluk hizalı hücrede en fazla bir kaya
veya devrilmiş gövde planı üretir. Plan hücrenin içinde kalır ve aradaki
16 blokluk chunk sınırlarını aşabilir. Üretici en son sorgulanan tek planı
tutar. Seed veya deniz seviyesi değiştiğinde planı bırakır. Mağara ayarı
plan anahtarına girer. Uygulama generator ayarını değiştirirse mevcut
chunk önbelleği için `Instance.invalidate()` kullanır.

Kaya kesiti, kuru ve sağlam sütunlarda zeminin küçük kot farklarını
izler. Devrilmiş gövde için birbirine dik iki yatay yön sınanır. Zemin
koşulları her parçada sağlanır. Plan gövdeyi ayakta duran ağaçlardan
uzakta konumlandırır.
Üretici en çok dört blokluk kısa palet dizilerini ham bölüm tamponuna
yazar. Tek blok sorgusu aynı plan ve sütun kurallarını kullanır.
Ayakta duran ağaç gövdeleri çakışan hücrelerde önceliğini korur.

2D kafesin yatay interpolasyonu iki ağırlıklı çarpımı cebirsel olarak
tek çarpıma indirir. Bölüm paleti yalnız kullanılan en büyük byte
indeksine dek sayım yapar. Bu iki adım eski palet sırasını ve sayıları
korur. Yüzey oluşumları mevcut bölüm tamponunu kullanır ve chunk
üretirken hesaplanır.

## Uyku ve yeniden doğma

`SleepModule` sadece uyuyan oyuncular için yatak işgali tutar. Yatağın iki
yarısı aynı blok işleminde güncellenir. Ham blok değişimi, hasar, ayrılma
veya yetkili teleport uyku kaydını sonlandırabilir. İlk uyku ile eklenen
blok gözlemi son uyku bittiğinde kalkar. Dünya başına tek son tarih derin
uyku eşiğini veya sabahı bekler. Gece geçişi `Instance.set_time` üzerinden
mevcut saati ve yayınını kullanır.

Görünürlük modülü uyku pozunu ve isteğe bağlı yatak koordinatını aynı
metadata güncellemesinde yollar. Poz temizlenirken önceki yatak koordinatı
boş değerle yayınlanır. Geç katılan istemci aynı durumu alır.

Doğma noktası kaydı oyuncunun normal başlangıç konumundan ayrıdır.
Doğma işlemi önce eski chunk grubunun ACK’ini bekler. Gecikme sırasında
değişmiş olabilecek yatak ve güvenli çıkış geometrisi, yeni dünya görünümü
başlamadan hemen önce yeniden okunur. Uygulama açık bir doğma koordinatı
verdiyse o konum kullanılır. Saf yatak sorguları 26.1 çarpışma kutularını ve
blok durumu başına dört bitlik ortak sınıflandırmayı kullanır.

Yeniden doğma ve End dönüşü için çözümleyici, önceki üçlü sonucun
yanında `WorldArrival` da döndürebilir. Böylece hedef dünya son chunk
onayından sonra seçilebilir. Taşıma kodu çapa veya yatak kuralı bilmez.
`MechanismsModule` yükü ve çarpışmaları son kez denetler. Blok durumu
beklenen değerle eşleşirse yükü tek işlemde azaltır. Eski görünüm
ayrıldıktan sonra değişiklik gözlemcilere ve ışık modülüne bildirilir.
End dönüşü aynı konum aramasını yük azaltmadan kullanır.

`tools/ExportSleep.java` orijinal 26.1 sürümündeki 25 konumu ve
30 örneğin sonuçlarını çıkarır. `tools/build_sleep_data.py` boyutların
`respawn_anchor_works` değerini de okur. Örnekler yalnızca testlerde
yüklenir. Çapa için yeni bir zamanlayıcı veya arka plan görevi yoktur.

## Ender Gözü ve kale araması

`nearest_structure(..., kind="stronghold")` yalnızca tohumdan üretilen
dokuz konumu karşılaştırır. Arama ve üretim portal merkezini aynı
fonksiyondan alır. Başlangıç çevresinde atlanan alanın sınırı en küçük
halka yarıçapı ve oda boyutlarından türetilir. Şablonlar yalnızca
kesişen chunk sorgularında açılır. Çakışmalarda tek blok sorgusu son
yazılan şablona öncelik verir.

`ThrowablesModule` içindeki gözler mevcut uçuş görevini paylaşır.
Hedef ve eşya bilgisi yalnızca gözlerde tutulur. Yörünge listesi
oluşturulmaz. Paket yazılırken dünya ve onaylı görüş tekrar denetlenir.
Kırılmayacak göz için ayrılmış eşya kapasitesi uçuş sonunda kullanılır.
Dünya veya modül kaldırılırsa rezervasyon bırakılır. Hareket örnekleri
`tools/ExportEnderEye.java` ve `tools/build_ender_eye_fixtures.py` ile
yerel 26.1 sürümünden üretilebilir.

## Olta ve av ganimeti

`FishingModule` oyuncu başına en çok bir şamandıra tutar. Son tarih kuyruğu
aynı anda en çok dört geri çağrı çalıştırır. Uçuş, su hareketi ve ısırma
süresi etkin şamandıra için ilerler. Yerdeki şamandıra destek değişimini
veya ömrünün dolmasını bekler. Onaysız chunk sınırında hareket durur ve
bir sonraki görüş onayı ile devam eder. Son olta kalktığında blok gözlemi
ve zamanlama bırakılır.

Olta ve oklar blok ışınını ortak geometriden okur. Blok yerleştirme, kova
ve tarım kuralları aynı geometrinin üzerinde ayrı bileşenlerdir.

Şamandıra sahibinin ID’si doğma paketinde gönderilir. Hedef ID’si ve
ısırma durumu geç izleyiciye de iletilir. İzleyicinin şamandıra sahibini
bildiği doğrulanır. Oyuncu çekildiğinde yerel istemcinin çekme efektini
uygulayıp uygulamayacağına göre doğrudan hız paketi seçilir.

Açık su denetimi 5×4×5 hücreyi kapsar ve blok başına iki bitlik ortak
sınıflandırmayı kullanır. Ham blok yazımı yakın denetimi geçersiz kılar.
Ganimet ve XP yerleri ayrılır, olay iptali ve envanter değişikliği tekrar
denetlenir, ardından eşya, XP ve dayanıklılık beklemeden kesinleşir.
Kapasite doluyken tamamlanamayan çekme oltayı ve ısırma durumunu korur.
Hazine büyülerinin adayları ve uyumsuzlukları 26.1 arşivinden çıkarılır.
Büyülü kitapların saklı büyüleri ortak sınırlandırılmış eşya kodlayıcısından geçer.
Modül kendi rastgele sayı üretecini kullanır. Azami aşınma denk geldiğinde
ganimetin dayanıklılığı en düşük kullanılabilir değerde tutulur.

## Doğal büyüme ve blok etkileşimleri

`NaturalGrowthModule` ekin, kamış ve tarla adaylarının yerini bölüm başına
4.096 bitlik bir tamsayıyla tutar. Boş paletleri ve aday içermeyen bölümleri
atlar. İndeks zaten hazırlanmış chunk baytlarından çıkar. Gerekirse okuma
bölümler arasında event loop'a dönerek ilerler. Çekirdeğin eşzamanlı blok
gözlemcisi aktif indeksi günceller ve okuma sürerken gelen son değişiklikleri
birleştirir.

Bir bölümün son tarihi yalnız onaylı simülasyon izleyicisi varken
kurulur. Modül 26.1'in varsayılan bölüm başına üç denemesindeki seçim
olasılığından bir sonraki isabete kadar olan bekleyişi hesaplar. Son
izleyici alanı terk ettiğinde indeks ve bekleyen işler bırakılır.
Rastgele sayı dizisi modüle aittir. Tek kuyruk aynı anda en çok dört
geri çağrı yürütür. Eski ışık veya blok bilgisine dayanan plan dünyaya
yazılmaz. Büyüme mevcut atomik blok yazımını ve izleyici yayınını kullanır.

Çapa ve kemik tozu işlemleri mevcut atomik blok ve envanter planını
kullanır. Plan dayanakları, hedefleri ve meyve hücresini okur. Asılı kök
için eşya kapasitesi blok değişmeden ayrılır. Yerleştirme ışık gerektiriyorsa
isteğe bağlı ışık sağlayıcısının ham değerleri ile ışık revision'ı denetlenir.
Başarılı kemik tozu kullanımı pancarın yaşını değiştirmediğinde de tüketim
ve dünya efekti aynı doğrulamadan geçer.

Java 26.1'de doğrulanan tohum eşlemeleri mevcut kompakt eşya tablosundadır.
Ekin dayanakları ve çapa verisi kurallar arasında paylaşılır. Yerleştirme ve
kemik tozu için bitki başına kayıt veya zamanlayıcı ayrılmaz. Meyvesini
kaybeden bağlı sap olgun sapa döner. Sap dönüşümleri eşya ganimeti üretmez.
Suya kapılan ekinler mevcut ganimet tablosunu ve eşya sağlayıcısını kullanır.

`BlockInteractionRules` nilüfer için kaynak sıvı ve outline ışını kullanır.
Işın ve dayanak okumaları yerleştirme planının beklenen durumlarına girer.
İki el de aynı blok ve envanter kesinleştirmesini kullanır. Kova kaynağı
alırken kendiliğinden kırılan nilüferin ganimeti yer değişikliği ile aynı
anda ayrılır. Native still/flowing ayrımı mevcut kompakt sıvı bilgisinden
hesaplanır.

`SugarCaneSupportModule`, oyuncu ve sıvı işlemlerinde değişen bloğun altı
doğrudan komşusunu son durum üzerinden inceler. Geçersiz dayanak için
işlem kesinleşmeden kuyruk kapasitesi ayırır. Bir tick sonra bloğu ve
dayanağı tekrar okur. Üst kamış için aynı kuyruk kaydını yeniden kullanır.
Kurulu eşya modülünün kapasitesi doluysa kırmayı yapmadan kontrolü saklar.
`queue.resume()` bekleyen işi sürdürür. Dünya ve modül kaldırılırken
kayıtlar temizlenir. Boşta görev ve genel blok taraması oluşmaz.

`FarmVariantsModule`, inek, domuz ve tavuk için metadata anahtarını ve serializer'ı 26.1 verisinden alır. Görünüm değerini sunucunun configuration sırasında gönderdiği registry sırasından çözer. Tür ve görünüm başına bir metadata tuple'ı paylaşılır. Ilıman görünümün varsayılan değeri tutulmaz. Modül en fazla `max_changed` aktör için küçük bir tamsayı saklar. Canlı ve izleyici kaydına alan eklemeden mevcut metadata yayınını kullanır.

Doğal doğma, yumurta, çiftleşme ve demo komutu görünümü ilk ağ yayınından önce hazırlar. Kaynak tüketimi ve yaş kaydı görünüm için kapasite ayrıldıktan sonra kesinleşir. Ebeveynin görünümü veya yünü bekleyen bir olay sırasında değişirse revision kontrolü eski işlemi iptal eder. Koyun yünü ürün sağlayıcısında tutulur. Boya karışımı tablosu 256 bayttır. Doğum rengi tablosunu iki modül paylaşır. Veri kurulumda yüklenir. Görünüm modülü görev, periyodik tarama veya kuyruk kurmaz.

Canlıdan veya dünyadan kaldırılan görünüm kayıtları eşzamanlı temizlenir. Yayındaki görünüm değişikliği izleyici kilidi altında güncel değeri okur. Modül kaldırılırken değişmiş canlılara ılıman görünüm iletilir. Koyunların mevcut yünü ürün sağlayıcısında kalır.

`PassiveSpawningModule` mevcut yaşayan varlık, blok ve ışık sağlayıcılarını kullanır. Yüklendiği onaylanan chunk'larda sınırlı aday sütunları tarar. Aday yüksekliği `MOTION_BLOCKING_NO_LEAVES` bayraklarından seçilir. Her sürünün türü biyomun tam ağırlık tablosundan bir kez seçilir. Blok, çarpışma, mesafe, ham ışık ve nüfus bütçesi kesinleştirmeden önce tekrar kontrol edilir. Kanca sırasında değişen biyom veya ışık revision'ı öneriyi geçersiz kılar.

Bir aday ışık sorgusundan ve olay kancasından önce kapasite ayırır. Fizik, otlama ve koyun rengi ilk ağ yayınından önce aynı eşzamanlı kayıtta hazırlanır. Aktivasyon kapasitesi dolarsa aday temizlenir. Işık çağrısı mevcut sınırlı sağlayıcıyı ve güncellenen snapshot'ları paylaşır. Doğma bileşeni chunk başına kalıcı kayıt tutmaz. Aramayı tek görev yürütür. Görev nüfus dolunca veya uygun oyuncu kalmayınca durur ve sonraki onay veya hayvan kaybında yeniden başlayabilir. `Server.observe_instance_removals` isteğe bağlı eşzamanlı temizleme aboneliği, kaldırılan dünyaya ait otomatik sürüyü ve seçim girdisini bırakır.
`LandscapeGenerator` mevcut 2D yükseklik, kıta, sıcaklık ve nem değerlerinden
sığ bataklık sütunlarını seçer. Bu sütunlarda tekil okuma ve chunk üretimi
aynı yüzey, bitki ve ağaç kurallarını kullanır. Kamış adayı komşu sulara
yalnızca zemin uygun olduğunda bakar. Chunk içindeki komşular hazır yükseklik
dizisinden okunur. Sınırı geçen az sayıdaki sorgu skaler yükseklik hesabını
kullanır. Nilüfer su yüzeyinin üstüne yazılır. Bitki hücrelerinin sıvı bayrağı
kapalı kalır. Ateş böceği çalısının ışığı mevcut ışık tablosundan gelir.

Blok kimlikleri, palet ve düşey yazım dizileri üreticiler arasında tembel ve
salt okunur paylaşılır. Seed'e bağlı örnekleme önbelleği her üreticide ayrıdır.
Dört olası taç yarıçapı ve sınırlı ağaç düzeni yeniden kullanılır. Bu süsleme
herhangi bir arka plan görevi gerektirmez.

`LandscapeGenerator.find_dry_spawn` açılışta deterministik sütun örnekleri arar. İlk dört halka birer blok aralıkla, uzaktaki halka kenarları dört blok aralıkla örneklenir. Zemin deniz seviyesinin üstünde ve sağlam olmalı. Ayak ve baş hücrelerindeki dekor da incelenir. Sorgular mevcut skaler generator yolunu kullanır ve chunk üretmez. Demo ve survival örneği bu seçimi dinlemeye başlamadan yapar. Açılış zombisi en yakın bakış yönünden başlayarak destekli, çarpışmasız ve sıvısız bir hücre arar.

`SheepGrazingModule` açıkça seçilmiş koyunlar için sınırlı slotted kayıt ve tek DeadlineQueue tutar. Native 0,1s AI fırsatlarının Bernoulli bekleyişi ters CDF ile tek geometrik son tarihe indirgenir; 10Hz boş sorgu yoktur. Animasyon/ısırma/bitiş süreleri aynı sürümün gerçek GoalSelector/EatBlockGoal izinden gelir. Yüklü izleyici yokken son tarih ve faz durur. Hücre geçişleri `entities.observe_cell_changes` ile bildirildiği için fizik veya move API'siyle yüklenmemiş chunk'a girme de süreyi durdurur. Aynı chunk'taki hareket hücre setini yeniden oluşturmaz; abonelik tuple'ı yalnız abonelik varken ayrılır, en çok 16 callback vardır.

Isırma hedefin güncel konumundaki native bitki/çim durumunu tekrar okur. AnimalGrazeEvent sonrasında hedef revision/konum, yiyecek, yüklenme ve sağlayıcı sahipliği tekrar doğrulanır. Tek expected-state blok değişimi mevcut atomik depoyu, ışık invalidation ve ACK görünürlük yayınını paylaşır. Mob griefing kapalıyken blok korunur; yün ve yavru büyümesi yine işler. Kırkılmış durumun temizlenmesi yeni aktör alanı oluşturmaz. Büyüme `accelerate(..., forced=False)` ile mevcut yaş kaydına gider.

Kesinleşmiş öğün tekrar ağ yayını beklese bile büyümeyi ikinci kez vermez. BlocksChangedEvent bildirimi en fazla bir kez başlatılır. Geç iptalde güncel blok ve metadata onarımı tekrar denenir. Kuyruk hatası resume ile sürdürülür. Parent ürün, büyüme veya canlı sağlayıcısının kaldırılması otlamayı kapatır. Boş veya tamamen izleyicisiz politika worker başlatmaz. Gezinme ve davranış öncelikleri açık işlerdir.

EntityBabyChangedEvent değişiklik kesinleştikten sonra bildirilen immutable olaydır. Dinleyici iptalinde güncel metadata yine yayınlanır. Bildirim içindeki yeniden yavru yapma veya yeni yaş kaydı oluşturma, eski büyüme tamamlanmasının yeni kaydı silmesine yol açmaz. Çalışan büyüme callback’i yaş kaydını başarılı yayına kadar sahiplenir; iptalde mevcut son tarih tekrar dener. Uygulamanın açıkça kaldırdığı kayıt eski zorlanmış beklemeyle tekrar oluşturulmaz. Sağma ve boyada yerel istemci sesi dışındaki izleyiciler hedeflenir; kırkma sesi bütün görünür izleyicilere gider.


`AnimalProductsModule` sağma, çorba ve kırkma için mevcut entity sağ tıklama, envanter planı, item damage ve hazırlanmış drop akışlarını kullanır. Kanca sonrasında oyuncu/konum/menü/envanter ve hedef revision/durum tekrar doğrulanır. Drop kapasitesi ayrılmadan envanter, makas veya koyun durumu değiştirilmez. İki oyuncunun aynı koyun üzerindeki bekleyen işlemlerinden yalnız güncel olan kesinleşir. Kabul edilmiş işlemde geç ağ iptali kaynakları geri almaz; metadata ve drop yayınları finally yollarında tamamlanır.

Koyunun renk ve kırkılma bayrakları tek küçük int içinde tutulur. Yalnız varsayılandan farklı koyunlar sınırlı haritaya girer; kaldırılma girdiyi temizler. 32 metadata tuple’ı modül başına paylaşılır. Hiçbir LivingEntity veya izleyici kaydına yeni slot eklenmez. Süre, genel tick veya boş worker yoktur. Native renk ID’leri, metadata key/serializer ve shearing tabloları 26.1 JAR’dan derlenir.

`entities.observe_metadata(provider)` en fazla 16 senkron sağlayıcı kaydeder ve kaldırma fonksiyonu döndürür. Sağlayıcı bounded tuple verir; toplam 32 metadata alanı ve yinelenmeyen key koşulu uygulanır. Liste yalnız abonelik varken vardır. Yeni izleyicinin tam metadata’sı sağlayıcıları da okur. Değişen durum için `await entities.refresh_metadata(entity)` güncel paketi izleyici kilidi içinde oluşturur. Bu yol eski bekleyen yayının yeni durumu ezmesini önler. `defaults=` kaldırılmış alanları sıfırlarken hâlâ kurulu bir sağlayıcının güncel değeri önceliklidir. Koyun modülü kapanırken varsayılan byte bu yolla onarılır.

`AnimalLootModule` ve `ZombieLootModule`, ortak `LivingLootModule` ölüm ödülü akışını kullanır. Her politika yalnız kendi türlerinin kabul edilmiş hasarını izler. Öldürme kredisi oyuncu kimliği ve son tarihtir; bağlantı tutulmaz. Eşya ve XP roll’ları sağlık commit’i sırasında bir kez belirlenir. Ağ yayını kesilirse commit edilmiş ödül korunur. Havuz doluysa mevcut `WorldLootDelivery` sınırlı byte/giriş kuyruğu yeniden dener. Boşta worker yoktur; yeni entity alanı, dünya tick’i veya thread eklenmez.

`entities.observe_damage_commits(callback, include_direct=True)` callback’e `(entity, attacker, amount, direct)` verir. Mevcut üç argümanlı gözlemciler aynı biçimde çalışır. Doğrudan kaynak, eldeki Fire Aspect ile normal oku ayırır. Looting oyuncunun saldırı ekipmanından hesaplanır; pişirme doğrudan vuruş veya gerçekten yanma ister. NPC saldırısı oyuncu öldürme kredisi sayılmaz. Bildirim için yeni hasar nesnesi oluşturulmaz; genişletilmiş abonelik tek tuple taşır.

Çiftlik loot verisi 26.1 kaynaklarının küçük satırlara derlenmiş biçimidir. Runtime loot JSON ağacı veya yaratık başına tablo yoktur. Native `UniformGenerator`, `EnchantedCountIncreaseFunction`, Animal XP ve yavru drop guard’ı kontrollü Java probuyla sınanır. Koyunun mevcut varsayılan görünüşü beyaz/kırkılmamıştır; varyant durumu bu modül tarafından uydurulmaz.

`FarmAnimalsModule` yalnız beslenen yetişkinler için çiftleşme kaydı oluşturur. Aynı türdeki eşler mevcut canlı varlık hücrelerinden aranır. Hazır hayvanlar için tek sınırlı deadline kuyruğu ve mevcut `GroundSearch` kullanılır. Çiftleşme kancası sonrasında iki ebeveynin kimliği, konumu, canlılığı ve kaynak kayıtları yeniden doğrulanır. Yavru, büyüme kaydı, isteğe bağlı fizik bağlantısı, ebeveyn beklemeleri ve XP teslim kaydı aynı senkron aşamada kesinleşir.

XP teslimi paylaşılan `WorldLootDelivery` üzerinden tekrar denenir. Breeding yolunun doğrudan küre değerini korumak için `ExperienceModule.reserve(..., exact_values=True)` kullanılır. Mevcut ödül çağrıları standart bölme davranışını kullanır. Çiftleşme veya ödül kaydı yokken bu kuyrukların arka plan görevi yoktur.

Varlığa sağ tıklama, 26.1 `use_entity` paketinin VarInt hedef, el, lpVec3 konum ve boolean alanlarını çözer. Envanter ve canlı varlık sağlayıcısına bağlı `EntityInteractionModule` erişimi ve izleyici durumunu denetler. Kanca sonrası kaynaklar tekrar doğrulanır. Yavru doğurma da mevcut yumurta işleminin kayıt, davranış bağlantısı ve envanter tüketimini kullanır.

Yavru türün boyutları ve metadata alanı tür başına paylaşılır. Canlı başına yeni bir boyut nesnesi ayrılmaz. Yavru bayrağı sağlıkla birlikte yayın snapshot’ına girer. Bekleyen ağ yazısı sırasında büyüme olursa sonraki yayın yetişkin bayrağını gönderir. `EntityAgeModule` yalnız yaş alan yavrular için kayıt ve son tarih tutar. İzleyicisi olmayan chunk’larda süreyi durdurur. Boşken arka plan görevi yoktur. Monotonik süre, aktif chunk’lar için nominal 20 dakikalık büyüme politikasını uygular.

Doğurma yumurtaları `SpawnEggModule` ile kurulur. Oyuncu başına tek bekleyen doğma, modül başına sınırlı sayıda hazırlık vardır. Kanca sonrasında envanter, oyuncu konumu, dünya, zorluk ve okunan bloklar yeniden doğrulanır. Yaratık kaydı ve isteğe bağlı davranış bağlantısı başarılı olduğunda yumurta aynı senkron işlemde tüketilir. İstemciye yayın kesilirse kayıt ve tüketim korunur.

Kaynak sıvıyı hedefleme, ortak sınırlı ışın geçişinin blok outline kutularını kullanır. Outline farkları tek değerli boş şekilleri de paylaşan kompakt byte tablolarıdır. Bu tablo ilk sıvı hedeflemesinde yüklenir. Salt sunucu kurulumunda veya her yaratık için ayrı shape verisi ayrılmaz. `ExportSpawnEggs.java` 26.1 kaydındaki 87 yumurtayı, 29.873 blok şeklini ve konuma bağlı kaymaları üretir.

Orta tuş seçimi için blok ve varlık paketleri aynı envanter işlemini kullanır. Dünya, açık menü, oyun modu, izleyici ve menzil kontrolleri slot değişikliklerinden önce yapılır. Varlık hedefi kurulu modüllerin mevcut kimlik dizinlerinden bulunur. Hedef türü için 310 baytlık tablo, blok seçimi için mevcut durum tablosuna ek 2.735 baytlık fark tablosu kullanılır. Bu tablolar ilk ilgili istekte yüklenir. `PickBlockProbe.java`, 26.1 kayıtları yüklenmiş ve kayıtlı blok varlığı içermeyen bir dünya okuyucusuyla oyunun seçim yöntemini her blok durumu için çalıştırır.

Flame okları ortak metadata değerleri ve mevcut uçuş yaşıyla izlenir. Saplanmış okların süresi durur. Yakındaki blok değiştiğinde su teması yeniden hesaplanır. Uçuşta temas sorgusu okun dar hareket koridoruyla sınırlıdır. Su yüzeyini belirleyen bloklar da hasar kabul edilmeden önce tekrar doğrulanır. Ateş için yer ayrılamazsa ok sonraki uçuş adımında tekrar dener. Ölüm ganimeti kabul edilen vuruşun ateş durumunu görür. Oklar için ayrı bir zamanlayıcı kurulmaz.

Yanma ayrı `FireModule` politikasıdır. Çekirdek/world/living nesnelerine fire alanı eklenmez. Yalnız yanan aktör için tek slotlu `_Burn` ve deadline kaydı bulunur. Prepare kapasiteyi asenkron hasar kancasından önce ayırır; actor/instance/hareket epoch'u, eski yanma kaydı ve sağlayıcı ömrü yeniden sınanır. Son hedef zırh aşınması senkron commit edildikten sonra `burning_time` güncel ekipmandan hesaplanır: o darbede kırılmış Fire Protection yeni süreyi kısaltmaz. Ana elin son dayanıklılığı ve önceden kabul edilmiş sweep profili sonraki tutuşturmaları bozmaz. Kabul edilmemiş sağlık değişimi yanma commit etmez.

Native saniye float32 çarpımı floor edilir, yaşayan attribute çarpımı ceil edilir. Fire Protection modifier'ları slot başına farklı native ID ile eklenir; değerlerin float32 işlem sırası korunur. `on_fire` darbesi eski kalan süre `% 20 == 0` iken, sonra bir tick azaltılarak işlenir. Her deadline bir simülasyon adımıdır; ağır/gecikmiş IO sonrası catch-up hasar döngüsü kurulmaz. Tick ilerlemesi IO'dan önce commit edilir; geç sağlık iptali aynı ateş darbesini yineletmez. Su temasında kayıt temizlenir, lavda normal on_fire darbesi atlanır. Gövde sorgusu 4.096 hücreye sınırlıdır. Yalnız fire_fluids.bin içindeki 29.873 baytlık ortak tablo okunur: kuru/su/lav ve sekiz yükseklik tek byte kodundadır. Böylece fire-only kurulum büyük interaction/gameplay tablolarını yüklemez; çalışma anında blok property sözlüğü, cache veya dünya taraması tutulmaz. Özel yağmur/ıslaklık ve burning_time sağlayıcıları senkrondur.

Görsel durum `extra_flags` callback'iyle mevcut metadata'ya eklenir. Visibility'nin `PlayerFlagsEvent` yolu sahibin ve görünür izleyicilerin yazma kilidi altında güncel birleşik görünüşünü okur; eski ateş paketi yeni çömelme/koşma durumunu ezmez. Living publisher, istenirse tuple yerine kilit altında çalışan güncel paket sağlayıcısı kabul eder; bu yeni yol gecikmiş sönme yayınının yeniden yanmış hedefi söndürmesini önler. Eski tuple kullanan politikaların davranışı korunur. Living `_Seen` veya player appearance kayıtlarına yeni slot eklenmedi. `FireModule.close` bütün kayıtlara temizleme yayını dener; bir uygulama callback'inin hatası sonraki aktörlerin onarımını atlatmaz.

Fire Aspect, 26.1 enchantment post_attack doğrudan hasar koşuluna bağlıdır; kabul edilen sweep ikincillerinde de native post-attack yolu vardır. Oyuncuda süre/ateş hasarı azaltması farklı sorumluluklardır: FireModule süreyi, mevcut Effects Fire Resistance'ı, ArmorEnchantments Fire Protection EPF'sini yönetir. Ateş bloğu simülasyonu ve yaratıklara genel efekt/zırh motoru bu bileşenin varlığıyla tamamlanmış sayılmaz. `FireMathProbe.java` gerçek igniteForSeconds/igniteForTicks yöntemlerini kontrollü attribute/abilities ile çağırır; baseTick veya çalışan dünya oracle'ı değildir. 28 ignition vakası, native uzatma/creative clamp ve registry'den 15 fire-immune tür doğrulanır; JAR/resource/probe/output hash'leri saklanır. Runtime yalnız standart Python kütüphanesidir.

Süpürme hasarı isteğe bağlı combat politikasına aittir. Oyuncular instance listesinden, yaşayan varlıklar mevcut 16×16 XZ hücrelerinden seçilir; ikinci indeks, kalıcı aday haritası veya worker kurulmaz. Aday sayısı canonical oyuncu/varlık sınırlarıyla sınırlıdır. Birincil gövde (1, 0,25, 1) büyütülür; kaynak ayak mesafesi karesi kesin olarak 9'dan küçüktür. İkincil hedefte ek duvar ışını veya chunk ACK şartı yoktur. Entity boyutları float32 native değerlerle karşılaştırılır.

Kaynak duruşu, yükü, silahı ve büyü profili ana hasar commit'ine kadar guard edilir. Commit'te sweep adayları ve kaynak konumu/yönü/yükü dondurulur. Sonraki kendi silah kırılması veya el değişimi kabul edilmiş alan darbesini silmez; ışınlanma/world reset, ayrılma veya modül kaldırma devamını durdurur. Her ikincil hedef hasardan önce ve kendi asenkron kancasından sonra canlılık/instance/mesafe ve sağlayıcı sahipliğini tekrar sınar. Geç ağ iptalinde commit edilmiş hasar korunur ve sıradaki hedefler tamamlanır; hata en sonda yeniden yükseltilir. Her sekiz hedefte kontrol event loop'a bırakılır. `PlayerSweepEvent` bütün ikincil kısmı veto edebilir, ana hasarı geri almaz.

İkincil oyuncu için normal taze darbe itişine yaw tabanlı 0,4 itiş eklenir; native sweep yolunda vektör restore edilmez. Taze pencerede sahibine ve görünür izleyicilere, mevcut pencerede kabul edilen daha güçlü darbede yalnız izleyicilere hız gider. Kalkan reddi ek sweep itişini uygulamaz. Silah aşınması ve 0,1 saldırı exhaustion'u ana darbede bir kez commit edilir. Kapsamlı ve sonradan temizlenen ContextVar özgün silahı ganimet gözlemcilerine sağlar; böylece son dayanıklılık vuruşundaki Looting ikincil ölümlerde de korunur. Çocuk göreve taşınan context, saldırı bitince silahı/oyuncuyu tutmaz.

Combat kaydının iki ek slotu son eşya türünü ve sınırlı revision'ı tutar; revision aynı saat anındaki değiştirip geri alma yarışını yakalar. Join/equipment olayları yük sıfırlamasını gözler; aynı tür component değişimi sıfırlamaz. Gözlenen ilk saldırının hazır olması bilinçli framework politikasıdır. `SimpleParticle` yalnız payload istemeyen 26.1 parçacıklarını 117 baytlık paylaşılan şema tablosuyla kodlar; sweep ID'si 67'dir. Packet registry'de artık 113 codec vardır. `SweepMathProbe.java` gerçek private `Player.isSweepAttack` yöntemini 80 kontrollü girdide sınar; tam dünya/Player.attack oracle'ı değildir. Runtime Java veya ek paket kullanmaz.

Yakın dövüş yalnız isteğe bağlı politikadadır. Hareket/açlık giriş gözlemcileri negatif öncelikle, görünürlük paketi tüketmeden önce çalışır. Native `PlayerAction` enum'unda sprint 1/2, riding jump ise 3/4'tür. `PlayerInput` bit 64 tuş niyetidir. Üç politika ve görünürlük aynı sprint komutlarını kullanır. Savaş kaydının crouch/fly/sprint durumları kalıcı yeni alan yerine tek cached küçük int'te paketlenir; harita varsayılan 1.024 oyuncuya sınırlıdır.

Kritik, native koşul yöntemiyle karşılaştırılan düşüş/zemin/tırmanma/su/körlük/koşma kontrolünü kullanır. Framework'te binek sistemi henüz yoktur. Su teması gövdenin 0,001 küçültülmüş kutusu ile float32 sıvı yüzeyini karşılaştırır; sığ akıntı hücresini tam dolu varsaymaz. Waterlogged light bloğundaki `level` parlaklıktır, su yüksekliği değildir; bu ayrım oyuncu ve ok sorgularında korunur. Açık trapdoor ancak altındaki ladder ile aynı yöne bakıyorsa tırmanılabilir sayılır.

Saldırı yükü ve taban/büyü hasarı float32 işlem sırasını korur. Sharpness/Smite/Knockback tanımları ve Smite entity tag'leri sürüme sabit JAR'dan derlenir; nesne başına kural ağacı yoktur. Native sine-table girdileri ok ve yakın dövüşte aynı küçük fonksiyonla hesaplanır, büyük Python tablosu tutulmaz. Module clock'u üzerinde aritmetik tick ızgarası kullanılır; ilk saldırı hazırdır ve geciken event loop için ayrı catch-up tick döngüsü kurulmaz.

Kaynağın konumu/yönü, oyun modu, hareket epoch/revision'ı, düşüş ve kritik koşulları; ekipman, aşınma ve sağlayıcı sahipliği asenkron kancalardan sonra tekrar sınanır. `Vitals.damage(..., impact_steps=())` en çok üç ek yatay kuvvet adımı kabul eder; temel kuvvetle en çok dört adım vardır. Kalkan bloklaması bu ek saldırı adımlarını uygulamaz. Native default Knockback II ve sprint toplam 1,5 kuvvete çıkabildiği için kuvvet sınırı 2'dir; yaşayan fizik çözümünün swept-cell bütçesi korunur.

Yeni penceredeki PvP'de normal itiş, sonra yaw tabanlı ek itiş hesaplanır; yalnız hedef sahibi hız paketini alır ve eski sunucu vektörü korunur. Daha güçlü kabul edilen mevcut pencere vuruşunda ek kuvvet sunucuda kalır, izleyiciye needsSync gider; hedefe yeni hurtMarked paketi üretilmez. Saldırganın yatay sunucu vektörü ek kuvvet commit'inde 0,6 ile azalır, raporlanan hareket ayrı kalır. Sprint bitiş bildirimi guard ile yayımlanır; daha yeni komutun üstüne eski bir bitiş yazılmaz. Geç sağlık IO iptali hasar/aşınma/yavaşlamayı geri almaz; metadata ve envanter finally yollarında onarılır.

Görsel kritik ve büyü animasyonları native ServerPlayer yöntemleri gibi saldırganı izleyen oyunculara ve kendisine, hedef entity ID'siyle gönderilir. Native attack sesleri bounded fanout ile yayımlanır. `MeleeMathProbe.java` gerçek Player yük/ölçek/kritik yöntemlerini, constructor çalıştırmadan çevre predicate'lerini kontrollü sağlayarak sınar. Bu bir çalışan dünya veya tam Player.attack oracle'ı değildir. Runtime yalnız standart Python kütüphanesidir; Java yalnız geliştirme doğrulamasıdır.

Yay kullanımı yemek/kalkan ile aynı envanter kullanım sahipliğini paylaşır. Yalnız etkin çekiş için sınırlı deadline kaydı vardır; süre dolması otomatik atış yapmaz. Başlangıç ve bırakma kancalarından sonra envanter snapshot'ı, el, oyun modu, instance, hareket epoch'u, duruş/yön ve sağlayıcı ömrü yeniden doğrulanır. Ok kapasitesi kancadan önce ayrılır. Atış, mühimmat ve yay aşınmasını tek senkron envanter commit'iyle tamamlar. Geç ağ iptali commit'i geri almaz; güncel envanter ve kullanım bayrakları `finally` yollarında onarılır.

`ArrowsModule` yaşayan varlık depolamasından bağımsız, sınırlı ve isteğe bağlı bir mermi deposudur. Ok sahibini entity ID ile tutar; bağlantı nesnesini saklamaz. Sahibi ayrılmışsa hasar kaynağı okun kendisidir; bu tek başına oyuncu XP hakkı yaratmaz. Uçuş, çarpışma ve toplama ortak ACK-aware entity yayınına bağlanır. Ortak yayıncının varsayılan spawn/absolute paketleri eşya ve XP için korunur; ok kendi açılarını ve native tam owner ID'sini sağlar. Hasar paketindeki cause/direct alanları ise ID+1 kullanır.

`SkeletonModule` düzenli iskeletlerin hedef, yay çekme ve rotasını sınırlı
bir servis kaydında tutar. Fizik, varlık adına göre zombi ve iskelet
sürücülerini aynı geçici işçiden çağırır. İskeletin yayı modül başına tek
stack'tir. Ekipman ve poz bilgisi yalnız bu sağlayıcıyı kullanan varlıkların
izleyici kayıtlarına eklenir. Hedef olabilecek onaylı oyuncu varken bir yay
işçisi çalışır. İskelet okları mevcut mermi deposunda aynı rezervasyon ve
çarpışma sürecini kullanır. Yaşayan oyuncu dışı sahip doğrulanırsa ok hasarı
oyuncu hedefinde zorlukla ölçeklenir. Doğma modülü aynı yer/ışık tablolarını
kullanır ve etkin türlerin ağırlığını Java 26.1 biyom verisinden alır.

`ExplosionsModule` şiddet düzeyine göre en fazla 31 × 31 × 31 hücrelik
bir geçici short dizisi tutar. Java 26.1’den ölçülen direnç kayıpları blok
durumu başına tek baytlık indekstedir. Patlama ışınları ve hedefler kısa
adımlara bölünür. Hesap sırasında ilgili chunk değişirse öneri geçersiz
olur. Ganimet yer ayrıldıktan ve bloklar tek işlemde değiştirildikten sonra
kesinleşir. Çekirdeğin `set_blocks` çağrısı 64 değişikliği, patlama politikası
aynı depoda en fazla 2.048 değişikliği destekler. Patlama paketi aynı dünyada
64 bloktan yakın oyunculara gider. Her oyuncu yalnız kendi itme vektörünü
alır. Creeper hedef ve fitil kaydı yaklaşma veya fitil esnasında işlenir.

`TntModule` yerleştirilmiş bloktan ağ varlığına geçiş için önce yer
ayırır. Oyuncu işlemi iptal olursa blok ve eşya korunur, rezervasyon bırakılır.
Redstone durum değişiklikleri sınırlı bir aday kuyruğunu besler. Zincirde
her patlama, yeni TNT’leri aynı blok işlemine ekler. Ateşlenmiş TNT için
hareket ve fitil tek, gerektiğinde başlayan görevde yürütülür. İzleyiciler
chunk onayıyla varlığı ve kalan fitili alır. Hasar paketi TNT ve sahibinin
kimliklerini ayrı taşır. Sahip için canlı oyuncu veya bağlantı nesnesi tutulmaz.

Uçuşta ilk hız yol çizgisi için korunur. Bir önceki tick'te önbelleğe alınmış su durumu varsa canlı hız önce native float32 0,6 ile azalır; aynı tick'te ayrıca hava sürtünmesi uygulanmaz. Kuru durumda 0,99, sonra 0,05 yerçekimi uygulanır. Su durumu tick sonunda güncellenir. Blok ray'i mevcut collision şekillerini kullanır; actor kenar payı yaşa bağlıdır ve genişletilmiş kutudan gerçek gövdeye duvar kontrolü yapar. Ok için geçici blok okuma snapshot'ı 2.048 girdiye sınırlıdır. Native trig tablosunun yalnız istenen float32 girdileri hesaplanır; 65.536 Python float nesnesi ayrılmaz. Görsel dönüş hesabı `atan2` ile native matematik probuna 0,0001 derece toleransla sınanır.

Başarılı hedef vuruşunda ok kaldırma ve sağlık aynı commit'e bağlanır. Hedef veya çarpışma geometrisi asenkron kancada değişirse eski hedef üzerinden sekme/gravity uygulanmaz; sonraki adım yeniden hesaplar. Kalkan reddi native ters çevirme ölçeğini kullanır. Çok yavaş reddedilen ok isteğe bağlı eşya servisine aktarılır; bu kapasite doluysa ok kaldırılır ve eşya üretilmez. Bu sınırlı kapasite politikası native sınırsız entity depolaması değildir. Geç eşya/sağlık IO iptalinde ok çoğaltılmaz. Pickup da envanter ve ok revision'ını doğrular.

Oyuncunun mevcut `_Motion` kaydına `known` ve `received_movement` eklenir. Bu raporlanan hareket, sunucunun `velocity` kuvvet vektöründen ayrıdır; boş başlangıç vektörü paylaşılır. Boş tick codec'i zaten mevcut olan ID'yi kullanır ve değişmez tek kayıt döndürür. Ek oyuncu haritası, thread veya global tick yoktur. Native dosyalar ve statik JVM matematik probu sürüm/SHA ile sabitlenir; runtime Java veya üçüncü taraf Python paketi kullanmaz.

Oyuncu itişi mevcut `PlayerMotionModule` durumuna tek bir `velocity` slotu ekler; sıfır vektörü paylaşılır. Ek oyuncu haritası, görev veya tick kurulmaz. Native `LivingEntity.knockback` yatay hızı yarıya indirir, kaynağa göre ters yöne kuvvet ekler ve yalnız yerdeyken düşey hızı değiştirir. Default gear resistance dört Netherite parçasının sürüme sabitlenmiş attribute modifier'larından okunur. Sunucu vektörü konum paketlerinin farkından türetilmez. Bu aşama kuvvetin commit/yayınını kapsar; vektörün zamanla native travel/yerçekimi/sürtünme altında evrilmesi hâlâ ayrı iştir.

Kalkanın bloklama çarpışması doğrudan yaşayan kaynak için 0,5 kuvvet uygular. Native hasar dokunulmazlığının izin verdiği yeni pencere normal 0,4000000059604645 kuvvetini de uygular. Yeni tam bloklama penceresinde `last_damage=0` kaydedilir; mevcut pencere korunursa yalnız çarpışma kuvveti kalır. Native `needsSync` paketini yalnız izleyicilere göndermek ile normal hasarın `hurtMarked` paketini sahibine de göndermek ayrıdır. PvP'deki `Player.causeExtraKnockback` özel yolu yalnız sahibine gönderir; önceki sunucu hız snapshot'ı, daha yeni bir değişiklik yoksa geri yüklenir. Native tick'teki yinelenen tracker paketleri çoğaltılmaz. Normal ok için kaynak yönü okun yatay hızıdır; normal hasar itişi ve Punch sağlıkla birlikte hazırlanır. Diğer mermi türleri ayrı politikalardır.

Kuvvet planı ekipman direncini, yer durumunu, movement epoch'u ve hareket revision'ını doğrular. Sağlık/zırh commit'iyle aynı senkron adımda uygulanır; geç IO iptali bu işlemi geri almaz. `PlayerEntityEvent.guard` isteğe bağlıdır. Visibility bunu izleyici kilidini aldıktan sonra ve her paketten önce yeniden sınar; eski bir itiş daha yeni hızı veya başka dünyadaki oyuncuyu ezmez. Aynı koordinatta yer alan kaynak native rastgele yön yolunu kullanır. Sürekli aynı sayı üreten bozuk bir RNG, 64 denemeden sonra commit öncesi hata verir.

`PlayerArmorModule` açıkça kurulduğunda Vitals'ın oyuncu hasarı hattının zırh sahibi olur. Yakın dövüş ve zombi politikaları ham miktar geçirir. Olaylar/guard'lar sonrası kalkan ve ateşe direnç değerlendirilir; kask ön aşınması ve %25 düşen nesne indirimi, ham `lastHurt` karşılaştırması, normal zırh aşınması/indirimi, efekt/büyü ve absorption sırasıyla hazırlanır. Modülün kurulması/kaldırılması eski post-armor `last_damage` ile yeni ham temelin karışmaması için mevcut kısa darbe dokunulmazlığını sıfırlar.

Dört canonical slot için yalnız o işleme ait küçük bir plan vardır. Tüm kaynak guard'ları geçince zırh ve sağlık aynı senkron adımda commit edilir. Modifiers içinde geçici ContextVar, büyü politikasına aşınma sonrası ekipmanı gösterir: o darbede temel armor attribute'ları korunur, kırılmış eşyanın Protection büyüsü uygulanmaz. ContextVar token'ı istisnada da geri alınır. Kask aşınması native sıraya göre bastırılmış bir örs darbesinde de commit edilebilir. İptal edilebilir olayın vetosu her türlü aşınmayı engeller.

Geç ağ iptalinde commit geri alınmaz. Ortak kırılma yayıncısı 49/50/51/52 durumlarını bir grupta iletir, envanteri en son haliyle bir kez yeniler ve açık menünün gizlediği native zırh slotlarını ayrıca düzeltir. İsteğe bağlı politika oyuncu kaydı veya zamanlayıcı tutmaz. 1.506 baytlık flag tablosu ve kompakt hasar etiketleri paylaşımlıdır; bootstrap yerel sabit SHA-256'lı 26.1 bileşenlerinden üretilir, runtime Java kullanmaz.

Kalkan politikası Vitals'a isteğe bağlı bir engelleme hazırlayıcısı bağlar. İptal edilebilir hasar olayı ve kaynak guard'ları geçince, zırh ve diğer miktar değiştiricilerinden önce değerlendirilir. Yakın dövüş ve zombi politikaları zırhtan önceki ham hasarı ayrıca geçirir. Tam bloklama sağlık commit'i oluşturmaz. Kalkan aşınması ve devre dışı kalma aynı senkron adımda işlenir. Ağ iptali bu durumu geri almaz.

Yemek ile kalkan kullanımı canonical envanter sağlayıcısında aktif kullanım sahipliği paylaşır. Devralan politika eski kullanımı bitirir ve asenkron aralığın ardından kaynağını tekrar kontrol eder. Kalkan gecikmesi sorgu anında ölçülür. Yalnız aktif kullanımın 72.000 tick süresi ve devre dışı kalma için sınırlı deadline kuyruğu gerekir. Genel tick veya oyuncu başına kalıcı görev eklenmez.

Yakın dövüşte envanter açıkça bağlanırsa kullanılan el için küçük bir hasar planı hazırlanır. Asenkron hasar kancalarından sonra canonical slot ve revision yeniden doğrulanır. Sağlık commit edildiğinde silah hasarı da uygulanır. Zombi ganimeti gözlemcisi saldırıdaki özgün silahı bu adımdan önce okur. Geç ağ iptali planı geri almaz; istemciye güncel envanter yine gönderilir. Plan kalıcı oyuncu durumu veya görev oluşturmaz. Blok kazması aynı saf Kırılmazlık hesabını kullanır.

Zombi ganimet politikası yalnız kabul edilmiş hasarı izler. Hasar gören zombi başına oyuncunun kimliğini ve 100 tick için beş saniyelik son tarihi saklar. Ölüm veya kaldırma kaydı temizler. Çevre hasarı öldürdüğünde süre XP hakkını, oyuncunun hâlâ dünyada olması nadir eşya hakkını belirler. Büyüler öldürücü vuruştaki ana elden okunur. Cesedi doğrudan kaldırmak ödül üretmez.

Ödül bir defa hesaplanır. Eşya veya küre sınırına takılırsa dünyaya ait kayda geçer. Oyuncu ölümüyle ortak kuyruk uygulaması kalan ömrü ve toplama gecikmesini korur. Her politika kendi sınırlarını kullanır. Varsayılan 64 bekleyen kayıt veya 1 MiB yük sınırı da doluysa zombi ölümü tamamlanır, kabul edilemeyen ödül bırakılmaz ve `capacity_drops` artar. Eşya ve XP servisleri isteğe bağlıdır. Bekleyen ödül yokken bu politikanın zamanlayıcı görevi yoktur.

Mağara geometrisini yalnız `LandscapeGenerator` kullanır. Seed ve 64×64 blokluk bölge koordinatları oda ve geçit eksenlerini belirler. Komşular ortak yüzün koordinatından aynı geçişi hesaplar. Generator en son kullanılan bölgenin en çok 14 geçidini ve iki kaya cebini tutar. Nokta sorgusu eksen ile kesiti sınar. Chunk üretimi kesitleri düşey aralıklarla toplu yazar, kazılmayan derin bölümler tek değerli kalabilir. Kaynak suyun altında taban korunur. Taban kayası oyulmaz. Mağara başına görev veya dünya tick'i yoktur.

26.1 `Block.spawnDestroyParticles` yerel 2001 efektinin verisine eski blok durumunu yazar. `ServerLevel.levelEvent` ve `PlayerList.broadcast` kıran oyuncuyu dışarıda bırakır ve blok koordinatına 64 bloktan yakın oyuncuları seçer. Kırma politikası dünya değişikliği başarıyla uygulanınca aynı instance'taki onaylı chunk izleyicilerine bu paketi iletir.

`ZombieModule(motion, vitals)` açıkça izlenen yetişkin zombi için ayrı politikadır.
Saldırgan kaynak artık `VitalsModule` tarafından aynı sunucunun yaşayan, sahibi
doğrulanan `LivingEntity` olarak kabul edilir. Callback/hasar modifier'larından
sonra kaynak ve saldırı guard'ı commit öncesi tekrar denetlenir. Can/registry/
paket taşıması vitals'ta, kararlar AI modülündedir. Melee cooldown hasar commit
anında kaydedilir; geç ağ iptali cooldown'ı veya hasarı geri almaz.

Bir zombi beyninde en çok128 node,512 heap girdisi ve256 geçici blok okuması
tutulur; biten arama scratch'i bırakır. Varsayılan32 beyin, tur başına4 beyin/
yumuşak3ms CPU bütçesi vardır. Arama bir node genişlemesinden sonra duraklatılır;
tek collision/sample işlemi bu sınırı aşabilir. Mevcut physics worker'ı drive()
ile ivme/yaw/jump uygular, ek beyin worker'ı hedef/arama/saldırı işler. Yakında
ACK ile görünür uygun oyuncu yoksa AI worker/timer yoktur; global tick eklenmez.

26.1 registry bootstrap yalnız zombi attribute/eye-height tablosunu üretir;
runtime Java kullanmaz. Mob reach/20 tick cooldown, Player difficulty ölçeği,
Mob.setSpeed ve hareket sırası statik native kaynakla karşılaştırılmıştır.
Yol arama bütçeli uygulama politikasıdır; native Brain/navigation/goal parity,
doğal spawn, undead tüm davranışları, tüm mob ekipman/ganimetleri, mermi/patlama
itişi, tam player travel/pose/effect ve doğal dünya ticket simülasyonu iddiası yoktur.

Canlı varlık fiziği isteğe bağlı `LivingPhysicsModule` politikasındadır.
`LivingEntitiesModule` kimlik/can/konumun sahibi kalır; fizik `track()` edilen
gövdelere sınırlı kuvvet/çarpışma uygular. Y/Z/X ya da Y/X/Z sırası 26.1
Direction.axisStepOrder, hareket-sonrası kuvvet düzeni LivingEntity.travelInAir
statik incelemesinden gelir. Native bütün travel/AI/world ticket motoru değildir.
Paylaşılan ItemPhysics.clip yalnız eksen sırasını parametre alacak şekilde
genişletildi; item/XP varsayılanları korundu. Yeni protokol alanı/ID eklenmedi.

Küçük gövde durumu ve adil deque, max_entities ile birlikte sınırlıdır.
Her adım max_steps/yumuşak work_ms sınırında durur; tek collision turu veya
uygulama sampler'ı bu bütçeyi aşabilir. Network await öncesinde konum/hız/
ground state ve hücre indeksi kaydedilir, geçici cache bırakılır. Değişen
instance başına tek refresh yapılır. Health metadata yalnız sağlık değişince
gider. Melee geri itme hasar commit callback'inde yapılır; geç ağ iptali kaynak
hasarı geri alıp çoğaltmaz. Durağan entity'ler worker/timer çalıştırmaz.

**Az bellekle çalışan, uygulama tarafından birleştirilen Minecraft sunucu bileşenleri sağlamak.** Minestom'un geliştirici kütüphanesi yaklaşımı örnek alınır; Java uygulamasının kopyası veya performans eşdeğeri hedeflenmiş sayılmaz.

Referans: https://minestom.net/docs/when-to-use ve https://minestom.net/docs/world/loading

## Katmanlar

| Katman | Sorumluluk |
| --- | --- |
| `protocol/` | Sürüme bağlı veri tipleri, paket decoder/encoder'ları, ID tabloları |
| `connection.py` | TCP framing, sıkıştırma, durum geçişi, yavaş istemciye yazma sınırı |
| `handlers/` | Protokol oturumunu sürdürmek; oyun kararlarını olaylara bırakmak |
| `events.py`, `player.py` | Uygulamanın bağlandığı küçük API |
| `world/encoding.py` | Ortak boş bölüm/ışık verisi ve bölüm kodlama yardımcıları |
| `world/instance.py` | Oyuncu grubu, generator, sınırlı üretilmiş veri cache'i |
| `world/generator.py` | Generator sözleşmesi ve isteğe bağlı örnekler |
| `modules/` | Açıkça kurulan sohbet, creative, görünürlük, container ve eşya davranışları |
| `examples/`, `__main__.py` | Framework'ü birleştiren uygulamalar |

## Çekirdek ilkeleri

1. Zorunlu protokol akışı dışında davranış varsayılan olarak çalışmaz.
2. Boş chunk için blok nesnesi veya koordinat başına kalıcı veri ayrılmaz.
3. Bir instance içinde oyuncu başına dünya kopyası tutulmaz; aynı encoder düzeni instance'lar arasında da paylaşılır.
4. Cache'lerin hem byte hem giriş sayısı sınırı vardır. Boş bölüm ve ışık byte'ları immutable'dır.
5. Yüksek frekanslı olay nesneleri yalnızca ilgili abonelik varsa oluşturulur.
6. Bağlantı yalnızca mevcut protokol durumunun handler'ını taşır. Geçişte eski dispatch tablosu bırakılır.
7. Görüş alanı kalıcı bir koordinat kümesiyle değil merkez ve yarıçapla tanımlanır. Geçişteki yükleme/boşaltma listeleri geçicidir.
8. Chunk akışı tek bekleyen batch ile sınırlıdır. Hareket hedefleri birleştirilir; yarım kalmış bir görüş alanı tam aktarılmadan yenisi tamamlanmış sayılmaz.
9. Varsayılan global oyun tick'i veya her blok/entity için arka plan işi yoktur. Bağlı oyuncunun keep-alive görevi ve yalnızca aktarım sırasında chunk görevi vardır.
10. Ölçümde toplam RSS, Python heap'i, tepe tahsis ve oyuncu kapasitesi birbirine karıştırılmaz.

## Bu sürümde tamamlanan temel

- Olay ve modül API'si, kaldırılabilir abonelikler.
- Giriş sırasında instance/spawn/game mode seçimi.
- Player mesaj ve teleport API'si; hareket/paket müdahale noktaları.
- Generator ve bölüm encoder'ı; 26.1 fluid count düzeltmesi.
- Ortak boş veri, byte/giriş sınırı olan cache'ler, tembel handler oluşturma.
- İstemci ACK'iyle ilerleyen chunk grupları ve düzgün kapanış.
- Açıkça kurulan sohbet/karşılama örnekleri, testler ve ölçüm aracı.

## Sonraki modüller için sıra

1. **Blok deposu (tamamlandı):** `ChunkBlocks`, instance get/set API, sınırlı snapshot cache, düzenlenmiş chunk sınırı, native/legacy generator köprüsü.
2. **Görünürlük/entity modülü:** instance ve görüş alanına göre player spawn, hareket, kaldırma ve Tab listesi; bütün sunucuya koşulsuz broadcast yapma.
3. **Creative etkileşim:** seçili slot, blok koyma/kırma, acknowledgement ve ilgili izleyicilere değişiklik; mevcut chunk cache'ini invalidation ile tutarlı tutma.
4. **Depolama adaptörü:** yalnızca değişen chunk'ları yazan, açıkça seçilen loader/saver. Önce depolama sözleşmesi, sonra SQLite/özel format.
5. **Zamanlayıcı:** uygulama isterse çalışan ortak scheduler; varsayılan simülasyon yok.
6. **Üretim hattı:** pahalı generator işleri için sınırlı kuyruk ve worker modeli. Tek event loop'ta CPU işini async adı altında gizleme.

Her aşamada protokol doğruluğu önce, ardından aynı iş yükünde bellek ve CPU ölçümü gelir. Oyuncu kapasitesi için gerçek socket'ler ve hedef oyun modülüyle ayrıca yük testi yapılmalıdır.

## Blok deposu aşaması — mimari inceleme

Hedefle uyumlu mevcut parçalar: opt-in oyun modülleri, abonelik yoksa olay tahsisi yapılmaması, tembel handler'lar, paylaşılan boş veriler, sınırlı cache'ler ve ACK ile sınırlanan chunk akışı. Çekirdeğe survival kuralı eklenmedi.

Tespit edilip bu aşamada ele alınan noktalar:

- Generator'ın doğrudan ağ byte'ı döndürmesi dünyayı protokole bağlıyordu. Native `ChunkBlocks` eklendi; legacy bytes için decoder uyumluluğu korundu.
- Önceki `encode_blocks` geçici blok başına sözlük girdileri oluşturuyordu. Artık paletli compact depo kullanıyor; dolu tek değerli bölümler de tek state olarak kodlanıyor.
- Değişen dünyayı LRU cache'te tutmak veri kaybettirirdi. Düzenlenmiş chunk'lar ayrı authoritative `_modified` deposunda; cache eviction/invalidate bunları silmez. Sınır aşımı yeni düzenlemeyi reddeder. İlk düzenleme tam chunk snapshot'ıdır; generator değişikliğinin düzenlenmiş chunk'a karışması engellenir.
- Native generator görüntüsü ve kodlanmış byte'lar aynı cache bütçesine girer. Nesne boyutları da ücretlendirilir; anahtar/LRU altyapısı giriş sayısıyla sınırlıdır. Paket çerçevesi anahtarı içeriğe bağlı olduğundan değişen blok eski çerçeveyi kullanmaz. Eski çerçeveler sınırlı LRU içinde kalabilir.

Kalan maliyetler/sınırlar: üretim ve kodlama hâlâ senkron; pahalı uygulama üretimi event loop'u durdurabilir. Legacy byte generator için blok okumak decode gerektirir. Palette araması state çeşitliliğine göre doğrusal; yüksek çeşitlilik için CPU profili ileride yapılmalıdır. Karışık bir bölümde palette çeşitliliği azalınca bit genişliği tek değere dönüşene kadar korunur; boş slotlar yeniden kullanılır. Düzenlenmiş boş bir generator chunk'ı, eski zeminin geri gelmemesi için reset'e kadar tombstone olarak tutulur. Düzenlenmiş chunk sınırı RAM byte bütçesi değildir. Kalıcı kayıt ve canlı istemci blok güncellemesi bu aşamada yoktur.

`world/blocks.py` depolama, `world/encoding.py` sürüme bağlı ağ biçimi, `world/instance.py` üretim/değişiklik ömründen sorumludur. Sıvı varlığı palette girdisine bir bit olarak eklenir; blok başına Python nesnesi/flag nesnesi ayrılmaz. Islak legacy section düzenlemesi tahmin yerine açıkça reddedilir.

Sürüm kaynakları: [26.1 block state tablosu](https://github.com/PrismarineJS/minecraft-data/blob/master/data/pc/26.1/blocks.json), [26.1 paket tanımları](https://github.com/PrismarineJS/minecraft-data/blob/master/data/pc/26.1/protocol.json), [palette ve fluid count uygulaması](https://github.com/PrismarineJS/prismarine-chunk/blob/master/src/pc/common/PaletteChunkSection.js). 29873 state için global palette genişliği `(29873-1).bit_length() = 15`; air/void_air/cave_air ID'leri 0/15292/15293. Veri bu sürüme sabittir; başka sürüm için yeniden doğrulanmalıdır.

## Temel oynanış aşaması (devam ediyor)

`protocol/packets/gameplay.py` 26.1 konum, UntrustedSlot/HashedSlot, blok etkileşimi ve envanter paketlerinin codec'lerini içerir. 26.1 UntrustedSlot component payload'ları ayrı ByteArray'dir; normal Slot yazılırken aynı prefix kullanılamaz. Gelen component patch içinden doğrulanan damage/block_state/suspicious_stew_effects alt kümesi korunur; kalan türler varsayılan item bileşenlerine sadeleştirilir.

`modules/player_inventory.py` ortak inventory sahipliği ve paket yönlendirmesini, `modules/inventory.py` 46 slotlu authoritative veriyi/click işlemlerini, `modules/block_interaction.py` ortak plan commit ve yayını, creative/survival modülleri oyun modu politikasını yönetir. Çekirdeğe zorunlu tick, task/thread veya survival davranışı eklenmedi. Gameplay verisi paket importunda yüklenmez; paylaşılan lazy metadata yalnızca seçilen modül/generator tarafından açılır.

`world/landscape.py` yükseklik için sadece 2D örnekler kullanır; yoğun 3D noise döngüsü yoktur. Yeraltı uniform bölümlerden, geçiş/bitki alanı byte indeks dizilerinden oluşturulur. Ağaçlar dünya hücrelerinden seçilir ve chunk dışında kalan adaylar da hesaplanır; böylece üretim sırasından bağımsız yaprak sınırları sağlanır. Ağaçlar için kalıcı koordinat veya yapı cache'i yoktur.

Demo artık LandscapeGenerator + CreativeModule seçer; çıplak Server ve create_instance varsayılanı hâlâ boş/oyun kuralsızdır. Bu aşama vanilla protokolünün büyük kısmının tamamlandığı anlamına gelmez. Eksikler GAMEPLAY_ROADMAP.md içinde açıkça tutulur.

## Oyuncu replikasyonu aşaması

`modules/visibility.py` opt-in oyuncu replikasyonunu yönetir. Tab instance düzeyinde; entity'ler onaylanmış chunk görünürlüğüyle süzülür. `protocol/packets/entities.py` 26.1 wire codec'lerini içerir. Player entity/metadata ID'leri hedef sürüm `entities.json` / `protocol.json` verisinden üretilir. Bayrak/pose/ekipman/animasyon sabitleri ayrıca Minestom'un 26.1.1 sürüm ailesindeki sabitlenmiş revision'ından kontrol edildi; kaynak özetleri dosyadadır.

Çekirdeğe yalnızca taşıma olayları ve onaylı chunk sorgusu eklendi. PlayerPositionEvent kabul edilmiş state sonrası yayınlanır; reddedilen client konumu gözlemcilere sızmaz. ChunkTracker hâlâ merkez/yarıçap tutar. PlayHandler geçişte önceki tamamlanmış alan ve radyal sıra watermark'ı saklar; oyuncu başına tam bir koordinat listesi oluşturmaz. Yüklenen batch ACK alınmadan görünür sayılmaz. Değişmeyen görüş için boş chunk görevleri oluşturulmaz.

Her izleyicinin profil ve görünen oyuncu haritası vardır; görünür çiftin son gönderilen 1/4096 blok konumu/rotasyonu, görünümü ve ekipmanı tutulur. Bir kilit yalnızca aynı izleyiciye giden spawn/move/remove dizilerini sıralar; global kilit, tick ve background gönderim kuyruğu eklenmedi. Konum/appearance snapshot'ları await öncesi alınır; hareketle chunk ACK/giriş yarıştığında client'a iki kez delta uygulanmaz. Görüşten çıkışta destroy, chunk unload'dan önce gelir. Yavaş izleyicinin yazma sınırı aşılırsa o bağlantı kapanır.

ModuleContext async temizlik callback'leri ve await aclose sağlar. Synchronous uninstall böyle bir callback varken state'i bırakıp gitmez; async yolu ister. Eşzamanlı aclose çağrıları aynı temizliğin bitmesini bekler. Sunucu kapanışı bu yolu kullanır. Login kimliği, connection tablosundan ancak leave callback'leri tamamlanınca bırakılır; reconnect/UUID temizleme yarışı önlenir.

Yeni hareket/ayar/view olayları abonelik yoksa oluşturulmaz. Inventory/equipment/flight bildirimi isteğe bağlı modülden gelir; çekirdek oyun kuralı seçmez. Kod, voxel başına nesne/dünya kopyası oluşturmaz; çoğalan durum oyuncu çiftleriyle ilişkilidir.

Sınırlar: generic mob motoru, collision, survival hız/elytra/yüzme kuralları, tüm metadata türleri ve online skin imzaları yoktur. PlayerAction yalnızca koşmaya başlama/bırakma eylemlerini uygular. Gerçek GUI istemcisi doğrulaması bekler. Bu aşama geniş vanilla hedefini tamamlamaz.


## Sınırlı blok etkileşimleri

`modules/block_rules.py` ağdan bağımsız, senkron bir plan üretir. Okunan en çok 512 konum, değişen en çok 64 hücre ve en çok 2048 komşu işleme adımı vardır. Yerel destek/stairs güncellemesi global tick değildir; task/thread/timer eklenmez. Oyun kuralı kurmayan çekirdek bu metadata'yı yüklemez. `CreativeModule(rules=False)` daha küçük eski tek blok yolunu seçer.

`Instance.set_blocks` depolama işlemidir; oyun kuralı veya ağ göndermez. Girdiler ve modified-chunk bütçesi denetlenir, etkilenen kaynak chunk'lar kopyalanır ve bütün değişiklikler başarılı olduktan sonra authoritative haritaya aktarılır. Hata ve eski dependency kontrolü kısmi kapı/yatak bırakmaz. Olay callback'leri await edilebilir; commit öncesi okunan state'ler ve modül/oyuncu yaşamı yeniden denetlenir. Yerleştirme state override'ı sonrası plan yeniden tamamlanır; sahipsiz üst parça temizlenir. Son `BlockInteractEvent` bütün planı iptal edebilir.

`interaction_data.py` yalnızca açıkça kullanılan modülde yüklenir. 1168 blok türü için 115 paylaşılan property şeması; 29873 state için packed tür/shape indeksleri; 5128 shape için offset ve float32 AABB dizileri vardır. Yüz desteği, birden çok kutunun yüzü birlikte kaplamasını hesaplayan derleme aracıyla çıkarılır. Hücre başına property sözlüğü/collision nesnesi tutulmaz. Kısa ömürlü plan sözlükleri en çok işlem bütçesi kadar büyür.

Creative taşıma katmanı tek hücreyi block_change, aynı section'daki grubu multi_block_change olarak ACK'li izleyicilere yollar. İki section'da atomik sunucu değişikliği birden fazla ağ paketidir; istemciye tek atomik paket garantisi verilmez. Plan iptalinde prediction hücreleri ve sequence ACK düzeltilir. Sıvı bilgisi gameplay metadata'sından depoya açık flag olarak verilir; 26.1 section'daki block-count / fluid-count sırası korunur.

Örnek generator'lar isteğe bağlı dünya-koordinatlı `get_block` sampler sağlar. Bu yöntem generate ile aynı sonucu vermelidir ve cached/modified snapshot varken çağrılmaz. Native okuma önbelleğe sadece owned blok görüntüsünü alır; ağ byte'ı ilk chunk gönderiminde hazırlanır. Düzenleme kaynağı henüz cache'te değilse gereksiz ikinci kopya ve hemen geçersiz olacak encode yapılmaz. Legacy byte kaynağının decode sonucu da aynı sınırlı bütçede saklanır. Boş chunk'lar koordinat başına kalıcı giriş oluşturmaz.

Kova ışını ortak dış hat tablosunu kullanır. `tools/ExportBuckets.java` her
blok durumunda kontrollü bir hedefe su ve lav boşaltır. `bucket_targets.bin`
durum başına dört bit ile hedef uygunluğunu ve temel sonucu tutar. Sönen mum
ve kamp ateşi için seyrek durum ve ses eşlemeleri `buckets.json` içinde
saklanır. Bu veriler ilk kova kullanımında paylaşılır.

`minecraft:gameplay/water_evaporates` dimension kaydından okunur. Blok
değiştirmeyen kabul edilmiş kova planlarında okunan hücreler, oyuncu pozu ve
envanter son kez denetlenir. Sonrasında boş kova ve etki yayımlanır. Bu plan
depo yazısı, chunk geçersizleştirmesi veya sıvı rezervasyonu oluşturmaz.
Kova ve sönme sesleri 16 blok içindeki aynı instance oyuncularına gider.
Ses alıcısı bağlantının yazma sırası geldiğinde tekrar denetlenir.

`UseItemOn` üzerindeki kazan etkileşimi, 26.1 başvuru testlerinden çıkarılan
33 durum ve eşya eşlemesini kullanır. Başarılı kullanımda envanter, blok ve
varsa taşan eşya aynı işlemde kaydedilir. Kazanın üstünde su olup olmadığı
mevcut paylaşılan sıvı bitleriyle denetlenir. Kazan içeriği blok durumundadır
ve bölümün sıvı sayısına eklenmez. Tam dolu kazana tekrar kova boşaltma,
envanteri ve sesi güncelleyebilir. Bunun için chunk kopyalanmaz.

`ItemStack`, 26.1 iksir içeriği bileşenini doğrulanan bayt dizisiyle saklar.
İstemciden gelen uzunluklu eşya kodu ve sunucunun normal eşya kodu, yerel
codec örnekleriyle kontrol edilir. İksir okuyucu, uygulanan etkinin arkasındaki
zinciri paket boyutu içinde okur. 26.1 yeniden kodlamasındaki gibi ana etkiyi
saklar. Veri tabloları ilk kullanımda paylaşılır. Kazan etkileşimi boşta
görev veya zamanlayıcı kurmaz.

Sürüm kaynakları: [26.1 property/state ve collision tabloları](https://github.com/PrismarineJS/minecraft-data/tree/master/data/pc/26.1); multi_block_change header alanları hedef protocol.json ile, LONG + VAR_LONG_ARRAY sırası [sabitlenmiş 26.1.1 Minestom revision'ı](https://github.com/Minestom/Minestom/blob/0b55f3c1759dcbb5bbcec01a0a3354dd0938b379/src/main/java/net/minestom/server/network/packet/server/play/MultiBlockChangePacket.java) ile kontrol edildi. Yerel kaynak özetleri interactions.json içindedir.


Compact section genişliği iki katına çıktığında veri byte translate + interleaved slice ile genişletilir. Tembel olarak en çok üç çift 256-byte lookup tablosu paylaşılır; 8→16 bit geçişinde yüksek byte'lar sıfır bırakılır. Tek değerli bölümden geçişte sıfır indekslerin tekrar yazılması atlanır. Mevcut palette/global palette testleri bütün genişliklerde state ve fluid bilgisini bağımsız decoder ile kontrol eder.


## Container / inventory işlem katmanı

`InventoryClicks` 46 slotlu player envanteri ve generic menüler için ortak işlem algoritmasıdır. Alt sınıf slot aralığı, quick-move bölgesi ve hotbar/offhand eşlemesini sağlar. Her açık pencerede canonical oyuncu slotlarını kalıcı kopyalamak yerine click sırasında en çok 91 girdilik geçici plan alınır. Depo hücreleri item referansı veya None tutar; boş dünyadaki blok başına inventory nesnesi yoktur. Slotlar dışarıya immutable tuple olarak açılır.

`ContainerModule` inventory sağlayıcısından InventoryPacketEvent ile yönlendirme alır; modüllerin paket dinleyici sırası belirleyici değildir. Pencere/state kontrolünden sonra plan hazırlanır ve isteğe bağlı ContainerClickEvent yayınlanır. Await sonrası container revision, player state, pencere kimliği, tüm kaynak slot/cursor değerleri ve oyuncu/anchor geçerliliği karşılaştırılır. Commit await içermez. Rakip yazma varsa eski snapshot geri yazılmaz. Aktörün final cevabı ve diğer izleyicilerin güncellemesi, izleyici başına kilitle serileştirilir; payload snapshot'ı await öncesi alınır.

Açık ekranlar oyuncu sayısıyla, kalıcı container sayısı modülün max_containers sınırıyla sınırlıdır. Aynı instance/konum block-container anahtarıdır; dünyalar içerik paylaşmaz. Uygulamanın açıkça oluşturduğu generic menü ise bilinçli olarak birden fazla oyuncuya açılabilir. Dolu authoritative depo LRU değildir; limitte hata verilir, veri atılmaz. Depo nesnelerinin ömrü uygulamaya aittir; async aclose ağ ekranlarını kapatır.

Boş modül hareket ve edit bildirimlerini zorunlu kılmaz. InventoryChangeEvent aboneliği ilk/son açık ekranla, Position/View abonelikleri anchored ekranlarla, blok koruma/post-commit abonelikleri block-container kayıtlarıyla açılıp kaldırılır. Dinamik unsubscribe fonksiyonları modülün sabit ömürlü abonelik listesinde birikmez. Runtime tick, task/thread veya arka plan gönderim kuyruğu eklenmedi. Salt generic UI block_access=False ile collision metadata'sını da yüklemez.

ModuleContext.add_async_cleanup artık kaldırma fonksiyonu döndürür. Child UI modülü parent envantere kendi aclose bağımlılığını ekler ve kaldırılırken bağlantıyı söker; tekrar kurma/kaldırma cleanup listesi büyütmez. Cleanup iterasyonu snapshot alır ve arada kaldırılan kayıtları çalıştırmaz. Synchronous uninstall, canlı client durumu varken async yolunu istemeye devam eder.

Envanter sağlayıcısı artık ortak PlayerInventoryModule veya uyumlu CreativeModule cephesidir. Item drops isteğe bağlı servisle sağlanır; servis yoksa GUI throw reddi/dolu anchor koruması README'de açıkça belirtilir. İşlem yapan ekranlar ve disk kaydı eksiktir. Bu aşama survival/container vanilla davranışlarının tamamlandığı anlamına gelmez. Doğrudan senkron world API'si post-commit event üretmez; oyun modülü veya uygulama bunu ayrıca koordine eder.


## İsteğe bağlı item entity işlemleri ve simülasyon

`ItemEntitiesModule` inventory sağlayıcısının removable async child'ıdır. Server/Instance kendi başına item deposu, fizik, timer veya worker kurmaz. Modülün entity + pending rezervasyon bütçesi ortaktır; dört blokluk 3D hücreler yakınlık arar. Hareketli ID'ler yoğun listede, entity başına indeksle O(1) silinir. Tek tur collision okuma cache'i 2048 hücre, tek motion obstacle listesi 512 kutu ile sınırlıdır. Kaynak generator sampler'ı kullanılabildiği için basit fizik sorguları chunk kodlamaz.

Drop önce en çok 128 entity için kapasite ayırır, ID/UUID/nesneleri hazırlar. Await edilen iptal callback'lerinden sonra inventory snapshot, pencere/revision, instance, konum ve batch epoch yeniden denetlenir. Commit kaynak item'ları düşer ve yeni entity'leri ekler; arada await yoktur. Capacity/iptal/stale durumda eski authoritative veri geri yazılmaz. Dolu chest/barrel için hazırlanan block side effect aynı final world planına bağlanır. Bütün etkiler valid olduktan sonra `Instance.set_blocks`, eşya commit ve container temizliği await olmadan yapılır; abort iptal/exception yollarında rezervasyonu bırakır. Bu sözleşme özel effect commit'lerinin hata vermemesini gerektirir; disk veya async ağ işi publish aşamasına aittir.

Pickup eşya başına picking kilidi ve kaynak stack/inventory karşılaştırmasıyla yeniden giriş ve iki oyuncu yarışını korur. Birleşme picking entity'lere dokunmaz. Kısmi toplama, stack limiti ve canonical player inventory korunur. Commit edilmiş inventory ağda tamamlanamazsa kapanışta resync denenir; oyuncu ayrılırsa retry referansı bırakılır. Ağ hatası authoritative item'ı geri ekleyip çoğaltmaz.

İzleyici başına kilit ve bounded seen durumu vardır. Görüş sadece ACK'li chunk'lardır; en yakın max_visible seçilir. Kısa ömürlü karşılaştırma anahtarı `Player.chunk_view_token` instance, transport view ve ACK prefix'ini içerir; kalıcı chunk kümesi değildir. Entity snapshot ve aynı seçim bir refresh'te paylaşılır; sonra bırakılır. En fazla 16 geçici writer coroutine birlikte çalışır, kalıcı gönderim kuyruğu yoktur. İptal edilmiş yazının frame'i gitmiş olabileceğinden spawn ihtimali IO öncesi kaydedilir, sonraki hareket mutlak senkronla düzeltilir.

Boş store'da worker/timer yoktur. Hareketli eşyalar 20 Hz hedefleyen tek isteğe bağlı worker ile ilerler. Durağan eşyalarda deadline veya dış olay beklenir. Fizik/birleşme/pickup bütçeleri yumuşaktır; generator/callback/network turu uzatabilir ve yoğunluk simülasyonu yavaşlatabilir. Hareketli item başına task/thread açılmaz. `auto_tick=False` manual/test clock yoludur. Worker hatası log + worker_error ile otomatik akışı durdurur; entity'ler inceleme/cleanup için tutulur. Ömür/void temizliği, child/parent teardown ve cancelled writer yolları test edilir.

Fizik gerçek collision kutularını kullanır fakat tam vanilla simülasyonu değildir. Survival loot/timing, hopper, lava/fire item hasarı, disk kaydı ve özel item components daha sonraki modüllerdir. Chunk fluid-count alanları ve düşük bellekli blok deposu korunmuştur.


## Yaşam, eylem uygunluğu ve respawn taşıması

VitalsModule bağlı oyuncu başına küçük slotted sağlık/food/XP ve monotonic vuruş durumu tutar. Passive regen/hunger/world tick yoktur. PlayerDamage/Heal callback'lerinden sonra revision, instance ve kaynak sahipliği tekrar doğrulanır. Hasar türleri mevcut RegistryManager.index_of sırasından alınır. PlayerEntityEvent ile visibility yalnızca gerçekten spawn edilmiş izleyicilere hasar/status/velocity paketlerini, kendi kilidi altında yollar. Health provider konfigürasyonu başlangıç/late-view metadata'sını doğru değerle kurar.

Olay öncelikleri kayıt sırasında stable sıralanır; varsayılan kayıt sırası korunur. Modülün senkron add_action_guard koşulu Player.can_interact üzerinden commit noktalarında yeniden çalışır. Ölüm veya respawn sırasında sadece başlangıçtaki packet hook'a güvenilmez: await sırasında değişen yaşam durumu eski blok/inventory/drop/pickup/move planını geçersiz kılar. Guard listesi yalnızca kullanılan sunucuda ayrılır ve son guard kaldırılınca bırakılır. Çekirdek sağlık kuralı tutmaz.

Yeniden doğma ve `Player.transfer` ayrı bir geçici görevde mevcut chunk
grubunun ACK’ini bekler. Okuyucu bu sırada ACK’i alabilir. Geçiş dünya
üyeliğini, konumu ve hareket sürümünü ağ yazımından önce birlikte değiştirir.
`Respawn`, istemcinin dimension type kimliğini ve `Instance.level_name`
ile tanımlanan dünyayı taşır. Aynı tipteki dünyalar ayrı anahtarlar alır.
`PlayerWorldResetEvent` ACK görünümünü, eski varlıkları ve açık menüleri
temizleyen modülleri çalıştırır. Dünya değişirse eski oyuncuların Tab
profilleri de kaldırılır. Canlı geçişte envanter, sağlık, XP ve etkin
etkiler yeniden eşitlenir. Hedef ortadan kalkarsa kaynak dünyada chunk
akışı yeniden başlar.

`NetherPortalModule` en fazla 128 çerçeve ve 128 temas/bekleme kaydı
tutar. Çerçeveler chunk başına indekslenir ve blok değişiklikleri toplu
geçersizleştirmeye gider. İşçi yalnız temas veya çerçeve kontrolü
beklediğinde çalışır. En büyük çerçeve tek blok işlemiyle yazılır ve
önbellekler mevcut chunk düzenleme yoluyla geçersizleştirilir. Çıkış
kurma araması yatay halkalar arasında event loop’a kontrolü verir.

Health state ölümü commit eder, fakat respawn işi son damage yayını bitene kadar gerektiğinde tek future bekler. Sonraki respawn callback'i içinde yeniden ölüm olsa bile mevcut iş tamamlanmadan ikinci görev açılmaz. Cancellation/disconnect kapanış yolu işi bırakır; yarım transport reset client'ı kapatır. Aynı görevden reentrant ModuleContext.aclose kendi completion future'ını beklemez, farklı görevler beklemeye devam eder.

PlayerCombatModule health provider'ın kaldırılabilir child'ıdır. Silah/zırh default component'leri paylaşılan packed binary veriden okunur; item/voxel başına kalıcı sözlük yoktur. Bir saldırı dar menzil/AABB ve sınırlı collision ray'i kullanır. Monotonic charge, armor/toughness ve basit knockback vardır; kaynak equipment ve hedef geçerliliği hem attack callback'i hem damage callback'i sonrası kontrol edilir. İkinci aşama sync guard, hasar beklerken uzaklaşan hedefe eski melee planını uygulamaz. Extra task/global tick yoktur.

Bu modüller aynı-instance sağlık/ölüm/respawn ve ortak melee temelidir; tam survival/food simülasyonu, tüm damage tag/armor/effect kuralları, combat özel saldırıları/projectile, hareket solver'ı, cross-world transfer ve persistence tamamlanmadı. Genel attribute codec'inin bulunması otomatik attribute/effect sistemi anlamına gelmez. GUI görsel kontrolü hâlâ açık gereksinimdir. Önceki fluid-count alanları ve compact blok deposu değişmedi.


PlayerDeathEvent committed ölümden hemen sonra, ilk HUD/efekt ağ yazısından önce bildirilir. Ağ publish iptali olayı sessizce atlamaz veya sağlığı geri almaz. Vitals.sync/refresh mevcut HUD, attribute, XP ve gerektiğinde ölüm ekranını authoritative durumdan yeniden kurar. Yaşam/efekt yayını en fazla 16 geçici viewer işi ve oyuncu başına yazma deadline'ı kullanır; normal hareketin maliyeti değiştirilmez.


## Ortak envanter ve survival işlem sınırı

Envanter sahipliği CreativeModule'den ayrıldı. Tek PlayerInventoryModule, seçilen game-mode'lar için tek inventory tutar; creative cephesi eski kullanımda aynı context'e gömülü yalnızca-creative sağlayıcı kurar. Dış sağlayıcı kurulmuşsa modül bağımlılığı explicit cleanup ile kaydedilir. Container inventory hook'u priority=-50 ile dünya politikalarından önce çalışır; kurulum sırası bir menü click'ini creative clone'a dönüştürmez. InventoryChange/Equipment bildirimi revision/selected token'ıyla tekilleştirilir.

SurvivalModule, Inventory + ItemEntities hizmetlerine bağımlı opt-in dünya politikasıdır. MiningData hedef hardness ve alet maskelerini bytes üzerinde okur; 31 tool programı ve tekil metadata paylaşılır. BlockLoot, derlenmiş TLV programını yalnızca işlem sırasında yorumlar. Item ad registry'si ayrıca tembel encoded binary-search tablosudur. Blok başına loot/rule nesnesi, blok başına item component veya tick nesnesi ayrılmaz.

Blok planı son olaylardan sonra resource hazırlama hook'unu çağırır. Drop kaynakları önceden ayrılır; bütün yan etkilerin valid denetimi ve dünya expected snapshot'ı aynı commit'e girer. Kısa senkron bölüm world + container content + mining loot + tool/placement item değişikliklerini uygular. Publish bundan sonradır. Post-commit blok bildirimi iptal edilse bile hazırlanmış etkilerin publish yolları denenir; kaynak tüketimi geri alınmış gibi eski snapshot tekrar yazılmaz. İptal edilen hazırlıkta rezervasyonlar bırakılır.

Scheduler yalnızca aktif mining deadline'ları varken tek task açar; 1024 varsayılan/4096 üst miner sınırı ve 128 deadline/adım vardır. Bitiş için bekleyen async olaylar bir geçici completion task/oyuncu sınırındadır; abort/leave/death/reset/provider kaldırma bunları iptal eder. Heap sürekli tombstone biriktirmez; son miner'da tamamen temizlenir. Aynı instance görünürlük yayını 16 geçici writer ve 0.25 s yazma sınırını paylaşır. Çok oyunculu yayın hâlâ instance oyuncularını tarar; bu aşama gerçek ağ kapasitesi kanıtı değildir.

Hız/zemin/suya gömülme durumu işlem başında snapshot'tır; koşul değişince işlem iptal edilir. Büyüsüz/no-explosion/no-block-entity-component loot bağlamı açıktır; dynamic sherd adaptörü yoksa işlem reddedilir. Sağlık modülü ölüm inventory/XP'sini korumaya devam eder. Özel crafting/processing, pasif food/regen, XP orb, damage ortam kuralları, tam alet/item component davranışı, ışık ve gerçek GUI doğrulaması sonraki açık gereksinimlerdir. Fluid count short, compact depo, generator sampler ve cache invalidation sözleşmeleri korunur.


## Crafting ve ortak ekran sahipliği

RecipeData, 1030 normal tarifi sabit 25-byte record, paylaşılan ingredient kümeleri ve item→aday posting listeleri üzerinde tutar. Matcher geçici Recipe/CraftMatch üretir; grid <=9, shaped mirror/bounds ve shapeless bipartite matching sınırlıdır. Normal Slot'tan farklı ItemStackTemplate ve IDSet/optVarInt alanları hedef 26.1 kaynaklarından doğrulanır. Book 64 entry'lik 17 önceden kodlanmış batch'tir; listeyi her oyuncu için JSON ağacına dönüştürmez. Yalnızca istenince recipe ad bankası açılır.

CraftingModule player 2×2 alanını canonical inventory'de, 3×3 girdileri yalnızca açık oturumda tutar. Preview slotu gerçek stok değildir. Result işlemi source snapshot + son CraftEvent + drop reservation doğrular; material/remainder/output commit'i yield etmez. Shift bir pakette 64 craft, drop 128 stack, grid 9 hücreyle sınırlıdır. Native statement/registry bilgisi CraftingModule'e aittir; core Server hiçbirini kendiliğinden açmaz.

PlayerInventoryModule ortak screen claim/window counter sözleşmesini sağlar. Claim yeni token'ı önce ayırır; InventoryScreenEvent önceki ekranları kapatır. Await içinde daha yeni claim açılmışsa eski open ilk içeriği yazmaz. Container ve crafting aynı monotonic ID kaynağını paylaşır. Provider yalnızca menü kullanmış oyuncu için counter tutar; disconnect/kaldırmada bırakır. Son ekran kapandığında owner boşalır, eski packet ID'sinin tekrar kullanılması için counter sıfırlanmaz.

Ekrandan çıkan input'lar önce provider pending custody'ye taşınır; server bütçesi/drop iptali sessiz item kaybına dönüşmez. En fazla 16 dönüş stack'i ve sadece bu alan doluyken bir InventoryChange aboneliği vardır. Kaynak beklerken değişirse pending sahipliği korunur. Bu bir persistence sistemi değildir; player/provider kapanışı normal inventory ömrünü sonlandırır. Cursor mevcut ortak dönüş yolunu kullanır.

UI/network kilitleri WeakValueDictionary'de yalnızca aktif kullanım boyunca yaşar. Book send task'ları sadece yazı sürerken takip edilir; core write timeout'a ek 0.25 s deadline vardır. Reentrant kendi yazısından kaldırma, aynı kilidi yeniden beklemez; bu client kapanır. Teardown en fazla 16 geçici player temizliğiyle sınırlandırılır. Global tick, thread, arka plan workbench görevi veya boşta world aboneliği eklenmez. Özel recipe türleri, food/effect uygulaması, processing ve GUI doğrulaması geniş hedefin devamıdır.


## Uygulamanın oluşturduğu entity ve su deadline'ları

LivingEntitiesModule, Server.next_entity_id ile player/item kimlik alanını
paylaşır; instance/chunk hücre index'i ve oyuncu başına sınırlı visible state
tutar. Registry tip ve temel boyutlar ortaktır. Spawn, attribute, health/pose,
absolute move ve remove aynı viewer kilidinde sıralanır; başarısız/iptal edilen
spawn kaydı belirsiz olarak tutulup remove/spawn ile yeniden kurulur. IO öncesi
snapshot alınır. Health değişimi hareket paketine dönüştürülmez. World reset
eski viewer kaydını bırakır; yeniden spawn normal ACK yolunu bekler. Sadece
entity varken join/view abonelikleri vardır. Durağan canlı entity için task yok;
ölüm gövdeleri tek deadline worker'ını paylaşır. Can/menzil/ekipman snapshot'ı
ve callback sonrası guard aynı melee commit'inde kullanılır. AI ve entity
fiziği ayrı politikalardır; bu modül NPC'yi doğal olarak yürütmez veya saldırtmaz.

Su ve lav kuralı en çok 64 değişim ile 512 bağımlılık içeren blok planını
paylaşır. Su ve lav seviyeleri aynı akış geometrisini ve en yakın düşüş
aramasını kullanır. Yüz geçişi iki çarpışma yüzünün birleşimini kontrol eder.
Sonuç önbelleği 1024 girişlidir. Lavı kabul eden blok durumları 26.1'in
gerçek `canHoldFluid` çağrısıyla üretilen 3.735 baytlık bit tablosundadır.
Tablo ilk lav kurulumu sırasında yüklenir.

Lav tepkisi, kova ve blok planındaki son durum üzerinde hesaplanır ve
okunan komşu hücreler de işlem bağımlılığı olur. Son durum ve kuyruk
rezervasyonu kabul edilirse aynı depo işlemiyle kesinleşir. Cızırdama
1501 efektiyle bu aşamadan sonra yayınlanır. Akan lav normal seviyeler arasında
yükselirse 26.1 seçimi sonraki lav adımının bekleme süresini artırabilir.
Eşik ve taban süre, dimension verisindeki `minecraft:gameplay/fast_lava`
değerine göre seçilir.

WaterFlowModule kuyruk biletlerini, bekleyen/işlenen konum ve hazırlanmış plan
rezervasyonları için aynı max_pending bütçesinde tutar. BlockInteractEvent
effect'i commit'ten önce konumları ayırır ve iptal halinde bırakır. Su ve lav
aynı konumdaki beklemelerini ayrı anahtarlarla tutar. Heap'te yalnızca canlı
pending girişleri vardır. Aynı konum yeniden
zamanlanınca sınırsız eski deadline oluşmaz. Düzenlenmiş chunk/eşya sınırında
plan uygulanmaz, işlenen konum korunur ve worker duraklar. Uygulama düzelttiği
bütçeden sonra resume çağırır. Harici dünya politikaları rezervasyon yapmalı
veya wake bütçe hatasını kendileri yönetmelidir; senkron Instance API'si su
modülüne bağlanmaz. on_blocks sadece bu sözleşmenin dışındaki yayınlar için
sınırlı bir fallback'tir ve aşımı worker_error/log ile bildirir.

Akıştan etkilenen kırılgan blok loot'u varsa item batch prepare edilir; son
expected/source denetiminden sonra dünya, drop ve kuyruk commit'i yield etmez.
Olay/ağ yayını bu bölümden sonradır. Worker yalnızca deadline kuyruğu doluyken
vardır; adım ve süre sınırı planlar arasında denetlenir. Kapanış/reentrant
kaldırma kendi callback zincirini beklemez; epoch eski rezervasyonları geçersiz
kılar. Kararlı sıvıda bekleyen işler ve worker kapanır. Dünya kaldırıldığında
ona ait beklemeler temizlenir. Sıvı blokları normal blok deposunda kalır.

2 Kasım vanilla GUI kontrolü giriş/PLAY/terrain/HUD içindir. Yeni entity hasarı
ve su akışı için görsel GUI kontrolü hâlâ açıktır. Geniş hedefte food/hunger,
processing, özel tarifler, daha fazla entity davranışı ve ışık/biyom çalışması
devam eder; çekirdek bunları kendiliğinden kurmaz.


## Seçimli tüketim ve sayısal metabolizma deadline'ları

FoodModule inventory+vitals'a bağlıdır; effects ve exhaustion kuralları açıkça
bağlanır. Tüketim kaydı kaynak item kimliğini/sayım snapshot'ını, instance ve
el/slot bilgisini denetler. Commit öncesi item/remainder/effect/drop hazırlığı
tamamlanır; callback sonrası yeniden doğrulanan kaynaklar yield olmadan yazılır.
Post-commit publish kesilirse aynı bounded actor anahtarı dirty düzeltmesini
tutar; ikinci kez item/food commit edilmez. Kullanım finish status 9'u, living
flags temizliği ve native inventory düzeltmesinden önce taşır.

StatusEffectsModule immutable sözlük nesli ve sınırlı hidden envelope kullanır.
Değişmiş nesle ait publication mevcut durumdan yeniden kurulur; ağ yazısında
değişim sürerse bounded deadline onarımı seçilir. Absorption, cancellable hasar
olayları ve son source guard sonrası sağlık commit'ine katılır; süresi dolmuş
bir shield, expiry işi henüz çalışmasa da hasarı ememez. Emilen hasar victim
food exhaustion üretmez. Synchronous damage/effect commit gözlemcileri derived
metabolizma durumunu ağ IO'sundan önce günceller; melee attacker maliyeti de
health/entity commit callback'inde oluşur. Mining callback'i world/resource
commit'inden sonra çalışır. Bu güvenilir senkron callback'ler yield etmemelidir.

DeadlineQueue opt-in servislerce sahiplenilir, Server tarafından oluşturulmaz.
Aktör anahtar bütçesi prepared/running/pending/repair işlerini kapsar. Heap eski
girişleri en fazla 2N+64 düzeyinde compaction ile tutar; tek worker ve en fazla
16 geçici callback vardır. Reentrant kaldırma kendi callback zincirini beklemez;
epoch eski rezervasyonları geçersiz kılar. Effect failure kuyruğu hata bilgisiyle
duraklatır; canonical dünya/envanter/health verileri geri alınmış gibi gösterilmez.

Metabolizma hunger katmanlarını zaman aralıkları olarak hesaplar. Açlık sınırına
ulaşmayacak kısa bir etki için ayrı 20 Hz işi oluşturulmaz. Yenilenme/starvation
tek timer ilerlemesini paylaşır; koşul değişimi doğru kalan süreyi korur. Doymuş,
sağlıklı normal oyuncu yalnızca küçük bounded kayıt tutar, deadline/worker açmaz.
Creative/spectator kayıt tutmaz. Local grid ve gecikmiş callback politikası
native global tick fazıyla tam eşdeğer değildir; sunucu gecikmesinden sonra
bir anda biriken çok sayıda hasar/iyileşme uygulanmaz. Su maliyeti accepted
hareketin hücre sorgularıdır; native physics/anti-cheat olduğunu iddia etmez.

Food kayıtları 43 sabit boyutlu compact row + paylaşılan program bytes'tır;
runtime dev item-components JSON ağacını taşımaz. Her blok/entity için besin
nesnesi, global oyun tick'i, thread veya runtime bağımlılık eklenmedi. Chunk
encoder'ının block-count ardından fluid-count short alanları korunur.

## İsteğe bağlı pişirme ve ortak tarif kitabı

`world/processing.py` paylaşılan lazy compact recipe/fuel/index bankalarını açar;
107 tarif × 12 byte, 1506 yakıt short'u ve 3×1506 aday short'u. Provenance ve
yakıt programının JSON nesne ağacı runtime'da tutulmaz. `world/cooking.py` saf
sayısal native işlem sırasıdır. Girdi/yakıt/çıktı sınırı öncesindeki ara tick'ler
tek hesapta birleştirilir; önemli sınırlar hook ve atomik commit için bırakılır.
Bu kernel tek başına scheduler, dosya IO veya event oluşturmaz.

`modules/processing.py`, ContainerModule'ün session/claim/click altyapısını özel
slot/menu/property hook'larıyla kullanır. Çekirdekte yeni oyun handler'ı yoktur.
Ortak DeadlineQueue kaydı, fırın ömrünce kapasiteyi rezerve eder; pending/running
işler ayrı fırın kapasitesini aşamaz. Varsayılan 256 fırın, 32 transaction adımı,
16 geçici callback, heap compaction sınırı 2N+64'tür. Boş fırında deadline ve
worker yoktur. Pasif rezervasyon event loop başlamadan geçerlidir; otomatik iş
commit'i event loop ister. Gerçek task yalnız aktif servis worker'ı ve geçici
callback'lerdir. İzleyicisiz fırında gereksiz 20 Hz UI yayını yapılmaz.

Async Burn/Smelt hook'u sonrasında generation, queue epoch, kaynak slotları ve
dünya bloğu tekrar denetlenir. Lit world commit ve üç slot/timer commit'i yield
olmadan yapılır. Bildirim sonrası exception canonical işlemi tekrarlamaz. Dirty
lit flag'i yalnız bir mevcut state yayını tutar; eski blok güncellemeleri
kuyrukta birikmez. İçerik yayınında gönderilmiş revision yalnız başarılı IO'dan
sonra kaydedilir; iptal edilmiş yazı bir sonraki publish'i bastıramaz.

`modules/recipe_book.py` aynı inventory sağlayıcısının seçilen crafting/processing
bankalarını tek kilit altında sırayla yayınlar. İlk batch reset, diğerleri append;
catalog generation değişince eski yayın durur. Kaldırma kalan provider'larla
yeniden reset eder. Callback kendi writer'ının kaldırılmasını bekleyip deadlock
oluşturamaz; bu reentrant durumda transport kapanır. Settings dört kitap için
ortak sekiz bittir, player leave/son provider kaldırmada bırakılır. Background
queue veya yeni join task'ı yoktur.

Autofill tek input/output dönüşünü ve player materyal planını await olmadan
commit eder. Fuel/cursor/offhand kaynak değildir. Kapasite taşması atomik ret,
component-aware autofill ve XP orb entegrasyonu açık eksiklerdir. Kullanılmış
tarif adetleri en fazla 107 anahtar ve her sayaç en fazla 2^31-1; ham replacement
bunları silmez. İçerik/enerji/kredi authoritative, boş örtük blok kayıtları cache
sayılır. Explicit handle cache eviction'a girmez. Native chunk unload/ticking ve
disk kaydı için uygulama politikası ayrıca gerekir. Fluid-count header korunur.

## XP: ortak entity yayını ve hazırlanmış ödül

ItemEntitiesModule'ün mevcut altı ağ yayını yöntemi `entity_replication.py` içine
ayrıldı. Item ve XP aynı ACK/instance/nearest-cap, serial/absolute repair ve
bounded viewer yazılarını kullanır; payload ItemStack veya XP değeridir. Eşya
deposu/kuralları taşımaya karıştırılmadı. Shape clip ayrı ortak yardımcıdır;
eşya ve XP kendi gravity/response politikasını uygular.

ExperienceModule tek bounded orb deposu, dört blokluk hücre indeksi, yoğun moving
listesi ve geçici player-cell snapshot'ı tutar. Her voxel için nesne, chunk başına
XP verisi, idle tick veya orb başına task yoktur. Her award'da yakındaki adaylar
value/40-ID-group indeksine bir kez alınır; her orb payı için bütün entity'ler
yeniden taranmaz. Merge maintenance cursor'u kayıtlar arasında sırayla ilerler;
bütçe sonundaki kayıtlar sürekli aç kalmaz. Silinmiş orb tekrar merge hedefi
olamaz. Duran oyuncuya yaklaşma, position değişiminde pickup denemesini uyandırır.

ExperienceBatch önceden kimlik/kapasite ve mevcut merge hedefi snapshot'ını tutar.
Farklı prepared batch'ler aynı mevcut hedefi sahiplenmez. valid/commit/abort
senkrondur; publication sonradır. FurnaceExperience bank snapshot'ı, revision ve
XP receipt'ini aynı world/inventory commit'e bağlar. Aynı world işleminin contents
drop effect'i revision'ı artırabilir; bütün effect'ler önceden doğrulandığı için
XP commit'i bu meşru sibling değişimiyle yanlış reddedilmez. Native tarif başına
award sınırları korunur; miktarlar toplanıp farklı değerli orb'a çevrilmez.

XP balance hesabı saf `world/experience.py` içindedir. Doğrudan büyük grant
cooperative generator üzerinden hazırlanır; sınırlı orb payı senkron hesaplanır.
Vitals tek XP HUD kilidini paylaşır, snapshot kilit alındıktan sonra okunur.
İptal edilen yayın XP servisinde coalesced pending kaydı olarak kalır. Sınırlı
onarım mevcut bakiyeyi gönderir, canonical puanı yeniden vermez. Reentrant writer
kaldırma kendi kilidini beklemek yerine ilgili transport'u kapatır.

Expiry, cooldown, merge ve hareket aynı servis worker/timer'ını paylaşır.
Boş store ve bitmiş cooldown/publish durumunda task yoktur. Boşalan map/set
backing tabloları bırakılır. Bilinen eksikler README'dedir: Mending, death/ore/mob
XP, tam fluid/özel surface/pose ve native chunk fazı. Bütün ham kaynak/evidence
JSON'u runtime'da saklanmaz; yalnız küçük seçili XP kimlikleri tutulur.

## Arazi örneklemesi ve biyom depolama

`EndGenerator`, ana ve dış adaları iki yatay kafes örneklemesiyle
hesaplar. Sütun profili taş aralığını ve quart biyomu belirler.
Obsidiyen sütunları ve küçük chorus şablonları aynı dünya koordinatlarından
türetilir. Tamamen boş chunk’ta blok bölümü ya da malzeme dizisi ayrılmaz.

`EndPortalModule`, chunk başına sınırlı portal alanı dizini kullanır.
Teması hareket ve chunk onayı olaylarında kontrol eder. Son göz, portal
blokları, envanter ve hazırlanabilen blok ganimeti aynı işlemde kesinleşir.
Portalın blok varlığı kaydı chunk ve canlı güncelleme yollarında gönderilir.
Jenerik yalnız ilgili oyuncuya gider. İstemcinin dönüş komutu bağlantının
eski chunk onayını tüketen geçişi başlatır. Yatak ve iniş alanı geçişin
kesinleştiği anda yeniden doğrulanır.

`NetherGenerator` taban, tavan ve küçük yükselti farkları için chunk
başına dörder kafes değeri örnekler. Aynı sütun profili alçak geçitleri,
kaya çıkıntılarını ve sıvı yüksekliğini belirler. Profil altı byte dizisinde
saklanır. Chunk kurulurken 32 KiB geçici malzeme dizisine düşey aralıklar
yazılır. Bölümler `ChunkBlocks.set_section` ile sıkıştırılır ve Y=128
üzerinde blok bölümü ayrılmaz. Lav kaynakları ve düşen lav aynı sıvı
sayısı alanına katkı verir. Dekor konumları dünya koordinatlarına bağlıdır.

Nether sütun önbelleği varsayılan olarak 16 KiB ve sekiz girişle sınırlıdır.
Modül boşta işçi açmaz. Yeni portal çıkışı, üreticinin zemin önerisini
canlı bloklarla doğrular. Arama en fazla 16 blok öteye gider ve birkaç
adaydan sonra event loop’a kontrolü verir. Son blok işlemi çerçeveyi,
çıkış yolunu ve dayanakları aynı anda doğrular.

Arazi hâlâ uygulamanın seçtiği bir generator'dır. Yeni LandscapeGenerator,
continental/height/river/heat/moisture alanlarını sabit noktalı 2D kafesten alır.
16 blok hizası kafes ölçeklerini böldüğünden bir katmanın 256 sütunu dört hash
köşesini paylaşır. Sütun alt zemini bytearray dilimleriyle yazılır; derin tek
değerli taş ve eksik hava bölümleri 4096 hücrelik buffer ayırmaz. Yeraltı 3D
gürültüsü, doğal spawn, leaf decay veya dünya tick'i eklenmez.

Terrain state'leri ayrı küçük worldgen.json içindedir; yalnız arazi için tam
gameplay tablosu yüklenmez. Leaf state'leri persistent/dry olarak hedef26.1
tablosundan derlenir. Paylaşılan materyaller immutable'dır. En çok sekiz
smoothstep eğrisi tutulur. Sparse sampler'ın koordinat cache'i tembeldir,
byte ve giriş sınırlarını birlikte uygular. Seed/sea-level değişimi onu bırakır;
Instance görüntü invalidation ve authoritative düzenlemeler ayrı sorumluluktur.

Savan seçimi mevcut sıcaklık ve nem değerlerini kullanır. Ağaçlar aynı sekiz
blokluk aday ızgarasından gelir. Akasya gövdesini ve tacını sabit şablonlar
belirler. Şablonlar ortak ve sınırlı bir önbellekte paylaşılır. Sütun üretimi
ve tek blok sorgusu aynı şekli ve yerleşimi okur. Ağaç örnekleme kenarı dört
bloktur. Gövde ve yapraklar yalnız arazi üstünde yerleştirilir.

BiomeSection immutable scalar veya en fazla64 girdili palet/byte indeks taşır.
ChunkBlocks.biomes bütün sütunun varsayılanını paylaşır; _biomes yalnız bölüm
override'larını tutar. Deepcopy ortak biyom verisini kopyalamaz; tek hücre
düzenlemesi yeni immutable bölüm üretir. Legacy wire biyomları okunabilir;
default registry biyomu decode'da örtük bırakılabilir. Snapshot bütçesi yeni
biyom verisini de konservatif ücretlendirir; temel blok cache ve modified chunk
sınırları sürer. `Instance.set_biome` kopyalama, yazma ve önbellek geçersizleştirmesini
senkron yapar.

`set_biome_live` ve `publish_biomes` güncel paletleri `chunk_biomes` paketiyle
gönderir. Paket, her sütun için aşağıdan yukarıya aynı biyom serileştiricisini
kullanır. Gönderici değişiklik deposundan okur ve arazi üretimi başlatmaz.
Blok, heightmap ve ışık baytları bu pakete girmez. Aynı yayın içinde değişmeyen
palet baytları izleyiciler arasında paylaşılır.

Play taşıması yalnız o sırada gönderilen chunk grubunu işaretler. Bu gruba
gelen biyom düzenlemeleri gerektiğinde koordinata göre birleştirilir ve grup
onaylanınca yayınlanır. Tamamlanan veya kesilen grubun kayıtları bırakılır.
İzleyici kapsamı ve paletler bağlantının mevcut yazma kilidi içinde okunur.
Böylece gecikmiş bir yayın yeni paleti eski veriyle değiştirmez. Biyom yayını
periyodik görev veya kalıcı koordinat kümesi açmaz.

RegistryManager.indices salt okunur mevcut registry sırasını paylaşır, NBT ağacı
veya biyom başına state nesnesi oluşturmaz. ChunkEncoder bu registry genişliğini
doğrudan palet için kullanır: mevcut65 biyom 7 bit; yerel palet1..3 bit. Quart
indeksi y,z,x sırasındadır. Sabit uzunluklu long dizisinden önce eski uzunluk
alanı eklenmez. Bu biçim yerel26.1 Strategy$2 ve PalettedContainer$Data bytecode'u
ile doğrulandı; statik inceleme gerçek Minecraft çalıştırıldığı anlamına gelmez.

Blok kodlaması temiz/benzersiz paletlerde mevcut compact indeksleri tekrar
kullanır. 1/2 bit depolar sınırlı translate tablolarıyla4 bite genişler;
4/8 bit ağ genişliklerinde array endian dönüşümü toplu yapılır. 5..7 bit
padded long'lar sınırlı indeks döngüsünde paketlenir. Dead slot, eşit state'in
wet/dry alias'ı ve >256 state global paleti önceki genel yoldadır. Bağımsız
test yazıcısı bütün genişliklerde aynı byte'ları doğrular; section fluid-count
alanı değişmez. Yeni task, thread, dependency veya global tick yoktur.

Fiziksel ışık ve heightmap aşağıdaki isteğe bağlı hizmete taşındı. Arazi ve
dekor çeşitliliği ile yeni GUI doğrulaması açıktır. Generator ve tek bölüm
callback'i senkrondur. Async pipeline bölümler arasında kontrol verir.

## Sınırlı fiziksel ışık hattı

LightingModule uygulamanın seçtiği instance'lara bağlanır. Çekirdekte yalnız
boş provider referansı ve async chunk köprüsü vardır. Bare Server ışık
worker'ı/veri tablosu açmaz; demo açıkça kurar. Normal streamer mevcut kendi
göreviyle chunk_async sonucunu bekler; chunk başına yeni görev açılmaz.

Build aracı kurulu, SHA256 ile sabitlenmiş 26.1 JAR'ında yalnız registry
bootstrap ve blok metadata işlemlerini çalıştırır. Tüm 29873 state için
light dampening, emission, üç heightmap predicate'i ve LightEngine'in gerçek
occlusion yüzleri alınır. Projection/normalization sonucu 537714 komşuluk
native getLightBlockInto işlemiyle karşılaştırılır. Bu metadata yürütmesidir;
native dünyada light engine veya Minecraft GUI çalıştırıldığı anlamına gelmez.
Runtime yalnız 90202 byte binary tablo ve küçük metadata yükler; Java gerekmez.

46 yüzün örtüşmesi packed bit matrisi, 53 altılı yüz örüntüsü ve state başına
byte indeksle tutulur. State başına Python kural nesnesi yoktur. Opaque block
dampening, wet/level/lit state değerleri ve yönlü yüz kapanışı tahmin edilmez.
Üç heightmap native predicate'lerden, bölüm taramasıyla padded long biçiminde
hazırlanır. Heightmap byte'ları chunk/frame cache anahtarının parçasıdır.

Tek lazy builder dokuz hazırlanmış chunk ile 48×48 alanı çözer. State paleti
byte.translate ile ortak ışık/şekil değerine çevrilir; volume bytearray, frontier
array('I') ve kuyruk üyeliği bytearray'dir. Kuyruk aynı hücreyi eşzamanlı iki
kez tutmaz; tüketilen prefix sıkıştırılır. Blok başına kalıcı Python nesnesi yoktur.
16 blok yatay halo, en fazla15 seviyeli yanal ışığın merkeze etkisini kapsar.

Uniform katmanlar bandın dışında paylaşılır. Asılı çatı altındaki karışık hava
bandı aşağı doğru kesilmez; bütün halo'yu kaplayan opaque katman ışığı keser.
Skylight olmayan dimension'da yalnız emitter bandı gerekir. Boyutun gönderilen
has_skylight değeri kullanılır; End adından karanlık varsayılmaz. Üst/alt ek
light section'lar da n+2 maskesine ve y,z,x nibble sırasına dahildir.

Sonuç ve hazırlanmış veri cache'leri ayrı byte/giriş sınırları kullanır. Tüm
world mutation yolları komşu sonuçları geçersiz kılar; native/legacy snapshot
çiftinin mevcut sözleşmesi değişmez. In-place modified chunk değişimi builder
guard'ını kirletir; yield sonrasında karışık/eski kaynak yayınlanmaz. Eş hedef
istekleri tek future paylaşır; bir caller'ın iptali diğerini iptal etmez.

Kirli koordinatlar coalesce edilir. Taşmada bounded instance/view geometry
cursor'u onarımı sürdürür; ACK bekleyen görüşler için küçük resync işareti
korunur. Sürekli görünür koordinat kümesi eklenmez. Yayın aynı-instance ACK
görüşüne en fazla16 geçici writer ile gider; timeout/cancel/reentrant teardown
ve stale kaynak yolları kontrollüdür. Boş işte worker veya timer yoktur.

Normalizasyon, flood, heightmap ve bölüm kodlama aralarında cooperative
kontrol vardır. Generator, deepcopy ve tek section hâlâ senkrondur; work_ms
yumuşak bütçedir. Bir işin volume'u max_cells ile sınırlanır. Native
incremental ticket/chunk light fazları ve yeni GUI kontrolü açık kapsamdır.

## ACK aralığındaki blok değişiklikleri

Gameplay yayını, henüz ACK almamış current view hücrelerini bağlantı başına
tembel bounded journal'a koyar. Tam ACK'li görüşte veri ayrılmaz. Chunk
watermark ilerleyince hücreler section'lara gruplanır; her packet yazısından
hemen önce canonical dünya tekrar okunur. Önceki writer beklerken daha yeni
değişen sonraki grup eski state ile ezilmez. Ardından PlayerViewEvent, ışık ve
diğer görünürlük modüllerini uyandırır. Journal boşalınca backing tablo bırakılır;
view hareketi/reset/disconnect eski kayıtları temizler. Sınır aşıldığında client
kapatılır; yapılmış world commit'i geri alınmış gibi davranılmaz.


## İsteğe bağlı doğal doğma ve saat projeksiyonu

ZombieSpawningModule ayrı policy'dir; ZombieModule/LightingModule child'ıdır.
İsimlerle sınırlı instance seçimi ve sabit sahiplik/pending sınırları tutulur;
doğma yüzünden kalıcı chunk koordinat kümesi veya voxel objeleri oluşmaz.
Candidate callback'inden sonra global light revision ve dünya/oyuncu kaynakları
tekrar doğrulanır. Removable entity-removal observer sahipliği temizler.
Kendi actor'ları dışında entity'lere despawn uygulanmaz. Bütün category/ticket/
gamerule/pack/weather/border ve mob finalize davranışı diye sunulmaz.

Native predicate export EmptyBlockGetter/ZERO context'inde yetişkin zombidir;
bootstrap'ın bağlamadığı prevent_mob_spawning_inside/fire resource tag'leri aynı
JAR'dan tamamlanır. State flag'leri 29873B, native KeyframeTrackSampler ile tüm
günün skyDarken örnekleri 24000B; ikisi ortak immutable bytes'tır. Metadata
JSON'un kaynak hash ağacı runtime'da kalıcı ikinci kopya olarak tutulmaz.
Native level/world/AI oracle'ı veya GUI çalıştırılmaz. 26.1 Level artık
environment SKY_LIGHT_LEVEL değerinden skyDarken üretir; eski sinüs formülü yok.

Instance.time varsayılan frozen integer'dır; ancak rate açılınca WorldClock
oluşur. Server.game_time ve hareketli saat okunduğunda projekte edilir; global
tick/task/thread gerekmez. UpdateTime'ın native long gameAge +registry map +
VarLong ticks/FLOAT partial/FLOAT rate alanları korunur. Yeni periyodik saat
yayını eklenmez; başlangıç/respawn ve açık set_time yayını kullanılır.


## Oyuncu hareketi politikası

Çekirdek dört hareket decoder'ını tek son öneri yolunda birleştirir.
`PlayerMotionEvent` yalnız abonelik varsa ayrılır; çıplak server fizik kuralı
kurmaz. Async öneri callback'i içinde teleport/instance değişmişse eski paket
uygulanmaz. Teleport onayı konum kadar rotation/ground için de kapıdır.
`PlayerPositionEvent.reset_movement` yetkili teleportu istemci düzeltmesinden
ayırır. `Player.movement_epoch` commit öncesi değil, konumla birlikte ve network
await öncesi artar; türetilmiş düşüş durumu sonraki okumada da reseti fark eder.

`PlayerMotionModule` ayrı ve kaldırılabilirdir. Sağlık isteğe bağlı sağlayıcıdır;
verildiyse parent kaldırılması modülü de kapatır. Can/ölüm vitals'ın sahibi
kaldığı için hasar callback'leri, immunity ve commit-yayın sınırı korunur.
İniş mesafesi hasar await'inden önce tüketilir; geç iptal hasarı tekrarlamaz.
Hasar commit guard'ı instance/konum/epoch ve kayıt revision'ını tekrar sınar.

Kayıtlar küçük slotted nesnelerdir ve max_players ile sınırlıdır. Bir paketin
geçici hücre cache'i en çok 2048 girdidir; süpürme hücre/kutu sınırı dünya okumasını
sınırlar, ACK görünümü koordinat kümesi ayırmadan sorgulanır. Worker/task/timer/
global tick/oyuncu başına thread yoktur. Sabit sayıda paylaşılan boyut çözücüsü
native compact collision tablosunu kullanır. Bir senkron sweep'in CPU süresi için
sert zaman garantisi yoktur; uygulama generator.get_block kısa olmalıdır.

Native Avatar pose tablosu ve SAFE_FALL_DISTANCE/FALL_DAMAGE_MULTIPLIER default'ları
hash'i sabitlenmiş 26.1 JAR registry bootstrap'ından gelir. Geometri eksen sırası
ve floor/epsilon hesabı native bytecode ile karşılaştırılmıştır. Uygulamanın
10 blok mesafe sınırı, ACK politikası ve küçük pose seçimi native travel/hız/
flying denetiminin tamamı değildir. Tam özel blok yan etkileri/genel attribute/diğer enchants,
fluid yüzey yüksekliği, entity çarpışması ve zorunlu yerçekimi açık işlerdir.


## İniş ve büyü politikalarının ayrımı

Destek seçimi küçük geçici sorguda, paylaşılan statik native kutularla ve en fazla 512 kutu
işiyle yapılır. Hasar hesabı blok politikası, iki fall tabanı ve isteğe bağlı
Jump Boost'u birleştirir; dünya/etki callback'leri değişmişse eski hazırlanmış
hasar commit olmaz. Canın sahibi Vitals olmaya devam eder. Normal hareket
kaydı büyü/attribute haritası taşımadığı için oyuncu başına yeni alan yoktur.

`enchantments.py` tek paylaşılan tembel metadata ve bounded component parser'dır.
Eşya başına en çok 43 benzersiz registry ID'si, 0..255 level ve canonical sıralama
vardır. Native UntrustedSlot payload'ı length-prefixed; outbound normal slot
enchantment map'i length-prefix içermez. Girdiler normalize edilir, programatik
canonical item doğrulaması sırasız/duplicate payload'ı kabul etmez.

ArmorEnchantmentsModule ekipmanı hasar commit'inde okur; kendi oyuncu listesi,
worker/timer/queue oluşturmaz. Inventory/vitals parent kaldırma modülü de kapatır.
Hasar modifier'ları stable integer priority ile çalışır; varsayılan 0, koruma 100.
Bu değişiklik tam offensive enchantment, item component veya attribute motoru
değildir. Saf fall-base resolver server politikasıdır; attribute wire owner'ı
ve bütün modifier katmanları ayrıca geliştirilmelidir.

Java geliştirme aracı yalnız registry bootstrap, küçük custom enchantment
registry'si üzerinde gerçek ItemEnchantments codec roundtrip ve native
CombatRules math çağrısı yapar. FallOn/closest-support/tie düzeni pinned JAR
bytecode incelemesidir; native world/landing oracle'ı veya GUI testi değildir.
Runtime Java, üçüncü parti Python paketi ya da dünya tick'i gerektirmez.

## Ölümde eşya ve deneyim aktarımı

`PlayerDeathModule` ölüm olayında oyuncuya ait eşyaların kaynağını doğrular. Envanter, imleç, bekleyen iadeler ve açık üretim masası tek aktarıma girer. Diğer ekranlar `inventory.add_owned_source(prepare)` ile kişisel girdilerini bildirebilir. Hazırlanan nesne `items`, senkron `valid()` ve beklemeden, hatasız tamamlanan `commit()` sağlar. Ortak sandık ve fırın içeriği dünyaya aittir.

Eşya ve XP yerleri ayrıldıktan sonra oyuncunun envanteri ve XP bakiyesi aynı senkron adımda güncellenir. Kaynak değişirse bekleyen plan geçersizleşir. Boş yer yoksa kayıt dünyaya geçer. Kuyruğun varsayılan sınırları 64 kayıt ve serileştirilmiş yük için 1 MiB'dir. Oyuncu ayrıldığında kuyruk kendi başına ilerler. Süre dolunca kalan eşya veya XP silinir. Son kayıt işlenince zamanlayıcı durur. Kuyruk sınırında aktarımı kabul edilmeyen oyuncu envanter ve XP'sini korur.

26.1 JAR'ındaki Player, Inventory ve LivingEntity metotları XP hesabı, saçılma ve 40 tick toplama gecikmesinin kaynağıdır. Göz yükseklikleri ve Kaybolma Laneti tanımı aynı sürümden alınmıştır. Saçılmada Python'un rastgelelik üreteci kullanılır. Açık menüdeki girdiler sahipliğe göre aktarılır. Vanilla istemcide ölüm ile menü kapanmasının sırasını ve görsel sonucu doğrulamak hâlâ açık bir iştir.


## Chunk işçileri ve blok okumaları

Python 3.15, paket kökündeki dışa aktarımları ilk erişimde yükler.
Chunk işçisi bu sayede oynanış modüllerini yüklemeden çalışır.
Her alt yorumlayıcının başlangıç işlevi, yalnız o yorumlayıcıya ait
generator ve ışık hazırlama önbelleğini kurar. Thread havuzunda bu
veriler thread başına ayrıdır. Hazırlanmış komşu chunk verisi işçi
başına 3 MiB ve 96 girişle sınırlıdır. Registry ve encoder tabloları
sırasıyla en çok 4 ve 16 giriş saklar. Encoder anahtarı boyutun
yükseklik aralığını ve biyom kayıtlarını içerir.

Overworld ve Nether yapılarını kuran geçici sözlükler önbelleğe
girmeden önce chunk ve bölüm bazında paketlenir. Her yerleşim için
4 baytlık konum, durum ve sıvı kaydı ile 2 baytlık yazım sırası
tutulur. Bu sayılara bölüm ve dizilerin kendi maliyeti dahil değildir.
Sıra bilgisi eski palet sırasını korur. Tek blok sorgusu bölüm içinde
ikili arama yapar. Yerleştirme yalnızca hedef chunk'ı dolaşır.

Instance, işçiden gelen yerleşik arazi verisi önbellekteyken ilk
blok veya biyom sorgusunda paletleri ve paket içindeki konumları
indeksler. İndeks ve paylaşılan bölüm verisi mevcut chunk bütçesine
sayılır. Değiştirilmiş bloklar her zaman önceliklidir. İlk düzenleme
için yerel şablon gerekebilir, çünkü protokoldeki toplam sıvı sayısı
tek başına her bloğun sıvı bayrağını vermez. Önbellek dışında kalan
koordinatlarda generator'ın tek blok sorgusu kullanılır.

Overworld sorgusunda maden ve kaya damarlarının konumları, boyutun
yükseklik sınırlarıyla birlikte örnekleme önbelleğine alınır. Bir
mağara bloğu sorgulanırken aynı sütundaki boşluklar, ortak tavan ve
tabanlar dikkate alınarak toplu üretim sırasıyla işlenir. Dekorlar
aynı yerleştirme işlevini kullanır. Tek sorgu için tam bir chunk
ayrılmaz. Mağara yoğunluğu hesabının son 256 köşe değeri yorumlayıcı
başına saklanır. Anahtarlar sadece sayılardan oluşur.

## Görüş değişiklikleri ve onay sırası

Yerel 26.1 sürümünde `PlayerList` giriş ve mesafe paketlerinde sunucu
sınırlarını bildirir. `ChunkMap.getPlayerViewDistance` istemci isteğini
2 ile sunucu sınırı arasında tutar. İki mesafe paketi de tek VarInt
taşır. VoidMC kare görüş alanını ve merkeze uzaklık sırasını korur.

`ChunkTracker.plan` yükleme ve kaldırma koordinatlarını ihtiyaç
oldukça verir. Oyuncular yarıçap başına aynı sıralı diziyi paylaşır.
En çok sekiz yarıçap önbellekte kalır. Her konum iki bayt tutar.
Bir görüş değişiminde önce varlıklar kaldırılır. Merkez ve kaldırma
paketleri en fazla 64 paketlik gruplar halinde gönderilir.
Önceden hazırlanacak chunk gruplarının sayısı ayarla sınırlıdır.

Tamamlanan görüş merkez ve yarıçapla temsil edilir. Geçiş sırasında
eski alanın kesişimi ve onaylanan son grubun sıra numarası yeterlidir.
Bir geçiş daha tamamlanmadan yeni bir hedef gelirse onaylı konumlar
geçici bir bit dizisine aktarılır. Eski ve yeni alanın dizileri geçişte
birlikte bulunabilir. Tamamlanınca ikisi de bırakılır. Bağlantı bütün
grubu yazmadan gelen onay, o grubu görünür yapmaz.

Simülasyon alanı değiştiğinde ilgili modüller kendi işlerini yeniden
planlar. Yıldırım örnekleri eski alana göre hesaplanmış sıra numaralarını
bırakır. Ek bir sürekli döngü çalışmaz. Genel Vanilla chunk yükleme ve
simülasyon kuralları hâlâ kısmen desteklenir.

## Su altı bitkileri ve resifler

`mcserver/world/aquatic.py` deniz tabanı sütunlarını küçük, paylaşılan
`bytes` dizilerinden seçer. Şablonlar yalnız palet indislerini içerir ve
yorumlayıcı başına bir kez hazırlanır. Sıcak okyanus bulunan chunk'ta dört
8×8 alanın dokuz köşesi örneklenir. Aradaki değerler tam sayılarla
hesaplanır. Tek blok okuması aynı ölçek ve tuzla yalnız ilgili noktayı
örnekler. Resifler için kalıcı koordinat tablosu tutulmaz.

`BlockSection.from_palette` geniş malzeme tablolarında yalnız kullanılan
indisleri sayar. Sıralamayı korumak için bu indisleri numaralarına göre
sıralar. Su içeren bitkiler bölümün sıvı sayısına dahildir. Katı mercan
blokları suyun yerini alır. Bu ayrım `tools/ExportAquatic.java` ile
çıkarılan 26.1 blok durumlarıyla sınanır.

## End geçitlerinin yaşam döngüsü

`EndGatewayModule` merkezleri dünya ve chunk koordinatlarıyla dizinler.
Modül başına varsayılan sınır 20 çifttir. Açılmamış dönüş ucu da bu
sınıra dahildir. Her uç için oluşturulma zamanı, hedef, bekleme süresi
ve geçiş durumu saklanır. Geçit yaşı istemciye veri gönderilirken
hesaplanır. Ek görev veya periyodik tarama çalışmaz.

İki özel çerçeve tek `Instance.set_blocks` çağrısıyla yazılır. 90 hücre
kontrol edilir, boş kalacak hücreler için kayıt oluşturulmaz. Toplam 26
blok değişir. Yeni geçitlerin verisi hem mevcut izleyicilere hem sonradan
chunk alanlara gönderilir. Hareket sırasında yalnızca oyuncunun gövdesine
değen ve istemcinin aldığını onayladığı chunk'lar dikkate alınır. Aynı
geçit kullanımdayken ikinci bir istek dönüş ucu oluşturamaz. Yayın sırasında
dünya değişirse iniş alanı yeniden doğrulanır.

`tools/ExportEndGateway.java` ve `tools/build_end_gateway_fixtures.py` yerel
26.1 JAR dosyasından çerçeve düzenini, dört tohum için geçit sırasını ve
paket örneklerini çıkarır. `tests/test_end_gateways.py` bu örnekleri,
geçitlerin kaldırılmasını, ejderha döngüsünü ve TCP ile gidiş dönüşü sınar.

### Geçitlerde varlık hareketi

İlk uç açılınca canlıların, eşyaların ve deneyim kürelerinin mevcut
konum güncellemeleri geçit temasını da kontrol eder. Son uç silinince
bağlantı kaldırılır. Her uç en fazla iki aday tutar. İlk aday kaybolursa
ikinci aday aynı yayın sırasında geçebilir. Blok veya varlık kaldırılırsa
bekleyen kaydı silinir. Başarılı geçişten sonra tutulan bekleme tablosu
yalnız sayısal kimliklerden ve sürelerden oluşur. Varsayılan 20 çiftte
üst sınır 320 kayıttır.

Yayın öncesi geçidin hâlâ aynı olduğu, gövdenin teması, varlığın yaşam
durumu ve yolcu sırası tekrar kontrol edilir. Uzak geçişte eski izleyici
varlığı kaybeder. Yeni izleyici hedef chunk'ı onayladığında aynı kimlik
ve UUID ile oluşturma paketi alır. Binek sürücüsü için `entity_teleport`
paketinde Java 26.1 `DELTA | ROTATION` bayrakları, ikinci yolcu için
mutlak değerler kullanılır. Sıra `set_passengers` ile yeniden bildirilir.

### Araç hareketi ve depolar

`VehiclesModule` otomatik modda hareket bekleyen araçları kimlikleriyle,
park edenleri dünya ve chunk ile dizinler. Bu iki kümenin toplam boyutu
`max_vehicles` ile sınırlıdır. Sürücülü tekne doğrudan hareket paketlerini
izler. Park eden ilk araç blok değişikliklerine, ilk sabit huni vagonu
yakındaki eşyalara abone olur. Son araç ayrıldığında bu abonelikler
kaldırılır. Hareket bekleyen araç kalmadığında görev sonlanır.

Araç envanteri tek bir listede tutulur. Menü veya blok hunisi ilk kez
eriştiğinde `_CartStorage` bu listeyi ortak kap arabirimine bağlar.
Bekleyen eşya alımı sırasında aynı yığını ikinci kez aktarmamak için
huni vagonu önce eşya modülünün onayını alır. Konum değişiminde hedef
hunileri uyarılır ve uzaktaki açık araç menüleri kapatılır.

Java araç boyutları ve tür kimlikleri `tools/ExportEndGateway.java`
ile çıkarılır. `tests/test_gateway_vehicles.py` normal ve sandıklı
tekne ile sal türlerini, beş vagon türünü, dört istemcili görüş değişimini,
menü ve huni aktarımlarını ve park durumunu sınar.
