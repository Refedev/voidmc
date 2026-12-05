# VoidMC — 0.6.0

Minecraft Java sunucuları için hafif ve modüler bir Python framework’ü.
Kendi dünyanızı ve oyun kurallarınızı oluşturabilirsiniz.

**Minecraft Java 26.1 (protokol 775)** · **Python 3.15+** · **Yalnız standart kütüphane**

## Hızlı başlangıç

```bash
git clone https://github.com/Refedev/voidmc.git
cd voidmc
python run.py --host 127.0.0.1
```

Minecraft Java 26.1’den `localhost:25565` adresine bağlanın. Demo,
çevrimdışı girişle Nether/End portalları ve açık hava (`clear`) etkin Creative bir dünya açar.
Survival için `--gamemode 0`, spawn yakınına hazır portallar için `--demo-portals`,
görüş mesafesi ve CPU çekirdek bütçesi için `--view-distance 12 --cores 8` ekleyin
(kapatmak için `--no-nether`, `--no-end`; ayrıntılı ayarlar için `voidmc.toml`).

## Kendi sunucunuzu yazın

```python
import asyncio

from mcserver import PlatformGenerator, Server, ServerConfig

server = Server(ServerConfig(host="127.0.0.1"))
server.default_instance = server.create_instance("lobby", PlatformGenerator())

asyncio.run(server.run())
```

Diğer örnekler · [Özel sunucu](examples/custom_server.py) ·
[İki ayrı dünya](examples/two_instances.py) · [Survival sunucusu](examples/survival_server.py)

## İlerleme Durumu

✅ Çalışır durumda · 🟡 Kısmi / temel altyapı var · ⬜ Yapılacak

> Ayrıntılı oynanış kapsamı için [Oynanış yol haritası](GAMEPLAY_ROADMAP.md), paket bazlı durum için [Protokol envanteri](PROTOCOL_COVERAGE.md) dosyalarına bakın.

| Kategori | Özellik | Durum |
| --- | --- | :---: |
| **Ağ & Protokol** | Status / Server List Ping | ✅ |
| | Paket sıkıştırma (zlib) | ✅ |
| | Çevrimdışı giriş & Configuration | ✅ |
| | Çevrimiçi mod & Şifreleme | ⬜ |
| | Proxy desteği (Velocity / Bungee) | ✅ |
| **Altyapı & API** | Modüler olay & eklenti sistemi | ✅ |
| | Çoklu dünya (`Instance`) & transfer | ✅ |
| | Sunucu yapılandırma dosyası | ✅ |
| | Hazır sunucu profili & servis kaydı | ✅ |
| | Disk kalıcılığı (Save / Load) | ✅ |
| | Komut ağacı & Yetki (OP) sistemi | ✅ |
| | Sohbet | 🟡 |
| **Dünya & Boyutlar** | Overworld üretimi | ✅ |
| | Nether & End boyutları | ✅ |
| | Işıklandırma & Heightmap | ✅ |
| | Sıvılar & Doğal büyüme | ✅ |
| | Hava durumu, yağış & yıldırım | ✅ |
| | Çevresel hasarlar & Tuzaklar | ✅ |
| | Dünya sınırı & Oyun kuralları | ✅ |
| | Doğal yapılar (Structures) | ✅ |
| **Oyuncu & Envanter** | Görünürlük & Tab listesi | ✅ |
| | Creative & Survival envanteri | ✅ |
| | Crafting & Tarif kitabı | 🟡 |
| | Fırın ailesi | ✅ |
| | Depolar & Huni | ✅ |
| | İşleme masaları | ✅ |
| | Sağlık, açlık, efekt, nefes & uyku | ✅ |
| | Deneyim (XP) & Balıkçılık | ✅ |
| | İlerlemeler & İstatistikler | ✅ |
| | Scoreboard, Takımlar & HUD | ✅ |
| | Tam oyuncu fiziği & anti-cheat | 🟡 |
| **Bloklar & Redstone** | Temel blok etkileşimleri | ✅ |
| | Redstone devresi & Pistonlar | ✅ |
| | İleri mekanikler & Raylar | ✅ |
| **Canlılar & Savaş** | Savaş & Fırlatılabilirler | ✅ |
| | Çiftlik hayvanları | ✅ |
| | Düşman moblar & Bosslar | ✅ |
| | Köylü ticareti & Araçlar | ✅ |

## Belgeler

- [Geliştirici rehberi](docs/developer-guide.md) · [Oynanış modülleri](docs/gameplay.md) · [Arazi ve dünya](docs/world.md)
- [Mimari](ARCHITECTURE.md) · [Bellek ölçümleri](BENCHMARK.md) · [Protokol envanteri](PROTOCOL_COVERAGE.md)
- [Oynanış yol haritası](GAMEPLAY_ROADMAP.md) · [Sürüm notları](CHANGELOG.md) · [Haftalık yayın düzeni](RELEASE_POLICY.md)

## Test

```bash
python -m unittest discover -s tests -v
```
