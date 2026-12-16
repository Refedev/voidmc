# Testler ve performans

[VoidMC](README.md) · [Mimari](ARCHITECTURE.md) · [Ayrıntılı ölçüm arşivi](docs/history/benchmarks.md)

## 0.10.0 ölçümleri

16 Aralık 2026 · Windows 11 · CPython 3.15.2

### Chunk üretimi

```bash
python tools/benchmark_terrain.py --layout biomes --count 150 --seed 42
```

Aynı bilgisayarda, aynı 150 koordinatta mağara hesabı değiştirilmeden hemen önce ve sonra birer koşu yapıldı. Her satır bir chunk’ın üretim süresini gösterir.

| Üretim | Ortalama | Medyan | P95 |
| --- | ---: | ---: | ---: |
| Her noktayı ayrı hesaplayan sürüm | 12,443 ms | 12,015 ms | 14,287 ms |
| Beş yatay noktayı birlikte hesaplayan sürüm | 10,351 ms | 10,021 ms | 11,912 ms |

Bu koşuda ortalama süre yaklaşık %17 azaldı. Üretim sıralıydı ve `Instance` önbelleği kullanılmadı. Işık hesabı, ağ aktarımı, bölüm kodlaması ve sıkıştırma bu sürenin dışındadır.
Tekrarlar arasında donanım yükü değişebilir.

Dört ayrı seed ve deniz seviyesi birleşiminde toplam 40 chunk’ın kodlanmış bölüm verisinin SHA-256 özetleri değişmedi. [Mağara testleri](tests/test_caves.py) altı gürültü katmanının toplu ve tekil sonuçlarını ayrıca karşılaştırır.

### Bellek

```bash
python tools/benchmark_memory.py --count 1000 --radius 8
```

| Örnek | Tutulan Python tahsisi |
| --- | ---: |
| Sunucu ve tek dünya | 489.472 bayt |
| Bekleyen sahte bağlantı başına | 1.404,9 bayt |
| Ayrı ölçülen görüş takipçisi başına | 121,7 bayt |

`tracemalloc` bu ölçümde içe aktarmaları ve gerçek soketleri kapsamıyor. Bu değerlerden toplam süreç RAM’i veya oyuncu kapasitesi hesaplanamaz.

### Boşta işlemci kullanımı

```bash
python -m tools.benchmark_vehicle_idle --count 100 --seconds 10
```

50 tekne ve 50 vagon park halindeyken 10,007 saniyede **0 hareket adımı** çalıştı. Süreç CPU sayacı 0,015625 saniye ilerledi. Ölçüm oyuncu, ağ ve arazi üretimi yükü içermiyor. [Deney koşulları](docs/history/benchmarks.md#16-aralık-2026--park-edilmiş-araçlar) sayaç çözünürlüğünü ve elle güncelleme karşılaştırmasını içerir.

## Doğrulama

| Kontrol | Sonuç |
| --- | --- |
| Python 3.15.2 tam test koşusu | 1.709 test geçti, 741,138 saniye |
| Creative, varsayılan işçi düzeni | 81 chunk, keep-alive ve uyumsuz protokol kontrolü geçti |
| Survival, `--cores 1` | 81 chunk, keep-alive ve uyumsuz protokol kontrolü geçti |
| Tek tek kapatılan seçenekler | 62 ayrı `--no-…` seçeneğiyle platform profilinin hazırlığı ve kapanışı geçti |

TCP denemeleri yerel geçici portlarda, seed 42 ve görüş yarıçapı 4 ile yapıldı. İki demoda da bağlantılar ve özel işçi havuzları kapandı. Tam test koşusu sırasında ayrı kontroller de çalıştığı için toplam süre performans karşılaştırmasına uygun değildir.

```bash
python -m unittest discover -s tests -v
```

İstemci denemesi için ilk terminalde demoyu başlatın. İkinci terminalde `python tools/fake_client.py` çalıştırın. Denemeden sonra sunucuyu `Ctrl+C` ile durdurun.

```bash
python run.py --host 127.0.0.1 --view-distance 4 --seed 42
```

Gerçek Minecraft istemcisiyle görsel doğrulama ayrıca yapılmalıdır. [Açık kontroller](GAMEPLAY_ROADMAP.md#10-öncesi-açık-işler) listelenmiştir.

## Ek ölçümler

- [Çok çekirdekli üretim ve çalışma kümesi](docs/history/benchmarks.md#090-sonrası-çok-çekirdekli-chunk-üretimi)
- [İlk chunk onayının bellek maliyeti](docs/history/benchmarks.md#i̇lk-chunk-onayını-bekleyen-koordinat-planı)
- [End geçitleri](docs/history/benchmarks.md#16-aralık-2026--end-geçitleri)
