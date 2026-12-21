"""21 Dec: no terminal windows, ever. Every child process goes through match_cuts.no_window (it wraps
subprocess.Popen when mr_app or match_cuts is imported). These tests scan the code so no new call can skip it."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(TOOLS / "app"))
sys.path.insert(0, str(TOOLS / "match_cuts"))

import mr_app  # noqa: E402,F401 - installs it
from match_cuts import no_window as NW  # noqa: E402

PACKAGES = (TOOLS / "app" / "mr_app", TOOLS / "match_cuts" / "match_cuts")


def _code_files():
    for f in TOOLS.rglob("*.py"):
        parts = set(f.parts)
        if "tests" in parts or ".venv" in parts or "__pycache__" in parts:
            continue
        yield f


def test_no_shell_call_that_skips_the_helper():
    """os.system / os.popen / os.spawn* do not go through subprocess.Popen; CREATE_NEW_CONSOLE opens a window."""
    bad = re.compile(r"\bos\.(system|popen|spawn\w*|exec\w*)\(|CREATE_NEW_CONSOLE|asyncio\.create_subprocess")
    found = []
    for f in _code_files():
        if f.name == "no_window.py":
            continue
        for i, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if bad.search(line.split("#")[0]):
                found.append(f"{f.relative_to(TOOLS)}:{i}: {line.strip()}")
    assert not found, "\n".join(found)


def test_every_file_that_starts_a_process_is_covered():
    """In mr_app / match_cuts the package's __init__ installs it; any other script must install it itself."""
    found = []
    for f in _code_files():
        text = f.read_text(encoding="utf-8", errors="replace")
        if not re.search(r"\bsubprocess\b|\bPopen\b", text):
            continue
        if any(pkg in f.parents for pkg in PACKAGES):
            continue
        if "no_window.install()" not in text:
            found.append(str(f.relative_to(TOOLS)))
    assert not found, "these start processes without the hidden-window helper: " + ", ".join(found)


def test_both_packages_install_it():
    for pkg in PACKAGES:
        assert "no_window" in (pkg / "__init__.py").read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_popen_is_wrapped_and_a_child_is_hidden():
    assert NW.installed() and any(getattr(c.__dict__.get("__init__"), "__wrapped__", None) is not None
                                  for c in subprocess.Popen.__mro__)       # (conftest subclasses Popen)
    kw = NW.hidden(["ffmpeg", "-version"], {"creationflags": NW.CREATE_NEW_CONSOLE})
    assert kw["creationflags"] & NW.CREATE_NO_WINDOW and not kw["creationflags"] & NW.CREATE_NEW_CONSOLE
    assert kw["startupinfo"].dwFlags & subprocess.STARTF_USESHOWWINDOW and kw["startupinfo"].wShowWindow == 0
    gui = NW.hidden(["explorer", "/select,", "x"], {})
    assert gui["creationflags"] & NW.CREATE_NO_WINDOW and "startupinfo" not in gui     # Explorer's window shows
    assert "startupinfo" not in NW.hidden([r"C:\Program Files\Adobe\Adobe Premiere Pro.exe"], {})
    r = subprocess.run([sys.executable, "-c", "print(42)"], capture_output=True, text=True)
    assert r.stdout.strip() == "42"                       # the wrapped Popen still works (and check_output too)
    assert subprocess.check_output([sys.executable, "-c", "print(7)"], text=True).strip() == "7"


def test_the_desktop_shortcut_and_the_launcher_use_pythonw():
    from mr_app.core import paths, shortcut
    assert paths.pythonw_exe().name.lower() == "pythonw.exe"
    assert "pythonw.exe" in shortcut.script(paths.pythonw_exe(), paths.LAUNCHER, paths.ICON_ICO, paths.repo())
    assert paths.LAUNCHER.suffix == ".pyw"


def test_started_with_python_exe_it_restarts_with_pythonw(monkeypatch, tmp_path):
    from mr_app import app
    exe = tmp_path / "python.exe"
    exe.write_bytes(b"")
    (tmp_path / "pythonw.exe").write_bytes(b"")
    started = []
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.delitem(sys.modules, "pytest")
    monkeypatch.delenv("MOVIERECAPS_NO_RELAUNCH", raising=False)
    monkeypatch.setattr(subprocess, "Popen", lambda args, **k: started.append(args))
    try:
        assert app._restart_without_console([]) is (sys.platform == "win32")              # noqa: SLF001
    finally:
        import pytest as _p
        sys.modules["pytest"] = _p
    if sys.platform == "win32":
        assert started and started[0][0].endswith("pythonw.exe") and started[0][1].endswith("MovieRecaps.pyw")
