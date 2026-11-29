"""26 Nov (The Funniest Names In Key and Peele: "Deciding the cuts" ran over an hour instead of 1.5 min): the
segment DP's two O(n^2) parts answered faster with the same numbers, and every stage's time limit."""
from __future__ import annotations

import subprocess
import sys
import textwrap
import threading
import time
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from match_cuts import phase_solve as ps
from match_cuts import plain_reason as PR
from match_cuts import stage_limits as SL
from match_cuts.common import TooLong, time_limit
from match_cuts.segment import _cover_counts

TOOLS = Path(__file__).resolve().parents[1]


def test_cover_counts_is_the_table():
    rng = np.random.default_rng(3)
    for t in range(3000):
        m, n = int(rng.integers(0, 40)), int(rng.integers(1, 50))
        a = np.round(rng.normal(0, 5, m), int(rng.integers(0, 2)))
        b = a + np.round(rng.normal(1, 2, m), 1)          # some empty intervals (b < a)
        x = np.concatenate([np.round(rng.normal(0, 6, n), 1), rng.choice(np.r_[a, b, 0.0], 4)])   # ties
        if t % 5 == 0 and m:
            a[0] = np.nan
        if t % 7 == 0:
            x[-1] = np.nan
        table = ((a[None, :] <= x[:, None]) & (x[:, None] <= b[None, :])).sum(axis=1)
        assert np.array_equal(_cover_counts(a, b, x), table)


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_speed_ranges_are_the_exact_projection(seed):
    rng = np.random.default_rng(seed)
    cf, rf = Fraction(60), Fraction(24000, 1001)
    for trial in range(12):
        n = int(rng.integers(5, 160))
        v = float(rng.choice([0.0, 1.0, 1.2, 0.8, -1.0]))
        base = 5000 + np.floor(np.arange(n) * v * float(rf / cf) + rng.normal(0, 0.3, n)).astype(np.int64)
        if trial % 3 == 0:
            base[int(rng.integers(1, n)):] += int(rng.integers(-40, 40))      # a cut
        lo, hi = base - rng.integers(0, 3, n), base + rng.integers(0, 3, n)
        sr = ps.SpeedRanges(lo, hi, cf, rf)
        order = [(q, p) for p in range(2, n + 1, 2) for q in range(p - 1, -1, -2)]       # the DP's order
        order += [tuple(sorted(rng.choice(n + 1, 2, replace=False))) for _ in range(80)]   # any order
        for q, p in order:
            if p > q:
                want = ps.feasible_speed_range(np.arange(q, p), lo[q:p], hi[q:p], q, cf, rf, method="exact")
                assert sr.speed_range(q, p) == want, (trial, q, p)


def test_speed_ranges_refuse_bad_input():
    sr = ps.SpeedRanges([5, 9, 7], [6, 8, 9], 60, 24)
    assert sr.covers(0, 1) and not sr.covers(0, 2) and not sr.covers(2, 4) and not sr.covers(1, 1)


def test_one_long_shot_is_quick():
    """The real case: one 46 s shot at 1.2x with no cut, a candidate every 2 frames -- the DP asks for every range
    [q, p). Each answer is now a few vector operations, not every pair again."""
    n = 2800
    cf, rf = Fraction(60), Fraction(24000, 1001)
    j = np.floor(np.arange(n) * 1.2 * float(rf / cf)).astype(np.int64)
    sr = ps.SpeedRanges(j - 1, j + 1, cf, rf)
    t0 = time.perf_counter()
    for p in range(2400, n + 1, 50):
        for q in range(p - 1, -1, -3):
            assert sr.speed_range(q, p) is not None
    assert time.perf_counter() - t0 < 30.0


def test_limits_far_above_normal(monkeypatch):
    monkeypatch.delenv(SL.ENV, raising=False)
    assert SL.limit_for("S5.4-S6 segments+cutlist", hist={}) == 65 * 60
    assert SL.limit_for("S5.4-S6 segments+cutlist", hist={"S5.4-S6 segments+cutlist": 1800}) == 3 * 1800
    assert SL.limit_for("S5.4-S6 segments+cutlist", comp_s=120, hist={}) == 2 * 65 * 60     # a 2 min competitor
    assert SL.limit_for("S2 probe+conform", raw_s=3 * 3600, hist={}) == 2 * 90 * 60          # a 3 h RAW
    assert SL.limit_for("S5.4-S6 segments+cutlist", raw_s=3 * 3600, hist={}) == 65 * 60      # not a RAW stage
    assert SL.limit_for("S5.3 refine (refined box) 2", hist={}) == SL.LIMIT_S["S5.3 refine (refined box)"]
    assert SL.limit_for("S8.preview", hist={}) == SL.DEFAULT_S
    assert SL.limit_for("R2 audio", hist={}) == SL.DEFAULT_S
    for stage, lim in SL.LIMIT_S.items():
        assert lim >= 10 * 60, stage
    assert SL.LIMIT_S["S8 captions"] > 45 * 60          # above the captions step's own limit (it goes on without)
    monkeypatch.setenv(SL.ENV, "12")
    assert SL.limit_for("S9 verify") == 12.0


def test_history_max_reads_this_machine(tmp_path, monkeypatch):
    from match_cuts import eta
    monkeypatch.setattr(eta, "machine", lambda: "GPU A")
    f = tmp_path / "run_times.jsonl"
    f.write_text("\n".join([
        '{"machine": "GPU A", "stages": {"S9 verify": 100.0, "S3 proxies": 50.0}, "cached": ["S3 proxies"]}',
        '{"machine": "GPU A", "stages": {"S9 verify": 300.0}, "cached": []}',
        '{"machine": "GPU B", "stages": {"S9 verify": 9000.0}, "cached": []}',
        'not json']), encoding="utf-8")
    assert SL.history_max(f) == {"S9 verify": 300.0}


def test_message_plain_words():
    m = SL.message("S5.4-S6 segments+cutlist", 65 * 60)
    assert m == "this step took too long: Deciding the cuts (S5.4-S6 segments+cutlist) -- stopped after 1 h 05 min"


def test_a_stage_past_its_limit_stops_and_nothing_swallows_it(tmp_path, monkeypatch):
    monkeypatch.setenv(SL.ENV, "0.3")
    SL.begin_run(tmp_path, 46.0, 1275.0)
    seen = []
    t0 = time.perf_counter()
    with pytest.raises(SL.StageTooLong) as ei:
        with SL.watch("S5.4-S6 segments+cutlist"):
            assert SL.read_state(tmp_path)["stage"] == "S5.4-S6 segments+cutlist"
            while True:                        # the stage's own handlers, and the captions' ones, let it through
                try:
                    with time_limit(60, "an inner part"):
                        try:
                            sum(range(10000))
                        except Exception:  # noqa: BLE001
                            seen.append("exception")
                except (Exception, TooLong):  # noqa: BLE001
                    seen.append("too long")
    assert time.perf_counter() - t0 < 10
    assert str(ei.value).startswith("this step took too long: Deciding the cuts (S5.4-S6 segments+cutlist)")
    assert not seen
    assert SL.read_state(tmp_path) is None                # stage.json: no stage running any more


def test_a_quick_stage_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.setenv(SL.ENV, "5")
    SL.begin_run(tmp_path, None, None)
    with SL.watch("S0 env"):
        with SL.watch("S8.preview"):                      # a stage inside a stage
            assert SL.read_state(tmp_path)["stage"] == "S8.preview"
        assert SL.read_state(tmp_path)["stage"] == "S0 env"
    time.sleep(0.2)
    assert SL.read_state(tmp_path) is None
    assert not [t for t in threading.enumerate() if t.name.startswith("match_cuts-stage-limit")]


def test_a_stage_stuck_in_c_ends_the_process(tmp_path):
    """time.sleep is a call into C: the exception cannot reach it -- GRACE_S later the process ends itself."""
    script = tmp_path / "stuck.py"
    script.write_text(textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {str(TOOLS)!r})
        from match_cuts import stage_limits as SL
        SL.GRACE_S = 0.5
        with SL.watch("S3 proxies", {str(tmp_path)!r}):
            time.sleep(60)
        print("not stopped")
    """), encoding="utf-8")
    t0 = time.perf_counter()
    r = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=50,
                       env={**__import__("os").environ, SL.ENV: "0.5"})
    assert time.perf_counter() - t0 < 40
    assert r.returncode == 2 and "not stopped" not in r.stdout
    assert "match_cuts: ERROR: this step took too long: Making small copies to search in (S3 proxies)" in r.stderr


def test_overdue():
    st = {"stage": "S9 verify", "started": 1000.0, "limit_s": 60.0}
    assert not SL.overdue(st, 10, now=1065) and SL.overdue(st, 10, now=1071)
    assert not SL.overdue(None, 0) and not SL.overdue(dict(st, limit_s=0), 0, now=99999)


def test_the_row_says_it_in_plain_words():
    msg = SL.message("S5.4-S6 segments+cutlist", 65 * 60)
    r = PR.explain(f"some line\nmatch_cuts: ERROR: {msg}\nRun folder: C:\\x\n", "", 2)
    assert r.kind == PR.TOO_LONG and r.text == msg
    assert r.line().startswith("This step took too long: Deciding the cuts") and "Try again" in r.line()
    log = (f"2026-11-26 03:00:00,000 ERROR match_cuts {msg} (its limit; it normally takes far less) -- the edit "
           f"stops here and the queue goes on\n")
    r = PR.explain("", log, 1)                          # only the log has it (the app stopped the run)
    assert r.kind == PR.TOO_LONG and r.text == msg
