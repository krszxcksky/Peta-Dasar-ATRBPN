"""Sesi portal: cookie hanya di memori dan hanya dikirim ke portal.

Semua permintaan ke portal dibuat di thread utama dengan pengelola jaringan milik plugin sendiri. Plugin sengaja tidak
memasang pengait di jaringan QGIS: pengait itu dijalankan di thread penggambar peta dan kadang membuat QGIS crash.
"""
import re
import time
from urllib.parse import unquote, urlsplit
from urllib.request import getproxies, proxy_bypass

from qgis.core import QgsApplication, QgsNetworkAccessManager, QgsSettings
from qgis.PyQt.QtCore import QObject, QTimer, QUrl, pyqtSignal
from qgis.PyQt.QtNetwork import QNetworkAccessManager, QNetworkProxy, QNetworkReply, QNetworkRequest

from .cache import image_type
from .i18n import tr

BASE = "https://petadasar.atrbpn.go.id"
# Alamat, batas zoom, dan urutan seperti di skrip peta portal: TMI tampil lebih dulu, foto udara mulai zoom 12.
# URL API lama /main/wms/ dan /main/tmi/ sudah menjawab 404 (Desember 2026).
TEMPLATES = {"tmi": "/?tmi/{x}/{y}/{z}/1", "wms": "/?wms/{x}/{y}/{z}/2/"}
ZOOMS = {"tmi": (5, 19), "wms": (12, 22)}
# Header gambar seperti yang dikirim halaman peta portal di peramban (lihat catatan izin di login.py).
IMAGE_HEADERS = {
    b"Accept": b"image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
    b"Sec-Fetch-Dest": b"image",
    b"Sec-Fetch-Mode": b"no-cors",
    b"Sec-Fetch-Site": b"same-origin",
}
# Tile yang terbukti ada di portal (Semarang). Foto udara tidak tersedia di semua tempat dan zoom,
# dan portal menjawab 403 untuk sebagian tile, jadi contohnya harus tile yang pasti ada.
SAMPLES = {"tmi": {"x": 13217, "y": 8511, "z": 14}, "wms": {"x": 211470, "y": 136172, "z": 18}}
CHECK_SECONDS = 30   # jeda minimal antar-pemeriksaan sesi
ATTR = getattr(QNetworkRequest, "Attribute", QNetworkRequest)
NO_ERROR = QNetworkReply.NetworkError.NoError
CONTROL = getattr(QNetworkRequest, "LoadControl", QNetworkRequest)


def tile_url(kind, z, x, y):
    return QUrl(BASE + TEMPLATES[kind].format(x=x, y=y, z=z))


def user_proxy():
    """Proxy internet pengguna: dari pengaturan QGIS bila diisi, selain itu dari sistem, sama dengan login.py."""
    if QgsSettings().value("proxy/proxyEnabled", False, type=bool):
        return QgsNetworkAccessManager.instance().fallbackProxy()
    portal = urlsplit(BASE)
    found = urlsplit(getproxies().get(portal.scheme) or "")
    if not found.hostname or proxy_bypass(portal.hostname):
        return QNetworkProxy(QNetworkProxy.ProxyType.NoProxy)
    return QNetworkProxy(QNetworkProxy.ProxyType.HttpProxy, found.hostname, found.port or 8080,
                         unquote(found.username or ""), unquote(found.password or ""))


class PortalSession(QObject):
    expired = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.cookie = b""
        self.user_agent = b""
        self.offline = False    # True: tampilkan isi cache saja, tanpa menghubungi portal
        self.checking = None    # permintaan tile contoh yang sedang berjalan
        self.checked = 0.0
        self.active = False
        self.quiet = False      # True: pengguna sudah diberi tahu atau sedang menghubungkan
        self.refused = set()    # tile yang tidak tersedia selama sesi ini; tidak diminta berulang-ulang
        self.probes = []        # tile contoh yang sedang diminta saat menghubungkan
        self.unavailable = set()   # jenis yang tidak dijawab portal walau sesi aktif
        self.nam = QNetworkAccessManager(self)
        self.nam.setProxy(user_proxy())
        self.authorities = QgsApplication.authManager().trustedCaCertsCache()   # termasuk sertifikat tambahan di QGIS

    def close(self):
        self.stop_probes()
        self.cookie = b""
        self.active = False
        checking, self.checking = self.checking, None
        if checking:
            checking.abort()

    def use(self, cookie, user_agent):
        self.cookie = cookie.encode("latin-1", "ignore")
        self.user_agent = user_agent.encode("latin-1", "ignore")
        self.refused = set()

    def get(self, url, seconds=20):
        """Minta satu alamat portal dengan batas waktu. Jawabannya datang lewat sinyal finished."""
        request = QNetworkRequest(url)
        for name, value in IMAGE_HEADERS.items():
            request.setRawHeader(name, value)
        request.setRawHeader(b"Referer", BASE.encode() + b"/")
        if self.user_agent:
            request.setRawHeader(b"User-Agent", self.user_agent)
        if self.cookie:
            request.setRawHeader(b"Cookie", self.cookie)
        # Cookie dari jawaban tile tidak boleh menimpa sesi pengguna.
        request.setAttribute(ATTR.CookieLoadControlAttribute, CONTROL.Manual)
        request.setAttribute(ATTR.CookieSaveControlAttribute, CONTROL.Manual)
        if self.authorities and url.scheme() == "https":
            secure = request.sslConfiguration()
            secure.setCaCertificates(self.authorities)
            request.setSslConfiguration(secure)
        reply = self.nam.get(request)
        timer = QTimer(reply)
        timer.setSingleShot(True)
        timer.timeout.connect(reply.abort)
        timer.start(seconds * 1000)
        return reply

    def needed(self):
        """Peta memerlukan tile, tetapi belum pernah terhubung, misalnya proyek lama baru dibuka."""
        if not self.active and not self.quiet:
            self.quiet = True
            self.expired.emit()

    def suspect(self, kind):
        """Satu tile ditolak belum tentu sesi habis: periksa dulu dengan tile yang pasti ada."""
        if self.quiet or kind in self.unavailable or not self.active:
            return
        if self.checking or time.monotonic() - self.checked < CHECK_SECONDS:
            return
        reply = self.checking = self.get(self.sample_url(kind))
        reply.finished.connect(lambda: self.sample_answered(reply))

    def sample_answered(self, reply):
        if self.checking is not reply:
            return
        self.checking = None
        self.checked = time.monotonic()
        answered = reply.attribute(ATTR.HttpStatusCodeAttribute) is not None
        image = image_type(bytes(reply.readAll()))
        reply.deleteLater()
        if answered and not image:   # tanpa jawaban berarti gangguan jaringan
            self.lost()

    def lost(self):
        """Sesi terbukti habis: beri tahu pengguna sekali."""
        if self.active:
            self.active = False
            self.quiet = True
            self.refused = set()   # penolakan tadi mungkin hanya karena sesi habis
            self.expired.emit()

    @staticmethod
    def sample_url(kind):
        return tile_url(kind, **SAMPLES[kind])

    def connect_tiles(self, done):
        """Uji satu tile tiap jenis tanpa memblokir QGIS, lalu panggil done({jenis}, [laporan])."""
        self.quiet = True   # uji coba tidak boleh memicu peringatan sesi habis
        self.stop_probes()
        answers = {}
        for kind in TEMPLATES:
            reply = self.get(self.sample_url(kind))
            self.probes.append(reply)
            reply.finished.connect(lambda k=kind, r=reply: self.probed(k, r, answers, done))

    def stop_probes(self):
        probes, self.probes = self.probes, []
        for reply in probes:
            reply.abort()
            reply.deleteLater()

    def probed(self, kind, reply, answers, done):
        if reply not in self.probes:   # dibatalkan
            return
        self.probes.remove(reply)
        answers[kind] = self.explain(reply)
        reply.deleteLater()
        if len(answers) < len(TEMPLATES):
            return
        found = {k for k, (ok, _) in answers.items() if ok}
        self.active = bool(found)
        self.offline = self.offline and not found
        self.unavailable = set(TEMPLATES) - found
        self.quiet = not found
        self.checked = time.monotonic()
        done(found, [tr("%s → %s") % (TEMPLATES[k].format(**SAMPLES[k]), answers[k][1]) for k in TEMPLATES])

    @staticmethod
    def explain(reply):
        """Kembalikan (berhasil, keterangan) untuk satu tile contoh."""
        data = bytes(reply.readAll())
        if image_type(data):
            return True, tr("gambar")
        status = reply.attribute(ATTR.HttpStatusCodeAttribute)
        if status is None:
            return False, reply.errorString() or tr("tidak ada jawaban")
        ctype = bytes(reply.rawHeader(b"Content-Type")).decode("latin-1").split(";")[0]
        # Isi pesan penolakan membantu membedakan aturan portal dari gangguan lain.
        text = " ".join(re.sub(r"(?s)<(style|script).*?</\1>|<[^>]+>", " ", data[:4000].decode("utf-8", "replace")).split())
        return False, tr("HTTP %s, %s%s") % (status, ctype or tr("tanpa jenis isi"), ": " + text[:150] if text else "")
