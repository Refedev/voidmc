# VoidMC 0.12.0

**Minecraft Java 26.1 · Protokol 775 · Python 3.15+**

VoidMC ile Python’da kendi Minecraft sunucunuzu ve oyun kurallarınızı yazabilirsiniz.
Çekirdek bağlantıları, oyuncu hareketini ve chunk aktarımını yönetir.
Fizik, envanter, canlı davranışları ve dünya kaydı isteğe bağlı modüllerdir.
Çalışma zamanında yalnızca Python standart kütüphanesi gerekir.

[Hızlı başlangıç](#hızlı-başlangıç) · [Geliştirici rehberi](docs/developer-guide.md) · [Oynanış](docs/gameplay.md) · [Dünya üretimi](docs/world.md) · [Performans](BENCHMARK.md)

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
Survival için komuta `--gamemode 0`, dünya ve oyuncu kaydı için `--save-dir world-data` ekleyin.
[Tüm başlangıç seçenekleri](docs/developer-guide.md#hemen-çalıştır) · [Verdant ile masaüstünden yönetim](docs/verdant.md)

> [!IMPORTANT]
> Demo çevrimdışı giriş kullanır. Oyuncu adları Mojang üzerinden doğrulanmaz.
> Yukarıdaki komut bağlantıları kendi bilgisayarınızla sınırlar.

## Kendi sunucunuzu kurun

Aşağıdaki örnek, demo modüllerini yüklemeden tek bir platform dünyası açar.

```python
import asyncio
from mcserver import PlatformGenerator, Server, ServerConfig

server = Server(ServerConfig(host="127.0.0.1"))
server.default_instance = server.create_instance("lobby", PlatformGenerator())
asyncio.run(server.run())
```

[Özel sunucu](examples/custom_server.py) · [İki dünya](examples/two_instances.py) · [Survival](examples/survival_server.py)

## Geliştirme durumu

[0.12.0](CHANGELOG.md#0120--2027-01-01) ile [Verdant üzerinden yönetim](docs/verdant.md),
[Allay ile eşya toplama](docs/gameplay.md#allay-ile-eşya-toplama) ve
[aksolotl davranışları](docs/gameplay.md#aksolotllar) eklendi.
[Hızlı uçuşta chunk aktarımı](BENCHMARK.md#seyirci-uçuşu) ve canlıların doğma koşulları iyileştirildi.
Gerçek Minecraft istemcisindeki görsel kontrol hâlâ bekliyor.

[Sürüm notları](CHANGELOG.md) · [Bilinen eksikler](GAMEPLAY_ROADMAP.md) · [Mimari](ARCHITECTURE.md) · [Protokol](PROTOCOL_COVERAGE.md) · [Sürüm politikası](RELEASE_POLICY.md)
