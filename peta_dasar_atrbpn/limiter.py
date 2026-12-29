"""Batas ukuran cache: bila terlewati, tile yang paling lama tersimpan dihapus di latar."""
import time

from qgis.core import QgsSettings
from qgis.PyQt.QtCore import QObject, pyqtSignal

from .cache import trim
from .common import SETTINGS
from .worker import Worker

GB = 1024 ** 3
PAUSE = 20      # detik minimal antar-pemeriksaan isi folder


class Limiter(QObject):
    trimmed = pyqtSignal(int, float)    # jumlah tile terhapus, ukuran sekarang
    stored = pyqtSignal()               # satu tile baru tersimpan di cache

    def __init__(self, cache):
        super().__init__()
        self.cache = cache
        self.gigabytes = QgsSettings().value(SETTINGS + "batas_gb", 0.0, type=float)    # 0: tanpa batas
        self.root = None
        self.size = None        # None: belum pernah dihitung
        self.worker = None
        self.last = -PAUSE
        self.busy = False       # selama mengunduh area, penghapusan ditunda
        cache.saved = self.saved

    @property
    def limit(self):
        return self.gigabytes * GB

    def set(self, gigabytes):
        self.gigabytes = gigabytes
        QgsSettings().setValue(SETTINGS + "batas_gb", gigabytes)
        self.size, self.last = None, -PAUSE
        self.check()

    def saved(self, size):
        if self.size is not None:
            self.size += size
        self.stored.emit()
        self.check()

    def recount(self, *_):
        """Folder atau isinya berubah di luar perhitungan ini."""
        self.size = None
        self.check()

    def check(self):
        if self.root != self.cache.root:
            self.root, self.size = self.cache.root, None
        if not self.gigabytes or self.busy or self.worker or (self.size is not None and self.size <= self.limit):
            return
        if time.monotonic() - self.last < PAUSE:
            return
        stores, limit, root = dict(self.cache.stores), self.limit, self.root

        def done(result, error):
            self.worker, self.last = None, time.monotonic()
            if error or root != self.cache.root:
                return
            self.size, removed = result
            if removed:
                self.trimmed.emit(removed, self.size)
        self.worker = Worker(lambda stop: trim(stores, limit, stop), done)

    def downloaded(self, stores, places):
        """Unduhan area selesai: tile lamanya ikut dianggap baru, lalu batas diperiksa. places = {jenis: [(z, x, y)]}."""
        def refresh(stop):
            for kind, tiles in places.items():
                stores[kind].refresh(tiles)

        def done(result, error):
            self.worker, self.busy = None, False
            self.size, self.last = None, -PAUSE
            self.check()
        if not self.gigabytes:
            self.busy = False
            return
        self.worker = Worker(refresh, done)

    def close(self):
        self.cache.saved = lambda size: None
        if self.worker:
            self.worker.cancel()
            self.worker = None
