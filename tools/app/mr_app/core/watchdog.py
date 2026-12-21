"""21 Dec: the window shows "Not responding" for a while, then goes on. The watchdog finds what does it.

The window's thread beats a heart every 200 ms (a Qt timer). A background thread looks every 100 ms: when the window's
thread has not beaten for more than ``LIMIT_S`` (1 s), it takes the window thread's stack (what it is doing right
then, every look, until it beats again) and, when it answers again, writes ONE block into crash.log: how long it was
blocked and where it was (the stack seen most often, and the first one). Nothing else is slowed down: a look is a
dictionary read.
"""
from __future__ import annotations

import collections
import os
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Callable

LIMIT_S = 1.0
BEAT_MS = 200
LOOK_S = 0.1
_ME = None


def _default_log() -> Path:
    try:
        from .settings import app_dir
        d = Path(app_dir())
    except Exception:  # noqa: BLE001
        d = Path(os.environ.get("APPDATA") or Path.home()) / "MovieRecaps"
    d.mkdir(parents=True, exist_ok=True)
    return d / "crash.log"


class Watchdog:
    def __init__(self, limit_s: float = LIMIT_S, log: Path | None = None,
                 write: Callable[[str], None] | None = None):
        self.limit_s = float(limit_s)
        self.log = log
        self._write = write
        self.main_id = threading.main_thread().ident
        self.beat = time.monotonic()
        self.blocks: list[dict] = []                     # (the tests read them)
        self._stop = threading.Event()
        self._timer = None
        self._thread: threading.Thread | None = None

    # -- the window's thread --
    def start(self, parent=None) -> "Watchdog":
        from PySide6.QtCore import QTimer
        self.main_id = threading.get_ident()             # (the thread that runs the window)
        self._timer = QTimer(parent)
        self._timer.timeout.connect(self._beat)
        self._timer.start(BEAT_MS)
        self.beat = time.monotonic()
        self._thread = threading.Thread(target=self._look, name="window-watchdog", daemon=True)
        self._thread.start()
        return self

    def _beat(self) -> None:
        self.beat = time.monotonic()

    def stop(self) -> None:
        self._stop.set()
        if self._timer is not None:
            try:
                self._timer.stop()
            except RuntimeError:
                pass

    # -- the background thread --
    def _stack(self) -> str:
        fr = sys._current_frames().get(self.main_id)                           # noqa: SLF001
        if fr is None:
            return "(the window's thread is not in Python code)"
        lines = traceback.format_stack(fr)
        return "".join(lines[-12:])

    def _look(self) -> None:
        seen: collections.Counter = collections.Counter()
        first = ""
        since = None
        while not self._stop.wait(LOOK_S):
            gap = time.monotonic() - self.beat
            if gap > self.limit_s + BEAT_MS / 1000.0:
                st = self._stack()
                if since is None:
                    since, first = self.beat, st
                seen[st] += 1
            elif since is not None:
                self._report(time.monotonic() - since - BEAT_MS / 1000.0, first, seen)
                seen, first, since = collections.Counter(), "", None

    def _report(self, seconds: float, first: str, seen: collections.Counter) -> None:
        most, n = seen.most_common(1)[0] if seen else ("", 0)
        block = {"seconds": round(seconds, 2), "first": first, "most": most, "looks": sum(seen.values())}
        self.blocks.append(block)
        text = (f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} the window did not answer for {seconds:.1f} s "
                f"(watchdog). Where it was most of that time ({n} of {block['looks']} looks):\n{most}")
        if first and first != most:
            text += f"  ... and when it started:\n{first}"
        try:
            if self._write is not None:
                self._write(text + "\n")
            else:
                with open(self.log or _default_log(), "a", encoding="utf-8") as f:
                    f.write(text + "\n")
        except Exception:  # noqa: BLE001 - never a crash for a log line
            pass


def start(parent=None, limit_s: float = LIMIT_S) -> Watchdog | None:
    """The app's one watchdog (app.main, once the window is shown). MOVIERECAPS_WATCHDOG=0 switches it off."""
    global _ME
    if os.environ.get("MOVIERECAPS_WATCHDOG", "").strip() == "0":
        return None
    if _ME is None:
        _ME = Watchdog(limit_s).start(parent)
    return _ME
