"""Folder cache tile di disk. Hanya pustaka standar.

Semua berkas berada di <folder pilihan>/petadasar_atrbpn/, dengan susunan jenis/zoom/x/y.png.
Penghapusan hanya menyentuh berkas dengan susunan itu, jadi berkas lain di folder pilihan aman.
"""
import os
import re
import tempfile

from .i18n import tr

DEFAULT_DIR = "D:/Cache"
SUBDIR = "petadasar_atrbpn"
FOLDERS = {"wms": "tiles", "tmi": "tmi"}
NUMBER_RE = re.compile(r"^\d+$")
FILE_RE = re.compile(r"^\d+\.(png|jpg|gif|webp)$|^tmp\w+\.sementara$")
TRIM_TO = 0.95      # sisakan ruang supaya penghapusan tidak terjadi setiap kali satu tile tersimpan
EXTENSIONS = ("png", "jpg", "webp", "gif")


def image_type(data):
    """Kembalikan ekstensi gambar, atau None untuk halaman CAPTCHA/galat."""
    if data.startswith(b"\x89PNG"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"GIF8"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _entries(folder):
    try:
        with os.scandir(folder) as it:
            return list(it)
    except OSError:
        return []


def _numbered(folder):
    return [e for e in _entries(folder) if NUMBER_RE.match(e.name) and e.is_dir(follow_symlinks=False)]


def numbered_tiles(folder):
    """Semua tile sebagai (z, x, y, waktu disimpan)."""
    for level in _numbered(folder):
        for column in _numbered(level.path):
            for entry in _entries(column.path):
                name = entry.name.partition(".")[0]
                if NUMBER_RE.match(name) and FILE_RE.match(entry.name):
                    try:
                        yield int(level.name), int(column.name), int(name), entry.stat(follow_symlinks=False).st_mtime
                    except OSError:     # baru saja dihapus
                        pass


def trim(stores, limit, stop=lambda: False):
    """Hapus tile yang paling lama tersimpan sampai ukurannya di bawah batas. Kembalikan (ukuran sekarang, terhapus)."""
    files, total = [], 0
    for store in stores.values():
        for level in _numbered(store.folder):
            for column in _numbered(level.path):
                if stop():
                    return total, 0
                for entry in _entries(column.path):
                    if FILE_RE.match(entry.name) and entry.is_file(follow_symlinks=False):
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        files.append((info.st_mtime, info.st_size, entry.path))
                        total += info.st_size
    removed = 0
    if total > limit:
        files.sort()
        for _, size, path in files:
            if total <= limit * TRIM_TO or stop():
                break
            try:
                os.remove(path)
            except OSError:     # sedang dibaca program lain
                continue
            total -= size
            removed += 1
            column = os.path.dirname(path)
            _rmdir(column)
            _rmdir(os.path.dirname(column))
    return total, removed


def _rmdir(folder):
    try:
        os.rmdir(folder)   # gagal bila masih ada isi lain, dan memang seharusnya begitu
    except OSError:
        pass


class TileStore:
    """Tile zoom/x/y dalam satu folder. Nama berkas baru selalu .png karena layer QGIS memakai satu pola nama;
    isinya bisa JPEG atau WebP, dan QGIS mengenalinya dari isi."""

    def __init__(self, folder):
        self.folder = folder

    def find(self, z, x, y):
        base = os.path.join(self.folder, str(z), str(x), str(y))
        for ext in EXTENSIONS:
            path = base + "." + ext
            if os.path.isfile(path):
                return path
        return None

    def having(self, places):
        """Himpunan (z, x, y) yang sudah tersimpan. Satu pembacaan per folder, bukan per berkas."""
        found = set()
        for z, x in {place[:2] for place in places}:
            for entry in _entries(os.path.join(self.folder, str(z), str(x))):
                name = entry.name.partition(".")[0]
                if NUMBER_RE.match(name) and FILE_RE.match(entry.name):
                    found.add((z, x, int(name)))
        return found.intersection(places)

    def refresh(self, places):
        """Anggap tile ini baru disimpan, supaya tidak dihapus lebih dahulu oleh batas ukuran."""
        for place in places:
            path = self.find(*place)
            try:
                if path:
                    os.utime(path)
            except OSError:
                pass

    def read(self, z, x, y):
        path = self.find(z, x, y)
        if not path:
            return None
        try:
            with open(path, "rb") as f:
                return f.read()
        except OSError:
            return None

    def save(self, z, x, y, data):
        """Simpan satu gambar secara utuh. Kembalikan False bila isinya bukan gambar."""
        if not image_type(data):
            return False
        folder = os.path.join(self.folder, str(z), str(x))
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix="tmp", suffix=".sementara", dir=folder)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, os.path.join(folder, "%d.png" % y))
        except OSError:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise
        return True

    def stats(self, stop=lambda: False):
        """Kembalikan {zoom: [jumlah folder, jumlah file, byte]}."""
        out = {}
        for zoom in _numbered(self.folder):
            row = out[int(zoom.name)] = [1, 0, 0]
            for column in _numbered(zoom.path):
                if stop():
                    return out
                row[0] += 1
                for entry in _entries(column.path):
                    if FILE_RE.match(entry.name) and entry.is_file(follow_symlinks=False):
                        row[1] += 1
                        row[2] += entry.stat(follow_symlinks=False).st_size
        return out

    def clear(self, zoom=None, stop=lambda: False):
        """Hapus tile (semua atau satu zoom). Kembalikan (terhapus, gagal)."""
        removed = failed = 0
        for level in _numbered(self.folder):
            if zoom is not None and int(level.name) != zoom:
                continue
            for column in _numbered(level.path):
                if stop():
                    return removed, failed
                for entry in _entries(column.path):
                    if FILE_RE.match(entry.name) and entry.is_file(follow_symlinks=False):
                        try:
                            os.remove(entry.path)
                            removed += 1
                        except OSError:
                            failed += 1
                _rmdir(column.path)
            _rmdir(level.path)
        _rmdir(self.folder)
        return removed, failed


class TileCache:
    """Cache tetap untuk penayangan."""

    def __init__(self, folder=DEFAULT_DIR, save=False, load=True):
        self.load = load        # pakai tile lokal bila ada
        self.save = save        # simpan tile yang tampil
        self.error = ""         # galat tulis terakhir
        self.saved = lambda size: None     # dipanggil setelah satu tile tersimpan; dipakai pembatas ukuran
        self.set_folder(folder)

    def set_folder(self, folder):
        self.folder = folder
        self.root = os.path.join(folder, SUBDIR)
        self.stores = {kind: TileStore(os.path.join(self.root, name)) for kind, name in FOLDERS.items()}

    def problem(self):
        """Siapkan folder. Kembalikan alasan bila tidak bisa dipakai, atau ""."""
        if not os.path.isabs(self.folder):   # termasuk "D:/Cache" di luar Windows
            return tr("Folder cache \"%s\" tidak bisa dipakai di komputer ini. Pilih folder lain.") % self.folder
        try:
            os.makedirs(self.root, exist_ok=True)
            with tempfile.TemporaryFile(dir=self.root):
                pass
        except OSError as exc:
            return tr("Folder cache \"%s\" tidak bisa ditulisi (%s). Pilih folder lain.") % (self.folder, exc.strerror or exc)
        return ""

    def find(self, kind, z, x, y):
        return self.stores[kind].find(z, x, y) if self.load else None
