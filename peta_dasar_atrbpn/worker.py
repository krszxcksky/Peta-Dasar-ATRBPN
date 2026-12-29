"""Pekerjaan lama di thread latar, supaya jendela QGIS tidak pernah ikut menunggu."""
import threading

from qgis.PyQt.QtCore import QObject, pyqtSignal

_running = set()   # objek harus tetap hidup sampai hasilnya sampai


class Worker(QObject):
    """Jalankan function(stop) di latar, lalu done(hasil, galat) di thread utama."""
    _ready = pyqtSignal(object, object)

    def __init__(self, function, done):
        super().__init__()
        self.done = done
        self.stopped = threading.Event()
        self._ready.connect(self._deliver)
        _running.add(self)
        # daemon: QGIS tetap bisa ditutup walau portal belum menjawab
        threading.Thread(target=self._work, args=(function,), daemon=True).start()

    def _work(self, function):
        result = error = None
        try:
            result = function(self.stopped.is_set)
        except Exception as exc:
            error = exc
        try:
            self._ready.emit(result, error)
        except RuntimeError:   # QGIS sedang ditutup
            pass

    def _deliver(self, result, error):
        _running.discard(self)
        if not self.stopped.is_set():
            self.done(result, error)

    def cancel(self):
        """Hasilnya tidak dipakai lagi. Thread berhenti sendiri."""
        self.stopped.set()
