"""4 Dec 2026: <competitor>.box.json gives the layout stage the picture area the caller knows (the app's Compilation)."""
import json

from match_cuts import pipeline


def test_no_file_no_box(tmp_path):
    assert pipeline.known_box(tmp_path / "comp.mp4") is None


def test_the_box_is_read(tmp_path):
    c = tmp_path / "comp.mp4"
    (tmp_path / "comp.mp4.box.json").write_text(json.dumps({"box": [0, 508, 1080, 1432]}), encoding="utf-8")
    assert pipeline.known_box(c) == [0.0, 508.0, 1080.0, 1432.0]


def test_a_wrong_box_is_not_used(tmp_path):
    c = tmp_path / "comp.mp4"
    for bad in ({"box": [0, 600, 1080, 500]}, {"box": [1, 2, 3]}, {"x": 1}):
        (tmp_path / "comp.mp4.box.json").write_text(json.dumps(bad), encoding="utf-8")
        assert pipeline.known_box(c) is None
    (tmp_path / "comp.mp4.box.json").write_text("not json", encoding="utf-8")
    assert pipeline.known_box(c) is None
