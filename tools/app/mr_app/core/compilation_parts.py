"""Compilation, steps 3-4 (4 Dec 2026): every part its own project of the app, then the parts joined into one edit.

* ``cut_part``: the part's frames of the Short, exact (trim by frame number), as its competitor clip.
* ``frame_png``: the frame every part's edit uses: the Short's own black canvas with a hole where its picture band is
  (no channel template: the copy has the competitor's look, not yours).
* ``make_part_projects``: parts\\NN <title> -- a normal project (competitor = the part, RAW = the movie, a hard link
  on the same drive) marked ``compilation_part`` (no zip of its own, no Premiere project of its own).
* ``edit_part``: the app's own edit (60 fps, frame-exact) with that frame; the Topaz piece is cut after it as for
  every video (enhance_swap.cover_all), swapped in when it is back.
* ``join``: every part's 1_edit.xml (after the swap: the Topaz picture) moved to its place on one timeline; the
  headline, titles and captions as their own clips (compilation_text); written as the compilation's edit\\1_edit.xml.
"""
from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np

from . import compilation as C

SEQ_W, SEQ_H, SEQ_FPS = 1080, 1920, 60


def cut_part(short: Path, part: C.Part, fps: float, out: Path) -> Path:
    """4 Dec: frames picked by their DECODED number (no frame-rate re-timing: a Short whose picture starts 0.062 s
    after its sound lost 2 frames that way) and the sound cut from the picture's own start (+ the frame's time)."""
    a, b = part.first, part.last + 1
    out.parent.mkdir(parents=True, exist_ok=True)
    vs, as_ = C.stream_starts(short)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(short),
                    "-vf", f"select='between(n\\,{a}\\,{b - 1})',setpts=N/({fps:g}*TB)",
                    "-af", f"atrim=start={vs - as_ + a / fps:.6f}:duration={(b - a) / fps:.6f},asetpts=PTS-STARTPTS",
                    "-fps_mode", "passthrough", "-c:v", "libx264", "-crf", "10", "-preset", "medium",
                    "-pix_fmt", "yuv420p", "-video_track_timescale", "24000" if abs(fps - 24) < 0.01 else "90000",
                    "-c:a", "aac", "-b:a", "256k", str(out)], check=True, timeout=3600)
    return out


def frame_png(lay: C.Layout, out: Path) -> Path:
    from PIL import Image
    sx, sy = SEQ_W / lay.width, SEQ_H / lay.height
    x0, y0, x1, y1 = lay.box
    a = np.zeros((SEQ_H, SEQ_W, 4), np.uint8)
    a[..., 3] = 255
    a[int(round(y0 * sy)):int(round(y1 * sy)), int(round(x0 * sx)):int(round(x1 * sx)), 3] = 0
    out.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(a, "RGBA").save(out)
    return out


def make_part_projects(folder: Path, lay: C.Layout, short: Path) -> list[C.Part]:
    from . import flow
    from . import projects as P
    root = Path(folder) / "parts"
    root.mkdir(parents=True, exist_ok=True)
    for part in lay.parts:
        if part.state != "ready" or (part.project and Path(part.project).is_dir()):
            continue
        # 5 Dec: the Short's id in the part's name -- its Topaz piece is named after it (the laptop's and the PC's
        # "2026-12-05_01-batman" pieces of two compilations were the same name)
        name = f"{part.index:02d} {C.norm_title(part.title) or 'part'} {short_id(folder)}".strip()
        clip = cut_part(short, part, lay.fps, Path(folder) / "parts_src" / f"{name}.mp4")
        p = flow.new_project("", None, Path(part.movie), None, None, root=root, name=name, competitor_file=clip)
        p.update(compilation_part={"compilation": str(Path(folder)), "index": part.index, "title": part.title,
                                   "box": list(lay.box)})
        flow.download_step(p, lambda *a: None)
        flow.convert_step(p, lambda *a: None)
        part.project = str(p.folder)
        part.state = "made"
    return lay.parts


# 5 Dec: a compilation is 1:1 -- the edit's own "nicer" rules are off for its parts: no mini cuts joined into the
# clip before (Batman: 12 fast cuts became 3 clips), no pause cut out, the competitor's framing on every clip (no
# "keep the previous framing" under 250 px), its mirror kept, a moment it plays twice kept twice
ONE_TO_ONE_ARGS = ["--min-clip", "0", "--keep-silence", "--min-move", "0", "--mirror", "--allow-repeats",
                   "--audio-lines"]   # (--audio-lines: a freeze stays a freeze -- not "played on" as the take)
# 5 Dec: only the scene's piece of the movie stays in the part (Batman kept the whole 1.6 GB movie: "the shift
# 23310.787 is not whole on its scale"): the scene +- KEEP_MARGIN_S, cut on its exact frame when no keyframe fits
KEEP_MARGIN_S = 20.0
ONE_TO_ONE_ENV = {"MATCH_CUTS_KEEP_PIECE": "1", "MATCH_CUTS_NO_KEEP_PIECE": "", "MATCH_CUTS_KEEP_EXACT_CUT": "1",
                  "MATCH_CUTS_KEEP_MARGIN_S": f"{KEEP_MARGIN_S:g}", "MATCH_CUTS_KEEP_MIN_RAW_S": "60",
                  "MATCH_CUTS_KEEP_SHARE": "0.9", "MATCH_CUTS_COMPETITOR_SPEED": "1"}
TOPAZ_DIR = "topaz"           # 5 Dec: the compilation's own Enhance folder (nobody else's worker looks in it)


def short_id(folder: Path) -> str:
    n = Path(folder).name
    return n.split("_Compilation ", 1)[1].strip() if "_Compilation " in n else ""


def topaz_dir(folder: Path) -> Path:
    d = Path(folder) / TOPAZ_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def edit_part(part: C.Part, frame: Path, topaz_on: str = "", enhance_dir: str = "") -> dict:
    """The part's edit, as the queue's row does it (no piece before the edit; the piece is cut after it:
    ``send_piece``). 5 Dec: 1:1 (ONE_TO_ONE_ARGS), only the scene's piece of the movie (ONE_TO_ONE_ENV), its Topaz
    on THIS computer (``topaz_on``: this computer's kind; ``enhance_dir``: the compilation's own topaz folder)."""
    from . import enhance as E
    from . import flow
    from . import projects as P
    from .run import JobRun
    p = P.load(part.project)
    topaz_on = topaz_on or E._kind(None)                 # noqa: SLF001 - "pc" / "laptop": this computer
    lay_box = (p.data.get("compilation_part") or {}).get("box")
    comp_file = p.file("competitor")
    if lay_box and comp_file is not None:        # the picture band the matcher is given (pipeline.known_box)
        Path(str(comp_file) + ".box.json").write_text(json.dumps({"box": lay_box}), encoding="utf-8")
    p.update(enhance=None)
    p.update(enhance={"name": E.safe_name(p.folder.name), "folder": enhance_dir or str(E.share_dir()),
                      "state": "skipped", "why": "Topaz comes after the edit", "after_edit": True,
                      "topaz_on": topaz_on})
    job = flow.fill_lengths(flow.edit_job(p, True, 100.0))
    run = JobRun(job, frame=frame, watermark=None)
    run.cmd += ONE_TO_ONE_ARGS
    run.extra_env.update(ONE_TO_ONE_ENV)
    p.set_step("edit", P.RUNNING, run_dir=str(run.run_dir), mode=job.mode, speed=job.speed)
    run.start()
    res = run.wait(None)
    flow.record_edit(p, res)
    part.state = "edited" if res.get("label") in ("PASS", "OK with a note") else "failed"
    part.note = "" if part.state == "edited" else f"edit: {res.get('label')} {(res.get('failures') or [''])[0]}"
    return res


def part_state(part: C.Part) -> str:
    """'enhanced' (its edit plays the Topaz picture), 'no_topaz' (finished without it), 'waiting', 'failed'."""
    from . import projects as P
    p = P.load(part.project)
    ed = p.step("edit")
    if ed.get("state") != P.DONE:
        return "failed" if ed.get("state") == P.FAILED else "waiting"
    rec = p.data.get("enhance") or {}
    st = rec.get("state") if isinstance(rec, dict) else None
    if st == "used" and rec.get("swapped"):
        return "enhanced"
    if st in ("off", "failed") or rec.get("no_topaz"):
        return "no_topaz"
    return "waiting"


# ---------------------------------------------------------------------------------------------------------------------
# join
# ---------------------------------------------------------------------------------------------------------------------

def _part_xml(part: C.Part) -> Path:
    from . import projects as P
    p = P.load(part.project)
    return Path(p.step("edit").get("run_dir")) / "1_edit.xml"


def joinable(part: C.Part) -> bool:
    """5 Dec: the part has an edit to put on the timeline (a part still waiting for its movie file has none: its
    place stays empty, the other parts are joined)."""
    try:
        return bool(part.project) and _part_xml(part).is_file()
    except Exception:  # noqa: BLE001
        return False


def _shift(clip: ET.Element, by: int, prefix: str) -> None:
    for tag in ("start", "end"):
        el = clip.find(tag)
        if el is not None and el.text is not None and int(float(el.text)) >= 0:
            el.text = str(int(float(el.text)) + by)
    if clip.get("id"):
        clip.set("id", prefix + clip.get("id"))
    for f in clip.iter("file"):
        if f.get("id"):
            f.set("id", prefix + f.get("id"))
    for lk in clip.iter("linkclipref"):
        lk.text = prefix + (lk.text or "")


def join(folder: Path, lay: C.Layout, extra_video: list[list[ET.Element]] | None = None,
         title: str = "") -> Path:
    """One edit of every part: V1 the pictures, V2 the frame, A1 the sound (each part moved to its first frame on
    the 60 fps timeline), then ``extra_video`` tracks (headline, titles, captions). Media stays where each part's
    edit has it (inside the compilation folder). Writes edit\\1_edit.xml and edit\\2_captions_parts.srt."""
    folder = Path(folder)
    run = folder / "edit"
    (run / "extras" / "media").mkdir(parents=True, exist_ok=True)
    total = int(round((lay.frames) / lay.fps * SEQ_FPS))
    vt: dict[int, list[ET.Element]] = {}
    at: dict[int, list[ET.Element]] = {}
    seen_files: set[str] = set()
    freezes = 0
    for part in lay.parts:
        if not joinable(part):
            continue
        xml = _part_xml(part)
        root = ET.parse(xml).getroot()
        prefix = f"p{part.index}-"
        freezes += _freeze_stills(folder, root, prefix)
        seq = root.find(".//sequence")
        by = int(round(part.first / lay.fps * SEQ_FPS))
        end = int(round((part.last + 1) / lay.fps * SEQ_FPS))
        for kind, store in (("video", vt), ("audio", at)):
            for i, t in enumerate(seq.findall(f"media/{kind}/track")):
                for c in t.findall("clipitem"):
                    c2 = copy.deepcopy(c)
                    # the file's full description once per file id (later clips: <file id=.../>)
                    for f in c2.iter("file"):
                        fid = prefix + (f.get("id") or "")
                        if fid in seen_files:
                            for ch in list(f):
                                f.remove(ch)
                        elif len(f):
                            seen_files.add(fid)
                    _shift(c2, by, prefix)
                    # a still (the frame) ends where the part ends
                    st, en = int(c2.findtext("start")), int(c2.findtext("end"))
                    if en > end:
                        c2.find("end").text = str(end)
                    if st < end:
                        store.setdefault(i, []).append(c2)
    xm = ET.Element("xmeml", version="5")
    seq = ET.SubElement(xm, "sequence", id="sequence-1")
    ET.SubElement(seq, "name").text = title or "Compilation"
    ET.SubElement(seq, "duration").text = str(total)
    r = ET.SubElement(seq, "rate")
    ET.SubElement(r, "timebase").text = str(SEQ_FPS)
    ET.SubElement(r, "ntsc").text = "FALSE"
    media = ET.SubElement(seq, "media")
    vid = ET.SubElement(media, "video")
    fm = ET.SubElement(ET.SubElement(vid, "format"), "samplecharacteristics")
    r2 = ET.SubElement(fm, "rate")
    ET.SubElement(r2, "timebase").text = str(SEQ_FPS)
    ET.SubElement(r2, "ntsc").text = "FALSE"
    ET.SubElement(fm, "width").text = str(SEQ_W)
    ET.SubElement(fm, "height").text = str(SEQ_H)
    ET.SubElement(fm, "pixelaspectratio").text = "square"
    for i in sorted(vt):
        tr = ET.SubElement(vid, "track")
        for c in sorted(vt[i], key=lambda c: int(c.findtext("start"))):
            tr.append(c)
    for extra in extra_video or []:
        tr = ET.SubElement(vid, "track")
        for c in extra:
            tr.append(c)
    aud = ET.SubElement(media, "audio")
    for i in sorted(at):
        tr = ET.SubElement(aud, "track")
        for c in sorted(at[i], key=lambda c: int(c.findtext("start"))):
            tr.append(c)
    ET.indent(xm)
    out = run / "1_edit.xml"
    tmp = out.with_suffix(".xml.tmp")
    tmp.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + ET.tostring(xm, encoding="unicode"),
                   encoding="utf-8")
    tmp.replace(out)
    join.freezes = freezes                           # (finish reports it)
    return out


REFIT_MIN_ECC = 0.90          # a clip's framing is changed only when its frame then matches the Short's this well


def _media_frame(src: Path, t: float) -> np.ndarray | None:
    p = C.probe(src)
    vs, _a = C.stream_starts(src)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, vs + t):.6f}", "-i", str(src), "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True, timeout=300).stdout
    n = p["width"] * p["height"]
    return np.frombuffer(raw, np.uint8)[:n].reshape(p["height"], p["width"]) if len(raw) >= n else None


def refit_framing(xml: Path, short: Path, lay: C.Layout) -> dict:
    """5 Dec (the checker, run 1: every clip 2-3 % too big and 18 px aside -- the part's edit fills its frame's hole
    and centres the person speaking): each V1 clip's Scale / Position measured again against the Short itself -- the
    clip's own middle frame (its media at its in point) aligned onto the Short's frame at that moment (OpenCV ECC,
    the band's upper part: no captions), and written back when the two then match (REFIT_MIN_ECC). Returns
    {"clips", "changed", "rows"}."""
    import cv2
    from . import compilation_text as T
    from . import share_zip
    root = ET.parse(xml).getroot()
    seq = root.find(".//sequence")
    tracks = seq.findall("media/video/track")
    files = {f.get("id"): f for f in root.iter("file") if len(f)}
    sy = SEQ_H / lay.height
    top, bottom = int(round(lay.box[1] * sy)), int(round(lay.box[3] * sy))
    t0, t1 = top + 4, top + int((bottom - top) * 0.55)
    rows, changed = [], 0
    for c in (tracks[0].findall("clipitem") if tracks else []):
        f = c.find("file")
        full = files.get(f.get("id")) if f is not None else None
        if full is None:
            continue
        src = share_zip._path_of_url(full.findtext("pathurl") or "")            # noqa: SLF001
        if src is None or not Path(src).is_file() or Path(src).suffix.lower() in (".png", ".jpg"):
            continue
        eff = next((e for e in c.iter("effect") if e.findtext("effectid") == "basic"), None)
        if eff is None or any((e.findtext("name") or "").lower().find("flip") >= 0 for e in c.iter("effect")):
            continue
        par = {pp.findtext("parameterid"): pp for pp in eff.findall("parameter")}
        if "scale" not in par or "center" not in par:
            continue
        try:
            st, en, cin = int(c.findtext("start")), int(c.findtext("end")), int(c.findtext("in"))
            s = float(par["scale"].findtext("value"))
            hz = float(par["center"].findtext("value/horiz") or 0)
            vt = float(par["center"].findtext("value/vert") or 0)
        except (TypeError, ValueError):
            continue
        r = c.find("rate")
        rate = float(r.findtext("timebase") or SEQ_FPS) if r is not None else SEQ_FPS
        if r is not None and (r.findtext("ntsc") or "").upper() == "TRUE":
            rate = rate * 1000 / 1001
        speed = 1.0
        for e in c.iter("effect"):
            if e.findtext("effectid") == "timeremap":
                for pp in e.findall("parameter"):
                    if pp.findtext("parameterid") == "speed":
                        try:
                            speed = float(pp.findtext("value")) / 100.0
                        except (TypeError, ValueError):
                            pass
        mid = (st + en) // 2
        try:
            m = _media_frame(Path(src), (cin + (mid - st) * speed) / rate)
            comp = T.to_canvas(C.frame_rgb(short, int(mid / SEQ_FPS * lay.fps), lay.fps)).astype(np.float32).mean(2)
        except Exception:  # noqa: BLE001
            continue
        if m is None:
            continue
        h, w = m.shape
        g = 0.5 * s / 100.0
        mm = cv2.resize(m, (max(8, int(round(w * g))), max(8, int(round(h * g)))), interpolation=cv2.INTER_AREA)
        tpl = cv2.resize(comp[t0:t1], (SEQ_W // 2, (t1 - t0) // 2), interpolation=cv2.INTER_AREA)
        pos = (SEQ_W / 2 + hz * w, SEQ_H / 2 + vt * h)
        warp = np.array([[1, 0, g * w / 2 - 0.5 * pos[0]], [0, 1, g * h / 2 + 0.5 * (t0 - pos[1])]], np.float32)
        try:
            cc, warp = cv2.findTransformECC(tpl, mm.astype(np.float32), warp, cv2.MOTION_AFFINE,
                                            (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 200, 1e-6), None, 5)
        except cv2.error:
            rows.append({"clip": c.get("id"), "ecc": None})
            continue
        ax, ay = float(warp[0, 0]), float(warp[1, 1])
        a = (ax + ay) / 2
        stretched = abs(ax / ay - 1.0) > 0.003         # (the Short stretched it: the bake makes the height right)
        tx, ty = float(warp[0, 2]), float(warp[1, 2])
        kx, ky = (ax, ay) if stretched else (a, a)
        # x_media = k / (2 g) * (x_seq - (0, t0)) + (tx, ty) / g  ->  the media centre's place in the sequence
        px = (w / 2 - tx / g) / (kx / (2 * g))
        py = (h / 2 - ty / g) / (ky / (2 * g)) + t0
        s_new = s / (ax if stretched else a)
        row = {"clip": c.get("id"), "ecc": round(float(cc), 4), "scale": [round(s, 3), round(s_new, 3)],
               "pos": [[round(pos[0], 1), round(pos[1], 1)], [round(px, 1), round(py, 1)]],
               "stretch": round(float(warp[0, 0] / warp[1, 1]), 5)}      # (height / width scale of the Short's)
        rows.append(row)
        if cc >= REFIT_MIN_ECC and 0.8 < a < 1.25:
            par["scale"].find("value").text = f"{s_new:.4f}"
            par["center"].find("value/horiz").text = f"{(px - SEQ_W / 2) / w:.7f}"
            par["center"].find("value/vert").text = f"{(py - SEQ_H / 2) / h:.7f}"
            changed += 1
            row["changed"] = True
    tmp = xml.with_suffix(".refit.tmp")
    tmp.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + ET.tostring(root, encoding="unicode"),
                   encoding="utf-8")
    tmp.replace(xml)
    return {"clips": len(rows), "changed": changed, "rows": rows}


def _clip_facts(c: ET.Element, files: dict) -> dict | None:
    """A V1 clip's media file, rate, speed, start / end / in, Scale and Position (None: a still or no media)."""
    from . import share_zip
    f = c.find("file")
    full = files.get(f.get("id")) if f is not None else None
    if full is None:
        return None
    src = share_zip._path_of_url(full.findtext("pathurl") or "")                # noqa: SLF001
    if src is None or not Path(src).is_file() or Path(src).suffix.lower() in (".png", ".jpg", ".jpeg"):
        return None
    r = c.find("rate")
    rate = float(r.findtext("timebase") or SEQ_FPS) if r is not None else SEQ_FPS
    if r is not None and (r.findtext("ntsc") or "").upper() == "TRUE":
        rate = rate * 1000 / 1001
    speed, s, hz, vt = 1.0, 100.0, 0.0, 0.0
    for e in c.iter("effect"):
        for pp in e.findall("parameter"):
            pid = pp.findtext("parameterid")
            try:
                if e.findtext("effectid") == "timeremap" and pid == "speed":
                    speed = float(pp.findtext("value")) / 100.0
                elif e.findtext("effectid") == "basic" and pid == "scale":
                    s = float(pp.findtext("value"))
                elif e.findtext("effectid") == "basic" and pid == "center":
                    hz = float(pp.findtext("value/horiz") or 0)
                    vt = float(pp.findtext("value/vert") or 0)
            except (TypeError, ValueError):
                pass
    try:
        st, en, cin = int(c.findtext("start")), int(c.findtext("end")), int(c.findtext("in"))
    except (TypeError, ValueError):
        return None
    return {"src": Path(src), "rate": rate, "speed": speed, "start": st, "end": en, "in": cin, "scale": s,
            "hz": hz, "vt": vt}


def _frames_from(src: Path, first: int, fps: float, size: tuple[int, int] | None = None, pix: str = "yuv420p"):
    """The file's frames from frame ``first`` on (by their own number), one by one (bytes)."""
    p = C.probe(src)
    w, h = size or (p["width"], p["height"])
    vs, _a = C.stream_starts(src)
    vf = ["-vf", f"scale={w}:{h}:flags=area"] if size else []
    proc = subprocess.Popen(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, vs + (first - 0.25) / fps):.6f}", "-i",
                             str(src), *vf, "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", pix, "-"],
                            stdout=subprocess.PIPE)
    n = w * h * 3 // 2 if pix == "yuv420p" else w * h
    try:
        while True:
            b = proc.stdout.read(n)
            if len(b) < n:
                return
            yield b
    finally:
        proc.kill()
        proc.wait()


def _shift_yuv(buf: bytes, w: int, h: int, dx: float, dy: float) -> bytes:
    """A yuv420p frame's picture moved by (dx, dy) of its own pixels (edges repeated)."""
    import cv2
    y = np.frombuffer(buf, np.uint8, w * h).reshape(h, w)
    u = np.frombuffer(buf, np.uint8, (w // 2) * (h // 2), w * h).reshape(h // 2, w // 2)
    v = np.frombuffer(buf, np.uint8, (w // 2) * (h // 2), w * h + (w // 2) * (h // 2)).reshape(h // 2, w // 2)
    m1 = np.float32([[1, 0, dx], [0, 1, dy]])
    m2 = np.float32([[1, 0, dx / 2], [0, 1, dy / 2]])
    y2 = cv2.warpAffine(y, m1, (w, h), borderMode=cv2.BORDER_REPLICATE)
    u2 = cv2.warpAffine(u, m2, (w // 2, h // 2), borderMode=cv2.BORDER_REPLICATE)
    v2 = cv2.warpAffine(v, m2, (w // 2, h // 2), borderMode=cv2.BORDER_REPLICATE)
    return y2.tobytes() + u2.tobytes() + v2.tobytes()


def raw_rates(lay: C.Layout) -> dict[str, float]:
    """The movie's own frame rate behind every part's Topaz picture ({the enhanced file's path: fps})."""
    from fractions import Fraction
    from . import projects as P
    from .enhance import PROJECT_FILE, PROJECT_SUB
    out = {}
    for part in lay.parts:
        if not joinable(part):
            continue
        try:
            rec = P.load(part.project).data.get("enhance") or {}
            fps = (rec.get("piece") or {}).get("fps")
            run = _part_xml(part).parent
            for f in [Path(part.project) / PROJECT_SUB / PROJECT_FILE, *run.glob("extras/media/*enhanced*")]:
                if fps:
                    out[os.path.normcase(str(Path(f).resolve()))] = float(Fraction(str(fps)))
        except Exception:  # noqa: BLE001
            continue
    return out


GRADE_POINTS = (1, 5, 15, 30, 50, 70, 85, 95, 99)     # (ffmpeg's curves refused 17 points close together)     # percentiles of each colour channel


def measure_grade(xml: Path, short: Path, lay: C.Layout) -> dict[str, list]:
    """5 Dec (the copy was 2.5x darker than the Short in The Fast and the Furious: the competitor brightened its
    picture): every part's colour grade, measured on the Short -- each V1 clip's middle frame placed as the timeline
    places it, against the Short's frame there (the band's upper part, where both show picture); per colour channel
    the copy's levels mapped onto the Short's (the same percentiles). {"p1-": [[(x, y) ...] for r, g, b], ...} in 0..1."""
    import cv2
    from . import compilation_text as T
    root = ET.parse(xml).getroot()
    tracks = root.find(".//sequence").findall("media/video/track")
    files = {f.get("id"): f for f in root.iter("file") if len(f)}
    sy = SEQ_H / lay.height
    top, bottom = int(round(lay.box[1] * sy)), int(round(lay.box[3] * sy))
    r0, r1 = top + 8, top + int((bottom - top) * 0.55)
    got: dict[str, list] = {}
    for c in (tracks[0].findall("clipitem") if tracks else []):
        fc = _clip_facts(c, files)
        if fc is None:
            continue
        key = (c.get("id") or "").split("-")[0] + "-"
        mid = (fc["start"] + fc["end"]) // 2
        try:
            t = (fc["in"] + (mid - fc["start"])) * fc["speed"] / fc["rate"]
            pr = C.probe(fc["src"])
            vs, _a = C.stream_starts(fc["src"])
            raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, vs + t):.6f}", "-i", str(fc["src"]),
                                  "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                                 capture_output=True, timeout=300).stdout
            w, h = pr["width"], pr["height"]
            fr = np.frombuffer(raw, np.uint8)[:w * h * 3].reshape(h, w, 3)
            comp = T.to_canvas(C.frame_rgb(short, int(mid / SEQ_FPS * lay.fps), lay.fps))
        except Exception:  # noqa: BLE001
            continue
        g = fc["scale"] / 100.0
        pos = (SEQ_W / 2 + fc["hz"] * w, SEQ_H / 2 + fc["vt"] * h)
        M = np.float32([[g, 0, pos[0] - g * w / 2], [0, g, pos[1] - g * h / 2]])
        placed = cv2.warpAffine(fr, M, (SEQ_W, SEQ_H))
        mask = cv2.warpAffine(np.full((h, w), 255, np.uint8), M, (SEQ_W, SEQ_H))[r0:r1] > 200
        if mask.sum() < 1000:
            continue
        got.setdefault(key, []).append((placed[r0:r1][mask], comp[r0:r1][mask]))
    out = {}
    for key, pairs in got.items():
        a = np.concatenate([x for x, _y in pairs]).astype(np.float32)
        b = np.concatenate([y for _x, y in pairs]).astype(np.float32)
        chans = []
        for ch in range(3):
            xs, ys = np.percentile(a[:, ch], GRADE_POINTS), np.percentile(b[:, ch], GRADE_POINTS)
            pts, last = [], -1.0
            for x, y in zip(xs / 255.0, ys / 255.0):
                if x > last + 0.03:                          # (curves wants x rising, not too close)
                    pts.append((round(float(x), 4), round(float(min(1.0, max(0.0, y))), 4)))
                    last = x
            if pts[0][0] > 0:
                pts.insert(0, (0.0, 0.0))
            if pts[-1][0] < 1:
                pts.append((1.0, max(pts[-1][1], 1.0 if pts[-1][1] > 0.9 else pts[-1][1])))
            chans.append(pts)
        out[key] = chans
    return out


def _curves_filter(grade: list) -> str:
    return "curves=" + ":".join(f"{n}='{' '.join(f'{x:g}/{y:g}' for x, y in pts)}'" for n, pts in zip("rgb", grade))


def grade_png(png: Path, grade: list) -> None:
    """The part's grade put on a still (a freeze) in place."""
    from PIL import Image
    im = Image.open(png)
    a = np.asarray(im.convert("RGBA")).astype(np.float32)
    for ch, pts in enumerate(grade):
        xs, ys = zip(*pts)
        a[..., ch] = np.interp(a[..., ch] / 255.0, xs, ys) * 255.0
    Image.fromarray(np.clip(a, 0, 255).astype(np.uint8), "RGBA").save(png)


MOVE_STEP = 4                 # a moving clip's position is measured every this many frames (then in between)
MOVE_MIN_GAIN = 0.03          # ... and kept only when the clip then matches the Short this much better on average


def measure_moves(xml: Path, short: Path, lay: C.Layout) -> dict[str, list]:
    """5 Dec (F&F's moving shots: the Short's picture moved against the movie's by up to 28 px from frame to frame -- a
    moving crop): each V1 clip's position measured on the Short every MOVE_STEP frames (OpenCV ECC, translation, the
    band's upper part), smoothed, in between interpolated -- {clip id: [(dx, dy) sequence px per frame]} for the clips
    it helps (MOVE_MIN_GAIN). The bake moves each frame's picture by its own (dx, dy)."""
    import cv2
    from . import compilation_text as T
    root = ET.parse(xml).getroot()
    tracks = root.find(".//sequence").findall("media/video/track")
    files = {f.get("id"): f for f in root.iter("file") if len(f)}
    sy = SEQ_H / lay.height
    top, bottom = int(round(lay.box[1] * sy)), int(round(lay.box[3] * sy))
    r0, r1 = (top + 8) // 2, (top + int((bottom - top) * 0.55)) // 2

    def z(a, b):
        a = a - a.mean()
        b = b - b.mean()
        d = np.sqrt((a * a).sum() * (b * b).sum())
        return float((a * b).sum() / d) if d > 0 else 0.0

    out: dict[str, list] = {}
    for c in (tracks[0].findall("clipitem") if tracks else []):
        fc = _clip_facts(c, files)
        if fc is None or fc["end"] - fc["start"] < 2 * MOVE_STEP:
            continue
        pr = C.probe(fc["src"])
        sf, w, h = pr["fps"], pr["width"], pr["height"]
        g = 0.5 * fc["scale"] / 100.0
        sw, sh = max(2, int(round(w * g)) // 2 * 2), max(2, int(round(h * g)) // 2 * 2)
        pos = (SEQ_W / 2 + fc["hz"] * w, SEQ_H / 2 + fc["vt"] * h)
        M = np.float32([[1, 0, 0.5 * pos[0] - sw / 2], [0, 1, 0.5 * pos[1] - sh / 2]])
        n = fc["end"] - fc["start"]
        js = list(range(0, n, MOVE_STEP)) + ([n - 1] if (n - 1) % MOVE_STEP else [])
        idx = [int(np.floor((fc["in"] + j) * fc["speed"] / fc["rate"] * sf + 1e-6)) for j in js]
        frames, cur = {}, idx[0] - 1
        for b in _frames_from(fc["src"], idx[0], sf, (sw, sh), "gray"):
            cur += 1
            if cur in idx:
                frames[cur] = np.frombuffer(b, np.uint8).reshape(sh, sw).astype(np.float32)
            if cur >= idx[-1]:
                break
        pts, gain = [], []
        for j, fi in zip(js, idx):
            fr = frames.get(fi)
            if fr is None:
                continue
            try:
                comp = T.to_canvas(C.frame_rgb(short, int((fc["start"] + j) / SEQ_FPS * lay.fps), lay.fps))
            except Exception:  # noqa: BLE001
                continue
            comp = cv2.resize(comp.astype(np.float32).mean(2), (SEQ_W // 2, SEQ_H // 2),
                              interpolation=cv2.INTER_AREA)[r0:r1]
            placed = cv2.warpAffine(fr, M, (SEQ_W // 2, SEQ_H // 2))[r0:r1]
            W = np.eye(2, 3, dtype=np.float32)
            try:
                cc, W = cv2.findTransformECC(comp, placed, W, cv2.MOTION_TRANSLATION,
                                             (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 100, 1e-5), None, 5)
            except cv2.error:
                continue
            t = (float(W[0, 2]), float(W[1, 2]))
            moved = cv2.warpAffine(placed, np.float32([[1, 0, -t[0]], [0, 1, -t[1]]]), (placed.shape[1], placed.shape[0]))
            before, after = z(comp, placed), z(comp, moved)
            if after > before and abs(t[0]) < 40 and abs(t[1]) < 40:
                pts.append((j, -2 * t[0], -2 * t[1]))     # (sequence px: the picture goes this way)
                gain.append(after - before)
            else:
                pts.append((j, 0.0, 0.0))
                gain.append(0.0)
        if len(pts) < 2 or float(np.mean(gain)) < MOVE_MIN_GAIN:
            continue
        jj = np.array([p[0] for p in pts], np.float32)
        dx = np.array([p[1] for p in pts], np.float32)
        dy = np.array([p[2] for p in pts], np.float32)
        if len(dx) >= 3:                                  # a lone wrong measure does not make the picture jump
            dx = np.array([np.median(dx[max(0, i - 1):i + 2]) for i in range(len(dx))], np.float32)
            dy = np.array([np.median(dy[max(0, i - 1):i + 2]) for i in range(len(dy))], np.float32)
        allj = np.arange(n, dtype=np.float32)
        out[c.get("id")] = [(round(float(a), 2), round(float(b), 2)) for a, b in
                            zip(np.interp(allj, jj, dx), np.interp(allj, jj, dy))]
    return out


def bake_retimed(folder: Path, xml: Path, holds: dict[str, float] | None = None,
                 grades: dict[str, list] | None = None, stretches: dict[str, float] | None = None,
                 moves: dict[str, list] | None = None) -> int:
    """5 Dec: Premiere's build places every clip at 100 % (its scripting has no speed): a clip the competitor slowed
    down or sped up (Batman: one at 50 %, one at 98.7 %) showed the wrong frames -- past the piece's end: black. For a
    compilation every such clip's frames are written into a clip of their own (60 fps, the very source frame each
    sequence frame shows: frame = floor(source time x the file's rate)), placed at 100 %. Returns how many.

    5 Dec, ``holds`` ({Topaz file: the movie's rate}): Topaz's 60 fps picture INVENTS the pictures between two movie
    frames; the Short shows every movie frame 2 or 3 times (h4n_-7_7Pqs: the checker found the copy's frame closer to
    the competitor's next or previous frame every 2-3 frames). Each such clip is baked too: every sequence frame
    holds the Topaz frame at its movie frame's own instant (floor(time x the movie's rate)) -- the Short's pattern."""
    holds = holds or {}
    root = ET.parse(xml).getroot()
    seq = root.find(".//sequence")
    tracks = seq.findall("media/video/track")
    files = {f.get("id"): f for f in root.iter("file") if len(f)}
    out_dir = Path(folder) / "edit" / "extras" / "media" / "speed"
    made = 0
    for c in (tracks[0].findall("clipitem") if tracks else []):
        fc = _clip_facts(c, files)
        if fc is None or fc["speed"] <= 0:
            continue
        rf = holds.get(os.path.normcase(str(Path(fc["src"]).resolve())))
        grade = (grades or {}).get((c.get("id") or "").split("-")[0] + "-")
        mv = (moves or {}).get(c.get("id") or "")
        if abs(fc["speed"] - 1.0) < 1e-6 and not rf and not grade and not mv:
            continue
        pr = C.probe(fc["src"])
        sf, w, h = pr["fps"], pr["width"], pr["height"]
        n = fc["end"] - fc["start"]
        want = []
        for j in range(n):
            t = (fc["in"] * fc["speed"] + j * fc["speed"]) / fc["rate"]
            if rf:                                       # the movie frame's own instant, then Topaz's frame there
                want.append(int(round(np.floor(t * rf + 1e-6) / rf * sf)))
            else:
                want.append(int(np.floor(t * sf + 1e-6)))
        out_dir.mkdir(parents=True, exist_ok=True)
        dst = out_dir / f"{c.get('id')}.mp4"
        # written at the size it is shown (a 3840 px Topaz picture at 45 % on the 1080 px sequence: 1728 px) -- a 4K
        # clip of each made Premiere's build pass its 10 minutes; Scale becomes ~100 %, the place stays
        k = min(1.0, fc["scale"] / 100.0 * 1.02)
        bw, bh = max(2, int(np.ceil(w * k / 2)) * 2), max(2, int(np.ceil(h * k / 2)) * 2)
        # 5 Dec: the Short stretched some pictures a little (F&F's scope picture: 1.3 % taller for its width) -- a
        # Premiere clip has one Scale, so the stretch goes into the baked picture itself
        st = float((stretches or {}).get(c.get("id") or "", 1.0))
        if abs(st - 1.0) > 0.003 and 0.9 < st < 1.1:
            bh = max(2, int(round(h * bw / w * st / 2)) * 2)
        def _write(vf: str) -> bool:
            enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s",
                                    f"{w}x{h}", "-r", str(SEQ_FPS), "-i", "-", "-vf", vf, "-c:v", "libx264", "-crf", "14",
                                    "-preset", "fast", "-pix_fmt", "yuv420p", "-video_track_timescale", "60000", str(dst)],
                                   stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
            cur, buf = want[0] - 1, None
            it = _frames_from(fc["src"], want[0], sf)
            try:
                for jn, k in enumerate(want):
                    while cur < k:
                        buf = next(it)
                        cur += 1
                    if mv and jn < len(mv) and (abs(mv[jn][0]) > 0.25 or abs(mv[jn][1]) > 0.25):
                        enc.stdin.write(_shift_yuv(buf, w, h, mv[jn][0] * 100.0 / fc["scale"],
                                                   mv[jn][1] * 100.0 / fc["scale"]))
                    else:
                        enc.stdin.write(buf)
            except (StopIteration, OSError):
                pass
            finally:
                it.close()
                try:
                    enc.stdin.close()
                except OSError:
                    pass
                enc.wait()
            return enc.returncode == 0 and dst.is_file() and dst.stat().st_size > 0

        base = f"scale={bw}:{bh}:flags=lanczos"
        try:
            ok = _write(base + (f",{_curves_filter(grade)}" if grade else ""))
            if not ok and grade:                         # (the grade refused: the clip without it)
                ok = _write(base)
        except Exception:  # noqa: BLE001 - this clip stays as it was; the others go on
            ok = False
        if not ok:
            dst.unlink(missing_ok=True)
            continue
        if not dst.is_file():
            continue
        from urllib.parse import quote
        for e in list(c.findall("filter")):
            if (e.findtext("effect/effectid") or "") == "timeremap":
                c.remove(e)
        idx = _drop_file(root, c, c.find("file"))
        nf = ET.Element("file", id=f"file-speed-{c.get('id')}")
        ET.SubElement(nf, "name").text = dst.name
        ET.SubElement(nf, "pathurl").text = "file://localhost/" + quote(str(dst).replace("\\", "/"), safe="/")
        r2 = ET.SubElement(nf, "rate")
        ET.SubElement(r2, "timebase").text = str(SEQ_FPS)
        ET.SubElement(r2, "ntsc").text = "FALSE"
        ET.SubElement(nf, "duration").text = str(n)
        sc = ET.SubElement(ET.SubElement(ET.SubElement(nf, "media"), "video"), "samplecharacteristics")
        ET.SubElement(sc, "width").text = str(bw)
        ET.SubElement(sc, "height").text = str(bh)
        c.insert(idx, nf)
        for e in c.iter("effect"):                    # the same picture on the same place at its new size
            if e.findtext("effectid") != "basic":
                continue
            for pp in e.findall("parameter"):
                pid = pp.findtext("parameterid")
                if pid == "scale":
                    pp.find("value").text = f"{fc['scale'] * w / bw:.4f}"
                elif pid == "center":
                    pp.find("value/horiz").text = f"{fc['hz'] * w / bw:.7f}"
                    pp.find("value/vert").text = f"{fc['vt'] * h / bh:.7f}"
        c.find("in").text, c.find("out").text = "0", str(n)
        if c.find("rate") is not None:
            c.find("rate").find("timebase").text = str(SEQ_FPS)
            c.find("rate").find("ntsc").text = "FALSE"
        if c.find("name") is not None:
            c.find("name").text = dst.name
        made += 1
    if made:
        tmp = xml.with_suffix(".bake.tmp")
        tmp.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + ET.tostring(root, encoding="unicode"),
                       encoding="utf-8")
        tmp.replace(xml)
    return made


TIMING_SPAN = 8               # a clip's in point is tried this many frames earlier / later
TIMING_GAIN = 0.01            # ... and moved when its pictures then match the Short this much better


def refit_timing(xml: Path, short: Path, lay: C.Layout) -> dict:
    """5 Dec (the checker, run 2: Batman's and F&F's clips 3-6 frames early): each V1 clip's in point tried
    +-TIMING_SPAN frames; the one whose pictures (3 frames of the clip, at its framing, the band's upper part) match
    the Short best is kept. {"clips", "moved", "rows"}."""
    import cv2
    from . import compilation_text as T
    root = ET.parse(xml).getroot()
    seq = root.find(".//sequence")
    tracks = seq.findall("media/video/track")
    files = {f.get("id"): f for f in root.iter("file") if len(f)}
    sy = SEQ_H / lay.height
    top, bottom = int(round(lay.box[1] * sy)), int(round(lay.box[3] * sy))
    r0, r1 = (top + 4) // 2, (top + int((bottom - top) * 0.55)) // 2

    def z(a, b):
        a = a - a.mean()
        b = b - b.mean()
        d = np.sqrt((a * a).sum() * (b * b).sum())
        return float((a * b).sum() / d) if d > 0 else 0.0

    rows, moved = [], 0
    for c in (tracks[0].findall("clipitem") if tracks else []):
        fc = _clip_facts(c, files)
        if fc is None or fc["speed"] <= 0 or fc["end"] - fc["start"] < 3:
            continue
        v = fc["speed"]
        pr = C.probe(fc["src"])
        sf, w, h = pr["fps"], pr["width"], pr["height"]
        g = 0.5 * fc["scale"] / 100.0
        sw, sh = max(2, int(round(w * g)) // 2 * 2), max(2, int(round(h * g)) // 2 * 2)
        pos = (SEQ_W / 2 + fc["hz"] * w, SEQ_H / 2 + fc["vt"] * h)
        M = np.float32([[sw / w * w / sw, 0, 0.5 * pos[0] - sw / 2], [0, 1, 0.5 * pos[1] - sh / 2]])
        st, en = fc["start"], fc["end"]
        samples = sorted({min(en - 1, st + 2), (st + en) // 2, max(st, en - 3)})
        scores = np.zeros(2 * TIMING_SPAN + 1)
        ok = True
        for t in samples:
            try:
                comp = T.to_canvas(C.frame_rgb(short, int(t / SEQ_FPS * lay.fps), lay.fps)).astype(np.float32)
            except Exception:  # noqa: BLE001
                ok = False
                break
            comp = cv2.resize(comp.mean(2), (SEQ_W // 2, SEQ_H // 2), interpolation=cv2.INTER_AREA)[r0:r1]
            ticks = [(fc["in"] + (t - st)) * v + d for d in range(-TIMING_SPAN, TIMING_SPAN + 1)]
            idx = [int(np.floor(max(0, k) / fc["rate"] * sf + 1e-6)) for k in ticks]
            first = idx[0]
            frames, cur = {}, first - 1
            for b in _frames_from(fc["src"], first, sf, (sw, sh), "gray"):
                cur += 1
                frames[cur] = np.frombuffer(b, np.uint8).reshape(sh, sw).astype(np.float32)
                if cur >= idx[-1]:
                    break
            for k, fi in enumerate(idx):
                fr = frames.get(fi)
                if fr is None:
                    scores[k] -= 1.0
                    continue
                placed = cv2.warpAffine(fr, M, (SEQ_W // 2, SEQ_H // 2))
                scores[k] += z(comp, placed[r0:r1])
        if not ok:
            continue
        scores /= len(samples)
        best = int(np.argmax(scores))
        d = best - TIMING_SPAN
        row = {"clip": c.get("id"), "now": round(float(scores[TIMING_SPAN]), 4), "best": round(float(scores[best]), 4),
               "by": d}
        rows.append(row)
        di = int(round(d / v))                       # (a retimed clip's in point counts on its own scale)
        if di and scores[best] - scores[TIMING_SPAN] >= TIMING_GAIN and fc["in"] + di >= 0:
            c.find("in").text = str(fc["in"] + di)
            if c.find("out") is not None:
                c.find("out").text = str(int(c.findtext("out")) + di)
            moved += 1
            row["moved"] = True
    if moved:
        tmp = xml.with_suffix(".timing.tmp")
        tmp.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + ET.tostring(root, encoding="unicode"),
                       encoding="utf-8")
        tmp.replace(xml)
    return {"clips": len(rows), "moved": moved, "rows": rows}


def still_clip(cid: str, png: Path, start: int, end: int, center_px: tuple[float, float] | None = None,
               size: tuple[int, int] | None = None) -> ET.Element:
    """A PNG on the timeline (FCP7 clipitem), shown frames start..end, at its own size (scale 100) with its centre at
    ``center_px`` of the 1080x1920 sequence (None: the middle)."""
    c = ET.Element("clipitem", id=cid)
    ET.SubElement(c, "name").text = png.name
    ET.SubElement(c, "enabled").text = "TRUE"
    ET.SubElement(c, "duration").text = str(max(end - start, 1))
    r = ET.SubElement(c, "rate")
    ET.SubElement(r, "timebase").text = str(SEQ_FPS)
    ET.SubElement(r, "ntsc").text = "FALSE"
    ET.SubElement(c, "start").text = str(start)
    ET.SubElement(c, "end").text = str(end)
    ET.SubElement(c, "in").text = "0"
    ET.SubElement(c, "out").text = str(end - start)
    f = ET.SubElement(c, "file", id="file-" + cid)
    ET.SubElement(f, "name").text = png.name
    from urllib.parse import quote
    ET.SubElement(f, "pathurl").text = "file://localhost/" + quote(str(png).replace("\\", "/"), safe="/")
    w, h = size or (SEQ_W, SEQ_H)
    sc = ET.SubElement(ET.SubElement(ET.SubElement(f, "media"), "video"), "samplecharacteristics")
    ET.SubElement(sc, "width").text = str(w)
    ET.SubElement(sc, "height").text = str(h)
    eff = ET.SubElement(ET.SubElement(c, "filter"), "effect")
    ET.SubElement(eff, "name").text = "Basic Motion"
    ET.SubElement(eff, "effectid").text = "basic"
    for pid, val in (("scale", "100"), ("rotation", "0")):
        pr = ET.SubElement(eff, "parameter")
        ET.SubElement(pr, "parameterid").text = pid
        ET.SubElement(pr, "value").text = val
    cx, cy = center_px or (SEQ_W / 2, SEQ_H / 2)
    pr = ET.SubElement(eff, "parameter")
    ET.SubElement(pr, "parameterid").text = "center"
    v = ET.SubElement(pr, "value")
    ET.SubElement(v, "horiz").text = f"{(cx - SEQ_W / 2) / w:.7f}"
    ET.SubElement(v, "vert").text = f"{(cy - SEQ_H / 2) / h:.7f}"
    return c


# ---------------------------------------------------------------------------------------------------------------------
# finish: texts, join, the Premiere project, the zip
# ---------------------------------------------------------------------------------------------------------------------

def _project_json(folder: Path, lay: C.Layout) -> None:
    from . import projects as P
    pj = Path(folder) / "project.json"
    if not pj.is_file():
        pj.write_text(json.dumps({"version": 1, "name": Path(folder).name, "kind": "compilation",
                                  "title": lay.headline}, indent=1, ensure_ascii=False), encoding="utf-8")
    p = P.load(folder)
    if not p.data.get("kind"):
        p.update(kind="compilation")


def part_captions(part: C.Part, fps: float) -> list:
    """The part's captions (its edit's 2_captions.srt), moved to the compilation's time."""
    from . import ppro_captions
    if not joinable(part):
        return []
    srt = _part_xml(part).parent / "2_captions.srt"
    off = part.first / fps
    out = []
    for c in ppro_captions.read_srt(srt) if srt.is_file() else []:
        out.append(ppro_captions.Cap(c.start + off, c.end + off, c.text))
    return out


def _end_own_premiere(folder: Path) -> bool:
    """Premiere is ended (its process) only when the project in its title is this compilation's own build."""
    try:
        from . import premiere
        st = premiere.state()
        if not st.running or st.project is None or not st.pid:
            return False
        own = Path(folder).resolve()
        if own not in Path(st.project).resolve().parents:
            return False
        subprocess.run(["taskkill", "/PID", str(st.pid), "/T", "/F"], capture_output=True, timeout=60)
        time.sleep(5)
        return True
    except Exception:  # noqa: BLE001
        return False


def finish(folder: Path, zip_it: bool = True, build: bool = True) -> dict:
    from . import compilation_text as T
    from . import ppro_build, share_zip
    folder = Path(folder)
    lay, rest = C.load_state(folder)
    short = Path(rest["short"])
    try:                     # a Premiere with no project open still holds the last build's pictures (PermissionError)
        from . import ppro_bridge
        # 5 Dec: closing this compilation's own project hung Premiere twice (closeDocument never came back): when
        # the project open in Premiere is this compilation's own build, Premiere is ended right away
        if not _end_own_premiere(folder):
            if ppro_bridge.alive():
                ppro_build.project_op("close", ppro_build.target_for(folder / "edit"), timeout=90)
            ppro_build.quit_premiere()
    except Exception:  # noqa: BLE001
        # 5 Dec: Premiere's closeDocument never came back (10:14 -> 10:49: every job after it waited, both builds
        # "no answer from Premiere in 600 s"). When the only project it has open is THIS compilation's own build, it
        # is ended (nothing of yours is in it); any other project open: left alone, the build says why.
        _end_own_premiere(folder)
    media = folder / "edit" / "extras" / "media" / "text"
    media.mkdir(parents=True, exist_ok=True)
    sy = SEQ_H / lay.height
    top, bottom = int(round(lay.box[1] * sy)), int(round(lay.box[3] * sy))
    rep: dict = {}
    # the headline: the area above the band, from the middle of the video
    img = T.to_canvas(C.frame_rgb(short, lay.frames // 2, lay.fps))
    total = int(round(lay.frames / lay.fps * SEQ_FPS))
    head = T.static_text(img, 0, top, media / "headline.png")
    tracks: list[list[ET.Element]] = []
    if head:
        tracks.append([still_clip("headline", head, 0, total)])
    # the titles: the area under the band, from each part's middle frame
    titles = []
    for part in lay.parts:
        a = int(round(part.first / lay.fps * SEQ_FPS))
        b = int(round((part.last + 1) / lay.fps * SEQ_FPS))
        im = T.to_canvas(C.frame_rgb(short, (part.first + part.last) // 2, lay.fps))
        png = T.static_text(im, bottom, SEQ_H, media / f"title_{part.index:02d}.png")
        if png:
            titles.append(still_clip(f"title-{part.index}", png, a, b))
    if titles:
        tracks.append(titles)
    # the captions: the parts' words and times, drawn in the competitor's measured look
    caps = [c for part in lay.parts for c in part_captions(part, lay.fps)]
    caps.sort(key=lambda c: c.start)
    for a, b in zip(caps, caps[1:]):        # one track: a caption ends where the next one starts (no overlap)
        a.end = min(a.end, b.start)
    caps = [c for c in caps if c.end > c.start]
    rep["captions"] = len(caps)
    if caps:
        band = (int(round(lay.box[0] * SEQ_W / lay.width)), top, int(round(lay.box[2] * SEQ_W / lay.width)), bottom)
        pick = caps[::max(1, len(caps) // 8)][:8]
        samples = [(T.to_canvas(C.frame_rgb(short, int((c.start + c.end) / 2 * lay.fps), lay.fps)), c.text, band)
                   for c in pick]
        st = T.caption_style(samples)
        rep["caption_style"] = {"font": Path(st.font).name, "size": st.size, "outline": st.stroke,
                                "centre_x": st.cx, "baseline": st.baseline, "match": round(st.score, 3)}
        # 4 Dec: the words as the competitor wrote them (its punctuation and capitals: "God!" not "God"), read from
        # its own frame, when they read like the same words; else the edit's
        import difflib
        rows = (int(st.baseline - st.size * 1.2), int(st.baseline + st.size * 0.5))
        fixed = 0
        for c in caps:
            try:
                im = T.to_canvas(C.frame_rgb(short, int((c.start + c.end) / 2 * lay.fps), lay.fps))
                seen, _items = C.ocr_text(im[max(0, rows[0]):rows[1], band[0]:band[2]])
                if seen and seen != c.text and difflib.SequenceMatcher(
                        None, C.norm_title(seen), C.norm_title(c.text)).ratio() >= 0.8:
                    c.text, fixed = seen, fixed + 1
            except Exception:  # noqa: BLE001
                pass
        rep["captions_as_competitor"] = fixed
        # 4 Dec: the competitor's own captions (its frames, its words) when they can be read; the parts' as fallback
        try:
            own = T.competitor_captions(short, lay.fps, band, rows)
        except Exception:  # noqa: BLE001
            own = []
        if own:
            from . import ppro_captions
            caps = [ppro_captions.Cap(s0 / lay.fps, (e0 + 1) / lay.fps, t) for s0, e0, t in own]
            rep["captions_from"] = f"the competitor's own: {len(caps)}"
            # the look measured again on the competitor's own captions: their exact words on their exact frames
            # (the first measure used the parts' words, which may be on other frames: Oswald ExtraLight 72 was
            # taken for Oswald Medium 58)
            pick = caps[::max(1, len(caps) // 8)][:8]
            samples = [(T.to_canvas(C.frame_rgb(short, int((c.start + c.end) / 2 * lay.fps), lay.fps)), c.text, band)
                       for c in pick]
            try:
                st2 = T.caption_style(samples)
                if st2.score >= st.score:
                    st = st2
            except ValueError:
                pass
            rep["caption_style"] = {"font": Path(st.font).name, "size": st.size, "outline": st.stroke,
                                    "centre_x": st.cx, "baseline": st.baseline, "match": round(st.score, 3)}
        clips = []
        for k, c in enumerate(caps):
            png = T.caption_png(c.text, st, media / f"caption_{k + 1:03d}.png")
            a, b = int(round(c.start * SEQ_FPS)), int(round(c.end * SEQ_FPS))
            if b > a:
                clips.append(still_clip(f"caption-{k + 1}", png, a, b))
        tracks.append(clips)
        rest["caption_rows"] = [int(st.baseline - st.size * 1.05), int(st.baseline + st.size * 0.4)]
        from . import ppro_captions
        lines = []
        for k, c in enumerate(caps):
            def tc(x):
                ms = int(round(x * 1000))
                return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
            lines += [str(k + 1), f"{tc(c.start)} --> {tc(c.end)}", c.text, ""]
        (folder / "edit" / "2_captions_parts.srt").write_text("\n".join(lines), encoding="utf-8")
    # 5 Dec: every text ON the picture (the captions AND the name cards at each part's end: "Keaton (hated the new
    # Batman style)") cut out of the Short itself, on its exact frames -- the same letters to the pixel; the drawn
    # captions above stay only when nothing could be cut out
    try:
        tband = (int(round(lay.box[0] * SEQ_W / lay.width)), top, int(round(lay.box[2] * SEQ_W / lay.width)), bottom)
        texts = T.band_texts(short, lay.fps, tband, media / "band")
    except Exception as e:  # noqa: BLE001
        texts = []
        rep["texts_error"] = f"{type(e).__name__}: {e}"
    if texts:
        if caps and tracks and tracks[-1] and tracks[-1][0].get("id", "").startswith("caption-"):
            tracks.pop()
        for n_tr, tr in enumerate(T.tracks_for(texts)):
            tracks.append([still_clip(f"text-{n_tr + 1}-{k + 1}", png, int(round(s0 / lay.fps * SEQ_FPS)),
                                      int(round((e0 + 1) / lay.fps * SEQ_FPS))) for k, (s0, e0, png) in enumerate(tr)])
        rep["texts"] = len(texts)
        rep["captions_from"] = f"cut out of the Short: {len(texts)} texts"
    xml = join(folder, lay, tracks, title=lay.headline or folder.name)
    rep["xml"] = str(xml)
    try:
        rf = refit_framing(xml, short, lay)
        rep["framing"] = {k: rf[k] for k in ("clips", "changed")}
        (folder / "edit" / "extras").mkdir(parents=True, exist_ok=True)
        (folder / "edit" / "extras" / "framing_refit.json").write_text(json.dumps(rf, indent=1), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        rep["framing"] = {"error": f"{type(e).__name__}: {e}"}
    try:
        rt = refit_timing(xml, short, lay)
        rep["timing"] = {k: rt[k] for k in ("clips", "moved")}
        (folder / "edit" / "extras" / "timing_refit.json").write_text(json.dumps(rt, indent=1), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        rep["timing"] = {"error": f"{type(e).__name__}: {e}"}
    try:                     # 5 Dec: the framing again, now on the right frames (the first fit ran on frames still
        rf2 = refit_framing(xml, short, lay)     # 4-6 frames apart: F&F's clips stayed 4-8 px aside)
        rep["framing2"] = {k: rf2[k] for k in ("clips", "changed")}
        (folder / "edit" / "extras" / "framing_refit2.json").write_text(json.dumps(rf2, indent=1), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        rep["framing2"] = {"error": f"{type(e).__name__}: {e}"}
    try:
        try:
            grades = measure_grade(xml, short, lay)
        except Exception as e:  # noqa: BLE001
            grades, rep["grade_error"] = {}, f"{type(e).__name__}: {e}"
        rep["grades"] = {k: [len(v) for v in g] for k, g in grades.items()}
        (folder / "edit" / "extras" / "grades.json").write_text(json.dumps(grades), encoding="utf-8")
        for png in (folder / "edit" / "extras" / "media" / "freeze").glob("*.png"):
            g = grades.get(png.stem.split("-")[0] + "-")
            if g:
                grade_png(png, g)
        try:
            fr2 = json.loads((folder / "edit" / "extras" / "framing_refit2.json").read_text(encoding="utf-8"))
            stretches = {r["clip"]: r["stretch"] for r in fr2.get("rows", [])
                         if r.get("changed") and r.get("stretch")}
        except (OSError, ValueError):
            stretches = {}
        try:
            moves = measure_moves(xml, short, lay)
        except Exception as e:  # noqa: BLE001
            moves, rep["moves_error"] = {}, f"{type(e).__name__}: {e}"
        rep["moves"] = {k: len(v) for k, v in moves.items()}
        (folder / "edit" / "extras" / "moves.json").write_text(json.dumps(moves), encoding="utf-8")
        rep["speed_baked"] = bake_retimed(folder, xml, raw_rates(lay), grades, stretches, moves)
    except Exception as e:  # noqa: BLE001
        rep["speed_baked"] = f"{type(e).__name__}: {e}"
    rep["freezes"] = getattr(join, "freezes", 0)
    rep["missing"] = [f"part {p.index} ({p.title})" for p in lay.parts if not joinable(p)]
    C.save_state(folder, lay, rest)
    _project_json(folder, lay)
    if build:
        rep["premiere"] = ppro_build.ensure_project(folder, folder / "edit", force=True)
    if zip_it:
        z = share_zip.make(folder, folder / "edit", any_drive=True)      # (5 Dec: a compilation's zip is its result)
        rep["zip"] = str(z) if z else None
        rep["zip_mb"] = round(z.stat().st_size / 1e6) if z else None
    return rep


# ---------------------------------------------------------------------------------------------------------------------
# one compilation, start to end (the Compilation page's queue runs this, one after another)
# ---------------------------------------------------------------------------------------------------------------------

TOPAZ_WAIT_S = 6 * 3600          # how long a part's piece may take with Topaz before the compilation goes on without it
RUN_LOCK = "compilation.lock"    # 5 Dec: one run per compilation, whoever starts it (the page, a script, two computers)
RUN_LOCK_STALE_S = 10 * 60       #   a lock whose run has not beaten for this long is taken over


def compilations_root() -> Path:
    """5 Dec: where a compilation is made -- "Save projects to" when that folder is on a disk of THIS computer (the
    PC's D:/Shared/Projects: on the movies' drive, so every part's movie is a hard link, not a 1.6 GB copy, and its
    zip may be made there -- day 17: no zip on C:), else this computer's projects folder."""
    from . import paths
    try:
        from . import settings as S
        r = S.save_root()
        if S.on_this_computer(r) and Path(r).is_dir():
            return Path(r)
    except Exception:  # noqa: BLE001
        pass
    return paths.projects_root()


def new_folder(url: str, root: Path | None = None) -> Path:
    root = Path(root) if root else compilations_root()
    vid = re.sub(r"[^A-Za-z0-9_-]", "", url.rstrip("/").split("/")[-1].split("?")[0])[:20] or "short"
    folder = root / f"{time.strftime('%Y-%m-%d')}_Compilation {vid}"
    folder.mkdir(parents=True, exist_ok=True)
    if url and not (folder / "url.txt").is_file():      # 5 Dec: "Go on" after a restart, before the split
        (folder / "url.txt").write_text(url, encoding="utf-8")
    return folder


def folder_url(folder: Path) -> str:
    try:
        return C.load_state(folder)[1].get("url", "") or ""
    except Exception:  # noqa: BLE001
        pass
    try:
        return (Path(folder) / "url.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def set_status(folder: Path, text: str, state: str | None = None) -> None:
    """The row's last words in compilation.json ("status"), so the page shows them again after a restart."""
    try:
        lay, rest = C.load_state(folder)
    except Exception:  # noqa: BLE001
        return
    rest["status"] = text
    if state:
        rest["state"] = state
    C.save_state(folder, lay, rest)


def state_text(res: dict) -> str:
    st = res.get("state")
    if st == "done":
        return f"finished: {res.get('zip') or 'the zip is next to the folder'}"
    if st == "done_waiting":
        return (f"finished without {res.get('text')} (no movie file yet): the zip is made with that part empty -- "
                f"add the movie file and it is made again")
    if st == "need_movie":
        return f"waiting for a movie file: {res.get('text')}"
    if st == "stopped":
        return "stopped"
    if st == "busy":
        return res.get("text") or "another run works on this compilation"
    return "FAILED: " + str(res.get("text", ""))


class RunLock:
    """5 Dec: the compilation's lock (O_EXCL) with a heartbeat thread -- a second run of the same compilation (the
    page and a script, or the app twice) returns "busy" at once instead of making every Topaz piece twice."""

    def __init__(self, folder: Path):
        self.path = Path(folder) / RUN_LOCK
        self.token = f"{os.getpid()}:{time.time_ns()}"
        self._stop = threading.Event()
        self._th: threading.Thread | None = None

    def take(self) -> bool:
        for _ in range(2):
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > RUN_LOCK_STALE_S:
                        self.path.unlink(missing_ok=True)
                        continue
                except OSError:
                    continue
                return False
            except OSError:
                return False
            os.write(fd, json.dumps({"token": self.token, "pid": os.getpid(), "host": os.environ.get(
                "COMPUTERNAME", ""), "started": time.time()}).encode())
            os.close(fd)
            self._th = threading.Thread(target=self._beat, daemon=True, name="compilation-lock")
            self._th.start()
            return True
        return False

    def _beat(self) -> None:
        while not self._stop.wait(30):
            try:
                os.utime(self.path, None)
            except OSError:
                pass

    def release(self) -> None:
        self._stop.set()
        try:
            if json.loads(self.path.read_text(encoding="utf-8")).get("token") == self.token:
                self.path.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass


def send_piece(part: C.Part) -> dict:
    """The part's ONE Topaz piece (enhance_swap.cover_all: only the played parts, 1 s around them, under the
    project's send lock; never a second one while the first is alive)."""
    from . import enhance as E
    from . import enhance_swap as ES
    no = E.topaz_refused(part.project)                   # 21 Dec: "No Topaz" -- read again right before sending
    if no:
        return {"ok": False, "why": no}
    return ES.cover_all(Path(part.project))


def topaz_here(part: C.Part, cancel=None, say=None) -> str:
    """5 Dec: the part's piece enhanced on THIS computer, now, in this thread (the compilation's own Topaz folder: no
    worker of the app looks there). Then taken back and swapped in (enhance.watch). Returns the part's state after."""
    from . import enhance as E
    from . import projects as P
    p = P.load(part.project)
    rec = p.data.get("enhance") if isinstance(p.data.get("enhance"), dict) else {}
    if rec.get("state") == "sent" and rec.get("folder") and rec.get("name"):
        nm = E.names(rec["folder"], rec["name"])
        if nm.piece.is_file() and not nm.enhanced.is_file() and not nm.failed.is_file():
            tz = E.find_topaz()
            if not tz.found:
                E.note_failure(part.project, f"Topaz is not on this computer: {tz.why}")
                p.update(enhance={"state": "failed", "why": f"Topaz is not on this computer: {tz.why}",
                                  "no_topaz": True})
                return part_state(part)
            token = E.take(nm)
            if token is not None:
                job = E.Job(nm.name)

                def tell(j, _say=say):
                    if _say:
                        _say(f"part {part.index} ({part.title}): Topaz {100 * j.share:.0f} %")
                E.enhance_one(nm, token, tz, job, cancel, tell)
    try:
        E.watch(Path(part.project))
    except Exception:  # noqa: BLE001
        pass
    return part_state(part)


def _drop_file(root: ET.Element, c: ET.Element, f: ET.Element) -> int:
    """Take a clip's <file> away. 5 Dec: when it is the one holding the media's whole description (the others only
    name its id), that description goes to the next clip that names it first -- else those clips lose their media.
    Returns the element's place in the clip."""
    idx = list(c).index(f)
    if len(f):
        for other in root.iter("file"):
            if other is not f and other.get("id") == f.get("id") and not len(other):
                for ch in list(f):
                    other.append(copy.deepcopy(ch))
                break
    c.remove(f)
    return idx


def _freeze_stills(folder: Path, root: ET.Element, prefix: str) -> int:
    """5 Dec (Batman S19: "RETIME S19: freeze ... redo the freeze by hand"): every V1 clip under a RETIME freeze
    marker becomes a still of its frame (a PNG of the very frame of the file it plays, at that file's size: its
    Scale / Position stay right) -- nothing left to do by hand. Returns how many."""
    from urllib.parse import quote
    seq = root.find(".//sequence")
    marks = []
    for mk in seq.findall("marker") if seq is not None else []:
        name = mk.findtext("name") or ""
        if name.startswith("RETIME") and "freeze" in (mk.findtext("comment") or "").lower():
            try:
                marks.append((int(mk.findtext("in")), int(mk.findtext("out"))))
            except (TypeError, ValueError):
                pass
    if not marks:
        return 0
    from . import share_zip
    files = {f.get("id"): f for f in root.iter("file") if len(f)}
    made = 0
    out_dir = Path(folder) / "edit" / "extras" / "media" / "freeze"
    tracks = seq.findall("media/video/track")
    for c in (tracks[0].findall("clipitem") if tracks else []):
        try:
            st, en = int(c.findtext("start")), int(c.findtext("end"))
        except (TypeError, ValueError):
            continue
        if not any(a < en and st < b for a, b in marks):
            continue
        f = c.find("file")
        full = files.get(f.get("id")) if f is not None else None
        src = share_zip._path_of_url(full.findtext("pathurl") or "") if full is not None else None  # noqa: SLF001
        if src is None or not Path(src).is_file():
            continue
        r = c.find("rate")
        rate = float(r.findtext("timebase") or SEQ_FPS) if r is not None else SEQ_FPS
        if r is not None and (r.findtext("ntsc") or "").upper() == "TRUE":
            rate = rate * 1000 / 1001
        k = int(c.findtext("in") or 0)
        out_dir.mkdir(parents=True, exist_ok=True)
        png = out_dir / f"{prefix}{c.get('id') or made}.png"
        vs, _a = C.stream_starts(Path(src))
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0.0, vs + (k - 0.25) / rate):.6f}", "-i", str(src),
                        "-frames:v", "1", str(png)], check=True, timeout=300)
        w, h = C.probe(Path(src))["width"], C.probe(Path(src))["height"]
        for e in list(c.findall("filter")):           # the retime goes (a still has no speed)
            if (e.findtext("effect/effectid") or "") == "timeremap":
                c.remove(e)
        at = _drop_file(root, c, f)
        nf = ET.Element("file", id=f"file-freeze-{prefix}{c.get('id') or made}")
        ET.SubElement(nf, "name").text = png.name
        ET.SubElement(nf, "pathurl").text = "file://localhost/" + quote(str(png).replace("\\", "/"), safe="/")
        sc = ET.SubElement(ET.SubElement(ET.SubElement(nf, "media"), "video"), "samplecharacteristics")
        ET.SubElement(sc, "width").text = str(w)
        ET.SubElement(sc, "height").text = str(h)
        c.insert(at, nf)
        c.find("in").text = "0"
        c.find("out").text = str(en - st)
        for tag in ("duration",):
            if c.find(tag) is not None:
                c.find(tag).text = str(en - st)
        if c.find("name") is not None:
            c.find("name").text = png.name
        for lk in list(c.findall("link")):            # a still has no sound of its own to stay linked with
            c.remove(lk)
        made += 1
    return made


def run(folder: Path, url: str = "", say=None, cancel=None) -> dict:
    """Every step that is not done yet. Returns {"state": done | done_waiting | need_movie | failed | stopped | busy,
    "text": ...}. 5 Dec: one run at a time per compilation (RunLock); a part whose movie file is missing waits for it
    while the others are edited, enhanced and joined (its place stays empty in the timeline, the zip is made, and it
    is made again when the file is added); every part's Topaz piece is enhanced HERE, on this computer."""
    say = say or (lambda text: None)
    folder = Path(folder)
    lock = RunLock(folder)
    if not lock.take():
        return {"state": "busy", "text": "another run works on this compilation now (its compilation.lock)"}
    try:
        return _run(folder, url, say, cancel)
    finally:
        lock.release()


def _run(folder: Path, url: str, say, cancel) -> dict:
    from . import download as D
    st = folder / C.STATE
    url = url or folder_url(folder)
    if not st.is_file():
        say("downloading the Short")
        r = D.download(url, folder, "competitor")
        say("splitting it into its parts")
        lay = C.analyze(r.path, progress=lambda t, f: say(t))
        C.identify(lay)
        C.save_state(folder, lay, {"short": str(r.path), "url": url, "title": r.title})
    lay, rest = C.load_state(folder)
    C.identify(lay)
    C.save_state(folder, lay, rest)
    need = C.need_list(lay)
    if len(need) == len(lay.parts):
        return {"state": "need_movie", "text": "; ".join(need)}
    short = Path(rest["short"])
    frame = frame_png(lay, folder / "edit" / "extras" / "media" / "frame.png")
    say("making the parts")
    make_part_projects(folder, lay, short)
    C.save_state(folder, lay, rest)
    have = [p for p in lay.parts if p.project]
    tdir = topaz_dir(folder)
    for part in have:
        if cancel is not None and cancel.is_set():
            return {"state": "stopped", "text": "stopped"}
        if part_state(part) in ("waiting", "failed") and part.state not in ("edited",):
            say(f"part {part.index} of {len(lay.parts)} ({part.title}): the edit")
            edit_part(part, frame, enhance_dir=str(tdir))
            C.save_state(folder, lay, rest)
    bad = [p for p in have if part_state(p) == "failed"]
    if bad:
        return {"state": "failed", "text": "; ".join(f"part {p.index} ({p.title}): {p.note}" for p in bad)}
    t0 = time.time()
    for part in have:                                    # Topaz, one part after another, on this computer
        while part_state(part) == "waiting" and time.time() - t0 < TOPAZ_WAIT_S:
            if cancel is not None and cancel.is_set():
                return {"state": "stopped", "text": "stopped while Topaz works"}
            r = send_piece(part)
            if not r.get("ok"):                          # no piece can be made: the part goes on without Topaz
                from . import projects as P
                P.load(part.project).update(enhance={"state": "failed", "no_topaz": True,
                                                     "why": f"no Topaz piece: {r.get('why')}"})
                break
            say(f"part {part.index} ({part.title}): Topaz" + (f" -- {r.get('why')}" if r.get("why") else ""))
            before = json.dumps((json.loads((Path(part.project) / "project.json").read_text(encoding="utf-8"))
                                 .get("enhance") or {}).get("name"))
            stt = topaz_here(part, cancel, say)
            if stt == "waiting":
                after = json.dumps((json.loads((Path(part.project) / "project.json").read_text(encoding="utf-8"))
                                    .get("enhance") or {}).get("name"))
                if after == before:                      # nothing moved: wait a little (another run's lock ...)
                    for _ in range(30):
                        if cancel is not None and cancel.is_set():
                            return {"state": "stopped", "text": "stopped while Topaz works"}
                        time.sleep(1)
        part.state = "enhanced" if part_state(part) == "enhanced" else part.state
        C.save_state(folder, lay, rest)
    say("joining the parts, the Premiere project, the zip")
    rep = finish(folder)
    ok = (rep.get("premiere") or {}).get("ok") and rep.get("zip")
    need = C.need_list(C.load_state(folder)[0])
    text = json.dumps({k: rep.get(k) for k in ("captions", "caption_style", "zip_mb", "freezes")})
    if not ok:
        return {"state": "failed", "text": text + " -- " + str((rep.get("premiere") or {}).get("why") or "no zip"),
                "report": rep}
    if need:
        missing = [p.title or f"part {p.index}" for p in C.load_state(folder)[0].parts if p.state == "need_movie"]
        return {"state": "done_waiting", "text": ", ".join(missing), "report": rep, "zip": rep.get("zip")}
    return {"state": "done", "text": text, "report": rep, "zip": rep.get("zip")}
