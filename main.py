from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QThread, Signal, Qt
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QLineEdit, QPushButton, QComboBox, QTabWidget, QTreeWidget,
    QTreeWidgetItem, QTableWidget, QTableWidgetItem, QFileDialog, QMessageBox,
    QProgressBar, QGroupBox, QFormLayout, QHeaderView, QAbstractItemView,
    QPlainTextEdit, QCheckBox
)

try:
    import psutil
except Exception:
    psutil = None

APP_NAME = "Media Studio 2.0"
APP_DIR_NAME = "MediaStudio2"
VIDEO_FORMATS = ["MP4", "MKV", "WebM"]
AUDIO_FORMATS = ["MP3", "M4A", "WAV", "FLAC", "OPUS"]


def resource_path(name: str) -> str:
    root = getattr(sys, "_MEIPASS", str(Path(__file__).resolve().parent))
    return str(Path(root) / name)


def app_data_dir() -> Path:
    root = Path(os.environ.get("LOCALAPPDATA", Path.home())) / APP_DIR_NAME
    root.mkdir(parents=True, exist_ok=True)
    return root


def ffmpeg_path() -> str:
    """Return a real FFmpeg executable path (PyInstaller one-file safe)."""
    bundled = Path(resource_path("ffmpeg.exe"))
    if bundled.is_file():
        return str(bundled)
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        candidate = Path(imageio_ffmpeg.get_ffmpeg_exe())
        if candidate.is_file():
            return str(candidate)
    except Exception:
        pass
    raise FileNotFoundError(
        "FFmpeg executable nahi mila. Is build mein ffmpeg.exe bundle nahi hua."
    )


def configure_runtime() -> None:
    """Expose bundled helper executables from the PyInstaller extraction folder."""
    root = Path(getattr(sys, "_MEIPASS", str(Path(__file__).resolve().parent)))
    deno = root / "deno.exe"
    ffmpeg = root / "ffmpeg.exe"
    if deno.is_file():
        os.environ["PATH"] = str(root) + os.pathsep + os.environ.get("PATH", "")
        os.environ["YT_DLP_JS_RUNTIMES"] = "deno"
    if ffmpeg.is_file():
        os.environ["PATH"] = str(root) + os.pathsep + os.environ.get("PATH", "")


class Database:
    def __init__(self):
        self.path = app_data_dir() / "media_studio.db"
        self.lock = threading.RLock()
        self._init()

    def connect(self):
        con = sqlite3.connect(self.path, timeout=30)
        con.row_factory = sqlite3.Row
        return con

    def _init(self):
        with self.lock, self.connect() as con:
            con.execute("""CREATE TABLE IF NOT EXISTS tasks(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL, title TEXT NOT NULL, payload TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'Waiting', progress REAL DEFAULT 0,
                detail TEXT DEFAULT '', created TEXT DEFAULT CURRENT_TIMESTAMP,
                updated TEXT DEFAULT CURRENT_TIMESTAMP)""")
            con.execute("""CREATE TABLE IF NOT EXISTS settings(
                key TEXT PRIMARY KEY, value TEXT NOT NULL)""")
            # A task interrupted by closing Windows/app is safely returned to queue.
            con.execute("""UPDATE tasks SET status='Waiting', detail='Restored after restart',
                updated=CURRENT_TIMESTAMP WHERE status IN ('Downloading','Converting','Pausing')""")

    def setting(self, key, default=""):
        with self.lock, self.connect() as con:
            row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key, value):
        with self.lock, self.connect() as con:
            con.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, str(value)))

    def add_task(self, kind, title, payload):
        with self.lock, self.connect() as con:
            cur = con.execute("INSERT INTO tasks(kind,title,payload,status) VALUES(?,?,?,'Waiting')",
                              (kind, title, json.dumps(payload, ensure_ascii=False)))
            return cur.lastrowid

    def tasks(self, history=False):
        with self.lock, self.connect() as con:
            if history:
                rows = con.execute("SELECT * FROM tasks WHERE status IN ('Completed','Failed','Cancelled') ORDER BY id DESC LIMIT 500").fetchall()
            else:
                rows = con.execute("SELECT * FROM tasks WHERE status NOT IN ('Completed','Failed','Cancelled') ORDER BY id").fetchall()
            return [dict(r) for r in rows]

    def next_task(self):
        with self.lock, self.connect() as con:
            row = con.execute("SELECT * FROM tasks WHERE status='Waiting' ORDER BY id LIMIT 1").fetchone()
            return dict(row) if row else None

    def update(self, task_id, **fields):
        allowed = {"status", "progress", "detail"}
        fields = {k: v for k, v in fields.items() if k in allowed}
        if not fields:
            return
        fields["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        sql = ", ".join(f"{k}=?" for k in fields)
        with self.lock, self.connect() as con:
            con.execute(f"UPDATE tasks SET {sql} WHERE id=?", (*fields.values(), task_id))

    def remove_waiting(self, task_id):
        with self.lock, self.connect() as con:
            con.execute("DELETE FROM tasks WHERE id=? AND status='Waiting'", (task_id,))

    def clear_finished(self):
        with self.lock, self.connect() as con:
            con.execute("DELETE FROM tasks WHERE status IN ('Completed','Failed','Cancelled')")


class PlaylistFetchWorker(QThread):
    finished_data = Signal(list)
    failed = Signal(str)
    note = Signal(str)

    def __init__(self, urls: list[str]):
        super().__init__()
        self.urls = urls

    def run(self):
        try:
            import yt_dlp
            all_items = []
            opts = {
                "quiet": True, "no_warnings": True, "skip_download": True,
                "extract_flat": "in_playlist", "ignoreerrors": True,
                "noplaylist": False,
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                for url in self.urls:
                    info = ydl.extract_info(url, download=False)
                    if not info:
                        self.note.emit(f"Could not read: {url}")
                        continue
                    entries = info.get("entries")
                    if entries is None:
                        entries = [info]
                    for entry in entries:
                        if not entry:
                            continue
                        video_id = entry.get("id")
                        video_url = entry.get("webpage_url") or entry.get("url")
                        if video_url and not str(video_url).startswith(("http://", "https://")):
                            video_url = f"https://www.youtube.com/watch?v={video_id}" if video_id else None
                        if not video_url and video_id:
                            video_url = f"https://www.youtube.com/watch?v={video_id}"
                        if not video_url:
                            continue
                        all_items.append({
                            "title": entry.get("title") or f"Video {video_id or ''}",
                            "url": video_url,
                            "duration": entry.get("duration") or 0,
                            "id": video_id or "",
                            "playlist": info.get("title") or url,
                        })
            self.finished_data.emit(all_items)
        except Exception as e:
            self.failed.emit(str(e))


class TaskWorker(QThread):
    changed = Signal()
    progress = Signal(int, float, str)
    log = Signal(str)
    idle = Signal()

    def __init__(self, db: Database):
        super().__init__()
        self.db = db
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.current_process = None
        self.current_task_id = None
        self._proc_lock = threading.RLock()

    def pause(self):
        self.pause_event.set()
        with self._proc_lock:
            proc = self.current_process
            if proc and psutil:
                try:
                    psutil.Process(proc.pid).suspend()
                except Exception:
                    pass

    def resume(self):
        self.pause_event.clear()
        with self._proc_lock:
            proc = self.current_process
            if proc and psutil:
                try:
                    psutil.Process(proc.pid).resume()
                except Exception:
                    pass

    def cancel_current(self):
        self.stop_event.set()
        with self._proc_lock:
            proc = self.current_process
            if proc:
                try:
                    proc.terminate()
                except Exception:
                    pass

    def run(self):
        while not self.isInterruptionRequested():
            task = self.db.next_task()
            if not task:
                self.idle.emit()
                return
            self.current_task_id = task["id"]
            self.stop_event.clear()
            self.pause_event.clear()
            try:
                self.db.update(task["id"], status="Downloading" if task["kind"] == "download" else "Converting",
                               progress=0, detail="Starting")
                self.changed.emit()
                payload = json.loads(task["payload"])
                if task["kind"] == "download":
                    self._download(task, payload)
                else:
                    self._convert(task, payload)
                if self.stop_event.is_set():
                    self.db.update(task["id"], status="Cancelled", detail="Cancelled by user")
                else:
                    self.db.update(task["id"], status="Completed", progress=100, detail="Completed")
            except Exception as e:
                if self.stop_event.is_set():
                    self.db.update(task["id"], status="Cancelled", detail="Cancelled by user")
                else:
                    self.db.update(task["id"], status="Failed", detail=str(e)[:500])
                    self.log.emit(f"Task {task['id']} failed: {e}")
            finally:
                with self._proc_lock:
                    self.current_process = None
                self.current_task_id = None
                self.changed.emit()
        self.idle.emit()

    def _wait_if_paused(self):
        while self.pause_event.is_set() and not self.stop_event.is_set():
            time.sleep(0.2)
        if self.stop_event.is_set():
            raise RuntimeError("Cancelled")

    def _download(self, task, p):
        import yt_dlp
        out_dir = Path(p["folder"])
        out_dir.mkdir(parents=True, exist_ok=True)
        mode = p.get("mode", "video")
        height = p.get("height", "best")
        if mode == "audio":
            fmt = "bestaudio/best"
        elif height == "best":
            fmt = "bestvideo*+bestaudio/best"
        else:
            fmt = f"bestvideo[height<={height}]+bestaudio/best[height<={height}]"
        opts = {
            "format": fmt,
            "outtmpl": str(out_dir / "%(title).180B [%(id)s].%(ext)s"),
            "noplaylist": True,
            "continuedl": True,
            "nopart": False,
            "retries": 5,
            "fragment_retries": 5,
            "concurrent_fragment_downloads": 1,
            "windowsfilenames": True,
            "quiet": True,
            "no_warnings": False,
            "ffmpeg_location": ffmpeg_path(),
            "progress_hooks": [self._download_hook(task["id"])],
            "postprocessor_hooks": [],
        }
        deno = Path(resource_path("deno.exe"))
        if deno.is_file():
            opts["js_runtimes"] = {"deno": {"path": str(deno)}}
        if p.get("use_browser_cookies"):
            # Uses the user's existing local browser session; no cookie file is exported.
            opts["cookiesfrombrowser"] = (p.get("cookie_browser", "chrome"),)
        if mode == "audio":
            opts["postprocessors"] = [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": p.get("audio_format", "mp3").lower(),
                "preferredquality": p.get("bitrate", "192"),
            }]
        else:
            opts["merge_output_format"] = p.get("video_format", "mp4").lower()
        if p.get("cookies"):
            opts["cookiefile"] = p["cookies"]
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([p["url"]])

    def _download_hook(self, task_id):
        def hook(d):
            self._wait_if_paused()
            if d.get("status") == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                done = d.get("downloaded_bytes") or 0
                pct = (done / total * 100) if total else 0
                speed = d.get("speed") or 0
                eta = d.get("eta")
                detail = f"{speed/1024/1024:.2f} MB/s" if speed else "Downloading"
                if eta is not None:
                    detail += f" · ETA {eta}s"
                self.db.update(task_id, progress=pct, detail=detail)
                self.progress.emit(task_id, pct, detail)
                self.changed.emit()
            elif d.get("status") == "finished":
                self.db.update(task_id, progress=99, detail="Merging / processing")
                self.progress.emit(task_id, 99, "Merging / processing")
        return hook

    def _convert(self, task, p):
        src = Path(p["source"])
        out = Path(p["output"])
        out.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg = ffmpeg_path()
        mode = p["mode"]
        fmt = p["format"].lower()
        cmd = [ffmpeg, "-hide_banner", "-y", "-i", str(src)]
        if mode == "video":
            if fmt == "mp4":
                cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(p.get("quality", "23")), "-c:a", "aac", "-b:a", "192k"]
            elif fmt == "mkv":
                cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(p.get("quality", "23")), "-c:a", "aac"]
            else:
                cmd += ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "5", "-crf", "32", "-b:v", "0", "-c:a", "libopus"]
        else:
            cmd += ["-vn"]
            if fmt == "mp3":
                cmd += ["-c:a", "libmp3lame", "-b:a", f"{p.get('bitrate','192')}k"]
            elif fmt == "m4a":
                cmd += ["-c:a", "aac", "-b:a", f"{p.get('bitrate','192')}k"]
            elif fmt == "wav":
                cmd += ["-c:a", "pcm_s16le"]
            elif fmt == "flac":
                cmd += ["-c:a", "flac"]
            elif fmt == "opus":
                cmd += ["-c:a", "libopus", "-b:a", f"{p.get('bitrate','160')}k"]
        cmd += ["-progress", "pipe:1", "-nostats", str(out)]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace",
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        with self._proc_lock:
            self.current_process = proc
        try:
            while proc.poll() is None:
                if self.stop_event.is_set():
                    proc.terminate()
                    raise RuntimeError("Cancelled")
                if self.pause_event.is_set() and psutil:
                    try:
                        psutil.Process(proc.pid).suspend()
                    except Exception:
                        pass
                elif psutil:
                    try:
                        psutil.Process(proc.pid).resume()
                    except Exception:
                        pass
                line = proc.stdout.readline() if proc.stdout else ""
                if line.startswith("out_time_ms="):
                    try:
                        ms = int(line.split("=", 1)[1].strip())
                        # A duration estimate is not always available; show activity without inventing a percentage.
                        self.db.update(task["id"], detail=f"Converting · {ms/1000000:.1f}s processed")
                        self.changed.emit()
                    except Exception:
                        pass
                time.sleep(0.03)
            stderr = proc.stderr.read() if proc.stderr else ""
            if proc.returncode != 0:
                raise RuntimeError(stderr[-1200:] or f"FFmpeg exited with code {proc.returncode}")
        finally:
            with self._proc_lock:
                self.current_process = None


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        configure_runtime()
        self.db = Database()
        self.worker = None
        self.fetch_worker = None
        self.preview_items = []
        self.setWindowTitle(APP_NAME)
        self.resize(1120, 760)
        self.setMinimumSize(900, 620)
        self._build_ui()
        self.refresh_all()
        self.log("Media Studio 2.0 ready. Only one task runs at a time.")
        try:
            self.log(f"FFmpeg resolved: {ffmpeg_path()}")
        except Exception as exc:
            self.log(f"FFmpeg unavailable: {exc}")
        deno = Path(resource_path("deno.exe"))
        self.log(f"Deno bundled: {deno.is_file()}")

    def _build_ui(self):
        self.setStyleSheet("""
            QWidget { background:#171a21; color:#e7eaf0; font-size:13px; }
            QLineEdit, QComboBox, QPlainTextEdit, QTreeWidget, QTableWidget {
                background:#222733; border:1px solid #394253; border-radius:6px; padding:7px;
                selection-background-color:#315eaa;
            }
            QPushButton { background:#30394a; border:1px solid #46536a; border-radius:6px; padding:8px 13px; }
            QPushButton:hover { background:#3b4960; }
            QPushButton:disabled { color:#777; background:#252a33; }
            QPushButton#primary { background:#3978e8; border-color:#3978e8; font-weight:bold; }
            QTabWidget::pane { border:1px solid #333b49; border-radius:7px; }
            QTabBar::tab { background:#222733; padding:10px 18px; margin-right:3px; }
            QTabBar::tab:selected { background:#3978e8; }
            QHeaderView::section { background:#252c38; padding:7px; border:0; }
            QGroupBox { border:1px solid #394253; border-radius:7px; margin-top:10px; padding:10px; }
            QGroupBox::title { subcontrol-origin:margin; left:10px; padding:0 5px; }
            QProgressBar { border:1px solid #394253; border-radius:5px; text-align:center; background:#222733; }
            QProgressBar::chunk { background:#3978e8; border-radius:4px; }
        """)
        root = QWidget()
        layout = QVBoxLayout(root)
        heading = QHBoxLayout()
        title = QLabel("Media Studio 2.0")
        title.setStyleSheet("font-size:22px;font-weight:700;color:#ffffff;")
        self.status_label = QLabel("Idle · 0 active tasks")
        self.status_label.setStyleSheet("color:#9ba8bd;")
        heading.addWidget(title)
        heading.addStretch()
        heading.addWidget(self.status_label)
        layout.addLayout(heading)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._download_tab(), "Download")
        self.tabs.addTab(self._queue_tab(), "Queue")
        self.tabs.addTab(self._convert_tab(), "Convert")
        self.tabs.addTab(self._history_tab(), "History")
        self.tabs.addTab(self._settings_tab(), "Settings")
        layout.addWidget(self.tabs)
        self.setCentralWidget(root)

    def _download_tab(self):
        w = QWidget(); l = QVBoxLayout(w)
        box = QGroupBox("YouTube links")
        bl = QVBoxLayout(box)
        self.urls = QPlainTextEdit()
        self.urls.setPlaceholderText("Paste one or more video / playlist URLs (one URL per line)")
        self.urls.setMaximumHeight(85)
        bl.addWidget(self.urls)
        row = QHBoxLayout()
        self.fetch_btn = QPushButton("Fetch playlist / video")
        self.fetch_btn.setObjectName("primary")
        self.fetch_btn.clicked.connect(self.fetch_urls)
        row.addWidget(self.fetch_btn)
        self.fetch_status = QLabel("Add one or more URLs, then fetch their entries.")
        row.addWidget(self.fetch_status, 1)
        bl.addLayout(row)
        l.addWidget(box)
        opts = QGroupBox("Download options")
        grid = QGridLayout(opts)
        self.mode = QComboBox(); self.mode.addItems(["Video", "Audio"])
        self.quality = QComboBox(); self.quality.addItems(["Best available", "144p", "240p", "360p", "480p", "720p", "1080p", "1440p", "2160p"])
        self.vformat = QComboBox(); self.vformat.addItems(["MP4", "MKV"])
        self.aformat = QComboBox(); self.aformat.addItems(["MP3", "M4A", "WAV", "FLAC", "OPUS"])
        self.bitrate = QComboBox(); self.bitrate.addItems(["128", "192", "256", "320"])
        self.folder = QLineEdit(self.db.setting("download_folder", str(Path.home() / "Downloads" / "Media Studio")))
        browse = QPushButton("Browse"); browse.clicked.connect(lambda: self.choose_folder(self.folder))
        grid.addWidget(QLabel("Type"),0,0); grid.addWidget(self.mode,0,1)
        grid.addWidget(QLabel("Video quality"),0,2); grid.addWidget(self.quality,0,3)
        grid.addWidget(QLabel("Video format"),1,0); grid.addWidget(self.vformat,1,1)
        grid.addWidget(QLabel("Audio format"),1,2); grid.addWidget(self.aformat,1,3)
        grid.addWidget(QLabel("Audio bitrate (kbps)"),2,0); grid.addWidget(self.bitrate,2,1)
        grid.addWidget(QLabel("Save to"),3,0); grid.addWidget(self.folder,3,1,1,2); grid.addWidget(browse,3,3)
        l.addWidget(opts)
        self.preview = QTreeWidget()
        self.preview.setHeaderLabels(["Select", "Title", "Playlist / Source", "Duration"])
        self.preview.setColumnWidth(0, 65); self.preview.setColumnWidth(1, 480)
        self.preview.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        l.addWidget(self.preview, 1)
        row = QHBoxLayout()
        all_btn = QPushButton("Select all"); all_btn.clicked.connect(lambda: self.set_preview_checks(True))
        none_btn = QPushButton("Select none"); none_btn.clicked.connect(lambda: self.set_preview_checks(False))
        self.add_selected_btn = QPushButton("Add selected to queue"); self.add_selected_btn.setObjectName("primary")
        self.add_selected_btn.clicked.connect(self.add_selected_downloads)
        row.addWidget(all_btn); row.addWidget(none_btn); row.addStretch(); row.addWidget(self.add_selected_btn)
        l.addLayout(row)
        return w

    def _queue_tab(self):
        w = QWidget(); l = QVBoxLayout(w)
        row = QHBoxLayout()
        self.pause_btn = QPushButton("Pause"); self.pause_btn.clicked.connect(self.pause_worker)
        self.resume_btn = QPushButton("Resume"); self.resume_btn.clicked.connect(self.resume_worker)
        self.cancel_btn = QPushButton("Cancel current"); self.cancel_btn.clicked.connect(self.cancel_worker)
        self.start_btn = QPushButton("Start / Resume queue"); self.start_btn.setObjectName("primary"); self.start_btn.clicked.connect(self.start_worker)
        self.remove_btn = QPushButton("Remove selected waiting"); self.remove_btn.clicked.connect(self.remove_selected_tasks)
        row.addWidget(self.start_btn); row.addWidget(self.pause_btn); row.addWidget(self.resume_btn); row.addWidget(self.cancel_btn); row.addStretch(); row.addWidget(self.remove_btn)
        l.addLayout(row)
        self.queue_table = QTableWidget(0,6)
        self.queue_table.setHorizontalHeaderLabels(["ID","Type","Task","Status","Progress","Details"])
        self.queue_table.horizontalHeader().setSectionResizeMode(2,QHeaderView.ResizeMode.Stretch)
        self.queue_table.horizontalHeader().setSectionResizeMode(5,QHeaderView.ResizeMode.Stretch)
        self.queue_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.queue_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        l.addWidget(self.queue_table)
        self.global_progress = QProgressBar(); self.global_progress.setRange(0,100); self.global_progress.setValue(0)
        l.addWidget(self.global_progress)
        return w

    def _convert_tab(self):
        w = QWidget(); l = QVBoxLayout(w)
        row = QHBoxLayout()
        self.convert_files = QLineEdit()
        self.convert_files.setPlaceholderText("Choose one or more audio/video files")
        choose = QPushButton("Browse files"); choose.clicked.connect(self.choose_convert_files)
        row.addWidget(self.convert_files,1); row.addWidget(choose)
        l.addLayout(row)
        opts = QGroupBox("Conversion output")
        form = QGridLayout(opts)
        self.convert_mode = QComboBox(); self.convert_mode.addItems(["Video", "Audio"])
        self.convert_format = QComboBox(); self.convert_format.addItems(VIDEO_FORMATS)
        self.convert_bitrate = QComboBox(); self.convert_bitrate.addItems(["128","160","192","256","320"])
        self.convert_quality = QComboBox(); self.convert_quality.addItems(["18","20","23","26","28"])
        self.convert_folder = QLineEdit(self.db.setting("convert_folder", str(Path.home() / "Videos" / "Converted")))
        cbrowse = QPushButton("Browse"); cbrowse.clicked.connect(lambda: self.choose_folder(self.convert_folder))
        form.addWidget(QLabel("Output type"),0,0); form.addWidget(self.convert_mode,0,1)
        form.addWidget(QLabel("Format"),0,2); form.addWidget(self.convert_format,0,3)
        form.addWidget(QLabel("Audio bitrate"),1,0); form.addWidget(self.convert_bitrate,1,1)
        form.addWidget(QLabel("Video quality (CRF)"),1,2); form.addWidget(self.convert_quality,1,3)
        form.addWidget(QLabel("Output folder"),2,0); form.addWidget(self.convert_folder,2,1,1,2); form.addWidget(cbrowse,2,3)
        self.convert_mode.currentTextChanged.connect(self.update_convert_formats)
        l.addWidget(opts)
        self.convert_list = QTreeWidget(); self.convert_list.setHeaderLabels(["File","Type","Output"])
        self.convert_list.header().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
        l.addWidget(self.convert_list,1)
        btnrow = QHBoxLayout()
        self.add_convert_btn = QPushButton("Add conversion tasks to queue"); self.add_convert_btn.setObjectName("primary")
        self.add_convert_btn.clicked.connect(self.add_conversion_tasks)
        btnrow.addStretch(); btnrow.addWidget(self.add_convert_btn)
        l.addLayout(btnrow)
        return w

    def _history_tab(self):
        w=QWidget(); l=QVBoxLayout(w)
        row=QHBoxLayout()
        refresh=QPushButton("Refresh"); refresh.clicked.connect(self.refresh_history)
        clear=QPushButton("Clear history"); clear.clicked.connect(self.clear_history)
        row.addWidget(refresh); row.addStretch(); row.addWidget(clear); l.addLayout(row)
        self.history_table=QTableWidget(0,5)
        self.history_table.setHorizontalHeaderLabels(["ID","Type","Task","Result","Date"])
        self.history_table.horizontalHeader().setSectionResizeMode(2,QHeaderView.ResizeMode.Stretch)
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        l.addWidget(self.history_table)
        return w

    def _settings_tab(self):
        w=QWidget(); l=QVBoxLayout(w)
        info=QGroupBox("Application")
        form=QFormLayout(info)
        self.settings_download=QLineEdit(self.db.setting("download_folder",str(Path.home()/"Downloads"/"Media Studio")))
        self.settings_convert=QLineEdit(self.db.setting("convert_folder",str(Path.home()/"Videos"/"Converted")))
        b1=QPushButton("Browse"); b1.clicked.connect(lambda:self.choose_folder(self.settings_download))
        b2=QPushButton("Browse"); b2.clicked.connect(lambda:self.choose_folder(self.settings_convert))
        r1=QHBoxLayout(); r1.addWidget(self.settings_download); r1.addWidget(b1)
        r2=QHBoxLayout(); r2.addWidget(self.settings_convert); r2.addWidget(b2)
        form.addRow("Default download folder",r1); form.addRow("Default conversion folder",r2)
        self.use_browser_cookies = QCheckBox("Use my browser's YouTube sign-in session (Chrome)")
        self.use_browser_cookies.setChecked(self.db.setting("use_browser_cookies", "0") == "1")
        form.addRow("YouTube authentication", self.use_browser_cookies)
        l.addWidget(info)
        note=QLabel("CPU-friendly operation: the application processes only one download or conversion task at a time. Video conversion uses FFmpeg CPU encoding.")
        note.setWordWrap(True); note.setStyleSheet("color:#aab5c7;padding:8px;")
        l.addWidget(note)
        save=QPushButton("Save settings"); save.setObjectName("primary"); save.clicked.connect(self.save_settings)
        l.addWidget(save); l.addStretch()
        return w

    def update_convert_formats(self, mode):
        self.convert_format.clear()
        self.convert_format.addItems(VIDEO_FORMATS if mode=="Video" else AUDIO_FORMATS)

    def choose_folder(self, line_edit):
        path=QFileDialog.getExistingDirectory(self,"Select folder",line_edit.text() or str(Path.home()))
        if path: line_edit.setText(path)

    def choose_convert_files(self):
        files,_=QFileDialog.getOpenFileNames(self,"Select media files",str(Path.home()),
                    "Media files (*.mp4 *.mkv *.webm *.mov *.avi *.mp3 *.m4a *.wav *.flac *.opus);;All files (*.*)")
        if files:
            self.convert_files.setText(" | ".join(files))
            self.convert_list.clear()
            for f in files:
                item=QTreeWidgetItem([Path(f).name, "Audio" if Path(f).suffix.lower() in [".mp3",".m4a",".wav",".flac",".opus"] else "Video", "Pending"])
                item.setData(0,Qt.ItemDataRole.UserRole,f)
                self.convert_list.addTopLevelItem(item)

    def fetch_urls(self):
        urls=[x.strip() for x in self.urls.toPlainText().splitlines() if x.strip()]
        if not urls:
            QMessageBox.warning(self,"Missing URL","Paste at least one video or playlist URL.")
            return
        self.fetch_btn.setEnabled(False); self.fetch_status.setText("Fetching playlist information...")
        self.fetch_worker=PlaylistFetchWorker(urls)
        self.fetch_worker.finished_data.connect(self.on_fetched)
        self.fetch_worker.failed.connect(self.on_fetch_failed)
        self.fetch_worker.note.connect(self.log)
        self.fetch_worker.start()

    def on_fetched(self, items):
        self.fetch_btn.setEnabled(True)
        self.preview.clear(); self.preview_items=items
        for data in items:
            dur=int(data.get("duration") or 0)
            duration=f"{dur//60:02d}:{dur%60:02d}" if dur else "—"
            item=QTreeWidgetItem(["",data["title"],data.get("playlist",""),duration])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0,Qt.CheckState.Checked)
            item.setData(0,Qt.ItemDataRole.UserRole,data)
            self.preview.addTopLevelItem(item)
        self.fetch_status.setText(f"{len(items)} item(s) fetched. Select videos and add to queue.")
        self.log(f"Fetched {len(items)} media item(s).")

    def on_fetch_failed(self, error):
        self.fetch_btn.setEnabled(True); self.fetch_status.setText("Fetch failed.")
        QMessageBox.warning(self,"Fetch error",error[:1500])

    def set_preview_checks(self, checked):
        for i in range(self.preview.topLevelItemCount()):
            self.preview.topLevelItem(i).setCheckState(0,Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def add_selected_downloads(self):
        selected=[]
        for i in range(self.preview.topLevelItemCount()):
            item=self.preview.topLevelItem(i)
            if item.checkState(0)==Qt.CheckState.Checked:
                selected.append(item.data(0,Qt.ItemDataRole.UserRole))
        if not selected:
            QMessageBox.information(self,"Nothing selected","Select at least one video.")
            return
        folder=self.folder.text().strip()
        if not folder:
            QMessageBox.warning(self,"Folder required","Select a download folder.")
            return
        self.db.set_setting("download_folder",folder)
        for d in selected:
            payload={"url":d["url"],"folder":folder,"mode":self.mode.currentText().lower(),
                     "height":"best" if self.quality.currentIndex()==0 else self.quality.currentText().replace("p",""),
                     "video_format":self.vformat.currentText(),"audio_format":self.aformat.currentText().lower(),
                     "bitrate":self.bitrate.currentText(),
                     "use_browser_cookies":self.db.setting("use_browser_cookies", "0") == "1",
                     "cookie_browser":"chrome"}
            self.db.add_task("download",d["title"],payload)
        self.refresh_all(); self.tabs.setCurrentIndex(1); self.start_worker()

    def add_conversion_tasks(self):
        files=[]
        for i in range(self.convert_list.topLevelItemCount()):
            files.append(self.convert_list.topLevelItem(i).data(0,Qt.ItemDataRole.UserRole))
        if not files:
            QMessageBox.information(self,"No files","Choose media files first.")
            return
        folder=Path(self.convert_folder.text().strip() or str(Path.home()/"Videos"/"Converted"))
        folder.mkdir(parents=True,exist_ok=True)
        mode=self.convert_mode.currentText().lower()
        fmt=self.convert_format.currentText().lower()
        for src in files:
            source=Path(src)
            output=folder/(source.stem+"_converted."+fmt)
            payload={"source":str(source),"output":str(output),"mode":mode,"format":fmt,
                     "bitrate":self.convert_bitrate.currentText(),"quality":self.convert_quality.currentText()}
            self.db.add_task("convert",f"{source.name} → {output.name}",payload)
        self.db.set_setting("convert_folder",str(folder))
        self.refresh_all(); self.tabs.setCurrentIndex(1); self.start_worker()

    def start_worker(self):
        if self.worker and self.worker.isRunning():
            return
        if not self.db.next_task():
            self.refresh_all(); return
        self.worker=TaskWorker(self.db)
        self.worker.changed.connect(self.refresh_all)
        self.worker.progress.connect(self.on_progress)
        self.worker.log.connect(self.log)
        self.worker.idle.connect(self.on_worker_idle)
        self.worker.start()
        self.status_label.setText("Processing · 1 active task")

    def on_worker_idle(self):
        self.status_label.setText("Idle · 0 active tasks")
        self.refresh_all()

    def pause_worker(self):
        if self.worker and self.worker.isRunning():
            self.worker.pause(); self.status_label.setText("Paused · 1 task held")

    def resume_worker(self):
        if self.worker and self.worker.isRunning():
            self.worker.resume(); self.status_label.setText("Processing · 1 active task")
        else:
            self.start_worker()

    def cancel_worker(self):
        if self.worker and self.worker.isRunning():
            self.worker.cancel_current()

    def on_progress(self, task_id, pct, detail):
        self.global_progress.setValue(max(0,min(100,int(pct))))

    def remove_selected_tasks(self):
        rows=sorted({i.row() for i in self.queue_table.selectedIndexes()},reverse=True)
        for r in rows:
            try:
                task_id=int(self.queue_table.item(r,0).text())
                self.db.remove_waiting(task_id)
            except Exception:
                pass
        self.refresh_all()

    def refresh_queue(self):
        tasks=self.db.tasks(False)
        self.queue_table.setRowCount(len(tasks))
        for r,t in enumerate(tasks):
            vals=[t["id"],t["kind"].title(),t["title"],t["status"],f'{t["progress"]:.0f}%',t["detail"]]
            for c,v in enumerate(vals):
                self.queue_table.setItem(r,c,QTableWidgetItem(str(v)))
        active=sum(1 for t in tasks if t["status"] in ("Downloading","Converting"))
        self.status_label.setText(f"{'Processing' if active else 'Idle'} · {active} active task(s)")
        self.global_progress.setValue(int(next((t["progress"] for t in tasks if t["status"] in ("Downloading","Converting")),0)))

    def refresh_history(self):
        rows=self.db.tasks(True)
        self.history_table.setRowCount(len(rows))
        for r,t in enumerate(rows):
            vals=[t["id"],t["kind"].title(),t["title"],t["status"],t["updated"]]
            for c,v in enumerate(vals):
                self.history_table.setItem(r,c,QTableWidgetItem(str(v)))

    def refresh_all(self):
        self.refresh_queue()
        self.refresh_history()

    def clear_history(self):
        if QMessageBox.question(self,"Clear history","Delete completed, failed and cancelled task records?") == QMessageBox.StandardButton.Yes:
            self.db.clear_finished(); self.refresh_all()

    def save_settings(self):
        self.db.set_setting("download_folder",self.settings_download.text().strip())
        self.db.set_setting("convert_folder",self.settings_convert.text().strip())
        self.db.set_setting("use_browser_cookies", "1" if self.use_browser_cookies.isChecked() else "0")
        self.folder.setText(self.settings_download.text().strip())
        self.convert_folder.setText(self.settings_convert.text().strip())
        QMessageBox.information(self,"Settings","Settings saved.")

    def log(self, message):
        # Keep a concise diagnostic trail in the local application data folder.
        try:
            with open(app_data_dir()/"media_studio.log","a",encoding="utf-8") as f:
                f.write(time.strftime("[%Y-%m-%d %H:%M:%S] ")+str(message)+"\n")
        except Exception:
            pass

    def closeEvent(self,event):
        if self.worker and self.worker.isRunning():
            self.worker.requestInterruption()
            self.worker.cancel_current()
            self.worker.wait(4000)
        event.accept()


def main():
    configure_runtime()
    app=QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    win=MainWindow()
    win.show()
    sys.exit(app.exec())


if __name__=="__main__":
    main()
