"""21 Dec: one app per computer. The app could be opened many times, and every copy ran the queue and Topaz.

The first start takes a Windows named mutex (``Global\\`` = the whole computer, every user) and opens a local
server. A second start finds the mutex taken, asks the first one (through the local server) to bring its window to
the front, and exits.

Off Windows (tests on another OS) a lock file is used instead of the mutex.
"""
from __future__ import annotations

import ctypes
import os
import sys

MUTEX_NAME = "MovieRecaps.app.one"
SERVER_NAME = "MovieRecaps.app.front"
_ERROR_ALREADY_EXISTS = 183

_held = []                      # the mutex handle / lock file, kept for the app's whole life


def _mutex(name: str) -> bool | None:
    """True: this process now holds the mutex; False: another process holds it; None: no mutex could be made."""
    k32 = ctypes.windll.kernel32
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    for prefix in ("Global\\", "Local\\"):   # Global may be refused (a locked-down account): this session then
        ctypes.set_last_error(0)
        h = k32.CreateMutexW(None, False, prefix + name)
        err = ctypes.GetLastError()
        if not h:
            if err == 5:                       # access denied: the mutex exists, made by another user's app
                return False
            continue
        if err == _ERROR_ALREADY_EXISTS:
            k32.CloseHandle(ctypes.c_void_p(h))
            return False
        _held.append(h)
        return True
    return None


def _lockfile(name: str) -> bool | None:
    import tempfile
    path = os.path.join(tempfile.gettempdir(), name + ".lock")
    try:
        f = open(path, "a+")                   # noqa: SIM115 - open for the app's life
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    except Exception:  # noqa: BLE001
        return None
    _held.append(f)
    return True


def acquire(name: str = MUTEX_NAME) -> bool:
    """True when this is the only app on the computer (and it now holds the lock). A lock that cannot be made at
    all never stops the app: True."""
    try:
        got = _mutex(name) if sys.platform == "win32" else _lockfile(name)
    except Exception:  # noqa: BLE001 - never a crash at the start
        got = None
    return got is not False


def release() -> None:
    while _held:
        h = _held.pop()
        try:
            if sys.platform == "win32":
                ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(h))
            else:
                h.close()
        except Exception:  # noqa: BLE001
            pass


def ask_front(server: str = SERVER_NAME, timeout_ms: int = 2000) -> bool:
    """The second start: ask the open app to bring its window to the front. True when it answered."""
    try:
        if sys.platform == "win32":            # the open app may take the foreground from us
            ctypes.windll.user32.AllowSetForegroundWindow(-1)
    except Exception:  # noqa: BLE001
        pass
    try:
        from PySide6.QtCore import QCoreApplication
        from PySide6.QtNetwork import QLocalSocket
        _app = QCoreApplication.instance() or QCoreApplication(sys.argv[:1])   # noqa: F841 - sockets need one
        s = QLocalSocket()
        s.connectToServer(server)
        if not s.waitForConnected(timeout_ms):
            return False
        s.write(b"front\n")
        s.flush()
        s.waitForBytesWritten(timeout_ms)
        s.disconnectFromServer()
        return True
    except Exception:  # noqa: BLE001
        return False


def bring_to_front(win) -> None:
    """Show the window, un-minimised, on top, with the focus."""
    try:
        from PySide6.QtCore import Qt
        if win.isMinimized():
            win.setWindowState(win.windowState() & ~Qt.WindowMinimized)
        win.show()
        win.raise_()
        win.activateWindow()
        if sys.platform == "win32":
            ctypes.windll.user32.SetForegroundWindow(int(win.winId()))
    except Exception:  # noqa: BLE001
        pass


def serve(win, server: str = SERVER_NAME):
    """The first start: listen for a second start; each one brings ``win`` to the front. Returns the server (keep
    it alive)."""
    try:
        from PySide6.QtNetwork import QLocalServer
    except Exception:  # noqa: BLE001
        return None
    srv = QLocalServer(win)
    QLocalServer.removeServer(server)          # a pipe left by an app that crashed
    if not srv.listen(server):
        return None

    def on_new():
        while srv.hasPendingConnections():
            c = srv.nextPendingConnection()
            c.disconnected.connect(c.deleteLater)
        bring_to_front(win)
    srv.newConnection.connect(on_new)
    return srv
