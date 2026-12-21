"""MovieRecaps desktop app: one window for the project's tools, one tab each (night 9: Match cuts; Download and
Convert come later). It only runs the tools as they are -- every Match cuts job is the same command line as
``python -m match_cuts batch`` runs for a video, and its result is read with the batch's own checks."""

APP_NAME = "MovieRecaps"
APP_ID = "MovieRecaps"                    # Windows: the taskbar icon and the notifications' sender (shown on them)
VERSION = "1.0"

# 21 Dec: no terminal windows -- every child process the app starts is hidden (match_cuts.no_window: the one helper)
import sys as _sys  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

_mc = str(_Path(__file__).resolve().parents[2] / "match_cuts")
if _mc not in _sys.path:
    _sys.path.append(_mc)
from match_cuts import no_window as _no_window  # noqa: E402

_no_window.install()
