"""Indikator status server: titik berwarna, keterangan, dan waktu jawab."""
import time

from qgis.PyQt.QtCore import QTimer, QUrl, pyqtSignal
from qgis.PyQt.QtWidgets import QHBoxLayout, QLabel, QToolButton, QWidget

from . import portal
from .cache import image_type
from .common import canvas_view, tile_zoom, unplug
from .i18n import tr
from .language import put

INTERVAL = 60       # detik antar-pemeriksaan, hanya selama panel terlihat
SLOW = 3000         # milidetik
COLORS = {"periksa": "#9e9e9e", "baik": "#2e9e44", "captcha": "#e0a800", "lambat": "#e07000", "mati": "#d03030"}


class ZoomLabel(QLabel):
    """Zoom tile yang sedang dipakai peta; selalu mengikuti peta."""

    def __init__(self, canvas):
        super().__init__()
        self.canvas = canvas
        canvas.extentsChanged.connect(self.refresh)
        canvas.destinationCrsChanged.connect(self.refresh)
        self.refresh()

    def refresh(self, *_):
        zoom = tile_zoom(canvas_view(self.canvas)[1])
        self.setText("Zoom %s" % ("-" if zoom < 0 else zoom))
        self.setToolTip(tr("Zoom level peta sekarang. Foto udara tersedia di zoom %d sampai %d, TMI di zoom %d sampai %d.")
                        % (portal.ZOOMS["wms"] + portal.ZOOMS["tmi"]))

    def close_tasks(self):
        unplug(self.canvas.extentsChanged, self.refresh)
        unplug(self.canvas.destinationCrsChanged, self.refresh)


class StatusBar(QWidget):
    changed = pyqtSignal(str)

    def __init__(self, session):
        super().__init__()
        self.session = session
        self.reply = None
        self.state = "periksa"
        self.dot = QLabel()
        self.dot.setFixedSize(12, 12)
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.again = QToolButton()
        put(self.again, tr("Periksa"))
        self.again.clicked.connect(self.check)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.dot)
        row.addWidget(self.text, 1)
        row.addWidget(self.again)
        self.timer = QTimer(self)
        self.timer.setInterval(INTERVAL * 1000)
        self.timer.timeout.connect(self.check)
        self.show_state("periksa", tr("Status server belum diperiksa"))

    def show_state(self, state, text):
        self.state = state
        self.dot.setStyleSheet("border-radius: 6px; background: %s;" % COLORS[state])
        put(self.text, text)
        self.changed.emit(state)

    def watch(self, visible):
        """Periksa berkala hanya selama panel terlihat."""
        if visible and not self.timer.isActive():
            self.timer.start()
            self.check()
        elif not visible:
            self.timer.stop()

    def close_tasks(self):
        self.timer.stop()
        reply, self.reply = self.reply, None
        if reply:
            reply.abort()
            reply.deleteLater()

    def check(self, *_):
        if self.reply:
            return
        # Foto udara lebih dulu: TMI tetap dijawab portal walau sesinya sudah habis.
        self.kind = next((k for k in ("wms", "tmi") if k not in self.session.unavailable), "tmi") if self.session.active else None
        self.started = time.monotonic()
        reply = self.reply = self.session.get(self.session.sample_url(self.kind) if self.kind else QUrl(portal.BASE + "/"), 15)
        reply.finished.connect(lambda: self.answered(reply))

    def answered(self, reply):
        if self.reply is not reply:
            return
        self.reply = None
        elapsed = int((time.monotonic() - self.started) * 1000)
        status = reply.attribute(portal.ATTR.HttpStatusCodeAttribute)
        image = image_type(bytes(reply.readAll()))
        reply.deleteLater()
        if status is None:
            return self.show_state("mati", tr("Server tidak menjawab"))
        if status == 429 or status >= 500:
            return self.show_state("mati", tr("Server bermasalah (HTTP %s)") % status)
        speed = tr("%d ms") % elapsed if elapsed < 1000 else tr("%.1f detik") % (elapsed / 1000)
        if self.kind and self.session.active and not image:
            self.session.lost()
        if not self.session.active:
            return self.show_state("captcha", tr("Server aktif (%s). CAPTCHA perlu diisi") % speed)
        if elapsed > SLOW:
            return self.show_state("lambat", tr("Terhubung, tetapi server lambat (%s)") % speed)
        self.show_state("baik", tr("Terhubung (%s)") % speed)
