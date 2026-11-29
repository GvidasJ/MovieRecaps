"""29 Nov (your call): LouLaughs replaced by LeoKnowsYou (made from leoknows.psd; LouLaughs' folder moved to
assets/channels_old). LeoKnowsYou is a channel with NeueMontreal headlines at its PSD's place; a project made for
LouLaughs still opens, and its edit / template steps say "no channel" instead of failing in another way."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mr_app.core import channels as C  # noqa: E402
from mr_app.core import flow  # noqa: E402
from mr_app.core import motivation as M  # noqa: E402
from mr_app.core import projects as P  # noqa: E402
from mr_app.core import run as R  # noqa: E402

REPO = Path(__file__).resolve().parents[3]


def _leo() -> C.Channel:
    try:
        return C.find("LeoKnowsYou")
    except LookupError:
        pytest.skip("the LeoKnowsYou channel is not in assets/channels")


def test_leoknowsyou_is_a_channel_and_louLaughs_is_kept_in_channels_old():
    ch = _leo()
    assert (ch.name, ch.handle, ch.link) == ("LeoKnowsYou", "@LeoKnowsYou", "https://www.youtube.com/@LeoKnowsYou")
    assert ch.style == C.headline.DEFAULT_STYLE                              # NeueMontreal Bold, as in the PSD
    assert C.headline_anchor(ch) == (1085.5, 849.2)                         # the PSD's example headline's place
    assert flow.find_channel("LouLaughs") is None
    old = REPO / "assets" / "channels_old" / "LouLaughs"
    assert all((old / f).is_file() for f in ("channel.json", "template.png", "example.png", "watermark.png"))


def test_the_headline_lines_up_with_the_psds_example():
    """The app's headline on the template = the PSD's own (example.png) in the headline area, give or take a pixel."""
    import numpy as np
    from PIL import Image
    ch = _leo()
    img, lay = C.compose(ch, "The fact that this trick\nworked is hilarious 💀😭")
    assert lay.lines == ["The fact that this trick", "worked is hilarious 💀😭"] and not lay.shrunk
    ex = Image.open(ch.folder / "example.png").convert("RGBA")
    box = (150, 700, 2010, 1060)
    a = np.asarray(img.crop(box).convert("L")) < 128
    b = np.asarray(ex.crop(box).convert("L")) < 128
    assert (a & b).sum() / (a | b).sum() > 0.93                              # measured 0.966
    ya, xa = np.nonzero(a)
    yb, xb = np.nonzero(b)
    for p, q in ((xa.min(), xb.min()), (xa.max(), xb.max()), (ya.min(), yb.min()), (ya.max(), yb.max())):
        assert abs(int(p) - int(q)) <= 2


def test_the_short_name_order_and_colour():
    assert M.short_name("LeoKnowsYou") == "Leo" and M.short_name("leoknowsyou") == "Leo"
    assert M.short_name("LouLaughs") == "Lou"                                # old uploads keep theirs
    assert M.CHANNEL_ORDER[0] == "LeoKnowsYou" and "LouLaughs" not in M.CHANNEL_ORDER
    assert M.channel_order(["DanCuts", "LouLaughs", "LeoKnowsYou"]) == ["LeoKnowsYou", "DanCuts", "LouLaughs"]


def test_an_old_louLaughs_project_opens_and_says_no_channel(tmp_path):
    p = P.create(tmp_path / "projects", name="an old lou video")
    p.update(channel="LouLaughs", title="The fact that this was real is hilarious 😭")
    q = P.load(p.folder)                                                     # opens as before
    assert q.data["channel"] == "LouLaughs"
    job = SimpleNamespace(channel="LouLaughs", title=q.data["title"], project=q.folder)
    assert flow.template_for_job(job) == (None, None)                       # the tool's default frame, no watermark
    assert R.channel_music(job) == []
    with pytest.raises(flow.StepError, match="no channel 'LouLaughs'"):
        flow.template_step(q)
    with pytest.raises(flow.StepError):
        flow.default_template_step(q)
    assert P.load(q.folder).data["channel"] == "LouLaughs"                  # nothing of it was changed
