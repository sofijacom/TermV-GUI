#!/usr/bin/env python3
"""termv-gui - graphical IPTV channel browser (iptv-org) using mpv.

Website: https://github.com/iptv-org

Dependencies Arch: python, pyside6, mpv
Dependencies Void: mpv, python3, python3-pyside6, python3-pyside6-gui, python3-pyside6-widgets
"""
import gzip
import json
import os
import shutil
import sys
import time
import urllib.request
from pathlib import Path

from PySide6.QtCore import (QAbstractTableModel, QModelIndex, QProcess,
                            QSortFilterProxyModel, Qt, QThread, Signal, QSettings)
from PySide6.QtGui import QAction, QIcon, QKeySequence
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QHBoxLayout,
                               QLabel, QLineEdit, QMainWindow, QMenu,
                               QMessageBox, QPushButton, QTableView, QVBoxLayout,
                               QWidget, QHeaderView, QAbstractItemView)

CHANNELS_URL = os.environ.get("TERMV_CHANNELS_URL", "https://iptv-org.github.io/api/channels.json")
STREAMS_URL = os.environ.get("TERMV_STREAMS_URL", "https://iptv-org.github.io/api/streams.json")
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "termv"
FEEDS_URL = "https://iptv-org.github.io/api/feeds.json"
LANGUAGES_URL = "https://iptv-org.github.io/api/languages.json"
COUNTRIES_URL = "https://iptv-org.github.io/api/countries.json"
DATA_FILE = CACHE_DIR / "gui_data_v2.json"
MAX_AGE = 24 * 3600  # обновлять список раз в сутки

COLUMNS = ["Name", "Category", "Language", "Country"]
ALL = "All"


def fetch_json(url):
    req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip", "User-Agent": "termv-gui"})
    with urllib.request.urlopen(req, timeout=60) as r:
        raw = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))


def names(value):
    """Список строк из поля, которое может быть списком строк/словарей или строкой."""
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    out = []
    for v in value:
        if isinstance(v, dict):
            v = v.get("name") or v.get("id") or v.get("code")
        if v:
            out.append(str(v))
    return out


def merge(channels, streams, feeds, lang_names, country_names):
    # (channel, feed_id) -> языки; плюс основной фид канала
    feed_langs, main_langs, any_langs = {}, {}, {}
    for f in feeds:
        ch = f.get("channel")
        langs = [lang_names.get(c, c) for c in (f.get("languages") or [])]
        feed_langs[(ch, f.get("id"))] = langs
        if f.get("is_main"):
            main_langs[ch] = langs
        if langs and ch not in any_langs:
            any_langs[ch] = langs

    first = {}
    for st in streams:  # как unique_by(.channel) — берём первый поток
        ch = st.get("channel")
        if ch and st.get("url") and ch not in first:
            first[ch] = st

    rows = []
    for c in channels:
        cid = c.get("id")
        st = first.get(cid)
        if not st:
            continue
        langs = (feed_langs.get((cid, st.get("feed"))) or main_langs.get(cid)
                 or any_langs.get(cid) or [])
        code = str(c.get("country") or "")
        rows.append({
            "name": c.get("name", "?"),
            "categories": names(c.get("categories")),
            "languages": langs,
            "country": country_names.get(code, code),
            "nsfw": bool(c.get("is_nsfw")),
            "url": st["url"],
        })
    rows.sort(key=lambda r: r["name"].lower())
    return rows


class UpdateThread(QThread):
    done = Signal(list)
    failed = Signal(str)

    def run(self):
        try:
            channels = fetch_json(CHANNELS_URL)
            streams = fetch_json(STREAMS_URL)
            feeds = fetch_json(FEEDS_URL)
            lang_names = {l["code"]: l["name"] for l in fetch_json(LANGUAGES_URL)}
            try:
                country_names = {c["code"]: c["name"] for c in fetch_json(COUNTRIES_URL)}
            except Exception:  # noqa: BLE001
                country_names = {}
            rows = merge(channels, streams, feeds, lang_names, country_names)
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            DATA_FILE.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
            self.done.emit(rows)
        except Exception as e:  # noqa: BLE001
            self.failed.emit(str(e))


class ChannelModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.rows = []

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return COLUMNS[section]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        r = self.rows[index.row()]
        if role == Qt.DisplayRole:
            return [r["name"], ", ".join(r["categories"]),
                    ", ".join(r["languages"]), r["country"]][index.column()]
        if role == Qt.UserRole:
            return r
        if role == Qt.ToolTipRole:
            return r["url"]


class FilterProxy(QSortFilterProxyModel):
    def __init__(self):
        super().__init__()
        self.text = ""
        self.category = ALL
        self.language = ALL
        self.country = ALL
        self.hide_nsfw = True

    def refresh(self):
        self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        r = self.sourceModel().rows[row]
        if self.hide_nsfw and r["nsfw"]:
            return False
        if self.category != ALL and self.category not in r["categories"]:
            return False
        if self.language != ALL and self.language not in r["languages"]:
            return False
        if self.country != ALL and self.country != r["country"]:
            return False
        if self.text and self.text.lower() not in r["name"].lower():
            return False
        return True


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("TermV GUI")
        self.resize(950, 650)
        self.settings = QSettings("termv-gui", "termv-gui")
        self.players = []
        self.updater = None

        self.model = ChannelModel()
        self.proxy = FilterProxy()
        self.proxy.setSourceModel(self.model)

        # --- верхняя панель
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search channel…  (Ctrl+F)")
        self.search.setClearButtonEnabled(True)
        self.cat = QComboBox()
        self.lang = QComboBox()
        self.country = QComboBox()
        for cb in (self.cat, self.lang, self.country):
            cb.setMinimumWidth(130)
            cb.addItem(ALL)

        filters = QHBoxLayout()
        filters.addWidget(self.search, 2)
        for label, cb in (("Category:", self.cat), ("Language:", self.lang), ("Country:", self.country)):
            filters.addWidget(QLabel(label))
            filters.addWidget(cb, 1)

        # --- таблица
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSortingEnabled(True)
        self.table.verticalHeader().hide()
        self.table.setAlternatingRowColors(True)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.Stretch)
        for i in (1, 2, 3):
            h.setSectionResizeMode(i, QHeaderView.ResizeToContents)

        # --- нижняя панель
        self.fullscreen = QCheckBox("Fullscreen")
        self.fullscreen.setChecked(self.settings.value("fullscreen", False, bool))
        self.nsfw = QCheckBox("Hide 18+")
        self.nsfw.setChecked(self.settings.value("hide_nsfw", True, bool))
        self.btn_play = QPushButton("▶ Play")
        self.btn_stop = QPushButton("■ Stop all")
        self.btn_update = QPushButton("⟳ Update list")
        self.count = QLabel()

        bottom = QHBoxLayout()
        bottom.addWidget(self.fullscreen)
        bottom.addWidget(self.nsfw)
        bottom.addStretch(1)
        bottom.addWidget(self.count)
        bottom.addWidget(self.btn_update)
        bottom.addWidget(self.btn_stop)
        bottom.addWidget(self.btn_play)

        central = QWidget()
        lay = QVBoxLayout(central)
        lay.addLayout(filters)
        lay.addWidget(self.table, 1)
        lay.addLayout(bottom)
        self.setCentralWidget(central)
        self.statusBar().showMessage("Ready")

        # --- сигналы
        self.search.textChanged.connect(self.on_filter)
        for cb in (self.cat, self.lang, self.country):
            cb.currentTextChanged.connect(self.on_filter)
        self.nsfw.toggled.connect(self.on_filter)
        self.table.doubleClicked.connect(lambda _: self.play_selected())
        self.table.customContextMenuRequested.connect(self.context_menu)
        self.btn_play.clicked.connect(self.play_selected)
        self.btn_stop.clicked.connect(self.stop_all)
        self.btn_update.clicked.connect(self.update_lists)
        self.fullscreen.toggled.connect(lambda v: self.settings.setValue("fullscreen", v))

        for key, fn in (("Ctrl+F", lambda: (self.search.setFocus(), self.search.selectAll())),
                        ("Return", self.play_selected), ("Enter", self.play_selected),
                        ("F5", self.update_lists)):
            a = QAction(self)
            a.setShortcut(QKeySequence(key))
            a.triggered.connect(fn)
            self.addAction(a)

        if not shutil.which("mpv"):
            QMessageBox.warning(self, "mpv not found", "Please install mpv, otherwise playback will not work.")

        self.load_cache()

    # ---------- данные
    def load_cache(self):
        if DATA_FILE.exists():
            try:
                rows = json.loads(DATA_FILE.read_text(encoding="utf-8"))
                self.set_rows(rows)
                if time.time() - DATA_FILE.stat().st_mtime > MAX_AGE:
                    self.update_lists()
                return
            except Exception:  # noqa: BLE001
                pass
        self.update_lists()

    def update_lists(self):
        if self.updater and self.updater.isRunning():
            return
        self.btn_update.setEnabled(False)
        self.statusBar().showMessage("Downloading channel list…")
        self.updater = UpdateThread()
        self.updater.done.connect(self.on_updated)
        self.updater.failed.connect(self.on_update_failed)
        self.updater.start()

    def on_updated(self, rows):
        self.set_rows(rows)
        self.btn_update.setEnabled(True)
        self.statusBar().showMessage("Channel list updated", 5000)

    def on_update_failed(self, err):
        self.btn_update.setEnabled(True)
        self.statusBar().showMessage(f"Update failed: {err}")

    def set_rows(self, rows):
        self.model.set_rows(rows)
        for cb, key in ((self.cat, "categories"), (self.lang, "languages")):
            vals = sorted({v for r in rows for v in r[key]})
            self.fill_combo(cb, vals)
        self.fill_combo(self.country, sorted({r["country"] for r in rows if r["country"]}))
        self.on_filter()

    @staticmethod
    def fill_combo(cb, values):
        cb.blockSignals(True)
        current = cb.currentText()
        cb.clear()
        cb.addItem(ALL)
        cb.addItems(values)
        i = cb.findText(current)
        cb.setCurrentIndex(max(i, 0))
        cb.blockSignals(False)

    def on_filter(self, *_):
        p = self.proxy
        p.text = self.search.text().strip()
        p.category = self.cat.currentText()
        p.language = self.lang.currentText()
        p.country = self.country.currentText()
        p.hide_nsfw = self.nsfw.isChecked()
        self.settings.setValue("hide_nsfw", p.hide_nsfw)
        p.refresh()
        self.count.setText(f"Channels: {p.rowCount()}")
        if p.rowCount() and not self.table.currentIndex().isValid():
            self.table.selectRow(0)

    # ---------- воспроизведение
    def current_channel(self):
        idx = self.table.currentIndex()
        if not idx.isValid():
            return None
        return self.proxy.data(idx.siblingAtColumn(0), Qt.UserRole)

    def play_selected(self):
        ch = self.current_channel()
        if not ch:
            return
        if not shutil.which("mpv"):
            QMessageBox.critical(self, "Error", "mpv is not installed")
            return
        args = [ch["url"], "--no-resume-playback", f"--force-media-title={ch['name']}",
                "--force-window=immediate"]
        extra = os.environ.get("TERMV_DEFAULT_MPV_FLAGS")
        if extra:
            args += extra.split()
        if self.fullscreen.isChecked():
            args.append("--fs")
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.MergedChannels)
        proc.finished.connect(lambda *_a, p=proc: self.player_done(p))
        proc.start("mpv", args)
        self.players.append(proc)
        self.statusBar().showMessage(f"Playing: {ch['name']}")

    def player_done(self, proc):
        if proc in self.players:
            self.players.remove(proc)
        proc.deleteLater()
        self.statusBar().showMessage("Playback finished", 3000)

    def stop_all(self):
        for p in list(self.players):
            p.terminate()

    # ---------- контекстное меню
    def context_menu(self, pos):
        ch = self.current_channel()
        if not ch:
            return
        m = QMenu(self)
        m.addAction("▶ Play", self.play_selected)
        m.addAction("Copy stream URL",
                    lambda: QApplication.clipboard().setText(ch["url"]))
        m.exec(self.table.viewport().mapToGlobal(pos))

    def closeEvent(self, e):
        self.stop_all()
        for p in self.players:
            p.waitForFinished(1000)
        super().closeEvent(e)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("termv-gui")
    app.setDesktopFileName("termv-gui")  # связывает окно с termv-gui.desktop (Wayland)
    icon = QIcon.fromTheme("termv-gui")
    if icon.isNull():
        local = Path(__file__).resolve().parent / "termv-gui.png"
        icon = QIcon(str(local))
    app.setWindowIcon(icon)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
