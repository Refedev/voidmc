# Oynanış kapsamı

[VoidMC](README.md) · [Modül rehberi](docs/gameplay.md) · [Protokol envanteri](PROTOCOL_COVERAGE.md) · [Geliştirme günlüğü](docs/history/gameplay.md)

Demo aşağıdaki sistemleri bir araya getirir. Özel bir sunucuda modülleri ayrı ayrı kurabilirsiniz. [Sürüm notları](CHANGELOG.md) son etiketli sürümden sonra eklenen özellikleri de gösterir.

| Alan | Kullanılabilen davranışlar |
| --- | --- |
| Dünya | [Overworld, Nether ve End](docs/world.md), biyomlar, ışık, hava durumu, mağaralar, yapılar ve resifler |
| Oyuncu | [Görünürlük](docs/gameplay.md#oyuncu-görünürlüğü-ve-tab), hareket, [konum çubuğu](docs/gameplay.md#oyuncu-konum-çubuğu), istatistikler ve ilerlemeler |
| Survival | [Blok kırma ve yerleştirme](docs/gameplay.md#ortak-envanter-ve-temel-survival), açlık, sağlık, ölüm, yatak ve [yeniden doğma çapası](docs/gameplay.md#yeniden-doğma-çapası) |
| Eşya | [Crafting](docs/gameplay.md#oyuncu-crafting-alanı-ve-çalışma-masası), [tarif kitabı](docs/gameplay.md#oyuncuya-özel-tarif-kitabı), pişirme, depolar, huniler, deneyim ve balıkçılık |
| Çevre | [Redstone](docs/gameplay.md#temel-redstone), pistonlar, sıvı akışı, ateş ve bitki büyümesi |
| Canlılar | [Doğal düşman doğması](docs/gameplay.md#doğal-düşman-doğması-ışık-sorgusu-ve-dünya-saati), takip, hasar, çiftlik hayvanları, üreme, [arılar ve bal hasadı](docs/gameplay.md#arılar-ve-bal-hasadı), [piglin ile takas](docs/gameplay.md#piglin-ile-takas) |
| Doğal yaşam | [Yapı canlıları ve spawner’lar](docs/gameplay.md#yapı-canlıları-ve-spawnerlar), su canlıları, [kaplumbağalar ve yavrular](docs/gameplay.md#kaplumbağalar-ve-yavrular) |
| Yolculuk | [Nether portalı](docs/gameplay.md#dünyalar-arası-geçiş-ve-nether-portalı), [Ender Gözü](docs/gameplay.md#ender-gözü), [canlıların End yolculuğu](docs/gameplay.md#canlıların-end-yolculuğu), [End geçitleri](docs/gameplay.md#end-geçitleri), [tekne çarpışmaları, ray dönüşleri ve rampalar](docs/gameplay.md#tekne-sal-ve-vagonlar) |

## 1.0 öncesi açık işler

- [ ] Gerçek 26.1 istemcisinde girişten yeniden doğmaya kadar tüm temel akışı aynı sürümde denemek. Su akışı, gece düşman doğması, envanter, üretim ve boyut geçişlerini ayrıca kontrol etmek.
- [ ] Gerçek istemcide tekneyle kıyıya yaklaşmayı, art arda ray dönüşlerini ve canlıların [Nether portalından geçişini](docs/gameplay.md#canlıların-nether-yolculuğu) sınamak.
- [ ] [Ender Dragon karşılaşmasında](docs/gameplay.md#ender-dragon-ve-wither) kristale ok atmayı, arenaya geri dönünce sağlık çubuğunu ve dört kristalle yeniden çağırmayı gerçek istemcide doğrulamak.
- [ ] Blokların komşu ve destek kurallarını, özel eşya bileşenlerini, büyü ve ganimet istisnalarını genişletmek. Kalan canlı davranışları ve piston etkileşimleri için sınır durumlarını test etmek.
- [ ] Gerçek oyuncularla keşif, geri dönüş ve bağlantı kesme sırasında CPU, süreç belleği ve önbellek doluluğunu ölçmek. Çoklu istemci testlerini görsel kontrollerle tamamlamak.

[1.0 yayın ölçütleri](RELEASE_POLICY.md#10-için-ölçütler) sürüm kararında kullanılır. Ayrıntılı eski kontrol listesi [geliştirme günlüğünde](docs/history/gameplay.md#hedefin-devamı) korunur.
