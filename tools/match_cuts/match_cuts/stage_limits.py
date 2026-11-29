"""26 Nov (The Funniest Names In Key and Peele: "Deciding the cuts" ran over an hour instead of 1.5 min, and the
queue waited for it): every stage of an edit has a time limit, far above its normal time. A stage that passes it is
stopped, the log and the queue row say "this step took too long: <the step>", and the queue goes on to the next
video.

Three layers, so that nothing can hold the queue:

1. ``watch`` (around every pipeline._stage): a watcher thread raises :class:`StageTooLong` in the stage at its limit
   -- Python code stops at once, the run ends with the message (cli.main prints it as the run's ERROR line);
2. the same watcher, when the stage has not stopped GRACE_S later (stuck in a C call: ffmpeg, the GPU, a lock):
   logs the message and ends the process itself (``os._exit``) with its child processes;
3. the app (mr_app.core.run.JobRun.wait) reads ``extras\\stage.json`` (written here at each stage's start) and stops
   the whole process tree APP_GRACE_S after the limit -- when even the watcher thread cannot run.

The limits: LIMIT_S per stage (a 60 s competitor, a RAW up to 90 min), at least 3 x the longest time the stage ever
took on this machine (work\\run_times.jsonl), longer for a longer competitor / RAW (``limit_for``). Nothing here
changes what a stage computes: no cache key depends on this module."""
from __future__ import annotations

import contextlib
import ctypes
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Iterator

from .stage_names import plain

log = logging.getLogger("match_cuts")

MIN = 60.0
# The longest times on the laptop (work\run_times.jsonl, 258 runs to 26 Nov, competitors 20-60 s, RAWs up to 94 min;
# the PC is faster) in the comments; every limit is far above them.
LIMIT_S: dict[str, float] = {
    "S0 env": 10 * MIN,                       # longest 4 s
    "S1 pair check": 20 * MIN,
    "S1.5 piece of the movie": 30 * MIN,
    "S2 probe+conform": 90 * MIN,             # longest 18 min (a 94 min RAW converted)
    "S3 audio": 60 * MIN,                     # longest 16 min
    "S5.1 audio align": 20 * MIN,             # longest 15 s
    "S3 proxies": 45 * MIN,                   # longest 4.6 min
    "S4 layout": 20 * MIN,                    # longest 24 s
    "S5.2 visual search": 150 * MIN,          # longest 42 min
    "S5.2 visual search (refined box)": 90 * MIN,
    "S5.3 refine": 240 * MIN,                 # longest 91 min
    "S5.3 refine (refined box)": 90 * MIN,
    "S5.5 full-res re-check": 60 * MIN,
    "S5.4-S6 segments+cutlist": 65 * MIN,     # longest 21 min (normally 1-4 min); 26 Nov's hang: over an hour
    "S6 --fast comparison": 240 * MIN,
    "S6 no-broll": 20 * MIN,                  # longest 23 s
    "S7 AE project": 30 * MIN,
    "S8 exports": 130 * MIN,                  # longest 43 min
    "S8 captions": 75 * MIN,                  # longest 11 min; its own parts have limits (captions.PART_LIMIT_S:
    #                                           the whole step 45 min, then the edit goes on without captions)
    "S8 speed + frame": 30 * MIN,             # longest 3.4 min
    "S9 verify": 75 * MIN,                    # longest 25 min
    "S10 report": 20 * MIN,                   # longest 1 s
}
DEFAULT_S = 120 * MIN          # a stage not named above (the RAW-only edit's R1.., just-cuts' J1..)
HISTORY_X = 3.0                # at least this many times the stage's longest time on this machine
COMP_REF_S = 60.0              # LIMIT_S is for a competitor up to this long ...
RAW_REF_S = 90 * MIN           # ... and a RAW up to this long; longer ones: the limit grows with them
RAW_STAGES = ("S1.5", "S2 ", "S3 audio", "S3 proxies", "R1", "R2", "R3", "J1", "J2")   # these work on the whole RAW
GRACE_S = 120.0                # the watcher ends the process this long after the limit when the stage did not stop
APP_GRACE_S = 10 * MIN         # the app stops the process tree this long after the limit (core.run.JobRun.wait)
STATE_FILE = "stage.json"      # in the run's extras\: the running stage, when it began, its limit (for the app)
WORDS = "this step took too long"
ENV = "MATCH_CUTS_STAGE_LIMIT_S"   # a number: every stage's limit in seconds (tests, the proof of 26 Nov); 0: none


class StageTooLong(BaseException):
    """Raised into a stage that passed its limit. A BaseException and NOT a common.TooLong: neither a stage's own
    ``except Exception`` nor the captions' ``except (Exception, TooLong)`` (their parts' own limits) swallow it."""


def _minutes(s: float) -> str:
    m = int(round(s / 60.0))
    if m < 1:
        return f"{int(round(s))} s"
    h, m = divmod(m, 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


def message(stage: str, limit_s: float) -> str:
    """'this step took too long: Deciding the cuts (S5.4-S6 segments+cutlist) -- stopped after 1 h 05 min'."""
    p = plain(stage)
    name = f"{p} ({stage})" if p and p != stage else stage
    return f"{WORDS}: {name} -- stopped after {_minutes(limit_s)}"


_HIST: dict[str, float] | None = None


def history_max(path: Path | None = None) -> dict[str, float]:
    """{stage: its longest time in seconds on this machine} from work\\run_times.jsonl (stages answered from the
    cache left out); {} when it cannot be read. Read once per process."""
    global _HIST
    if _HIST is not None and path is None:
        return _HIST
    out: dict[str, float] = {}
    try:
        from . import eta
        mach = eta.machine()
        for r in eta.history(path or eta.HISTORY, limit=2000):
            if r.get("machine") not in (None, mach):
                continue
            cached = set(r.get("cached") or [])
            for k, v in (r.get("stages") or {}).items():
                if k not in cached and isinstance(v, (int, float)):
                    out[k] = max(out.get(k, 0.0), float(v))
    except Exception:  # noqa: BLE001 - no history: the table alone
        out = {}
    if path is None:
        _HIST = out
    return out


def limit_for(stage: str, comp_s: float | None = None, raw_s: float | None = None,
              hist: dict[str, float] | None = None) -> float:
    """The stage's time limit in seconds (0: none -- only when MATCH_CUTS_STAGE_LIMIT_S=0)."""
    env = os.environ.get(ENV, "").strip()
    if env:
        try:
            return max(0.0, float(env))
        except ValueError:
            pass
    base = LIMIT_S.get(stage)
    if base is None:
        base = next((v for k, v in sorted(LIMIT_S.items(), key=lambda kv: -len(kv[0])) if stage.startswith(k)),
                    DEFAULT_S)
    h = (history_max() if hist is None else hist).get(stage, 0.0)
    lim = max(base, HISTORY_X * h)
    if comp_s and comp_s > COMP_REF_S:
        lim *= comp_s / COMP_REF_S
    if raw_s and raw_s > RAW_REF_S and stage.startswith(RAW_STAGES):
        lim *= raw_s / RAW_REF_S
    return float(lim)


# -- the run's lengths (pipeline.run_once sets them) and the stage.json the app reads ------------------------------
_RUN: dict = {"comp_s": None, "raw_s": None, "extras": None}
_STACK: list[dict] = []        # the running stages, outermost first (a stage inside a stage: S8.preview in S8 exports)
_LOCK = threading.Lock()


def begin_run(extras: str | os.PathLike | None, comp_s: float | None, raw_s: float | None) -> None:
    """A new run: its extras folder and its lengths (seconds; None when unknown)."""
    _RUN.update(extras=str(extras) if extras else None, comp_s=comp_s, raw_s=raw_s)
    with _LOCK:
        _STACK.clear()


def _write_state() -> None:
    ex = _RUN.get("extras")
    if not ex:
        return
    top = _STACK[-1] if _STACK else None
    data = dict(top, pid=os.getpid()) if top else {"stage": None, "pid": os.getpid()}
    try:
        p = Path(ex) / STATE_FILE
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass


def read_state(extras: str | os.PathLike) -> dict | None:
    """The running stage of a run ({stage, plain, started (time.time()), limit_s, message, pid}), None when none."""
    try:
        d = json.loads((Path(extras) / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get("stage") else None


def overdue(state: dict | None, grace_s: float, now: float | None = None) -> bool:
    """Has the stage of ``state`` run longer than its limit + grace_s?"""
    if not state:
        return False
    try:
        lim, t0 = float(state.get("limit_s") or 0), float(state["started"])
    except (KeyError, TypeError, ValueError):
        return False
    return lim > 0 and (time.time() if now is None else now) - t0 > lim + grace_s


def _kill_children() -> None:
    try:
        import psutil
        for c in psutil.Process(os.getpid()).children(recursive=True):
            with contextlib.suppress(Exception):
                c.kill()
    except Exception:  # noqa: BLE001 - no psutil: the app stops what is left
        pass


@contextlib.contextmanager
def watch(stage: str, extras: str | os.PathLike | None = None) -> Iterator[None]:
    """Run the block as ``stage`` under its time limit (see the module's text); ``extras``: the run's extras folder
    (its stage.json)."""
    if extras:
        _RUN["extras"] = str(extras)
    lim = limit_for(stage, _RUN.get("comp_s"), _RUN.get("raw_s"))
    msg = message(stage, lim)
    entry = {"stage": stage, "plain": plain(stage), "started": time.time(), "limit_s": lim, "message": msg}
    with _LOCK:
        _STACK.append(entry)
        _write_state()
    if lim <= 0:
        try:
            yield
        finally:
            with _LOCK:
                if entry in _STACK:
                    _STACK.remove(entry)
                _write_state()
        return
    tid = threading.get_ident()
    state = {"done": False, "fired": False}
    lock = threading.Lock()
    done = threading.Event()

    def watcher() -> None:
        if done.wait(lim):
            return
        with lock:
            if state["done"]:
                return
            state["fired"] = True
            log.error("%s (its limit; it normally takes far less) -- the edit stops here and the queue goes on",
                      msg)
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(tid), ctypes.py_object(StageTooLong))
        if done.wait(GRACE_S):
            return
        # still in the stage: stuck where Python cannot stop it (a call into C) -- end the process
        with contextlib.suppress(Exception):
            log.error("%s -- the step did not stop by itself (%s later): the edit ends here", msg,
                      _minutes(GRACE_S))
            for h in logging.getLogger("match_cuts").handlers:
                h.flush()
        with contextlib.suppress(Exception):
            print(f"match_cuts: ERROR: {msg}", file=sys.stderr, flush=True)
            sys.stdout.flush()
        _kill_children()
        os._exit(2)

    th = threading.Thread(target=watcher, name=f"match_cuts-stage-limit {stage}", daemon=True)
    th.start()
    try:
        yield
    except StageTooLong as e:
        if not state["fired"] or e.args:      # an inner stage's: as it is
            raise
        raise StageTooLong(msg) from None
    finally:
        with lock:
            state["done"] = True
            if state["fired"]:                # fired as the block ended: not raised yet -- taken back
                ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(tid), None)
        done.set()
        with _LOCK:
            if entry in _STACK:
                _STACK.remove(entry)
            _write_state()
