"""5 Dec 2026: the laptop's test of "Actors who refused to come back for the sequel" (Batman, The Fast and the
Furious, The Mask, Elf) -- the empty row on the page, Elf joined to The Mask, the mini cuts, the Topaz pieces sent
twice, the whole movie kept in Batman's part."""
from __future__ import annotations

import json
import os
import subprocess
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from mr_app.core import compilation as C
from mr_app.core import compilation_parts as CP


# -- 1. the page's row shows its parts and buttons (also after a restart) -------------------------------------------

def _state(folder: Path) -> None:
    lay = C.Layout(2160, 3840, 60.0, 600, (0, 1008, 2160, 2832), headline="Actors who refused",
                   parts=[C.Part(1, 0, 299, "Batman", movie=r"D:\m\Batman.mp4", state="ready"),
                          C.Part(2, 300, 599, "Elf", state="need_movie", note="need the movie file: Elf")])
    C.save_state(folder, lay, {"short": "x.mp4", "url": "https://www.youtube.com/shorts/abc",
                               "title": "Actors Who Refused", "status": "waiting for a movie file: Elf"})


def test_the_row_shows_its_parts_and_the_add_button_after_a_restart(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QPushButton
    app = QApplication.instance() or QApplication([])
    folder = tmp_path / "2026-12-05_Compilation abc"
    folder.mkdir()
    _state(folder)
    from mr_app.core import paths
    monkeypatch.setattr(paths, "projects_root", lambda: tmp_path)
    from mr_app.tools.compilation_tool import CompilationTool
    page = CompilationTool().page(None)
    page._restore()                                      # what the page does when the app starts
    row = page.rows[str(folder)]
    row.resize(900, 400)
    row.show()
    app.processEvents()
    assert [k for k, _w in row.part_rows] == [1, 2]
    assert all(w.isVisibleTo(row) for _k, w in row.part_rows)          # (the old row: never shown)
    assert row.title.isVisibleTo(row) and row.title.text() == "Actors Who Refused"
    assert "waiting for a movie file" in row.state.text()
    adds = [b for b in row.findChildren(QPushButton) if b.text() == "Add the movie file..." and b.isVisibleTo(row)]
    assert len(adds) == 1                                # Elf's
    assert row.b_go.isVisibleTo(row)                    # "Go on"
    row.refresh("again")                                 # built again: still one row per part, no left-overs
    app.processEvents()
    assert len(row.part_rows) == 2
    row.close()
    page.deleteLater()


def test_a_folder_still_in_line_comes_back_too(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from mr_app.core import paths
    monkeypatch.setattr(paths, "projects_root", lambda: tmp_path)
    f = CP.new_folder("https://www.youtube.com/shorts/h4n_-7_7Pqs", tmp_path)
    assert CP.folder_url(f) == "https://www.youtube.com/shorts/h4n_-7_7Pqs"
    assert CP.short_id(f) == "h4n_-7_7Pqs"
    from mr_app.tools.compilation_tool import CompilationTool
    page = CompilationTool().page(None)
    page._restore()
    assert "not downloaded" in page.rows[str(f)].state.text()
    page.deleteLater()


# -- 2. the split: the title under the picture AND the picture changing source ---------------------------------------

def _short(tmp_path, monkeypatch, titles_at: list[tuple[int, str]], cuts: list[int], n: int = 240):
    """Gray frames of a made-up Short (270x480): the band rows 120-360, the title strip under it; a picture cut at
    every ``cuts`` frame, the title's letters changing at ``titles_at`` frames."""
    g = np.zeros((n, 480, 270), np.uint8)
    rng = np.random.default_rng(1)
    level = 0
    shots = sorted(set([0] + cuts))
    for i in range(n):
        if i in shots:
            level = int(rng.integers(40, 220))
        g[i, 120:360] = level
    title_of = {}
    for start, text in titles_at:
        for i in range(start, n):
            title_of[i] = text
    for i in range(n):
        t = title_of.get(i, "")
        if t:
            x = 20 + 30 * (sum(map(ord, t)) % 5)
            g[i, 380:395, x:x + 10 * len(t)] = 255
    box = (0, 960, 2160, 2880)                           # x8 of the band rows 120-360

    def frame_rgb(_short, index, _fps):
        img = np.zeros((3840, 2160, 3), np.uint8)
        t = title_of.get(index, "")
        if t:
            x = 8 * (20 + 30 * (sum(map(ord, t)) % 5))
            img[3040:3160, x:x + 80 * len(t)] = 255
        return img

    monkeypatch.setattr(C, "frame_rgb", frame_rgb)
    monkeypatch.setattr(C, "read_title", lambda img: "" if img.max() == 0 else "T%d" % int(
        np.where(img.max(2).max(0) > 0)[0].min()))
    return g, box


def test_a_title_that_changes_after_the_picture_starts_the_part_at_the_picture_cut(tmp_path, monkeypatch):
    # the picture changes to the next movie at 100, its title 24 frames later (h4n_-7_7Pqs: 606 -> 630, 1022 -> 1046)
    g, box = _short(tmp_path, monkeypatch, [(0, "Batman"), (124, "Elf")], cuts=[40, 100, 170])
    parts = C.title_parts(Path("x"), g, box, 8.0, 60.0, (122, 358))
    assert [(p.first, p.last) for p in parts] == [(0, 99), (100, 239)]
    assert parts[0].title != parts[1].title


def test_a_title_ocr_cannot_read_still_starts_a_part(tmp_path, monkeypatch):
    # Elf: OCR read nothing on the whole strip -- its letters' pixels changed: a new part all the same
    g, box = _short(tmp_path, monkeypatch, [(0, "The Mask"), (130, "Elf")], cuts=[130])
    monkeypatch.setattr(C, "read_title", lambda img: "")
    parts = C.title_parts(Path("x"), g, box, 8.0, 60.0, (122, 358))
    assert [(p.first, p.last) for p in parts] == [(0, 129), (130, 239)]


def test_the_same_title_again_or_a_title_going_away_starts_nothing(tmp_path, monkeypatch):
    g, box = _short(tmp_path, monkeypatch, [(0, "Batman")], cuts=[60, 120])
    g[90:110, 380:400] = 0                               # the title goes away for a moment and comes back
    parts = C.title_parts(Path("x"), g, box, 8.0, 60.0, (122, 358))
    assert len(parts) == 1


def test_title_masks_compare_letters():
    a = np.zeros((100, 400, 3), np.uint8)
    a[30:60, 100:200] = 255
    b = a.copy()
    c = np.zeros_like(a)
    c[30:60, 250:300] = 255
    assert C.same_title_mask(C.title_mask(a), C.title_mask(b)) is True
    assert C.same_title_mask(C.title_mask(a), C.title_mask(c)) is False
    assert C.same_title_mask(C.title_mask(a), C.title_mask(np.zeros_like(a))) is None


def test_no_title_at_all_splits_where_the_black_bars_change():
    shots = [0, 50, 100]
    parts = C.split_parts(shots, ["", "", ""], [None, None, None], [(0.0, 0.0), (0.0, 0.0), (0.12, 0.12)], 150)
    assert [(p.first, p.last) for p in parts] == [(0, 99), (100, 149)]


# -- 3. 1:1: no mini cuts, no pause cuts, the competitor's framing; freezes as stills ---------------------------------

def test_a_part_is_edited_one_to_one():
    a = CP.ONE_TO_ONE_ARGS
    assert a[a.index("--min-clip") + 1] == "0"           # no mini cuts joined into the clip before
    assert "--keep-silence" in a and "--mirror" in a and a[a.index("--min-move") + 1] == "0"
    assert CP.ONE_TO_ONE_ENV["MATCH_CUTS_KEEP_PIECE"] == "1" and CP.ONE_TO_ONE_ENV["MATCH_CUTS_KEEP_EXACT_CUT"] == "1"


def test_record_edit_neither_joins_nor_sends_for_a_part(tmp_path, monkeypatch):
    from mr_app.core import flow
    from mr_app.core import projects as P
    calls = []
    import mr_app.core.join_clips as JC
    import mr_app.core.enhance_swap as ES
    monkeypatch.setattr(JC, "join", lambda *a, **k: calls.append("join"))
    monkeypatch.setattr(ES, "cover_all", lambda *a, **k: calls.append("send"))
    p = P.create(tmp_path, competitor_url=None, raw_url=None, raw_file=None, name="01 Batman abc")
    p.update(compilation_part={"compilation": str(tmp_path), "index": 1})
    run = tmp_path / "run"
    run.mkdir()
    (run / "1_edit.xml").write_text("<xmeml/>", encoding="utf-8")
    flow.record_edit(p, {"label": "PASS", "run_dir": str(run)})
    assert calls == []
    assert P.load(p.folder).step("edit").get("state") == P.DONE


def _clip_video(path: Path, n: int = 30) -> Path:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=60:duration={n / 60}",
                    "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def test_a_freeze_becomes_a_still_of_its_frame(tmp_path):
    from urllib.parse import quote
    v = _clip_video(tmp_path / "raw_enhanced.mp4")
    url = "file://localhost/" + quote(str(v).replace("\\", "/"), safe="/")
    xml = f"""<xmeml version="5"><sequence id="s"><marker><name>RETIME S19</name>
<comment>RETIME S19: freeze -- placed at its first source frame at 100.00 %, redo the freeze by hand</comment>
<in>40</in><out>70</out></marker><media><video><track>
<clipitem id="c1"><name>a</name><rate><timebase>60</timebase><ntsc>FALSE</ntsc></rate><start>0</start><end>40</end>
<in>0</in><out>40</out><file id="file-enhanced"><name>raw_enhanced.mp4</name><pathurl>{url}</pathurl></file></clipitem>
<clipitem id="c2"><name>a</name><rate><timebase>60</timebase><ntsc>FALSE</ntsc></rate><start>40</start><end>70</end>
<in>12</in><out>42</out><file id="file-enhanced"/><filter><effect><name>Basic Motion</name><effectid>basic</effectid>
<parameter><parameterid>scale</parameterid><value>150</value></parameter></effect></filter></clipitem>
</track></video></media></sequence></xmeml>"""
    root = ET.fromstring(xml)
    assert CP._freeze_stills(tmp_path, root, "p1-") == 1
    c1, c2 = root.findall(".//clipitem")
    assert c1.find("file").get("id") == "file-enhanced"                  # the clip before stays as it was
    f = c2.find("file")
    assert f.findtext("name").endswith(".png") and (c2.findtext("in"), c2.findtext("out")) == ("0", "30")
    assert f.findtext("media/video/samplecharacteristics/width") == "320"
    assert c2.find("filter/effect/effectid").text == "basic"              # its framing kept
    png = tmp_path / "edit" / "extras" / "media" / "freeze" / f.findtext("name")
    assert png.is_file()
    # the still is the clip's own first frame (source frame 12), not its neighbour
    import cv2
    still = cv2.imread(str(png)).astype(np.float32)
    frames = {}
    for k in (11, 12, 13):
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(v), "-vf", f"select=eq(n\\,{k})", "-frames:v", "1",
                              "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], capture_output=True).stdout
        frames[k] = np.frombuffer(raw, np.uint8).reshape(180, 320, 3).astype(np.float32)
    d = {k: float(np.abs(still - fr).mean()) for k, fr in frames.items()}
    assert min(d, key=d.get) == 12


# -- 4. one Topaz piece per part, whoever runs it; small pieces ------------------------------------------------------

def test_a_second_sender_waits_for_the_first(tmp_path):
    from mr_app.core import enhance_swap as ES
    lock = ES._send_lock(tmp_path)
    assert lock is not None
    r = ES.cover_all(tmp_path)
    assert r["ok"] and r["clips"] == 0 and "another run" in r["why"]
    lock.unlink()
    assert ES._send_lock(tmp_path) is not None


def test_the_apps_sweep_never_resends_a_compilation_part(tmp_path):
    from mr_app.core import enhance as E
    from mr_app.core import projects as P
    p = P.create(tmp_path, competitor_url=None, raw_url=None, raw_file=None, name="01 Batman abc")
    p.update(compilation_part={"compilation": str(tmp_path), "index": 1},
             enhance={"state": "skipped", "why": "Topaz comes after the edit", "after_edit": True})
    assert E.sweep([tmp_path]) == [] and P.load(p.folder).data["enhance"]["state"] == "skipped"


def test_a_compilation_run_is_one_at_a_time(tmp_path):
    a, b = CP.RunLock(tmp_path), CP.RunLock(tmp_path)
    assert a.take()
    assert not b.take()
    assert CP.run(tmp_path)["state"] == "busy"
    a.release()
    assert b.take()
    b.release()


def test_a_parts_piece_is_only_what_it_plays():
    from mr_app.core import enhance_swap as ES
    fps = Fraction(24000, 1001)
    every = [(1000, 1030), (1100, 1120), (1500, 1560)]   # a montage: three places 4 and 16 s apart
    r = ES.play_ranges(every, fps, 0, 5000, outer_s=ES.COMP_MARGIN_S, min_saved_s=ES.COMP_MIN_SAVED_S, min_saved=0.0)
    assert len(r) == 2                                   # 1000-1120 is one (closer than 2 s), 1500-1560 another
    assert sum(b - a for a, b in r) < 300                # (the old rule: one piece of 10 s + 23 s + 10 s)
    old = ES.play_ranges(every, fps, 0, 5000)
    assert sum(b - a for a, b in old) > sum(b - a for a, b in r)


def test_a_part_without_its_movie_is_left_out_of_the_join(tmp_path):
    p = C.Part(4, 300, 599, "Elf", state="need_movie")
    assert not CP.joinable(p)


# -- 6. only the scene's piece of the movie ---------------------------------------------------------------------------

def test_the_shift_step_counts_the_clips_scale():
    from match_cuts import keep_piece as K
    xml = """<xmeml><sequence><media><video><track><clipitem id="a"><rate><timebase>60</timebase>
<ntsc>FALSE</ntsc></rate><in>10</in><out>20</out><file id="file-raw"/></clipitem></track></video></media></sequence>
</xmeml>"""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "x.xml"
        f.write_text(xml, encoding="utf-8")
        assert K._speed_step(f) == 1                                    # as before (speeds only)
        assert K._speed_step(f, Fraction(24000, 1001)) == 400           # 60 / 23.976 = 1001 / 400
        assert K._speed_step(f, Fraction(60)) == 1


class _M:
    def __init__(self, keys, frames=200000, fps="24000/1001"):
        self.keyframes = [(k, k * 4004, k * 4004) for k in keys]
        self.frames = frames
        self.fps = fps

    @property
    def rate(self):
        return Fraction(self.fps)


def test_no_keyframe_fits_then_the_piece_starts_on_its_exact_frame():
    from match_cuts import keep_piece as K
    m = _M([k for k in range(251, 200000, 251) if k % 400])     # keyframes that are never a multiple of 400
    g, why = K.plan_groups(m, [(93000, 93600)], 400, 20.0, 0.9)
    assert g is None and "keyframe" in why                # stream copy: no
    g, why = K.plan_groups(m, [(93000, 93600)], 400, 20.0, 0.9, exact_cut=True)
    assert g and all(x.encode for x in g)
    assert g[0].k0 % 400 == 0 and g[0].k0 <= 93000 - 479 and g[0].k1 >= 93600 + 479
    assert g[0].frames < 2200                             # the scene +- 20 s, not the movie


def test_a_far_keyframe_that_fits_is_not_used_for_a_scene_of_seconds():
    from match_cuts import keep_piece as K
    m = _M([0] + [k for k in range(251, 200000, 251) if k % 400])
    g, _why = K.plan_groups(m, [(93000, 93600)], 400, 20.0, 0.9, exact_cut=True)
    assert g and g[0].encode and g[0].k0 > 90000


def test_a_keyframe_that_fits_is_still_copied():
    from match_cuts import keep_piece as K
    m = _M(list(range(0, 200000, 400)))
    g, _why = K.plan_groups(m, [(93000, 93600)], 400, 20.0, 0.9, exact_cut=True)
    assert g and not any(x.encode for x in g)


# -- texts on the picture (captions and name cards) cut out of the Short ----------------------------------------------

def _text_video(path: Path, n: int = 24, on: tuple[int, int] = (6, 17)) -> Path:
    from PIL import Image, ImageDraw, ImageFont
    from mr_app.core import compilation_text as T
    font = next((f for f in T.candidate_fonts() if "arial" in f.name.lower()), None) or T.candidate_fonts()[0]
    rng = np.random.default_rng(3)
    frames = []
    for i in range(n):
        a = (rng.random((960, 540, 3)) * 120 + 40).astype(np.uint8)        # a moving, mid-grey picture
        a[100:140, 60:200] = 250                                           # a bright spot with no outline
        im = Image.fromarray(a)
        if on[0] <= i <= on[1]:
            ImageDraw.Draw(im).text((120, 600), "Keaton was here", font=ImageFont.truetype(str(font), 44),
                                    fill=(255, 255, 255), stroke_width=4, stroke_fill=(0, 0, 0))
        frames.append(np.asarray(im))
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "540x960",
                          "-r", "60", "-i", "-", "-c:v", "libx264", "-crf", "8", "-pix_fmt", "yuv444p", str(path)],
                         stdin=subprocess.PIPE)
    p.communicate(b"".join(f.tobytes() for f in frames))
    return path


def test_a_text_on_the_picture_is_cut_out_on_its_frames(tmp_path):
    from mr_app.core import compilation_text as T
    v = _text_video(tmp_path / "s.mp4")
    items = T.band_texts(v, 60.0, (0, 200, 1080, 1700), tmp_path / "t")
    assert len(items) == 1
    s, e, png = items[0]
    assert (s, e) == (6, 17)
    from PIL import Image
    a = np.asarray(Image.open(png))
    ys, xs = np.where(a[..., 3] > 0)
    assert 1180 < ys.min() and ys.max() < 1320 and xs.min() > 200            # the words' place (x2 of 600, 120)
    assert a[100 * 2:140 * 2, 60 * 2:200 * 2, 3].max() == 0                  # the bright spot is not a text
    assert "keaton" in T.band_texts.read[0][2].lower()


def test_texts_at_the_same_time_go_on_different_tracks():
    from mr_app.core import compilation_text as T
    tr = T.tracks_for([(0, 10, Path("a")), (5, 20, Path("b")), (12, 30, Path("c"))])
    assert [[x[2].name for x in t] for t in tr] == [["a", "c"], ["b"]]


def test_a_clip_given_its_own_file_hands_the_media_description_on():
    root = ET.fromstring("""<xmeml><sequence><media><video><track>
<clipitem id="a"><file id="f"><name>m.mp4</name><pathurl>file://localhost/m.mp4</pathurl></file></clipitem>
<clipitem id="b"><file id="f"/></clipitem></track></video></media></sequence></xmeml>""")
    a, b = root.findall(".//clipitem")
    CP._drop_file(root, a, a.find("file"))
    assert a.find("file") is None
    assert b.find("file").findtext("pathurl") == "file://localhost/m.mp4"          # (before: b lost its media)


def test_a_part_keeps_its_freezes_and_cutaways():
    assert "--audio-lines" in CP.ONE_TO_ONE_ARGS                 # join_takes: a freeze is not "played on"
    assert CP.ONE_TO_ONE_ENV["MATCH_CUTS_COMPETITOR_SPEED"] == "1"


def test_a_hung_close_ends_premiere_only_when_it_holds_that_very_project(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from mr_app.core import ppro_bridge, ppro_build, premiere
    target = tmp_path / "mine.prproj"
    target.write_text("x")
    killed = []

    def hang(*a, **k):
        raise ppro_bridge.BridgeError("no answer")
    monkeypatch.setattr(ppro_build, "project_op", hang)
    monkeypatch.setattr(ppro_build.time, "sleep", lambda s: None)
    import subprocess as sp
    monkeypatch.setattr(sp, "run", lambda cmd, **k: killed.append(cmd))
    monkeypatch.setattr(premiere, "state", lambda: SimpleNamespace(running=True, pid=42, project=target))
    ppro_build._close_or_end(target)
    assert killed and killed[0][:3] == ["taskkill", "/PID", "42"]
    killed.clear()
    monkeypatch.setattr(premiere, "state", lambda: SimpleNamespace(running=True, pid=42, project=tmp_path / "yours.prproj"))
    with pytest.raises(ppro_bridge.BridgeError):
        ppro_build._close_or_end(target)
    assert killed == []                                 # another project open in Premiere: never ended


def test_a_frames_picture_is_moved_by_its_own_measure():
    w, h = 16, 8
    y = np.zeros((h, w), np.uint8)
    y[4, 5] = 200
    uv = np.full((h // 2) * (w // 2), 128, np.uint8)
    out = CP._shift_yuv(y.tobytes() + uv.tobytes() + uv.tobytes(), w, h, 3, -2)
    y2 = np.frombuffer(out, np.uint8, w * h).reshape(h, w)
    assert np.unravel_index(int(np.argmax(y2)), y2.shape) == (2, 8)   # 3 px right, 2 px up
    assert len(out) == w * h * 3 // 2
