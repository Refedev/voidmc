"""
Tüm paket modüllerini import eder (import sırasında @register çalışır ve kayıt defteri dolar).
Paketler durum bazında ayrı dosyalardadır: aynı ID'li paketler birbirine karışmaz.
"""
from . import handshake, status, login, configuration, play  # noqa: F401

from . import gameplay

from . import entities
from . import vitals
from . import crafting
from . import effects
from . import processing
from . import light
from . import statistics
from . import advancements
