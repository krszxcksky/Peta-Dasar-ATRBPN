"""Cakupan cache: satu layer kotak untuk TMI dan satu untuk foto udara, berisi daerah dan zoom yang sudah tersimpan."""
import time

from qgis.core import (QgsCategorizedSymbolRenderer, QgsCoordinateReferenceSystem, QgsCoordinateTransform,
                       QgsCsException, QgsFeature, QgsFillSymbol, QgsGeometry, QgsProject, QgsRectangle,
                       QgsRendererCategory, QgsVectorLayer)
from qgis.PyQt.QtCore import QObject, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QColor

from .cache import numbered_tiles
from .common import canvas_crs, canvas_view, unplug
from .english import WORDS
from .export import tile_rect
from .i18n import tr
from .worker import Worker

MARK = "petadasar_atrbpn/cakupan"
KINDS = {"tmi": "TMI", "wms": "Foto udara"}
NAMES = {"tmi": "Cakupan cache TMI", "wms": "Cakupan cache Foto Udara"}


def outline(zoom, tiles):
    """Gabungan kotak semua tile. Tile yang berurutan dalam satu kolom disatukan dahulu supaya cepat."""
    columns, shapes = {}, []
    for x, y in tiles:
        columns.setdefault(x, []).append(y)
    for x, rows in columns.items():
        rows.sort()
        first = last = rows[0]
        for y in rows[1:] + [None]:
            if y is not None and y <= last + 1:
                last = y
                continue
            rect = tile_rect(zoom, x, first)
            rect.combineExtentWith(tile_rect(zoom, x, last))
            shapes.append(QgsGeometry.fromRect(rect))
            first = last = y
    return QgsGeometry.unaryUnion(shapes)


def survey(stores, stop=lambda: False):
    """Dijalankan di thread latar. Kembalikan [(jenis, zoom, jumlah tile, bentuk)]."""
    out = []
    for kind in KINDS:
        levels = {}
        for z, x, y, _ in numbered_tiles(stores[kind].folder):
            if stop():
                return []
            levels.setdefault(z, set()).add((x, y))
        out += [(kind, z, len(levels[z]), outline(z, levels[z])) for z in sorted(levels) if not stop()]
    return out


def symbol(kind, zoom):
    color = QColor.fromHsv((zoom * 47) % 360, 230, 200)
    return QgsFillSymbol.createSimple({
        "color": "%d,%d,%d,35" % color.getRgb()[:3], "outline_color": color.name(), "outline_width": "0.6",
        "outline_style": "dash" if kind == "tmi" else "solid"})


class Coverage(QObject):
    changed = pyqtSignal(object)   # keterangan untuk pengguna

    def __init__(self, cache, canvas):
        super().__init__()
        self.cache, self.canvas = cache, canvas
        self.layers = {}        # jenis -> layer; layer baru dibuat bila jenis itu punya tile
        self.removed = set()    # jenis yang layernya dihapus pengguna; tidak dimunculkan lagi sampai dicentang ulang
        self.worker = None
        self.on = self.move = False
        self.timer = QTimer(self)   # tile baru datang beruntun; hitung ulang sesekali saja
        self.timer.setSingleShot(True)
        self.timer.setInterval(3000)
        self.timer.timeout.connect(self.compute)
        QgsProject.instance().layersWillBeRemoved.connect(self.leaving)
        QgsProject.instance().readProject.connect(self.drop_old)

    def close(self):
        unplug(QgsProject.instance().layersWillBeRemoved, self.leaving)
        unplug(QgsProject.instance().readProject, self.drop_old)
        self.show(False)

    def show(self, on):
        self.on = self.move = on
        self.removed = set()
        self.timer.stop()
        if on:
            self.changed.emit(tr("Menghitung cakupan…"))
            return self.compute()
        if self.worker:
            self.worker.cancel()
            self.worker = None
        layers, self.layers = self.layers, {}
        if layers:
            QgsProject.instance().removeMapLayers([layer.id() for layer in layers.values()])
        self.changed.emit("")

    def retranslate(self):
        """Bahasa diganti. Layer yang sudah diberi nama lain oleh pengguna dibiarkan."""
        for kind, layer in self.layers.items():
            if layer.name() in (NAMES[kind], WORDS[NAMES[kind]]):
                layer.setName(tr(NAMES[kind]))
        self.compute()

    def outdated(self, *_):
        """Isi cache berubah."""
        if self.on and not self.timer.isActive():
            self.timer.start()

    def leaving(self, ids):
        gone = {kind for kind, layer in self.layers.items() if layer.id() in ids}   # dihapus pengguna atau proyek ditutup
        if gone:
            self.removed |= gone
            self.layers = {kind: layer for kind, layer in self.layers.items() if kind not in gone}
            if not self.layers:
                self.show(False)

    @staticmethod
    def drop_old(*_):
        """Isi layer ini tidak ikut tersimpan di berkas proyek, jadi sisanya hanya layer kosong."""
        QgsProject.instance().removeMapLayers(
            [lyr.id() for lyr in QgsProject.instance().mapLayers().values() if lyr.customProperty(MARK)])

    def compute(self):
        if self.worker or not self.on:
            return
        stores, begun = dict(self.cache.stores), time.monotonic()

        def done(rows, error):
            self.worker = None
            self.timer.setInterval(max(3000, int(10000 * (time.monotonic() - begun))))
            if error:
                return self.changed.emit(tr("Cakupan tidak bisa dihitung: %s") % error)
            self.fill(rows)
        self.worker = Worker(lambda stop: survey(stores, stop), done)

    def create(self, kind):
        layer = QgsVectorLayer("MultiPolygon?crs=EPSG:3857&field=jenis:string&field=zoom:integer"
                               "&field=jumlah_tile:integer&field=kelas:string", tr(NAMES[kind]), "memory")
        layer.setCustomProperty(MARK, True)
        layer.setCustomProperty("skipMemoryLayersCheck", 1)    # QGIS tidak perlu bertanya saat ditutup
        layer.setReadOnly(True)
        QgsProject.instance().addMapLayer(layer, False)
        root = QgsProject.instance().layerTreeRoot()
        above = root.findLayer(self.layers["tmi"].id()) if kind == "wms" and "tmi" in self.layers else None
        parent = above.parent() if above else root      # TMI di atas foto udara, seperti layer petanya
        parent.insertLayer(parent.children().index(above) + 1 if above else 0, layer)
        self.layers[kind] = layer
        return layer

    def fill(self, rows):
        shapes = []
        for kind in KINDS:
            mine = sorted((r for r in rows if r[0] == kind), key=lambda r: r[1])    # zoom besar digambar paling atas
            if kind in self.removed or not (mine or kind in self.layers):
                continue
            layer = self.layers.get(kind) or self.create(kind)
            features, categories = [], []
            for _, zoom, count, shape in mine:
                feature = QgsFeature(layer.fields())
                name = "%s zoom %d" % (tr(KINDS[kind]), zoom)
                shape.convertToMultiType()
                feature.setGeometry(shape)
                feature.setAttributes([str.__str__(tr(KINDS[kind])), zoom, count, name])
                features.append(feature)
                shapes.append(shape)
                categories.append(QgsRendererCategory(name, symbol(kind, zoom), tr("Zoom %d (%d tile)") % (zoom, count)))
            provider = layer.dataProvider()
            provider.truncate()
            provider.addFeatures(features)
            layer.setRenderer(QgsCategorizedSymbolRenderer("kelas", categories))
            layer.updateExtents()
            layer.triggerRepaint()
        moved, self.move = self.move, False
        text = tr("TMI (garis putus-putus) dan foto udara (garis utuh) ada di layer terpisah. Warna menunjukkan zoom; lihat panel Layers.")
        if not rows:
            text = tr("Belum ada tile di folder cache.")
        elif moved and not any(s.intersects(QgsRectangle(*canvas_view(self.canvas)[0])) for s in shapes):
            self.go()
            text += tr(" Peta diarahkan ke daerah yang tersimpan.")
        self.changed.emit(text)

    def go(self):
        box = QgsRectangle()
        for layer in self.layers.values():
            box.combineExtentWith(layer.extent())
        box.scale(1.1)
        try:
            transform = QgsCoordinateTransform(QgsCoordinateReferenceSystem("EPSG:3857"), canvas_crs(self.canvas), QgsProject.instance())
            self.canvas.setExtent(transform.transformBoundingBox(box))
            self.canvas.refresh()
        except QgsCsException:
            pass
