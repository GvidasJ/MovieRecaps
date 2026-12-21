"""21 Dec: no terminal windows, ever. Windows Terminal is the laptop's default console, so every console program the
app started (ffmpeg, ffprobe, Topaz, yt-dlp, git, nvidia-smi, python helpers, PowerShell, cmd ...) flashed a window.

The ONE place every child process goes through: ``install()`` wraps ``subprocess.Popen`` (``run``, ``call``,
``check_output`` ... and libraries such as yt-dlp all start their processes through it), so each child is started
with CREATE_NO_WINDOW and a hidden STARTUPINFO. It is installed when ``match_cuts`` or ``mr_app`` is imported (every
process of the project imports one of them). A GUI program the app opens on purpose (Explorer, Premiere) gets no
console either, but its own window is left visible (``GUI_PROGRAMS``).

tools/app/tests/test_no_window_21dec.py scans the code: no os.system / os.popen / os.spawn*, no CREATE_NEW_CONSOLE,
and every process entry point imports one of the two packages.
"""
from __future__ import annotations

import os
import subprocess
import sys

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_CONSOLE = 0x00000010
DETACHED_PROCESS = 0x00000008
GUI_PROGRAMS = ("explorer", "explorer.exe", "adobe premiere pro.exe", "notepad.exe", "notepad")

_REAL_INIT = None


def _program(args) -> str:
    try:
        first = args if isinstance(args, (str, bytes, os.PathLike)) else (list(args) or [""])[0]
        first = os.fsdecode(first) if not isinstance(first, str) else first
        if isinstance(args, str) and not isinstance(first, os.PathLike):
            first = first.strip().strip('"').split('"')[0] if args.startswith('"') else first.split(" ")[0]
        return os.path.basename(str(first)).lower()
    except Exception:  # noqa: BLE001
        return ""


def hidden(args, kwargs: dict) -> dict:
    """``kwargs`` for Popen with no console window (Windows; elsewhere unchanged)."""
    if sys.platform != "win32":
        return kwargs
    kw = dict(kwargs)
    flags = int(kw.get("creationflags") or 0) & ~CREATE_NEW_CONSOLE
    if not flags & DETACHED_PROCESS:                     # (a detached process has no console at all)
        flags |= CREATE_NO_WINDOW
    kw["creationflags"] = flags
    if _program(args) not in GUI_PROGRAMS:
        si = kw.get("startupinfo") or subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0                               # SW_HIDE
        kw["startupinfo"] = si
    return kw


def install() -> None:
    """Every ``subprocess.Popen`` of this process from now on starts hidden. Safe to call more than once."""
    global _REAL_INIT
    if sys.platform != "win32" or _REAL_INIT is not None:
        return
    real = subprocess.Popen.__init__
    _REAL_INIT = real

    def __init__(self, args, *a, **kw):                  # noqa: N807
        if a:                                            # (positional: bufsize, executable, ... -- by name instead)
            names = ("bufsize", "executable", "stdin", "stdout", "stderr", "preexec_fn", "close_fds", "shell",
                     "cwd", "env", "universal_newlines", "startupinfo", "creationflags")
            kw.update(dict(zip(names, a)))
        real(self, args, **hidden(args, kw))
    __init__.__wrapped__ = real                          # type: ignore[attr-defined]
    subprocess.Popen.__init__ = __init__                 # type: ignore[method-assign]


def installed() -> bool:
    return sys.platform != "win32" or _REAL_INIT is not None
