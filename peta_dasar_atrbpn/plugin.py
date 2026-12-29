import os

from qgis.core import QgsMessageLog, QgsProject, QgsRasterLayer, QgsSettings
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtWidgets import QPushButton

try:
    from qgis.PyQt.QtGui import QAction      # Qt6
except ImportError:
    from qgis.PyQt.QtWidgets import QAction  # Qt5

from . import portal
from .cache import DEFAULT_DIR, TileCache
from .common import INDONESIA, LAYERS, LEVEL, SETTINGS, TITLE, place_of, portal_layers, unplug, zoom_to, zoom_to_tile
from .coverage import Coverage
from .export import Exporter
from .i18n import language, tr, use
from .language import icon, put, said
from .limiter import Limiter
from .loader import TileLoader
from .panel import TAB_CACHE, TAB_EXPORT, TAB_MAP, TAB_VIEW, Panel
from .status import ZoomLabel

# Skala terjauh tiap layer. Tanpa batas ini, peta seluruh dunia membuat QGIS meminta ribuan tile sekaligus.
FARTHEST = {"wms": 300000, "tmi": 40000000}
ADD_LIMIT = 50      # hasil per poligon yang masih wajar ditambahkan sekaligus ke proyek


class PetaDasarPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.actions = []
        self.panel = None
        self.session = None

    def initGui(self):
        settings = QgsSettings()
        use(settings.value(SETTINGS + "bahasa", "id", type=str))
        folder = settings.value(SETTINGS + "folder", DEFAULT_DIR, type=str)
        if folder == "D:/cache":    # folder bawaan sampai versi 0.6.1; di Windows sama dengan D:/Cache
            folder = DEFAULT_DIR
        self.cache = TileCache(folder,
                               settings.value(SETTINGS + "simpan", False, type=bool),
                               settings.value(SETTINGS + "pakai", True, type=bool))
        if self.cache.save and self.cache.problem():   # misalnya drive D: sedang tidak terpasang
            self.cache.save = False
        self.session = portal.PortalSession()
        self.loader = TileLoader(self.session, self.cache)
        self.session.expired.connect(self.on_expired)
        self.limiter = Limiter(self.cache)
        self.coverage = Coverage(self.cache, self.iface.mapCanvas())
        self.limiter.stored.connect(self.coverage.outdated)
        self.limiter.trimmed.connect(self.on_trimmed)
        self.exporter = Exporter(self.session, self.cache, self.limiter)
        self.exporter.ended.connect(self.on_export_ended)
        for text, tab in ((tr("Tampilkan peta…"), TAB_MAP), (tr("Transparansi, swipe, dan split view…"), TAB_VIEW),
                          (tr("Folder cache…"), TAB_CACHE), (tr("Unduh dan ekspor foto udara…"), TAB_EXPORT)):
            action = QAction(text, self.iface.mainWindow())
            action.triggered.connect(lambda *_, t=tab: self.show(t))
            self.iface.addPluginToMenu(TITLE, action)
            put(action, text)
            self.actions.append(action)
        self.actions[0].setIcon(icon("icon"))
        self.actions[0].setToolTip(TITLE)
        self.iface.addToolBarIcon(self.actions[0])
        self.zoom = ZoomLabel(self.iface.mapCanvas())     # juga di bilah status QGIS, terlihat walau panel ditutup
        self.iface.statusBarIface().addPermanentWidget(self.zoom)
        QgsProject.instance().readProject.connect(self.loader.retarget)
        self.loader.retarget()

    def unload(self):
        unplug(QgsProject.instance().readProject, self.loader.retarget)
        self.zoom.close_tasks()
        self.iface.statusBarIface().removeWidget(self.zoom)
        self.zoom.deleteLater()
        self.exporter.close()
        if self.panel:
            self.panel.close_tasks()
            self.iface.removeDockWidget(self.panel)
            self.panel.deleteLater()
            self.panel = None
        self.coverage.close()
        self.limiter.close()
        self.loader.close()
        self.session.close()
        self.iface.removeToolBarIcon(self.actions[0])
        for action in self.actions:
            self.iface.removePluginMenu(TITLE, action)
        self.actions = []

    def show(self, tab=TAB_MAP):
        if not self.panel:
            self.panel = Panel(self.iface, self.session, self.cache, self.loader, self.exporter, self.limiter, self.coverage)
            self.panel.setWindowIcon(icon("icon"))
            self.panel.languages.chosen.connect(self.change_language)
            self.panel.map_tab.connected.connect(self.on_connected)
            self.panel.map_tab.show_layers.connect(self.show_cached)
            if not self.iface.mainWindow().restoreDockWidget(self.panel):
                self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.panel)
        self.panel.open(tab)

    def change_language(self, code):
        if code == language():
            return
        use(code)
        QgsSettings().setValue(SETTINGS + "bahasa", code)
        for action in self.actions:
            put(action, action.words.now())
        self.zoom.refresh()
        self.panel.retranslate()
        self.coverage.retranslate()

    def on_connected(self, found):
        self.put_layers(found)
        if self.exporter.need_login:
            self.exporter.resume()
            status = self.panel.map_tab.status
            put(status, said(status) + tr(" Ekspor dilanjutkan."))

    def put_layers(self, kinds):
        """Foto udara dahulu, lalu TMI di atasnya."""
        empty = not QgsProject.instance().mapLayers()
        self.loader.retarget()
        for kind in ("wms", "tmi"):
            if kind in kinds:
                self.put_layer(kind)
        if empty:
            self.go(lambda canvas: zoom_to(canvas, INDONESIA))

    def go(self, move):
        # QGIS mengarahkan proyek kosong ke seluruh dunia sesaat setelah layer pertama masuk, jadi tunggu itu dahulu.
        QTimer.singleShot(150, lambda: move(self.iface.mapCanvas()) if self.panel else None)

    def show_cached(self, kinds, place):
        """Tampilkan layer dari cache; tempat berisi tile tujuan bila peta sekarang tidak mempunyai isi."""
        self.put_layers(kinds)
        for kind in kinds:
            for layer in portal_layers(kind):
                node = QgsProject.instance().layerTreeRoot().findLayer(layer.id())
                if node:
                    node.setItemVisibilityCheckedParentRecursive(True)
        if place:
            self.go(lambda canvas: zoom_to_tile(canvas, *place[1:]))

    def put_layer(self, kind):
        """Pakai ulang layer lama (termasuk layer versi proxy) agar urutan dan gayanya tetap."""
        layers = portal_layers(kind)
        for layer in layers:
            self.limit_scale(kind, layer)
        if layers:
            return
        layer = QgsRasterLayer(self.loader.uri(kind), LAYERS[kind], "wms")
        self.limit_scale(kind, layer)
        for other in portal_layers("wms" if kind == "tmi" else "tmi"):
            group, index = place_of(other)
            if group:   # tepat bersebelahan: TMI di atas, foto udara di bawah
                QgsProject.instance().addMapLayer(layer, False)
                group.insertLayer(index if kind == "tmi" else index + 1, layer)
                return
        QgsProject.instance().addMapLayer(layer)

    @staticmethod
    def limit_scale(kind, layer):
        if not layer.hasScaleBasedVisibility():   # batas yang sudah diatur pengguna dibiarkan
            layer.setMinimumScale(FARTHEST[kind])
            layer.setScaleBasedVisibility(True)

    def on_expired(self):
        """Tampilkan pemberitahuan; panel baru dibuka saat pengguna mengekliknya."""
        bar = self.iface.messageBar()
        item = bar.createMessage(TITLE, tr("Sesi portal belum ada atau sudah habis."))
        button = QPushButton(tr("Isi CAPTCHA"))
        button.clicked.connect(lambda *_: self.show(TAB_MAP))
        button.clicked.connect(lambda *_: bar.popWidget(item))
        item.layout().addWidget(button)
        bar.pushWidget(item, LEVEL.Warning, 0)

    def on_export_ended(self, ok, message, output):
        self.iface.messageBar().pushMessage(TITLE, message, LEVEL.Success if ok else LEVEL.Warning, 0)
        QgsMessageLog.logMessage("%s %s" % (message, output), TITLE, LEVEL.Info)
        self.loader.retarget()      # tile yang baru ada di cache langsung tampil
        self.coverage.outdated()
        outputs = self.exporter.outputs
        if not ok or not self.exporter.params.get("add"):
            return
        if len(outputs) > ADD_LIMIT:
            self.iface.messageBar().pushMessage(TITLE, tr("%d berkas tidak ditambahkan ke proyek karena terlalu banyak. "
                                                "Buka dari folder hasilnya.") % len(outputs), LEVEL.Info, 0)
            return
        group = None
        if self.exporter.params.get("format") == "parts":
            group = QgsProject.instance().layerTreeRoot().insertGroup(0, os.path.basename(output))
        for path in outputs:
            layer = QgsRasterLayer(path, os.path.splitext(os.path.basename(path))[0], "gdal")
            if not layer.isValid():
                continue
            QgsProject.instance().addMapLayer(layer, group is None)
            if group is not None:
                group.addLayer(layer)

    def on_trimmed(self, count, size):
        self.coverage.outdated()
        text = tr("%d tile terlama dihapus dari cache karena melewati batas %g GB.") % (count, self.limiter.gigabytes)
        QgsMessageLog.logMessage(text, TITLE, LEVEL.Info)
        if self.panel:
            self.panel.cache_tab.trimmed(text)
