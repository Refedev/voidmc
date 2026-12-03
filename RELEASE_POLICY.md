# VoidMC sürüm ve yayın düzeni

Kaynak deposu https://github.com/BestMarker/voidmc. Güncel geliştirme sürümü
0.3.0’dır. Python çalışma ve test hedefi 3.15+, çalışma zamanı bağımlılıkları
yalnız standart kütüphanedir. Minecraft hedefi Java 26.1, protokol 775’tir.

## Haftalık commit

Her pazar Türkiye saatiyle 20.00’de (Europe/Istanbul) haftanın birikmiş
değişiklikleri incelenir. Aynı hafta eklenen her özellik için ayrı sürüm
numarası verilmez. Değişiklik yoksa boş commit veya yeni sürüm oluşturulmaz.

Tamamlanmış değişiklikler ve belgeleri, Python 3.15 testleri ve ilgili TCP
kontrolleri geçince tek toplu commit olarak kaydedilir ve `origin` deposuna
gönderilir. Commit mesajı kapsadığı haftayı ve somut değişiklikleri açıklar.
Başarısız test veya tamamlanmamış işlem varken yayın yapılmaz. Uzak değişiklikler
önce incelenir ve korunur. `force push` kullanılmaz.

Haftalık commit bir sürüm yayını gerektirmez. Haftanın değişiklikleri birlikte
kullanılabilir ve belgelenmiş bir ilerleme oluşturuyorsa en fazla bir 0.x sürümü
çıkarılır. Hata düzeltmeleri patch değerini, yeni API veya davranış topluluğu
minor değerini ilerletir. 1.0 öncesi API kırılmaları minor sürüm notlarında
belirtilir. `pyproject.toml`, `mcserver.__version__` ve README başlığı aynı
değeri taşır. Sürüm notları `CHANGELOG.md` içinde tutulur. Başarılı commit için
`v0.x.y` etiketi kullanılır. Etiket ve yayın hazır olmadan sürüm artırılmaz.

## Yayın doğrulaması

- Python 3.15 ile `python -m unittest discover -s tests -v` başarılı olmalı.
- Etkilenen demo ve bağımsız TCP istemcisi senaryoları geçmeli. Geçici
  sunucular, bağlantılar ve modül görevleri doğrulama sonunda kapanmalı.
- Ağ alanları ve kimlikleri hedef 26.1 kaynağından doğrulanmalı. Chunk section
  başlığında blok sayısından sonraki `fluid count` short korunmalı.
- Bellek veya generator değişmişse ilgili ölçümler kaydedilmeli. Tracemalloc
  sonuçları Python tahsisidir; toplam süreç RAM’i ve oyuncu kapasitesi değildir.
- Değişen API, sınırlar ve bilinen eksikler belgelenmeli. Gizli bilgiler, yerel
  ortamlar, günlükler ve Mojang JAR dosyaları repoya alınmamalı.

`.gitattributes`, native veri ve Java doğrulama kaynaklarının byte’larını
platformlar arasında korur. Bu dosyaların SHA-256 özetleri doğrulama verisidir.
Diğer metinler LF satır sonuyla saklanır.

## 1.0 için ölçütler

1. Geliştirici, belgelenmiş `Server`, `Player`, `Instance`, generator, blok deposu
   ve olay API’leriyle kendi oyununu kurabilmeli. Temel API’deki planlı kırılmalar
   çözülmüş veya geçiş yolu belgelenmiş olmalı.
2. `GAMEPLAY_ROADMAP.md` içindeki temel oynanış kapsamı yeniden değerlendirilip
   açık ve test edilebilir hale getirilmeli. Hedefin zorunlu maddeleri
   tamamlanmalı. Sayılan codec’ler tek başına oyun uyumluluğunu kanıtlamaz.
3. Giriş, configuration, chunk/ışık/biome aktarımı, hareket, blok etkileşimleri,
   envanter, temel crafting ve survival döngüsü gerçek Minecraft 26.1 GUI
   istemcisinde uçtan uca denenmiş olmalı. Sonuç ve kalan sınırlamalar yazılmalı.
4. Birden çok istemciyle izolasyon, yeniden giriş, modül kaldırma, kapasite ve
   kapanış senaryoları doğrulanmalı. Boşta gereksiz genel tick, görev veya
   sınırsız kuyruk bulunmamalı.
5. Hızlı ve Minecraft’a benzeyen arazi için temsilî üretim süreleri ve gerçek
   istemcide görsel örnekler bulunmalı. Bellek ve CPU iddialarının ölçüm kapsamı
   açık olmalı.
6. Kurulum, en az bir özel oyun örneği, API belgeleri, sürüm notları ve bilinen
   eksikler güncel olmalı. Bu ölçütler için kanıtlar incelenmeden 1.0 etiketi
   veya tamamlanma iddiası kullanılmamalı.

Çekirdek oyun kurallarını varsayılan olarak çalıştırmaz. Survival davranışları
isteğe bağlı modüllerde kalır. Haftalık yayın düzeni bu mimariyi değiştirmez.
