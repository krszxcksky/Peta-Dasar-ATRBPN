"""Pilihan bahasa di panel, dan penggantian teks widget yang sudah tampil."""
import os

from qgis.PyQt.QtCore import QSize, Qt, pyqtSignal
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import (QAbstractButton, QButtonGroup, QComboBox, QDoubleSpinBox, QGroupBox, QHBoxLayout, QLabel,
                                 QLineEdit, QTableWidget, QTabWidget, QToolButton, QWidget)

from . import i18n
from .english import WORDS

FOLDER = os.path.dirname(__file__)
SOURCES = {english: text for text, english in WORDS.items()}
NAMES = {"id": "Bahasa Indonesia", "en": "English"}


def icon(name):
    return QIcon(os.path.join(FOLDER, name + ".png"))


def put(widget, text):
    """Seperti widget.setText(text), tetapi teksnya bisa disusun lagi saat bahasa diganti."""
    widget.words = text
    widget.setText(text)


def said(widget):
    return getattr(widget, "words", None) or widget.text()


def _turn(text):
    """Teks tetap, dari bahasa mana pun, menjadi bahasa sekarang. Teks lain dikembalikan apa adanya."""
    return str(i18n.tr(SOURCES.get(text, text)))


def retranslate(root):
    """Ganti semua teks plugin di dalam root. Nama layer, nama berkas, dan widget bawaan QGIS tidak disentuh."""
    for widget in root.findChildren(QWidget):
        if widget.toolTip():
            widget.setToolTip(_turn(widget.toolTip()))
        if isinstance(widget, (QLabel, QAbstractButton)):
            words = getattr(widget, "words", None)
            if isinstance(words, i18n.Text):
                put(widget, words.now())
            elif words is None and widget.text():
                widget.setText(_turn(widget.text()))
        elif isinstance(widget, QGroupBox):
            widget.setTitle(_turn(widget.title()))
        elif isinstance(widget, QLineEdit):
            widget.setPlaceholderText(_turn(widget.placeholderText()))
        elif isinstance(widget, QDoubleSpinBox):
            widget.setSpecialValueText(_turn(widget.specialValueText()))
            widget.setSuffix(_turn(widget.suffix()))
        elif type(widget) is QComboBox:     # bukan daftar layer atau kolom milik pengguna
            for index in range(widget.count()):
                widget.setItemText(index, _turn(widget.itemText(index)))
        elif isinstance(widget, QTabWidget):
            for index in range(widget.count()):
                widget.setTabText(index, _turn(widget.tabText(index)))
        elif isinstance(widget, QTableWidget):
            for column in range(widget.columnCount()):
                header = widget.horizontalHeaderItem(column)
                header.setText(_turn(header.text()))
            for row in range(widget.rowCount()):
                widget.item(row, 0).setText(_turn(widget.item(row, 0).text()))


class LanguageSwitch(QWidget):
    """Dua tombol berbendera: ID dan EN."""
    chosen = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        self.group = QButtonGroup(self)     # hanya satu yang aktif
        self.buttons = {}
        for code in i18n.LANGUAGES:
            one = self.buttons[code] = QToolButton()
            one.setText(code.upper())
            one.setIcon(icon("flag_" + code))
            one.setIconSize(QSize(24, 16))
            one.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            one.setToolTip(NAMES[code])
            one.setCheckable(True)
            one.setAutoRaise(True)
            one.setChecked(code == i18n.language())
            one.clicked.connect(lambda *_, c=code: self.chosen.emit(c))
            self.group.addButton(one)
            row.addWidget(one)
