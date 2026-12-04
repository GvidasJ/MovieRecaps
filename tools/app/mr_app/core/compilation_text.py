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
