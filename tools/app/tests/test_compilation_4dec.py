"""4 Dec 2026: Compilation -- the movie search by title, the frame with its hole, text pictures placed on the
timeline, the parts joined onto one timeline, the page."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from mr_app.core import compilation as C
from mr_app.core import compilation_parts as CP
from mr_app.core import compilation_text as T
from mr_app.core import ppro_build


def test_a_title_finds_its_movie_by_every_word():
    files = [r"D:\m\Forrest.Gump.1994.1080p.BluRay.mkv", r"D:\m\Gump.Forrest.Documentary.mkv",
             r"D:\m\Fences.and.Walls.Tutorial.mp4", r"D:\x\12.Years.a.Slave.2013.mkv", r"D:\m\Whiplash.mkv"]
    assert C.match_score("Forrest Gump", files[0]) > C.match_score("Forrest Gump", files[1]) > 0
    assert C.find_movie("Forrest Gump", files) == files[0]
    assert C.find_movie("12 Years a Slave", files) == files[3]
    assert C.find_movie("Fences", files) == files[2]          # every word is there: found (the row shows the name)
    assert C.find_movie("Whiplash", files) == files[4]
    assert C.find_movie("Moonlight", files) == ""


def test_a_part_without_its_movie_says_what_it_needs():
    lay = C.Layout(1080, 1920, 24.0, 100, (0, 500, 1080, 1400),
                   parts=[C.Part(1, 0, 49, "Whiplash"), C.Part(2, 50, 99, "Fences")])
    C.identify(lay, files=[r"D:\m\Fences.2016.mkv"])
    assert [p.state for p in lay.parts] == ["need_movie", "ready"]
    assert C.need_list(lay) == ["need the movie file: Whiplash"]


def test_state_is_kept_and_a_movie_can_be_added(tmp_path):
    lay = C.Layout(1080, 1920, 24.0, 100, (0, 500, 1080, 1400), headline="H",
                   parts=[C.Part(1, 0, 99, "Whiplash", state="need_movie")])
    C.save_state(tmp_path, lay, {"short": "x.mp4"})
    movie = tmp_path / "Whiplash.mkv"
    movie.write_bytes(b"x")
    C.add_movie(tmp_path, 1, movie)
    lay2, rest = C.load_state(tmp_path)
    assert rest == {"short": "x.mp4"} and lay2.box == (0, 500, 1080, 1400)
    assert (lay2.parts[0].movie, lay2.parts[0].state) == (str(movie), "ready")


def test_the_frame_is_black_with_a_hole_where_the_picture_is(tmp_path):
    lay = C.Layout(2160, 3840, 24.0, 10, (0, 1016, 2160, 2864))
    a = np.asarray(Image.open(CP.frame_png(lay, tmp_path / "f.png")))
    assert a.shape == (1920, 1080, 4)
    assert a[507, 540, 3] == 255 and a[508, 540, 3] == 0 and a[1431, 540, 3] == 0 and a[1432, 540, 3] == 255
    assert a[..., :3].max() == 0


def test_text_from_the_black_background_keeps_its_letters(tmp_path):
    img = np.zeros((1920, 1080, 3), np.uint8)
    img[100:140, 200:600] = 255
    img[100:140, 600:620] = 128                               # the letters' soft edge
    out = T.static_text(img, 0, 400, tmp_path / "h.png")
    a = np.asarray(Image.open(out))
    assert a[120, 300].tolist() == [255, 255, 255, 255]
    assert a[120, 610, 3] == 128 and a[120, 610, 0] == 255      # white, half covering: the same picture over black
    assert a[500, 300, 3] == 0                                # nothing outside the area


def test_a_text_picture_is_placed_full_size_in_the_middle(tmp_path):
    png = tmp_path / "t.png"
    Image.new("RGBA", (1080, 1920)).save(png)
    clip = CP.still_clip("title-1", png, 120, 240)
    root = ET.Element("xmeml")
    seq = ET.SubElement(root, "sequence")
    ET.SubElement(seq, "name").text = "s"
    ET.SubElement(ET.SubElement(seq, "rate"), "timebase").text = "60"
    tr = ET.SubElement(ET.SubElement(ET.SubElement(seq, "media"), "video"), "track")
    tr.append(clip)
    (tmp_path / "e.xml").write_text(ET.tostring(root, encoding="unicode"), encoding="utf-8")
    p = ppro_build.plan(tmp_path / "e.xml")
    c = p.video[0][0]
    assert (c["start"], c["end"], c["still"], c["scale"]) == (120, 240, True, 100.0)
    assert c["pos"] == pytest.approx([540.0, 960.0])


def test_caption_png_is_centred_on_its_baseline(tmp_path):
    font = next((f for f in T.candidate_fonts() if "oswald" in f.name.lower()), None)
    if font is None:
        pytest.skip("no Oswald on this computer")
    st = T.CapStyle(font=str(font), size=58, stroke=4, cx=540.0, baseline=1279.0)
    a = np.asarray(Image.open(T.caption_png("Hello there", st, tmp_path / "c.png")))
    ys, xs = np.where(a[..., 3] > 0)
    assert abs((xs.min() + xs.max()) / 2 - 540) <= 2
    assert 1279 <= ys.max() <= 1279 + 4 + 2                  # the outline under the baseline


def test_the_page_is_made(qapp=None):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from mr_app.tools.compilation_tool import CompilationTool
    page = CompilationTool().page(None)
    assert not page.busy()
    page.deleteLater()
