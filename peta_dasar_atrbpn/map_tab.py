"""Tab Peta: CAPTCHA portal dan pilihan cache. Semua permintaan ke portal berjalan di latar."""
from qgis.core import QgsMessageLog, QgsSettings
from qgis.gui import QgsFileWidget
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QPixmap
from qgis.PyQt.QtWidgets import (QApplication, QCheckBox, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QProgressBar,
                                 QVBoxLayout, QWidget)

from . import portal
from .cache import DEFAULT_DIR
from .common import LAYERS, LEVEL, SETTINGS, TITLE, button, canvas_view
from .i18n import joined, number, tr
from .language import put, said
from .login import CaptchaLogin, LoginError
from .offline import locate
from .worker import Worker


ONLY_CACHE = "Tampilkan isi cache saja (tanpa CAPTCHA)"


class MapTab(QWidget):
    connected = pyqtSignal(object)      # {jenis} yang dijawab portal
    folder_moved = pyqtSignal()
    show_layers = pyqtSignal(object, object)    # ({jenis}, tempat atau None): tampilkan layer dari cache saja

    def __init__(self, session, cache, loader, canvas):
        super().__init__()
        self.session, self.cache, self.loader, self.canvas = session, cache, loader, canvas
        self.search = None      # pencarian isi cache yang sedang berjalan
        self.login = None       # CAPTCHA yang sedang tampil
        self.worker = None      # pekerjaan latar yang sedang ditunggu
        self.connecting = False
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setMinimumHeight(80)
        self.answer = QLineEdit()
        self.answer.setPlaceholderText(tr("Ketik tulisan pada gambar"))
        self.answer.returnPressed.connect(lambda: self.submit.click())
        self.submit = button(tr("Kirim dan tampilkan peta"), self.submit_captcha)
        self.reload_image = button(tr("Ganti gambar"), self.load_captcha)
        row = QHBoxLayout()
        row.addWidget(self.answer)
        row.addWidget(self.reload_image)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setMaximumHeight(8)
        self.progress.hide()
        self.status = QLabel(tr("Belum terhubung ke portal."))
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.copy = button(tr("Salin diagnosis"), self.copy_diagnosis)
        self.copy.hide()
        box = QVBoxLayout(self)
        box.addWidget(self.build_cache_options())
        box.addWidget(self.image)
        box.addLayout(row)
        for widget in (self.submit, self.progress, self.status, self.copy):
            box.addWidget(widget)
        box.addStretch()

    # --- CAPTCHA -------------------------------------------------------------------------------
    @property
    def busy(self):
        return self.worker is not None or self.connecting

    def wait_for(self, text, function, done):
        """Kerjakan function() di latar. Selama itu tombol dikunci dan QGIS tetap bisa dipakai."""
        def finished(result, error):
            self.worker = None
            self.update_busy()
            done(result, error)
        put(self.status, text)
        self.worker = Worker(lambda stop: function(), finished)
        self.update_busy()

    def update_busy(self):
        self.progress.setVisible(self.busy)
        self.reload_image.setEnabled(not self.busy)
        self.submit.setEnabled(not self.busy and bool(self.login and self.login.form and not self.login.used))

    def close_tasks(self):
        if self.worker:
            self.worker.cancel()
            self.worker = None
        self.connecting = False
        if self.search:
            self.search.cancel()
            self.search = None

    def problem(self, text):
        put(self.status, text + tr("\nKlik \"Salin diagnosis\" dan kirimkan hasilnya."))
        self.copy.show()

    def failed(self, error):
        self.problem(str(error) if isinstance(error, LoginError) else tr("%s: %s") % (type(error).__name__, error))

    def load_captcha(self, *_, earlier=None):
        """Ambil gambar baru dari portal. earlier: percobaan sebelumnya yang jawabannya ditolak."""
        if self.busy:
            return
        login = self.login = CaptchaLogin(portal.BASE)
        login.used = False
        self.copy.hide()
        self.answer.clear()
        self.image.clear()

        def done(data, error):
            if error:
                return self.failed(error)
            picture = QPixmap()
            if not picture.loadFromData(data):
                return self.problem(tr("Portal tidak mengirim gambar CAPTCHA."))
            self.image.setPixmap(picture)
            if not login.form:
                return self.problem(tr("Gambar CAPTCHA terbaca, tetapi cara portal menerima jawabannya belum dikenali plugin."))
            self.answer.setFocus()
            if earlier:
                login.notes = earlier.notes + login.notes
                login.pages += earlier.pages[-1:]
                if earlier.rejected:
                    self.copy.show()
                    return put(self.status, tr("CAPTCHA ditolak portal: jawaban tadi tidak cocok dengan gambarnya. "
                                               "Ketik tulisan pada gambar yang baru ini, lalu klik Kirim."))
                return self.problem(tr("Jawaban mungkin salah karena portal meminta CAPTCHA lagi. Coba dengan gambar baru. "
                                    "Bila berulang padahal jawabannya benar:"))
            put(self.status, tr("Ketik tulisan pada gambar, lalu klik Kirim."))
        self.wait_for(tr("Mengambil gambar CAPTCHA…"), login.start, done)

    def submit_captcha(self, *_):
        answer, login = self.answer.text().strip(), self.login
        if self.busy:
            return
        if not answer:
            put(self.status, tr("Isi dahulu tulisan pada gambar."))
            return

        def done(accepted, error):
            if error:
                return self.failed(error)
            if login.rejected:   # sesi yang sedang berjalan, bila ada, tidak diganggu
                return self.load_captcha(earlier=login)
            self.session.use(*login.session())
            self.connecting = True
            self.update_busy()
            put(self.status, tr("Jawaban terkirim. Menguji foto udara dan TMI…"))
            self.session.connect_tiles(lambda found, report: self.tested(login, accepted, found, report))
        self.wait_for(tr("Mengirim jawaban…"), lambda: login.submit(answer), done)

    def tested(self, login, accepted, found, report):
        self.connecting = False
        login.notes += report
        if not accepted and "wms" not in found:   # TMI terbuka juga tanpa CAPTCHA yang benar, jadi bukan bukti
            found = set()
            self.session.active, self.session.quiet = False, True
        login.used = bool(found or accepted)   # satu jawaban hanya berlaku sekali
        self.update_busy()
        for line in report:
            QgsMessageLog.logMessage(line, TITLE, LEVEL.Info)
        if not found:
            if accepted:
                return self.problem(tr("Portal menerima jawaban CAPTCHA, tetapi belum memberi gambar peta.\n") + joined("\n", report))
            return self.load_captcha(earlier=login)
        self.answer.clear()
        if self.cached.isChecked():     # tadi hanya menampilkan isi cache
            self.note_cache("")
            self.update_cached()
            self.loader.restart()
        missing = [LAYERS[k] for k in LAYERS if k not in found]
        self.copy.setVisible(bool(missing))
        text = tr("Sebagian terhubung. Belum bisa: %s.") % ", ".join(missing) if missing else \
            tr("Terhubung. Foto udara dan TMI tampil langsung dari portal. Bila foto udara kosong, perbesar petanya.")
        put(self.status, joined("\n", [text] + ([tr("Hasil uji:")] + report if missing else [])))
        self.connected.emit(found)

    def copy_diagnosis(self, *_):
        if self.busy:
            return
        before = said(self.status)

        def done(text, error):
            if error:
                return self.failed(error)
            QApplication.clipboard().setText(text)
            put(self.status, before + tr("\nDiagnosis disalin. Tempelkan ke percakapan; cookie tidak disertakan."))
        self.wait_for(tr("Menyusun diagnosis…"), self.login.diagnosis, done)

    # --- cache ---------------------------------------------------------------------------------
    def build_cache_options(self):
        group = QGroupBox(tr("Cache tile di komputer ini"))
        box = QVBoxLayout(group)
        self.folder = QgsFileWidget()
        self.folder.setStorageMode(QgsFileWidget.StorageMode.GetDirectory)
        self.folder.setFilePath(self.cache.folder)
        self.folder.lineEdit().editingFinished.connect(self.folder_changed)
        self.folder.fileChanged.connect(lambda *_: None if self.folder.lineEdit().hasFocus() else self.folder_changed())
        self.save_tiles = QCheckBox(tr("Simpan tile yang tampil di peta ke folder ini"))
        self.save_tiles.setChecked(self.cache.save)
        self.save_tiles.toggled.connect(self.save_toggled)
        self.load_tiles = QCheckBox(tr("Pakai tile dari folder ini bila sudah ada"))
        self.load_tiles.setChecked(self.cache.load)
        self.load_tiles.toggled.connect(self.load_toggled)
        self.cache_note = QLabel()
        self.cache_note.setWordWrap(True)
        self.cache_note.hide()
        self.cached = button(tr(ONLY_CACHE), self.cached_clicked)
        self.cached.setCheckable(True)
        for widget in (self.folder, self.save_tiles, self.load_tiles,
                       self.cached, self.cache_note):
            box.addWidget(widget)
        return group

    def note_cache(self, text):
        put(self.cache_note, text)
        self.cache_note.setVisible(bool(text))

    def folder_changed(self):
        folder = self.folder.filePath().strip() or DEFAULT_DIR
        if folder == self.cache.folder:
            return
        self.cache.set_folder(folder)
        QgsSettings().setValue(SETTINGS + "folder", folder)
        problem = self.cache.problem() if self.cache.save else ""
        if problem:
            self.save_tiles.setChecked(False)
        self.note_cache(problem)
        self.loader.restart()
        self.folder_moved.emit()

    def save_toggled(self, on):
        problem = self.cache.problem() if on else ""
        self.note_cache(problem)
        if problem:
            self.save_tiles.setChecked(False)
            self.note_cache(problem)   # setChecked memanggil fungsi ini lagi dan mengosongkannya
            return
        self.cache.save = on
        QgsSettings().setValue(SETTINGS + "simpan", on)
        self.loader.restart()   # tile yang sedang terlihat ikut tersimpan

    def load_toggled(self, on):
        self.cache.load = on
        QgsSettings().setValue(SETTINGS + "pakai", on)
        self.loader.restart()

    def cached_clicked(self, on):
        if on:
            return self.show_cached()
        self.session.offline = False
        self.session.quiet = False      # bila belum terhubung, beri tahu bahwa CAPTCHA perlu diisi
        self.note_cache("")
        self.update_cached()
        self.loader.restart()

    def update_cached(self):
        on = self.session.offline
        self.cached.setChecked(on)
        put(self.cached, tr("Kembali ke peta dari portal") if on else tr(ONLY_CACHE))

    def show_cached(self):
        """Tampilkan hanya isi folder cache, juga saat sedang terhubung. Portal tidak diminta satu tile pun."""
        if self.search:
            return
        view, zoom = canvas_view(self.canvas)
        stores = self.cache.stores
        self.cached.setEnabled(False)
        self.note_cache(tr("Mencari tile di folder cache…"))

        def done(result, error):
            self.search = None
            self.cached.setEnabled(True)
            counts, place = result or ({}, None)
            if not counts:
                self.update_cached()
                return self.note_cache(
                    tr("Isi cache tidak bisa dibaca: %s") % error if error else
                    tr("Belum ada tile di %s. Centang \"Simpan tile yang tampil di peta ke folder ini\", isi CAPTCHA, lalu "
                    "jelajahi peta. Hanya bagian yang pernah tampil yang tersimpan.") % self.cache.root)
            self.load_tiles.setChecked(True)
            self.session.offline = True
            self.update_cached()
            self.loader.restart()
            self.show_layers.emit(set(counts), place)
            self.note_cache(tr("Menampilkan isi cache: %s.%s Bagian yang belum pernah tersimpan tetap kosong.") % (
                joined(tr(" dan "), (tr("%s tile %s") % (number(n), tr("foto udara") if k == "wms" else "TMI")
                             for k, n in counts.items())),
                tr(" Peta diarahkan ke tile yang terakhir tersimpan.") if place else ""))
        self.search = Worker(lambda stop: locate(stores, view, zoom, stop), done)
