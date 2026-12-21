"""21 Dec (The Smoothest Undercover Agent In The Mentalist: Topaz enhanced it 3 times, 1h15 each, every result was
refused, and it went a 4th time):

* why: the parts of a JOINED piece touch, ``valid_ranges`` refused parts that touch, so the laptop enhanced the piece
  in one go (5583 frames) while the project expected its 8 parts (5585);
* one Topaz run per video: only once after its edit, then only when you press "Topaz again"."""
from __future__ import annotations

import sys
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "match_cuts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from mr_app.core import enhance as E  # noqa: E402
from mr_app.core import enhance_swap as ES  # noqa: E402
from mr_app.core import projects as PJ  # noqa: E402
from test_topaz_parts_18nov import SPANS, _edit, _shown, movie, topaz  # noqa: E402,F401 - the fixtures too

SHOWN = [("file-enhanced", 600, 719), ("file-enhanced", 720, 779), ("file-enhanced", 3600, 3719)]
FPS = "24000/1001"
SRC = [[0, 356], [520, 700], [938, 1116], [1581, 1668], [1874, 2758], [6879, 7040], [8017, 8095], [8686, 8994]]


def _infos() -> tuple[dict, dict]:
    """The real piece of 21 Dec: as the laptop read it (back to back) and as the project keeps it (with gaps)."""
    rs, at = [], 0
    for a, b in SRC:
        rs.append([at, at + b - a])
        at += b - a
    return ({"joined": True, "fps": FPS, "frames": at, "duration": 93.093, "width": 1920, "height": 1080,
             "ranges": rs}, {"joined": True, "fps": FPS, "frames": 8994, "duration": 375.12475, "width": 1920,
                             "height": 1080, "ranges": SRC})


def _joined(tmp_path, movie, monkeypatch):
    p = _edit(tmp_path, movie, SPANS)
    monkeypatch.setattr(E, "MAX_SEND_S", 60.0)            # the stretch is "too long": only the played parts, joined
    r = ES.cover_all(p.folder)
    assert r["ok"] and r["clips"] == 3, r
    rec = PJ.load(p.folder).data["enhance"]
    assert rec["piece"]["joined"] and len(rec["piece"]["ranges"]) == 2
    return p, E.names(rec["folder"], rec["name"])


def test_the_laptop_and_the_project_count_the_same_parts():
    laptop, project = _infos()
    assert len(E.valid_ranges(laptop)) == 8 == len(E.valid_ranges(project))
    assert E.ranges_out_frames(laptop) == 5585 == E.ranges_out_frames(project)
    assert E.valid_ranges(dict(laptop, joined=False)) == []             # any other piece: touching parts are not sound
    assert E.valid_ranges(dict(laptop, ranges=[[0, 356], [300, 536]])) == []                  # nor ones that overlap


@pytest.mark.parametrize("frames, ok", [(5583, True), (5586, True), (5585, True), (5300, False), (5700, False)])
def test_the_three_refused_results_are_accepted_now(tmp_path, monkeypatch, frames, ok):
    f = tmp_path / "x.mp4"
    f.write_bytes(b"x")
    monkeypatch.setattr(E, "_probe", lambda path: {"width": 3840, "height": 2160, "r_frame_rate": "60/1",
                                                   "nb_read_packets": frames, "start_time": "0.0"})
    monkeypatch.setattr(E, "_run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""))
    for info in _infos():
        chk = E.check_enhanced(f, info)
        assert chk["ok"] is ok, chk
        assert not ok or (chk["ranged"] and bool(chk.get("joined_whole")) is (frames != 5585))


def test_a_joined_piece_is_enhanced_part_by_part_and_every_clip_shows_its_own_frames(tmp_path, movie, topaz,
                                                                                      monkeypatch):
    p, nm = _joined(tmp_path, movie, monkeypatch)
    job = E.Worker(nm.folder).once()
    assert job.state == "done" and not job.note, (job.why, job.note)
    w = E.watch(p.folder)
    assert w["state"] == "used" and w["swapped"] and "3 of 3 V1 clips" in w["text"], w
    assert _shown(PJ.load(p.folder), movie) == SHOWN


def test_a_joined_piece_enhanced_in_one_go_is_used_too_and_frame_exact(tmp_path, movie, topaz, monkeypatch):
    """What the laptop did on 21 Dec (its app does not take the parts): used, no second run."""
    p, nm = _joined(tmp_path, movie, monkeypatch)
    with monkeypatch.context() as m:
        m.setattr(E, "valid_ranges", lambda info: [])
        assert E.Worker(nm.folder).once().state == "done"
    w = E.watch(p.folder)
    assert w["state"] == "used" and w["swapped"] and "3 of 3 V1 clips" in w["text"], w
    assert _shown(PJ.load(p.folder), movie) == SHOWN
    assert E.waiting_pieces(nm.folder) == []


def test_joined_whole_at_does_not_drift():
    laptop, project = _infos()
    at = E.joined_whole_at(project)
    assert at == E.joined_whole_at(laptop) and at[0] == 0
    assert at[-1] == Fraction(2232 - 308) * 60 / Fraction(FPS)


def test_clips_left_outside_do_not_send_a_second_piece(tmp_path, monkeypatch):
    """swap_in leaves a clip on the normal RAW: said on the row, nothing goes to Topaz."""
    p = PJ.create(tmp_path / "projects", name="v")
    (p.folder / "edit").mkdir()
    (p.folder / "edit" / "1_edit.xml").write_text("<xmeml/>", encoding="utf-8")
    p.set_step("edit", PJ.DONE, result="PASS", run_dir=str(p.folder / "edit"))
    enh = tmp_path / "Enhance"
    enh.mkdir()
    p.update(enhance={"state": "sent", "folder": str(enh), "name": "v_all", "sent": 1.0, "piece": {}})
    E.names(enh, "v_all").enhanced.write_bytes(b"x")
    sent = []
    monkeypatch.setattr(ES, "_cover_all", lambda *a, **k: sent.append(1) or {"ok": True, "clips": 1})
    monkeypatch.setattr(E, "take_back", lambda *a, **k: {"ok": True, "check": {}})
    monkeypatch.setattr(ES, "swap_in", lambda *a, **k: {"ok": True, "kept": 2, "swapped": 5,
                                                        "text": f"5 of 7 -- 2 clip(s) {ES.LEFT_TEXT}"})
    for state in ("sent", "late"):
        p.update(enhance={"state": state})
        w = E.watch(p.folder)
        assert w["state"] == "used" and w["swapped"] and ES.LEFT_TEXT in w["text"], w
    assert sent == []


@pytest.mark.parametrize("state", ["sent", "late", "used", "failed"])
def test_a_new_edit_of_a_video_that_had_its_run_sends_nothing(tmp_path, monkeypatch, state):
    p = PJ.create(tmp_path / "projects", name="v")
    p.update(enhance={"state": state})
    monkeypatch.setattr(ES, "outside", lambda project: pytest.fail("it must not even look"))
    assert ES.cover_all(p.folder) == {"ok": True, "why": ES.ONE_RUN_TEXT, "clips": 0}
    p.update(enhance={"state": "skipped", "after_edit": True, "topaz_ran": True})       # (made again from the start)
    assert ES.cover_all(p.folder)["why"] == ES.ONE_RUN_TEXT


def test_topaz_again_does_not_send_a_piece_that_is_still_in_the_line(tmp_path):
    p = PJ.create(tmp_path / "projects", name="v")
    enh = tmp_path / "Enhance"
    enh.mkdir()
    nm = E.names(enh, "v_all")
    nm.piece.write_bytes(b"piece")
    nm.info.write_text("{}", encoding="utf-8")
    p.update(enhance={"state": "late", "folder": str(enh), "name": "v_all", "sent": 1.0})
    r = E.topaz_again(p.folder)
    assert r["ok"] and r["text"] == E.WITH_TOPAZ_TEXT and nm.piece.is_file()
    assert PJ.load(p.folder).data["enhance"]["state"] == "sent"


@pytest.mark.parametrize("frames, starts", [(900, 1), (-1, 2)])
def test_topaz_that_worked_and_crashed_does_not_start_over(tmp_path, monkeypatch, frames, starts):
    from mr_app.core import gpu_turn as G
    calls = []

    def once(*a, **k):
        calls.append(1)
        e = E.EnhanceError("Topaz stopped (code 3221225477)")
        e.frames = frames
        raise e
    monkeypatch.setattr(E, "_run_topaz_once", once)
    monkeypatch.setattr(G, "wait_gpu_free", lambda cancel=None, **k: "")
    with pytest.raises(E.EnhanceError):
        E._topaz_tries(tmp_path / "a.mp4", tmp_path / "b.mp4", 1000, SimpleNamespace())    # noqa: SLF001
    assert len(calls) == starts


def test_parts_that_came_out_wrong_after_topaz_ran_do_not_start_the_whole_piece(tmp_path, movie, topaz, monkeypatch):
    p = _edit(tmp_path, movie, SPANS)
    assert ES.cover_all(p.folder)["clips"] == 3
    rec = PJ.load(p.folder).data["enhance"]
    monkeypatch.setattr(E, "_part_starts_right", lambda *a, **k: "its first frame shows the piece's frame 1, not 0")
    runs = []
    real = E.run_topaz
    monkeypatch.setattr(E, "run_topaz", lambda *a, **k: runs.append(k.get("part")) or real(*a, **k))
    job = E.Worker(Path(rec["folder"])).once()
    assert job.state == "failed" and "did not come out right" in job.why and len(runs) == 1 and runs[0]


def test_a_run_cut_off_by_a_closed_app_goes_on_as_the_same_run(tmp_path, movie, topaz):
    """The one exception: the piece stays in the line, the next worker takes the same piece -- no new one is made."""
    p = _edit(tmp_path, movie, SPANS)
    assert ES.cover_all(p.folder)["clips"] == 3
    rec = PJ.load(p.folder).data["enhance"]
    nm = E.names(rec["folder"], rec["name"])
    stop = E.threading.Event()
    stop.set()
    assert E.enhance_one(nm, E.take(nm), cancel=stop).why == "stopped"
    assert nm.piece.is_file() and not nm.failed.exists()
    assert E.Worker(nm.folder).once().state == "done" and E.watch(p.folder)["swapped"]
    assert len(PJ.load(p.folder).data["enhance"]["tries"]) == 1


from test_newvideo_ui import COMP, page  # noqa: E402,F401 - the New video page fixture


def test_the_row_offers_topaz_again_after_a_run_that_did_not_work(page, tmp_path):  # noqa: F811
    from mr_app.tools import download_tool as D
    p = PJ.create(tmp_path / "projects", competitor_url=COMP, raw_url="https://youtu.be/AbCdEf12345")
    it = D.Item(COMP, raw_url="https://youtu.be/AbCdEf12345", project=p.folder, name=p.folder.name, state=D.DONE)
    it.enhance = True
    page.items.append(it)
    row = page.rows[it.id] = D.VideoRow(page, it)

    def shown(state, text) -> bool:
        it.steps["enhance"] = D.Step(state, 1.0, text, None)
        row.refresh()
        return not row.b_topaz_again.isHidden()
    assert shown(D.S_NOTE, "not enhanced: Topaz stopped (code 69) -- press Topaz again to try once more")
    assert shown(D.S_DONE, f"enhanced: 5 of 7 V1 clips play it -- 2 clip(s) {ES.LEFT_TEXT}")
    assert not shown(D.S_DONE, "enhanced: 7 of 7 V1 clips play it")
    assert not shown(D.S_RUN, "with Topaz")
    assert shown(D.S_NOTE, D.AFTER_EDIT)                  # the edit is done and no piece went (the app was closed)
    it.state = D.WORKING
    assert not shown(D.S_NOTE, D.AFTER_EDIT)              # the edit still runs: Topaz comes by itself
    it.state = D.DONE
    p.update(enhance={"state": "skipped", "send_failed": True, "why": "the Enhance folder is offline"})
    it.steps["enhance"] = D.Step(D.S_NOTE, 1.0, D.AFTER_EDIT, None)
    page._enhance_apply(it, D._not_sent(p.folder))        # noqa: SLF001 - a piece that could not be sent says why
    assert "offline" in it.steps["enhance"].text
