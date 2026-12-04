"""Where things are: the project folder (this file is tools/app/mr_app/core/paths.py), its venv's Python, and the
folders the tool uses (output, work, finished), the channels (assets/channels) and the video projects (night 10:
input/downloads for now; MOVIERECAPS_PROJECTS moves them, e.g. to D:\\Shared\\Projects)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_PKG = Path(__file__).resolve().parents[1]          # tools/app/mr_app
APP_DIR = APP_PKG.parent                               # tools/app
REPO = APP_DIR.parents[1]                              # the project folder (MovieRecaps)
ASSETS = APP_PKG / "assets"
ICON_ICO = ASSETS / "icon.ico"
ICON_PNG = ASSETS / "icon.png"
FONTS = ASSETS / "fonts"
LAUNCHER = APP_DIR / "MovieRecaps.pyw"


def repo() -> Path:
    return REPO


def output_dir() -> Path:
    return REPO / "output"


def work_dir() -> Path:
    _cache_target_back(REPO / "work" / "cache")
    return REPO / "work"


def _cache_target_back(link: Path) -> None:
    """4 Dec: work\\cache is a junction to D:\\mr_cache; with that folder deleted (to free space) every edit stopped at
    once ("Cannot create a file when that file already exists: ...work\\cache"). The empty folder is made again (the
    caches fill it again by themselves)."""
    try:
        if os.path.islink(link) or (link.exists() is False and os.path.lexists(link)):
            target = Path(os.readlink(link))
            s = str(target)
            if s.startswith("\\\\?\\"):
                target = Path(s[4:])
            if not target.exists():
                target.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError):
        pass


def finished_dir() -> Path:
    return REPO / "finished"


def assets_dir() -> Path:
    return REPO / "assets"


def channels_dir() -> Path:
    """One folder per channel (template.psd + watermark.png [+ channel.json]): a new folder is a new channel."""
    return REPO / "assets" / "channels"


def fonts_dir() -> Path:
    return REPO / "assets" / "fonts"


PROJECTS_ENV = "MOVIERECAPS_PROJECTS"


def projects_root() -> Path:
    """Where the video projects go (one folder per video: <date>_<short name>, its videos and project.json): the
    MOVIERECAPS_PROJECTS environment variable, else input/downloads of the project folder."""
    env = os.environ.get(PROJECTS_ENV, "").strip()
    return Path(env) if env else REPO / "input" / "downloads"


def python_exe() -> Path:
    """The Python that runs the tool: the project's venv (console python.exe, never pythonw.exe -- the app reads
    its output), else the one running the app."""
    venv = REPO / ".venv" / "Scripts" / "python.exe"
    if venv.is_file():
        return venv
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").is_file():
        return exe.parent / "python.exe"
    return exe


def pythonw_exe() -> Path:
    """The Python without a console window that starts the app (the desktop shortcut)."""
    venv = REPO / ".venv" / "Scripts" / "pythonw.exe"
    if venv.is_file():
        return venv
    exe = Path(sys.executable)
    w = exe.parent / "pythonw.exe"
    return w if w.is_file() else exe
