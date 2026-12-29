"""Panel plugin: bisa ditempel di sisi QGIS, dilepas menjadi jendela, atau digabung dengan panel lain.

Menempel, melepas, dan menutup panel memakai bilah judul bawaan QGIS.
"""
from qgis.gui import QgsDockWidget
from qgis.PyQt.QtCore import QSize
from qgis.PyQt.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QTabWidget, QVBoxLayout, QWidget

from .cache_tab import CacheTab
from .common import TITLE, unplug
from .export_tab import ExportTab
from .i18n import tr
from .language import LanguageSwitch, icon, retranslate
from .map_tab import MapTab
from .search import SearchBar
from .status import StatusBar, ZoomLabel
from .view_tab import ViewTab

TAB_MAP, TAB_VIEW, TAB_CACHE, TAB_EXPORT = range(4)


def scrolled(widget):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidget(widget)
    return area


class Panel(QgsDockWidget):
    def __init__(self, iface, session, cache, loader, exporter, limiter, coverage):
        super().__init__(TITLE, iface.mainWindow())
        self.setObjectName("PetaDasarATRBPN")   # QGIS mengingat letak panel lewat nama ini
        self.session = session
        self.state = StatusBar(session)
        self.zoom = ZoomLabel(iface.mapCanvas())
        self.search = SearchBar(iface.mapCanvas())
        self.map_tab = MapTab(session, cache, loader, iface.mapCanvas())
        self.view_tab = ViewTab(iface, self)
        self.cache_tab = CacheTab(cache, limiter, coverage)
        self.export_tab = ExportTab(iface, exporter, cache)
        self.tabs = QTabWidget()
        self.tabs.addTab(scrolled(self.map_tab), tr("Peta"))
        self.tabs.addTab(scrolled(self.view_tab), tr("Tampilan"))
        self.tabs.addTab(self.cache_tab, "Cache")
        self.tabs.addTab(self.export_tab, tr("Ekspor"))
        self.tabs.currentChanged.connect(self.entered)
        top = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(icon("icon").pixmap(QSize(24, 24)))
        self.languages = LanguageSwitch()
        top.addWidget(logo)
        top.addWidget(self.zoom)
        top.addStretch()
        top.addWidget(self.languages)
        content = QWidget()
        box = QVBoxLayout(content)
        box.setContentsMargins(6, 6, 6, 6)
        box.addLayout(top)
        box.addWidget(self.state)
        box.addWidget(self.search)
        box.addWidget(self.tabs, 1)
        self.setWidget(content)
        self.visibilityChanged.connect(self.state.watch)
        self.map_tab.connected.connect(self.state.check)
        self.cache_tab.cleared.connect(loader.restart)   # tile yang terlihat disimpan lagi
        self.cache_tab.cleared.connect(limiter.recount)
        self.cache_tab.cleared.connect(coverage.outdated)
        self.map_tab.folder_moved.connect(limiter.recount)
        self.map_tab.folder_moved.connect(coverage.outdated)
        self.cache_tab.download.connect(self.download_area)
        session.expired.connect(self.state.check)
        # Panel lepas disembunyikan sementara selama pengguna menggambar area di peta.
        self.export_tab.extent.toggleDialogVisibility.connect(lambda on: self.isFloating() and self.setVisible(on))
        self.export_tab.login.clicked.connect(lambda *_: self.open(TAB_MAP))

    def download_area(self):
        """Tab Ekspor dengan pilihan "simpan ke cache"."""
        self.open(TAB_EXPORT)
        self.export_tab.choose("cache")

    def retranslate(self):
        """Bahasa diganti: teks yang sedang tampil ikut berganti, isian dan sesi tidak berubah."""
        retranslate(self)
        self.zoom.refresh()
        for part in (self.search, self.view_tab, self.export_tab):
            part.retranslate()

    def open(self, tab):
        self.setUserVisible(True)
        if self.tabs.currentIndex() == tab:
            self.entered(tab)
        else:
            self.tabs.setCurrentIndex(tab)   # memanggil entered()

    def entered(self, tab):
        """Siapkan isi tab yang baru dibuka."""
        if tab == TAB_MAP and not self.session.active:
            self.map_tab.load_captcha()
        elif tab == TAB_VIEW:
            self.view_tab.refresh()
        elif tab == TAB_CACHE:
            self.cache_tab.refresh()
        elif tab == TAB_EXPORT:
            self.export_tab.refresh()

    def close_tasks(self):
        unplug(self.visibilityChanged, self.state.watch)
        self.search.clear()
        for part in (self.state, self.zoom, self.map_tab, self.view_tab, self.cache_tab, self.export_tab):
            part.close_tasks()
