"""21 Dec: one app per computer -- a second start brings the open window to the front and exits."""
from __future__ import annotations

import subprocess
import sys
import time
import uuid
from pathlib import Path

from mr_app.core import single

HOLD = """
import sys, time
sys.path.insert(0, sys.argv[1])
from mr_app.core import single
print("held" if single.acquire(sys.argv[2]) else "taken", flush=True)
time.sleep(30)
"""


def test_second_acquire_is_refused_while_another_process_holds_it(tmp_path):
    name = "MovieRecaps.test." + uuid.uuid4().hex
    script = tmp_path / "hold.py"
    script.write_text(HOLD, encoding="utf-8")
    p = subprocess.Popen([sys.executable, str(script), str(Path(single.__file__).resolve().parents[2]), name],
                         stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip() == "held"
        assert single.acquire(name) is False          # the second start: another app is open
    finally:
        p.kill()
        p.wait()
    time.sleep(0.2)
    try:                                              # the first app closed: a start is the only one again
        assert single.acquire(name) is True
    finally:
        single.release()


def test_second_start_brings_the_window_to_the_front():
    from PySide6.QtWidgets import QApplication
    qapp = QApplication.instance()
    from PySide6.QtWidgets import QWidget
    name = "MovieRecaps.test.front." + uuid.uuid4().hex
    win = QWidget()
    win.show()
    win.showMinimized()
    srv = single.serve(win, name)
    assert srv is not None
    fronted = []
    orig = single.bring_to_front
    single.bring_to_front = lambda w: fronted.append(w)
    try:
        import threading
        res = {}
        t = threading.Thread(target=lambda: res.setdefault("ok", single.ask_front(name, 3000)))
        t.start()
        end = time.time() + 5
        while t.is_alive() and time.time() < end:
            qapp.processEvents()
            time.sleep(0.01)
        for _ in range(50):
            qapp.processEvents()
        t.join(1)
        assert res.get("ok") is True
        assert fronted and fronted[0] is win
    finally:
        single.bring_to_front = orig
        srv.close()
        win.close()


def test_main_exits_when_another_app_is_open(monkeypatch):
    from mr_app import app
    calls = []
    monkeypatch.setattr(single, "acquire", lambda *a, **k: False)
    monkeypatch.setattr(single, "ask_front", lambda *a, **k: calls.append("front") or True)
    assert app.main([]) == 0
    assert calls == ["front"]
