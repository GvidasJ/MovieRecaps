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
import re
import json
import subprocess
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
        name = f"{part.index:02d} {C.norm_title(part.title) or 'part'}"
        clip = cut_part(short, part, lay.fps, Path(folder) / "parts_src" / f"{name}.mp4")
        p = flow.new_project("", None, Path(part.movie), None, None, root=root, name=name, competitor_file=clip)
        p.update(compilation_part={"compilation": str(Path(folder)), "index": part.index, "title": part.title,
                                   "box": list(lay.box)})
        flow.download_step(p, lambda *a: None)
        flow.convert_step(p, lambda *a: None)
        part.project = str(p.folder)
        part.state = "made"
    return lay.parts


def edit_part(part: C.Part, frame: Path, topaz_on: str = "pc", enhance_dir: str = "") -> dict:
    """The part's edit, as the queue's row does it (no piece before the edit; the piece is cut after it)."""
    from . import enhance as E
    from . import flow
    from . import projects as P
    from .run import JobRun
    p = P.load(part.project)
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
    for part in lay.parts:
        xml = _part_xml(part)
        root = ET.parse(xml).getroot()
        seq = root.find(".//sequence")
        by = int(round(part.first / lay.fps * SEQ_FPS))
        end = int(round((part.last + 1) / lay.fps * SEQ_FPS))
        prefix = f"p{part.index}-"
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
    return out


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
    srt = _part_xml(part).parent / "2_captions.srt"
    off = part.first / fps
    out = []
    for c in ppro_captions.read_srt(srt) if srt.is_file() else []:
        out.append(ppro_captions.Cap(c.start + off, c.end + off, c.text))
    return out


def finish(folder: Path, zip_it: bool = True, build: bool = True) -> dict:
    from . import compilation_text as T
    from . import ppro_build, share_zip
    folder = Path(folder)
    lay, rest = C.load_state(folder)
    short = Path(rest["short"])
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
    xml = join(folder, lay, tracks, title=lay.headline or folder.name)
    rep["xml"] = str(xml)
    C.save_state(folder, lay, rest)
    _project_json(folder, lay)
    if build:
        rep["premiere"] = ppro_build.ensure_project(folder, folder / "edit", force=True)
    if zip_it:
        z = share_zip.make(folder, folder / "edit")
        rep["zip"] = str(z) if z else None
        rep["zip_mb"] = round(z.stat().st_size / 1e6) if z else None
    return rep


# ---------------------------------------------------------------------------------------------------------------------
# one compilation, start to end (the Compilation page's queue runs this, one after another)
# ---------------------------------------------------------------------------------------------------------------------

TOPAZ_WAIT_S = 6 * 3600          # the parts' Topaz pieces are made by the app's Topaz worker (PC or laptop)


def new_folder(url: str, root: Path | None = None) -> Path:
    from . import paths
    root = Path(root) if root else paths.projects_root()
    vid = re.sub(r"[^A-Za-z0-9_-]", "", url.rstrip("/").split("/")[-1].split("?")[0])[:20] or "short"
    folder = root / f"{time.strftime('%Y-%m-%d')}_Compilation {vid}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def run(folder: Path, url: str = "", say=None, cancel=None) -> dict:
    """Every step that is not done yet. Returns {"state": done|need_movie|failed|stopped, "text": ...}."""
    from . import download as D
    say = say or (lambda text: None)
    folder = Path(folder)
    st = folder / C.STATE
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
    if need:
        return {"state": "need_movie", "text": "; ".join(need)}
    short = Path(rest["short"])
    frame = frame_png(lay, folder / "edit" / "extras" / "media" / "frame.png")
    say("making the parts")
    make_part_projects(folder, lay, short)
    C.save_state(folder, lay, rest)
    for part in lay.parts:
        if cancel is not None and cancel.is_set():
            return {"state": "stopped", "text": "stopped"}
        if part_state(part) in ("waiting", "failed") and part.state != "edited":
            say(f"part {part.index} of {len(lay.parts)} ({part.title}): the edit")
            edit_part(part, frame)
            C.save_state(folder, lay, rest)
    bad = [p for p in lay.parts if part_state(p) == "failed"]
    if bad:
        return {"state": "failed", "text": "; ".join(f"part {p.index} ({p.title}): {p.note}" for p in bad)}
    t0 = time.time()
    from . import enhance as E
    while time.time() - t0 < TOPAZ_WAIT_S:
        states = [part_state(p) for p in lay.parts]
        if all(s in ("enhanced", "no_topaz") for s in states):
            break
        say(f"Topaz: {states.count('enhanced')} of {len(states)} parts back")
        for p in lay.parts:
            try:
                E.watch(Path(p.project))
            except Exception:  # noqa: BLE001
                pass
        for _ in range(30):
            if cancel is not None and cancel.is_set():
                return {"state": "stopped", "text": "stopped while Topaz works"}
            time.sleep(1)
    say("joining the parts, the Premiere project, the zip")
    rep = finish(folder)
    ok = (rep.get("premiere") or {}).get("ok") and rep.get("zip")
    return {"state": "done" if ok else "failed", "text": json.dumps({k: rep.get(k) for k in
                                                                     ("captions", "caption_style", "zip_mb")})
            + ("" if ok else " -- " + str((rep.get("premiere") or {}).get("why") or "no zip")), "report": rep}
