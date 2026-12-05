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
    """One compilation: its title, its state, its parts (each with its movie file, or a red "need the movie file"
    and an "Add the movie file..." button), "Go on" and "Open folder".

    5 Dec (the laptop: an EMPTY row -- no parts, no button, also after a restart): ``W.Card`` already puts its own
    layout (``self.lay``) on the card; this row put a second one on it, which Qt refuses -- everything added to it
    was never shown. Everything now goes into the card's own layout, and the parts are one widget built new each
    time (no half-deleted layouts left behind)."""

    def __init__(self, folder: Path, page: "CompilationPage"):
        super().__init__(margins=(14, 10, 14, 10), spacing=6)
        self.folder, self.page = folder, page
        top = QHBoxLayout()
        self.title = W.label(folder.name, "Body", wrap=True)
        self.state = W.label("waiting", "Small", wrap=True)
        top.addWidget(self.title, 1)
        self.b_go = W.Button("Go on", "Ghost")
        self.b_go.clicked.connect(lambda: self.page.go_on(self.folder))
        top.addWidget(self.b_go)
        b = W.Button("Open folder", "Ghost")
        b.clicked.connect(lambda: __import__("os").startfile(str(self.folder)))
        top.addWidget(b)
        self.lay.addLayout(top)
        self.lay.addWidget(self.state)
        self.parts_box: QWidget | None = None
        self.part_rows: list[tuple[int, QWidget]] = []      # (part index, its row) -- the tests read them

    def refresh(self, text: str = "") -> None:
        if self.parts_box is not None:
            self.lay.removeWidget(self.parts_box)
            self.parts_box.hide()
            self.parts_box.setParent(None)
            self.parts_box.deleteLater()
            self.parts_box = None
        self.part_rows = []
        try:
            lay, rest = C.load_state(self.folder)
        except Exception as e:  # noqa: BLE001 - not split yet (or the file is being written)
            if text:
                self.state.setText(text[:200])
            elif not (self.folder / C.STATE).is_file():
                self.state.setText("in line: not downloaded / split yet")
            else:
                self.state.setText(f"its compilation.json cannot be read: {type(e).__name__}: {e}"[:200])
            return
        self.state.setText((text or rest.get("status") or "waiting")[:200])
        self.title.setText(rest.get("title") or lay.headline or self.folder.name)
        self.b_go.setVisible(not self.page.running(self.folder) and rest.get("state") != "done")
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 4, 0, 0)
        v.setSpacing(4)
        for p in lay.parts:
            line = QWidget()
            h = QHBoxLayout(line)
            h.setContentsMargins(0, 0, 0, 0)
            col = theme.RED if p.state == "need_movie" else theme.DIM
            h.addWidget(W.mono_label(f"{p.index:>2}", col, 9.5))
            txt = W.label(f"{p.title or '(no title)'}  ·  {p.first / lay.fps:.1f}-{(p.last + 1) / lay.fps:.1f} s"
                          f"  ·  {p.note or p.state}" + (f"  ·  {Path(p.movie).name}" if p.movie else ""),
                          "Small", wrap=True)
            if p.state == "need_movie":
                txt.setStyleSheet(f"color: {theme.RED};")
            h.addWidget(txt, 1)
            if p.state == "need_movie":
                b = W.Button("Add the movie file...", "Primary")
                b.clicked.connect(lambda _=False, k=p.index: self.page.add_movie(self.folder, k))
                h.addWidget(b)
            v.addWidget(line)
            self.part_rows.append((p.index, line))
        if not lay.parts:
            v.addWidget(W.label("no parts found in this Short", "Small"))
        self.parts_box = box
        self.lay.addWidget(box)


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
        self.current = ""                    # the compilation the queue works on now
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
        """Every compilation folder comes back after a restart, with its parts and buttons (a folder still in line
        -- no compilation.json yet -- too)."""
        try:
            roots = []
            for r in (CP.compilations_root(), paths.projects_root()):
                if r not in roots:
                    roots.append(r)
            for root in roots:
                for f in sorted(p for p in root.glob("*_Compilation *") if p.is_dir()):
                    self._row(f).refresh()
        except Exception:  # noqa: BLE001
            pass

    def running(self, folder: Path) -> bool:
        return self.current == str(folder)

    def go_on(self, folder: Path) -> None:
        """"Go on": the compilation's steps that are not done yet (after a restart, a stop, a failure)."""
        with self.lock:
            if any(str(f) == str(folder) for f, _u in self.todo):
                return
            url = CP.folder_url(folder)
            self.todo.append((folder, url))
        self._row(folder).refresh("in line")
        self._start()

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
        self.go_on(folder)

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
            self.current = key
            try:
                res = CP.run(folder, url, say=lambda t, k=key: self.relay.changed.emit(f"{k}\t{t}"), cancel=self.cancel)
                text = CP.state_text(res)
            except Exception as e:  # noqa: BLE001 - the next one goes on
                text = f"FAILED: {type(e).__name__}: {e}"
            self.current = ""
            CP.set_status(folder, text)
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
