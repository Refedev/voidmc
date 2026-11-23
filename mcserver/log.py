"""
Log altyapısı.

Seviyeler (düşükten yükseğe):
  TRACE(5)  : ham paket baytları (hexdump), sık gelen paketler (konum, tick_end)
  DEBUG(10) : her paketin özeti, durum geçişleri
  INFO(20)  : bağlantı / oyuncu olayları
  WARNING+  : beklenmeyen durumlar

Console and optional file logging have independent levels. TRACE is opt-in.
Her satır bağlantıya özel bir ön ek taşır:   [#3 127.0.0.1:50412 LOGIN]
"""
from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

TRACE = 5
logging.addLevelName(TRACE, "TRACE")

_COLORS = {
    "TRACE": "\033[90m",
    "DEBUG": "\033[36m",
    "INFO": "\033[32m",
    "WARNING": "\033[33m",
    "ERROR": "\033[31m",
    "CRITICAL": "\033[41m",
}
_RESET = "\033[0m"


class _ConsoleFormatter(logging.Formatter):
    def __init__(self, color: bool) -> None:
        super().__init__("%(asctime)s.%(msecs)03d %(levelname)-7s %(message)s", "%H:%M:%S")
        self.color = color

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        if self.color:
            c = _COLORS.get(record.levelname, "")
            return f"{c}{text}{_RESET}"
        return text


def setup_logging(console_level: str = "INFO", log_dir: str | Path | None = None, file_level: str = "INFO") -> None:
    root = logging.getLogger("mc")
    root.setLevel(min(_parse_level(console_level), _parse_level(file_level)) if log_dir else _parse_level(console_level))
    for handler in root.handlers[:]:
        handler.close()
        root.removeHandler(handler)
    root.propagate = False

    use_color = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None
    if use_color and os.name == "nt":
        os.system("")  # Windows 10+ konsolunda ANSI renklerini açar

    console = logging.StreamHandler(sys.stdout)
    console.setLevel(_parse_level(console_level))
    console.setFormatter(_ConsoleFormatter(use_color))
    root.addHandler(console)

    if log_dir:
        Path(log_dir).mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(Path(log_dir) / "server.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")
        fh.setLevel(_parse_level(file_level))
        fh.setFormatter(logging.Formatter("%(asctime)s.%(msecs)03d %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S"))
        root.addHandler(fh)


def _parse_level(name: str) -> int:
    name = name.upper()
    if name == "TRACE":
        return TRACE
    level = logging.getLevelName(name)
    if not isinstance(level, int):
        raise ValueError(f"Geçersiz log seviyesi: {name}")
    return level


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"mc.{name}")


class ConnectionLogger(logging.LoggerAdapter):
    """Her mesajın başına [#id adres DURUM] ekler. Durum, bağlantının o anki durumundan okunur."""

    def __init__(self, conn) -> None:  # conn: Connection
        super().__init__(logging.getLogger("mc.conn"), {})
        self.conn = conn

    def process(self, msg, kwargs):
        c = self.conn
        return f"[#{c.id} {c.peer} {c.state.name:<13}] {msg}", kwargs


def hexdump(data: bytes, limit: int = 128) -> str:
    """Okunaklı hexdump: ofset, hex, ASCII. `limit` bayttan fazlası kesilir."""
    shown = data[:limit]
    lines = []
    for off in range(0, len(shown), 16):
        chunk = shown[off:off + 16]
        hexpart = " ".join(f"{b:02x}" for b in chunk).ljust(47)
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"    {off:04x}  {hexpart}  |{text}|")
    if len(data) > limit:
        lines.append(f"    ... (+{len(data) - limit} bayt daha, toplam {len(data)})")
    return "\n".join(lines) if lines else "    (boş)"
