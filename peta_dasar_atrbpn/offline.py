"""Menampilkan isi cache tanpa portal: mencari lokasinya, dan mengisi zoom yang belum tersimpan dari zoom lain."""
import math
import os

from qgis.PyQt.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt
from qgis.PyQt.QtGui import QImage, QPainter

from .cache import image_type, numbered_tiles
from .common import tile_zoom
from .export import HALF_WORLD, SIZE, resolution
from .portal import ZOOMS

UP, DOWN = 5, 2     # sejauh ini zoom lain masih dipakai sebagai pengganti
RECENT = 30         # detik; tile yang tersimpan berdekatan waktunya dianggap satu tampilan peta


def locate(stores, view, zoom, stop=lambda: False):
    """Dijalankan di thread latar. view adalah kotak (x0, y0, x1, y1) EPSG:3857 yang sedang dilihat pengguna.

    Kembalikan ({jenis: jumlah tile}, tempat). tempat = (jenis, z, x, y) dari tile yang terakhir tersimpan, atau None
    bila bagian tengah peta sekarang sudah mempunyai isi."""
    counts, tiles, here = {}, [], False
    middle = [(3 * a + b) / 4 for a, b in ((view[0], view[2]), (view[1], view[3]), (view[2], view[0]), (view[3], view[1]))]
    for kind, store in stores.items():
        low, high = ZOOMS[kind]
        wanted = min(high, max(low, tile_zoom(zoom)))
        found = 0
        for z, x, y, when in numbered_tiles(store.folder):
            if stop():
                return {}, None
            found += 1
            tiles.append((when, kind, z, x, y))
            if zoom > low - 1 and wanted - UP <= z <= wanted + DOWN:
                span = resolution(z) * SIZE
                left, top = x * span - HALF_WORLD, HALF_WORLD - y * span
                here = here or (left < middle[2] and left + span > middle[0] and top > middle[1] and top - span < middle[3])
        if found:
            counts[kind] = found
    if here or not tiles:
        return counts, None
    newest = max(tiles)
    group = [t for t in tiles if t[1:3] == newest[1:3] and newest[0] - t[0] <= RECENT]
    x, y = (sum(t[i] for t in group) / len(group) for i in (3, 4))
    return counts, min(group, key=lambda t: math.hypot(t[3] - x, t[4] - y))[1:]


def derive(store, z, x, y):
    """Susun satu tile dari zoom lain yang ada di cache. Kembalikan data PNG, atau None bila tidak ada bahannya."""
    parts = []
    for up in range(1, UP + 1):
        path = store.find(z - up, x >> up, y >> up) if z >= up else None
        if path:
            size, mask = SIZE / 2 ** up, 2 ** up - 1
            parts.append((path, QRectF((x & mask) * size, (y & mask) * size, size, size), QRectF(0, 0, SIZE, SIZE)))
            break
    for down in range(1, DOWN + 1):
        n = 2 ** down
        children = [(store.find(z + down, x * n + i, y * n + j), None, QRectF(i * SIZE / n, j * SIZE / n, SIZE / n, SIZE / n))
                    for i in range(n) for j in range(n)]
        children = [c for c in children if c[0]]
        if children:
            parts += children
            break
    if not parts:
        return None
    out = QImage(SIZE, SIZE, QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    for path, source, target in parts:
        image = QImage()
        image.loadFromData(_read(path))
        if not image.isNull():
            painter.drawImage(target, image, source or QRectF(image.rect()))
    painter.end()
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    out.save(buffer, "PNG", 100)    # tanpa kompresi: hanya berkas sementara, dan paling cepat
    data = bytes(data)
    return data if image_type(data) else None


def _read(path):
    try:
        with open(os.fspath(path), "rb") as f:
            return f.read()
    except OSError:
        return b""
