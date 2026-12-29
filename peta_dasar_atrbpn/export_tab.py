"""Tab Ekspor: jenis hasil, area, output, cara unduh, dan kemajuan."""
import math
import os

from qgis.core import (Qgis, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsCsException, QgsProject,
                       QgsRectangle, QgsSettings, QgsVectorLayerFeatureSource)
from qgis.gui import QgsExtentWidget, QgsFieldComboBox, QgsFileWidget, QgsMapLayerComboBox, QgsProjectionSelectionWidget
from qgis.PyQt.QtCore import QTimer
from qgis.PyQt.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
                                 QMessageBox, QProgressBar, QRadioButton, QScrollArea, QSpinBox,
                                 QVBoxLayout, QWidget)

from . import export, portal
from .common import button, canvas_view, tile_zoom
from .i18n import joined, number, tr
from .language import put
from .worker import Worker

SETTING_DIR = "petadasar_atrbpn/folder_ekspor"
RESULTS = (("tif", "GeoTIFF"), ("parts", "GeoTIFF, satu berkas per poligon"), ("mbtiles", "MBTiles, beberapa zoom dalam satu berkas"),
           ("gpkg", "GeoPackage, beberapa zoom dalam satu berkas"), ("cache", "Simpan ke cache untuk dipakai offline"))
MANY = ("mbtiles", "gpkg", "cache")     # hasil yang memuat beberapa zoom
FILTERS = {"tif": "GeoTIFF (*.tif *.tiff)", "mbtiles": "MBTiles (*.mbtiles)", "gpkg": "GeoPackage (*.gpkg)"}


def show_row(form, field, on):
    """Tampilkan atau sembunyikan satu baris formulir (setRowVisible baru ada di Qt 6.4)."""
    for widget in (field, form.labelForField(field)):
        if widget:
            widget.setVisible(on)


def duration(seconds):
    minutes = int(seconds // 60)
    if minutes < 1:
        return tr("kurang dari 1 menit")
    return tr("%d menit") % minutes if minutes < 60 else tr("%d jam %d menit") % divmod(minutes, 60)


class ExportTab(QWidget):
    def __init__(self, iface, exporter, cache):
        super().__init__()
        self.iface, self.exporter, self.cache = iface, exporter, cache
        self.jobs = []
        self.plan = None        # daftar tile untuk isian formulir sekarang
        self.worker = None
        self.timer = QTimer(self)   # hitung ulang setelah pengguna berhenti mengubah pilihan
        self.timer.setSingleShot(True)
        self.timer.setInterval(400)
        self.timer.timeout.connect(self.estimate)
        content = QWidget()
        form = QVBoxLayout(content)
        self.clipping = False   # pilihan "potong" pengguna selama jenis hasil lain dipakai
        for part in (self.build_jobs(), self.build_result(), self.build_area(), self.build_clip(), self.build_zoom(), self.build_output(),
                     self.build_mode()):
            form.addWidget(part)
        form.addStretch()
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(content)
        self.content = content
        box = QVBoxLayout(self)
        box.addWidget(self.scroll)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.bar = QProgressBar()
        self.counts = QLabel()
        self.counts.setWordWrap(True)
        self.begin = button(tr("Mulai ekspor"), self.start)
        self.hold = button(tr("Jeda"), self.toggle)
        self.stop = button(tr("Batalkan"), lambda *_: self.exporter.cancel())
        self.login = button(tr("Isi CAPTCHA"), lambda *_: None)   # disambungkan oleh plugin.py
        for widget in (self.info, self.bar, self.counts):
            box.addWidget(widget)
        row = QHBoxLayout()
        for widget in (self.begin, self.login, self.hold, self.stop):
            row.addWidget(widget)
        box.addLayout(row)
        exporter.changed.connect(self.show_progress)
        exporter.ended.connect(self.on_ended)
        self.loaded = False
        self.result_changed()
        self.mode_changed()
        self.show_progress()

    # --- bagian formulir -----------------------------------------------------------------------
    def build_jobs(self):
        self.job_box = QGroupBox(tr("Ekspor yang belum selesai"))
        row = QHBoxLayout(self.job_box)
        self.job_list = QComboBox()
        row.addWidget(self.job_list, 1)
        row.addWidget(button(tr("Lanjutkan"), self.continue_job))
        row.addWidget(button(tr("Hapus…"), self.delete_job))
        return self.job_box

    def build_result(self):
        group = QGroupBox(tr("Hasil"))
        self.result = QComboBox()
        for key, text in RESULTS:
            self.result.addItem(tr(text), key)
        self.result_note = QLabel()
        self.result_note.setWordWrap(True)
        box = QVBoxLayout(group)
        box.addWidget(self.result)
        box.addWidget(self.result_note)
        self.result.currentIndexChanged.connect(self.result_changed)
        return group

    def build_area(self):
        group = self.area_box = QGroupBox("Area (extent)")
        self.extent = QgsExtentWidget(None, QgsExtentWidget.WidgetStyle.ExpandedStyle)
        QVBoxLayout(group).addWidget(self.extent)
        self.extent.extentChanged.connect(self.outdated)
        return group

    def build_clip(self):
        self.clip = QGroupBox(tr("Potong dengan poligon"))
        self.clip.setCheckable(True)
        self.clip.setChecked(False)
        self.clip_layer = QgsMapLayerComboBox()
        self.clip_layer.setFilters(Qgis.LayerFilter.PolygonLayer)
        self.clip_selected = QCheckBox(tr("Hanya fitur yang sedang dipilih"))
        form = QFormLayout(self.clip)
        form.addRow(tr("Layer poligon"), self.clip_layer)
        form.addRow("", self.clip_selected)
        self.clip_extent = button(tr("Pakai extent poligon sebagai area"), self.use_clip_extent)
        form.addRow("", self.clip_extent)
        self.name_field = QgsFieldComboBox()
        self.name_field.setAllowEmptyFieldName(True)
        self.name_field.setLayer(self.clip_layer.currentLayer())
        self.clip_layer.layerChanged.connect(self.list_fields)
        self.name_field.fieldChanged.connect(self.outdated)
        form.addRow(tr("Nama berkas dari kolom"), self.name_field)
        self.clip_form = form
        self.clip.toggled.connect(self.outdated)
        self.clip_layer.layerChanged.connect(self.outdated)
        self.clip_selected.toggled.connect(self.outdated)
        return self.clip

    def build_zoom(self):
        group = QGroupBox(tr("Tingkat kerincian"))
        self.zoom = QSpinBox()
        self.zoom.setRange(*portal.ZOOMS[export.KIND])
        self.zoom.setValue(18)
        self.zoom.valueChanged.connect(self.outdated)
        self.low = QSpinBox()
        self.low.setRange(*portal.ZOOMS[export.KIND])
        self.low.setValue(16)
        self.low.valueChanged.connect(self.outdated)
        self.until = QLabel(tr("sampai"))
        self.photo = QCheckBox(tr("Foto udara"))
        self.photo.setChecked(True)
        self.tmi = QCheckBox("TMI")
        self.kinds = QWidget()
        kinds = QHBoxLayout(self.kinds)
        kinds.setContentsMargins(0, 0, 0, 0)
        for box in (self.photo, self.tmi):
            box.toggled.connect(self.kinds_changed)
            kinds.addWidget(box)
        kinds.addStretch()
        row = QHBoxLayout()
        row.addWidget(self.low)
        row.addWidget(self.until)
        row.addWidget(self.zoom)
        row.addWidget(button(tr("Samakan dengan tampilan peta"), self.zoom_from_canvas))
        form = QFormLayout(group)
        form.addRow("Zoom level", row)
        form.addRow(tr("Peta"), self.kinds)
        self.zoom_form = form
        return group

    def build_output(self):
        group = self.output_box = QGroupBox("Output")
        self.crs = QgsProjectionSelectionWidget()
        self.crs.setCrs(export.mercator())
        self.crs.crsChanged.connect(self.crs_changed)
        self.pixel = QDoubleSpinBox()
        self.pixel.setDecimals(3)
        self.pixel.setRange(0, 1000)
        self.pixel.setSpecialValueText(tr("Otomatis, mengikuti zoom"))
        self.resampling = QComboBox()
        self.resampling.addItems(export.RESAMPLING)
        self.resampling.setCurrentText("Bilinear")
        self.compression = QComboBox()
        for text in export.COMPRESSION:
            self.compression.addItem(tr(text), text)
        self.quality = QSpinBox()
        self.quality.setRange(10, 100)
        self.quality.setValue(85)
        self.compression.currentTextChanged.connect(lambda t: self.quality.setEnabled(t.startswith("JPEG")))
        self.quality.setEnabled(False)
        self.overviews = QCheckBox(tr("Buat overview supaya cepat dibuka"))
        self.overviews.setChecked(True)
        self.add = QCheckBox(tr("Tambahkan hasilnya ke proyek"))
        self.add.setChecked(True)
        self.output = QgsFileWidget()
        self.output.setStorageMode(QgsFileWidget.StorageMode.SaveFile)
        self.output.setDefaultRoot(QgsSettings().value(SETTING_DIR, "", type=str))
        self.directory = QgsFileWidget()
        self.directory.setStorageMode(QgsFileWidget.StorageMode.GetDirectory)
        self.directory.setDefaultRoot(QgsSettings().value(SETTING_DIR, "", type=str))
        form = self.output_form = QFormLayout(group)
        for label, widget in ((tr("CRS output"), self.crs), (tr("Ukuran piksel"), self.pixel), ("Resampling", self.resampling),
                              (tr("Kompresi"), self.compression), (tr("Mutu JPEG"), self.quality), (tr("Simpan ke"), self.output),
                              (tr("Folder hasil"), self.directory),
                              ("", self.overviews), ("", self.add)):
            form.addRow(label, widget)
        return group

    def build_mode(self):
        group = self.mode_box = QGroupBox(tr("Cara unduh"))
        box = QVBoxLayout(group)
        self.direct = QRadioButton()
        put(self.direct, tr("Langsung ke GeoTIFF (area kecil, maksimal %s tile)") % number(export.LIMITS["langsung"]))
        self.cached = QRadioButton()
        put(self.cached, tr("Lewat cache sementara (area besar, maksimal %s tile)") % number(export.LIMITS["cache"]))
        self.direct.setChecked(True)
        self.mode_note = QLabel()
        self.mode_note.setWordWrap(True)
        for widget in (self.direct, self.cached, self.mode_note):
            box.addWidget(widget)
        self.direct.toggled.connect(self.mode_changed)
        return group

    # --- reaksi formulir -----------------------------------------------------------------------
    def outdated(self, *_):
        """Isian berubah: daftar tile lama tidak boleh dipakai untuk mulai."""
        self.plan = None
        self.begin.setEnabled(False)
        self.timer.start()

    def form(self):
        return self.result.currentData()

    def list_fields(self, *_):
        """Samakan daftar kolom dengan layer yang tampil. Di QGIS 4 sinyal untuk layer pertama berisi None."""
        layer = self.clip_layer.currentLayer()
        if layer != self.name_field.layer():
            self.name_field.setLayer(layer)

    def choose(self, form):
        self.result.setCurrentIndex(self.result.findData(form))

    def result_changed(self, *_):
        """Tampilkan hanya isian yang berlaku untuk jenis hasil ini."""
        form = self.form()
        parts, many, tiff = form == "parts", form in MANY, form in ("tif", "parts")
        if parts == self.clip.isCheckable():
            if parts:
                self.clipping = self.clip.isChecked()
            self.clip.setCheckable(not parts)
            self.clip.setTitle(tr("Poligon yang diekspor") if parts else tr("Potong dengan poligon"))
            if not parts:
                self.clip.setChecked(self.clipping)
        self.area_box.setVisible(not parts)
        self.clip_extent.setVisible(not parts)
        show_row(self.clip_form, self.name_field, parts)
        self.low.setVisible(many)
        self.until.setVisible(many)
        show_row(self.zoom_form, self.kinds, form == "cache")
        self.output_box.setVisible(form != "cache")
        for widget in (self.crs, self.pixel, self.resampling, self.compression, self.quality, self.overviews):
            show_row(self.output_form, widget, tiff)
        show_row(self.output_form, self.output, form in FILTERS)
        show_row(self.output_form, self.directory, parts)
        self.mode_box.setVisible(form == "tif")
        if form in FILTERS:
            self.output.setFilter(FILTERS[form])
        put(self.begin, tr("Mulai unduh") if form == "cache" else tr("Mulai ekspor"))
        put(self.result_note, {
            "tif": "",
            "parts": tr("Setiap poligon menjadi satu GeoTIFF yang dipotong mengikuti batasnya."),
            "cache": tr("Tile disimpan di folder cache. Di lapangan, buka tab Peta lalu klik \"Tampilkan isi cache saja\"."),
        }.get(form, tr("Foto udara disalin apa adanya di EPSG:3857. Tile di tepi poligon disimpan utuh, tidak dipotong.")))
        self.result_note.setVisible(bool(self.result_note.text()))
        self.list_fields()
        self.kinds_changed()

    def kinds_changed(self, *_):
        """Zoom yang bisa dipilih mengikuti peta yang diunduh."""
        ranges = [portal.ZOOMS[kind] for kind in self.chosen() or [export.KIND]]
        for spin in (self.low, self.zoom):
            spin.setRange(min(r[0] for r in ranges), max(r[1] for r in ranges))
        self.outdated()

    def chosen(self):
        if self.form() != "cache":
            return [export.KIND]
        return [kind for kind, box in ((export.KIND, self.photo), ("tmi", self.tmi)) if box.isChecked()]

    def zooms(self):
        """{jenis: (zoom terkecil, terbesar)} untuk hasil dengan beberapa zoom."""
        low, high = self.low.value(), self.zoom.value()
        if not self.chosen():
            raise export.ExportError(tr("Pilih foto udara atau TMI."))
        if low > high:
            raise export.ExportError(tr("Zoom awal tidak boleh lebih besar daripada zoom akhir."))
        zooms = {kind: (max(low, portal.ZOOMS[kind][0]), min(high, portal.ZOOMS[kind][1])) for kind in self.chosen()}
        zooms = {kind: pair for kind, pair in zooms.items() if pair[0] <= pair[1]}
        if not zooms:
            raise export.ExportError(tr("Zoom itu tidak tersedia untuk peta yang dipilih."))
        return zooms

    def mode_changed(self, *_):
        put(
            self.mode_note, tr("Tile tidak disimpan sebagai berkas. Bila QGIS ditutup sebelum selesai, ekspor harus diulang.")
            if self.direct.isChecked() else
            tr("Tile disimpan di folder cache, digabung, lalu dihapus. Ekspor yang terputus bisa dilanjutkan, "
            "juga setelah QGIS dibuka lagi."))
        self.describe()

    def crs_changed(self, *_):
        geographic = self.crs.crs().isGeographic()
        self.pixel.setDecimals(9 if geographic else 3)
        self.pixel.setSuffix(tr(" derajat") if geographic else "")
        self.pixel.setValue(0)   # satuan berubah, jadi angka lama tidak berlaku
        self.outdated()

    def refresh(self):
        """Dipanggil saat tab dibuka: ambil extent peta sekarang dan daftar ekspor tertunda."""
        canvas = self.iface.mapCanvas()
        crs = canvas.mapSettings().destinationCrs()
        self.extent.setCurrentExtent(canvas.extent(), crs)
        layer = self.iface.activeLayer()   # untuk tombol "Current Layer Extent"
        if layer and layer.isSpatial() and not layer.extent().isEmpty():
            self.extent.setOriginalExtent(layer.extent(), layer.crs())
        else:
            self.extent.setOriginalExtent(canvas.extent(), crs)
        if not self.loaded:
            self.loaded = True
            self.extent.setOutputCrs(crs)
            self.extent.setMapCanvas(canvas)
            self.extent.setOutputExtentFromCurrent()
        self.list_jobs()
        self.timer.start()   # poligon atau pilihannya bisa berubah selama tab tertutup

    def zoom_from_canvas(self, *_):
        self.zoom.setValue(tile_zoom(canvas_view(self.iface.mapCanvas())[1]))

    def clip_source(self):
        """Kembalikan (layer, id fitur terpilih atau None)."""
        layer = self.clip_layer.currentLayer()
        if not layer:
            raise export.ExportError(tr("Pilih layer poligon untuk memotong."))
        if not self.clip_selected.isChecked():
            return layer, None
        if not layer.selectedFeatureCount():
            raise export.ExportError(tr("Belum ada poligon yang dipilih di layer \"%s\".") % layer.name())
        return layer, layer.selectedFeatureIds()

    def use_clip_extent(self, *_):
        try:
            layer, ids = self.clip_source()
            box = layer.extent() if ids is None else layer.boundingBoxOfSelected()
            box = QgsCoordinateTransform(layer.crs(), self.extent.outputCrs(), QgsProject.instance()).transformBoundingBox(box)
        except (export.ExportError, QgsCsException) as exc:
            put(self.info, str(exc))
            return
        self.extent.setOutputExtentFromUser(box, self.extent.outputCrs())

    def estimate(self):
        """Hitung daftar tile di latar; layer poligon bisa sangat besar."""
        self.timer.stop()
        self.list_fields()
        if self.exporter.state != "diam":   # formulir terkunci, jadi daftar tile tetap berlaku
            return
        self.plan = None
        self.begin.setEnabled(False)
        if self.worker:
            self.worker.cancel()
            self.worker = None
        extent, extent_crs = QgsRectangle(self.extent.outputExtent()), self.extent.outputCrs()
        zoom, target = self.zoom.value(), QgsCoordinateReferenceSystem(self.crs.crs())
        context = QgsProject.instance().transformContext()
        form, field = self.form(), self.name_field.currentField()
        parts, zooms = form == "parts", None
        try:
            if form in MANY:
                zooms = self.zooms()
            layer, ids = self.clip_source() if parts or self.clip.isChecked() else (None, None)
        except export.ExportError as exc:
            put(self.info, str(exc))
            return
        source, crs = (QgsVectorLayerFeatureSource(layer), layer.crs()) if layer else (None, None)

        def work(stop):
            if parts:
                return export.plan_parts(source, ids, crs, field, zoom, target, context, stop)
            shape = export.clip_shape(source, ids, crs, extent, extent_crs, context, stop) if source else None
            if zooms:
                return dict(export.plan_zooms(extent, extent_crs, zooms, shape, crs, context), format=form)
            return export.plan(extent, extent_crs, zoom, target, shape, crs, context)

        def done(plan, error):
            self.worker = None
            if error:
                put(self.info, str(error))
                return
            self.plan = plan
            self.describe()
        put(self.info, tr("Menghitung jumlah tile…"))
        self.worker = Worker(work, done)

    def describe(self):
        if not self.plan or self.exporter.state != "diam":
            return
        plan, mode = self.plan, self.mode()
        count, limit = len(plan["tiles"]), export.LIMITS[mode]
        x0, y0, x1, y1 = plan["range"]
        middle = export.tile_rect(plan["zoom"], x0, (y0 + y1) // 2).center().y()
        ground = export.resolution(plan["zoom"]) / math.cosh(middle / 6378137)
        text = tr("%s tile, sekitar %.2f m per piksel di lapangan.") % (number(count), ground)
        if "parts" in plan:
            text = tr("%s poligon, %s") % (number(len(plan["parts"])), text)
        elif "zooms" in plan:
            text = tr("%s tile untuk zoom %d sampai %d.") % ((number(count),) + tuple(plan["zooms"]))
        if count > limit:
            other = mode == "langsung" and count <= export.LIMITS["cache"]
            text += tr(" Melebihi batas %s tile. %s") % (number(limit), tr("Pakai cara \"Lewat cache sementara\", atau kecilkan area.")
                                                     if other else tr("Kecilkan area atau turunkan zoom."))
        put(self.info, text)
        self.begin.setEnabled(count <= limit)

    def mode(self):
        return "langsung" if self.form() == "tif" and self.direct.isChecked() else "cache"

    def close_tasks(self):
        self.timer.stop()
        if self.worker:
            self.worker.cancel()

    # --- ekspor --------------------------------------------------------------------------------
    def destination(self):
        """Lokasi hasil menurut jenisnya."""
        form = self.form()
        if form == "cache":
            return self.cache.root
        path = (self.directory if form == "parts" else self.output).filePath().strip()
        if not path:
            raise export.ExportError(tr("Pilih dahulu lokasi pada \"%s\".") % (tr("Folder hasil") if form == "parts" else tr("Simpan ke")))
        if form != "parts":
            base, extension = os.path.splitext(path)
            known = [e for group in export.EXTENSIONS.values() for e in group]
            if not extension or (extension.lower() in known and extension.lower() not in export.EXTENSIONS[form]):
                path = base + export.EXTENSIONS[form][0]    # jenis hasil diganti setelah nama dipilih
        return os.path.abspath(path)

    def start(self, *_):
        try:
            path = self.destination()
            params = dict(self.plan, mode=self.mode(), output=path, add=self.add.isChecked(),
                          resolution=self.pixel.value(), resampling=self.resampling.currentText(),
                          compression=self.compression.currentData(), quality=self.quality.value(),
                          overviews=self.overviews.isChecked())
            taken = [p for p in params.get("parts", []) if os.path.exists(export.part_path(params, p))]
            if taken and QMessageBox.question(self, tr("Timpa berkas"), tr("%d berkas dengan nama yang sama sudah ada di %s. Timpa?")
                                              % (len(taken), path)) != QMessageBox.StandardButton.Yes:
                return
            self.exporter.start(params)
        except export.ExportError as exc:
            put(self.info, str(exc))
            return
        if self.form() != "cache":
            QgsSettings().setValue(SETTING_DIR, os.path.dirname(path))

    def toggle(self, *_):
        if self.exporter.state == "unduh":
            self.exporter.pause()
        else:
            self.exporter.resume()

    def show_progress(self):
        e, state = self.exporter, self.exporter.state
        idle = state == "diam"
        self.content.setEnabled(idle)
        self.begin.setVisible(idle)
        self.login.setVisible(state == "jeda" and e.need_login)
        self.hold.setVisible(state in ("unduh", "jeda"))
        put(self.hold, tr("Jeda") if state == "unduh" else tr("Lanjutkan"))
        self.stop.setVisible(not idle)
        self.bar.setVisible(not idle)
        self.counts.setVisible(bool(e.total))
        if e.total:
            text = tr("Sudah terunduh: %s\nBelum terunduh: %s\nTotal yang harus diunduh: %s") % tuple(
                number(n) for n in (e.done, e.remaining, e.total))
            extra = [(e.reused, tr("%s dari cache")), (e.missing, tr("%s tidak tersedia di portal")), (e.failed, tr("%s gagal"))]
            extra = [form % number(n) for n, form in extra if n]
            put(self.counts, text + (tr("\nRincian: ") + joined(", ", extra) if extra else ""))
        if idle:
            return
        if state == "gabung":
            self.bar.setValue(int(e.task.progress()))
            put(self.info, tr("Menggabungkan tile dan menulis hasil…"))
            return
        self.bar.setValue(int(100 * (e.total - e.remaining) / e.total))
        speed = e.speed()
        put(self.info, e.reason if state == "jeda" else tr("Mengunduh tile…") + (
            tr(" %.1f tile/detik, sisa %s.") % (speed, duration(e.remaining / speed)) if speed else ""))

    def on_ended(self, ok, message, output):
        self.list_jobs()
        put(self.info, message + (tr("\nLokasi: %s") % output if ok else ""))

    def retranslate(self):
        """Dipanggil setelah teks tetap diganti; daftar ini memuat nama berkas, jadi disusun ulang."""
        chosen = self.job_list.currentIndex()
        self.list_jobs()
        self.job_list.setCurrentIndex(chosen)

    def list_jobs(self):
        self.jobs = [] if self.exporter.state != "diam" else export.Job.unfinished(self.cache)
        self.job_list.clear()
        for job in self.jobs:
            self.job_list.addItem(tr("%s, zoom %d, %s dari %s tile") % (
                os.path.basename(job.params["output"]), job.params["zoom"], number(job.saved()), number(len(job.params["tiles"]))))
        self.job_box.setVisible(bool(self.jobs))

    def continue_job(self, *_):
        try:
            self.exporter.start(self.jobs[self.job_list.currentIndex()].params)
        except export.ExportError as exc:
            put(self.info, str(exc))

    def delete_job(self, *_):
        job = self.jobs[self.job_list.currentIndex()]
        if QMessageBox.question(self, tr("Hapus ekspor"), tr("Hapus tile sementara untuk %s?") % job.params["output"]) \
                == QMessageBox.StandardButton.Yes:
            job.delete()
            self.list_jobs()
