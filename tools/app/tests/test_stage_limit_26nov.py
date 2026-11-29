"""26 Nov: when the tool cannot stop a stage that passed its time limit itself, the app stops the run (the whole
process tree), its log and its row say "this step took too long: <the step>", and the queue goes on."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from match_cuts import stage_limits as SL

from mr_app.core import results
from mr_app.core.run import JobRun


def _fake_run(tmp_path: Path, started: float, limit_s: float) -> tuple[JobRun, Path]:
    run = tmp_path / "edit"
    extras = run / "extras"
    extras.mkdir(parents=True)
    (extras / "match_cuts.log").write_text("2026-11-26 02:16:12,120 INFO match_cuts == S5.4-S6 segments+cutlist\n",
                                           encoding="utf-8")
    (extras / SL.STATE_FILE).write_text(json.dumps({
        "stage": "S5.4-S6 segments+cutlist", "plain": "Deciding the cuts", "started": started, "limit_s": limit_s,
        "message": SL.message("S5.4-S6 segments+cutlist", limit_s), "pid": 1}), encoding="utf-8")
    jr = JobRun.__new__(JobRun)                      # only what _stop_if_too_long reads
    jr.run_dir, jr.t0 = run, started - 60.0
    jr.proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    return jr, extras


def test_the_app_stops_a_run_past_its_limit(tmp_path):
    now = time.time()
    jr, extras = _fake_run(tmp_path, now - 65 * 60 - SL.APP_GRACE_S - 5, 65 * 60)
    try:
        jr._stop_if_too_long()
        jr.proc.wait(timeout=30)                     # stopped
        assert jr.too_long.startswith("this step took too long: Deciding the cuts")
        log = (extras / "match_cuts.log").read_text(encoding="utf-8")
        assert "ERROR match_cuts this step took too long: Deciding the cuts" in log and "the app stopped" in log
        code, stderr = jr.too_long_result(jr.proc.returncode, "")
        assert code == 2 and stderr == f"match_cuts: ERROR: {jr.too_long}\n"
        res = results.read_result(jr.run_dir, code, "", stderr)
        assert res["label"] == results.FAIL and res.get("reason_kind") == "too long"
        assert results.short(res).startswith("This step took too long: Deciding the cuts")
        assert results.stopped_by_itself(res)        # its row offers Try again
    finally:
        if jr.proc.poll() is None:
            jr.proc.kill()


def test_the_app_leaves_a_run_within_its_limit(tmp_path):
    now = time.time()
    jr, _ = _fake_run(tmp_path, now - 30 * 60, 65 * 60)
    try:
        jr._stop_if_too_long()
        assert jr.proc.poll() is None and not getattr(jr, "too_long", "")
    finally:
        jr.proc.kill()


def test_an_old_stage_file_of_a_paused_run_is_not_this_run(tmp_path):
    now = time.time()
    jr, _ = _fake_run(tmp_path, now - 10 * 3600, 65 * 60)
    jr.t0 = now                                      # this run (a Resume) began after that stage
    try:
        jr._stop_if_too_long()
        assert jr.proc.poll() is None and not getattr(jr, "too_long", "")
    finally:
        jr.proc.kill()
