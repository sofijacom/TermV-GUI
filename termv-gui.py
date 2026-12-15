#!/usr/bin/env python3
"""termv-gui - graphical IPTV channel browser (iptv-org) using mpv.

Website: https://github.com/iptv-org

Dependencies Arch: python, pyside6, mpv
Dependencies Void: mpv, python3, python3-pyside6, python3-pyside6-gui, python3-pyside6-widgets, python3-pyside6-svg
Dependencies Ubuntu/Debian 13 (Trixie): mpv, python3, python3-pyside6.qtgui, python3-pyside6.qtwidgets, python3-pyside6.qtsvg
"""

import gzip
import hashlib
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.request
from pathlib import Path

from PySide6.QtCore import (QAbstractTableModel, QModelIndex, QObject, QSettings,
                            QSortFilterProxyModel, Qt, QThread, QTimer, QProcess, Signal)
from PySide6.QtGui import QAction, QColor, QIcon, QKeySequence, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow,
                               QMenu, QMessageBox, QPushButton, QSpinBox, QTableView, QVBoxLayout,
                               QWidget)

API = "https://iptv-org.github.io/api"
CHANNELS_URL = os.environ.get("TERMV_CHANNELS_URL", f"{API}/channels.json")
STREAMS_URL = os.environ.get("TERMV_STREAMS_URL", f"{API}/streams.json")
FEEDS_URL = f"{API}/feeds.json"
LANGUAGES_URL = f"{API}/languages.json"
COUNTRIES_URL = f"{API}/countries.json"
LOGOS_URL = f"{API}/logos.json"

CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "termv"
CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "termv-gui"
DATA_FILE = CACHE_DIR / "gui_data_v3.json"
LOGO_DIR = CACHE_DIR / "logos"
FAV_FILE = CONFIG_DIR / "favorites.json"
MAX_AGE = 24 * 3600  # refresh the list once a day
DEFAULT_TIMEOUT = int(os.environ.get("TERMV_TIMEOUT", "10"))  # seconds before trying the next stream

# mpv prints these lines once playback has really started
STARTED_RE = re.compile(r"(^|[\r\n])(AO|VO|AV|A|V): ")
QUIET_FLAGS = ("--quiet", "--really-quiet", "--no-terminal", "--msg-level")

COLUMNS = ["★", "Name", "Category", "Language", "Country"]
ALL = "All"
ICON_W, ICON_H = 40, 28
STAR_COL, NAME_COL = 0, 1


# ---------------------------------------------------------------- data

def fetch_json(url):
    req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip", "User-Agent": "termv-gui"})
    with urllib.request.urlopen(req, timeout=60) as r:
        raw = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))


def names(value):
    """List of strings from a field that may be a string or a list of strings/dicts."""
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


LOGO_RANK = {"PNG": 0, "JPEG": 1, "WebP": 2, "SVG": 3, "GIF": 4}


def pick_logos(logos):
    """channel id -> best logo URL (prefers main logo, PNG/JPEG, size close to 128px)."""
    best = {}
    for lg in logos:
        ch, url = lg.get("channel"), lg.get("url")
        if not ch or not url:
            continue
        key = (1 if lg.get("feed") else 0,
               LOGO_RANK.get(lg.get("format") or "", 9),
               abs((lg.get("width") or 200) - 128))
        if ch not in best or key < best[ch][0]:
            best[ch] = (key, url)
    return {ch: v[1] for ch, v in best.items()}


def merge(channels, streams, feeds, lang_names, country_names, logos):
    feed_langs, main_langs, any_langs = {}, {}, {}
    for f in feeds:
        ch = f.get("channel")
        langs = [lang_names.get(c, c) for c in (f.get("languages") or [])]
        feed_langs[(ch, f.get("id"))] = langs
        if f.get("is_main"):
            main_langs[ch] = langs
        if langs and ch not in any_langs:
            any_langs[ch] = langs

    by_channel = {}  # channel id -> list of streams (duplicates removed)
    for st in streams:
        ch, url = st.get("channel"), st.get("url")
        if not ch or not url:
            continue
        lst = by_channel.setdefault(ch, [])
        if any(x["url"] == url for x in lst):
            continue
        label = " · ".join(x for x in (st.get("quality"), st.get("title")) if x) or "Stream"
        lst.append({"url": url, "label": label, "feed": st.get("feed"),
                    "referrer": st.get("referrer") or "",
                    "user_agent": st.get("user_agent") or ""})

    logo_urls = pick_logos(logos)
    rows = []
    for c in channels:
        cid = c.get("id")
        sts = by_channel.get(cid)
        if not sts:
            continue
        langs = (feed_langs.get((cid, sts[0]["feed"])) or main_langs.get(cid)
                 or any_langs.get(cid) or [])
        code = str(c.get("country") or "")
        rows.append({
            "id": cid,
            "name": c.get("name", "?"),
            "categories": names(c.get("categories")),
            "languages": langs,
            "country": country_names.get(code, code),
            "nsfw": bool(c.get("is_nsfw")),
            "logo": logo_urls.get(cid, ""),
            "streams": sts,
        })
    rows.sort(key=lambda r: r["name"].lower())
    return rows


def load_favs():
    try:
        return set(json.loads(FAV_FILE.read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001
        return set()


def save_favs(favs):
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        FAV_FILE.write_text(json.dumps(sorted(favs), ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


class UpdateThread(QThread):
    done = Signal(list)
    failed = Signal(str)

    def run(self):
        try:
            channels = fetch_json(CHANNELS_URL)
            streams = fetch_json(STREAMS_URL)
            feeds = fetch_json(FEEDS_URL)
            lang_names = {x["code"]: x["name"] for x in fetch_json(LANGUAGES_URL)}
            try:
                country_names = {x["code"]: x["name"] for x in fetch_json(COUNTRIES_URL)}
            except Exception:  # noqa: BLE001
                country_names = {}
            try:
                logos = fetch_json(LOGOS_URL)
            except Exception:  # noqa: BLE001
                logos = []
            rows = merge(channels, streams, feeds, lang_names, country_names, logos)
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            DATA_FILE.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
            self.done.emit(rows)
        except Exception as e:  # noqa: BLE001
            self.failed.emit(str(e))


# ---------------------------------------------------------------- logos

def fetch_bytes(url):
    req = urllib.request.Request(url, headers={"User-Agent": "termv-gui"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.read()


class LogoLoader(QObject):
    """Loads channel logos lazily (only for visible rows) and caches them on disk."""
    loaded = Signal(str)
    got = Signal(str, bytes)  # downloaded data from a worker thread -> GUI thread
    MAX_ACTIVE = 6

    def __init__(self):
        super().__init__()
        self.got.connect(self.done)
        self.warned = False
        self.pix = {}
        self.failed = set()
        self.queue = []
        self.queued = set()
        self.active = 0
        LOGO_DIR.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def path(url):
        return LOGO_DIR / hashlib.sha1(url.encode()).hexdigest()

    @staticmethod
    def make_pixmap(data):
        src = QPixmap()
        if not data or not src.loadFromData(data) or src.isNull():
            return None
        src = src.scaled(ICON_W, ICON_H, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        canvas = QPixmap(ICON_W, ICON_H)
        canvas.fill(Qt.transparent)
        p = QPainter(canvas)
        p.drawPixmap((ICON_W - src.width()) // 2, (ICON_H - src.height()) // 2, src)
        p.end()
        return canvas

    def get(self, url):
        """QPixmap if ready, False if impossible to load, None if loading is pending."""
        if url in self.pix:
            return self.pix[url]
        if url in self.failed:
            return False
        p = self.path(url)
        if p.exists():
            pm = self.make_pixmap(p.read_bytes())
            if pm:
                self.pix[url] = pm
                return pm
            self.failed.add(url)
            return False
        if url not in self.queued:
            self.queued.add(url)
            self.queue.append(url)  # LIFO: the most recently shown rows load first
            self.pump()
        return None

    def pump(self):
        while self.active < self.MAX_ACTIVE and self.queue:
            url = self.queue.pop()
            self.active += 1
            threading.Thread(target=self.fetch, args=(url,), daemon=True).start()

    def fetch(self, url):
        """Runs in a worker thread: download with urllib (same as the channel list)."""
        try:
            data = fetch_bytes(url)
        except Exception as e:  # noqa: BLE001
            data = b""
            if not self.warned:
                self.warned = True
                print(f"termv-gui: logo download failed: {url}: {e}", file=sys.stderr)
        self.got.emit(url, data)

    def done(self, url, data):
        self.active -= 1
        self.queued.discard(url)
        pm = self.make_pixmap(data)
        if pm:
            try:
                self.path(url).write_bytes(data)
            except OSError:
                pass
            self.pix[url] = pm
            self.loaded.emit(url)
        else:
            self.failed.add(url)
        self.pump()


# ---------------------------------------------------------------- model

class ChannelModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.favs = load_favs()
        self.pending = {}
        self.blank = QPixmap(ICON_W, ICON_H)
        self.blank.fill(Qt.transparent)
        self.loader = LogoLoader()
        self.loader.loaded.connect(self.on_logo)

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.pending = {}
        self.endResetModel()

    def toggle_fav(self, row):
        cid = self.rows[row]["id"]
        if cid in self.favs:
            self.favs.discard(cid)
        else:
            self.favs.add(cid)
        save_favs(self.favs)
        i = self.index(row, STAR_COL)
        self.dataChanged.emit(i, i)

    def on_logo(self, url):
        for r in self.pending.pop(url, ()):
            i = self.index(r, NAME_COL)
            self.dataChanged.emit(i, i, [Qt.DecorationRole])

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal:
            if role == Qt.DisplayRole:
                return COLUMNS[section]
            if role == Qt.ToolTipRole and section == STAR_COL:
                return "Favorites"

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        r = self.rows[index.row()]
        col = index.column()
        fav = r["id"] in self.favs
        if role == Qt.DisplayRole:
            if col == STAR_COL:
                return "★" if fav else "☆"
            return [None, r["name"], ", ".join(r["categories"]),
                    ", ".join(r["languages"]), r["country"]][col]
        if role == Qt.DecorationRole and col == NAME_COL:
            if not r["logo"]:
                return self.blank
            pm = self.loader.get(r["logo"])
            if pm is None:
                self.pending.setdefault(r["logo"], set()).add(index.row())
                return self.blank
            return pm or self.blank
        if role == Qt.TextAlignmentRole and col == STAR_COL:
            return Qt.AlignCenter
        if role == Qt.ForegroundRole and col == STAR_COL and fav:
            return QColor("#e6a817")
        if role == Qt.ToolTipRole:
            if col == STAR_COL:
                return "Click to add/remove from favorites"
            return r["streams"][0]["url"]
        if role == Qt.UserRole:
            return r


class FilterProxy(QSortFilterProxyModel):
    def __init__(self):
        super().__init__()
        self.setSortCaseSensitivity(Qt.CaseInsensitive)
        self.text = ""
        self.category = ALL
        self.language = ALL
        self.country = ALL
        self.hide_nsfw = True
        self.fav_only = False

    def refresh(self):
        self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        model = self.sourceModel()
        r = model.rows[row]
        if self.hide_nsfw and r["nsfw"]:
            return False
        if self.fav_only and r["id"] not in model.favs:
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


# ---------------------------------------------------------------- window

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("TermV GUI")
        self.resize(950, 650) # (1150, 680)
        self.settings = QSettings("termv-gui", "termv-gui")
        self.players = []
        self.updater = None
        self.combo_cid = None

        self.model = ChannelModel()
        self.proxy = FilterProxy()
        self.proxy.setSourceModel(self.model)

        # --- top bar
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

        # --- table
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(NAME_COL, Qt.AscendingOrder)
        self.table.setIconSize(self.model.blank.size())
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setAlternatingRowColors(True)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(STAR_COL, QHeaderView.Fixed)
        self.table.setColumnWidth(STAR_COL, 42)
        h.setSectionResizeMode(NAME_COL, QHeaderView.Stretch)
        for i in (2, 3, 4):
            h.setSectionResizeMode(i, QHeaderView.ResizeToContents)

        # --- bottom bar
        self.fullscreen = QCheckBox("Fullscreen")
        self.fullscreen.setChecked(self.settings.value("fullscreen", False, bool))
        self.nsfw = QCheckBox("Hide 18+")
        self.nsfw.setChecked(self.settings.value("hide_nsfw", True, bool))
        self.favonly = QCheckBox("★ Favorites only")
        self.favonly.setChecked(self.settings.value("fav_only", False, bool))
        self.timeout = QSpinBox()
        self.timeout.setRange(3, 120)
        self.timeout.setSuffix(" s")
        self.timeout.setValue(self.settings.value("timeout", DEFAULT_TIMEOUT, int))
        self.timeout.setToolTip("Seconds to wait for a stream to start playing before trying the next one")
        self.stream_combo = QComboBox()
        self.stream_combo.setMinimumWidth(220)
        self.stream_combo.setEnabled(False)
        self.btn_play = QPushButton("▶ Play")
        self.btn_stop = QPushButton("■ Stop all")
        self.btn_update = QPushButton("⟳ Update list")
        self.count = QLabel()

        bottom = QHBoxLayout()
        bottom.addWidget(self.fullscreen)
        bottom.addWidget(self.nsfw)
        bottom.addWidget(self.favonly)
        bottom.addSpacing(12)
        bottom.addWidget(QLabel("Stream:"))
        bottom.addWidget(self.stream_combo)
        bottom.addSpacing(12)
        bottom.addWidget(QLabel("Timeout:"))
        bottom.addWidget(self.timeout)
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

        # --- signals
        self.search.textChanged.connect(self.on_filter)
        for cb in (self.cat, self.lang, self.country):
            cb.currentTextChanged.connect(self.on_filter)
        self.nsfw.toggled.connect(self.on_filter)
        self.favonly.toggled.connect(self.on_filter)
        self.table.clicked.connect(self.on_click)
        self.table.doubleClicked.connect(self.on_double_click)
        self.table.customContextMenuRequested.connect(self.context_menu)
        self.table.selectionModel().currentRowChanged.connect(lambda *_: self.refresh_streams())
        self.btn_play.clicked.connect(self.play_selected)
        self.btn_stop.clicked.connect(self.stop_all)
        self.btn_update.clicked.connect(self.update_lists)
        self.fullscreen.toggled.connect(lambda v: self.settings.setValue("fullscreen", v))
        self.timeout.valueChanged.connect(lambda v: self.settings.setValue("timeout", v))

        for key, fn in (("Ctrl+F", lambda: (self.search.setFocus(), self.search.selectAll())),
                        ("Return", self.play_selected), ("Enter", self.play_selected),
                        ("Ctrl+D", self.toggle_current_fav), ("F5", self.update_lists)):
            a = QAction(self)
            a.setShortcut(QKeySequence(key))
            a.triggered.connect(fn)
            self.addAction(a)

        if not shutil.which("mpv"):
            QMessageBox.warning(self, "mpv not found", "Please install mpv, otherwise playback will not work.")

        self.load_cache()

    # ---------- data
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
        self.combo_cid = None
        self.model.set_rows(rows)
        for cb, key in ((self.cat, "categories"), (self.lang, "languages")):
            self.fill_combo(cb, sorted({v for r in rows for v in r[key]}))
        self.fill_combo(self.country, sorted({r["country"] for r in rows if r["country"]}))
        self.on_filter()

    @staticmethod
    def fill_combo(cb, values):
        cb.blockSignals(True)
        current = cb.currentText()
        cb.clear()
        cb.addItem(ALL)
        cb.addItems(values)
        cb.setCurrentIndex(max(cb.findText(current), 0))
        cb.blockSignals(False)

    def on_filter(self, *_):
        p = self.proxy
        p.text = self.search.text().strip()
        p.category = self.cat.currentText()
        p.language = self.lang.currentText()
        p.country = self.country.currentText()
        p.hide_nsfw = self.nsfw.isChecked()
        p.fav_only = self.favonly.isChecked()
        self.settings.setValue("hide_nsfw", p.hide_nsfw)
        self.settings.setValue("fav_only", p.fav_only)
        p.refresh()
        self.update_count()
        if p.rowCount() and not self.table.currentIndex().isValid():
            self.table.selectRow(0)
        self.refresh_streams()

    def update_count(self):
        self.count.setText(f"Channels: {self.proxy.rowCount()}")

    # ---------- favorites
    def on_click(self, index):
        if index.column() == STAR_COL:
            self.toggle_fav_at(index)

    def toggle_fav_at(self, proxy_index):
        src = self.proxy.mapToSource(proxy_index)
        self.model.toggle_fav(src.row())
        self.proxy.refresh()
        self.update_count()

    def toggle_current_fav(self):
        idx = self.table.currentIndex()
        if idx.isValid():
            self.toggle_fav_at(idx)

    # ---------- streams
    def current_channel(self):
        idx = self.table.currentIndex()
        if not idx.isValid():
            return None
        return self.proxy.data(idx.siblingAtColumn(NAME_COL), Qt.UserRole)

    def refresh_streams(self):
        ch = self.current_channel()
        cid = ch["id"] if ch else None
        if cid == self.combo_cid:
            return
        self.combo_cid = cid
        self.stream_combo.clear()
        if ch:
            n = len(ch["streams"])
            for i, s in enumerate(ch["streams"]):
                self.stream_combo.addItem(f"{i + 1}/{n}  {s['label']}")
        self.stream_combo.setEnabled(bool(ch) and len(ch["streams"]) > 1)

    def selected_stream_index(self, ch):
        i = self.stream_combo.currentIndex()
        if self.combo_cid == ch["id"] and 0 <= i < len(ch["streams"]):
            return i
        return 0

    # ---------- playback
    def on_double_click(self, index):
        if index.column() != STAR_COL:
            self.play_selected()

    def play_selected(self):
        ch = self.current_channel()
        if ch:
            self.start_player(ch, self.selected_stream_index(ch))

    def start_player(self, ch, i):
        if not shutil.which("mpv"):
            QMessageBox.critical(self, "Error", "mpv is not installed")
            return
        st = ch["streams"][i]
        args = [st["url"], "--no-resume-playback", f"--force-media-title={ch['name']}",
                "--force-window=immediate", f"--network-timeout={self.timeout.value()}"]
        if st.get("referrer"):
            args.append(f"--referrer={st['referrer']}")
        if st.get("user_agent"):
            args.append(f"--user-agent={st['user_agent']}")
        extra = os.environ.get("TERMV_DEFAULT_MPV_FLAGS")
        if extra:
            args += extra.split()
        if self.fullscreen.isChecked():
            args.append("--fs")
        proc = QProcess(self)
        proc.ch, proc.idx, proc.stopped = ch, i, False
        proc.done, proc.started_ok, proc.timed_out = False, False, False
        proc.setProcessChannelMode(QProcess.MergedChannels)
        proc.readyReadStandardOutput.connect(lambda p=proc: self.on_player_output(p))
        proc.finished.connect(lambda code, status, p=proc: self.player_done(p, code, status))
        proc.start("mpv", args)
        self.players.append(proc)
        # watchdog: if mpv has not started playing in time, give up on this stream
        if not (extra and any(f in extra for f in QUIET_FLAGS)):
            QTimer.singleShot(self.timeout.value() * 1000, lambda p=proc: self.watchdog(p))
        n = len(ch["streams"])
        suffix = f" (stream {i + 1}/{n})" if n > 1 else ""
        self.statusBar().showMessage(f"Playing: {ch['name']}{suffix}")

    def on_player_output(self, proc):
        data = bytes(proc.readAllStandardOutput()).decode("utf-8", "ignore")
        if not proc.started_ok and STARTED_RE.search(data):
            proc.started_ok = True

    def watchdog(self, proc):
        if proc.done or proc.started_ok or proc.stopped:
            return
        proc.timed_out = True
        proc.kill()

    def player_done(self, proc, code, status):
        if proc in self.players:
            self.players.remove(proc)
        ch, idx, stopped, timed_out = proc.ch, proc.idx, proc.stopped, proc.timed_out
        proc.done = True
        proc.deleteLater()
        if stopped:
            return
        # mpv could not play the stream (exit code 2/3) or it did not start in time
        if timed_out or (status == QProcess.NormalExit and code in (2, 3)):
            n = len(ch["streams"])
            reason = "timed out" if timed_out else "failed"
            if idx + 1 < n:
                self.statusBar().showMessage(f"Stream {idx + 1} {reason}, trying backup {idx + 2}/{n}…")
                self.start_player(ch, idx + 1)
            else:
                self.statusBar().showMessage(f"Could not play: {ch['name']}")
        else:
            self.statusBar().showMessage("Playback finished", 3000)

    def stop_all(self):
        for p in list(self.players):
            p.stopped = True
            p.terminate()

    # ---------- context menu
    def context_menu(self, pos):
        idx = self.table.indexAt(pos)
        if idx.isValid():
            self.table.setCurrentIndex(idx)
        ch = self.current_channel()
        if not ch:
            return
        m = QMenu(self)
        m.addAction("▶ Play", self.play_selected)
        if len(ch["streams"]) > 1:
            sub = m.addMenu("Play stream")
            for i, s in enumerate(ch["streams"]):
                sub.addAction(f"{i + 1}. {s['label']}",
                              lambda _=False, i=i: self.start_player(ch, i))
        fav = ch["id"] in self.model.favs
        m.addAction("☆ Remove from favorites" if fav else "★ Add to favorites",
                    self.toggle_current_fav)
        m.addAction("Copy stream URL",
                    lambda _=False: QApplication.clipboard().setText(
                        ch["streams"][self.selected_stream_index(ch)]["url"]))
        m.exec(self.table.viewport().mapToGlobal(pos))

    def closeEvent(self, e):
        self.stop_all()
        for p in self.players:
            p.waitForFinished(1000)
        super().closeEvent(e)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("termv-gui")
    app.setDesktopFileName("termv-gui")  # links the window to termv-gui.desktop (Wayland)
    icon = QIcon.fromTheme("termv-gui")
    if icon.isNull():
        icon = QIcon(str(Path(__file__).resolve().parent / "termv-gui.png"))
    app.setWindowIcon(icon)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
