"""21 Dec: nothing to select again after a restart. The app is KILLED here (its pages go without closing() -- a
crash, the PC off) and opened again: every row comes back as it was and goes on by itself -- a Topaz piece sent by
"Topaz again" is still watched (taken back by itself), "No Topaz" stays, Pause stays paused, the queue goes on."""
from __future__ import annotations

import time

from test_rows_keep_run18 import CH, HEAD, _open, _project, qt  # noqa: F401 - the same app, opened twice

from mr_app.core import enhance as E
from mr_app.core import jobs as J
from mr_app.core import pause as PZ
from mr_app.core import projects as PJ


def _kill(qt, *pages):
    """The app killed: no closing() -- only what was written while it ran is there."""
    for p in pages:
        getattr(p, "poll", None) and p.poll.stop()
        p.deleteLater()
    qt.processEvents()


def test_the_queue_is_kept_while_it_runs_and_goes_on_after_a_kill(qt, tmp_path):
    from mr_app.tools import match_cuts_tool as M
    for f in ("c.mp4", "r.mp4"):
        (tmp_path / f).write_bytes(b"x")
    ctx, q, dl = _open(qt)
    run = J.Job("running", tmp_path / "c.mp4", tmp_path / "r.mp4", channel=CH, title=HEAD)
    paused = J.Job("paused", tmp_path / "c.mp4", tmp_path / "r.mp4")
    wait = J.Job("waiting", tmp_path / "c.mp4", tmp_path / "r.mp4")
    for j in (run, paused, wait):
        q._add_row(j)                                                                   # noqa: SLF001
    run.state = J.RUNNING
    paused.run_dir = tmp_path / "out" / "paused"
    PZ.mark(paused.run_dir, step="refine")
    paused.state, paused.result = J.PAUSED, {"label": PZ.LABEL}
    q._keep_if_changed()                                 # (the 2-s keeper -- no closing() before the kill)  # noqa: SLF001
    _kill(qt, q, dl)
    started = []
    orig = M.MatchCutsPage.start
    M.MatchCutsPage.start = lambda self, confirm=True: started.append(confirm)
    try:
        ctx, q, dl = _open(qt)
        by = {x.name: x for x in q.jobs}
        assert by["running"].state == J.READY and by["running"].go_on              # runs again by itself
        assert (by["running"].channel, by["running"].title) == (CH, HEAD)
        assert by["paused"].state == J.PAUSED                                      # Pause stays paused
        assert by["waiting"].state == J.READY
        end = time.time() + M.RESTART_AFTER_MS / 1000 + 2
        while not started and time.time() < end:
            qt.processEvents()
            time.sleep(0.05)
        assert started == [False]                        # the queue started by itself, no question asked
    finally:
        M.MatchCutsPage.start = orig
        _kill(qt, q, dl)


def test_topaz_again_and_no_topaz_come_back_from_project_json_after_a_kill(qt, tmp_path):
    from mr_app.tools import download_tool as D
    ctx, q, dl = _open(qt)
    rows = {}
    for name, rec in (("again", {"state": "sent", "name": "again_all", "folder": str(tmp_path / "Enh"),
                                 "sent": time.time()}),
                      ("off", {"state": "off", "no_topaz": True, "why": E.NO_TOPAZ_TEXT}),
                      ("after", {"state": "skipped", "after_edit": True, "why": "Topaz comes after the edit"})):
        p = _project(tmp_path / "p", name)
        it = D.Item("https://www.instagram.com/reel/x/", project=p.folder, name=p.folder.name, state=D.DONE)
        it.enhance = True
        it.result = {"label": "PASS"}
        dl.items.append(it)
        dl.rows[it.id] = D.VideoRow(dl, it)
        dl._step(it, "edit", D.S_DONE, 1.0, "")                                        # noqa: SLF001 - saves the rows
        PJ.load(p.folder).update(enhance=rec)            # the buttons write project.json at once
        rows[name] = p.folder
    _kill(qt, q, dl)
    ctx, q, dl = _open(qt)
    try:
        dl.restore_rows()
        by = {it.name: it for it in dl.items}
        a = by[rows["again"].name]
        assert a.state == D.DONE and a.steps["enhance"].state == D.S_RUN       # still with Topaz: watched again
        assert D._with_topaz(a.project) or a.steps["enhance"].state == D.S_RUN   # noqa: SLF001
        o = by[rows["off"].name]
        assert o.steps["enhance"].text == E.NO_TOPAZ_TEXT
        dl.rows[o.id].refresh()
        assert not dl.rows[o.id].b_topaz_again.isHidden()                       # "Topaz again" is there, not "No Topaz"
        assert by[rows["after"].name].steps["enhance"].text == D.AFTER_EDIT
    finally:
        _kill(qt, q, dl)
