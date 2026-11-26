"""24 Nov (The Funniest Note In Its Always Sunny, the laptop: the edit hung in S8 captions, 33 min and 12+ min, one
CPU core busy): a competitor caption of 51 words reached rule 6 (length), and caption_rules._best_split tried every
way to cut it into 2 pieces, then 3, ... -- about 10^11 ways before 13 pieces fit. Now the fewest pieces is counted
first and only those splits are searched (the same split as before, in a moment). And every part of the captions
step has a time limit (common.time_limit): a part that runs too long stops with a warning and the edit finishes."""
from __future__ import annotations

import itertools
import random
import time
from fractions import Fraction
from types import SimpleNamespace

import pytest

from match_cuts import caption_rules as R, captions as C, pipeline
from match_cuts.common import TooLong, time_limit

FPS = Fraction(60)
VOCAB = ("a the to of and I it is you me no so energy charlie hate why actually hilarious wonderful note "
         "philadelphia extraordinarily mm what").split()


def _old_best_split(toks):
    """caption_rules._best_split before 24 Nov: every combination."""
    n = len(toks)
    for parts in range(2, n + 1):
        best = None
        for cuts in itertools.combinations(range(1, n), parts - 1):
            bounds = (0,) + cuts + (n,)
            pieces = [toks[a:b] for a, b in zip(bounds, bounds[1:])]
            lens = [len(" ".join(t.text for t in p)) for p in pieces]
            if any(ln > C.MAX_CHARS or len(p) > C.MAX_WORDS for ln, p in zip(lens, pieces)):
                continue
            weak = sum(1 for p in pieces[:-1] if len(p) > 1 and C.is_weak(p[-1].text))
            score = (weak, max(lens) - min(lens))
            if best is None or score < best[0]:
                best = (score, list(cuts))
        if best is not None:
            return best[1]
    return None


def _toks(words):
    return [R.Tok(w, w, None) for w in words]


def test_the_split_is_the_same_as_trying_every_combination():
    rnd = random.Random(24)
    for _ in range(800):
        toks = _toks(rnd.choice(VOCAB) for _ in range(rnd.randint(1, 12)))
        assert R._best_split(toks) == _old_best_split(toks), [t.text for t in toks]


def test_a_word_too_long_for_any_piece_is_no_split():
    assert R._best_split(_toks(["so", "extraordinarilyfunnyhaha", "ok"])) is None
    assert R._best_split(_toks(["one"])) is None


def test_a_51_word_competitor_caption_is_split_in_a_moment():
    rnd = random.Random(7)
    words = [rnd.choice(VOCAB) for _ in range(51)]
    text = " ".join(words)
    cap = C.Caption(text, 0, 60, "competitor", info={"score": 0.99, "agreement": 1.0, "reads": 4})
    t0 = time.monotonic()
    out, rep = R.enforce([cap], FPS, "competitor", None, keep_groups=True)
    assert time.monotonic() - t0 < 10.0                         # before: days
    assert len(out) >= 13
    assert all(len(c.text) <= C.MAX_CHARS and len(c.text.split()) <= C.MAX_WORDS for c in out)
    assert " ".join(c.text for c in out).lower().split() == text.lower().split()


def test_time_limit_stops_a_loop_even_inside_except_exception():
    t0 = time.monotonic()
    with pytest.raises(TooLong, match="the loop took longer than"):
        with time_limit(0.5, "the loop"):
            while True:
                try:
                    sum(range(1000))
                except Exception:  # noqa: BLE001 - must not swallow the stop
                    pass
    assert time.monotonic() - t0 < 5.0


def test_time_limit_in_time_is_quiet_and_nested_limits_keep_their_names():
    with time_limit(0.3, "quick"):
        pass
    time.sleep(0.6)                                             # nothing raised later
    with pytest.raises(TooLong, match="inner"):
        with time_limit(30, "outer"):
            with time_limit(0.3, "inner"):
                while True:
                    pass


def test_a_captions_step_that_runs_too_long_warns_and_the_edit_goes_on(monkeypatch):
    def forever(ctx):
        while True:
            pass

    monkeypatch.setitem(C.PART_LIMIT_S, "captions", 0.5)
    monkeypatch.setattr(C, "run_captions", forever)
    warned = []
    ctx = SimpleNamespace(cfg=SimpleNamespace(action_captions=False), paths={}, captions=None, warn=warned.append)
    t0 = time.monotonic()
    pipeline.stage_captions(ctx)
    assert time.monotonic() - t0 < 5.0
    assert "TooLong" in ctx.captions["error"] and "the captions took longer than" in ctx.captions["error"]
    assert warned and warned[0].startswith("captions.srt not written: TooLong")
    assert "captions" not in ctx.paths


def test_the_after_pass_too_long_keeps_the_captions(monkeypatch):
    def forever(ctx):
        while True:
            pass

    monkeypatch.setitem(C.PART_LIMIT_S, "after-pass", 0.5)
    monkeypatch.setattr(C, "run_captions", lambda ctx: {"path": "x.srt"})
    monkeypatch.setattr(pipeline, "post_captions_step", forever)
    warned = []
    ctx = SimpleNamespace(cfg=SimpleNamespace(action_captions=False), paths={}, captions=None, warn=warned.append)
    pipeline.stage_captions(ctx)
    assert ctx.paths["captions"] == "x.srt"
    assert "after-pass took longer than" in ctx.captions["post"]["error"]
    assert any("the captions stay as written" in w for w in warned)
