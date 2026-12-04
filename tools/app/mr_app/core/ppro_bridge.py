"""Premiere Pro driven by the app itself (4 Dec 2026, "build the Premiere project directly").

The way of the owner's commentary setup (D:\\_video_creation, found on this PC): a CEP extension inside Premiere runs
ExtendScript files the app hands it as job files. That setup's panel must be opened by hand (Window > Extensions);
ours (assets\\premiere\\cep\\com.movierecaps.bridge) is invisible and starts with Premiere (StartOn), so a queue
builds projects one after another with nobody touching Premiere -- on the PC and on the laptop.

* ``install()`` copies the extension into %APPDATA%\\Adobe\\CEP\\extensions and turns on PlayerDebugMode (unsigned
  extensions; the commentary setup needs the same switch, already on here) -- at most once per app start.
* ``run(code)`` writes the script to a .jsx, hands it over as ``<id>.job`` in %TEMP%\\mr_ppro_bridge and waits for
  ``<id>.result``: returns what the script's last expression gave; raises ``BridgeError`` on ERROR / no answer.
* ``ensure_running(project)`` starts Premiere (with a project, as a double-click does) when the bridge is not alive,
  and waits for its heartbeat.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from . import paths

NAME = "com.movierecaps.bridge"
ALIVE_S = 10.0                 # the heartbeat is written every 2 s: older than this = not running
START_WAIT_S = 240.0           # Premiere's start (a cold start on the laptop: ~1-2 min) at most this long
RUN_WAIT_S = 600.0             # one job at most this long (a long import / save)


class BridgeError(RuntimeError):
    pass


def source() -> Path:
    return paths.assets_dir() / "premiere" / "cep" / NAME


def jobs_dir() -> Path:
    return Path(os.environ.get("TEMP") or os.environ.get("TMP") or Path.home()) / "mr_ppro_bridge"


def installed_dir() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "Adobe" / "CEP" / "extensions" / NAME


def _debug_mode() -> None:
    try:
        import winreg
    except ImportError:
        return
    for v in range(9, 13):      # CSXS 9..12 = Premiere 2019 .. 2025
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Adobe\CSXS.{v}") as k:
                winreg.SetValueEx(k, "PlayerDebugMode", 0, winreg.REG_SZ, "1")
        except OSError:
            pass


def _same_tree(a: Path, b: Path) -> bool:
    fa = sorted(p.relative_to(a).as_posix() for p in a.rglob("*") if p.is_file())
    fb = sorted(p.relative_to(b).as_posix() for p in b.rglob("*") if p.is_file()) if b.is_dir() else []
    return fa == fb and all((a / f).read_bytes() == (b / f).read_bytes() for f in fa)


def install() -> bool:
    """The extension in Premiere's extensions folder, the same as the app's copy. True when it was (re)written --
    a Premiere that is running then needs a restart to load it."""
    _debug_mode()
    src, dst = source(), installed_dir()
    if _same_tree(src, dst):
        return False
    if dst.exists():
        shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst)
    return True


def alive(max_age: float = ALIVE_S) -> dict | None:
    f = jobs_dir() / "alive.json"
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if time.time() * 1000 - float(d.get("t", 0)) > max_age * 1000:
        return None
    return d


def run(code: str, timeout: float = RUN_WAIT_S, name: str = "job", close_messages: bool = True) -> str:
    """Run ExtendScript ``code`` inside Premiere; returns the text its last expression gave."""
    d = jobs_dir()
    d.mkdir(parents=True, exist_ok=True)
    if not alive():
        raise BridgeError("Premiere's MovieRecaps bridge is not running")
    jid = f"{time.strftime('%Y%m%d-%H%M%S')}-{name}-{uuid.uuid4().hex[:6]}"
    script = d / f"{jid}.jsx"
    script.write_text(code, encoding="utf-8-sig")           # ExtendScript reads a BOM file as UTF-8
    job, res = d / f"{jid}.job", d / f"{jid}.result"
    tmp = d / f"{jid}.jobtmp"
    tmp.write_text(json.dumps({"script": str(script)}), encoding="utf-8")
    tmp.replace(job)
    t0, seen_busy, next_look = time.time(), time.time(), time.time() + 2
    while time.time() - t0 < timeout:
        if close_messages and time.time() >= next_look:
            next_look = time.time() + 2
            _messages_away()
        if res.exists():
            text = res.read_text(encoding="utf-8", errors="replace")
            for f in (res, script):
                try:
                    f.unlink()
                except OSError:
                    pass
            head, _, rest = text.partition("\n")
            body = rest.rsplit("\nseconds=", 1)[0]
            if head.strip() != "OK":
                raise BridgeError(body.strip() or head.strip())
            return body
        a = alive(max_age=30)
        if a:
            seen_busy = time.time()
        elif time.time() - seen_busy > 60:
            raise BridgeError("Premiere stopped answering (closed, or a message is open in it)")
        time.sleep(0.2)
    for f in (job,):
        try:
            f.unlink()
        except OSError:
            pass
    raise BridgeError(f"no answer from Premiere in {timeout:.0f} s (a message may be open in Premiere)")


import re
NOT_MESSAGES = re.compile(r"(?i)^(OS_PopupWindow|export|encod|render)")   # 4 Dec: a closed export window = "cancelled"
MESSAGES: list[str] = []          # Premiere's messages closed during the jobs of this app (titles, newest last)
_SEEN: dict[int, float] = {}


def _messages_away(after_s: float = 3.0) -> None:
    """A message Premiere shows while a job runs blocks the job (and the queue): after ``after_s`` its title is kept
    in MESSAGES and it is closed (4 Dec: a "File Import Failure" box held the first test build for 10 minutes)."""
    try:
        from . import premiere, ppro_dialogs
        st = premiere.state()
        if not st.running or not st.dialogs:
            return
        for m in ppro_dialogs.messages(st.pid, st.hwnd):
            if not m["title"] or premiere.PROGRESS.match(m["title"]) or NOT_MESSAGES.search(m["title"]):
                continue
            first = _SEEN.setdefault(m["hwnd"], time.time())
            if time.time() - first >= after_s:
                MESSAGES.append(m["title"])
                ppro_dialogs.answer(m)
                _SEEN.pop(m["hwnd"], None)
    except Exception:          # looking must never break the job
        pass


def run_json(code: str, timeout: float = RUN_WAIT_S, name: str = "job", close_messages: bool = True):
    text = run(code, timeout, name, close_messages).strip()
    try:
        return json.loads(text)
    except ValueError:
        raise BridgeError(f"Premiere's answer is not JSON: {text[:300]}")


def premiere_exe() -> Path | None:
    from . import premiere
    return premiere.find()


def ensure_running(project: Path | None = None, wait_s: float = START_WAIT_S) -> dict:
    """The bridge alive: Premiere started (with ``project`` when given) if it is not running. Returns alive.json."""
    install()
    a = alive()
    if a:
        return a
    exe = premiere_exe()
    if exe is None:
        raise BridgeError("Premiere Pro is not installed on this computer")
    from . import premiere
    if not premiere.state().running:
        args = [str(exe)] + ([str(project)] if project else [])
        subprocess.Popen(args, cwd=str(exe.parent))
    t0 = time.time()
    while time.time() - t0 < wait_s:
        a = alive()
        if a:
            return a
        time.sleep(1.0)
    raise BridgeError("Premiere started but its MovieRecaps bridge did not answer: restart Premiere once "
                      "(the bridge is loaded when Premiere starts)")
