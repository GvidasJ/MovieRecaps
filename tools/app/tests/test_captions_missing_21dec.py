"""21 Dec: missing captions are not a failed edit. "deliverables: fail -- 2_captions.srt MISSING" after the captions
step was cut off (Franks Biggest Discovery, 20 Dec): the edit is fine, so the video finishes as "OK with a note"
(Topaz and the zip go on), and Try again makes only the captions (the same run folder goes on: --resume)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "match_cuts"))

from match_cuts import batch  # noqa: E402
from match_cuts import check_all  # noqa: E402
from test_newvideo_ui import COMP, page  # noqa: E402,F401 - the New video page fixture

FRANK = {"status": "fail",
         "summary": "6/7 deliverables present (2_captions.srt MISSING), 4 skipped (...), exports validated, "
                    "0 stage errors",
         "failures": ["2_captions.srt MISSING -- no captions for this edit (the captions stage wrote no file)"]}


def _row(deliv):
    return {"deliverables": deliv, "coverage": {"status": "pass"}}


def test_only_the_captions_missing_is_ok_with_a_note(monkeypatch, tmp_path):
    monkeypatch.setattr(check_all, "read_run", lambda *a, **k: _row(FRANK))
    r = batch.checks_of(tmp_path)
    assert r["pass"] and batch.verdict(dict(r)) == "OK (with a note)"
    assert batch.captions_missing(r) and "Try again makes only the captions" in r["notes"][0]


def test_captions_missing_with_another_missing_file_is_still_a_fail(monkeypatch, tmp_path):
    bad = dict(FRANK, failures=FRANK["failures"] + ["1_edit.xml missing (x)"])
    monkeypatch.setattr(check_all, "read_run", lambda *a, **k: _row(bad))
    r = batch.checks_of(tmp_path)
    assert not r["pass"] and not batch.captions_missing(r)
    empty = dict(FRANK, failures=FRANK["failures"] + ["XML/EDL re-parse validation did not pass: XML EMPTY"])
    monkeypatch.setattr(check_all, "read_run", lambda *a, **k: _row(empty))
    assert not batch.checks_of(tmp_path)["pass"]


def test_captions_missing_and_an_export_check_is_ok_with_two_notes(monkeypatch, tmp_path):
    both = dict(FRANK, failures=FRANK["failures"] + ["XML/EDL re-parse validation did not pass: a flash frame"])
    monkeypatch.setattr(check_all, "read_run", lambda *a, **k: _row(both))
    r = batch.checks_of(tmp_path)
    assert r["pass"] and batch.captions_missing(r) and len(r["notes"]) == 2


def _done_item(page, tmp_path, notes):
    from mr_app.core import projects as P
    from mr_app.tools import download_tool as D
    p = P.create(tmp_path / "projects", competitor_url=COMP, raw_url="https://youtu.be/AbCdEf12345")
    run = p.folder / "edit"
    (run / "extras").mkdir(parents=True)
    (run / "1_edit.xml").write_text("<xmeml/>", encoding="utf-8")
    it = D.Item(COMP, raw_url="https://youtu.be/AbCdEf12345", project=p.folder, name=p.folder.name, state=D.DONE)
    it.result = {"label": "OK with a note", "notes": notes, "run_dir": str(run)}
    page.items.append(it)
    page.rows[it.id] = D.VideoRow(page, it)
    return it, p, run


def test_the_row_shows_try_again_and_it_makes_only_the_captions(page, tmp_path, monkeypatch):
    from mr_app.core import flow
    from mr_app.core import pause as PZ
    from mr_app.tools import download_tool as D
    it, p, run = _done_item(page, tmp_path, [batch.CAPTIONS_MISSING_NOTE + " -- 2_captions.srt MISSING"])
    assert D.captions_redo(it)
    page.rows[it.id].refresh()
    assert not page.rows[it.id].b_retry.isHidden()
    pending = []
    monkeypatch.setattr(D, "off_thread", lambda fn, done, failed=None: pending.append((fn, done)))
    monkeypatch.setattr(flow, "edit_job", lambda p, fast, speed: __import__("types").SimpleNamespace(
        resume=False, run_dir=None))
    page.retry(it)
    fn, _done = pending[0]
    job = fn()
    assert job.resume is True and Path(job.run_dir) == run                  # the same run folder goes on
    assert PZ.can_resume(run)                                               # --resume: the finished steps cached


def test_an_ok_row_with_another_note_has_no_try_again(page, tmp_path):
    from mr_app.tools import download_tool as D
    it, _p, _run = _done_item(page, tmp_path, ["every file is there, but a check of 1_edit.xml found ..."])
    assert not D.captions_redo(it)
    page.rows[it.id].refresh()
    assert page.rows[it.id].b_retry.isHidden()
