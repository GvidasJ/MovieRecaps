"""Compilation (4 Dec 2026): one Short made of scenes of several movies / shows -> the same Short, 1:1.

The owner: "I paste a YouTube Shorts link of a compilation ... the app makes a 1:1 copy: the same scenes, the same
cuts on the same frames, the same framing, the same captions, the same headline and per-scene titles ... Then Topaz
once on what the edit plays, then the zip, like the normal flow."

How (each step its own function; the Compilation page runs them in order, the queue one video after another):

1. ``analyze(short)``: the Short's layout -- the picture band (what moves), its shots (frame differences inside the
   band), the text above the band (the headline) and under it (the scene's title, e.g. "Whiplash") read with
   RapidOCR on one frame of every shot; consecutive shots with the same title are one PART. A shot without a title
   joins the part before it.
2. ``find_movie(title)``: a movie file on this PC whose name holds the title's words (every drive's video files,
   the app's input folders, D:\\Shared; an index kept for a day). The app never downloads a movie: a part without
   its file says "need the movie file: <title>" and waits for the file to be added (``add_movie``).
3. ``make_parts``: every part's frames cut from the Short into its own competitor clip (exact frames, the Short's
   rate) inside a part project (``parts\\NN_<title>``) whose RAW is the movie -- a normal project of the app, so the
   edit (60 fps, frame-exact), Topaz once on what it plays, the swap all run as they do for a single-RAW video.
4. ``join``: when every part's edit plays its Topaz picture, the parts' edits become one timeline (each part moved to
   its place), the captions one file, the headline and the titles their own clips (pictures cut from the Short's own
   black background: the same letters to the pixel), then the Premiere project and the zip (share_zip).
5. ``checker`` (compilation_check.py) renders the result and compares it with the Short frame by frame.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

SHOT_DIFF = 28.0          # mean |difference| (0-255) inside the band between two frames = a new shot
BLACK = 24                # a canvas pixel this dark counts as the black background
VIDEO_EXT = (".mp4", ".mkv", ".mov", ".avi", ".m4v", ".ts", ".webm", ".wmv")
INDEX_MAX_AGE_S = 24 * 3600


@dataclass
class Part:
    index: int
    first: int                 # the Short's frames, first .. last inclusive
    last: int
    title: str = ""
    movie: str = ""            # the movie file found on this PC ("" = not found)
    state: str = "new"         # new | need_movie | ready | editing | edited | enhanced | failed
    note: str = ""
    project: str = ""          # the part's own project folder (parts\NN <title>)


@dataclass
class Layout:
    width: int
    height: int
    fps: float
    frames: int
    box: tuple[int, int, int, int]                  # the picture band x0, y0, x1, y1 (full-res, exclusive end)
    headline: str = ""
    headline_box: tuple[int, int, int, int] | None = None
    shots: list[int] = field(default_factory=list)  # the first frame of every shot
    shot_titles: list[str] = field(default_factory=list)
    parts: list[Part] = field(default_factory=list)


def probe(path: Path) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
                        "stream=width,height,r_frame_rate,nb_read_packets", "-of", "json", str(path)],
                       capture_output=True, text=True, timeout=300)
    s = json.loads(r.stdout)["streams"][0]
    n, d = s["r_frame_rate"].split("/")
    return {"width": int(s["width"]), "height": int(s["height"]), "fps": float(n) / float(d),
            "frames": int(s.get("nb_read_packets") or 0)}


def stream_starts(path: Path) -> tuple[float, float]:
    """(the picture's first time, the sound's first time) in seconds."""
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time", "-of", "json",
                        str(path)], capture_output=True, text=True, timeout=120)
    v = a = 0.0
    for s in json.loads(r.stdout).get("streams", []):
        t = float(s.get("start_time") or 0)
        if s.get("codec_type") == "video":
            v = t
        elif s.get("codec_type") == "audio":
            a = t
    return v, a


def _gray_frames(path: Path, w: int, h: int) -> np.ndarray:
    # frames in their decoded order, none added or dropped (4 Dec: the frame numbers are the file's own)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"scale={w}:{h}:flags=area",
                          "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                         capture_output=True, timeout=1800).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, h, w)


def frame_rgb(path: Path, index: int, fps: float) -> np.ndarray:
    """One frame of the file at full size (RGB), by its number (the frame's own time, then the first decoded)."""
    p = probe(path)
    n = p["width"] * p["height"] * 3
    vs, _as = stream_starts(path)          # (frame n is shown at the picture's first time + n / fps)
    for back in range(8):                  # (past the file's last frame: the frame before it)
        t = max(0.0, vs + (index - back - 0.25) / fps)   # (5 Dec: +0.5 gave the NEXT frame: -ss shows the first frame AT or after t)
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.4f}", "-i", str(path), "-frames:v", "1",
                              "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, timeout=300).stdout
        if len(raw) >= n:
            return np.frombuffer(raw, np.uint8)[:n].reshape(p["height"], p["width"], 3)
    raise RuntimeError(f"frame {index} of {Path(path).name} could not be read")


def find_band(g: np.ndarray, scale: float, width: int, height: int) -> tuple[int, int, int, int]:
    """The picture band: rows and columns whose pixels change over time, its widest run of rows."""
    sd = g.astype(np.float32).std(0)
    # 4 Dec: a row is picture when MOST of its pixels move or are bright -- the title under the picture changes
    # from part to part (its rows "move" too) but is mostly black: counted as picture it made the band 4 % too
    # tall, and every clip was enlarged to cover it
    rows = ((sd > 4.0).mean(1) > 0.5) | ((np.median(g, axis=0) > BLACK).mean(1) > 0.6)
    cols = sd.mean(0) > 8.0
    best, start = (0, 0), None
    for i, v in enumerate(list(rows) + [False]):      # the longest run of picture rows
        if v and start is None:
            start = i
        elif not v and start is not None:
            if i - start > best[1] - best[0]:
                best = (start, i)
            start = None
    ys = best
    xs = np.where(cols)[0]
    x0, x1 = (int(xs.min()), int(xs.max()) + 1) if len(xs) else (0, g.shape[2])
    # the band's edge: where a typical frame stops being dark, measured on the band's middle columns
    med = np.median(g[:, :, g.shape[2] // 4: 3 * g.shape[2] // 4], axis=(0, 2))
    y0, y1 = ys
    return (int(round(x0 * scale)), int(round(y0 * scale)), min(width, int(round(x1 * scale))),
            min(height, int(round(y1 * scale))))


def find_shots(g: np.ndarray, band_rows: tuple[int, int]) -> list[int]:
    b = g[:, band_rows[0]:band_rows[1]].astype(np.float32)
    d = np.abs(np.diff(b, axis=0)).mean(axis=(1, 2))
    shots = [0]
    for i, v in enumerate(d):
        if v > SHOT_DIFF and (i + 1) - shots[-1] >= 3:
            shots.append(i + 1)
    return shots


def ocr_text(img: np.ndarray) -> tuple[str, list]:
    """The words RapidOCR reads in a picture (left to right, top to bottom) and their boxes."""
    import sys
    from . import paths
    mc = str(paths.REPO / "tools" / "match_cuts")
    if mc not in sys.path:
        sys.path.insert(0, mc)
    from match_cuts import caption_ocr
    _kind, eng = caption_ocr.engine()
    res = eng(np.ascontiguousarray(img))
    boxes = getattr(res, "boxes", None)
    txts = getattr(res, "txts", None)
    if boxes is None and isinstance(res, tuple):          # rapidocr_onnxruntime: ([[box, text, score], ...], t)
        rows = res[0] or []
        boxes, txts = [r[0] for r in rows], [r[1] for r in rows]
    if boxes is None or txts is None:
        return "", []
    items = sorted(zip([np.asarray(b) for b in boxes], txts), key=lambda t: (round(float(t[0][:, 1].min()) / 40),
                                                                           float(t[0][:, 0].min())))
    import unicodedata                       # (RapidOCR may give full-width "！" for "!")
    items = [(b, unicodedata.normalize("NFKC", str(t))) for b, t in items]
    return " ".join(t for _b, t in items).strip(), [(b.tolist(), t) for b, t in items]


def norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


TEXT_LEVEL = 128          # a pixel of the title under the picture: brighter than this (white letters on black)


def title_mask(img: np.ndarray) -> np.ndarray:
    """5 Dec: the title's letters as a small on/off picture (the area under the band, 1/8 size) -- two shots with the
    same title have the same letters on the same pixels, whatever OCR reads."""
    import cv2
    g = img.max(2) if img.ndim == 3 else img
    small = cv2.resize((g > TEXT_LEVEL).astype(np.uint8) * 255, (max(1, g.shape[1] // 8), max(1, g.shape[0] // 8)),
                       interpolation=cv2.INTER_AREA)
    return small > 64


def same_title_mask(a: np.ndarray | None, b: np.ndarray | None) -> bool | None:
    """True / False when both shots show a title (its letters' overlap), None when one of them shows none."""
    if a is None or b is None or a.shape != b.shape or a.sum() < 4 or b.sum() < 4:
        return None
    inter, union = float((a & b).sum()), float((a | b).sum())
    return inter / max(union, 1.0) >= 0.6


def read_title(img: np.ndarray) -> str:
    """The title under the picture. 5 Dec ("Elf" was read as nothing: one short italic word on a 2160 px wide strip):
    when OCR reads nothing on the whole strip, the letters' own box is read again, cut out with a black margin."""
    import cv2
    text, _ = ocr_text(img)
    if text:
        return text
    g = img.max(2) if img.ndim == 3 else img
    ys, xs = np.where(g > TEXT_LEVEL)
    if len(ys) < 20:
        return ""
    y0, y1 = max(0, int(ys.min()) - 30), min(g.shape[0], int(ys.max()) + 30)
    x0, x1 = max(0, int(xs.min()) - 60), min(g.shape[1], int(xs.max()) + 60)
    crop = cv2.copyMakeBorder(np.ascontiguousarray(img[y0:y1, x0:x1]), 40, 40, 200, 200, cv2.BORDER_CONSTANT)
    return ocr_text(crop)[0]


def letterbox(img: np.ndarray) -> tuple[float, float]:
    """The share of the band's rows (top, bottom) that are black bars -- another movie often has other bars."""
    g = img.max(2) if img.ndim == 3 else img
    rows = (g > BLACK).mean(1) > 0.05
    n = len(rows)
    top = int(np.argmax(rows)) if rows.any() else n
    bot = int(np.argmax(rows[::-1])) if rows.any() else n
    return top / max(n, 1), bot / max(n, 1)


def analyze(short: Path, progress=None) -> Layout:
    short = Path(short)
    p = probe(short)
    w, h = 270, 480
    scale = p["width"] / w
    g = _gray_frames(short, w, h)
    box = find_band(g, scale, p["width"], p["height"])
    by0, by1 = int(box[1] / scale), int(box[3] / scale)
    lay = Layout(width=p["width"], height=p["height"], fps=p["fps"], frames=len(g), box=box)
    lay.shots = find_shots(g, (by0 + 2, by1 - 2))
    heads, masks, bars = [], [], []
    for k, s in enumerate(lay.shots):
        e = (lay.shots[k + 1] - 1) if k + 1 < len(lay.shots) else len(g) - 1
        mid = (s + e) // 2
        img = frame_rgb(short, mid, p["fps"])
        title = read_title(img[box[3]:, :])
        head, hb = ocr_text(img[:box[1], :])
        lay.shot_titles.append(title)
        heads.append((head, hb))
        masks.append(title_mask(img[box[3]:, :]))
        bars.append(letterbox(img[box[1]:box[3], box[0]:box[2]]))
        if progress:
            progress(f"shot {k + 1} of {len(lay.shots)}: {title or '(no title)'}", (k + 1) / len(lay.shots))
    texts = [hd for hd, _b in heads if hd]
    if texts:
        lay.headline = max(set(texts), key=texts.count)
        hb = next(b for hd, b in heads if hd == lay.headline)
        pts = np.array([pt for b, _t in hb for pt in b])
        lay.headline_box = (int(pts[:, 0].min()), int(pts[:, 1].min()), int(pts[:, 0].max()) + 1,
                            int(pts[:, 1].max()) + 1)
    by_title = title_parts(short, g, box, scale, lay.fps, (by0 + 2, by1 - 2))
    lay.parts = by_title if by_title else split_parts(lay.shots, lay.shot_titles, masks, bars, len(g))
    for part in lay.parts:                       # every part's first frame is a shot of its own
        if part.first not in lay.shots:
            lay.shots = sorted(set(lay.shots) | {part.first})
    return lay


TITLE_CHANGE = 1.0        # mean |difference| (0-255) of the strip under the band over 0.1 s: the title changed
SOURCE_LAG_S = 2.0        # the title may change this long after the picture changed source (h4n_-7_7Pqs: 0.4 s)


def title_changes(g: np.ndarray, y_from: int, fps: float) -> list[int]:
    """The frames where the title under the picture changes (the strip under the band, frame against the frame 0.1 s
    before -- a title fading in over a few frames counts too); the frame of the biggest single step."""
    t = g[:, y_from:].astype(np.float32)
    n = len(t)
    if n < 2 or t.shape[1] == 0:
        return []
    k = max(1, int(round(fps * 0.1)))
    d = np.zeros(n, np.float32)
    d[k:] = np.abs(t[k:] - t[:-k]).mean((1, 2))
    step = np.zeros(n, np.float32)
    step[1:] = np.abs(np.diff(t, axis=0)).mean((1, 2))
    out, i = [], 0
    while i < n:
        if d[i] <= TITLE_CHANGE:
            i += 1
            continue
        j = i
        while j < n and d[j] > TITLE_CHANGE:
            j += 1
        lo = max(1, i - k)
        out.append(lo + int(np.argmax(step[lo:j])))
        i = j + max(1, int(round(fps * 0.3)))
    return out


def title_parts(short: Path, g: np.ndarray, box: tuple, scale: float, fps: float,
                band_rows: tuple[int, int]) -> list[Part] | None:
    """5 Dec: the parts from the title under the picture AND the picture changing source. The Short
    h4n_-7_7Pqs changes its title 24 frames AFTER its picture changes to the next movie (The Mask's first 24 frames
    played under "The Fast and the Furious"): the title says THAT a new source starts, the picture's own cut just
    before it (the biggest change of the band in the SOURCE_LAG_S before) says WHERE. A title that goes away, or
    comes back the same, starts nothing. None when the Short shows no title at all (``split_parts`` then)."""
    n = len(g)
    y_from = int(box[3] / scale) + 1
    changes = title_changes(g, y_from, fps)
    b = g[:, band_rows[0]:band_rows[1]].astype(np.float32)
    pic = np.zeros(n, np.float32)
    pic[1:] = np.abs(np.diff(b, axis=0)).mean(axis=(1, 2))
    settle = max(1, int(round(fps * 0.3)))

    def look(frame: int):
        img = frame_rgb(short, max(0, min(n - 1, frame)), fps)[box[3]:, :]
        return img, title_mask(img)

    ends = changes + [n]
    first_img, first_mask = look(min(ends[0] - 1, ends[0] // 2) if ends[0] > 0 else 0)
    parts: list[Part] = []
    cur_mask = first_mask if first_mask.sum() >= 4 else None
    parts.append(Part(index=1, first=0, last=n - 1, title=read_title(first_img) if cur_mask is not None else ""))
    any_title = cur_mask is not None
    for i, c in enumerate(changes):
        nxt = ends[i + 1]
        img, m = look(min(c + settle, (c + nxt) // 2))
        if m.sum() < 4:                                  # the title went away: the part goes on
            continue
        any_title = True
        if cur_mask is not None and same_title_mask(cur_mask, m):
            continue                                     # the same title again
        lo = max(parts[-1].first + 3, c - int(round(SOURCE_LAG_S * fps)))
        if lo > c:
            continue
        cuts = [k for k in range(lo, c + 1) if pic[k] >= SHOT_DIFF / 2]
        start = cuts[-1] if cuts else c                  # the picture's own LAST cut before the title changed (the
        #                                                  biggest one could be a cut inside the movie before)
        title = read_title(img)
        if cur_mask is None and not parts[-1].title and parts[-1].first == 0 and len(parts) == 1 and start < fps:
            parts[-1].title = title                      # the Short's very first title comes in late
        else:
            parts[-1].last = start - 1
            parts.append(Part(index=len(parts) + 1, first=start, last=n - 1, title=title))
        cur_mask = m
    return parts if any_title else None


BAR_CHANGE = 0.04         # the picture's black bars move by this share of the band: another source


def split_parts(shots: list[int], titles: list[str], masks: list, bars: list, frames: int) -> list[Part]:
    """Consecutive shots of one source are one part. 5 Dec (Elf, 17.0-21.9 s, was joined to The Mask: OCR read no
    title there and a shot without a title joined the part before): a new part starts when
      * the title's LETTERS change (``same_title_mask``: its pixels, whatever OCR reads), or
      * the titles read differ, or
      * no title on either side and the picture's black bars change (another movie's frame shape).
    A shot whose title is the part's (or shows no title, the bars the same) joins it."""
    parts: list[Part] = []
    last_mask = None                                   # the part's last shot WITH a title
    for k, s in enumerate(shots):
        e = (shots[k + 1] - 1) if k + 1 < len(shots) else frames - 1
        t = titles[k] if k < len(titles) else ""
        m = masks[k] if k < len(masks) else None
        has = m is not None and m.sum() >= 4
        new = not parts
        if parts:
            same_m = same_title_mask(last_mask, m) if has else None
            if same_m is False:
                new = True
            elif t and parts[-1].title and norm_title(t) != norm_title(parts[-1].title) and same_m is not True:
                new = True
            elif not has and last_mask is None and 0 < k < len(bars):
                (a0, a1), (b0, b1) = bars[k - 1], bars[k]
                new = abs(a0 - b0) > BAR_CHANGE or abs(a1 - b1) > BAR_CHANGE
        if new:
            parts.append(Part(index=len(parts) + 1, first=s, last=e, title=t))
            last_mask = None
        else:
            parts[-1].last = e
            if not parts[-1].title and t:
                parts[-1].title = t
        if has:
            last_mask = m
    return parts


# ---------------------------------------------------------------------------------------------------------------------
# the movie files on this PC
# ---------------------------------------------------------------------------------------------------------------------

def search_roots() -> list[Path]:
    from . import paths
    out = []
    for d in "CDEFGH":
        r = Path(f"{d}:\\")
        if r.exists():
            out.append(r)
    for extra in (paths.REPO / "input", Path(r"D:\Shared")):
        if extra.exists() and extra not in out:
            out.append(extra)
    return out


SKIP_DIRS = {"windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "appdata",
             "system volume information", ".git", "node_modules", ".venv", "mr_cache", "mr_checkall"}


def _walk_videos(root: Path, min_bytes: int = 50 * 1024 * 1024):
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d.lower() not in SKIP_DIRS and not d.startswith("$")]
        for n in fns:
            if n.lower().endswith(VIDEO_EXT):
                f = os.path.join(dp, n)
                try:
                    if os.path.getsize(f) >= min_bytes:
                        yield f
                except OSError:
                    pass


def index_path() -> Path:
    from . import paths
    return paths.work_dir() / "movie_index.json"


def movie_index(refresh: bool = False) -> list[str]:
    ip = index_path()
    if not refresh and ip.is_file() and time.time() - ip.stat().st_mtime < INDEX_MAX_AGE_S:
        try:
            return json.loads(ip.read_text(encoding="utf-8"))
        except ValueError:
            pass
    files: list[str] = []
    for r in search_roots():
        if r.drive and str(r).rstrip("\\") == r.drive:
            files += list(_walk_videos(r))
    files = sorted(set(files))
    ip.parent.mkdir(parents=True, exist_ok=True)
    ip.write_text(json.dumps(files), encoding="utf-8")
    return files


def _words(t: str) -> list[str]:
    small = {"a", "an", "the", "of", "and", "in", "on"}
    return [w for w in norm_title(t).split() if w not in small] or norm_title(t).split()


def match_score(title: str, filename: str) -> float:
    """1.0 when every word of the title is a word of the file's name ("12 Years a Slave" ->
    "12.Years.a.Slave.2013.1080p..."), with the title's words in order at the start of the name best."""
    tw = _words(title)
    if not tw:
        return 0.0
    name = norm_title(Path(filename).stem)
    nw = name.split()
    have = sum(1 for w in tw if w in nw)
    if have < len(tw):
        return 0.0
    first = " ".join(norm_title(title).split())
    return 1.0 + (0.5 if name.startswith(first) else 0.0)


def find_movie(title: str, files: list[str] | None = None) -> str:
    files = movie_index() if files is None else files
    scored = sorted(((match_score(title, f), -os.path.getsize(f) if os.path.exists(f) else 0, f) for f in files),
                    reverse=True)
    best = [s for s in scored if s[0] > 0]
    return best[0][2] if best else ""


# ---------------------------------------------------------------------------------------------------------------------
# the compilation project
# ---------------------------------------------------------------------------------------------------------------------

STATE = "compilation.json"


def save_state(folder: Path, lay: Layout, extra: dict | None = None) -> None:
    d = asdict(lay)
    d.update(extra or {})
    tmp = Path(folder) / (STATE + ".tmp")
    tmp.write_text(json.dumps(d, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(Path(folder) / STATE)


def load_state(folder: Path) -> tuple[Layout, dict]:
    d = json.loads((Path(folder) / STATE).read_text(encoding="utf-8"))
    parts = [Part(**p) for p in d.pop("parts", [])]
    keys = Layout.__dataclass_fields__
    lay = Layout(**{k: d[k] for k in keys if k in d and k != "parts"})
    lay.box = tuple(lay.box)
    lay.headline_box = tuple(lay.headline_box) if lay.headline_box else None
    lay.parts = parts
    rest = {k: v for k, v in d.items() if k not in keys}
    return lay, rest


INDEX_RESCAN_S = 10 * 60      # 5 Dec: a title not found -> the drives are looked at again (at most this often)


def identify(lay: Layout, files: list[str] | None = None) -> None:
    """Every part's movie file. 5 Dec: when a title is not in the index (kept a day), the drives are looked at again
    first -- the movies put into D:\\Shared\\Movies this morning were not in yesterday's index."""
    if files is None and any(not (p.movie and Path(p.movie).is_file()) and p.title for p in lay.parts):
        try:
            fresh = time.time() - index_path().stat().st_mtime < INDEX_RESCAN_S
        except OSError:
            fresh = False
        idx = movie_index()
        if not fresh and any(p.title and not find_movie(p.title, idx) for p in lay.parts
                             if not (p.movie and Path(p.movie).is_file())):
            idx = movie_index(refresh=True)
        files = idx
    _identify(lay, files)


def _identify(lay: Layout, files: list[str] | None = None) -> None:
    for part in lay.parts:
        if part.movie and Path(part.movie).is_file():
            continue
        part.movie = find_movie(part.title, files) if part.title else ""
        if part.movie:
            part.state, part.note = "ready", ""
        else:
            part.state = "need_movie"
            part.note = f"need the movie file: {part.title or 'part ' + str(part.index)}"


def add_movie(folder: Path, index: int, movie: Path) -> Part:
    lay, rest = load_state(folder)
    part = next(p for p in lay.parts if p.index == index)
    part.movie, part.state, part.note = str(movie), "ready", ""
    save_state(folder, lay, rest)
    return part


def need_list(lay: Layout) -> list[str]:
    return [p.note for p in lay.parts if p.state == "need_movie"]
