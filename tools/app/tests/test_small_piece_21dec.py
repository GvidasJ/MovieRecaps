"""21 Dec: small Topaz pieces always. "Patrick Janes Animal Test In The Mentalist": keep_piece failed ("the piece has
2993 frames, not 3000"), the edit's clips were spread over most of the 43.5 min episode, and the Topaz piece became the
whole episode (over 5 GB). A piece is never longer than 3 minutes of footage now; a longer one is not sent and the row
says why."""
from __future__ import annotations

import sys
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "match_cuts"))

from mr_app.core import enhance as E  # noqa: E402
from mr_app.core import enhance_swap as ES  # noqa: E402
from mr_app.core import projects as PJ  # noqa: E402


@pytest.fixture
def zips(monkeypatch):
    made: list = []
    monkeypatch.setattr(ES, "zip_when_done", lambda project: made.append(Path(project)))
    return made


def _spread(tmp_path, monkeypatch, every):
    p = PJ.create(tmp_path / "projects", name="patrick")
    p.update(enhance={"state": "skipped", "why": "Topaz comes after the edit", "after_edit": True})
    media = tmp_path / "episode.mp4"
    media.write_bytes(b"x")
    monkeypatch.setattr(ES, "outside", lambda project: {
        "need": every, "every": every, "media": media, "groups": [], "fps": Fraction(24), "start": None,
        "frames": 0, "rec": PJ.load(project).data["enhance"], "rates": {Fraction(60)}})
    made = []
    monkeypatch.setattr(E, "make_piece", lambda *a, **k: made.append((a, k)) or {"start_frame": 0, "fps": "24"})
    return p, made


def test_clips_spread_over_the_episode_send_only_their_played_parts(tmp_path, monkeypatch, zips):
    """21 Dec (second hour): one clip at 2:00, one at 31:00 -- the piece holds only the two played parts, joined; the
    project keeps them as ranges of the long stretch (the swap maps every clip as before)."""
    p, made = _spread(tmp_path, monkeypatch, [(2 * 60 * 24, 2 * 60 * 24 + 48), (31 * 60 * 24, 31 * 60 * 24 + 48)])
    joined = []

    def fake_joined(media, name, folder, parts, fps, **k):
        joined.append(parts)
        n = sum(b - a for a, b in parts)
        return {"frames": n, "fps": str(fps), "duration": n / float(fps), "width": 1920, "height": 1080,
                "joined": True, "where": "2 played parts"}
    monkeypatch.setattr(E, "make_joined_piece", fake_joined)
    r = ES.cover_all(p.folder)
    assert r["ok"] and r["clips"] == 2, r
    assert made == []                                                  # never the long stretch
    parts = joined[0]
    assert len(parts) == 2 and sum(b - a for a, b in parts) / 24 < 30  # 2 s each + 1 s around + 10 s at the ends
    assert parts[0][1] < 3 * 60 * 24 and parts[1][0] > 30 * 60 * 24
    rec = PJ.load(p.folder).data["enhance"]
    info = rec["piece"]
    assert rec["state"] == "sent" and info["joined"] and len(info["ranges"]) == 2
    S = info["start_frame"]
    assert [[S + a, S + b] for a, b in info["ranges"]] == [list(x) for x in parts]   # the same frames, both ways
    assert info["frames"] / 24 > 28 * 60                               # the stretch the ranges are counted in


def test_played_parts_over_3_minutes_are_not_sent_and_the_row_says_why(tmp_path, monkeypatch, zips):
    every = [(k * 60 * 24, k * 60 * 24 + 20 * 24) for k in range(2, 32, 3)]   # 10 clips of 20 s: 3:40 played
    p, made = _spread(tmp_path, monkeypatch, every)
    monkeypatch.setattr(E, "make_joined_piece", lambda *a, **k: made.append(a))
    r = ES.cover_all(p.folder)
    assert not r["ok"] and E.TOO_LONG_TEXT in r["why"] and "the edit plays" in r["why"], r
    assert made == []
    rec = PJ.load(p.folder).data["enhance"]
    assert rec["state"] == "skipped" and E.TOO_LONG_TEXT in rec["why"] and not rec.get("after_edit")
    assert zips == [p.folder]
    assert not E._resend_wanted(PJ.load(p.folder), rec)                # noqa: SLF001 - the sweep does not retry it


def test_make_joined_piece_cuts_exactly_the_played_frames(tmp_path):
    """A real (small) video: two parts cut out and joined -- exactly their frames, back to back in the json."""
    import subprocess
    from match_cuts import excerpt as X
    from match_cuts.common import ffmpeg_bin
    src = tmp_path / "raw.mp4"
    subprocess.run([ffmpeg_bin(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24:d=20",
                    "-c:v", "libx264", "-g", "48", "-pix_fmt", "yuv420p", str(src)], check=True)
    info = E.make_joined_piece(src, "j_all", tmp_path / "Enhance", [(24, 72), (240, 300)], "24")
    nm = E.names(tmp_path / "Enhance", "j_all")
    assert X._frames_in(nm.piece) == 108 == info["frames"]            # noqa: SLF001
    assert info["ranges"] == [[0, 48], [48, 108]] and info["joined"]
    assert E.read_info(nm.info)["ranges"] == [[0, 48], [48, 108]]
    assert sorted(f.name for f in nm.folder.iterdir()) == sorted([nm.piece.name, nm.info.name])   # no left-overs


def test_clips_close_together_still_go(tmp_path, monkeypatch, zips):
    p, made = _spread(tmp_path, monkeypatch, [(2 * 60 * 24, 2 * 60 * 24 + 48), (3 * 60 * 24, 3 * 60 * 24 + 48)])
    ES.cover_all(p.folder)
    assert len(made) == 1
    a_s, b_s = made[0][0][3]
    assert b_s - a_s <= E.MAX_SEND_S and a_s == pytest.approx(110.0) and b_s == pytest.approx(192.0)


def test_make_piece_refuses_a_long_span_before_reading_the_raw(tmp_path):
    with pytest.raises(E.EnhanceError, match="too long for Topaz"):
        E.make_piece(tmp_path / "nothing.mp4", "x_all", tmp_path / "Enhance", (60.0, 60.0 + 40 * 60))


def test_keyframes_far_apart_make_an_encoded_piece_of_the_exact_window(tmp_path, monkeypatch):
    """A 2:50 span whose keyframes would make the copy 3:40: the exact window, encoded, instead."""
    from match_cuts import excerpt as X
    from match_cuts.excerpt import Plan
    m = SimpleNamespace(rate=Fraction(24), duration=2600.0, frames=2600 * 24, why="", keyframes=[(0, 0, 0)],
                        a_channels=2, width=1920, height=1080)
    monkeypatch.setattr(X, "movie_facts", lambda raw: m)
    monkeypatch.setattr(E, "_span_plan", lambda *a, **k: Plan(100 * 24, 320 * 24, 0, 0, [130.0]))
    got = []
    monkeypatch.setattr(E, "_encoded_piece", lambda raw, places, max_s, *a, **k: got.append((places, max_s, a[3]))
                        or {"ok": 1})
    E.make_piece(tmp_path / "ep.mp4", "x_all", tmp_path / "Enhance", (130.0, 300.0))
    assert got and got[0][1] <= E.MAX_SEND_S and "more than 3:00" in got[0][2]
