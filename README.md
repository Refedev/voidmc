# VoidMC 0.11.0

**Minecraft Java 26.1 · Protokol 775 · Python 3.15+**

VoidMC, Python ile Minecraft sunucusu ve özel oyunlar geliştirmek için modüler bir kütüphanedir.
Çekirdek bağlantıları ve dünya aktarımını yönetir. Envanter, fizik, canlılar ve kayıt gibi oyun kurallarını siz seçersiniz. Çalışma zamanında yalnızca Python standart kütüphanesini kullanır.

[Hızlı başlangıç](#hızlı-başlangıç) · [Geliştirici rehberi](docs/developer-guide.md) · [Oynanış](docs/gameplay.md) · [Dünya üretimi](docs/world.md) · [Sürüm notları](CHANGELOG.md)

| Başlangıç kıyısı | Orman ve kiraz ağaçları | Mercan resifi |
| :---: | :---: | :---: |
| ![Kumluk kıyı ve ada](docs/maps/spawn.png) | ![Ormandan geçen nehir ve pembe ağaçlar](docs/maps/forest.png) | ![Sıcak okyanusun deniz tabanı](docs/maps/reef.png) |

*Seed 42 ile üretilen blokların üstten görünümü. [Haritaları kendiniz üretin](docs/world.md#örnek-haritalar).*

## Hızlı başlangıç

```bash
git clone https://github.com/Refedev/voidmc.git
cd voidmc
python run.py --host 127.0.0.1
```

Minecraft Java **26.1** ile `localhost:25565` adresine bağlanın. Demo Creative modunda açılır.
Survival için `python run.py --host 127.0.0.1 --gamemode 0` kullanın.

> [!IMPORTANT]
> Demo çevrimdışı giriş kullanır. Oyuncu adları Mojang üzerinden doğrulanmaz.
> Dünya kaydını açmak için `--save-dir world-data` ekleyin.

## Kendi sunucunuzu kurun

```python
import asyncio
from mcserver import PlatformGenerator, Server, ServerConfig

server = Server(ServerConfig(host="127.0.0.1"))
server.default_instance = server.create_instance("lobby", PlatformGenerator())
asyncio.run(server.run())
```

[Özel sunucu](examples/custom_server.py) · [İki dünya](examples/two_instances.py) · [Survival](examples/survival_server.py)

## Projenin durumu

0.11.0 geliştirme sürümüdür. [Oynanış kapsamı ve bilinen eksikler](GAMEPLAY_ROADMAP.md) ile [paket envanteri](PROTOCOL_COVERAGE.md) ayrı tutulur.

[Mimari](ARCHITECTURE.md) · [Testler ve performans](BENCHMARK.md) · [Sürüm politikası](RELEASE_POLICY.md)
