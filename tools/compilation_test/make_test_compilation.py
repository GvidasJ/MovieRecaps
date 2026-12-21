"""4 Dec 2026: a test compilation made from RAW episodes already on this PC (the owner: "If some [movies] are not here,
build a test compilation yourself from RAWs already on this PC ... cut parts into one vertical video with captions, a
headline and per-scene titles").

It copies the layout of the Oscars Short (Pz1pGrAZU7g): black 1080x1920 canvas, a headline above the picture, the
picture as a wide band in the middle (each shot framed its own way: zoom and horizontal offset), white captions with
a black outline on the picture (the episode's real words, heard by Whisper, 1-4 words each), the scene's title under
the picture. 24 fps like the Short. What it made goes into ``truth.json`` next to the video (every shot's source
time and framing, every caption, the fonts): the checker never reads it, it is there to explain a difference.

    python make_test_compilation.py OUT_DIR
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "match_cuts"))
from match_cuts import no_window  # noqa: E402 - 21 Dec: every child process hidden

no_window.install()

W, H, FPS = 1080, 1920, 24
BAND_Y, BAND_H = 508, 924
HEADLINE = "Scenes that made us laugh the hardest"
FONTS = Path(r"C:\Windows\Fonts")
HEAD_FONT = FONTS / "BarlowCondensed-SemiBoldItalic.ttf"
CAP_FONT = FONTS / "Oswald-Medium.ttf"
P = Path(r"D:\Shared\Projects")
PARTS = [
    ("Atlanta", P / "2026-11-09_The Most Forgetful Action Hero of All Time" /
     "Atlanta (2016) - S03E08 - New Jazz (1080p AMZN WEB-DL x265 Silence).mp4",
     [(612.0, 4.5, 1.30, -60), (640.0, 4.0, 1.15, 90)]),
    ("Scrubs", P / "2026-11-12_The Fastest Confession In Scrubs" / "Scrubs S02E12 My New Old Friend  [1080p x265 10bit Joy].mp4",
     [(300.0, 4.0, 1.20, 0), (318.0, 4.5, 1.40, -120)]),
    ("Search Committee", P / "2026-11-12_The Most Awkward Lunch In The Office" /
     "The Office (US) (2005) - S07E25-E26 - Search Committee (1080p BluRay x265 Silence).mp4",
     [(905.0, 4.0, 1.10, 40), (931.0, 5.0, 1.25, -30)]),
]


def esc(t: str) -> str:
    return t.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\u2019").replace("%", "\\%")


def ff(p: Path) -> str:
    return str(p).replace("\\", "/").replace(":", "\\:")


def words(src: Path, t0: float, dur: float, model) -> list[tuple[float, float, str]]:
    import numpy as np                      # (faster-whisper's own file reading does not work with this PyAV)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t0}", "-t", f"{dur}", "-i", str(src), "-ac", "1",
                          "-ar", "16000", "-f", "f32le", "-"], capture_output=True, check=True).stdout
    segs, _ = model.transcribe(np.frombuffer(raw, np.float32), word_timestamps=True, language="en", vad_filter=False)
    out = []
    for s in segs:
        for w in s.words or []:
            if w.end > 0.05 and w.start < dur - 0.05:
                out.append((max(0.0, w.start), min(dur, w.end), w.word.strip()))
    return out


def group(ws, max_words=3):
    caps, cur = [], []
    for w in ws:
        cur.append(w)
        if len(cur) >= max_words or w[2].endswith((".", "?", "!", ",")):
            caps.append(cur)
            cur = []
    if cur:
        caps.append(cur)
    out = []
    for i, c in enumerate(caps):
        start = c[0][0]
        end = caps[i + 1][0][0] if i + 1 < len(caps) else c[-1][1] + 0.3
        text = " ".join(w[2] for w in c).strip(" ,.")
        if text:
            out.append((start, end, text))
    return out


def main() -> int:
    global OUT
    OUT = Path(sys.argv[1])
    OUT.mkdir(parents=True, exist_ok=True)
    from faster_whisper import WhisperModel
    model = WhisperModel("small", device="cpu", compute_type="int8")
    truth = {"headline": HEADLINE, "fonts": {"headline": HEAD_FONT.name, "captions": CAP_FONT.name},
             "band": [0, BAND_Y, W, BAND_Y + BAND_H], "fps": FPS, "shots": [], "captions": [], "parts": []}
    segs = []
    t_out = 0.0
    k = 0
    for title, src, shots in PARTS:
        part_start = t_out
        for (t0, dur, zoom, dx) in shots:
            nfr = round(dur * FPS)
            dur = nfr / FPS
            sw = round(W * zoom / 2) * 2
            sh = round(BAND_H * zoom / 2) * 2
            # the picture: scaled to cover the band (16:9 source -> height sh), cropped to the band, offset dx
            caps = group(words(src, t0, dur, model))
            vf = [f"scale=-2:{sh}", f"crop={W}:{BAND_H}:(iw-{W})/2+{dx}:(ih-{BAND_H})/2",
                  f"pad={W}:{H}:0:{BAND_Y}:black", "setsar=1", f"fps={FPS}",
                  f"drawtext=fontfile='{ff(HEAD_FONT)}':text='{esc(HEADLINE)}':fontsize=64:fontcolor=white:"
                  f"x=(w-text_w)/2:y={BAND_Y - 110}",
                  f"drawtext=fontfile='{ff(HEAD_FONT)}':text='{esc(title)}':fontsize=56:fontcolor=white:"
                  f"x=(w-text_w)/2:y={BAND_Y + BAND_H + 34}"]
            for (a, b, text) in caps:
                vf.append(f"drawtext=fontfile='{ff(CAP_FONT)}':text='{esc(text)}':fontsize=58:fontcolor=white:"
                          f"borderw=4:bordercolor=black:x=(w-text_w)/2:y={BAND_Y + BAND_H - 200}:"
                          f"enable='between(t,{a:.3f},{b - 0.001:.3f})'")
                truth["captions"].append([round(t_out + a, 3), round(t_out + b, 3), text])
            seg = OUT / f"_shot{k:02d}.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t0}", "-i", str(src), "-frames:v", str(nfr),
                            "-t", f"{dur}", "-vf", ",".join(vf), "-map", "0:v:0", "-map", "0:a:0", "-ac", "2",
                            "-ar", "48000", "-c:v", "libx264", "-crf", "12", "-preset", "medium",
                            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(seg)], check=True)
            truth["shots"].append({"part": title, "source": str(src), "source_start": t0, "frames": nfr,
                                   "zoom": zoom, "dx": dx, "start": round(t_out, 4)})
            segs.append(seg)
            t_out += dur
            k += 1
        truth["parts"].append({"title": title, "start": round(part_start, 4), "end": round(t_out, 4),
                               "movie": str(src)})
    lst = OUT / "_list.txt"
    lst.write_text("".join(f"file '{s.as_posix()}'\n" for s in segs), encoding="utf-8")
    final = OUT / "Test compilation - scenes that made us laugh.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy",
                    str(final)], check=True)
    for s in segs + [lst, OUT / "_seg.wav"]:
        s.unlink(missing_ok=True)
    (OUT / "truth.json").write_text(json.dumps(truth, indent=1), encoding="utf-8")
    print(final, f"{t_out:.2f} s", len(truth["captions"]), "captions")
    return 0


if __name__ == "__main__":
    sys.exit(main())
