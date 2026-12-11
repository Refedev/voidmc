# VoidMC 0.9.0

Minecraft Java 26.1 (protokol 775) için Python ile yazılmış hafif, modüler sunucu framework’ü. Kendi oyun kurallarınızı ve dünyanızı oluşturun; oynanış modüllerini ihtiyacınız oldukça ekleyin.

**Python 3.15+ · Yalnız standart kütüphane · asyncio**

## Hızlı başlangıç

```bash
git clone https://github.com/BestMarker/voidmc.git
cd voidmc
python run.py
```

Minecraft Java 26.1 istemcisinden `localhost:25565` adresine bağlanın. Demo çevrimdışı giriş ve Creative oyun kipiyle açılır. Ayarları `voidmc.toml` dosyasından yapabilir veya `python run.py --help` ile seçenekleri görebilirsiniz.

## Kendi sunucunuzu kurun

```python
import asyncio
from mcserver import PlatformGenerator, Server, ServerConfig

server = Server(ServerConfig(host="127.0.0.1"))
server.default_instance = server.create_instance("lobby", PlatformGenerator())
asyncio.run(server.run())
```

Daha fazla örnek: [özel sunucu](examples/custom_server.py) · [iki dünya](examples/two_instances.py) · [Survival](examples/survival_server.py)

## Neler var?

- Java protokolü, giriş, yapılandırma, chunk aktarımı ve çoklu dünya
- Modüler olaylar, eklentiler, generator API’si ve değiştirilebilir blok deposu
- İsteğe bağlı envanter, crafting, redstone, canlılar ve Survival sistemleri
- Sınırlı önbellekler ve kuyruklar; boşta çalışan genel tick döngüsü yok

Özelliklerin ayrıntılı durumu için [oynanış yol haritasına](GAMEPLAY_ROADMAP.md) ve [protokol envanterine](PROTOCOL_COVERAGE.md) bakın.

## Belgeler

[Geliştirici rehberi](docs/developer-guide.md) · [Oynanış modülleri](docs/gameplay.md) · [Dünya üretimi](docs/world.md) · [Mimari](ARCHITECTURE.md) · [Bellek ölçümleri](BENCHMARK.md) · [Sürüm notları](CHANGELOG.md)

## Testler

```bash
python -m unittest discover -s tests -v
```

Hedef Python sürümü 3.15’tir. Bellek ölçüm yöntemi ve kapsamı [BENCHMARK.md](BENCHMARK.md) içinde açıklanır.
