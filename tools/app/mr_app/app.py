"""Start the app: ``MovieRecaps.pyw`` (the desktop shortcut), or ``python tools\\app\\MovieRecaps.pyw --shortcut`` to
make the desktop shortcut (one line on the laptop)."""
from __future__ import annotations

import ctypes
import sys


def _crash_log() -> None:
    """30 Oct: the app closed by itself twice with no word -- now every crash leaves its reason in
    %APPDATA%\\MovieRecaps\\crash.log: a hard crash (faulthandler: every thread's stack), an error nobody caught (in
    any thread), and one line when the app starts and when it closes normally."""
    import faulthandler
    import os
    import threading
    import time
    import traceback
    from pathlib import Path
    try:
        # 20 Nov: the same folder as the settings and core.trouble's notes (settings.app_dir: MOVIERECAPS_APPDATA,
        # else %APPDATA%\MovieRecaps). It read %APPDATA% itself, so the tests that start the app (their own app
        # folder) wrote "the app started / closed normally" into the real crash.log of this PC.
        try:
            from .core.settings import app_dir
            d = app_dir()
        except Exception:  # noqa: BLE001 - never a crash at the start: the old place
            d = Path(os.environ.get("APPDATA") or Path.home()) / "MovieRecaps"
        d.mkdir(parents=True, exist_ok=True)
        f = open(d / "crash.log", "a", encoding="utf-8", buffering=1)          # noqa: SIM115 - open for the app's life
    except OSError:
        return
    stamp = lambda: time.strftime("%Y-%m-%d %H:%M:%S")                        # noqa: E731
    f.write(f"\n=== {stamp()} the app started (pid {os.getpid()})\n")
    faulthandler.enable(file=f, all_threads=True)

    def hook(kind, tb_text):
        try:
            f.write(f"--- {stamp()} {kind}\n{tb_text}\n")
        except Exception:  # noqa: BLE001
            pass
    old = sys.excepthook
    sys.excepthook = lambda t, v, tb: (hook("error (main thread)", "".join(traceback.format_exception(t, v, tb))),
                                       old(t, v, tb))
    threading.excepthook = lambda a: hook(f"error (thread {getattr(a.thread, 'name', '?')})",
                                          "".join(traceback.format_exception(a.exc_type, a.exc_value,
                                                                             a.exc_traceback)))
    import atexit
    atexit.register(lambda: hook("the app closed normally", ""))


def _restart_without_console(argv: list[str]) -> bool:
    """21 Dec: started with the console python.exe (a hand-made shortcut, a double-click on the wrong file): the app
    starts again with pythonw.exe (no console) and this one ends. True when it did. Never in tests or --screenshot."""
    import os
    import subprocess
    from pathlib import Path
    if (sys.platform != "win32" or "pytest" in sys.modules or "--screenshot" in argv or "--shortcut" in argv
            or os.environ.get("MOVIERECAPS_NO_RELAUNCH")):
        return False
    exe = Path(sys.executable)
    if exe.name.lower() != "python.exe" or not (exe.parent / "pythonw.exe").is_file():
        return False
    try:
        from .core import paths
        subprocess.Popen([str(exe.parent / "pythonw.exe"), str(paths.LAUNCHER), *argv],
                         env=dict(os.environ, MOVIERECAPS_NO_RELAUNCH="1"),
                         creationflags=0x00000008 | 0x00000200)          # DETACHED_PROCESS | NEW_PROCESS_GROUP
        return True
    except Exception:  # noqa: BLE001 - then it runs as it is
        return False


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    _crash_log()
    if "--shortcut" in argv:
        from .core import shortcut
        p = shortcut.make()
        print(f"desktop shortcut: {p}")
        return 0
    if _restart_without_console(argv):       # 21 Dec: the app never runs with a console window
        return 0
    # 21 Dec: one app per computer (every copy ran the queue and Topaz). A second start brings the open window to the
    # front and exits. (--screenshot: the tests' picture of the window, not a real start.)
    from .core import single
    if "--screenshot" not in argv and not single.acquire():
        single.ask_front()
        return 0
    try:                                     # the app's own taskbar icon and notification sender (not python's)
        from . import APP_ID
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:  # noqa: BLE001 - not Windows
        pass
    from PySide6.QtWidgets import QApplication
    from .ui import theme
    try:                                     # run 18: the look first (Mono + red, or Settings -> Classic look)
        from .core import settings as S
        theme.apply_look(S.load().look)
    except Exception:  # noqa: BLE001 - never a crash at the start: the new look
        theme.apply_look("mono")
    from .tools import tools
    from .ui import widgets as W
    from .ui.main_window import MainWindow
    app = QApplication(sys.argv[:1])
    app.setApplicationName("MovieRecaps")
    fam = theme.load_fonts()
    theme.FONT = fam
    theme.mono_fonts()
    fam = theme.FONT
    app.setFont(W.font(13, 400, family=fam))
    app.setStyleSheet(theme.qss(fam))
    theme.warm_fonts(app.font())             # the emoji font's first lookup (~0.5 s) before the window, not on a page
    win = MainWindow(tools())
    win.show()
    if "--screenshot" not in argv:
        win._single_server = single.serve(win)
        try:                                 # 21 Dec: any block of the window's thread over 1 s -> crash.log
            from .core import watchdog
            win._watchdog = watchdog.start(win)
        except Exception:  # noqa: BLE001 - never a crash at the start
            pass
    if "--tab" in argv:                     # open on that tab (download, convert, template, match_cuts)
        win.select(argv[argv.index("--tab") + 1])
    if "--screenshot" in argv:               # (tests: a picture of the window, then quit)
        from PySide6.QtCore import QTimer
        out = argv[argv.index("--screenshot") + 1]
        QTimer.singleShot(1500, lambda: (win.grab().save(out), app.quit()))
    return app.exec()
