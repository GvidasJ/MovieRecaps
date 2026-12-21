"""21 Dec: the row shows the real step. On 20 Dec the row said "Writing the report" for 20 minutes while the tool kept
only the movie's piece and the app cut the Topaz piece. Every step after the report now says its own name (and the
Topaz cut how far it is: "-- 120 MB")."""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "match_cuts"))

from match_cuts import batch, stage_names  # noqa: E402
from mr_app.core import enhance as E  # noqa: E402
from mr_app.core import enhance_swap as ES  # noqa: E402
from mr_app.core import flow  # noqa: E402
from mr_app.core import projects as PJ  # noqa: E402


def test_the_tool_s_steps_after_the_report_have_their_names(tmp_path):
    log = tmp_path / "extras" / "match_cuts.log"
    log.parent.mkdir(parents=True)
    log.write_text("2026-12-20 23:57:54,578 INFO match_cuts == S10 report\n"
                   "2026-12-20 23:57:54,719 INFO match_cuts    S10 report: 0.14s\n"
                   "2026-12-20 23:57:54,800 INFO match_cuts == S11 keeping only the scene\n", encoding="utf-8")
    st = batch.latest_progress(tmp_path)
    assert st == "S11 keeping only the scene" and stage_names.plain(st) == "Keeping only the scene"
    src = (Path(batch.__file__).parent / "pipeline.py").read_text(encoding="utf-8")
    assert src.index('"== S11 keeping only the scene"') < src.index("keep_piece.finish(ctx)")


def test_the_app_s_steps_after_the_run_say_their_names(tmp_path, monkeypatch):
    from mr_app.core import join_clips, share_zip
    p = PJ.create(tmp_path / "projects", name="v")
    run = p.folder / "edit"
    run.mkdir()
    (run / "1_edit.xml").write_text("<xmeml/>", encoding="utf-8")
    said = []
    monkeypatch.setattr(join_clips, "join", lambda xml: None)
    monkeypatch.setattr(share_zip, "make_later", lambda *a, **k: None)

    def fake_cover(project, say=None):
        say(0.5, "cutting the piece (stream copy)")
        return {"ok": True, "clips": 1}
    monkeypatch.setattr(ES, "cover_all", fake_cover)
    flow.record_edit(PJ.load(p.folder), {"label": "PASS", "run_dir": str(run)}, say=said.append)
    assert said[:3] == ["Joining the clips of one take", "Cutting the piece for Topaz",
                        "Cutting the piece for Topaz -- cutting the piece (stream copy)"]
    assert "Writing the report" not in said


def test_the_topaz_cut_says_how_many_mb_it_has_written(tmp_path, monkeypatch):
    p = PJ.create(tmp_path / "projects", name="mb")
    enh = tmp_path / "Enhance"
    enh.mkdir()
    p.update(enhance={"state": "skipped", "folder": str(enh)})
    monkeypatch.setattr(ES, "SIZE_LOOK_S", 0.2)
    piece = enh / (E.safe_name(p.folder.name) + "_all_TOENHANCE.mp4")

    def slow_cut(project, say):
        say(0.5, "cutting the piece (stream copy)")
        with open(piece, "wb") as f:
            for _ in range(6):
                f.write(b"\0" * 2_000_000)
                f.flush()
                time.sleep(0.15)
        return {"ok": True, "clips": 1}
    monkeypatch.setattr(ES, "_cover_all", slow_cut)
    said = []
    ES.cover_all(p.folder, say=lambda s, t: said.append(t))
    mb = [t for t in said if t.endswith(" MB")]
    assert mb and mb[-1].startswith("cutting the piece (stream copy) -- ")
    n = len(said)
    time.sleep(0.6)
    assert len(said) == n                                 # the watcher stopped with the cut
