"""21 Dec: Topaz on the laptop is safe.

* Topaz never runs while an edit runs on this computer -- ANY edit: the queue's (as before), a Just cuts run, a
  compilation's part, a run started by hand: every running ``match_cuts`` process counts (``edit_running``).
* After a Topaz crash (code 3221225477 -- the GPU driver's "access violation" -- or any crash) the next try waits
  until the graphics card is free: no other big GPU process and most of its memory free (``wait_gpu_free``, from
  nvidia-smi). A computer without nvidia-smi does not wait.
"""
from __future__ import annotations

import os
import subprocess
import time
from typing import Callable

BIG_PROCESS_MB = 500                 # another process using this much of the graphics card: it is busy
FREE_SHARE = 0.70                    # ... and at least this much of its memory must be free
GPU_WAIT_S = 20 * 60.0               # a wait for the graphics card ends after this (the try goes on, said in the log)
GPU_LOOK_S = 10.0
CRASH_CODES = (3221225477, -1073741819)   # 0xC0000005 (access violation), as Windows / Python show it


def edit_running(me: int | None = None) -> str:
    """'' when no edit runs on this computer, else what runs (plain words). Never raises."""
    try:
        import psutil
    except Exception:  # noqa: BLE001
        return ""
    me = os.getpid() if me is None else me
    for pr in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            if pr.info["pid"] == me or "python" not in str(pr.info.get("name") or "").lower():
                continue
            cmd = " ".join(pr.info.get("cmdline") or [])
            if "pytest" in cmd:
                continue
            if "match_cuts" in cmd and ("batch" in cmd or "--run-dir" in cmd or " run " in f" {cmd} "
                                        or "-m match_cuts" in cmd):
                return f"an edit is running on this computer (process {pr.info['pid']})"
        except Exception:  # noqa: BLE001 - a process that ended meanwhile
            continue
    return ""


def gpu_state(run: Callable | None = None) -> dict | None:
    """{used_mb, total_mb, big: [(pid, name, mb)]} from nvidia-smi, or None when it can not be asked."""
    run = run or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=20))
    try:
        g = run(["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"])
        if g.returncode != 0 or not g.stdout.strip():
            return None
        used, total = (float(x) for x in g.stdout.strip().splitlines()[0].split(","))
        a = run(["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory", "--format=csv,noheader,nounits"])
        big = []
        for line in (a.stdout or "").strip().splitlines() if a.returncode == 0 else []:
            parts = [x.strip() for x in line.split(",")]
            if len(parts) >= 3:
                try:
                    mb = float(parts[2])
                except ValueError:
                    continue
                if mb >= BIG_PROCESS_MB:
                    big.append((parts[0], os.path.basename(parts[1]), mb))
        return {"used_mb": used, "total_mb": total, "big": big}
    except Exception:  # noqa: BLE001
        return None


def gpu_busy(state: dict | None) -> str:
    """'' when the graphics card is free (or can not be asked), else why not."""
    if not state:
        return ""
    if state["big"]:
        pid, name, mb = state["big"][0]
        return f"{name} (process {pid}) uses {mb:.0f} MB of the graphics card"
    if state["total_mb"] > 0 and state["used_mb"] > (1 - FREE_SHARE) * state["total_mb"]:
        return f"the graphics card's memory is {state['used_mb']:.0f} of {state['total_mb']:.0f} MB used"
    return ""


def wait_gpu_free(cancel=None, say: Callable[[str], None] | None = None, wait_s: float = GPU_WAIT_S,
                  look_s: float = GPU_LOOK_S, state: Callable[[], dict | None] = gpu_state) -> str:
    """After a crash: wait until the graphics card is free (and no edit runs here). Returns '' when free, else why
    it still was not after ``wait_s`` (the caller goes on anyway)."""
    end = time.monotonic() + wait_s
    why = ""
    while True:
        why = gpu_busy(state()) or edit_running()
        if not why:
            return ""
        if say is not None:
            say(f"waiting for the graphics card after Topaz crashed: {why}")
        if time.monotonic() >= end or (cancel is not None and cancel.is_set()):
            return why
        if cancel is not None:
            if cancel.wait(look_s) if hasattr(cancel, "wait") else time.sleep(look_s):
                return why
        else:
            time.sleep(look_s)


def is_crash(text: str) -> bool:
    t = str(text)
    return any(str(c) in t for c in CRASH_CODES) or "crash" in t.lower() or "access violation" in t.lower()
