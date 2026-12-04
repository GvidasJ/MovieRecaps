"""COMPILATION (4 Dec 2026): a Short made of scenes of several movies / shows, copied 1:1 (core.compilation*).

Paste one or more Shorts links (one per line) and press "Add". They are made one after another, like the queue:
download -> split into parts (by the title under the picture) -> the movie of every part looked for on this computer
-> each part's edit (60 fps, frame-exact) -> Topaz once on what each part plays -> one timeline -> the Premiere
project -> the zip. The app never downloads a movie: a part whose file is not here says "need the movie file:
<title>" with a button "Add the movie file..."; the compilation goes on when you give it (the others go on meanwhile).
Every compilation is a folder in "Save projects to" (<date>_Compilation <id>); the list comes back after a restart."""
from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QPlainTextEdit, QVBoxLayout, QWidget

from ..core import compilation as C
from ..core import compilation_parts as CP
from ..core import paths
from ..ui import theme
from ..ui import widgets as W
from . import Tool


class _Relay(QObject):
    changed = Signal(str)


class Row(W.Card):
    def __init__(self, folder: Path, page: "CompilationPage"):
        super().__init__()
        self.folder, self.page = folder, page
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        top = QHBoxLayout()
        self.title = W.label(folder.name, "Body")
        self.state = W.label("waiting", "Small")
        top.addWidget(self.title, 1)
        top.addWidget(self.state)
        b = W.Button("Open folder", "Ghost")
        b.clicked.connect(lambda: __import__("os").startfile(str(self.folder)))
        top.addWidget(b)
        lay.addLayout(top)
        self.parts = QVBoxLayout()
        lay.addLayout(self.parts)

    def refresh(self, text: str = "") -> None:
        if text:
            self.state.setText(text[:160])
        while self.parts.count():
            it = self.parts.takeAt(0)
            if it.layout():
                while it.layout().count():
                    w = it.layout().takeAt(0).widget()
                    if w:
                        w.deleteLater()
            elif it.widget():
                it.widget().deleteLater()
        try:
            lay, rest = C.load_state(self.folder)
        except Exception:  # noqa: BLE001
            return
        self.title.setText(rest.get("title") or lay.headline or self.folder.name)
        for p in lay.parts:
            h = QHBoxLayout()
            col = theme.RED if p.state == "need_movie" else theme.DIM
            h.addWidget(W.mono_label(f"{p.index:>2}", col, 9.5))
            h.addWidget(W.label(f"{p.title or '(no title)'}  ·  {p.first / lay.fps:.1f}-{(p.last + 1) / lay.fps:.1f} s"
                                f"  ·  {p.note or p.state}" + (f"  ·  {Path(p.movie).name}" if p.movie else ""),
                                "Small", wrap=True), 1)
            if p.state == "need_movie":
                b = W.Button("Add the movie file...", "Primary")
                b.clicked.connect(lambda _=False, k=p.index: self.page.add_movie(self.folder, k))
                h.addWidget(b)
            self.parts.addLayout(h)


class CompilationPage(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self.rows: dict[str, Row] = {}
        self.todo: list[tuple[Path, str]] = []
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.thread: threading.Thread | None = None
        self.relay = _Relay(self)
        self.relay.changed.connect(self._changed)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 22, 0, 40)
        lay.setSpacing(14)
        lay.addWidget(W.SectionHeader("Compilation"))
        lay.addWidget(W.label("A Short made of scenes of several movies or shows, copied 1:1: the same scenes and cuts, "
                              "framing, captions, headline and titles. Paste Shorts links, one per line. The movies "
                              "must be on this computer (the app never downloads them): a missing one asks for its "
                              "file. Then Topaz on what each part plays, the Premiere project and the zip.",
                              "Muted", wrap=True))
        self.box = QPlainTextEdit()
        self.box.setPlaceholderText("https://www.youtube.com/shorts/...")
        self.box.setFixedHeight(90)
        lay.addWidget(self.box)
        btns = QHBoxLayout()
        self.b_add = W.Button("Add", "Primary")
        self.b_add.clicked.connect(self.add_links)
        self.b_stop = W.Button("Stop", "Ghost")
        self.b_stop.clicked.connect(self.stop)
        btns.addWidget(self.b_add)
        btns.addWidget(self.b_stop)
        btns.addStretch(1)
        self.status = W.label("", "Small")
        btns.addWidget(self.status)
        lay.addLayout(btns)
        self.list = QVBoxLayout()
        self.list.setSpacing(8)
        lay.addLayout(self.list)
        lay.addStretch(1)
        QTimer.singleShot(0, self._restore)

    # -- the list ------------------------------------------------------------------------------------------------
    def _row(self, folder: Path) -> Row:
        k = str(folder)
        if k not in self.rows:
            self.rows[k] = Row(folder, self)
            self.list.insertWidget(0, self.rows[k])
        return self.rows[k]

    def _restore(self) -> None:
        try:
            root = paths.projects_root()
            for f in sorted(root.glob("*_Compilation */" + C.STATE)):
                self._row(f.parent).refresh()
        except Exception:  # noqa: BLE001
            pass

    def add_links(self) -> None:
        links = [ln.strip() for ln in self.box.toPlainText().splitlines() if ln.strip()]
        for url in links:
            folder = CP.new_folder(url)
            self._row(folder).refresh("in line")
            with self.lock:
                self.todo.append((folder, url))
        self.box.clear()
        self._start()

    def add_movie(self, folder: Path, index: int) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "The movie file", "", "Videos (*.mp4 *.mkv *.mov *.avi *.m4v *.ts)")
        if not f:
            return
        C.add_movie(folder, index, Path(f))
        self._row(folder).refresh("movie added: goes on")
        with self.lock:
            self.todo.append((folder, ""))
        self._start()

    # -- the queue: one compilation after another ----------------------------------------------------------------
    def _start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.cancel.clear()
        self.thread = threading.Thread(target=self._work, name="compilation", daemon=True)
        self.thread.start()

    def _work(self) -> None:
        while not self.cancel.is_set():
            with self.lock:
                if not self.todo:
                    return
                folder, url = self.todo.pop(0)
            key = str(folder)
            try:
                res = CP.run(folder, url, say=lambda t, k=key: self.relay.changed.emit(f"{k}\t{t}"), cancel=self.cancel)
                text = {"done": "finished: the zip is next to the folder", "need_movie": "waiting for a movie file",
                        "stopped": "stopped"}.get(res["state"], "FAILED: " + res.get("text", ""))
            except Exception as e:  # noqa: BLE001 - the next one goes on
                text = f"FAILED: {type(e).__name__}: {e}"
            self.relay.changed.emit(f"{key}\t{text}")

    def _changed(self, msg: str) -> None:
        key, _, text = msg.partition("\t")
        row = self.rows.get(key)
        if row is not None:
            row.refresh(text)
        self.status.setText(text[:120])

    def stop(self) -> None:
        self.cancel.set()

    def busy(self) -> bool:
        return bool(self.thread and self.thread.is_alive())


class CompilationTool(Tool):
    key = "compilation"
    title = "Compilation"

    def page(self, ctx) -> QWidget:
        return CompilationPage(ctx)
