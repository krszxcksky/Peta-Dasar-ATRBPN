"""Tab Cache: isi folder cache dan penghapusannya."""
from qgis.core import QgsApplication, QgsTask
from qgis.PyQt.QtCore import QUrl, pyqtSignal
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import (QAbstractItemView, QCheckBox, QDoubleSpinBox, QHBoxLayout, QHeaderView, QLabel,
                                 QMessageBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .common import button, unplug
from .i18n import joined, tr
from .language import put, said
from .limiter import GB

NAMES = {"wms": "Foto udara", "tmi": "TMI"}


def size_text(count):
    for unit in ("B", "KB", "MB", "GB"):
        if count < 1024 or unit == "GB":
            return ("%d %s" if unit == "B" else "%.1f %s") % (count, unit)
        count /= 1024


class CacheTab(QWidget):
    cleared = pyqtSignal()
    download = pyqtSignal()     # pengguna ingin mengunduh satu area

    def __init__(self, cache, limiter, coverage):
        super().__init__()
        self.cache, self.limiter, self.coverage = cache, limiter, coverage
        self.task = None
        self.rows = []      # (jenis, zoom) tiap baris tabel
        self.note = ""      # kabar penghapusan otomatis, tampil bersama hitungan berikutnya
        self.folder = QLabel()
        self.folder.setWordWrap(True)
        self.total = QLabel()
        self.total.setWordWrap(True)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels([tr("Jenis"), "Zoom", tr("Folder"), tr("File"), tr("Ukuran")])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self.update_buttons)
        self.reload = button(tr("Hitung ulang"), self.refresh)
        self.open = button(tr("Buka folder"), lambda *_: QDesktopServices.openUrl(QUrl.fromLocalFile(self.cache.root)))
        self.clear_some = button(tr("Hapus baris terpilih…"), lambda *_: self.clear(self.selected()))
        self.clear_all = button(tr("Hapus semua tile…"), lambda *_: self.clear(list(self.rows)))
        box = QVBoxLayout(self)
        for widget in (self.folder, self.total, self.table):
            box.addWidget(widget)
        for pair in ((self.reload, self.open), (self.clear_some, self.clear_all)):
            row = QHBoxLayout()
            for widget in pair:
                row.addWidget(widget)
            box.addLayout(row)
        self.map_note = QLabel()
        self.map_note.setWordWrap(True)
        self.map_note.hide()
        self.show_map = QCheckBox(tr("Tampilkan cakupan cache di peta"))
        self.show_map.toggled.connect(self.coverage.show)
        self.coverage.changed.connect(self.coverage_changed)
        self.limited = QCheckBox(tr("Batasi ukuran cache"))
        self.limited.setToolTip(tr("Bila batas terlewati, tile yang paling lama tersimpan dihapus otomatis"))
        self.gigabytes = QDoubleSpinBox()
        self.gigabytes.setRange(0.1, 1000)
        self.gigabytes.setDecimals(1)
        self.gigabytes.setSuffix(" GB")
        self.read_limit()
        self.limited.toggled.connect(self.limit_changed)
        self.gigabytes.editingFinished.connect(self.limit_changed)
        row = QHBoxLayout()
        row.addWidget(self.limited, 1)
        row.addWidget(self.gigabytes)
        box.addWidget(self.show_map)
        box.addWidget(self.map_note)
        box.addLayout(row)
        box.addWidget(button(tr("Unduh area ke cache…"), lambda *_: self.download.emit()))

    # --- cakupan dan batas ukuran --------------------------------------------------------------
    def coverage_changed(self, text):
        put(self.map_note, text)
        self.map_note.setVisible(bool(text))
        self.show_map.blockSignals(True)
        self.show_map.setChecked(self.coverage.on)
        self.show_map.blockSignals(False)

    def read_limit(self):
        """Samakan isian dengan batas yang berlaku."""
        for widget in (self.limited, self.gigabytes):
            widget.blockSignals(True)
        self.limited.setChecked(self.limiter.gigabytes > 0)
        self.gigabytes.setValue(self.limiter.gigabytes or 5)
        for widget in (self.limited, self.gigabytes):
            widget.blockSignals(False)
        self.gigabytes.setEnabled(self.limited.isChecked())

    def limit_changed(self, *_):
        wanted = self.gigabytes.value() if self.limited.isChecked() else 0
        self.gigabytes.setEnabled(bool(wanted))
        if wanted == self.limiter.gigabytes:
            return
        if self.task:   # masih menghitung atau menghapus
            return self.read_limit()
        if not wanted:
            return self.limiter.set(0)

        def counted(stats):
            self.fill(stats)
            size = sum(row[2] for levels in stats.values() for row in levels.values())
            if size > wanted * GB and QMessageBox.question(
                    self, tr("Batasi ukuran cache"), tr("Ukuran cache sekarang %s. Dengan batas %g GB, tile yang paling lama "
                    "tersimpan akan dihapus dan tidak bisa dikembalikan. Lanjutkan?") % (size_text(size), wanted)) \
                    != QMessageBox.StandardButton.Yes:
                return self.read_limit()
            self.limiter.set(wanted)
        self.count(counted)

    def trimmed(self, text):
        self.note = text + " "
        if self.isVisible():
            self.refresh()

    def selected(self):
        return [self.rows[i.row()] for i in self.table.selectionModel().selectedRows()]

    def update_buttons(self):
        idle = self.task is None
        for widget in (self.reload, self.limited):
            widget.setEnabled(idle)
        self.gigabytes.setEnabled(idle and self.limited.isChecked())
        self.clear_all.setEnabled(idle and bool(self.rows))
        self.clear_some.setEnabled(idle and bool(self.selected()))

    def work(self, text, function, done):
        """Jalankan pekerjaan disk di latar; folder besar bisa berisi ratusan ribu berkas."""
        put(self.total, text)

        def finished(exception, result=None):
            self.task = None
            if exception:
                self.read_limit()
                put(self.total, tr("Gagal: %s") % exception)
            elif result is not None:
                done(result)
            self.update_buttons()
        self.task = QgsTask.fromFunction(tr("Cache Peta Dasar ATRBPN"), function, on_finished=finished)
        self.update_buttons()
        QgsApplication.taskManager().addTask(self.task)

    def close_tasks(self):
        unplug(self.coverage.changed, self.coverage_changed)
        if self.task:
            self.task.cancel()

    def refresh(self, *_):
        put(self.folder, tr("Folder: %s") % self.cache.root)
        if not self.task:
            self.count(self.fill)

    def count(self, done):
        stores = dict(self.cache.stores)
        self.work(tr("Menghitung isi cache…"),
                  lambda task: {kind: store.stats(task.isCanceled) for kind, store in stores.items()}, done)

    def fill(self, stats, note=""):
        note, self.note = note + self.note, ""
        rows = [(kind, zoom, stats[kind][zoom]) for kind in NAMES for zoom in sorted(stats[kind])]
        self.rows = [row[:2] for row in rows]
        self.table.setRowCount(len(rows))
        for number, (kind, zoom, (folders, files, size)) in enumerate(rows):
            for column, text in enumerate((tr(NAMES[kind]), zoom, folders, files, size_text(size))):
                self.table.setItem(number, column, QTableWidgetItem(str(text)))
        folders, files, size = (sum(row[2][i] for row in rows) for i in range(3))
        put(self.total, tr("%sJumlah folder: %d. Jumlah file: %d. Ukuran: %s.") % (note, folders, files, size_text(size)))
        if self.cache.error:
            put(self.total, said(self.total) + tr("\nSebagian tile gagal disimpan: %s.") % self.cache.error)
            self.cache.error = ""

    def clear(self, targets):
        if not targets or self.task:
            return
        names = joined(", ", (tr("%s zoom %d") % (tr(NAMES[k]), z) for k, z in targets))
        answer = QMessageBox.question(self, tr("Hapus cache"), tr("Hapus tile ini dari %s?\n\n%s\n\nHanya tile milik plugin yang "
                                      "dihapus. Penghapusan tidak bisa dibatalkan.") % (self.cache.root, names))
        if answer != QMessageBox.StandardButton.Yes:
            return
        stores = dict(self.cache.stores)

        def remove(task):
            results = [stores[kind].clear(zoom, task.isCanceled) for kind, zoom in targets]
            return (sum(r[0] for r in results), sum(r[1] for r in results),
                    {kind: store.stats(task.isCanceled) for kind, store in stores.items()})

        def done(result):
            removed, failed, stats = result
            self.cleared.emit()
            self.fill(stats, tr("%d file dihapus%s. ") % (removed, tr(", %d gagal dihapus") % failed if failed else ""))
        self.work(tr("Menghapus tile…"), remove, done)
