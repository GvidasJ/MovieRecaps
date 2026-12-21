"""21 Dec: the window never freezes. (1) The watchdog writes into crash.log any block of the window's thread over 1 s,
with where it was. (2) With a fake slow network folder (every read of it sleeps 5 s) the window keeps answering:
the New video rows' Topaz look and their refresh touch it only in the background."""
from __future__ import annotations

import json
import os
import pathlib
import threading
import time

import pytest

from test_newvideo_ui import COMP, page  # noqa: F401 - the New video page fixture

QtWidgets = pytest.importorskip("PySide6.QtWidgets")
SLOW = "SLOWSHARE"


def _spin(app, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.02)


def test_the_watchdog_writes_where_the_window_was_blocked(tmp_path):
    from PySide6.QtCore import QTimer
    from mr_app.core import watchdog as WD
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    log = tmp_path / "crash.log"
    wd = WD.Watchdog(1.0, log=log).start()
    try:
        def a_slow_thing_on_the_window_thread():
            time.sleep(1.6)
        QTimer.singleShot(300, a_slow_thing_on_the_window_thread)
        _spin(app, 2.8)
        assert wd.blocks and 1.0 < wd.blocks[0]["seconds"] < 2.5, wd.blocks
        text = log.read_text(encoding="utf-8")
        assert "did not answer for" in text and "a_slow_thing_on_the_window_thread" in text
        n = len(wd.blocks)
        _spin(app, 1.5)                                   # a window that answers: nothing more written
        assert len(wd.blocks) == n
    finally:
        wd.stop()


@pytest.fixture
def slow_share(monkeypatch, tmp_path):
    """A folder whose every read sleeps 5 s (as \\\\192.168.101.11\\Shared over a bad network) -- and the reads made
    on the window's thread are counted."""
    share = tmp_path / SLOW
    share.mkdir()
    on_window: list = []
    main = threading.main_thread()

    def slowed(name):
        real = getattr(pathlib.Path, name)

        def f(self, *a, **k):
            if SLOW in str(self):
                if threading.current_thread() is main:
                    on_window.append((name, str(self)))
                time.sleep(5)
            return real(self, *a, **k)
        monkeypatch.setattr(pathlib.Path, name, f)
    for n in ("read_text", "read_bytes", "exists", "is_file", "is_dir", "stat", "iterdir", "open"):
        slowed(n)
    real_open = open

    def slow_open(file, *a, **k):
        if SLOW in str(file):
            if threading.current_thread() is main:
                on_window.append(("open", str(file)))
            time.sleep(5)
        return real_open(file, *a, **k)
    monkeypatch.setattr("builtins.open", slow_open)
    return share, on_window


def test_the_window_keeps_answering_with_a_slow_network_folder(page, tmp_path, slow_share, monkeypatch):  # noqa: F811
    from mr_app.core import enhance as E
    from mr_app.tools import download_tool as D
    share, on_window = slow_share
    proj = share / "Projects" / "slow video"
    os.makedirs(proj)
    with pathlib.io.open(proj / "project.json", "w", encoding="utf-8") as f:            # (written fast, once)
        f.write(json.dumps({"enhance": {"state": "sent", "folder": str(share / "Enhance"), "name": "x"}}))
    watched = []
    monkeypatch.setattr(E, "watch", lambda folder: watched.append(folder) or time.sleep(5) or {})
    monkeypatch.setattr(D, "off_thread", lambda fn, done, failed=None: threading.Thread(
        target=lambda: fn(), daemon=True).start())          # (the real one: a thread; its answer is not needed here)
    it = D.Item(COMP, project=proj, name="slow video", state=D.DONE)
    it.enhance = True
    page.items.append(it)
    page.rows[it.id] = D.VideoRow(page, it)
    app = QtWidgets.QApplication.instance()
    t = time.monotonic()
    page._enhance_wanted = 0.0                                                              # noqa: SLF001
    page._enhance_poll()                                                                    # noqa: SLF001
    page.rows[it.id].refresh()
    page._refresh(it)                                                                       # noqa: SLF001
    took = time.monotonic() - t
    assert took < 0.5, f"the window waited {took:.1f} s"
    assert on_window == []                                 # nothing of the slow folder read on the window's thread
    _spin(app, 0.5)
    assert on_window == []
