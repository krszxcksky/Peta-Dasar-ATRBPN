"""Pemuat tile untuk peta.

Layer QGIS membaca berkas tile dari folder tampilan, tanpa kode plugin di thread penggambar. Bila berkasnya belum ada,
QGIS mengabarkannya ke thread utama; di sini tile itu diunduh di latar, disimpan, lalu peta digambar ulang.
"""
import os
import re
import shutil
import tempfile
import time
from collections import OrderedDict
from urllib.parse import quote

from qgis.core import QgsDataProvider, QgsNetworkAccessManager
from qgis.PyQt.QtCore import QObject, QTimer, QUrl

from . import portal
from .cache import FOLDERS, SUBDIR, TileStore, image_type
from .common import LAYERS, portal_layers, unplug, update_old_layers
from .offline import derive

PARALLEL = 6        # sama dengan peramban
QUEUE = 500         # permintaan terlama dibuang, misalnya setelah peta digeser jauh
RETRY = 30          # detik sebelum tile yang gagal karena gangguan boleh dicoba lagi
REPAINT = 350       # milidetik; tile yang datang beruntun cukup sekali gambar ulang
KINDS = {name: kind for kind, name in FOLDERS.items()}
FILE_RE = re.compile(r"/%s[^/]*/(%s)/(\d+)/(\d+)/(\d+)\.png$" % (SUBDIR, "|".join(KINDS)))
OLD_RE = re.compile(r"^/\?(wms|tmi)/(\d+)/(\d+)/(\d+)/")    # alamat layer dari versi 0.5.0 dan sebelumnya
ODD_RE = re.compile(r"[#?{}%]")    # di alamat layer, tanda ini dibaca berbeda oleh tiap versi QGIS


class TileLoader(QObject):
    def __init__(self, session, cache):
        super().__init__()
        self.session, self.cache = session, cache
        self.folder = None
        self.version = 0        # bagian dari alamat layer, lihat restart()
        self.renew()
        self.queue = OrderedDict()      # tile yang paling baru diperlukan ada di ujung
        self.running = {}
        self.failed = {}
        self.changed = set()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(REPAINT)
        self.timer.timeout.connect(self.repaint)
        self.network = QgsNetworkAccessManager.instance()
        # QGIS meneruskan sinyal ini dari semua thread ke thread utama.
        self.network.finished.connect(self.looked_up)

    def close(self):
        unplug(self.network.finished, self.looked_up)
        self.timer.stop()
        self.stop()
        shutil.rmtree(self.folder, ignore_errors=True)   # folder sementara buatan sendiri

    def renew(self):
        """Folder sementara baru yang kosong, untuk tile yang tidak disimpan ke cache."""
        if self.folder:
            shutil.rmtree(self.folder, ignore_errors=True)
        self.folder = tempfile.mkdtemp(prefix=SUBDIR + "_")
        self.temporary = {kind: TileStore(os.path.join(self.folder, name)) for kind, name in FOLDERS.items()}

    def stop(self):
        self.queue.clear()
        running, self.running = self.running, {}
        for reply in running.values():
            reply.abort()
            reply.deleteLater()

    # --- layer ---------------------------------------------------------------------------------
    def store(self, kind):
        """Folder yang dibaca layer: cache bila tile disimpan dan dipakai ulang, selain itu folder sementara."""
        cached = self.cache.stores[kind]
        # Tanpa portal, folder tampilan juga berisi tile susunan dari zoom lain; itu tidak boleh masuk ke cache.
        direct = self.cache.save and self.cache.load and not self.session.offline and not ODD_RE.search(cached.folder)
        return cached if direct else self.temporary[kind]

    def uri(self, kind):
        path = self.store(kind).folder.replace(os.sep, "/")
        start = "file:" if path.startswith("//") else "file://" if path.startswith("/") else "file:///"   # jaringan, Linux, D:
        # Dikodekan sekali saja: QGIS 3.36 memakai alamat ini apa adanya, QGIS yang lebih baru mengurainya dahulu.
        address = start + quote(path, safe=":/") + "/{z}/{x}/{y}.png" + ("?%d" % self.version if self.version else "")
        return "type=xyz&zmin=%d&zmax=%d&url=%s" % (portal.ZOOMS[kind] + (address,))

    def restart(self):
        """Pengaturan atau isi cache berubah: tile yang terlihat dibaca atau diunduh lagi.

        QGIS mengingat gambar menurut alamatnya, jadi alamatnya harus ikut berubah."""
        self.version = max(self.version + 1, int(time.time()))   # juga berbeda setelah plugin dipasang ulang
        self.renew()
        self.retarget()

    def retarget(self, *_):
        """Arahkan semua layer portal, termasuk dari proyek lama, ke folder yang berlaku sekarang."""
        update_old_layers()
        for kind, name in LAYERS.items():
            for layer in portal_layers(kind):
                if layer.source() != self.uri(kind):
                    layer.setDataSource(self.uri(kind), name, "wms", QgsDataProvider.ProviderOptions(), False)
                layer.triggerRepaint()

    def repaint(self):
        changed, self.changed = self.changed, set()
        for kind in changed:
            for layer in portal_layers(kind):
                layer.triggerRepaint()

    # --- tile ----------------------------------------------------------------------------------
    def looked_up(self, content):
        """Satu permintaan jaringan QGIS selesai. Yang penting di sini hanya berkas tile yang belum ada."""
        url = content.request().url()
        if url.isLocalFile():
            match = FILE_RE.search(url.path())
            if match and content.error() != portal.NO_ERROR:
                z, x, y = (int(v) for v in match.groups()[1:])
                self.want((KINDS[match.group(1)], z, x, y))
        elif url.host() == QUrl(portal.BASE).host() and OLD_RE.match(url.path() + "?" + url.query()):
            self.session.needed()   # layer lama diarahkan ulang setelah pengguna terhubung

    def want(self, tile):
        if tile in self.running:
            return
        if tile in self.queue:
            self.queue.move_to_end(tile)
            return
        kind = tile[0]
        if self.cache.load:
            data = self.cache.stores[kind].read(*tile[1:])   # termasuk berkas .jpg dan .webp dari versi 0.5.0
            if not data and self.session.offline:
                data = derive(self.cache.stores[kind], *tile[1:])
            if data:
                return self.keep(tile, data, False)
        if self.session.offline or tile in self.session.refused:
            return
        if not self.session.active:
            return self.session.needed()
        if time.monotonic() - self.failed.get(tile, -RETRY) < RETRY:
            return
        self.queue[tile] = True
        while len(self.queue) > QUEUE:
            self.queue.popitem(last=False)
        self.pump()

    def pump(self):
        while self.queue and len(self.running) < PARALLEL:
            tile, _ = self.queue.popitem()
            reply = self.session.get(portal.tile_url(*tile), 45)
            self.running[tile] = reply
            reply.finished.connect(lambda t=tile, r=reply: self.answered(t, r))

    def answered(self, tile, reply):
        if self.running.get(tile) is not reply:
            return
        del self.running[tile]
        status = reply.attribute(portal.ATTR.HttpStatusCodeAttribute)
        complete = reply.error() == portal.NO_ERROR
        data = bytes(reply.readAll())
        reply.deleteLater()
        if status == 200 and complete and image_type(data):
            self.keep(tile, data, True)
        elif status in (200, 401, 403, 404):    # 200 tanpa gambar adalah halaman CAPTCHA
            self.session.refused.add(tile)
            self.session.suspect(tile[0])
        else:
            self.failed[tile] = time.monotonic()
        if self.session.active:
            self.pump()
        else:
            self.queue.clear()

    def keep(self, tile, data, fresh):
        """Simpan ke folder tampilan, dan ke cache bila diminta."""
        kind, place = tile[0], tile[1:]
        stores = [self.store(kind)]
        cached = self.cache.stores[kind]
        if fresh and self.cache.save and cached is not stores[0]:
            stores.append(cached)
        try:
            for store in stores:
                store.save(*place, data)
        except OSError as exc:
            self.cache.error = exc.strerror or str(exc)
            self.failed[tile] = time.monotonic()
            return
        if fresh and cached in stores:
            self.cache.saved(len(data))
        self.changed.add(kind)
        if not self.timer.isActive():
            self.timer.start()
