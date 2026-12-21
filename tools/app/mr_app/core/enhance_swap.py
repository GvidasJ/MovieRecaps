"""7 Nov (run 21's task 1, done now -- your call: "accurate as fast as possible"): MATCH ON THE NORMAL RAW, PLAY THE
ENHANCED PICTURE.

Run 20 matched the edit ON Topaz's 60 fps piece. Apollo makes new in-between frames, so many competitor frames have no
exact frame there: the last 33 enhanced edits had a median of 19 cuts per 10 s (1-3 frame clips), and 8 of 33 passed.
Now the edit is matched on the normal RAW, exactly as without enhance (flow.edit_job), and does not wait for Topaz;
when the enhanced piece is back (core.enhance.watch / take_back) and the edit is finished, ``swap_in`` makes the
finished 1_edit.xml play it:

* every V1 clip whose RAW frames lie inside the enhanced piece plays enhance\\raw_enhanced.mp4 at the same moment --
  enhanced time = RAW time - the piece's start (its _TOENHANCE.json: start_frame, fps) -- on the clip's own scale (its
  rate and speed: a shift that is not whole keeps that clip on the normal RAW); a RAW clip of an edit that plays only
  the scene (extras\\keep_piece.json) is first put back on the movie's frames;
* its framing stays: its position and scale halved (the enhanced picture has 2x the pixels -- Premiere reads both
  in the clip's own pixels);
* a clip partly outside the piece keeps the normal RAW; A1 (the sound) is not touched -- in sync, as matched;
* checked before anything changes: three swapped clips show the normal RAW's picture at the mapped moment (gray,
  small, closer than half a second before or after) -- else nothing changes and the edit stays on the normal RAW;
* the edit as it was matched stays in extras\\1_edit_normal.xml (swapping again starts from it).

18 Nov: Settings' "Match on the normal RAW" switch is gone (off was run 20: the edit waited for the piece and was
matched on it) -- this is the only way now. Everything here reads files and decodes frames: call it from a worker
thread."""
from __future__ import annotations

import copy
import json
import math
import os
import shutil
import time
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

NORMAL_XML = "1_edit_normal.xml"
CHECK_MIN = 0.55                    # the mapped frame's correlation with the normal RAW's (gray, 160 px) at least
CHECK_MARGIN = 0.02                 # ... and not worse than half a second before / after by more than this
ONE_RUN_TEXT = "Topaz had its one run for this video -- press Topaz again for another"      # 21 Dec (your call)
LEFT_TEXT = "stay on the normal RAW"   # (swap_in's text: clips the piece does not have; the row's Topaz again looks)


def _rate(el) -> Fraction | None:
    if el is None or el.find("timebase") is None:
        return None
    tb = int(el.findtext("timebase") or 0)
    return Fraction(tb * 1000, 1001) if str(el.findtext("ntsc") or "").upper() == "TRUE" else Fraction(tb)


def _speed(ci) -> Fraction:
    try:
        from match_cuts.excerpt import _clip_speed
        return Fraction(str(round(float(_clip_speed(ci)), 6))).limit_denominator(100000)
    except Exception:  # noqa: BLE001
        return Fraction(1)


def _groups(run: Path) -> list[dict]:
    try:
        d = json.loads((run / "extras" / "keep_piece.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _piece_group(run)
    if not d.get("kept"):
        return _piece_group(run)
    return [g for g in (d.get("groups") or []) if isinstance(g, dict)] if d.get("kept") else []


def _groups_for(run: Path, info: dict | None) -> list[dict]:
    """``_groups`` for the piece Topaz has (``info``, its TOENHANCE.json). A piece made by ``cover_all`` before 17 Nov
    from an edit that plays only the movie's piece counts that piece's frames (no "units" in it): no group then."""
    g = _groups(run)
    if g and info and info.get("units") != "movie" and str(info.get("project") or "").endswith(("_all", "_all2")) \
            and g == _piece_group(run):
        return []
    return g


def _piece_group(run: Path) -> list[dict]:
    """17 Nov (The Biggest Meltdown, The Worst Prank: Topaz ran twice): the run analysed a piece of the movie and its
    edit could not be moved onto the movie (extras/excerpt.json: moved false) -- 1_edit.xml then counts the PIECE's
    frames, which are the movie's frames minus the piece's start (k0). Said as one group, so the piece Topaz enhanced
    before the edit (cut from the movie, in the movie's frames) is still found and used."""
    try:
        d = json.loads((run / "extras" / "excerpt.json").read_text(encoding="utf-8"))
        mv = d.get("moved")
        if not isinstance(mv, dict) or mv.get("moved") is not False:
            return []
        k0, n = int(d["k0"]), int(d["frames"])
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [{"k0": k0, "k1": k0 + n, "offset": 0}] if n > 0 else []


def to_movie(frame: Fraction | int, groups: list[dict]) -> Fraction | None:
    """A frame of the RAW 1_edit.xml plays -> the movie's frame (the scene's piece: keep_piece's groups)."""
    if not groups:
        return Fraction(frame)
    for g in groups:
        off, n = int(g["offset"]), int(g["k1"]) - int(g["k0"])
        if off <= frame <= off + n:
            return Fraction(frame) + int(g["k0"]) - off
    return None


def _v1(root) -> list:
    seq = root.find(".//sequence")
    out = []
    for tr in (seq.findall("media/video/track") if seq is not None else []):
        for c in tr.findall("clipitem"):
            f = c.find("file")
            if f is not None and f.get("id") == "file-raw":
                out.append(c)
    return out


def _gray(path: Path, fps: Fraction, frames: list[int]) -> dict:
    import cv2
    from match_cuts.media import VideoReader
    want = sorted({f for f in frames if f >= 0})
    with VideoReader(str(path), fps=fps) as r:
        try:
            got = r.get_many(want, fmt="gray")
        except IndexError:
            # 19 Nov (The Worst Prank In The Office: a 27 s RAW whose last clip ends on the RAW's last frame -- the
            # check's look "half a second later" and the clip-end fit's "the frame after" asked for frames past the
            # end of the file, and the whole swap stopped with "IndexError: frames [1620] not found"): a frame the
            # file does not have is simply not there (every caller treats a missing picture as "cannot say")
            got = {}
            for f in want:
                try:
                    got.update(r.get_many([f], fmt="gray"))
                except IndexError:
                    pass
    out = {}
    for k, a in got.items():
        if a is None:
            continue
        h, w = a.shape[:2]
        out[k] = cv2.resize(a, (160, max(8, int(round(h * 160 / max(1, w))))), interpolation=cv2.INTER_AREA)
    return out


def _zncc(a, b) -> float:
    import numpy as np
    if a is None or b is None or a.shape != b.shape:
        return -1.0
    x, y = a.astype(np.float64).ravel(), b.astype(np.float64).ravel()
    x, y = x - x.mean(), y - y.mean()
    d = math.sqrt(float((x * x).sum()) * float((y * y).sum()))
    return float((x * y).sum()) / d if d > 0 else -1.0


def check(normal_media: Path, raw_fps: Fraction, enhanced: Path, pairs: list[tuple[int, Fraction]]) -> dict:
    """``pairs``: (the normal media's frame, the enhanced piece's time in s) in the middle of up to three swapped
    clips -- the mapped enhanced frame looks like the normal one, and is not beaten by half a second before or after.
    {ok, rows, why}."""
    from .enhance import OUT_FPS
    want = {int(round(float(t) * OUT_FPS)) for _f, t in pairs}
    alt = {e + d for e in want for d in (-OUT_FPS // 2, OUT_FPS // 2)}
    norm = _gray(normal_media, raw_fps, [f for f, _t in pairs])
    enh = _gray(enhanced, Fraction(OUT_FPS), sorted(want | alt))
    rows, bad = [], []
    for f, t in pairs:
        e = int(round(float(t) * OUT_FPS))
        a = norm.get(f)
        s = _zncc(a, enh.get(e))
        others = [_zncc(a, enh.get(x)) for x in (e - OUT_FPS // 2, e + OUT_FPS // 2) if enh.get(x) is not None]
        rows.append({"normal_frame": f, "enhanced_frame": e, "zncc": round(s, 4),
                     "half_second_off": [round(x, 4) for x in others]})
        if s < CHECK_MIN or any(x > s + CHECK_MARGIN for x in others):
            bad.append(f"the enhanced frame {e} does not show the RAW's frame {f} (ZNCC {s:.2f})")
    return {"ok": not bad and bool(rows), "rows": rows, "why": "; ".join(bad) or ("" if rows else "nothing read")}


END_SHORT = 2                          # 19 Nov: an enhanced file this many 60 fps frames short at its very end is
#                                        fitted (swap_in: the clip plays that much earlier), not left on the normal RAW
CUT_Z = 0.5                         # two RAW frames in a row that look this little alike: a shot change between them
END_MARGIN = 0.05                   # a clip's end frame must look this much more like its own RAW frame than the
#                                     next shot's (its first frame: than the shot before's)
END_MIXED = 0.15                    # ... and may look at most this much more like the other shot than its own RAW
#                                     frame does (a picture mixed of both shots)
END_SHIFTS = (0, -1, -2, 1, 2)      # the clip's source moved by this many 60 fps frames, the smallest that fits


def _int(el, tag: str) -> int | None:
    try:
        return int(el.findtext(tag))
    except (TypeError, ValueError):
        return None


def _fit_ends(plan: list, normal_media: Path, raw_fps: Fraction, enhanced: Path, lims: list) -> tuple[dict, list]:
    """19 Nov (the first whole video through the REAL Topaz, The Best Business Idea In Key and Peele (2): 5 of its
    55 clips ended with ONE frame of the next shot -- a flash frame nobody had put there). Premiere shows the normal
    RAW's frame that is on at a moment (the one before, until the next begins); Topaz's 60 fps picture shows the
    NEAREST RAW frame (Apollo makes the in-between pictures; across a shot change it jumps half a RAW frame early).
    A clip that ends on the RAW's shot change -- most do, the tool cuts there -- so showed the next shot in its last
    1/60 s whenever that frame lay in the second half of the RAW frame. The fake Topaz of the tests holds each frame
    like Premiere, so no test saw it.

    For every take the edit plays in one go (clips that follow each other in the source: they move together), when
    the normal RAW has a shot change right before its first frame or right after its last: the enhanced frame at
    that end must look like the take's own RAW frame, not like the other shot's. If not, the take's source is moved
    by a 60 fps frame or two (``END_SHIFTS``; under a RAW frame -- nothing else changes, the cuts stay where they
    are). ``plan``: swap_in's (..., a, b last); ``lims``: per clip the enhanced frames it may use (its part).
    Returns ({plan index: frames moved}, [what could not be fitted])."""
    from .enhance import OUT_FPS
    groups: list[list[int]] = []
    cur: list[int] = []
    for i, pl in enumerate(plan):
        c, na, rate, k = pl[0], pl[1], pl[5], pl[6]
        if rate != OUT_FPS or k != raw_fps / OUT_FPS:      # (only a 60 fps sequence's clips at 100 %)
            if cur:
                groups.append(cur)
            cur = []
            continue
        if cur:
            q = plan[cur[-1]]
            if q[2] == na and _int(q[0], "end") is not None and _int(q[0], "end") == _int(c, "start") \
                    and lims[cur[-1]] == lims[i]:
                cur.append(i)
                continue
            groups.append(cur)
        cur = [i]
    if cur:
        groups.append(cur)
    info = []
    for g in groups:
        first, last = plan[g[0]], plan[g[-1]]
        f0 = int(math.floor(first[8] * first[6]))          # the normal media's first frame the take shows
        f1 = int(math.floor((last[9] - 1) * last[6]))      # ... and its last
        info.append((g, f0, f1, int(first[1]), int(last[2])))
    norm = _gray(normal_media, raw_fps, sorted({x for _g, f0, f1, _a, _b in info for x in (f0 - 1, f0, f1, f1 + 1)}))

    def cut(a: int, b: int) -> bool:
        return norm.get(a) is not None and norm.get(b) is not None and _zncc(norm[a], norm[b]) < CUT_Z
    todo = [(g, f0, f1, na, nb, cut(f0 - 1, f0), cut(f1, f1 + 1)) for g, f0, f1, na, nb in info]
    todo = [t for t in todo if t[5] or t[6]]
    if not todo:
        return {}, []
    want: set = set()
    for _g, _f0, _f1, na, nb, before, after in todo:
        want |= {na + m for m in END_SHIFTS} if before else set()
        want |= {nb - 1 + m for m in END_SHIFTS} if after else set()
    enh = _gray(enhanced, Fraction(OUT_FPS), sorted(x for x in want if x >= 0))

    def more_like(e: int, own: int, other: int) -> bool:
        import cv2
        pic, a, b = enh.get(e), norm.get(own), norm.get(other)
        if pic is None or a is None or b is None:
            return False
        if pic.shape != a.shape:                           # (a stretched RAW: the enhanced picture has square pixels)
            pic = cv2.resize(pic, (a.shape[1], a.shape[0]), interpolation=cv2.INTER_AREA)
        # like its own frame, and no more like the other shot than its own frame is (Topaz sometimes mixes the two
        # shots in the frame at a change: The Best Business Idea (2), clip 14 -- 0.75 its own, 0.50 the next shot)
        return _zncc(pic, a) > _zncc(pic, b) + END_MARGIN and _zncc(pic, b) < _zncc(a, b) + END_MIXED
    shifts: dict[int, int] = {}
    left: list[str] = []
    for g, f0, f1, na, nb, before, after in todo:
        lo, hi = lims[g[0]]

        def fits(m: int) -> bool:
            if na + m < lo or nb + m > hi:
                return False
            return (not before or more_like(na + m, f0, f0 - 1)) and (not after or more_like(nb - 1 + m, f1, f1 + 1))
        m = next((m for m in END_SHIFTS if fits(m)), None)
        if m is None:
            which = "first" if before and not more_like(na, f0, f0 - 1) else "last"
            left.append(f"the clip at {_int(plan[g[0]][0], 'start')}-{_int(plan[g[-1]][0], 'end')}: its {which} "
                        f"frame shows the shot next to it")
        elif m:
            for i in g:
                shifts[i] = m
    return shifts, left


def _same(a: Path, b: Path) -> bool:
    """The same video: one file (a hard link) or the same size."""
    try:
        return os.path.samefile(a, b) or a.stat().st_size == b.stat().st_size
    except OSError:
        return False


def _media(root, fid: str) -> Path | None:
    from .share_zip import _path_of_url, reach
    for f in root.iter("file"):
        if f.get("id") == fid and f.findtext("pathurl"):
            p = _path_of_url((f.findtext("pathurl") or "").strip())
            return reach(p) if p is not None else None
    return None


def edit_made(folder, ed) -> bool:
    """18 Nov ("it must not stop"): the edit Topaz may work on -- a finished one (PASS / OK with a note), and also one
    marked FAIL whose 1_edit.xml is there: you open those in Premiere too, and until now such a video never got its
    Topaz picture (everything here wanted a "done" edit), so the normal RAW stayed in its timeline."""
    from . import projects as PJ
    from .share_zip import run_dir_of
    if not isinstance(ed, dict):
        return False
    if ed.get("state") == PJ.DONE:
        return True
    try:
        return ed.get("state") == PJ.FAILED and bool(ed.get("run_dir")) and             (run_dir_of(Path(folder), ed) / "1_edit.xml").is_file()
    except (OSError, TypeError, ValueError):
        return False


COVER_MARGIN_S = 10.0                  # the piece cut after the edit: this much before its first clip and after its last
#                                        (room to make a clip longer in Premiere with the enhanced picture)


INNER_MARGIN_S = 1.0                   # (20 Nov: was 2 s; your call: only what the edit plays, 10 s at the ends)
#                                        18 Nov: at a gap INSIDE the edit (the clips jump over a part of the RAW) this
#                                        much is enhanced on each side of the gap (the outer ends keep COVER_MARGIN_S)
MIN_GAP_S = 2.0                        # (20 Nov: was 6 s -- The Worst Employee In Key and Peele: 60 s of clips gave 2:39
#                                        of parts; one more start of Topaz costs seconds, 2 s less of 4K saves minutes)
#                                        a part of the RAW nothing plays is only left out when it is longer than this
#                                        (after the margins): each part enhanced on its own costs Topaz a start
MAX_RANGES = 20                        # (20 Nov: was 12)
RANGES_MIN_SAVED = 0.20                # ... and only when at least this share of the piece, and RANGES_MIN_SAVED_S
RANGES_MIN_SAVED_S = 20.0              #   seconds of it, need no Topaz at all
RANGES_ENV = "MOVIERECAPS_TOPAZ_RANGES"   # "0": the whole piece is enhanced, as before 18 Nov


NOT_LINED_UP = "the enhanced piece does not line up with the edit"     # swap_in's own look at the frames said no


COMP_MARGIN_S = 1.0                    # 5 Dec: a Compilation's part -- its piece is only what it plays, 1 s around
COMP_MIN_SAVED_S = 2.0                 #   each part (a gap of 2 s nobody plays is left out: the piece stays small)
SEND_LOCK = "enhance_send.lock"        # 5 Dec: one piece made at a time per project, whoever asks (a script, the app)
SEND_LOCK_STALE_S = 30 * 60


def play_ranges(every: list[tuple[int, int]], fps: Fraction, start: int, frames: int,
                outer_s: float | None = None, min_saved_s: float | None = None,
                min_saved: float | None = None, max_ranges: int | None = None) -> list[list[int]]:
    """18 Nov (The Best Business Idea In Key and Peele (2): 57 s of clips spread over 3:04 of the RAW -- Topaz enhanced
    a 3:24 piece, about an hour, of which the edit plays under a third): the parts of the piece the edit plays, as
    [first frame, frame after the last] in the PIECE's own frames -- COVER_MARGIN_S before the first clip and after
    the last (as before), INNER_MARGIN_S around each clip at a gap inside the edit, parts closer than MIN_GAP_S
    joined. What the cut added before and after that to reach the RAW's keyframes (enhance._span_plan) is left out
    too. Leaving a gap out must be worth another start of Topaz (RANGES_MIN_SAVED of the piece and
    RANGES_MIN_SAVED_S): else the one part from 10 s before the first clip to 10 s after the last. [] when that is
    the whole piece (or nothing can be said): the whole piece is enhanced, as before. ``every``: the clips' frames
    in the movie; ``start`` / ``frames``: the piece in the movie's frames."""
    if os.environ.get(RANGES_ENV, "").strip() == "0" or frames <= 0 or not every:
        return []
    f = float(fps)
    outer_s = COVER_MARGIN_S if outer_s is None else outer_s
    min_saved_s = RANGES_MIN_SAVED_S if min_saved_s is None else min_saved_s
    min_saved = RANGES_MIN_SAVED if min_saved is None else min_saved
    pad, gap, outer = int(round(INNER_MARGIN_S * f)), int(round(MIN_GAP_S * f)), int(round(outer_s * f))
    spans = sorted((max(0, int(a) - start), min(frames, int(b) - start)) for a, b in every)
    spans = [(a, b) for a, b in spans if b > a]
    if not spans:
        return []
    lo, hi = max(0, spans[0][0] - outer), min(frames, max(b for _a, b in spans) + outer)
    out: list[list[int]] = []
    for a, b in spans:
        a, b = max(lo, a - pad), min(hi, b + pad)
        if out and a - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    while len(out) > (max_ranges or MAX_RANGES):                           # too many parts: the two nearest are joined
        i = min(range(len(out) - 1), key=lambda j: out[j + 1][0] - out[j][1])
        out[i][1] = out[i + 1][1]
        del out[i + 1]
    out[0][0], out[-1][1] = lo, hi                         # the outer ends: 10 s more each side, as before
    gaps = sum(out[i + 1][0] - out[i][1] for i in range(len(out) - 1))
    if len(out) > 1 and (gaps < min_saved * frames or gaps < min_saved_s * f):
        out = [[lo, hi]]                                   # the gaps are not worth another start of Topaz
    if out == [[0, frames]]:
        return []
    return out


def segments(info: dict | None) -> list[tuple[int, int, int]]:
    """The parts of a piece enhanced on their own (``info``: the piece's json with "ranges"), as (first frame, frame
    after the last, the part's first frame in the enhanced file) -- the first two in the piece's own frames, the
    third in the enhanced file's 60 fps frames. [] for a piece enhanced whole."""
    from .enhance import range_out_frames, valid_ranges
    rs = valid_ranges(info or {})
    out, at = [], 0
    for a, b in rs:
        out.append((a, b, at))
        at += range_out_frames(b - a, (info or {}).get("fps"))
    return out


def outside(project) -> dict:
    """7 Nov (your call: "everything must be in enhanced"): the V1 clips of the finished edit (as matched: on the
    normal RAW) whose frames are not in the piece sent to Topaz. {"need": [(movie frame a, b) ...], "run", "media",
    "groups", "fps", "start", "frames"} -- {} when there is nothing to look at."""
    from . import projects as PJ
    from .share_zip import run_dir_of
    p = PJ.load(project)
    rec = p.data.get("enhance") if isinstance(p.data.get("enhance"), dict) else {}
    info = rec.get("piece") if isinstance(rec.get("piece"), dict) else {}
    if rec.get("state") not in ("sent", "used", "failed", "skipped", "late"):
        return {}
    info0 = info
    if rec.get("state") in ("failed", "skipped", "late") or "start_frame" not in info or not info.get("fps"):
        info = {}                                        # no piece with Topaz: every clip needs one
    ed = (p.data.get("steps") or {}).get("edit") or {}
    if not edit_made(p.folder, ed):                      # (18 Nov: a FAIL with its 1_edit.xml too)
        return {}
    run = run_dir_of(Path(p.folder), ed)
    normal = run / "extras" / NORMAL_XML
    src = normal if normal.is_file() else run / "1_edit.xml"
    try:
        root = ET.parse(str(src)).getroot()
    except (OSError, ET.ParseError):
        return {}
    raw_def = next((f for f in root.iter("file") if f.get("id") == "file-raw" and f.find("rate") is not None), None)
    raw_fps = Fraction(str(info["fps"])) if info else (_rate(raw_def.find("rate")) if raw_def is not None else None)
    if raw_fps is None:
        return {}
    start, n = (int(info["start_frame"]), int(info.get("frames") or 0)) if info else (None, 0)
    groups = _groups_for(run, info0) if info else _groups(run)
    parts = []                                           # 18 Nov: only parts of the piece were enhanced (play_ranges)
    if info and (rec.get("state") != "used" or _was_ranged(p.folder)):
        parts = [(start + a, start + b) for a, b, _at in segments(info)]
    need, every, rates = [], [], set()
    for c in _v1(root):
        rate = _rate(c.find("rate")) or raw_fps
        rates.add(rate)
        k = _speed(c) * raw_fps / rate
        try:
            a, b = int(c.findtext("in")), int(c.findtext("out"))
        except (TypeError, ValueError):
            continue
        ma, mb = to_movie(a * k, groups), to_movie(b * k, groups)
        if ma is None or mb is None:
            continue
        every.append((int(math.floor(ma)), int(math.ceil(mb))))
        if (start is None or ma < start or mb > start + n
                or (parts and not any(pa <= ma and mb <= pb for pa, pb in parts))):
            need.append((int(math.floor(ma)), int(math.ceil(mb))))
    return {"need": need, "every": every, "run": run, "media": _media(root, "file-raw"), "groups": groups, "fps": raw_fps,
            "start": start, "frames": n, "rec": rec, "rates": rates}


def _was_ranged(folder) -> bool:
    """The enhanced piece in the project holds only the played parts (its enhance.json, written by take_back)."""
    from .enhance import PROJECT_SUB, read_info
    d = read_info(Path(folder) / PROJECT_SUB / "enhance.json") or {}
    return bool((d.get("enhanced") or {}).get("ranged")) if isinstance(d.get("enhanced"), dict) else False


def had_its_run(rec: dict | None) -> bool:
    """21 Dec: a piece of this video went to Topaz already (whatever became of it)."""
    rec = rec or {}
    return bool(rec.get("tries") or rec.get("topaz_ran") or rec.get("sent")
                or rec.get("state") in ("sent", "late", "used", "failed"))


def not_sent(project, why: str) -> None:
    """21 Dec: the finished edit's piece could not be sent (the Enhance folder offline, no RAW ...): its record says
    why, for the row. Nothing sends it later by itself."""
    try:
        from . import projects as PJ
        p = PJ.load(project)
        rec = p.data.get("enhance") if isinstance(p.data.get("enhance"), dict) else {}
        if rec.get("state") == "skipped" and not rec.get("no_topaz") and not p.data.get("compilation_part") and \
                edit_made(p.folder, (p.data.get("steps") or {}).get("edit")):
            p.update(enhance={"why": str(why), "after_edit": None, "asked_again": None, "send_failed": True})
    except Exception:  # noqa: BLE001
        pass


def cover_all(project, say=None) -> dict:
    """The video's ONE piece goes to Topaz: from the first frame to the last one the finished edit plays, cut from the
    file the edit plays. {ok, why, clips} -- never raises. The only function that sends a piece, so the rule is here
    (21 Dec, your call: The Smoothest Undercover Agent went 4 times): a video that had its run is not sent again,
    whoever asks -- only after "Topaz again" (enhance.topaz_again: "asked_again")."""
    from . import enhance as E
    from . import projects as PJ
    lock = _send_lock(project)
    if lock is None:
        return {"ok": True, "why": "another run is making this video's Topaz piece now", "clips": 0}
    stop, say = _size_watch(project, say) if say else (None, say)    # 21 Dec: the row says how far the cut is
    try:
        r = _cover_all(project, say)
        if not r.get("ok"):
            not_sent(project, str(r.get("why") or ""))
        return r
    finally:
        if stop is not None:
            stop.set()
        lock.unlink(missing_ok=True)


SIZE_LOOK_S = 2.0


def _size_watch(project, say):
    """21 Dec: while the piece is cut, every SIZE_LOOK_S the size of what is written so far (the piece and its parts
    in the Enhance folder, the project's own piece.mov) goes to ``say`` as "<what it is doing> -- 120 MB". In its own
    thread (the Enhance folder may be over the network). Returns (the event that stops it, the ``say`` to give the
    cut: its own lines go on to ``say`` and say what the size line is about)."""
    import threading
    from . import enhance as E
    stop = threading.Event()
    last = {"text": "cutting"}
    prefix = E.safe_name(Path(project).name) + "_all"

    def inner(share, text):
        last["text"] = str(text)
    orig = say

    def look():
        while not stop.wait(SIZE_LOOK_S):
            try:
                from . import projects as PJ
                rec = PJ.read_json(Path(project) / PJ.FILE).get("enhance") or {}
                folder = Path(rec.get("folder") or E.share_dir())
                files = list(folder.glob(prefix + "*_TOENHANCE*")) + [Path(project) / E.PROJECT_SUB / "piece.mov"]
                mb = sum(f.stat().st_size for f in files if f.is_file()) / 1e6
            except Exception:  # noqa: BLE001
                continue
            if mb > 0 and not stop.is_set():
                try:
                    orig(0.0, f"{last['text']} -- {mb:.0f} MB")
                except Exception:  # noqa: BLE001
                    pass
    threading.Thread(target=look, name="piece-size", daemon=True).start()
    return stop, (lambda share, text: (inner(share, text), orig(share, text)))


def _send_lock(project) -> Path | None:
    """5 Dec: the project's send lock (O_EXCL; one older than SEND_LOCK_STALE_S is taken over), None when another
    run holds it."""
    f = Path(project) / SEND_LOCK
    for _ in range(2):
        try:
            fd = os.open(str(f), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()} {time.time():.0f}".encode())
            os.close(fd)
            return f
        except FileExistsError:
            try:
                if time.time() - f.stat().st_mtime > SEND_LOCK_STALE_S:
                    f.unlink(missing_ok=True)
                    continue
            except OSError:
                continue
            return None
        except OSError:
            return None
    return None


def _piece_alive(rec: dict) -> bool:
    """The project's piece is in its Enhance folder, waiting / being enhanced / enhanced (not failed, not gone)."""
    from . import enhance as E
    try:
        if rec.get("state") != "sent" or not rec.get("folder") or not rec.get("name"):
            return False
        nm = E.names(rec["folder"], rec["name"])
        return not nm.failed.exists() and (nm.enhanced.exists() or nm.piece.exists())
    except Exception:  # noqa: BLE001
        return False


def _cover_all(project, say=None) -> dict:
    from . import enhance as E
    from . import projects as PJ
    try:
        if E.topaz_refused(project):                     # 21 Dec: "No Topaz" (project.json read again)
            return {"ok": True, "why": E.NO_TOPAZ_TEXT, "clips": 0}
        comp = bool(PJ.load(project).data.get("compilation_part"))
        if comp and _piece_alive(PJ.load(project).data.get("enhance") or {}):
            return {"ok": True, "why": "its one piece is with Topaz", "clips": 0}
        had = PJ.load(project).data.get("enhance")
        if isinstance(had, dict) and had_its_run(had) and not had.get("asked_again"):
            return {"ok": not comp, "why": ONE_RUN_TEXT, "clips": 0}      # (a compilation's part goes on without)
        o = outside(project)
        if not o or not o["need"]:
            return {"ok": True, "why": "every clip is in the enhanced piece" if o else "nothing to look at", "clips": 0}
        media = o["media"]
        if media is None or not Path(media).is_file():
            return {"ok": False, "why": "the RAW the edit plays is not here to cut a new piece from"}
        rec = o["rec"]
        if rec.get("state") == "skipped":               # never sent: only when this computer sends to Topaz
            from . import enhance as E0
            from . import settings as S0
            if not rec.get("after_edit") and not rec.get("asked_again") and not E0.sends(S0.load()):   # (17 Nov:
                #                                                           after_edit -- its row sends)
                return {"ok": False, "why": "sending to Topaz is off in Settings"}
        fps, groups = o["fps"], o["groups"]
        lo = min(a for a, _b in o["every"])              # 8 Nov: from the edit's first clip to its last -- not the
        hi = max(b for _a, b in o["every"])              #   old piece too (a wrong guess made it 2:25 for 18 s)
        off = 0                                          # movie frames -> the frames of the file the edit plays
        if groups:
            if len(groups) > 1:
                g = [g for g in groups if int(g["k0"]) <= lo and hi <= int(g["k1"])]
                if not g:
                    return {"ok": False, "why": "the clips are in several pieces of the RAW"}
                g = g[0]
            else:
                g = groups[0]
            off = int(g["k0"]) - int(g["offset"])
            lo, hi = max(lo, int(g["k0"])), min(hi, int(g["k1"]))
        margin = COMP_MARGIN_S if comp else COVER_MARGIN_S                  # (5 Dec: a compilation part: 1 s)
        a_s = max(0.0, float(Fraction(lo - off) / fps) - margin)           # 17 Nov (your call): 10 s before the
        b_s = float(Fraction(hi - off) / fps) + margin                     #   first clip and after the last (was 1 s)
        joined = None
        if b_s - a_s + 2.0 > E.MAX_SEND_S:               # 21 Dec: never a piece over 3 min (Patrick Jane: the whole
            joined = _joined_plan(o, fps, off, a_s, b_s)  #   episode, over 5 GB) -- only the played parts, joined
            if isinstance(joined, str):                  #   (the 3 min count their footage); else not sent
                PJ.load(project).update(enhance={"state": "skipped", "why": joined, "after_edit": None,
                                                 "too_long": round(b_s - a_s, 1)})
                zip_when_done(project)
                return {"ok": False, "why": joined}
        p = PJ.load(project)
        old = str(rec.get("name") or E.safe_name(Path(p.folder).name))
        name = E.safe_name(Path(p.folder).name) + "_all"
        if old == name:
            name = E.safe_name(Path(p.folder).name) + "_all2"
        folder = rec.get("folder") or str(E.share_dir())
        if not Path(folder).is_dir():                    # 13 Nov: the address it had then is not reachable now
            folder = str(E.share_dir())
        # 19 Nov (your call): a piece that goes again after a failure is made ANOTHER way each time (E.WAYS: the
        # RAW's own frames + only the played parts, then an encoded piece whole, then the RAW's frames whole, then
        # every frame a keyframe) -- the same piece again could fail three times for the same reason. A piece that
        # goes again because clips were left outside it (nothing failed) is made as before: a copy, whole.
        tries = [dict(t) for t in (rec.get("tries") or []) if isinstance(t, dict)]
        if rec.get("state") == "failed" and tries and not tries[-1].get("why"):
            tries[-1]["why"] = str(rec.get("why") or "it failed")       # (a failure nobody wrote down: it counts)
        first = rec.get("state") == "skipped" and not tries
        kind, want_parts = E.next_way(tries) if rec.get("state") in ("skipped", "failed") else (E.COPY, False)
        if comp:
            want_parts = True                            # 5 Dec: a compilation's piece: only the played parts
        if E.topaz_refused(p.folder):                   # 21 Dec: asked again right before the piece is made
            return {"ok": True, "why": E.NO_TOPAZ_TEXT, "clips": 0}
        if joined is not None:
            return _send_joined(p, rec, o, joined, name, old, folder, fps, off, groups, tries, kind, want_parts,
                                first, say)
        info = E.make_piece(media, name, folder, (a_s, b_s), project=p.folder,
                            topaz_on=str((rec.get("piece") or {}).get("topaz_on") or rec.get("topaz_on") or ""),
                            progress=(lambda s, t: say(s, t)) if say else None, way=kind)
        again = False
        if off or groups:                                # the piece's start in the movie's frames (swap_in maps so)
            info["start_frame"] = int(info["start_frame"]) + off
            info["start_s"] = round(float(Fraction(int(info["start_frame"])) / fps), 6)
            info["units"] = "movie"
            again = True
        # 18 Nov: only what the edit plays is enhanced (play_ranges) -- in a 60 fps sequence (the enhanced frames
        # are then found by their own number; at the RAW's rate a part's start would fall between two frames) and
        # only when this try's way says so (19 Nov: the first piece, and a later one when the other ways failed)
        ranges = []
        if (o.get("rates") == {Fraction(E.OUT_FPS)} and Fraction(str(info.get("fps") or 0)) == fps
                and want_parts):
            ranges = play_ranges(o["every"], fps, int(info["start_frame"]), int(info.get("frames") or 0),
                                 **({"outer_s": COMP_MARGIN_S, "min_saved_s": COMP_MIN_SAVED_S, "min_saved": 0.0}
                                    if comp else {}))
        if ranges:
            info["ranges"] = ranges
            kept = sum(b - a for a, b in ranges)
            info["ranges_text"] = (f"{len(ranges)} parts, {E._clock(kept / float(fps))} of the piece's "   # noqa: SLF001
                                   f"{E._clock(float(info.get('duration') or 0.0))}")                      # noqa: SLF001
            again = True
        if again:
            E._write_json(E.names(folder, name).info, info)                       # noqa: SLF001
        lk = E.read_lock(E.names(folder, old).lock)
        if lk is None or E.lock_stale(E.names(folder, old).lock):
            E.clear(folder, old)                         # the old piece: nobody enhances it -- it leaves the line
        made = E.piece_way(info)
        tries.append({"n": len(tries) + 1, "piece": name, "sent": time.time(), "asked": [kind, want_parts],
                      "way": list(made), "text": E.way_text(*made)})
        p.update(enhance={"name": name, "folder": str(folder), "state": "sent", "sent": time.time(),
                          "where": info.get("where"), "piece": info, "swapped": None, "swap": None, "used": None,
                          "text": None, "file": None, "why": None, "after_edit": None, "tries": tries,
                          "way": E.way_text(*made), "swap_failed": None, "swap_check": None,
                          "topaz_ran": True, "asked_again": None, "send_failed": None})
        return {"ok": True, "why": "", "clips": len(o["need"]), "where": info.get("where"),
                "way": "" if first else E.way_text(*made)}
    except Exception as e:  # noqa: BLE001 - the edit stays as it is (the clips outside keep the normal RAW)
        return {"ok": False, "why": f"{type(e).__name__}: {e}"}


JOINED_MAX_RANGES = 200                  # 21 Dec: a joined piece may have this many played parts


def _joined_plan(o: dict, fps: Fraction, off: int, a_s: float, b_s: float):
    """21 Dec: the played parts of a stretch longer than the 3 min a piece may be: {start, frames, ranges, foot}
    (start / frames: the stretch in the movie's frames; ranges: play_ranges in its frames) -- or why it cannot be
    sent (plain words)."""
    from . import enhance as E
    if o.get("rates") != {Fraction(E.OUT_FPS)}:
        return E.too_long_why(b_s - a_s) + " (the sequence is not 60 fps, so its played parts can not go alone)"
    f0, f1 = int(math.floor(a_s * float(fps))), int(math.ceil(b_s * float(fps)))
    try:                                                 # the 10 s after the last clip end with the file: frames it
        from match_cuts import excerpt as X              #   does not have could not be cut, and nothing was sent
        have = X._frames_in(o["media"])                                                      # noqa: SLF001
    except Exception:  # noqa: BLE001 - not known: as before
        have = 0
    f1 = min(f1, have) if have > f0 else f1
    start, frames = f0 + off, f1 - f0
    ranges = play_ranges(o["every"], fps, start, frames, max_ranges=JOINED_MAX_RANGES)
    if not ranges:
        return E.too_long_why(b_s - a_s)
    foot = sum(b - a for a, b in ranges) / float(fps)
    if foot > E.MAX_SEND_S:
        return (f"{E.TOO_LONG_TEXT}: the edit plays {E._clock(foot)} of the RAW (its played parts, +-1 s), a Topaz "  # noqa: SLF001
                f"piece is at most {E._clock(E.MAX_SEND_S)} -- not sent, the normal RAW stays")             # noqa: SLF001
    return {"start": start, "frames": frames, "ranges": ranges, "foot": foot}


def _send_joined(p, rec, o, plan, name, old, folder, fps, off, groups, tries, kind, want_parts, first, say) -> dict:
    """21 Dec: the piece of only the played parts (enhance.make_joined_piece) goes to Topaz. The project keeps it
    as a long piece with ranges ("joined": True): the enhanced file is laid out exactly so, and swap_in / outside map
    every clip onto it as before."""
    from . import enhance as E
    S, F, ranges = int(plan["start"]), int(plan["frames"]), plan["ranges"]
    w = E.make_joined_piece(o["media"], name, folder, [(S - off + a, S - off + b) for a, b in ranges], fps,
                            project=p.folder,
                            topaz_on=str((rec.get("piece") or {}).get("topaz_on") or rec.get("topaz_on") or ""),
                            progress=(lambda s, t: say(s, t)) if say else None)
    info = dict(w, start_frame=S, start_s=round(float(Fraction(S) / fps), 6), frames=F,
                duration=round(F / float(fps), 6), ranges=[list(r) for r in ranges],
                joined_frames=int(w["frames"]),
                ranges_text=f"{len(ranges)} parts, {E._clock(plan['foot'])} of the "           # noqa: SLF001
                            f"{E._clock(F / float(fps))} between the first clip and the last, sent alone")  # noqa: SLF001
    if off or groups:
        info["units"] = "movie"
    lk = E.read_lock(E.names(folder, old).lock)
    if old != name and (lk is None or E.lock_stale(E.names(folder, old).lock)):
        E.clear(folder, old)
    made = (E.ENCODED, True)
    tries.append({"n": len(tries) + 1, "piece": name, "sent": time.time(), "asked": [kind, want_parts],
                  "way": list(made), "text": "only the played parts, cut out and joined"})
    p.update(enhance={"name": name, "folder": str(folder), "state": "sent", "sent": time.time(),
                      "where": info.get("where"), "piece": info, "swapped": None, "swap": None, "used": None,
                      "text": None, "file": None, "why": None, "after_edit": None, "tries": tries,
                      "way": "only the played parts, cut out and joined", "swap_failed": None, "swap_check": None,
                      "too_long": None,
                      "topaz_ran": True, "asked_again": None, "send_failed": None})
    return {"ok": True, "why": "", "clips": len(o["need"]), "where": info.get("where"),
            "way": "" if first else "only the played parts, cut out and joined"}


def swap_in(project, do_check: bool = True) -> dict:
    """The finished edit plays the enhanced picture (module text). {ok, why, swapped, kept, text}; changes nothing
    when it is not ok. Never raises."""
    from . import projects as PJ
    from .enhance import OUT_FPS, PROJECT_FILE, PROJECT_SUB, read_info
    from .share_zip import run_dir_of
    try:
        p = PJ.load(project)
        rec = p.data.get("enhance") if isinstance(p.data.get("enhance"), dict) else {}
        if rec.get("state") != "used":
            return {"ok": False, "why": "the enhanced piece is not back yet"}
        ed = (p.data.get("steps") or {}).get("edit") or {}
        if not edit_made(p.folder, ed):                  # (18 Nov: a FAIL with its 1_edit.xml too)
            return {"ok": False, "why": "the edit is not finished yet"}
        folder = Path(p.folder)
        if rec.get("swapped") and (rec.get("swap") or {}).get("run") == run_dir_of(folder, ed).name and \
                (run_dir_of(folder, ed) / "extras" / NORMAL_XML).is_file():
            return {"ok": True, "why": "", "text": str(rec.get("text") or ""), "already": True}
        enh = folder / PROJECT_SUB / PROJECT_FILE
        info = read_info(folder / PROJECT_SUB / "enhance.json") or {}
        if not enh.is_file() or "start_frame" not in info or not info.get("fps"):
            return {"ok": False, "why": "the enhanced piece or its start is not in the project"}
        run = run_dir_of(folder, ed)
        xml = run / "1_edit.xml"
        normal = run / "extras" / NORMAL_XML
        if not xml.is_file():
            return {"ok": False, "why": "the edit has no 1_edit.xml"}
        src = normal if normal.is_file() else xml
        tree = ET.parse(str(src))
        root = tree.getroot()
        clips = _v1(root)
        if not clips:
            return {"ok": False, "why": "the edit has no RAW clip on V1"}
        raw_fps = Fraction(str(info["fps"]))
        start = int(info["start_frame"])
        chk = info.get("enhanced") if isinstance(info.get("enhanced"), dict) else {}
        enh_frames = int(chk.get("frames") or 0)
        width, height = chk.get("width"), chk.get("height")
        if enh_frames <= 0:
            return {"ok": False, "why": "the enhanced piece's length is not known"}
        covered = int(math.floor(Fraction(enh_frames) * raw_fps / OUT_FPS))
        groups = _groups_for(run, info)
        # 18 Nov: an enhanced file that holds only the played parts of the piece (play_ranges; its check says
        # "ranged") -- each part (the movie's frames a..b) starts at its own 60 fps frame ``at`` of the file
        parts = [(start + a, start + b, at) for a, b, at in segments(info)] if chk.get("ranged") else []
        if parts and chk.get("joined_whole"):              # 21 Dec: the joined parts were enhanced in one go
            from .enhance import joined_whole_at
            parts = [(a, b, at) for (a, b, _n), at in zip(parts, joined_whole_at(info))]
        normal_media = _media(root, "file-raw")
        raw_def = next((copy.deepcopy(f) for f in root.iter("file") if f.get("id") == "file-raw"
                        and f.find("pathurl") is not None), None)
        if raw_def is None or normal_media is None:
            return {"ok": False, "why": "1_edit.xml does not say where its RAW is"}
        if _rate(raw_def.find("rate")) not in (None, raw_fps) or _same(normal_media, enh):
            return {"ok": False, "why": "this edit was matched on the enhanced piece itself (run 20): it plays it "
                                        "already -- Redo it on the normal RAW first"}
        raw_url = raw_def.findtext("pathurl") or ""
        if "/" not in raw_url or normal_media.parent.name.lower() != "media":
            return {"ok": False, "why": "1_edit.xml's RAW is not in the edit's media folder"}
        media_enh = normal_media.parent / PROJECT_FILE      # next to the RAW the edit plays: published, zipped with it
        enh_def = ET.Element("file", {"id": "file-enhanced"})
        ET.SubElement(enh_def, "name").text = PROJECT_FILE
        ET.SubElement(enh_def, "pathurl").text = raw_url.rsplit("/", 1)[0] + f"/{PROJECT_FILE}"
        r = ET.SubElement(enh_def, "rate")
        ET.SubElement(r, "timebase").text = str(OUT_FPS)
        ET.SubElement(r, "ntsc").text = "FALSE"
        ET.SubElement(enh_def, "duration").text = str(enh_frames)
        sc = ET.SubElement(ET.SubElement(ET.SubElement(enh_def, "media"), "video"), "samplecharacteristics")
        r2 = ET.SubElement(sc, "rate")
        ET.SubElement(r2, "timebase").text = str(OUT_FPS)
        ET.SubElement(r2, "ntsc").text = "FALSE"
        if width and height:
            ET.SubElement(sc, "width").text = str(width)
            ET.SubElement(sc, "height").text = str(height)
        ET.SubElement(sc, "pixelaspectratio").text = "square"
        plan, kept = [], 0
        short: list[int] = []                              # 19 Nov: clips fitted to a file a frame or two short
        for c in clips:
            rate = _rate(c.find("rate")) or raw_fps
            k = _speed(c) * raw_fps / rate                 # one step of <in> / <out> in the RAW's frames
            try:
                a, b = int(c.findtext("in")), int(c.findtext("out"))
            except (TypeError, ValueError):
                kept += 1
                continue
            ma, mb = to_movie(a * k, groups), to_movie(b * k, groups)
            # 19 Nov: a 60 fps clip may end up to END_SHORT enhanced frames past the enhanced file's last frame --
            # it is fitted below (``short``)
            near = (ma is not None and mb is not None and rate == OUT_FPS
                    and (mb - start) * OUT_FPS / raw_fps - enh_frames <= END_SHORT)
            if ma is None or mb is None or ma < start or (not parts and mb > start + covered and not near):
                kept += 1                                  # (<out> is the frame after)
                continue
            base, at = start, Fraction(0)                  # the movie's frame that is the enhanced file's frame ``at``
            if parts:
                part = next((x for x in parts if x[0] <= ma and mb <= x[1]), None)
                if part is None or rate != OUT_FPS:        # in a part nobody enhanced: the normal RAW (cover_all
                    kept += 1                              #   then sends a piece with it)
                    continue
                base, at = part[0], Fraction(part[2])
            na, nb = at * rate / OUT_FPS + (ma - base) / k, at * rate / OUT_FPS + (mb - base) / k
            if (na.denominator != 1 or nb.denominator != 1) and rate == OUT_FPS:
                na = Fraction(int(round(na)))              # 7 Nov: a 60 fps sequence's clip -- the nearest of the
                nb = na + (b - a)                          #   enhanced piece's 60 fps frames (within 1/120 s)
            if na.denominator != 1 or nb.denominator != 1:
                kept += 1                                  # not a whole step on its scale: the normal RAW
                continue
            if nb > enh_frames:
                # 19 Nov (The Worst Prank In The Office, 17 Nov: the RAW has 1611 frames, the enhanced file Topaz
                # gave back 1610 -- a clip that plays the RAW to its very last frame then asked for one frame the
                # enhanced file does not have, stayed on the normal RAW, and the piece was sent again and again):
                # a frame or two short at the very end of the file -- the clip plays the enhanced picture that
                # much earlier (1/60 s: under a RAW frame; the cut and the sound stay). More than that: as before.
                d = int(nb) - enh_frames
                if rate != OUT_FPS or d > END_SHORT or na - d < 0:
                    kept += 1
                    continue
                na, nb = na - d, nb - d
                short.append(d)
            mid = int((a * k + b * k) / 2)                 # (the check looks inside the clip, not at a cut)
            mm = to_movie(mid, groups)
            when = at / OUT_FPS + Fraction((mm if mm is not None else ma) - base) / raw_fps     # s in the enhanced file
            plan.append((c, int(na), int(nb), mid, when, rate, k, base, a, b))
        if not plan:
            return {"ok": False, "why": f"no V1 clip lies inside the enhanced piece ({kept} outside it)"}
        if do_check:
            idx = {0, len(plan) // 2, len(plan) - 1}
            for x in parts:                                # (18 Nov: and the first clip of every part)
                idx |= {next((i for i, pl in enumerate(plan) if pl[7] == x[0]), 0)}
            pairs = [(plan[i][3], Fraction(plan[i][4])) for i in sorted(idx)]
            ck = check(normal_media, raw_fps, enh, pairs)
            if not ck["ok"]:
                p.update(enhance={"swap_failed": ck["why"], "swap_check": ck["rows"]})
                return {"ok": False, "why": f"{NOT_LINED_UP}: {ck['why']}"}
        else:
            ck = {"rows": []}
        ends: dict = {"moved": 0, "left": []}             # 19 Nov: no clip ends on the next shot's picture
        if do_check:
            try:
                lims = []
                for pl in plan:
                    part = next((x for x in parts if x[0] == pl[7]), None)
                    if part is None:
                        lims.append((0, enh_frames))
                    else:
                        later = [x[2] for x in parts if x[2] > part[2]]
                        lims.append((math.ceil(part[2]), int(min(later)) if later else enh_frames))
                shifts, left = _fit_ends(plan, normal_media, raw_fps, enh, lims)
                plan = [pl if not shifts.get(i) else (pl[0], pl[1] + shifts[i], pl[2] + shifts[i], *pl[3:])
                        for i, pl in enumerate(plan)]
                ends = {"moved": len(shifts), "by": sorted(set(shifts.values())), "left": left}
                if short:
                    ends["short"] = {"clips": len(short), "frames": max(short)}
            except Exception as e:  # noqa: BLE001 - then the swap as it was before 19 Nov
                ends = {"moved": 0, "left": [], "error": f"{type(e).__name__}: {e}"}
        if short and "short" not in ends:
            ends["short"] = {"clips": len(short), "frames": max(short)}
        try:                                               # 18 Nov: how many times bigger the enhanced picture is --
            bigger = float(width) / float(info["width"])    #   2, or 1 for a piece that was 4K already (topaz_scale)
            if not (0.9 < bigger < 4.1):
                bigger = 2.0
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            bigger = 2.0
        defined = False
        for c, na, nb, _f, _m, rate, k, _base, _a, _b in plan:
            c.find("in").text, c.find("out").text = str(na), str(nb)
            dur = c.find("duration")
            if dur is not None:
                dur.text = str(int(math.floor(Fraction(enh_frames, OUT_FPS) * raw_fps / k)))
            if c.find("name") is not None:
                c.find("name").text = PROJECT_FILE
            f = c.find("file")
            i = list(c).index(f)
            c.remove(f)
            c.insert(i, copy.deepcopy(enh_def) if not defined else ET.Element("file", {"id": "file-enhanced"}))
            defined = True
            for par in c.iter("parameter"):
                if (par.findtext("parameterid") or "") == "scale":
                    for v in par.iter("value"):
                        if v.text and v.text.strip():
                            v.text = f"{float(v.text) / bigger:.6f}"
                elif (par.findtext("parameterid") or "") == "center":
                    _half_center(par, bigger)
        users = [ci for ci in root.iter("clipitem") if ci.find("file") is not None
                 and ci.find("file").get("id") == "file-raw"]
        if users and not any(ci.find("file").find("pathurl") is not None for ci in users):
            first = users[0]                               # the RAW's definition goes to its first clip left
            f = first.find("file")
            i = list(first).index(f)
            first.remove(f)
            first.insert(i, copy.deepcopy(raw_def))
        if not normal.is_file():
            normal.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(xml, normal)
        if not media_enh.is_file() or media_enh.stat().st_size != enh.stat().st_size:
            part = media_enh.with_name(media_enh.stem + ".part" + media_enh.suffix)
            part.unlink(missing_ok=True)
            try:
                os.link(enh, part)                         # a hard link: no space
            except OSError:
                shutil.copyfile(enh, part)
            os.replace(part, media_enh)
        tmp = xml.with_name(xml.stem + ".swap.part.xml")
        ET.indent(root, space="  ")
        tmp.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' +
                       ET.tostring(root, encoding="unicode") + "\n", encoding="utf-8")
        ET.parse(str(tmp))                                 # (reads back)
        os.replace(tmp, xml)
        try:                                               # 7 Nov: no small cuts (core.join_clips)
            from . import join_clips
            join_clips.join(xml)
        except Exception:  # noqa: BLE001
            pass
        text = (f"enhanced: {width}x{height}, {OUT_FPS} fps -- {len(plan)} of {len(plan) + kept} V1 clips play it "
                f"(matched on the normal RAW" + (f"; only the {len(parts)} played parts were enhanced" if parts
                                                 else "") + ")")
        if kept:                                           # 21 Dec: no second piece by itself -- said instead
            text += f" -- {kept} clip(s) {LEFT_TEXT} (Topaz again enhances all of them)"
        if ends.get("left"):
            text += f" -- look at {len(ends['left'])} clip end(s): {ends['left'][0]}"
        p.update(enhance={"swapped": _now(), "text": text, "swap": {"run": run.name, "clips": len(plan),
                                                                   "kept": kept, "check": ck.get("rows"),
                                                                   "ends": ends}})
        try:                                               # only the scene stays: the downloaded RAW nothing plays
            from . import archive, run as RN              #   any more leaves the folder (as after an edit)
            if RN.scene_env() and ed.get("state") == PJ.DONE:     # (18 Nov: a FAIL keeps all its files: you may
                archive.drop_unplayed(folder, PJ.load(folder).data)   #   make it again)
        except Exception:  # noqa: BLE001
            pass
        zip_when_done(folder)                              # the zip to send: the cut Topaz version
        return {"ok": True, "why": "", "swapped": len(plan), "kept": kept, "text": text}
    except Exception as e:  # noqa: BLE001 - the edit stays on the normal RAW
        try:
            tmp = locals().get("tmp")
            if tmp is not None and Path(tmp).exists():
                Path(tmp).unlink()
        except OSError:
            pass
        return {"ok": False, "why": f"{type(e).__name__}: {e}"}


def _half_center(par, by: float = 2.0) -> None:
    """7 Nov: Premiere reads a clip's Position (center horiz / vert) in the clip's OWN pixels -- the enhanced picture
    has 2x the pixels, so the same numbers moved it twice as far (a black band over the picture). Halved, like the
    scale; keyframed positions too."""
    for v in par.iter("value"):
        for ax in ("horiz", "vert"):
            e = v.find(ax)
            if e is not None and e.text and e.text.strip():
                e.text = f"{float(e.text) / by:.7f}"


def wants_60(job) -> bool:
    """7 Nov (your call: "it should always be 60"): an edit whose project sends its piece to Topaz is made in a 60 fps
    sequence (--sequence-fps 60) -- the enhanced picture swapped in later is 60 fps, and plays at its own rate."""
    try:
        folder = getattr(job, "project", None)
        if folder is None:
            return False
        d = json.loads((Path(folder) / "project.json").read_text(encoding="utf-8"))
        e = d.get("enhance") if isinstance(d.get("enhance"), dict) else {}
        # 18 Nov (The Smartest Kevin Moment In The Office: its edit ran without --sequence-fps 60): since 17 Nov no
        # piece is sent before the edit -- the record then says "skipped, Topaz comes after the edit" (after_edit),
        # which this did not count, so every edit since was made at the RAW's rate again. It gets Topaz all the same.
        return e.get("state") in ("sent", "used") or (e.get("state") == "skipped" and
                                                      bool(e.get("after_edit") or e.get("send_failed")))
    except Exception:  # noqa: BLE001 - as before: the RAW's own rate
        return False


def zip_when_done(project) -> None:
    """The zip to send, made now that the picture is final (the Topaz one, or the normal RAW when Topaz failed or
    is late) -- only for a finished edit; in its own thread (core.share_zip)."""
    try:
        from . import projects as PJ
        from . import share_zip as Z
        p = PJ.load(project)
        ed = (p.data.get("steps") or {}).get("edit") or {}
        if ed.get("state") == PJ.DONE:
            Z.make_later(Path(p.folder), Z.run_dir_of(Path(p.folder), ed))
    except Exception:  # noqa: BLE001
        pass


def _now() -> str:
    from . import projects as PJ
    return PJ.now()
