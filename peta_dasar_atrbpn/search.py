"""Pencarian lokasi: koordinat dihitung di sini, nama tempat ditanyakan ke Nominatim (OpenStreetMap).

Aturan Nominatim: paling banyak satu permintaan per detik, tanpa saran otomatis saat mengetik, dan sumber data disebut.
"""
import json
import re
import time
from urllib.parse import urlencode

from qgis.core import (QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsCsException, QgsNetworkAccessManager,
                       QgsPointXY, QgsProject, QgsRectangle)
from qgis.gui import QgsVertexMarker
from qgis.PyQt.QtCore import Qt, QTimer, QUrl
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtNetwork import QNetworkRequest
from qgis.PyQt.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from .common import button, canvas_crs
from .i18n import tr
from .language import put

SERVER = "https://nominatim.openstreetmap.org/search"
GAP = 1.1       # detik antar-permintaan
KINDS = {"village": "Desa/kelurahan", "suburb": "Desa/kelurahan", "hamlet": "Dusun", "neighbourhood": "Lingkungan",
         "city_district": "Kecamatan", "district": "Kecamatan", "municipality": "Kecamatan", "subdistrict": "Kecamatan",
         "county": "Kabupaten", "city": "Kota", "town": "Kota", "state": "Provinsi", "road": "Jalan"}
PREFIX_RE = re.compile(r"^\s*(desa|kelurahan|kel\.?|kecamatan|kec\.?|kabupaten|kab\.?|kota)\s+", re.I)
UTM_RE = re.compile(r"^\s*(?:utm\s*)?(?:zona\s*)?(\d{1,2})\s*([nsu])\b[\s,;]+(.*)$", re.I)
PART_RE = re.compile(r"""([+-]?\d+(?:[.,]\d+)?)\s*(?:[°d]\s*(?:(\d+(?:[.,]\d+)?)\s*['′’]\s*)?(?:(\d+(?:[.,]\d+)?)\s*(?:"|″|”|''|’’)\s*)?)?\s*
                         (LS|LU|BT|BB|[NSEW])?""", re.I | re.X)
WEST_SOUTH, LATITUDE, LONGITUDE = ("S", "LS", "W", "BB"), ("N", "S", "LS", "LU"), ("E", "W", "BT", "BB")


def _number(text):
    return float(text.replace(",", "."))


def _split(text):
    """Pisahkan dua angka; koma bisa berarti pemisah atau desimal."""
    text = text.strip()
    if re.match(r"^[+-]?\d+\s*,\s*[+-]?\d+$", text) or "." in text:
        text = re.sub(r"\s*,\s*", " ", text)    # koma sebagai pemisah
    else:
        text = re.sub(r",\s+|\s*;\s*", " ", text)
    return text


def parse_coordinate(text, project_crs):
    """Kembalikan (QgsPointXY, CRS), atau None bila teksnya bukan koordinat."""
    wgs = QgsCoordinateReferenceSystem("EPSG:4326")
    utm = UTM_RE.match(text)
    body = _split(utm.group(3) if utm else text)
    parts, position = [], 0
    while position < len(body):
        match = PART_RE.match(body, position)
        if not match:
            return None
        parts.append(match.groups())
        position = match.end()
        while position < len(body) and body[position] in " \t;":
            position += 1
    if len(parts) != 2:
        return None
    values, sides = [], []
    for degree, minute, second, side in parts:
        value = _number(degree)
        if (minute and _number(minute) >= 60) or (second and _number(second) >= 60):
            return None
        size = abs(value) + _number(minute or "0") / 60 + _number(second or "0") / 3600
        side = (side or "").upper()
        values.append(-size if side in WEST_SOUTH or degree.startswith("-") else size)
        sides.append(side)
    if utm:
        zone = int(utm.group(1))
        if not 1 <= zone <= 60:
            return None
        south = utm.group(2).upper() == "S"
        return QgsPointXY(*values), QgsCoordinateReferenceSystem("EPSG:%d" % ((32700 if south else 32600) + zone))
    if max(abs(v) for v in values) > 180:   # meter dalam CRS proyek
        return None if project_crs.isGeographic() else (QgsPointXY(*values), project_crs)
    first, second = values
    if sides[0] in LONGITUDE or sides[1] in LATITUDE or (not any(sides) and abs(first) > 90):
        first, second = second, first
    return (QgsPointXY(second, first), wgs) if abs(first) <= 90 else None


class SearchBar(QWidget):
    def __init__(self, canvas):
        super().__init__()
        self.canvas = canvas
        self.marker = self.reply = None
        self.known = {}         # hasil pencarian selama QGIS terbuka
        self.last = 0.0
        self.serial = 0         # pencarian terbaru; jawaban lama diabaikan
        self.text = QLineEdit()
        self.text.setPlaceholderText(tr("Cari desa, kecamatan, kabupaten, tempat, atau koordinat"))
        self.text.setClearButtonEnabled(True)
        self.text.returnPressed.connect(self.search)
        self.text.textChanged.connect(lambda t: None if t else self.clear())
        row = QHBoxLayout()
        row.addWidget(self.text, 1)
        row.addWidget(button(tr("Cari"), self.search))
        self.results = QListWidget()
        self.results.setMaximumHeight(130)
        self.results.itemClicked.connect(self.pick)
        self.results.itemActivated.connect(self.pick)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setOpenExternalLinks(True)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.addLayout(row)
        box.addWidget(self.results)
        box.addWidget(self.note)
        self.results.hide()
        self.note.hide()

    def say(self, text):
        put(self.note, text)
        self.note.setVisible(bool(text))

    def search(self, *_):
        text = self.text.text().strip()
        if not text:
            return
        self.serial += 1
        self.stop()
        self.results.hide()
        try:
            found = parse_coordinate(text, canvas_crs(self.canvas))
        except ValueError:
            found = None
        if found:
            self.say("")
            return self.go_to_point(*found)
        self.say(tr("Mencari…"))
        self.ask(text, PREFIX_RE.sub("", text))

    def stop(self):
        reply, self.reply = self.reply, None
        if reply:
            reply.abort()
            reply.deleteLater()

    def ask(self, text, fallback):
        """Tanya Nominatim; bila kosong, coba sekali lagi tanpa awalan seperti "Kecamatan"."""
        serial = self.serial
        if text.lower() in self.known:
            return self.show_results(self.known[text.lower()], text, fallback)
        wait = self.last + GAP - time.monotonic()
        if wait > 0:
            QTimer.singleShot(int(wait * 1000) + 1, lambda: self.ask(text, fallback) if serial == self.serial else None)
            return
        self.last = time.monotonic()
        query = urlencode({"q": text, "format": "jsonv2", "countrycodes": "id", "limit": 10, "accept-language": "id"})
        # Dikirim lewat jaringan QGIS, jadi memakai identitas QGIS dan pengaturan proxy pengguna.
        reply = self.reply = QgsNetworkAccessManager.instance().get(QNetworkRequest(QUrl(SERVER + "?" + query)))
        reply.finished.connect(lambda: self.answered(reply, text, fallback))

    def answered(self, reply, text, fallback):
        if self.reply is not reply:
            return
        self.reply = None
        data = bytes(reply.readAll())
        reply.deleteLater()
        try:
            places = [(p["display_name"], KINDS.get(p.get("addresstype"), ""), [float(v) for v in p["boundingbox"]],
                       float(p["lat"]), float(p["lon"])) for p in json.loads(data.decode("utf-8"))]
        except (ValueError, KeyError, TypeError):
            return self.say(tr("Layanan pencarian tidak menjawab. Coba lagi, atau ketik koordinatnya."))
        self.known[text.lower()] = places
        self.show_results(places, text, fallback)

    def show_results(self, places, text, fallback):
        if not places:
            if fallback and fallback != text:
                return self.ask(fallback, "")
            return self.say(tr("Tidak ditemukan. Tambahkan nama kabupaten, misalnya \"Sekaran, Semarang\"."))
        self.results.clear()
        for place in places:
            item = QListWidgetItem(self.label(place))
            item.setToolTip(place[0])
            item.setData(Qt.ItemDataRole.UserRole, place)
            self.results.addItem(item)
        self.results.show()
        self.say(tr("Data tempat © <a href='https://www.openstreetmap.org/copyright'>OpenStreetMap</a>"))
        if len(places) == 1:
            self.pick(self.results.item(0))

    @staticmethod
    def label(place):
        return "%s%s" % (place[0], " (%s)" % tr(place[1]) if place[1] else "")

    def retranslate(self):
        for row in range(self.results.count()):
            item = self.results.item(row)
            item.setText(self.label(item.data(Qt.ItemDataRole.UserRole)))

    def pick(self, item):
        _, _, (south, north, west, east), latitude, longitude = item.data(Qt.ItemDataRole.UserRole)
        wgs = QgsCoordinateReferenceSystem("EPSG:4326")
        pad = 0.002 if max(north - south, east - west) < 0.002 else 0   # satu titik: jangan memperbesar berlebihan
        self.show_place(QgsPointXY(longitude, latitude), QgsRectangle(west - pad, south - pad, east + pad, north + pad), wgs)

    def go_to_point(self, point, crs):
        self.show_place(point, None, crs)

    def show_place(self, point, rect, crs):
        transform = QgsCoordinateTransform(crs, canvas_crs(self.canvas), QgsProject.instance())
        try:
            center = transform.transform(point)
            box = transform.transformBoundingBox(rect) if rect else None
        except QgsCsException:
            return self.say(tr("Lokasi itu berada di luar jangkauan CRS peta."))
        if box:
            self.canvas.setExtent(box)
        else:
            self.canvas.setCenter(center)
            if self.canvas.scale() > 5000:
                self.canvas.zoomScale(5000)
        self.canvas.refresh()
        if not self.marker:
            self.marker = QgsVertexMarker(self.canvas)
            self.marker.setColor(QColor("#e53935"))
            self.marker.setIconType(QgsVertexMarker.IconType.ICON_CROSS)
            self.marker.setIconSize(18)
            self.marker.setPenWidth(3)
        self.marker.setCenter(center)

    def clear(self):
        """Kotak pencarian dikosongkan: hapus hasil dan penanda."""
        self.serial += 1
        self.stop()
        self.results.hide()
        self.say("")
        if self.marker:
            self.canvas.scene().removeItem(self.marker)
            self.marker = None
