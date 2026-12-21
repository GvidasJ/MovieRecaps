"""21 Dec: Topaz on the laptop is safe -- never during an edit on this computer (any edit), after a crash the next try
waits until the graphics card is free, and "Topaz again" that could not send its piece (the Enhance folder offline)
is sent by itself when the folder answers again (no 3-day limit for that)."""
from __future__ import annotations

import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "match_cuts"))

from mr_app.core import enhance as E  # noqa: E402
from mr_app.core import enhance_swap as ES  # noqa: E402
from mr_app.core import gpu_turn as G  # noqa: E402
from mr_app.core import projects as PJ  # noqa: E402


def _worker(tmp_path, monkeypatch):
    enh = tmp_path / "Enhance"
    enh.mkdir()
    taken = []
    monkeypatch.setattr(E, "waiting_pieces", lambda folder, machine="": [E.names(enh, "v_all")])
    monkeypatch.setattr(E, "take", lambda nm: taken.append(nm.name) or "tok")
    monkeypatch.setattr(E, "enhance_one", lambda nm, tok, tz, job, cancel, on: setattr(job, "state", "done"))
    return E.Worker(lambda: enh, lambda *a: None), taken


def test_no_topaz_while_any_edit_runs_on_this_computer(tmp_path, monkeypatch):
    w, taken = _worker(tmp_path, monkeypatch)
    monkeypatch.setattr(G, "edit_running", lambda me=None: "an edit is running on this computer (process 42)")
    w.once()
    assert taken == [] and w.note.startswith("a piece waits until the edit")
    monkeypatch.setattr(G, "edit_running", lambda me=None: "")
    w.once()
    assert taken == ["v_all"]


def test_after_a_crash_the_next_piece_waits_for_a_free_graphics_card(tmp_path, monkeypatch):
    w, taken = _worker(tmp_path, monkeypatch)
    monkeypatch.setattr(G, "edit_running", lambda me=None: "")
    w.after_crash = True
    monkeypatch.setattr(G, "gpu_state", lambda run=None: {"used_mb": 7000, "total_mb": 8188,
                                                          "big": [("77", "python.exe", 6500.0)]})
    w.once()
    assert taken == [] and "graphics card" in w.note and "python.exe" in w.note
    monkeypatch.setattr(G, "gpu_state", lambda run=None: {"used_mb": 600, "total_mb": 8188, "big": []})
    w.once()
    assert taken == ["v_all"] and not w.after_crash


def test_a_crashed_piece_sets_the_wait(tmp_path, monkeypatch):
    w, taken = _worker(tmp_path, monkeypatch)
    monkeypatch.setattr(G, "edit_running", lambda me=None: "")

    def crash(nm, tok, tz, job, cancel, on):
        job.state, job.why = "failed", "Topaz stopped (code 3221225477)"
    monkeypatch.setattr(E, "enhance_one", crash)
    w.once()
    assert w.after_crash


def test_a_try_after_a_crash_waits_for_the_graphics_card(tmp_path, monkeypatch):
    calls, waited = [], []

    def once(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise E.EnhanceError("Topaz stopped (code 3221225477): ...")
    monkeypatch.setattr(E, "_run_topaz_once", once)
    monkeypatch.setattr(G, "wait_gpu_free", lambda cancel=None, **k: waited.append(1) or "")
    E._topaz_tries(tmp_path / "a.mp4", tmp_path / "b.mp4", 10, SimpleNamespace())          # noqa: SLF001
    assert len(calls) == 2 and waited == [1]


def test_nvidia_smi_is_read_right():
    def run(cmd):
        if "--query-gpu=memory.used,memory.total" in cmd:
            return SimpleNamespace(returncode=0, stdout="7100, 8188\n")
        return SimpleNamespace(returncode=0, stdout="1234, C:/Program Files/Topaz/ffmpeg.exe, 6900\n"
                                                    "99, D:/x/small.exe, 100\n")
    st = G.gpu_state(run)
    assert st["used_mb"] == 7100 and st["big"] == [("1234", "ffmpeg.exe", 6900.0)]
    assert "ffmpeg.exe" in G.gpu_busy(st)
    assert G.gpu_busy({"used_mb": 500, "total_mb": 8188, "big": []}) == ""
    assert "memory" in G.gpu_busy({"used_mb": 4000, "total_mb": 8188, "big": []})
    assert G.gpu_busy(None) == ""                         # no nvidia-smi: no wait
    t = time.monotonic()
    states = iter([{"used_mb": 7000, "total_mb": 8188, "big": []}, {"used_mb": 100, "total_mb": 8188, "big": []}])
    assert G.wait_gpu_free(look_s=0.01, state=lambda: next(states)) == "" and time.monotonic() - t < 2


def test_topaz_again_while_the_enhance_folder_is_offline_goes_when_it_answers(tmp_path, monkeypatch):
    share = tmp_path / "Enhance"                          # offline at first: not there
    monkeypatch.setattr(E, "share_dir", lambda settings=None: share)
    p = PJ.create(tmp_path / "projects", name="old video")
    (p.folder / "edit").mkdir()
    (p.folder / "edit" / "1_edit.xml").write_text("<xmeml/>", encoding="utf-8")
    old = (datetime.now() - timedelta(days=10)).isoformat(timespec="seconds")
    p.set_step("edit", PJ.DONE, result="PASS", run_dir=str(p.folder / "edit"))
    PJ.load(p.folder).change(lambda d: d["steps"]["edit"].update(finished=old))       # an edit of 10 days ago
    p.update(enhance={"state": "off", "no_topaz": True, "why": E.NO_TOPAZ_TEXT})
    monkeypatch.setattr(ES, "cover_all", lambda project, say=None: {"ok": False, "why": "the folder is offline"})
    E.topaz_again(p.folder)
    q = PJ.load(p.folder)
    rec = q.data["enhance"]
    assert rec["state"] == "skipped" and rec["asked_again"]
    assert not E._resend_wanted(q, rec)                                                  # noqa: SLF001 - offline
    share.mkdir()                                         # the folder answers again
    assert E._resend_wanted(q, rec)                                                      # noqa: SLF001 - 10 days old
    sent = []
    monkeypatch.setattr(ES, "cover_all", lambda project, say=None: sent.append(1) or {"ok": True, "clips": 3})
    assert E.sweep([tmp_path / "projects"]) == ["old video: sent to Topaz again"] or sent
    assert sent == [1]
    rec2 = PJ.load(p.folder).data["enhance"]
    assert not E._resend_wanted(PJ.load(p.folder), rec2)                                 # noqa: SLF001 - 2 min gap
