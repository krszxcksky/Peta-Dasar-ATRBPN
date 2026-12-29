"""Nama dan alat kecil yang dipakai semua bagian antarmuka."""
import math

from qgis.core import (Qgis, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsCsException, QgsProject,
                       QgsRectangle)
from qgis.PyQt.QtWidgets import QPushButton

TITLE = "Peta Dasar ATRBPN"
SETTINGS = "petadasar_atrbpn/"
LAYERS = {"wms": "Foto Udara ATRBPN", "tmi": "TMI ATRBPN"}
OLD_PHOTO = "Foto Udara ATRBPN (CSRT)"      # nama layer sampai versi 0.6.1
LEVEL = getattr(Qgis, "MessageLevel", Qgis)
WORLD = 40075016.685578488      # lebar dunia di EPSG:3857, meter
INDONESIA = QgsRectangle(94.5, -11.5, 141.5, 6.5)


def unplug(signal, slot):
    """Putuskan sinyal; sambungan yang sudah putus tidak boleh menggagalkan langkah berikutnya."""
    try:
        signal.disconnect(slot)
    except (TypeError, RuntimeError):
        pass


def button(text, slot):
    widget = QPushButton(text)
    widget.setAutoDefault(False)
    widget.clicked.connect(slot)
    return widget


def portal_layers(kind):
    return [lyr for lyr in QgsProject.instance().mapLayersByName(LAYERS[kind]) if lyr.providerType() == "wms"]


def place_of(layer):
    """Kembalikan (grup, urutan) layer di panel Layers, atau (None, 0)."""
    node = QgsProject.instance().layerTreeRoot().findLayer(layer.id())
    return (node.parent(), node.parent().children().index(node)) if node else (None, 0)


def update_old_layers():
    """Sekali untuk layer dari versi lama: ganti namanya, dan naikkan TMI ke atas foto udara."""
    for photo in QgsProject.instance().mapLayersByName(OLD_PHOTO):
        if photo.providerType() != "wms":
            continue
        photo.setName(LAYERS["wms"])
        for tmi in portal_layers("tmi"):
            (group, above), (other, below) = place_of(photo), place_of(tmi)
            if group and group == other and above < below:
                node = group.children()[below]
                group.insertChildNode(above, node.clone())
                group.removeChildNode(node)


def canvas_crs(canvas):
    return canvas.mapSettings().destinationCrs()


def zoom_to(canvas, rect, crs="EPSG:4326"):
    transform = QgsCoordinateTransform(QgsCoordinateReferenceSystem(crs), canvas_crs(canvas), QgsProject.instance())
    canvas.setExtent(transform.transformBoundingBox(rect))
    canvas.refresh()


def canvas_view(canvas):
    """Kembalikan kotak (x0, y0, x1, y1) EPSG:3857 yang tampil dan zoom tile yang setara dengannya."""
    transform = QgsCoordinateTransform(canvas_crs(canvas), QgsCoordinateReferenceSystem("EPSG:3857"), QgsProject.instance())
    try:
        rect = transform.transformBoundingBox(canvas.extent())
    except QgsCsException:
        return (0, 0, 0, 0), -1
    size = rect.width() / screen_pixels(canvas)
    if not 0 < size < float("inf"):
        return (0, 0, 0, 0), -1
    return (rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum()), math.log2(WORLD / 256 / size)


def tile_zoom(zoom):
    """Zoom tile yang dipilih QGIS untuk tampilan itu: yang ukuran pikselnya terdekat, jadi batasnya di 1,5 kali."""
    return math.floor(zoom + math.log2(1.5))


def screen_pixels(canvas):
    """Lebar peta dalam piksel layar yang sebenarnya; berbeda dari canvas.width() bila skala tampilan Windows bukan 100%."""
    return max(1, canvas.mapSettings().outputSize().width() * canvas.mapSettings().devicePixelRatio())


def zoom_to_tile(canvas, z, x, y):
    """Tengahkan peta pada satu tile, tepat di zoom tile itu."""
    size = WORLD / 2 ** z
    left, top = (x + .5) * size - WORLD / 2, WORLD / 2 - (y + .5) * size
    half = screen_pixels(canvas) * size / 256 / 2
    zoom_to(canvas, QgsRectangle(left - half, top - half, left + half, top + half), "EPSG:3857")
