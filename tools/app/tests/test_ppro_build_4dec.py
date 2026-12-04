"""4 Dec 2026: the Premiere project is built inside Premiere from the run's 1_edit.xml (ppro_build.plan): frames,
framing (FCP7 centre = a fraction of the SOURCE picture), Overlay for texturize, levels, media inside the run folder."""
from __future__ import annotations

from pathlib import Path

import pytest

from mr_app.core import ppro_build

XML = """<?xml version="1.0" encoding="UTF-8"?>
<xmeml version="5"><sequence id="sequence-1"><name>My title</name><duration>300</duration>
<rate><timebase>60</timebase><ntsc>FALSE</ntsc></rate>
<media><video><format><samplecharacteristics><width>1080</width><height>1920</height></samplecharacteristics></format>
<track>
 <clipitem id="c1"><name>raw.mov</name><start>0</start><end>146</end><in>2021</in><out>2167</out>
  <file id="file-raw"><name>raw.mov</name><pathurl>file://localhost/Z%3A/gone/elsewhere/raw.mov</pathurl>
   <media><video><samplecharacteristics><width>1920</width><height>1080</height></samplecharacteristics></video></media></file>
  <filter><effect><effectid>basic</effectid>
   <parameter><parameterid>scale</parameterid><value>135.263185</value></parameter>
   <parameter><parameterid>rotation</parameterid><value>0</value></parameter>
   <parameter><parameterid>center</parameterid><value><horiz>-0.0593666</horiz><vert>0.1482905</vert></value></parameter>
  </effect></filter></clipitem>
 <clipitem id="c2"><name>raw.mov</name><start>146</start><end>300</end><in>2652</in><out>2806</out><file id="file-raw"/></clipitem>
</track>
<track><clipitem id="w"><name>watermark.png</name><start>0</start><end>300</end><in>0</in><out>300</out>
  <file id="file-wm"><name>watermark.png</name><pathurl>file://localhost/Z%3A/gone/watermark.png</pathurl></file>
  <compositemode>texturize</compositemode>
  <filter><effect><effectid>opacity</effectid><parameter><parameterid>opacity</parameterid><value>75</value></parameter></effect></filter>
 </clipitem></track>
<track></track>
</video>
<audio><track><clipitem id="a1"><name>raw_stereo.wav</name><start>0</start><end>146</end><in>2021</in><out>2167</out>
  <file id="file-snd"><name>raw_stereo.wav</name><pathurl>file://localhost/Z%3A/gone/raw_stereo.wav</pathurl></file>
  <filter><effect><effectid>audiolevels</effectid><parameter><parameterid>level</parameterid><value>1.41254</value></parameter></effect></filter>
</clipitem></track></audio></media></sequence></xmeml>"""


def _run(tmp_path: Path, with_media: bool = True) -> Path:
    edit = tmp_path / "proj" / "edit"
    media = edit / "extras" / "media"
    media.mkdir(parents=True)
    if with_media:
        for n in ("raw.mov", "watermark.png", "raw_stereo.wav"):
            (media / n).write_bytes(b"x")
    (edit / "1_edit.xml").write_text(XML, encoding="utf-8")
    return edit / "1_edit.xml"


def test_plan_reads_every_clip_on_its_frames(tmp_path):
    p = ppro_build.plan(_run(tmp_path))
    assert (p.sequence, p.width, p.height, p.fps, p.duration) == ("My title", 1080, 1920, 60.0, 300)
    assert [len(t) for t in p.video] == [2, 1]          # the empty top track is left out
    assert [len(t) for t in p.audio] == [1]
    c1, c2 = p.video[0]
    assert (c1["start"], c1["end"], c1["in"], c2["start"], c2["in"]) == (0, 146, 2021, 146, 2652)
    assert p.first_video == "file-raw"


def test_position_is_a_fraction_of_the_source_picture(tmp_path):
    c1 = ppro_build.plan(_run(tmp_path)).video[0][0]
    # the writer's own note for this clip: "Position 426.0, 1120.2 px; Scale 135.26 %"
    assert c1["pos"] == pytest.approx([426.0, 1120.2], abs=0.05)
    assert c1["scale"] == pytest.approx(135.263185)
    assert "rotation" not in c1


def test_texturize_is_overlay_and_levels_are_kept(tmp_path):
    p = ppro_build.plan(_run(tmp_path))
    wm = p.video[1][0]
    assert wm["blend"] == ppro_build.OVERLAY == 15 and wm["opacity"] == 75 and wm["still"]
    assert p.audio[0][0]["level"] == pytest.approx(1.41254)


def test_media_is_taken_from_inside_the_run_folder(tmp_path):
    xml = _run(tmp_path)
    p = ppro_build.plan(xml)
    media = xml.parent.resolve() / "extras" / "media"
    assert {Path(m["path"]) for m in p.media} == {media / "raw.mov", media / "watermark.png", media / "raw_stereo.wav"}
    assert p.outside == []


def test_missing_media_is_reported_not_built(tmp_path):
    p = ppro_build.plan(_run(tmp_path, with_media=False))
    assert len(p.outside) == 3
    with pytest.raises(ppro_build.BuildError, match="not in the run folder"):
        ppro_build.build(_run(tmp_path / "b", with_media=False), tmp_path / "x.prproj")


def test_compare_names_a_clip_premiere_put_elsewhere(tmp_path):
    p = ppro_build.plan(_run(tmp_path))
    good = {"tracks": {"V1": [[0, 146, 2021, "raw.mov"], [146, 300, 2652, "raw.mov"]], "V2": [[0, 300, 0, "w"]],
                       "A1": [[0, 146, 2021, "raw_stereo.wav"]]}}
    assert ppro_build.compare(p, good) == []
    bad = {"tracks": dict(good["tracks"], V1=[[2019, 2164, 2019, "raw.mov"], [146, 300, 2652, "raw.mov"]])}
    assert ppro_build.compare(p, bad) == ["V1 0-146 in 2021: Premiere has 2019-2164 in 2019"]
