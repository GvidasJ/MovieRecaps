"""Compilation: is the copy 1:1? (4 Dec 2026) -- the render of the built project against the competitor, frame by
frame (the owner: "every frame shows the same source frame; every cut on the same frame; every caption has the same
words and appears / disappears within 1 frame and looks the same ... headline and titles look the same").

For every frame i of the competitor (its own rate) the copy's frame shown at the middle of that frame's time is taken
(the copy is 60 fps). Both at 540x960:

* picture -- inside the picture band, without the caption rows: the copy's frame must be closer to competitor frame i
  than to i-1 and i+1 (when those differ), and close in absolute terms (ZNCC >= PICTURE_MIN);
* cuts -- the same shot detector on both: every cut on the same frame;
* headline / titles -- the mean difference of the areas above / under the band (0-255) <= TEXT_MAX;
* captions -- the white letters in the caption rows: on the same frames in both (a caption may start or end 1 frame
  apart), their overlap (IoU) on the frames both show one >= CAPTION_IOU;
* sound -- the copy's sound envelope against the competitor's: the best offset (ms) and how alike they are.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np

from . import compilation as C

CW, CH = 540, 960
PICTURE_MIN = 0.90
TEXT_MAX = 6.0
CAPTION_IOU = 0.6


def frames(path: Path, fps: float | None = None, gray: bool = False) -> np.ndarray:
    vf = f"scale={CW}:{CH}:flags=area" + (f",fps={fps}" if fps else "")
    pix, ch = ("gray", 1) if gray else ("rgb24", 3)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", vf, "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", pix, "-"],
                         capture_output=True, timeout=3600).stdout
    a = np.frombuffer(raw, np.uint8)
    return a.reshape(-1, CH, CW) if ch == 1 else a.reshape(-1, CH, CW, 3)


def zncc(a: np.ndarray, b: np.ndarray) -> float:
    a = a.astype(np.float32).ravel()
    b = b.astype(np.float32).ravel()
    a -= a.mean()
    b -= b.mean()
    d = np.sqrt((a * a).sum() * (b * b).sum())
    return float((a * b).sum() / d) if d > 0 else 1.0


def envelope(path: Path, rate: int = 50) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", "8000", "-f", "f32le", "-"],
                         capture_output=True, timeout=3600).stdout
    s = np.frombuffer(raw, np.float32)
    n = 8000 // rate
    s = s[:len(s) // n * n].reshape(-1, n)
    return np.sqrt((s * s).mean(axis=1) + 1e-12)


def check(competitor: Path, copy: Path, lay: C.Layout, caption_rows: tuple[int, int] | None = None,
          out: Path | None = None) -> dict:
    fps = lay.fps
    comp = frames(competitor)
    mine60 = frames(copy)
    n = min(len(comp), int(len(mine60) / 60 * fps))
    idx = [min(len(mine60) - 1, int((i + 0.5) / fps * 60)) for i in range(n)]
    mine = mine60[idx]
    comp = comp[:n]
    s = CW / lay.width
    bx0, by0, bx1, by1 = [int(round(v * s)) for v in lay.box]
    cap = caption_rows and (int(caption_rows[0] * CH / 1920), int(caption_rows[1] * CH / 1920))
    g_c = comp.astype(np.float32).mean(axis=3)
    g_m = mine.astype(np.float32).mean(axis=3)

    def pic(a):
        p = a[by0:by1, bx0:bx1]
        if cap:
            keep = np.ones(p.shape[0], bool)
            keep[max(0, cap[0] - by0):max(0, cap[1] - by0)] = False
            p = p[keep]
        return p[::2, ::2]

    rep = {"frames": n, "fps": fps, "picture_bad": [], "cuts": {}, "headline": {}, "titles": {}, "captions": {},
           "sound": {}}
    zs = []
    for i in range(n):
        z = zncc(pic(g_c[i]), pic(g_m[i]))
        zs.append(z)
        nb = [zncc(pic(g_c[j]), pic(g_m[i])) for j in (i - 1, i + 1) if 0 <= j < n
              and zncc(pic(g_c[j]), pic(g_c[i])) < 0.999]
        if z < PICTURE_MIN or (nb and max(nb) > z + 0.002):
            rep["picture_bad"].append([i, round(z, 4), round(max(nb), 4) if nb else None])
    rep["picture_zncc_min"] = round(float(min(zs)), 4) if zs else None
    rep["picture_zncc_mean"] = round(float(np.mean(zs)), 4) if zs else None
    # cuts
    gb_c = g_c.astype(np.uint8)[:, ::2, ::2]
    gb_m = g_m.astype(np.uint8)[:, ::2, ::2]
    band = (by0 // 2 + 2, by1 // 2 - 2)
    sc, sm = C.find_shots(gb_c, band), C.find_shots(gb_m, band)
    rep["cuts"] = {"competitor": sc, "copy": sm, "missing": [c for c in sc if c not in sm],
                   "extra": [c for c in sm if c not in sc]}
    # headline (above the band) and titles (under it)
    for key, (y0, y1) in (("headline", (0, by0)), ("titles", (by1, CH))):
        d = np.abs(comp[:, y0:y1].astype(np.float32) - mine[:, y0:y1].astype(np.float32)).mean(axis=(1, 2, 3))
        bad = [int(i) for i in np.where(d > TEXT_MAX)[0]]
        rep[key] = {"mean_diff": round(float(d.mean()), 3), "max_diff": round(float(d.max()), 3), "bad_frames": bad}
    # captions
    if cap:
        def wm(a):
            # the caption's letters only: white AND ringed by their dark outline (4 Dec: a white coat behind the
            # caption counted as letters in both videos and pulled the overlap down)
            from . import compilation_text as T
            z = a[:, cap[0]:cap[1], bx0:bx1]
            m = z.min(axis=3) > 200
            return np.stack([T.outlined(m[i], z[i], ring=2) for i in range(len(m))])
        mc, mm = wm(comp), wm(mine)
        on_c = mc.sum(axis=(1, 2)) > 40
        on_m = mm.sum(axis=(1, 2)) > 40
        diff = [i for i in range(n) if on_c[i] != on_m[i]]
        # a start / end 1 frame apart is allowed
        late = [i for i in diff if not ((i > 0 and on_c[i - 1] != on_c[i]) or (i + 1 < n and on_c[i + 1] != on_c[i])
                                        or (i > 0 and on_m[i - 1] != on_m[i]) or (i + 1 < n and on_m[i + 1] != on_m[i]))]
        both = [i for i in range(n) if on_c[i] and on_m[i]]
        ious = [float(np.logical_and(mc[i], mm[i]).sum() / max(1, np.logical_or(mc[i], mm[i]).sum())) for i in both]
        low = [i for i, v in zip(both, ious) if v < CAPTION_IOU]
        rep["captions"] = {"frames_with_caption": int(on_c.sum()), "on_off_differs": diff, "beyond_1_frame": late,
                           "iou_mean": round(float(np.mean(ious)), 3) if ious else None, "iou_low_frames": low}
    # sound
    try:
        ec, em = envelope(competitor), envelope(copy)
        m = min(len(ec), len(em))
        best = (-2.0, 0)
        for off in range(-10, 11):                       # +-200 ms in 20 ms steps
            a = ec[max(0, off):m + min(0, off)]
            b = em[max(0, -off):m - max(0, off)]
            k = min(len(a), len(b))
            if k > 10:
                r = float(np.corrcoef(a[:k], b[:k])[0, 1])
                if r > best[0]:
                    best = (r, off)
        rep["sound"] = {"corr": round(best[0], 3), "offset_ms": best[1] * 20}
    except Exception as e:  # noqa: BLE001
        rep["sound"] = {"error": str(e)}
    rep["pass"] = {
        "picture": not rep["picture_bad"],
        "cuts": not rep["cuts"]["missing"] and not rep["cuts"]["extra"],
        "headline": not rep["headline"]["bad_frames"],
        "titles": not rep["titles"]["bad_frames"],
        "captions": bool(cap) and not rep["captions"]["beyond_1_frame"] and not rep["captions"]["iou_low_frames"],
        "sound": rep["sound"].get("corr", 0) > 0.9 and abs(rep["sound"].get("offset_ms", 99)) <= 20,
    }
    rep["all_pass"] = all(rep["pass"].values())
    # 5 Dec: every part on its own frames (a part still waiting for its movie file fails alone, the others can pass)
    rep["parts"] = []
    try:
        ec_all, em_all = envelope(competitor), envelope(copy)          # 50 a second
    except Exception:  # noqa: BLE001
        ec_all = em_all = None
    for p in lay.parts:
        snd = None
        if ec_all is not None:
            a50, b50 = int(p.first / fps * 50), int((p.last + 1) / fps * 50)
            best = (-2.0, 0)
            for off in range(-10, 11):
                a = ec_all[max(0, a50 + off):b50 + off]
                b = em_all[max(0, a50):b50]
                k = min(len(a), len(b))
                if k > 10 and a[:k].std() > 0 and b[:k].std() > 0:
                    r = float(np.corrcoef(a[:k], b[:k])[0, 1])
                    if r > best[0]:
                        best = (r, off)
            snd = {"corr": round(best[0], 3), "offset_ms": best[1] * 20}
        a, b = p.first, min(p.last, n - 1)
        inside = lambda xs, a=a, b=b: [x for x in xs if a <= x <= b]          # noqa: E731
        bad = inside([x[0] for x in rep["picture_bad"]])
        cm = inside([c for c in rep["cuts"]["missing"] if c != a])
        ce = inside([c for c in rep["cuts"]["extra"] if c != a])
        capb = inside(rep["captions"].get("beyond_1_frame") or []) + inside(rep["captions"].get("iou_low_frames") or [])
        hb = inside(rep["headline"]["bad_frames"])
        tb = inside(rep["titles"]["bad_frames"])
        rep["parts"].append({"index": p.index, "title": p.title, "frames": [a, b], "state": p.state,
                             "picture_bad": len(bad), "picture_bad_first": bad[:12], "cuts_missing": cm,
                             "cuts_extra": ce, "caption_bad": len(capb), "caption_bad_first": capb[:12],
                             "headline_bad": len(hb), "titles_bad": len(tb),
                             "zncc_mean": round(float(np.mean(zs[a:b + 1])), 4) if zs[a:b + 1] else None,
                             "sound": snd,
                             "pass": not (bad or cm or ce or capb or hb or tb)})
    if out:
        Path(out).write_text(json.dumps(rep, indent=1), encoding="utf-8")
    return rep
