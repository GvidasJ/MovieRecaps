"""Compilation: the competitor's own text look (4 Dec 2026).

* Headline and per-scene titles sit on the Short's plain black background: they are taken from the Short itself
  (``static_text``): the area above / under the picture band, alpha = brightness (white letters on black), on a
  transparent 1080x1920 picture -- the same letters, size, colour and place to the pixel.
* Captions sit on the moving picture, so they cannot be cut out: their look is MEASURED (``caption_style``): on a few
  caption frames the white letters (and the dark outline around them) are found, every candidate font on this PC is
  drawn with the same words at the size that gives the same width, and the font whose letters cover the
  competitor's best wins; then the outline width and the line's place (centre x, baseline). ``caption_png`` draws
  every caption in that style on a transparent 1080x1920 picture.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

W, H = 1080, 1920
FONT_DIRS = [Path(r"C:\Windows\Fonts"), Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Fonts"]
FONT_WORDS = ("condensed", "oswald", "bebas", "anton", "impact", "league", "barlow", "roboto", "montserrat",
              "arial", "helvetica", "inter", "poppins", "din", "futura", "instagram", "verdana", "opensans", "lemon")


def candidate_fonts() -> list[Path]:
    out = []
    for d in FONT_DIRS:
        if d.is_dir():
            for f in d.iterdir():
                n = f.name.lower()
                if f.suffix.lower() in (".ttf", ".otf") and any(w in n for w in FONT_WORDS) and "variable" not in n:
                    out.append(f)
    return sorted(set(out))


def to_canvas(img: np.ndarray) -> np.ndarray:
    """A frame of the Short at the sequence's size (1080x1920)."""
    if img.shape[1] == W and img.shape[0] == H:
        return img
    return np.asarray(Image.fromarray(img).resize((W, H), Image.LANCZOS))


def static_text(img: np.ndarray, y0: int, y1: int, out: Path) -> Path | None:
    """The text between rows y0..y1 (1080x1920) of a frame on a black background, as a transparent picture."""
    a = to_canvas(img).astype(np.float32)
    band = a[y0:y1]
    alpha = band.max(axis=2)
    alpha[alpha < 8] = 0
    if alpha.max() <= 0:
        return None
    rgb = np.clip(band * 255.0 / np.maximum(alpha[..., None], 1), 0, 255)
    rgba = np.zeros((H, W, 4), np.uint8)
    rgba[y0:y1, :, :3] = rgb.astype(np.uint8)
    rgba[y0:y1, :, 3] = alpha.astype(np.uint8)
    out.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgba, "RGBA").save(out)
    return out


@dataclass
class CapStyle:
    font: str
    size: int
    stroke: int
    cx: float          # the line's centre x
    baseline: float    # the line's baseline y (1080x1920)
    score: float = 0.0
    color: tuple = (255, 255, 255)
    stroke_color: tuple = (0, 0, 0)


def caption_box(img: np.ndarray, text: str, area: tuple[int, int, int, int], pad: int = 6):
    """The box of the OCR line inside ``area`` that reads most like ``text`` (None when nothing is like it)."""
    import difflib
    from . import compilation as C
    x0, y0, x1, y1 = area
    _all, items = C.ocr_text(img[y0:y1, x0:x1])
    best = None
    for b, t in items:
        r = difflib.SequenceMatcher(None, C.norm_title(t), C.norm_title(text)).ratio()
        if best is None or r > best[0]:
            best = (r, b)
    if best is None or best[0] < 0.5:
        return None
    pts = np.array(best[1])
    return (max(0, x0 + int(pts[:, 0].min()) - pad), max(0, y0 + int(pts[:, 1].min()) - pad),
            min(W, x0 + int(pts[:, 0].max()) + pad), min(H, y0 + int(pts[:, 1].max()) + pad))


def white_mask(img: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray:
    x0, y0, x1, y1 = box
    a = img[y0:y1, x0:x1].astype(np.int16)
    return (a.min(axis=2) > 200)


def _ink_box(m: np.ndarray):
    ys, xs = np.where(m)
    if not len(xs):
        return None
    return xs.min(), ys.min(), xs.max() + 1, ys.max() + 1


def render_line(text: str, font: Path, size: int, stroke: int = 0, fill=(255, 255, 255), stroke_fill=(0, 0, 0)):
    f = ImageFont.truetype(str(font), size)
    l, t, r, b = f.getbbox(text, stroke_width=stroke)
    im = Image.new("RGBA", (r - l + 4, b - t + 4), (0, 0, 0, 0))
    ImageDraw.Draw(im).text((2 - l, 2 - t), text, font=f, fill=fill, stroke_width=stroke, stroke_fill=stroke_fill)
    return im, f


def _fit_iou(text: str, font: Path, target: np.ndarray) -> tuple[float, int]:
    """The size at which ``text`` in ``font`` is as wide as the target's ink, and how well the inks overlap."""
    tb = _ink_box(target)
    if tb is None:
        return 0.0, 0
    tw, th = tb[2] - tb[0], tb[3] - tb[1]
    tm = target[tb[1]:tb[3], tb[0]:tb[2]]
    size = max(8, int(th * 1.4))
    for _ in range(3):
        im, _f = render_line(text, font, size)
        m = np.asarray(im)[..., 3] > 128
        b = _ink_box(m)
        if b is None:
            return 0.0, size
        w = b[2] - b[0]
        if not w:
            return 0.0, size
        size = max(8, int(round(size * tw / w)))
    im, _f = render_line(text, font, size)
    m = np.asarray(im)[..., 3] > 128
    b = _ink_box(m)
    rm = m[b[1]:b[3], b[0]:b[2]]
    hh, ww = min(rm.shape[0], tm.shape[0]), min(rm.shape[1], tm.shape[1])
    if abs(rm.shape[0] - tm.shape[0]) > 0.25 * tm.shape[0]:
        return 0.0, size
    a, c = rm[:hh, :ww], tm[:hh, :ww]
    inter = np.logical_and(a, c).sum()
    union = np.logical_or(a, c).sum()
    return float(inter / union) if union else 0.0, size


def caption_style(samples: list[tuple[np.ndarray, str, tuple[int, int, int, int]]]) -> CapStyle:
    """``samples``: (a 1080x1920 frame, the caption's words, the area to look in). The font whose letters cover the
    competitor's best over all samples; its size; outline width; the line's place."""
    fonts = candidate_fonts()
    targets = []
    for img, text, area in samples:
        box = caption_box(img, text, area)          # the caption's own line (bright scenery is not letters)
        if box is None:
            continue
        m = white_mask(img, box)
        b = _ink_box(m)
        if b is None or not text.strip():
            continue
        targets.append((img, text, box, m, b))
    if not targets:
        raise ValueError("no caption letters found")
    best = None
    for f in fonts:
        scores, sizes = [], []
        for _img, text, _box, m, _b in targets:
            try:
                s, size = _fit_iou(text, f, m)
            except OSError:
                s, size = 0.0, 0
            scores.append(s)
            sizes.append(size)
        sc = float(np.mean(scores))
        if best is None or sc > best[0]:
            best = (sc, f, int(np.median(sizes)))
    score, font, size = best
    # outline: the dark ring around the letters -- the width whose drawing matches the competitor's brightness best
    img, text, box, m, b = targets[0]
    x0, y0 = box[0], box[1]
    crop = img[y0 + b[1] - 12:y0 + b[3] + 12, x0 + b[0] - 12:x0 + b[2] + 12].astype(np.float32).mean(axis=2)
    best_s = (1e9, 0)
    for stroke in range(0, max(2, size // 8)):
        im, _f = render_line(text, font, size, stroke)
        a = np.asarray(im).astype(np.float32)
        lum = a[..., :3].mean(axis=2) * (a[..., 3] / 255.0)
        alpha = a[..., 3] / 255.0
        hh, ww = min(lum.shape[0], crop.shape[0]), min(lum.shape[1], crop.shape[1])
        # where the drawing has ink, its brightness against the competitor's
        d = np.abs(lum[:hh, :ww] - crop[:hh, :ww] * alpha[:hh, :ww])[alpha[:hh, :ww] > 0.5].mean()
        if d < best_s[0]:
            best_s = (d, stroke)
    stroke = best_s[1]
    # place: centre x and baseline (median over the samples)
    cxs, bases = [], []
    f = ImageFont.truetype(str(font), size)
    for img, text, box, m, b in targets:
        cxs.append(box[0] + (b[0] + b[2]) / 2)
        asc_top = f.getbbox(text)[1]
        bases.append(box[1] + b[1] - asc_top + f.getmetrics()[0])
    return CapStyle(font=str(font), size=size, stroke=stroke, cx=float(np.median(cxs)),
                    baseline=float(np.median(bases)), score=score)


def caption_png(text: str, st: CapStyle, out: Path) -> Path:
    f = ImageFont.truetype(st.font, st.size)
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    lines = text.split("\n")
    asc, desc = f.getmetrics()
    pitch = asc + desc
    for k, line in enumerate(reversed(lines)):
        base = st.baseline - k * pitch
        width = d.textlength(line, font=f)
        d.text((st.cx - width / 2, base), line, font=f, fill=st.color, anchor="ls", stroke_width=st.stroke,
               stroke_fill=st.stroke_color)
    out.parent.mkdir(parents=True, exist_ok=True)
    im.save(out)
    return out


def competitor_captions(short: Path, fps: float, band: tuple[int, int, int, int], rows: tuple[int, int],
                        min_px: int = 40, same_iou: float = 0.6) -> list[tuple[int, int, str]]:
    """4 Dec: the competitor's own captions, frame-exact: (first frame, last frame, words). On every frame (1080x1920)
    the white letters in the caption rows; a run of frames with the same letters (overlap >= ``same_iou``) is one
    caption; its words read by OCR on its middle frame. A compilation copies these -- the parts' edits group and time
    the words by your caption rules, not as the competitor did."""
    import subprocess
    from . import compilation as C
    x0, _y0, x1, _y1 = band
    r0, r1 = max(0, rows[0]), min(H, rows[1])
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(short), "-vf", f"scale={W}:{H}:flags=area,"
                          f"crop={x1 - x0}:{r1 - r0}:{x0}:{r0}", "-fps_mode", "passthrough", "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-"], capture_output=True, timeout=3600).stdout
    a = np.frombuffer(raw, np.uint8).reshape(-1, r1 - r0, x1 - x0, 3)
    masks = a.min(axis=3) > 200
    on = masks.reshape(len(masks), -1).sum(axis=1) > min_px
    runs: list[list[int]] = []
    for i in range(len(masks)):
        if not on[i]:
            continue
        if runs and runs[-1][1] == i - 1:
            ref = masks[runs[-1][0]]
            iou = np.logical_and(ref, masks[i]).sum() / max(1, np.logical_or(ref, masks[i]).sum())
            if iou >= same_iou:
                runs[-1][1] = i
                continue
        runs.append([i, i])
    out = []
    for s, e in runs:
        if e - s < 2:                       # a flicker of 1-2 frames (a bright spot in the picture) is no caption
            continue
        votes: dict[str, int] = {}
        for k in sorted({s + (e - s) * q // 6 for q in (1, 2, 3, 4, 5)}):
            # the letters alone (black on white, the picture behind them gone): "MON" was read for "Now" over the
            # moving picture
            m = outlined(masks[k], a[k])
            clean = np.where(m, 0, 255).astype(np.uint8)
            clean = np.pad(clean, 16, constant_values=255).repeat(2, axis=0).repeat(2, axis=1)   # 2x: steadier
            clean = np.repeat(clean[..., None], 3, axis=2)
            t, _items = C.ocr_text(np.ascontiguousarray(clean))
            t = t.strip()
            if t:
                votes[t] = votes.get(t, 0) + 1
        if votes:
            text = max(votes, key=lambda t: (votes[t], len(t)))
            out.append((s, e, text))
    return out


def outlined(mask: np.ndarray, rgb: np.ndarray, ring: int = 3, dark: float = 90.0, strict: bool = False) -> np.ndarray:
    """Only the white shapes ringed by dark pixels (a caption's letters have their outline / shadow; a bright spot
    of the picture has not: "4 fęel after surgery" was read with one). Without a dark ring around any shape (a
    caption style with no outline) the mask stays as it is."""
    from scipy import ndimage
    lab, n = ndimage.label(mask)
    if n == 0:
        return mask
    lum = rgb.astype(np.float32).mean(axis=2)
    keep = np.zeros(n + 1, bool)
    for i, sl in enumerate(ndimage.find_objects(lab), start=1):
        if sl is None:
            continue
        y0, y1 = max(0, sl[0].start - ring), min(mask.shape[0], sl[0].stop + ring)
        x0, x1 = max(0, sl[1].start - ring), min(mask.shape[1], sl[1].stop + ring)
        comp = lab[y0:y1, x0:x1] == i
        rim = ndimage.binary_dilation(comp, iterations=ring) & ~comp & ~mask[y0:y1, x0:x1]
        if rim.any() and float(lum[y0:y1, x0:x1][rim].mean()) < dark:
            keep[i] = True
    if not keep.any():
        return np.zeros_like(mask) if strict else mask      # (5 Dec: strict -- no outline anywhere: no letters)
    return keep[lab]


# ---------------------------------------------------------------------------------------------------------------------
# 5 Dec: every text on the picture cut out of the Short itself (captions AND name cards)
# ---------------------------------------------------------------------------------------------------------------------

TEXT_WHITE = 200          # a letter's pixel: brighter than this in every channel
TEXT_DARK = 90            # its outline: darker than this
TEXT_RING = 4             # how far around the letters their outline is looked for (px at 1080x1920)


def _blobs(m: np.ndarray, min_px: int = 60) -> list[tuple[int, int, int, int]]:
    """The text lines of a letters mask: letters closer than a few px joined; (y0, y1, x0, x1) of each."""
    from scipy import ndimage
    if not m.any():
        return []
    d = ndimage.binary_dilation(m, structure=np.ones((9, 25), bool))
    lab, n = ndimage.label(d)
    out = []
    for i, sl in enumerate(ndimage.find_objects(lab), start=1):
        if sl is None:
            continue
        y0, y1, x0, x1 = sl[0].start, sl[0].stop, sl[1].start, sl[1].stop
        if int(m[y0:y1, x0:x1].sum()) >= min_px and y1 - y0 >= 12:
            out.append((y0, y1, x0, x1))
    return out


def outlined_fast(mask: np.ndarray, lum: np.ndarray, ring: int = 3, dark: float = TEXT_DARK,
                  min_px: int = 3) -> np.ndarray:
    """``outlined(strict=True)`` in one pass (5 Dec: the old film texture of h4n_-7_7Pqs has thousands of specks a
    frame -- a loop over them took minutes a frame): every white shape whose ring (``ring`` px around it, not white)
    is dark on average."""
    from scipy import ndimage
    lab, n = ndimage.label(mask)
    if n == 0:
        return np.zeros_like(mask)
    big = ndimage.grey_dilation(lab, size=(2 * ring + 1, 2 * ring + 1))
    rim = (big > 0) & ~mask
    idx = np.arange(1, n + 1)
    means = np.asarray(ndimage.mean(lum, labels=np.where(rim, big, 0), index=idx))
    sizes = np.asarray(ndimage.sum(mask, labels=lab, index=idx))
    keep = np.zeros(n + 1, bool)
    keep[1:] = (np.nan_to_num(means, nan=255.0) < dark) & (sizes >= min_px)
    return keep[lab]


def _box_iou(a, b) -> float:
    y0, y1 = max(a[0], b[0]), min(a[1], b[1])
    x0, x1 = max(a[2], b[2]), min(a[3], b[3])
    if y1 <= y0 or x1 <= x0:
        return 0.0
    inter = (y1 - y0) * (x1 - x0)
    return inter / float((a[1] - a[0]) * (a[3] - a[2]) + (b[1] - b[0]) * (b[3] - b[2]) - inter)


def band_texts(short: Path, fps: float, band: tuple[int, int, int, int], out_dir: Path,
               min_frames: int = 3) -> list[tuple[int, int, Path]]:
    """5 Dec ("Actors who refused to come back for the sequel": each part ends with a name card -- "Keaton (hated
    the new Batman style)" -- the copy did not have): every white text with a dark outline on the Short's picture
    band, as (first frame, last frame, a transparent 1080x1920 PNG of its letters and outline cut out of the Short).
    One text = one line whose letters stay the same over a run of frames (a caption that changes its words is the
    next text). Bright spots of the picture are left out: a letter has its dark outline all round."""
    import subprocess
    from scipy import ndimage
    from . import compilation as C
    x0, y0, x1, y1 = band
    sc = 2                                           # looked for at half size (540x960), cut out at full size
    w, h = (x1 - x0) // sc, (y1 - y0) // sc
    proc = subprocess.Popen(["ffmpeg", "-v", "error", "-i", str(short), "-vf",
                             f"scale={W // sc}:{H // sc}:flags=area,crop={w}:{h}:{x0 // sc}:{y0 // sc}",
                             "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                            stdout=subprocess.PIPE)
    active: list[dict] = []
    runs: list[dict] = []
    i = 0
    try:
        while True:
            buf = proc.stdout.read(w * h * 3)
            if len(buf) < w * h * 3:
                break
            a = np.frombuffer(buf, np.uint8).reshape(h, w, 3)
            m = outlined_fast(a.min(axis=2) > TEXT_WHITE, a.mean(axis=2), ring=2)
            seen = []
            for bb in _blobs(m, min_px=15):
                sub = m[bb[0]:bb[1], bb[2]:bb[3]]
                hit = None
                for r in active:
                    if _box_iou(r["box"], bb) >= 0.7:
                        rb = r["box"]
                        uy0, uy1, ux0, ux1 = min(rb[0], bb[0]), max(rb[1], bb[1]), min(rb[2], bb[2]), max(rb[3], bb[3])
                        p = np.zeros((uy1 - uy0, ux1 - ux0), bool)
                        q = p.copy()
                        p[rb[0] - uy0:rb[1] - uy0, rb[2] - ux0:rb[3] - ux0] = r["mask"]
                        q[bb[0] - uy0:bb[1] - uy0, bb[2] - ux0:bb[3] - ux0] = sub
                        if (p & q).sum() / max(1, (p | q).sum()) >= 0.6:
                            hit = r
                            break
                if hit is not None:
                    hit["e"] = i
                    seen.append(id(hit))
                else:
                    r = {"s": i, "e": i, "box": bb, "mask": sub.copy()}
                    active.append(r)
                    seen.append(id(r))
            for r in [r for r in active if id(r) not in seen]:
                active.remove(r)
                runs.append(r)
            i += 1
    finally:
        proc.stdout.close()
        proc.wait()
    runs += active
    # a text is on screen for 0.1 s at least (shorter runs: specks of an old-film texture, a flash)
    runs = [r for r in runs if r["e"] - r["s"] + 1 >= max(min_frames, int(round(fps * 0.1)))]
    runs.sort(key=lambda r: (r["s"], r["box"][0]))
    pad = TEXT_RING + 6
    want: dict[int, list[int]] = {}
    for k, r in enumerate(runs):
        by0, by1, bx0, bx1 = [v * sc for v in r["box"]]
        r["crop"] = (max(0, y0 + by0 - pad), min(H, y0 + by1 + pad), max(0, x0 + bx0 - pad), min(W, x0 + bx1 + pad))
        r["crops"] = []
        for f in sorted({r["s"] + (r["e"] - r["s"]) * q // 4 for q in range(5)}):
            want.setdefault(f, []).append(k)
    if want:                                         # the frames needed, in ONE pass (not a seek per frame)
        proc = subprocess.Popen(["ffmpeg", "-v", "error", "-i", str(short), "-vf", f"scale={W}:{H}:flags=lanczos",
                                 "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                                stdout=subprocess.PIPE)
        try:
            last, i = max(want), 0
            while i <= last:
                buf = proc.stdout.read(W * H * 3)
                if len(buf) < W * H * 3:
                    break
                if i in want:
                    a = np.frombuffer(buf, np.uint8).reshape(H, W, 3)
                    for k in want[i]:
                        cy0, cy1, cx0, cx1 = runs[k]["crop"]
                        runs[k]["crops"].append(a[cy0:cy1, cx0:cx1].copy())
                i += 1
        finally:
            proc.kill()
            proc.wait()
    out: list[tuple[int, int, Path]] = []
    texts_read: list[tuple[int, int, str]] = []
    out_dir.mkdir(parents=True, exist_ok=True)
    for k, r in enumerate(runs):
        if not r["crops"]:
            continue
        cy0, cy1, cx0, cx1 = r["crop"]
        stack = np.stack(r["crops"]).astype(np.int16)
        most = (len(stack) + 1) // 2                 # white / dark in MOST of the frames (an old-film texture's
        letters = (stack.min(axis=3) > TEXT_WHITE).sum(axis=0) >= most        # specks cross the letters too)
        letters = outlined_fast(letters, np.median(stack, axis=0).mean(axis=2), ring=3)
        if not letters.any():
            continue
        clean = np.pad(np.where(letters, 0, 255).astype(np.uint8), 16, constant_values=255)
        clean = np.repeat(clean.repeat(2, axis=0).repeat(2, axis=1)[..., None], 3, axis=2)
        read, _items = C.ocr_text(np.ascontiguousarray(clean))
        if len(re.findall(r"[A-Za-z0-9]", read)) < 2:
            continue                                 # a bright edge of the picture, not letters
        r["text"] = read
        dark = (stack.mean(axis=3) < TEXT_DARK).sum(axis=0) >= most
        ring = ndimage.binary_dilation(letters, iterations=TEXT_RING) & ~letters & dark
        alpha = (letters | ring).astype(np.float32)
        alpha = np.maximum(alpha, ndimage.uniform_filter(alpha, 3) * 0.6)        # a soft 1 px edge
        rgba = np.zeros((H, W, 4), np.uint8)
        rgba[cy0:cy1, cx0:cx1, :3] = np.median(stack, axis=0).astype(np.uint8)
        rgba[cy0:cy1, cx0:cx1, 3] = np.clip(alpha * 255, 0, 255).astype(np.uint8)
        png = out_dir / f"text_{len(out) + 1:03d}.png"
        Image.fromarray(rgba, "RGBA").save(png)
        out.append((r["s"], r["e"], png))
        texts_read.append((r["s"], r["e"], read))
    band_texts.read = texts_read                     # (what each one says: the report)
    return out


def tracks_for(items: list[tuple[int, int, Path]]) -> list[list[tuple[int, int, Path]]]:
    """Texts shown at the same time go on different tracks (a caption under a name card)."""
    tracks: list[list[tuple[int, int, Path]]] = []
    for it in sorted(items, key=lambda t: t[0]):
        for tr in tracks:
            if tr[-1][1] < it[0]:
                tr.append(it)
                break
        else:
            tracks.append([it])
    return tracks
