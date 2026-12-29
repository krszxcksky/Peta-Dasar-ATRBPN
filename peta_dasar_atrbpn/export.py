"""Unduh satu area, lalu simpan sebagai GeoTIFF, GeoTIFF per poligon, MBTiles, GeoPackage, atau isi cache.

Unduhan berjalan lewat jaringan QGIS tanpa memblokir jendela, paling banyak PARALLEL tile sekaligus.
Tile yang ditolak portal baru dianggap "tidak tersedia" setelah tile contoh membuktikan sesi masih hidup.
"""
import hashlib
import json
import math
import os
import re
import time
from collections import deque
from itertools import islice

from osgeo import gdal, ogr, osr
from qgis.core import (QgsApplication, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsCsException,
                       QgsFeatureRequest, QgsGeometry, QgsProject, QgsRectangle, QgsTask, Qgis)
from qgis.PyQt.QtCore import QObject, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QImage

from . import package, portal
from .cache import TRIM_TO, TileStore, image_type
from .i18n import joined, tr

KIND = "wms"
SIZE = 256
HALF_WORLD = 20037508.342789244
PARALLEL = 4            # sama dengan jumlah kecil yang dipakai peramban, supaya tidak membebani portal
LIMITS = {"langsung": 2000, "cache": 20000}
SCAN_LIMIT = 200000     # tile dalam kotak area yang masih masuk akal untuk diperiksa terhadap poligon
SUSPECTS = 32           # periksa sesi setelah sekian penolakan
EMPTY_START = 200       # berhenti bertanya bila sekian tile pertama tidak tersedia semua
NETWORK_TRIES = 8       # gangguan berturut-turut sebelum jeda
TILE_TRIES = 4          # galat server untuk satu tile sebelum dilewati
PARTS_LIMIT = 1000      # poligon dalam satu ekspor
EXTENSIONS = {"tif": (".tif", ".tiff"), "mbtiles": (".mbtiles",), "gpkg": (".gpkg",)}
FORBIDDEN_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')      # tidak boleh ada di nama berkas Windows
RESERVED_RE = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)$", re.IGNORECASE)
JOB_RE = re.compile(r"^[0-9a-f]{16}$")

RESAMPLING = {"Nearest neighbour": "near", "Bilinear": "bilinear", "Cubic": "cubic", "Lanczos": "lanczos"}
COMPRESSION = {
    "DEFLATE (tanpa kehilangan mutu)": ["COMPRESS=DEFLATE", "PREDICTOR=2"],
    "LZW (tanpa kehilangan mutu)": ["COMPRESS=LZW", "PREDICTOR=2"],
    "JPEG (paling kecil)": ["COMPRESS=JPEG", "PHOTOMETRIC=YCBCR"],
    "Tanpa kompresi": [],
}


class ExportError(Exception):
    pass


def resolution(zoom):
    """Ukuran piksel dalam meter EPSG:3857."""
    return 2 * HALF_WORLD / SIZE / 2 ** zoom


def mercator():
    return QgsCoordinateReferenceSystem("EPSG:3857")


def _transform(source, target, context=None):
    return QgsCoordinateTransform(source, target, context or QgsProject.instance().transformContext())


def tile_range(rect, zoom):
    """Kembalikan (x0, y0, x1, y1), kedua ujungnya termasuk."""
    span = resolution(zoom) * SIZE
    last = 2 ** zoom - 1
    clamp = lambda v: max(0, min(last, v))
    x0 = clamp(math.floor((rect.xMinimum() + HALF_WORLD) / span + 1e-9))
    y0 = clamp(math.floor((HALF_WORLD - rect.yMaximum()) / span + 1e-9))
    return (x0, y0, max(x0, clamp(math.ceil((rect.xMaximum() + HALF_WORLD) / span - 1e-9) - 1)),
            max(y0, clamp(math.ceil((HALF_WORLD - rect.yMinimum()) / span - 1e-9) - 1)))


def tile_rect(zoom, x, y):
    span = resolution(zoom) * SIZE
    left, top = x * span - HALF_WORLD, HALF_WORLD - y * span
    return QgsRectangle(left, top - span, left + span, top)


def clip_shape(source, ids, crs, extent, extent_crs, context, stop=lambda: False):
    """Gabungkan poligon yang menyentuh area. Dijalankan di thread latar; source adalah QgsVectorLayerFeatureSource."""
    try:
        area = _transform(extent_crs, crs, context).transformBoundingBox(extent)
    except QgsCsException:
        raise ExportError(tr("Area tidak bisa diubah ke CRS layer poligon."))
    request = QgsFeatureRequest().setNoAttributes()
    if ids is not None:
        request.setFilterFids(ids)
    request.setFilterRect(area)
    features, shapes = source.getFeatures(request), []
    while not stop():
        part = [f.geometry().makeValid() for f in islice(features, 200) if f.hasGeometry()]
        if not part:
            break
        shapes += part
    if not shapes:
        raise ExportError(tr("Tidak ada poligon %sdi dalam area ekspor.") % (tr("terpilih ") if ids is not None else ""))
    merged = QgsGeometry.unaryUnion(shapes)
    merged.convertGeometryCollectionToSubclass(Qgis.GeometryType.Polygon)
    if merged.isEmpty():
        raise ExportError(tr("Poligon tidak bisa digabung. Periksa geometrinya."))
    return merged


def touching(clip, zoom, x0, y0, x1, y1):
    """Tile yang memuat bagian poligon. Poligon dipotong bersama bloknya, jadi makin dalam makin sedikit titiknya."""
    tiles, blocks = [], [((x0, y0, x1, y1), clip)]
    while blocks:
        (a, b, c, d), shape = blocks.pop()
        rect = tile_rect(zoom, a, b)
        rect.combineExtentWith(tile_rect(zoom, c, d))
        shape = shape.clipped(rect)
        if shape.isEmpty():
            continue
        if (a, b) == (c, d) or shape.area() >= rect.area() * (1 - 1e-9):
            tiles += [(x, y) for y in range(b, d + 1) for x in range(a, c + 1)]
        elif c - a >= d - b:
            middle = (a + c) // 2
            blocks += [((a, b, middle, d), shape), ((middle + 1, b, c, d), shape)]
        else:
            middle = (b + d) // 2
            blocks += [((a, b, c, middle), shape), ((a, middle + 1, c, d), shape)]
    return sorted(tiles, key=lambda t: (t[1], t[0]))


def plan(extent, extent_crs, zoom, target_crs, polygon=None, polygon_crs=None, context=None):
    """Hitung area dan tile. Kembalikan dict yang bisa disimpan sebagai JSON; "tiles" berisi [(x, y)]."""
    if extent.isEmpty() or not extent.isFinite():
        raise ExportError(tr("Tentukan area ekspor dahulu."))
    if not extent_crs.isValid() or not target_crs.isValid():
        raise ExportError(tr("CRS area atau CRS output belum valid."))
    try:
        area = _transform(extent_crs, mercator(), context).transformBoundingBox(extent)
        bounds = _transform(extent_crs, target_crs, context).transformBoundingBox(extent)
        clip = None
        if polygon is not None:
            clip, shape = QgsGeometry(polygon), QgsGeometry(polygon)
            clip.transform(_transform(polygon_crs, mercator(), context))
            shape.transform(_transform(polygon_crs, target_crs, context))
            clip = clip.makeValid()
            area = area.intersect(clip.boundingBox())
            bounds = bounds.intersect(shape.boundingBox())
    except QgsCsException:
        raise ExportError(tr("Area tidak bisa diubah ke CRS output. Periksa area dan CRS-nya."))
    if area.isEmpty() or bounds.isEmpty() or not (area.isFinite() and bounds.isFinite()):
        raise ExportError(tr("Poligon berada di luar area ekspor.") if polygon is not None else tr("Area ekspor kosong."))
    x0, y0, x1, y1 = tile_range(area, zoom)
    if (x1 - x0 + 1) * (y1 - y0 + 1) > SCAN_LIMIT:
        raise ExportError(tr("Area terlalu besar untuk zoom %d. Kecilkan area atau zoom.") % zoom)
    if clip is None:
        tiles = [(x, y) for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)]
    else:
        tiles = touching(clip, zoom, x0, y0, x1, y1)
        if not tiles:
            raise ExportError(tr("Poligon berada di luar area ekspor."))
    if target_crs == mercator():
        # Rapatkan ke kisi piksel portal supaya gambar tidak diolah ulang.
        res = resolution(zoom)
        # Toleransi 0,01 piksel: kotak isian extent membulatkan koordinat.
        down = lambda v: math.floor(v / res + 0.01) * res
        up = lambda v: math.ceil(v / res - 0.01) * res
        bounds = QgsRectangle(down(area.xMinimum()), down(area.yMinimum()), up(area.xMaximum()), up(area.yMaximum()))
    return {"zoom": zoom, "range": [x0, y0, x1, y1], "tiles": tiles,
            "bounds": [bounds.xMinimum(), bounds.yMinimum(), bounds.xMaximum(), bounds.yMaximum()],
            "clip": clip.asWkt(3) if clip is not None else None,
            "crs": target_crs.toWkt(QgsCoordinateReferenceSystem.WktVariant.WKT_PREFERRED),
            "native": target_crs == mercator()}


def plan_zooms(extent, extent_crs, zooms, polygon=None, polygon_crs=None, context=None):
    """Seperti plan(), tetapi untuk beberapa zoom dan jenis. zooms = {jenis: (terkecil, terbesar)}; tiles = [(jenis, z, x, y)]."""
    top = max(z[1] for z in zooms.values())
    base = plan(extent, extent_crs, top, mercator(), polygon, polygon_crs, context)
    area = tile_rect(top, *base["range"][:2])
    area.combineExtentWith(tile_rect(top, *base["range"][2:]))
    shape = QgsGeometry.fromWkt(base["clip"]) if base["clip"] else None
    # Tepi ditarik sedikit ke dalam supaya batas kotak yang persis di garis tile tidak menambah satu tile.
    area = area.buffered(-resolution(top))
    tiles = []
    for kind, (low, high) in zooms.items():
        for zoom in range(low, high + 1):
            if zoom == top:
                tiles += [(kind, zoom, x, y) for x, y in base["tiles"]]
                continue
            x0, y0, x1, y1 = tile_range(area, zoom)
            places = touching(shape, zoom, x0, y0, x1, y1) if shape else [
                (x, y) for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)]
            tiles += [(kind, zoom, x, y) for x, y in places]
            if len(tiles) > SCAN_LIMIT:
                raise ExportError(tr("Area terlalu besar untuk zoom %d. Kecilkan area atau zoom.") % zoom)
    return dict(base, tiles=tiles, zooms=[min(z[0] for z in zooms.values()), top])


def file_name(text, used, number):
    """Nama berkas yang aman di Windows dan belum dipakai. used berisi nama dalam huruf kecil."""
    base = FORBIDDEN_RE.sub("_", str(text) if text is not None else "").strip(" .")[:100].strip(" .")
    if not base or base == "NULL":
        base = "poligon_%d" % number
    if RESERVED_RE.match(base.partition(".")[0]):
        base = "_" + base
    name, copy = base, 2
    while name.lower() in used:
        name, copy = "%s_%d" % (base, copy), copy + 1
    used.add(name.lower())
    return name


def plan_parts(source, ids, crs, field, zoom, target_crs, context, stop=lambda: False):
    """Satu ekspor per poligon. Tile di perbatasan dua poligon cukup diunduh sekali."""
    request = QgsFeatureRequest()
    if ids is not None:
        request.setFilterFids(ids)
    parts, used, tiles = [], set(), set()
    for number, feature in enumerate(source.getFeatures(request), 1):
        if stop():
            break
        if not feature.hasGeometry() or feature.geometry().isEmpty():
            continue
        if len(parts) >= PARTS_LIMIT:
            raise ExportError(tr("Lebih dari %d poligon. Pilih sebagian fitur, lalu centang \"Hanya fitur yang sedang dipilih\".")
                              % PARTS_LIMIT)
        shape = feature.geometry().makeValid()
        name = file_name(feature[field] if field else None, used, number)
        try:
            part = plan(shape.boundingBox(), crs, zoom, target_crs, shape, crs, context)
        except ExportError as exc:
            raise ExportError(tr("Poligon %s: %s") % (name, exc))
        tiles.update(part["tiles"])
        if len(tiles) > LIMITS["cache"]:
            raise ExportError(tr("Lebih dari %d tile. Pilih lebih sedikit poligon atau turunkan zoom.") % LIMITS["cache"])
        parts.append({key: part[key] for key in ("range", "tiles", "bounds", "clip")})
        parts[-1]["name"] = name
    if not parts:
        raise ExportError(tr("Tidak ada poligon di layer ini."))
    return {"format": "parts", "zoom": zoom, "parts": parts, "tiles": sorted(tiles, key=lambda t: (t[1], t[0])),
            "range": parts[0]["range"], "bounds": parts[0]["bounds"], "clip": None,
            "crs": target_crs.toWkt(QgsCoordinateReferenceSystem.WktVariant.WKT_PREFERRED), "native": target_crs == mercator()}


def full_tiles(params):
    """Tile sebagai (jenis, z, x, y). Ekspor GeoTIFF, juga dari versi lama, hanya menyimpan (x, y)."""
    return [tuple(t) if len(t) == 4 else (KIND, params["zoom"], t[0], t[1]) for t in params["tiles"]]


def part_path(params, part):
    return os.path.join(params["output"], part["name"] + ".tif")


def decode(data):
    """Kembalikan piksel RGBA satu tile, atau None bila gambarnya rusak."""
    image = QImage()
    if not image.loadFromData(data):
        return None
    if (image.width(), image.height()) != (SIZE, SIZE):
        image = image.scaled(SIZE, SIZE, Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    image = image.convertToFormat(QImage.Format.Format_RGBA8888)
    return image.constBits().asstring(image.sizeInBytes())


class Mosaic:
    """GeoTIFF kerja di EPSG:3857; satu tile portal menjadi satu blok, jadi bisa ditulis bertahap."""

    def __init__(self, path, params):
        self.path = path
        self.x0, self.y0, x1, y1 = params["range"]
        rect, res = tile_rect(params["zoom"], self.x0, self.y0), resolution(params["zoom"])
        try:
            self.ds = gdal.GetDriverByName("GTiff").Create(
                path, (x1 - self.x0 + 1) * SIZE, (y1 - self.y0 + 1) * SIZE, 4, gdal.GDT_Byte,
                ["TILED=YES", "BLOCKXSIZE=%d" % SIZE, "BLOCKYSIZE=%d" % SIZE, "INTERLEAVE=PIXEL", "COMPRESS=LZW",
                 "PHOTOMETRIC=RGB", "ALPHA=YES", "SPARSE_OK=TRUE", "BIGTIFF=IF_SAFER"])
        except RuntimeError as exc:
            raise ExportError(tr("Berkas kerja tidak bisa dibuat: %s") % exc)
        if self.ds is None:
            raise ExportError(tr("Berkas kerja tidak bisa dibuat: %s") % gdal.GetLastErrorMsg())
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(3857)
        self.ds.SetProjection(srs.ExportToWkt())
        self.ds.SetGeoTransform((rect.xMinimum(), res, 0, rect.yMaximum(), 0, -res))

    def write(self, x, y, pixels):
        try:
            code = self.ds.WriteRaster((x - self.x0) * SIZE, (y - self.y0) * SIZE, SIZE, SIZE, pixels,
                                       buf_pixel_space=4, buf_line_space=SIZE * 4, buf_band_space=1)
        except RuntimeError as exc:
            raise ExportError(tr("Gagal menulis berkas kerja: %s") % exc)
        if code != 0:
            raise ExportError(tr("Gagal menulis berkas kerja: %s") % gdal.GetLastErrorMsg())

    def close(self):
        """Tutup berkas; galat di sini biasanya berarti disk penuh."""
        gdal.ErrorReset()
        try:
            if self.ds is not None:
                self.ds.FlushCache()
            self.ds = None
        except RuntimeError as exc:
            self.ds = None
            raise ExportError(tr("Gagal menulis berkas kerja: %s") % exc)
        if gdal.GetLastErrorType() >= gdal.CE_Failure:
            raise ExportError(tr("Gagal menulis berkas kerja: %s") % gdal.GetLastErrorMsg())


def remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def finish_tiff(mosaic, params, progress):
    """Potong, ubah CRS, kompres, lalu tulis berkas akhir. progress(0..1) mengembalikan False untuk batal."""
    output, part = params["output"], params["output"] + ".part.tif"
    cutline = "/vsimem/petadasar_clip_%s.geojson" % id(params)
    callback = lambda done, *_: 1 if progress(done) else 0
    jpeg = "COMPRESS=JPEG" in COMPRESSION[params["compression"]]
    warped = result = None
    gdal.SetThreadLocalConfigOption("GDAL_TIFF_INTERNAL_MASK", "YES")
    try:
        options = {"format": "VRT", "dstSRS": params["crs"], "outputBounds": params["bounds"],
                   "resampleAlg": RESAMPLING[params["resampling"]]}
        res = params.get("resolution") or (resolution(params["zoom"]) if params["native"] else 0)
        if res:
            options.update(xRes=res, yRes=res)
        if params["clip"]:
            srs = osr.SpatialReference()
            srs.ImportFromEPSG(3857)
            source = ogr.GetDriverByName("GeoJSON").CreateDataSource(cutline)
            layer = source.CreateLayer("clip", srs, ogr.wkbUnknown, ["COORDINATE_PRECISION=3"])
            feature = ogr.Feature(layer.GetLayerDefn())
            feature.SetGeometry(ogr.CreateGeometryFromWkt(params["clip"]))
            layer.CreateFeature(feature)
            feature = layer = source = None
            options["cutlineDSName"] = cutline
        warped = gdal.Warp("", mosaic, **options)
        if warped is None:
            raise ExportError(tr("Penggabungan gagal: %s") % gdal.GetLastErrorMsg())
        creation = ["TILED=YES", "BIGTIFF=IF_SAFER"] + COMPRESSION[params["compression"]]
        extra = {}
        if jpeg:   # JPEG tidak mengenal transparansi, jadi area kosong disimpan sebagai mask
            creation.append("JPEG_QUALITY=%d" % params["quality"])
            extra = {"bandList": [1, 2, 3], "maskBand": 4}
        share = 0.8 if params["overviews"] else 1.0
        result = gdal.Translate(part, warped, format="GTiff", creationOptions=creation,
                                callback=lambda d, *_: callback(d * share), **extra)
        if result is None:
            raise ExportError(tr("Penulisan GeoTIFF gagal: %s") % gdal.GetLastErrorMsg())
        levels = []
        while max(result.RasterXSize, result.RasterYSize) / 2 ** len(levels) > SIZE:
            levels.append(2 ** (len(levels) + 1))
        if params["overviews"] and levels:
            if result.BuildOverviews("AVERAGE", levels, lambda d, *_: callback(share + d * (1 - share))) != 0:
                raise ExportError(tr("Pembuatan overview gagal: %s") % gdal.GetLastErrorMsg())
        gdal.ErrorReset()
        result.FlushCache()
        result = None
        if gdal.GetLastErrorType() >= gdal.CE_Failure:
            raise ExportError(tr("Penulisan GeoTIFF gagal: %s") % gdal.GetLastErrorMsg())
        if not progress(1.0):
            raise ExportError(tr("Dibatalkan."))
        try:
            os.replace(part, output)
        except OSError as exc:
            raise ExportError(tr("Berkas %s tidak bisa ditulis (%s). Mungkin sedang dibuka program lain.")
                              % (output, exc.strerror or exc))
    except RuntimeError as exc:   # GDAL dengan exception aktif
        raise ExportError("GDAL: %s" % exc)
    finally:
        warped = result = None
        gdal.SetThreadLocalConfigOption("GDAL_TIFF_INTERNAL_MASK", None)
        if params["clip"]:
            gdal.Unlink(cutline)
        remove(part)


class Job:
    """Folder cache sementara untuk satu ekspor, supaya unduhan bisa dilanjutkan."""

    def __init__(self, folder):
        self.folder = folder
        self.store = TileStore(os.path.join(folder, "tiles"))
        self.mosaic = os.path.join(folder, "mosaik.tif")
        self.params = None

    @staticmethod
    def base(cache):
        return os.path.join(cache.root, "ekspor")

    @classmethod
    def create(cls, cache, params):
        # Area, poligon, dan zoom yang sama memakai folder yang sama, jadi tile yang sudah ada tidak diunduh lagi.
        key = [params["zoom"], params["range"], params["clip"], len(params["tiles"])]
        if params.get("format", "tif") != "tif":
            key += [params["format"], params.get("zooms"), [[p["name"], p["clip"]] for p in params.get("parts", [])]]
        key = json.dumps(key)
        job = cls(os.path.join(cls.base(cache), hashlib.sha256(key.encode()).hexdigest()[:16]))
        job.params = params
        os.makedirs(job.folder, exist_ok=True)
        path = os.path.join(job.folder, "job.json")
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(params, f)
        os.replace(path + ".tmp", path)
        return job

    @classmethod
    def unfinished(cls, cache):
        jobs = []
        try:
            names = sorted(os.listdir(cls.base(cache)))
        except OSError:
            return jobs
        for name in names:
            if not JOB_RE.match(name):
                continue
            job = cls(os.path.join(cls.base(cache), name))
            try:
                with open(os.path.join(job.folder, "job.json"), encoding="utf-8") as f:
                    job.params = json.load(f)
                job.params["tiles"] = [tuple(t) for t in job.params["tiles"]]
                job.params["output"], job.params["zoom"]
            except (OSError, ValueError, KeyError, TypeError):
                continue
            jobs.append(job)
        return jobs

    def saved(self):
        return sum(row[1] for row in self.store.stats().values())

    def delete(self):
        self.store.clear()
        for name in ("mosaik.tif", "job.json", "job.json.tmp"):
            remove(os.path.join(self.folder, name))
        for folder in (self.folder, os.path.dirname(self.folder)):
            try:
                os.rmdir(folder)
            except OSError:
                pass


class MergeTask(QgsTask):
    def __init__(self, params, mosaic, job, done, opened=None):
        super().__init__(tr("Menulis hasil ekspor foto udara"), QgsTask.Flag.CanCancel)
        self.params, self.mosaic, self.job, self.done = params, mosaic, job, done
        self.opened = opened
        self.error = ""
        self.damaged = 0
        self.outputs = []       # berkas yang jadi
        self.empty = 0          # poligon tanpa satu tile pun
        self.ended = False   # run() sudah selesai

    def run(self):
        try:
            form = self.params.get("format", "tif")
            if form == "parts":
                self.write_parts()
                return not self.isCanceled()
            if form in package.FORMATS:
                self.write_package(form)
                return not self.isCanceled()
            first = 0.0
            if self.opened:
                self.opened.close()
            if self.job:
                first = 0.4
                self.assemble(self.params, lambda d: self.report(first * d))
            finish_tiff(self.mosaic, self.params, lambda d: self.report(first + d * (1 - first)))
            self.outputs = [self.params["output"]]
            return True
        except ExportError as exc:
            self.error = str(exc)
        except Exception as exc:   # galat di thread ini tidak terlihat pengguna bila tidak ditangkap
            self.error = tr("%s: %s") % (type(exc).__name__, exc)
        finally:
            remove(self.mosaic)
            self.ended = True
        return False

    def report(self, fraction):
        self.setProgress(fraction * 100)
        return not self.isCanceled()

    def write_package(self, form):
        zooms = {}
        for _, z, x, y in full_tiles(self.params):
            zooms.setdefault(z, []).append((z, x, y))
        tiles = [t for z in sorted(zooms) for t in sorted(self.job.store.having(zooms[z]))]
        path = self.params["output"]
        try:
            count = package.write(path, form, os.path.splitext(os.path.basename(path))[0], tiles, self.job.store.read, self.report)
        except package.sqlite3.Error as exc:
            raise ExportError(tr("Berkas tidak bisa ditulis: %s") % exc)
        except OSError as exc:
            raise ExportError(tr("Berkas %s tidak bisa ditulis (%s). Mungkin sedang dibuka program lain.") % (path, exc.strerror or exc))
        if count is None:
            raise ExportError(tr("Dibatalkan."))
        if not count:
            raise ExportError(tr("Tidak ada tile yang bisa dibaca."))
        self.outputs = [path]

    def write_parts(self):
        parts, failed = self.params["parts"], []
        try:
            os.makedirs(self.params["output"], exist_ok=True)
        except OSError as exc:
            raise ExportError(tr("Folder output tidak bisa dibuat: %s") % (exc.strerror or exc))
        for number, part in enumerate(parts):
            single = dict(self.params, **part)
            single["output"] = part_path(self.params, part)
            step = lambda d, n=number: self.report((n + d) / len(parts))
            if not step(0):
                raise ExportError(tr("Dibatalkan."))
            try:
                if self.assemble(single, lambda d: step(0.4 * d)):
                    finish_tiff(self.mosaic, single, lambda d: step(0.4 + 0.6 * d))
                    self.outputs.append(single["output"])
                else:
                    self.empty += 1
            except ExportError as exc:
                if self.isCanceled():
                    raise
                failed.append(tr("%s: %s") % (part["name"], exc))
            finally:
                remove(self.mosaic)
        if failed:
            raise ExportError(tr("%d dari %d poligon gagal ditulis. %s") % (len(failed), len(parts), failed[0]))

    def assemble(self, params, progress):
        """Susun berkas kerja dari tile yang tersimpan. Kembalikan jumlah tile yang terpakai."""
        mosaic = Mosaic(self.mosaic, params)
        tiles, written = params["tiles"], 0
        try:
            for number, (x, y) in enumerate(tiles):
                data = self.job.store.read(params["zoom"], x, y)
                if data:
                    pixels = decode(data)
                    if pixels:
                        mosaic.write(x, y, pixels)
                        written += 1
                    else:
                        self.damaged += 1
                if number % 20 == 0 and not progress(number / len(tiles)):
                    raise ExportError(tr("Dibatalkan."))
        finally:
            mosaic.close()
        return written

    def finished(self, ok):
        self.done(self, ok)


class Exporter(QObject):
    """Satu ekspor pada satu waktu. state: diam, unduh, jeda, gabung."""
    changed = pyqtSignal()
    ended = pyqtSignal(bool, object, str)   # berhasil, pesan, berkas

    def __init__(self, session, cache, limiter):
        super().__init__()
        self.session, self.cache, self.limiter = session, cache, limiter
        self.state = "diam"
        self.reset()

    def reset(self):
        self.stores = {}        # tujuan tile yang disimpan sebagai berkas
        self.places = {}        # tile yang diminta, per jenis
        self.outputs = []       # berkas yang jadi
        self.bytes = 0          # yang tersimpan ke cache utama selama unduhan ini
        self.params = self.job = self.mosaic = self.task = self.sample = None
        self.queue, self.running, self.suspects = deque(), {}, []
        self.tries = {}
        self.total = self.done = self.reused = self.missing = self.troubles = 0
        self.broken = []        # tile yang gagal karena galat server
        self.asked_empty = self.retried = self.holding = self.need_login = False
        self.reason = ""
        self.active_seconds, self.since, self.fetched = 0.0, 0.0, 0
        self.run_id = getattr(self, "run_id", 0) + 1   # pewaktu dari ekspor lama diabaikan

    # --- kendali -------------------------------------------------------------------------------
    def start(self, params):
        if self.state != "diam":
            raise ExportError(tr("Masih ada ekspor yang berjalan."))
        form = params.get("format", "tif")
        if len(params["tiles"]) > LIMITS[params["mode"]]:
            raise ExportError(tr("Terlalu banyak tile: %d. Batas cara ini %d.") % (len(params["tiles"]), LIMITS[params["mode"]]))
        self.check_output(params)
        self.reset()
        tiles = full_tiles(params)
        places = {}
        for kind, *place in tiles:
            places.setdefault(kind, []).append(tuple(place))
        try:
            if params["mode"] == "cache":
                problem = self.cache.problem()
                if problem:
                    raise ExportError(problem)
                if form == "cache":
                    self.stores = dict(self.cache.stores)
                    self.limiter.busy = True
                else:
                    self.job = Job.create(self.cache, params)
                    self.stores = {KIND: self.job.store}
                found = {kind: self.stores[kind].having(places[kind]) for kind in places}
                wanted = [t for t in tiles if t[1:] not in found[t[0]]]
            else:
                self.mosaic = Mosaic(params["output"] + ".sementara.tif", params)
                wanted = tiles
        except OSError as exc:
            self.reset()
            self.limiter.busy = False
            raise ExportError(tr("Folder cache tidak bisa ditulisi: %s") % (exc.strerror or exc))
        self.params = params
        self.queue.extend(wanted)
        self.places = places
        self.total = len(tiles)
        self.done = self.reused = self.total - len(wanted)
        self.run()

    @staticmethod
    def check_output(params):
        path, form = params["output"], params.get("format", "tif")
        if form == "cache":
            return
        if form in EXTENSIONS and os.path.splitext(path)[1].lower() not in EXTENSIONS[form]:
            raise ExportError(tr("Nama berkas output harus berakhiran %s.") % EXTENSIONS[form][0])
        if not os.path.isdir(os.path.dirname(path)):
            raise ExportError(tr("Folder output tidak ditemukan: %s") % os.path.dirname(path))
        same = lambda p: os.path.normcase(os.path.abspath(p.split("|")[0]))
        paths = {same(p) for p in ([part_path(params, part) for part in params["parts"]] if form == "parts" else [path])}
        for layer in QgsProject.instance().mapLayers().values():
            if layer.providerType() == "gdal" and same(layer.source()) in paths:
                raise ExportError(tr("Berkas output sedang dipakai layer \"%s\". Hapus layer itu atau pilih nama lain.") % layer.name())

    def run(self):
        self.state, self.reason, self.need_login = "unduh", "", False
        self.troubles = 0
        self.since = time.monotonic()
        self.changed.emit()
        self.pump()

    def resume(self):
        if self.state == "jeda":
            self.run()

    def pause(self, reason=tr("Dijeda."), need_login=False):
        """Hentikan unduhan tanpa membuang yang sudah didapat."""
        if self.state != "unduh":
            return
        self.active_seconds += time.monotonic() - self.since
        self.state, self.reason, self.need_login = "jeda", reason, need_login
        self.queue.extend(self.suspects)
        self.suspects = []
        self.stop_requests()
        self.changed.emit()

    def stop_requests(self):
        running, self.running = self.running, {}
        sample, self.sample = self.sample, None
        self.queue.extendleft(running)
        for reply in list(running.values()) + ([sample[0]] if sample else []):
            reply.abort()
            reply.deleteLater()

    def cancel(self):
        if self.state == "gabung":
            self.task.cancel()   # merged() dipanggil setelah thread berhenti
        elif self.state != "diam":
            self.finish(False, tr("Ekspor dibatalkan.") + self.kept_note())

    def close(self):
        """Dipanggil saat plugin dilepas."""
        task = self.task
        if task:
            task.done = lambda *_: None
            task.cancel()
            limit = time.monotonic() + 10
            while not task.ended and time.monotonic() < limit:
                time.sleep(0.02)
            self.task = None
        self.stop_requests()
        self.drop_mosaic()
        self.limiter.busy = False
        self.state = "diam"

    def kept_note(self):
        if self.params.get("format") == "cache":
            return tr(" Tile yang sudah terunduh tetap ada di cache.")
        return tr(" Tile yang sudah terunduh tetap disimpan dan bisa dilanjutkan.") if self.job else ""

    def drop_mosaic(self):
        if self.mosaic:
            path = self.mosaic.path
            self.mosaic.ds = None
            self.mosaic = None
            remove(path)

    def finish(self, ok, message):
        output = self.params["output"]
        self.stop_requests()
        self.drop_mosaic()
        if ok and self.job:
            self.job.delete()
        if self.params.get("format") == "cache":
            self.limiter.downloaded(self.stores, self.places)
        self.state, self.task = "diam", None
        self.run_id += 1
        self.changed.emit()
        self.ended.emit(ok, message, output)

    # --- unduhan -------------------------------------------------------------------------------
    @property
    def failed(self):
        return len(self.broken)

    @property
    def remaining(self):
        return self.total - self.done - self.missing - self.failed

    def speed(self):
        """Tile per detik dari portal selama unduhan berjalan."""
        seconds = self.active_seconds + (time.monotonic() - self.since if self.state == "unduh" else 0)
        return self.fetched / seconds if seconds > 1 else 0.0

    def later(self, milliseconds):
        run_id = self.run_id
        self.holding = True

        def go():
            if run_id == self.run_id:
                self.holding = False
                self.pump()
        QTimer.singleShot(milliseconds, go)

    def pump(self):
        if self.state != "unduh" or self.holding or self.sample:
            return
        if len(self.suspects) >= SUSPECTS or (self.suspects and not self.queue and not self.running):
            return self.ask_sample()
        local, shared = 0, self.params.get("format") != "cache"
        while self.queue and len(self.running) < PARALLEL:
            tile = self.queue.popleft()
            data = self.cache.stores[tile[0]].read(*tile[1:]) if shared and self.cache.load else None
            if data and decode(data):
                if not self.accept(tile, data):
                    return
                self.reused += 1
                local += 1
                if local >= 20:   # beri giliran pada jendela QGIS
                    self.changed.emit()
                    return self.later(0)
                continue
            reply = self.session.get(portal.tile_url(*tile), 60)
            self.running[tile] = reply
            reply.finished.connect(lambda t=tile, r=reply: self.answered(t, r))
        if local:
            self.changed.emit()
        if not self.queue and not self.running and not self.suspects:
            self.downloaded()

    def accept(self, tile, data):
        """Simpan satu tile. Kembalikan False bila tempat penyimpanan bermasalah."""
        try:
            if self.stores:
                self.stores[tile[0]].save(*tile[1:], data)
            else:
                self.mosaic.write(*tile[2:], decode(data))
        except ExportError as exc:   # GeoTIFF kerja tidak bisa dipercaya lagi
            self.finish(False, str(exc))
            return False
        except OSError as exc:
            self.queue.appendleft(tile)
            self.pause(tr("Tile tidak bisa disimpan (%s). Periksa sisa ruang disk, lalu klik Lanjutkan.") % (exc.strerror or exc))
            return False
        self.done += 1
        self.troubles = 0
        if self.params.get("format") == "cache":
            self.bytes += len(data)
            self.cache.saved(len(data))
            if self.limiter.limit and self.bytes > self.limiter.limit * TRIM_TO:
                self.pause(tr("Area ini lebih besar daripada batas ukuran cache (%g GB). Naikkan batasnya di tab Cache, lalu klik "
                           "Lanjutkan, atau batalkan.") % self.limiter.gigabytes)
                return False
        return True

    def answered(self, tile, reply):
        if self.running.get(tile) is not reply:   # sudah dijeda atau dibatalkan
            return
        del self.running[tile]
        status = reply.attribute(portal.ATTR.HttpStatusCodeAttribute)
        complete = reply.error() == portal.NO_ERROR
        data = bytes(reply.readAll())
        reply.deleteLater()
        if status == 200 and complete and image_type(data) and decode(data):
            if not self.accept(tile, data):
                return
            self.fetched += 1
        elif status is None or (status == 200 and (not complete or image_type(data))):   # putus atau gambar terpotong
            self.trouble(tile, tr("Portal tidak bisa dihubungi: %s") % reply.errorString(), status is not None)
        elif status == 429 or status >= 500:
            self.trouble(tile, tr("Portal sedang bermasalah (HTTP %s).") % status, True)
        else:
            self.suspects.append(tile)
        self.changed.emit()
        self.pump()

    def trouble(self, tile, reason, count):
        self.troubles += 1
        if count:
            self.tries[tile] = self.tries.get(tile, 0) + 1
        if self.tries.get(tile, 0) >= TILE_TRIES:
            self.broken.append(tile)
        else:
            self.queue.append(tile)
        if self.troubles >= NETWORK_TRIES:
            self.pause(reason + tr(" Klik Lanjutkan untuk mencoba lagi."))
        elif not self.holding:
            self.later(min(8000, 500 * 2 ** self.troubles))

    def ask_sample(self):
        """Tile ditolak: minta tile yang pasti ada untuk membedakan sesi habis dan tile yang memang tidak ada."""
        kind = self.suspects[0][0]
        reply = self.session.get(self.session.sample_url(kind))
        self.sample = (reply, [t for t in self.suspects if t[0] == kind])
        reply.finished.connect(lambda: self.sample_answered(reply))

    def sample_answered(self, reply):
        if not self.sample or self.sample[0] is not reply:
            return
        refused, self.sample = self.sample[1], None
        status = reply.attribute(portal.ATTR.HttpStatusCodeAttribute)
        alive = image_type(bytes(reply.readAll()))
        reply.deleteLater()
        if alive:
            # Yang ditolak setelah tile contoh diminta menunggu pemeriksaan berikutnya.
            self.missing += len(refused)
            answered = set(refused)
            self.suspects = [t for t in self.suspects if t not in answered]
            self.troubles = 0
            if not self.done and self.missing >= EMPTY_START and not self.asked_empty:
                self.asked_empty = True
                return self.pause(tr("%d tile pertama tidak tersedia di portal. Zoom ini mungkin tidak ada di area tersebut. "
                                  "Batalkan dan pilih zoom lain, atau klik Lanjutkan.") % self.missing)
        elif status is None or status == 429 or status >= 500:
            self.troubles += 1
            if self.troubles >= NETWORK_TRIES:
                return self.pause(tr("Portal tidak bisa dihubungi. Klik Lanjutkan untuk mencoba lagi."))
            return self.later(min(8000, 500 * 2 ** self.troubles))
        else:
            self.pause(tr("Sesi portal habis. Isi CAPTCHA lagi; unduhan lalu berlanjut otomatis."), True)
            return self.session.lost()
        self.changed.emit()
        self.pump()

    # --- penggabungan --------------------------------------------------------------------------
    def downloaded(self):
        if self.broken and not self.retried:
            self.retried = True
            tiles, self.broken, self.tries = self.broken, [], {}
            self.queue.extend(tiles)
            return self.pause(tr("%d tile gagal karena portal bermasalah. Klik Lanjutkan untuk mencoba sekali lagi; "
                              "bila tetap gagal, bagian itu dibiarkan transparan.") % len(tiles))
        self.active_seconds += time.monotonic() - self.since
        if not self.done:
            job, self.job = self.job, None
            if job:
                job.delete()
            return self.finish(False, tr("Tidak ada foto udara untuk area dan zoom ini. Coba zoom lain.") if not self.failed
                               else tr("Semua tile gagal diunduh karena portal bermasalah. Coba lagi nanti."))
        if self.params.get("format") == "cache":
            return self.finish(True, tr("Unduhan ke cache selesai: %s.%s") % (self.summary(self.done, tr("tile tersimpan")), self.gaps()))
        path = self.job.mosaic if self.job else self.mosaic.path
        # Penutupan berkas kerja ikut di thread latar karena sisa isinya baru ditulis ke disk saat itu.
        opened, self.mosaic = self.mosaic, None
        self.state = "gabung"
        self.task = MergeTask(self.params, path, self.job, self.merged, opened)
        self.task.progressChanged.connect(lambda *_: self.changed.emit())
        self.changed.emit()
        QgsApplication.taskManager().addTask(self.task)

    def merged(self, task, ok):
        if task is not self.task:
            return
        if not ok:
            message = tr("Ekspor dibatalkan.") if task.isCanceled() else task.error or tr("Penggabungan gagal.")
            return self.finish(False, message + self.kept_note())
        self.outputs = task.outputs
        text = self.summary(self.done - task.damaged, tr("tile digabung"), task.damaged)
        if self.params.get("format") == "parts":
            text = tr("%d berkas, %s") % (len(task.outputs), text)
            if task.empty:
                text += tr(", %d poligon tanpa foto udara dilewati") % task.empty
        self.finish(True, tr("Ekspor selesai: %s.%s") % (text, self.gaps(task.damaged)))

    def summary(self, count, label, damaged=0):
        notes = [tr("%d %s") % (count, label)]
        if self.missing:
            notes.append(tr("%d tidak tersedia di portal") % self.missing)
        if self.failed + damaged:
            notes.append(tr("%d gagal diunduh") % (self.failed + damaged))
        return joined(", ", notes)

    def gaps(self, damaged=0):
        return tr(" Bagian tanpa tile dibiarkan transparan.") if self.missing + self.failed + damaged else ""
