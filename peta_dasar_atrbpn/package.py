"""Tulis tile ke satu berkas MBTiles atau GeoPackage. Gambar disalin apa adanya, tanpa kompres ulang.

Dijalankan di thread latar. Semua tile memakai kisi EPSG:3857 yang sama dengan portal.
"""
import math
import os
import sqlite3

from qgis.PyQt.QtCore import QBuffer, QByteArray, QIODevice
from qgis.PyQt.QtGui import QImage

from .cache import image_type

HALF_WORLD = 20037508.342789244
SIZE = 256
BATCH = 200
FORMATS = {"mbtiles": ".mbtiles", "gpkg": ".gpkg"}
MERCATOR = ('PROJCS["WGS 84 / Pseudo-Mercator",GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563,'
            'AUTHORITY["EPSG","7030"]],AUTHORITY["EPSG","6326"]],PRIMEM["Greenwich",0,AUTHORITY["EPSG","8901"]],'
            'UNIT["degree",0.0174532925199433,AUTHORITY["EPSG","9122"]],AUTHORITY["EPSG","4326"]],'
            'PROJECTION["Mercator_1SP"],PARAMETER["central_meridian",0],PARAMETER["scale_factor",1],'
            'PARAMETER["false_easting",0],PARAMETER["false_northing",0],UNIT["metre",1,AUTHORITY["EPSG","9001"]],'
            'AXIS["Easting",EAST],AXIS["Northing",NORTH],EXTENSION["PROJ4","+proj=merc +a=6378137 +b=6378137 +lat_ts=0 '
            '+lon_0=0 +x_0=0 +y_0=0 +k=1 +units=m +nadgrids=@null +wktext +no_defs"],AUTHORITY["EPSG","3857"]]')
WGS84 = ('GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563,AUTHORITY["EPSG","7030"]],'
         'AUTHORITY["EPSG","6326"]],PRIMEM["Greenwich",0,AUTHORITY["EPSG","8901"]],'
         'UNIT["degree",0.0174532925199433,AUTHORITY["EPSG","9122"]],AUTHORITY["EPSG","4326"]]')


def degrees(x, y):
    return math.degrees(x / 6378137), math.degrees(2 * math.atan(math.exp(y / 6378137)) - math.pi / 2)


def plain(data):
    """PNG dan JPEG diterima semua pembaca; format lain diubah menjadi PNG."""
    if image_type(data) in ("png", "jpg"):
        return data
    image, out = QImage(), QByteArray()
    if not image.loadFromData(data):
        return None
    buffer = QBuffer(out)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(out)


def bounds_of(tiles):
    """Kotak EPSG:3857 dari tile di zoom terbesar."""
    top = max(t[0] for t in tiles)
    span = 2 * HALF_WORLD / 2 ** top
    xs, ys = [t[1] for t in tiles if t[0] == top], [t[2] for t in tiles if t[0] == top]
    return (min(xs) * span - HALF_WORLD, HALF_WORLD - (max(ys) + 1) * span,
            (max(xs) + 1) * span - HALF_WORLD, HALF_WORLD - min(ys) * span)


def write(path, kind, name, tiles, read, progress):
    """tiles: [(z, x, y)] yang tersedia. read(z, x, y) memberi isi gambar. Kembalikan jumlah tile yang tertulis.

    progress(0..1) mengembalikan False untuk batal; saat batal hasilnya None dan berkas dihapus."""
    part = path + ".part"
    if os.path.exists(part):
        os.remove(part)
    db = sqlite3.connect(part, isolation_level=None)
    try:
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        prepare, insert = (_mbtiles, "INSERT OR REPLACE INTO tiles VALUES (?, ?, ?, ?)") if kind == "mbtiles" else (
            _gpkg, "INSERT OR REPLACE INTO foto_udara (zoom_level, tile_column, tile_row, tile_data) VALUES (?, ?, ?, ?)")
        db.execute("BEGIN")
        types, written = {}, []
        create_tiles(db, kind)
        for number, (z, x, y) in enumerate(tiles):
            if number % BATCH == 0 and not progress(number / len(tiles)):
                return None
            data = read(z, x, y)
            data = plain(data) if data else None
            if not data:
                continue
            types[image_type(data)] = types.get(image_type(data), 0) + 1
            row = 2 ** z - 1 - y if kind == "mbtiles" else y    # MBTiles menghitung baris dari selatan
            db.execute(insert, (z, x, row, data))
            written.append((z, x, y))
        if not written:
            return 0
        prepare(db, name, written, max(types, key=types.get))
        db.execute("COMMIT")
        db.close()
        db = None
        if not progress(1.0):
            return None
        os.replace(part, path)
        return len(written)
    finally:
        if db:
            db.close()
        if os.path.exists(part):
            os.remove(part)


def create_tiles(db, kind):
    if kind == "mbtiles":
        db.execute("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)")
        db.execute("CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row)")
    else:
        db.execute("CREATE TABLE foto_udara (id INTEGER PRIMARY KEY AUTOINCREMENT, zoom_level INTEGER NOT NULL, "
                   "tile_column INTEGER NOT NULL, tile_row INTEGER NOT NULL, tile_data BLOB NOT NULL, "
                   "UNIQUE (zoom_level, tile_column, tile_row))")


def _mbtiles(db, name, tiles, form):
    box = bounds_of(tiles)
    west, south = degrees(box[0], box[1])
    east, north = degrees(box[2], box[3])
    zooms = sorted({t[0] for t in tiles})
    db.execute("PRAGMA application_id=%d" % 0x4D504258)
    db.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
    db.executemany("INSERT INTO metadata VALUES (?, ?)", [
        ("name", name), ("format", form), ("type", "baselayer"), ("version", "1"),
        ("description", "Foto udara dari petadasar.atrbpn.go.id"), ("attribution", "Kementerian ATR/BPN"),
        ("bounds", "%.8f,%.8f,%.8f,%.8f" % (west, south, east, north)),
        ("center", "%.8f,%.8f,%d" % ((west + east) / 2, (south + north) / 2, zooms[-1])),
        ("minzoom", str(zooms[0])), ("maxzoom", str(zooms[-1]))])


def _gpkg(db, name, tiles, form):
    db.execute("PRAGMA application_id=%d" % 0x47504B47)
    db.execute("PRAGMA user_version=10300")
    db.execute("CREATE TABLE gpkg_spatial_ref_sys (srs_name TEXT NOT NULL, srs_id INTEGER NOT NULL PRIMARY KEY, "
               "organization TEXT NOT NULL, organization_coordsys_id INTEGER NOT NULL, definition TEXT NOT NULL, description TEXT)")
    db.executemany("INSERT INTO gpkg_spatial_ref_sys VALUES (?, ?, ?, ?, ?, ?)", [
        ("Undefined cartesian SRS", -1, "NONE", -1, "undefined", None),
        ("Undefined geographic SRS", 0, "NONE", 0, "undefined", None),
        ("WGS 84 geodetic", 4326, "EPSG", 4326, WGS84, None),
        ("WGS 84 / Pseudo-Mercator", 3857, "EPSG", 3857, MERCATOR, None)])
    db.execute("CREATE TABLE gpkg_contents (table_name TEXT NOT NULL PRIMARY KEY, data_type TEXT NOT NULL, identifier TEXT UNIQUE, "
               "description TEXT DEFAULT '', last_change DATETIME NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')), "
               "min_x DOUBLE, min_y DOUBLE, max_x DOUBLE, max_y DOUBLE, srs_id INTEGER, "
               "CONSTRAINT fk_gc_r_srs_id FOREIGN KEY (srs_id) REFERENCES gpkg_spatial_ref_sys(srs_id))")
    db.execute("INSERT INTO gpkg_contents (table_name, data_type, identifier, description, min_x, min_y, max_x, max_y, srs_id) "
               "VALUES ('foto_udara', 'tiles', ?, 'Foto udara dari petadasar.atrbpn.go.id', ?, ?, ?, ?, 3857)",
               (name,) + bounds_of(tiles))
    db.execute("CREATE TABLE gpkg_tile_matrix_set (table_name TEXT NOT NULL PRIMARY KEY, srs_id INTEGER NOT NULL, "
               "min_x DOUBLE NOT NULL, min_y DOUBLE NOT NULL, max_x DOUBLE NOT NULL, max_y DOUBLE NOT NULL, "
               "CONSTRAINT fk_gtms_table_name FOREIGN KEY (table_name) REFERENCES gpkg_contents(table_name), "
               "CONSTRAINT fk_gtms_srs FOREIGN KEY (srs_id) REFERENCES gpkg_spatial_ref_sys(srs_id))")
    db.execute("INSERT INTO gpkg_tile_matrix_set VALUES ('foto_udara', 3857, ?, ?, ?, ?)",
               (-HALF_WORLD, -HALF_WORLD, HALF_WORLD, HALF_WORLD))
    db.execute("CREATE TABLE gpkg_tile_matrix (table_name TEXT NOT NULL, zoom_level INTEGER NOT NULL, matrix_width INTEGER NOT NULL, "
               "matrix_height INTEGER NOT NULL, tile_width INTEGER NOT NULL, tile_height INTEGER NOT NULL, "
               "pixel_x_size DOUBLE NOT NULL, pixel_y_size DOUBLE NOT NULL, CONSTRAINT pk_ttm PRIMARY KEY (table_name, zoom_level), "
               "CONSTRAINT fk_tmm_table_name FOREIGN KEY (table_name) REFERENCES gpkg_contents(table_name))")
    for z in sorted({t[0] for t in tiles}):
        size = 2 * HALF_WORLD / SIZE / 2 ** z
        db.execute("INSERT INTO gpkg_tile_matrix VALUES ('foto_udara', ?, ?, ?, ?, ?, ?, ?)", (z, 2 ** z, 2 ** z, SIZE, SIZE, size, size))
