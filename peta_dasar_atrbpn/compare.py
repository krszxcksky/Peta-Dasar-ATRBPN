"""Swipe dan split view: bandingkan peta dengan dan tanpa satu layer."""
from qgis.core import QgsMapRendererParallelJob, QgsMapSettings
from qgis.gui import QgsDockWidget, QgsMapCanvas, QgsMapCanvasItem, QgsMapToolPan
from qgis.PyQt.QtCore import QEvent, QObject, QRectF, Qt, QTimer
from qgis.PyQt.QtGui import QColor, QCursor, QPen

from .common import unplug
from .i18n import tr

GRAB = 8    # piksel di kiri dan kanan garis yang bisa ditarik


def others(canvas, layer):
    return [lyr for lyr in canvas.layers() if lyr != layer]


_retired = set()


def retire(job):
    """Lepaskan penggambaran yang sudah selesai atau dibatalkan. Objeknya tidak boleh terhapus saat masih berjalan
    atau saat sedang mengirim sinyal finished, jadi disimpan dahulu sampai benar-benar diam."""
    _retired.add(job)
    QTimer.singleShot(200, lambda: retire(job) if job.isActive() else _retired.discard(job))


class SwipeItem(QgsMapCanvasItem):
    """Gambar peta tanpa layer pembanding, dilukis di satu sisi garis."""

    def __init__(self, canvas):
        super().__init__(canvas)
        self.canvas = canvas
        self.image = None
        self.fraction = 0.5
        self.vertical = True    # garis tegak, digeser ke kiri dan kanan
        self.setZValue(50)

    def place(self, image, extent):
        self.image = image
        self.setRect(extent)
        self.update()

    def line(self):
        size = self.canvas.viewport().size()
        return self.fraction * (size.width() if self.vertical else size.height())

    def paint(self, painter, option=None, widget=None):
        if self.image is None:
            return
        whole = self.boundingRect()
        line = self.line() - (self.pos().x() if self.vertical else self.pos().y())
        side = QRectF(line, 0, whole.width() - line, whole.height()) if self.vertical \
            else QRectF(0, line, whole.width(), whole.height() - line)
        painter.save()
        painter.setClipRect(side.intersected(whole))
        painter.drawImage(whole, self.image)
        painter.restore()
        for color, width in ((QColor(0, 0, 0, 160), 4), (QColor("white"), 2)):
            painter.setPen(QPen(color, width))
            if self.vertical:
                painter.drawLine(int(line), 0, int(line), int(whole.height()))
            else:
                painter.drawLine(0, int(line), int(whole.width()), int(line))


class Swipe(QObject):
    def __init__(self, canvas, layer, vertical=True):
        super().__init__()
        self.canvas, self.layer = canvas, layer
        self.job = None
        self.dragging = False
        self.cursor = None      # kursor semula, selama diganti karena dekat garis
        self.item = SwipeItem(canvas)
        self.item.vertical = vertical
        self.timer = QTimer(self)   # gabungkan perubahan beruntun menjadi satu penggambaran
        self.timer.setSingleShot(True)
        self.timer.setInterval(150)
        self.timer.timeout.connect(self.render)
        canvas.mapCanvasRefreshed.connect(self.later)
        canvas.layersChanged.connect(self.later)
        canvas.mapToolSet.connect(self.tool_changed)
        canvas.viewport().installEventFilter(self)
        self.render()

    def later(self, *_):
        self.timer.start()

    def set_vertical(self, vertical):
        self.item.vertical = vertical
        self.item.update()

    def stop_job(self):
        job, self.job = self.job, None
        if job:
            unplug(job.finished, self.rendered)
            job.cancelWithoutBlocking()
            retire(job)

    def render(self):
        self.stop_job()
        settings = QgsMapSettings(self.canvas.mapSettings())
        settings.setLayers(others(self.canvas, self.layer))
        self.job = QgsMapRendererParallelJob(settings)
        self.job.finished.connect(self.rendered)
        self.job.start()

    def rendered(self):
        job, self.job = self.job, None
        if job:
            self.item.place(job.renderedImage(), job.mapSettings().visibleExtent())
            retire(job)

    def eventFilter(self, _, event):
        if self.item is None:
            return False
        kind = event.type()
        if kind not in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease):
            return False
        place = event.position() if hasattr(event, "position") else event.localPos()
        spot = place.x() if self.item.vertical else place.y()
        near = abs(spot - self.item.line()) <= GRAB
        view = self.canvas.viewport()
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton and near:
            self.dragging = True
            return True
        if kind == QEvent.Type.MouseButtonRelease and self.dragging:
            self.dragging = False
            return True
        if self.dragging:
            length = view.width() if self.item.vertical else view.height()
            self.item.fraction = min(0.98, max(0.02, spot / max(1, length)))
            self.item.update()
            return True
        if kind == QEvent.Type.MouseMove and not event.buttons():
            if near:
                if self.cursor is None:
                    self.cursor = QCursor(view.cursor())
                view.setCursor(Qt.CursorShape.SplitHCursor if self.item.vertical else Qt.CursorShape.SplitVCursor)
            elif self.cursor is not None:
                self.restore_cursor()
        return False

    def restore_cursor(self):
        cursor, self.cursor = self.cursor, None
        self.canvas.viewport().setCursor(cursor)

    def tool_changed(self, *_):
        self.cursor = None      # alat baru sudah memasang kursornya sendiri

    def close(self):
        if self.item is None:
            return
        item, self.item = self.item, None
        self.canvas.scene().removeItem(item)
        self.canvas.viewport().removeEventFilter(self)
        unplug(self.canvas.mapCanvasRefreshed, self.later)
        unplug(self.canvas.layersChanged, self.later)
        unplug(self.canvas.mapToolSet, self.tool_changed)
        self.timer.stop()
        self.stop_job()
        if self.cursor is not None:
            self.restore_cursor()


class SplitView(QObject):
    """Kanvas kedua di samping peta; posisi dan skala keduanya selalu sama."""

    def __init__(self, iface, layer, closed, panel=None):
        super().__init__()
        self.iface, self.main, self.layer = iface, iface.mapCanvas(), layer
        self.moving = False
        self.dock = QgsDockWidget("", iface.mainWindow())
        self.retitle()
        self.dock.setObjectName("PetaDasarSplit")
        self.canvas = QgsMapCanvas(self.dock)
        self.canvas.setCanvasColor(self.main.canvasColor())
        self.canvas.enableAntiAliasing(True)
        self.canvas.setMinimumWidth(200)
        self.tool = QgsMapToolPan(self.canvas)
        self.canvas.setMapTool(self.tool)
        self.dock.setWidget(self.canvas)
        width = self.main.width() // 2
        iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
        window = iface.mainWindow()
        if panel and not panel.isFloating() and window.dockWidgetArea(panel) == Qt.DockWidgetArea.RightDockWidgetArea:
            window.splitDockWidget(self.dock, panel, Qt.Orientation.Horizontal)   # tepat di samping peta, bukan di bawah panel
        window.resizeDocks([self.dock], [width], Qt.Orientation.Horizontal)
        self.canvas.setDestinationCrs(self.main.mapSettings().destinationCrs())
        self.canvas.setExtent(self.main.extent())   # tanpa extent awal, setCenter menghasilkan NaN
        self.dock.closed.connect(closed)
        self.main.extentsChanged.connect(self.follow_main)
        self.main.layersChanged.connect(self.update_layers)
        self.main.destinationCrsChanged.connect(self.follow_main)
        self.canvas.extentsChanged.connect(self.lead)
        self.update_layers()
        QTimer.singleShot(0, self.follow_main)   # setelah ukuran kanvas diketahui

    def retitle(self):
        self.dock.setWindowTitle(tr("Tanpa %s") % self.layer.name())

    def update_layers(self):
        self.canvas.setLayers(others(self.main, self.layer))
        self.canvas.refresh()

    def copy_view(self, source, target):
        if self.moving or not self.dock:
            return
        self.moving = True
        try:
            if target.mapSettings().destinationCrs() != source.mapSettings().destinationCrs():
                target.setDestinationCrs(source.mapSettings().destinationCrs())
            target.setCenter(source.center())
            target.zoomScale(source.scale())
            target.refresh()
        finally:
            self.moving = False

    def follow_main(self):
        self.copy_view(self.main, self.canvas)

    def lead(self):
        self.copy_view(self.canvas, self.main)

    def close(self):
        if not self.dock:
            return
        unplug(self.main.extentsChanged, self.follow_main)
        unplug(self.main.layersChanged, self.update_layers)
        unplug(self.main.destinationCrsChanged, self.follow_main)
        unplug(self.canvas.extentsChanged, self.lead)
        self.canvas.stopRendering()
        self.canvas.setLayers([])
        self.canvas.unsetMapTool(self.tool)
        dock, self.dock = self.dock, None
        self.iface.removeDockWidget(dock)
        dock.deleteLater()
