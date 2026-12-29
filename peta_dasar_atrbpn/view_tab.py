"""Tab Tampilan: transparansi, blend mode, swipe, dan split view."""
from qgis.core import QgsProject
from qgis.gui import QgsBlendModeComboBox, QgsMapLayerComboBox
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtWidgets import (QButtonGroup, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QRadioButton,
                                 QSlider, QVBoxLayout, QWidget)

from .common import LAYERS, portal_layers, unplug
from .compare import SplitView, Swipe
from .i18n import tr
from .language import put

NAMES = {"wms": "Foto udara", "tmi": "TMI"}
OFF, SWIPE, SPLIT = range(3)


class LayerStyle(QGroupBox):
    """Transparansi dan blend mode satu jenis layer portal."""

    def __init__(self, kind):
        super().__init__(tr(NAMES[kind]))
        self.kind = kind
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100)
        self.percent = QLabel("0%")
        self.percent.setMinimumWidth(40)
        self.blend = QgsBlendModeComboBox()
        row = QHBoxLayout()
        row.addWidget(self.slider)
        row.addWidget(self.percent)
        form = QFormLayout(self)
        form.addRow(tr("Transparansi"), row)
        form.addRow("Blend mode", self.blend)
        self.timer = QTimer(self)   # peta digambar ulang sekali saja selama penggeser bergerak cepat
        self.timer.setSingleShot(True)
        self.timer.setInterval(80)
        self.timer.timeout.connect(self.apply)
        self.slider.valueChanged.connect(self.moved)
        self.blend.currentIndexChanged.connect(lambda *_: self.apply())

    def moved(self, value):
        put(self.percent, "%d%%" % value)
        self.timer.start()

    def apply(self):
        for layer in portal_layers(self.kind):
            layer.setOpacity(1 - self.slider.value() / 100)
            layer.setBlendMode(self.blend.blendMode())
            layer.triggerRepaint()

    def read(self):
        layer = next(iter(portal_layers(self.kind)), None)
        self.setEnabled(layer is not None)
        if layer and not self.timer.isActive():
            for widget in (self.slider, self.blend):
                widget.blockSignals(True)
            self.slider.setValue(round(100 - layer.opacity() * 100))
            put(self.percent, "%d%%" % self.slider.value())
            self.blend.setBlendMode(layer.blendMode())
            for widget in (self.slider, self.blend):
                widget.blockSignals(False)


class ViewTab(QWidget):
    def __init__(self, iface, panel=None):
        super().__init__()
        self.iface, self.panel = iface, panel
        self.swipe = self.split = None
        self.styles = [LayerStyle(kind) for kind in LAYERS]
        box = QVBoxLayout(self)
        for style in self.styles:
            box.addWidget(style)
        group = QGroupBox(tr("Bandingkan peta"))
        self.layer = QgsMapLayerComboBox()
        self.layer.setAllowEmptyLayer(False)
        self.modes = QButtonGroup(self)
        modes = QHBoxLayout()
        for number, text in ((OFF, tr("Mati")), (SWIPE, "Swipe"), (SPLIT, "Split view")):
            radio = QRadioButton(text)
            self.modes.addButton(radio, number)
            modes.addWidget(radio)
        self.modes.button(OFF).setChecked(True)
        self.direction = QComboBox()
        self.direction.addItems([tr("Kiri dan kanan"), tr("Atas dan bawah")])
        self.note = QLabel()
        self.note.setWordWrap(True)
        form = QFormLayout(group)
        form.addRow("Layer", self.layer)
        form.addRow(tr("Cara"), modes)
        form.addRow(tr("Arah swipe"), self.direction)
        form.addRow(self.note)
        box.addWidget(group)
        box.addStretch()
        self.modes.idToggled.connect(lambda _, on: self.update_mode() if on else None)
        self.layer.activated.connect(lambda *_: self.update_mode())   # hanya pilihan pengguna
        self.direction.currentIndexChanged.connect(
            lambda index: self.swipe.set_vertical(index == 0) if self.swipe else None)
        project = QgsProject.instance()
        project.layersAdded.connect(self.layers_added)
        project.layersWillBeRemoved.connect(self.layers_leaving)
        project.layersRemoved.connect(self.refresh)
        self.refresh()

    def refresh(self, *_):
        for style in self.styles:
            style.read()

    def layers_added(self, *_):
        if self.modes.checkedId() == OFF:
            layer = next(iter(portal_layers("tmi") + portal_layers("wms")), None)    # yang teratas
            if layer:
                self.layer.setLayer(layer)
        self.refresh()

    def layers_leaving(self, ids):
        active = self.swipe or self.split
        if active and active.layer.id() in ids:
            self.modes.button(OFF).setChecked(True)

    def update_mode(self):
        mode, layer = self.modes.checkedId(), self.layer.currentLayer()
        self.stop()
        put(self.note, "")
        if mode == OFF:
            return
        if not layer:
            self.modes.button(OFF).setChecked(True)
            put(self.note, tr("Tambahkan layer dahulu."))
            return
        if mode == SWIPE:
            self.swipe = Swipe(self.iface.mapCanvas(), layer, self.direction.currentIndex() == 0)
            put(self.note, tr("Tarik garis di peta. Sisi kanan atau bawah menampilkan peta tanpa layer ini."))
        else:
            self.split = SplitView(self.iface, layer, lambda: self.modes.button(OFF).setChecked(True), self.panel)
            put(self.note, tr("Panel kedua menampilkan peta tanpa layer ini. Geser atau perbesar salah satunya, yang lain ikut."))

    def retranslate(self):
        if self.split:
            self.split.retitle()

    def stop(self):
        tools = self.swipe, self.split
        self.swipe = self.split = None
        for tool in tools:
            if tool:
                tool.close()

    def close_tasks(self):
        project = QgsProject.instance()
        unplug(project.layersAdded, self.layers_added)
        unplug(project.layersWillBeRemoved, self.layers_leaving)
        unplug(project.layersRemoved, self.refresh)
        self.stop()
