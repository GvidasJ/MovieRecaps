"""21 Dec: "No Topaz" means no Topaz. On 20 Dec Topaz crashed (code 3221225477) on a video set to "No Topaz" and the
retry sent a new piece (_all2): project.update merges, so the failure wrote state "failed" while no_topaz stayed True,
and the retry ladder only looked at the state. Every path that sends a piece (edit end, retry ladder, sweep,
compilation) now reads no_topaz from project.json right before sending."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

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


@pytest.fixture
def no_send(monkeypatch):
    """Any piece made would be a bug: make_piece and cover_all's inner part are watched."""
    made: list = []
    real = E.make_piece

    def watch_make(*a, **k):
        made.append(("make_piece", a, k))
        return real(*a, **k)
    monkeypatch.setattr(E, "make_piece", watch_make)
    return made


def _crashed_after_no_topaz(tmp_path: Path) -> PJ.Project:
    """20 Dec's project: No Topaz pressed (no_topaz True), then Topaz's crash wrote state "failed" over "off"."""
    p = PJ.create(tmp_path / "projects", name="patrick")
    p.update(enhance={"state": "off", "why": E.NO_TOPAZ_TEXT, "no_topaz": True, "name": "patrick_all",
                      "folder": str(tmp_path / "Enhance"), "redos": 0})
    p.update(enhance={"state": "failed", "why": "Topaz could not enhance it: code 3221225477"})
    return PJ.load(p.folder)


def test_the_retry_ladder_sends_nothing_and_the_state_goes_back_to_off(tmp_path, zips, no_send, monkeypatch):
    p = _crashed_after_no_topaz(tmp_path)
    called = []
    monkeypatch.setattr(ES, "_cover_all", lambda *a, **k: called.append(a) or {"ok": True, "clips": 3})
    r = E._again(p.folder, "Topaz could not enhance it: code 3221225477")      # noqa: SLF001
    assert r["state"] == "failed" and E.NO_TOPAZ_TEXT in r["why"]
    assert called == [] and no_send == []
    assert PJ.load(p.folder).data["enhance"]["state"] == "off"
    assert zips == [p.folder]                                                # the video finishes with its zip


def test_cover_all_reads_project_json_again_and_sends_nothing(tmp_path, no_send):
    p = _crashed_after_no_topaz(tmp_path)
    r = ES.cover_all(p.folder)
    assert r["ok"] and r["clips"] == 0 and r["why"] == E.NO_TOPAZ_TEXT
    assert no_send == []


def test_cover_all_with_a_copy_loaded_before_no_topaz_still_sends_nothing(tmp_path, no_send, monkeypatch):
    """The row loaded the project before No Topaz was pressed; outside() says clips need a piece -- the read right
    before make_piece stops it."""
    p = PJ.create(tmp_path / "projects", name="race")
    p.update(enhance={"state": "failed", "why": "Topaz could not enhance it: code 3221225477", "redos": 0})
    media = tmp_path / "raw.mp4"
    media.write_bytes(b"x")
    from fractions import Fraction

    def fake_outside(project):
        PJ.load(project).update(enhance={"state": "off", "no_topaz": True, "why": E.NO_TOPAZ_TEXT})  # pressed now
        return {"need": [(0, 24)], "every": [(0, 24)], "media": media, "groups": [], "fps": Fraction(24),
                "start": None, "frames": 0, "rec": {"state": "failed", "redos": 0}, "rates": {Fraction(24)}}
    monkeypatch.setattr(ES, "outside", fake_outside)
    r = ES.cover_all(p.folder)
    assert r["clips"] == 0 and no_send == []


def test_make_piece_itself_refuses(tmp_path):
    p = _crashed_after_no_topaz(tmp_path)
    with pytest.raises(E.EnhanceError, match="No Topaz"):
        E.make_piece(tmp_path / "raw.mp4", "patrick_all2", tmp_path / "Enhance", (0.0, 10.0), project=p.folder)


def test_the_sweep_does_not_send_it_again(tmp_path, no_send, monkeypatch):
    p = _crashed_after_no_topaz(tmp_path)
    called = []
    monkeypatch.setattr(ES, "cover_all", lambda *a, **k: called.append(a) or {"ok": True, "clips": 1})
    assert not E._resend_wanted(p, p.data["enhance"])                          # noqa: SLF001
    assert not E._resend(p, p.data["enhance"])                                 # noqa: SLF001
    assert E.sweep([tmp_path / "projects"]) == [] or called == []
    assert called == []


def test_the_compilation_does_not_send_it(tmp_path, monkeypatch):
    from mr_app.core import compilation_parts as CP
    p = _crashed_after_no_topaz(tmp_path)
    called = []
    monkeypatch.setattr(ES, "cover_all", lambda *a, **k: called.append(a) or {"ok": True, "clips": 1})

    class Part:
        project = str(p.folder)
    r = CP.send_piece(Part())
    assert not r["ok"] and r["why"] and called == []


def test_topaz_again_lets_it_go_again(tmp_path, monkeypatch):
    p = _crashed_after_no_topaz(tmp_path)
    monkeypatch.setattr(ES, "cover_all", lambda *a, **k: {"ok": True, "clips": 0, "why": "nothing to send"})
    E.topaz_again(p.folder)
    assert E.topaz_refused(p.folder) == ""


# ---------------------------------------------------------------------------------------------------------------------
# 21 Dec, job 5: "No Topaz" and "Topaz again" on the row in every state (also while the edit runs, after a FAIL)
# ---------------------------------------------------------------------------------------------------------------------
from test_newvideo_ui import COMP, page  # noqa: E402,F401 - the New video page fixture


@pytest.mark.parametrize("state", ["WORKING", "SENT", "FAILED", "STOPPED", "DONE"])
def test_the_buttons_are_there_in_every_state(page, tmp_path, state):  # noqa: F811
    from mr_app.tools import download_tool as D
    p = PJ.create(tmp_path / "projects", competitor_url=COMP, raw_url="https://youtu.be/AbCdEf12345")
    it = D.Item(COMP, raw_url="https://youtu.be/AbCdEf12345", project=p.folder, name=p.folder.name,
                state=getattr(D, state))
    it.enhance = True                                    # no Topaz step yet: the edit runs / failed
    page.items.append(it)
    row = D.VideoRow(page, it)
    page.rows[it.id] = row
    row.refresh()
    assert not row.b_notopaz.isHidden() and row.b_topaz_again.isHidden()
    it.steps["enhance"] = D.Step(D.S_NOTE, 1.0, D.NO_TOPAZ_TEXT, None)   # pressed: now "Topaz again"
    row.refresh()
    assert row.b_notopaz.isHidden() and not row.b_topaz_again.isHidden()


def test_no_topaz_pressed_while_the_edit_runs_holds_after_the_edit(tmp_path, zips, no_send):
    """No Topaz before any piece: the project is off, and the edit's end sends nothing."""
    p = PJ.create(tmp_path / "projects", name="running")
    r = E.no_topaz(p.folder)
    assert r["ok"] and E.topaz_refused(p.folder)
    assert ES.cover_all(p.folder)["clips"] == 0 and no_send == []
