"""Command line: ``python -m match_cuts --competitor X --raw Y --out Z [--layout match|fill|source]
[--comp-size WxH|competitor] [--fps competitor|source] [--work DIR] [--workers N] [--force-conform]
[--ae-time-mode auto|stretch|remap|frames] [--audio-sync raw|competitor] [-v]`` (DESIGN.md §5 cli.py, prompt Configuration).

Input auto-detection: if the defaults do not exist, ``./input`` (or --input-dir) is scanned for exactly two
videos and pairing.py decides (night 11: names win over length -- raw* is the RAW, comp* / competitor* the
competitor; else the longer one when the lengths are more than 20 % apart; else a portrait one next to a landscape
one is the competitor). Undecided inputs stop with the question instead of guessing ("name the RAW raw.mp4").
Explicit arguments that look reversed (the portrait file, failing that the shorter one, is the competitor) are
swapped with a warning when --force-inputs lets them run.

Prints the overall headline ('PASS', 'PASS (criterion 6 not verified: <reason>)' or 'FAIL'), one line
per acceptance criterion c1..c6 (+ determinism and deliverables), the output paths and the warnings.
Exit code (DESIGN §7 D5): 0 = every criterion passed (or passed with explained exceptions) and no check
failed; 1 = something failed; 2 = run error; 3 = nothing failed but a criterion could not be verified
(not_available, e.g. criterion 6 without Node.js / After Effects).
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import subprocess
import sys
import traceback
from fractions import Fraction
from pathlib import Path
from typing import Sequence

from . import __version__
from .common import ffprobe_bin
from . import run_folders
from .config import Config

PAUSED_FILE = "paused.json"     # night 15: the app paused this run (extras/); --resume goes on with it

DEFAULTS = {  # the prompt's Configuration block
    "competitor": "./input/competitor.mp4",
    "raw": "./input/raw.mp4",
    "out": "./output",
    "work": "./work",
    "layout": "match",
    "comp_size": "competitor",
    "fps": "competitor",
}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".mts", ".m2ts", ".ts", ".flv", ".wmv"}
CRITERIA_LABELS = [
    ("c1_coverage", "c1 coverage"),
    ("c2_cuts", "c2 frame-exact cuts"),
    ("c3_source_frames", "c3 frame-exact source frames"),
    ("c4_speed_framing", "c4 speed / framing"),
    ("c5_audio", "c5 audio"),
    ("c6_after_effects", "c6 After Effects"),
]
STATUS_TEXT = {"pass": "PASS", "fail": "FAIL", "pass_with_exceptions": "PASS*", "not_available": "N/A"}


class InputError(ValueError):
    """Inputs are missing or genuinely ambiguous (the user has to decide)."""


def _comp_size(value: str) -> str:
    v = value.strip()
    if v.lower() == "competitor":
        return "competitor"
    m = re.fullmatch(r"(\d+)[xX](\d+)", v)
    if not m or not (4 <= int(m.group(1)) <= 30000 and 4 <= int(m.group(2)) <= 30000):
        raise argparse.ArgumentTypeError(f"--comp-size must be WxH (e.g. 1080x1920) or 'competitor', got {value!r}")
    return f"{int(m.group(1))}x{int(m.group(2))}"


def _workers(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"--workers must be an integer, got {value!r}") from None
    if n < 0:
        raise argparse.ArgumentTypeError("--workers must be >= 0 (0 = all CPUs)")
    return n


def _min_move(value: str) -> float:
    try:
        v = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"--min-move must be a number of pixels, got {value!r}") from None
    if v < 0 or v != v:
        raise argparse.ArgumentTypeError("--min-move must be >= 0")
    return v


def _seconds_arg(name: str):
    def parse(value: str) -> float:
        try:
            v = float(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} must be a number of seconds, got {value!r}") from None
        if v < 0 or v != v:
            raise argparse.ArgumentTypeError(f"{name} must be >= 0")
        return v
    return parse


def _speed_arg(value: str) -> float:
    try:
        v = float(str(value).strip().rstrip("%").strip())
    except ValueError:
        raise argparse.ArgumentTypeError(f"--speed must be a percentage (e.g. 125), got {value!r}") from None
    if not (10.0 <= v <= 1000.0) or v != v:
        raise argparse.ArgumentTypeError("--speed must be between 10 and 1000 (percent)")
    return v


SEQUENCE_RATES = {"23.976": "24000/1001", "23.98": "24000/1001", "24": "24", "25": "25", "29.97": "30000/1001",
                  "30": "30", "50": "50", "59.94": "60000/1001", "60": "60"}


def _seq_fps_arg(value: str) -> str:
    """--sequence-fps: "raw", or one of Premiere's normal rates (as a fraction string)."""
    v = str(value).strip().lower()
    if v == "raw":
        return v
    if v in SEQUENCE_RATES:
        return SEQUENCE_RATES[v]
    if v in SEQUENCE_RATES.values():
        return v
    raise argparse.ArgumentTypeError(f"--sequence-fps must be raw or one of {', '.join(list(SEQUENCE_RATES)[:1] + list(SEQUENCE_RATES)[2:])}, "
                                     f"got {value!r}")


def _db_arg(value: str) -> float:
    try:
        v = float(str(value).lower().removesuffix("db"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"--silence-db must be a number of dB, got {value!r}") from None
    if v > 0 or v != v:
        raise argparse.ArgumentTypeError("--silence-db must be <= 0 (dB below the speech level)")
    return v


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="match_cuts",
        description="Rebuild a competitor's short-form edit frame-exactly from its RAW source and export an "
                    "After Effects project (build_ae_project.jsx), cutlist.json/csv, FCP7 XML, EDL, a preview "
                    "render, compare.mp4 and a verification report.",
        epilog="Exit code: 0 = every acceptance criterion passed (or passed with explained exceptions) and "
               "every deliverable was produced, 1 = something failed, 2 = run error, 3 = nothing failed but a "
               "criterion could not be verified here (e.g. criterion 6 without Node.js / After Effects). "
               "Restyle the captions of a saved Premiere project: python -m match_cuts restyle PROJECT.prproj. "
               "See tools/match_cuts/README.md.")
    p.add_argument("--competitor", default=None, metavar="X",
                   help=f"the finished edit (default {DEFAULTS['competitor']}; auto-detected in --input-dir)")
    p.add_argument("--raw", default=None, metavar="Y",
                   help=f"the RAW source video (default {DEFAULTS['raw']}; auto-detected in --input-dir)")
    p.add_argument("--out", default=DEFAULTS["out"], metavar="Z",
                   help=f"output folder (default {DEFAULTS['out']}): each run gets its own numbered folder in it (001, "
                        "002, ...) with 1_edit.xml, 2_captions.srt and everything else in extras/")
    p.add_argument("--run-dir", default=None, metavar="DIR",
                   help="this exact folder as the run folder (created; must not hold a run yet) instead of the next "
                        "numbered one in --out (batch: one named after each video)")
    p.add_argument("--resume", action="store_true",
                   help="with --run-dir: go on with the run paused there (its extras/paused.json; the app's Pause) -- "
                        "the stages it finished come from the caches in seconds, the run goes on from where it was")
    p.add_argument("--layout", default=DEFAULTS["layout"], choices=["match", "fill", "source"],
                   help="match = recreate the competitor layout (box, corners, background, per-shot framing); "
                        "fill = full-screen 9:16 keeping the per-shot framing; source = cuts only at RAW size "
                        "(default match)")
    p.add_argument("--comp-size", default=DEFAULTS["comp_size"], type=_comp_size, metavar="WxH|competitor",
                   help="AE comp size: 'competitor' (same pixels as the competitor) or e.g. 1080x1920 "
                        "(match layout: same aspect only)")
    p.add_argument("--fps", default=DEFAULTS["fps"], choices=["competitor", "source"],
                   help="AE comp frame rate: competitor (exact cut timing) or source (cuts rounded to the "
                        "nearest RAW frame; max error reported)")
    p.add_argument("--work", default=DEFAULTS["work"], metavar="DIR",
                   help=f"cache / intermediate folder (default {DEFAULTS['work']})")
    p.add_argument("--workers", default=0, type=_workers, metavar="N", help="worker processes (0 = all CPUs)")
    p.add_argument("--force-conform", action="store_true",
                   help="transcode RAW to an AE-safe copy even when it is already AE-safe")
    p.add_argument("--ae-time-mode", default="auto", choices=["auto", "stretch", "remap", "frames"],
                   help="how AE layers are timed: auto (stretch, per-layer frame-exact fallback), stretch, "
                        "remap (time remapping), frames (per-frame HOLD remap keys; immune to AE time rounding)")
    p.add_argument("--audio-sync", default="raw", choices=["raw", "competitor"],
                   help="export audio: raw = keep RAW's own lip-sync (audio-only layers only for genuine J/L cuts; "
                        "default), competitor = reproduce the competitor's measured A/V offset sample-accurately "
                        "(every segment's audio on an audio-only layer with shifted source time)")
    p.add_argument("--input-dir", default="./input", metavar="DIR",
                   help="folder scanned for the two videos when --competitor/--raw are not given and the "
                        "default names do not exist (default ./input)")
    p.add_argument("--seed", default=None, type=int, help="random seed (RANSAC / FLANN); default from config")
    p.add_argument("--fast", action="store_true",
                   help="a quick run: the RAW index samples the RAW (10 frames a second) instead of holding every "
                        "frame, every 3rd competitor frame is searched instead of every one, no full-resolution "
                        "re-check, cut placement, framing or check, and the faster speech model for the speech-safe "
                        "cuts. Default: the most thorough matching")
    p.add_argument("--compare-fast", action="store_true",
                   help="a thorough run also makes the analysis a --fast run would make of the same video (from the "
                        "same caches, a few minutes more) and the end summary says what the thoroughness changed "
                        "against it (check-all does this for every video)")
    p.add_argument("--check-determinism", action="store_true",
                   help="check 9.7 also re-runs the cut decisions from the caches and compares the cut list byte for "
                        "byte (as long as the segments stage again; check-all does this for every video). Without it "
                        "9.7 compares the run with the previous run of the same inputs and settings")
    p.add_argument("--premiere", action="store_true",
                   help="Premiere Pro only: no After Effects export or checks; 1_edit.xml is a 1080x1920 sequence "
                        "at exactly 60.00 fps (every competitor frame = 2 frames; 48 for 24 fps, 50 for 25, 59.94 "
                        "for 29.97), RAW audio on A1 (every clip at 0 dB), your template (templates/default.png) on V2. "
                        "Every clip holds ONE fixed Position / Scale (no keyframes, rotation 0): the competitor's framing "
                        "that fills the template's box (--no-frame: the window x 42-1039, y 555-1591). The competitor's "
                        "cut points and ending are kept and the clear pauses inside its takes are cut out (--keep-silence: "
                        "none; --remove-silence: every silence). B-roll follows the audio: every NOT-IN-RAW / "
                        "B-roll / uncertain spot shows the RAW video of the audio playing there, else the previous RAW "
                        "clip keeps playing; a marker on each replaced spot. Competitor captions: their on-screen timing, "
                        "the spoken words. The framing changes only where the competitor's moves --min-move px or more")
    p.add_argument("--keep-speed", action="store_true",
                   help="the default now (kept so old command lines work): every clip of 1_edit.xml is made at 100 %% "
                        "speed, whatever the competitor's speed -- the same moments of the RAW in the same order (a "
                        "clip the competitor sped up to 125 %% lasts 1.25 x as long); see --speed")
    p.add_argument("--speed", type=_speed_arg, default=100.0, metavar="PERCENT",
                   help="--premiere: the whole edit plays at this speed in Premiere (e.g. 125), whatever speed the "
                        "competitor used: the edit is made at 100 %% (cuts off speech, silences and repeats out, the "
                        "captions transcribed), then every clip of 1_edit.xml plays PERCENT %% fast and every cut and "
                        "caption moves with it (default 100; batch: a speed.txt in a video's folder)")
    p.add_argument("--sequence-fps", default="raw", type=_seq_fps_arg, metavar="RATE",
                   help="--premiere: the frame rate of 1_edit.xml's sequence (and 2_captions.srt): raw = the RAW's own "
                        "rate (default; a rate Premiere does not use -- or a variable one -- the nearest of 23.976, 24, "
                        "25, 29.97, 30, 50, 59.94, 60), or one of those (60 = the sequence as before night 7)")
    p.add_argument("--frame", default=None, metavar="PNG",
                   help="--premiere: your channel's overlay, a PNG with a TRANSPARENT hole where the video goes "
                        "(header and headline around it): the video fills the hole completely (cropped as needed, "
                        "centred on the person speaking), the PNG goes on V2 over it for the whole edit, 1_edit.xml is "
                        "made for a sequence of the PNG's own size (--frame-size), the captions stay inside the hole and "
                        "preview_recreation.mp4 is the edit seen through the frame. Default: templates/default.png of "
                        "this repository (your template) -- every run uses it unless --no-frame")
    p.add_argument("--no-frame", action="store_true",
                   help="--premiere: no frame -- the competitor's own layout (a 1080x1920 sequence, the template "
                        "window), as before night 4")
    p.add_argument("--mirror", action="store_true",
                   help="--premiere: keep the competitor's horizontal mirror (Flop) in 1_edit.xml. Default: the RAW the "
                        "right way round showing the same part of it, as in your finished edits of mirrored competitors")
    p.add_argument("--follow-speaker", action="store_true",
                   help="--premiere: move every clip whose framing does not show the person speaking onto them, as "
                        "before night 3 (an interview where the competitor shows the listener). Default: the "
                        "competitor's own framing is kept -- your finished 020 / 021 / laptop004 framed such clips back")
    p.add_argument("--watermark", default=None, metavar="PNG",
                   help="--premiere: your channel's watermark (night 10: assets\\channels\\<channel>\\watermark.png) on "
                        "its own track above the frame for the whole edit, as in your channel projects: Scale filling "
                        "the sequence (50 %% for a 2160x3840 PNG on the 1080x1920 sequence), Opacity 75 %%, Blend Mode "
                        "Overlay")
    p.add_argument("--watermark-opacity", type=float, default=75.0, help=argparse.SUPPRESS)
    p.add_argument("--frame-size", type=_comp_size, default=None, metavar="WxH",
                   help="--frame: the sequence size 1_edit.xml is made for (default: the PNG's own size -- 1080x1920 "
                        "for the default template, 2160x3840 for input/frame.png; the PNG is scaled to it)")
    p.add_argument("--no-scene-split", dest="no_scene_split", action="store_true",
                   help="--premiere: do not split V1 / A1 at the RAW's own shot changes (default: every RAW shot is its "
                        "own clip, like Premiere's Scene Edit Detection -- the pieces play on seamlessly; the splits "
                        "are not cuts: learn and check-all do not count them)")
    p.add_argument("--no-scene-cuts", dest="no_scene_split", action="store_true", help=argparse.SUPPRESS)  # old name
    p.add_argument("--audio-lines", action="store_true",
                   help="--premiere: let A1 play another moment's sound (an audio line), mute a cutaway or leave a "
                        "freeze silent where the competitor did (default: every picture plays its own sound at 0 dB)")
    p.add_argument("--min-clip", type=int, default=10, metavar="FRAMES",
                   help="--premiere: a V1 clip shorter than this many sequence frames is joined into its neighbour "
                        "(no mini cuts; a cut on a RAW shot change stays; default 10, 0 = off)")
    p.add_argument("--remove-silence", action="store_true",
                   help="--premiere: cut out every silence of the RAW audio under my clips, move every cut off speech "
                        "and end the edit after its last word (the default until night 4). Default: the competitor's "
                        "cut points are kept, the edit ends on the competitor's last RAW moment, and only the clear "
                        "pauses inside its takes are cut (0.15 s of real silence or more between words, 0.05 s kept "
                        "after a word and 0.03 s before the next, at least 0.1 s cut; night 6)")
    p.add_argument("--keep-silence", action="store_true",
                   help="keep every pause: no pause is cut (by default a run with a competitor cuts the clear "
                        "pauses inside the competitor's takes; without --competitor the RAW alone is cut at its "
                        "silences unless this is given)")
    p.add_argument("--silence-db", type=_db_arg, default=None, metavar="DB",
                   help="silence = the short-window loudness (50 ms RMS) this many dB below the edit's speech level "
                        "(the loudness of its loudest 5%% of windows); default: set for each video from its speech "
                        "level and its background noise")
    p.add_argument("--min-silence", type=_seconds_arg("--min-silence"), default=0.3, metavar="S",
                   help="--remove-silence: cut only silences longer than this, in the gaps between words (seconds, "
                        "default 0.3; the default's pause cuts: 0.15)")
    p.add_argument("--pad-before", type=_seconds_arg("--pad-before"), default=0.03, metavar="S",
                   help="a clip starts this long before its first word, and a removed silence keeps this much before "
                        "the word that follows it (seconds, default 0.03)")
    p.add_argument("--pad-after", type=_seconds_arg("--pad-after"), default=0.05, metavar="S",
                   help="a clip ends this long after its last word has finished, and a removed silence keeps this much "
                        "after the word before it (seconds, default 0.05)")
    p.add_argument("--allow-repeats", action="store_true",
                   help="--premiere: keep a RAW moment over 0.5 s that plays twice in my edit (default: the copy out of "
                        "chronological order, else the later one, is cut out; a stutter at a cut is trimmed either way)")
    p.add_argument("--min-move", type=_min_move, default=250.0, metavar="PX",
                   help="--premiere: change a clip's framing only when the competitor's framing moves this many px or "
                        "more in the 1080x1920 sequence (the biggest movement of the picture's centre or edges, so zooms "
                        "count); below it the clip keeps the previous clip's framing exactly, and neighbouring pieces of "
                        "one continuous RAW take that end up with the same framing become one clip (default 250; 0 = "
                        "every clip its own framing)")
    p.add_argument("--no-broll", action="store_true",
                   help="where the competitor cuts away (B-roll from the RAW or not in it) while the RAW audio keeps "
                        "playing, the export shows the RAW video that matches the audio instead (the main clip plays "
                        "through); cutaways over music / voice-over stay as they are. Changes 1_edit.xml, the "
                        "EDL and cutlist.csv; report.md lists every replaced and kept cutaway")
    p.add_argument("--captions", default="auto", choices=["auto", "competitor", "voice"],
                   help="2_captions.srt (60 fps sequence): auto = the competitor's burned-in captions when it has "
                        "them (OCR: its timing and splits, my text rules), else made from the voice-over by "
                        "caption-generator-prompt.md; competitor / voice force one mode; both end with the prompt's "
                        "hard rules (acronyms: caption_allowlist.txt)")
    p.add_argument("--voiceover", default=None, metavar="FILE",
                   help="caption this narration (audio or video file, starting at the sequence start) instead of the "
                        "cut edit's audio")
    p.add_argument("--caption-model", default="large-v3", metavar="NAME",
                   help="speech model for the transcription, on the GPU when there is one (default large-v3: OpenAI "
                        "Whisper large-v3, the most accurate on the answer-key videos; also large-v3-turbo, medium.en, "
                        "small.en (the earlier default, also the fallback when the default cannot run), "
                        "parakeet-tdt-0.6b-v2 / -v3, canary-qwen-2.5b, cohere-transcribe; downloaded once on first "
                        "use). Word timings come from forced alignment")
    p.add_argument("--caption-check-model", default="large-v3-turbo", metavar="NAME",
                   help="the second speech model: where it hears a word differently from --caption-model, the word "
                        "is rechecked from the RAW (and against the competitor's caption) and listed if still unclear "
                        "(default large-v3-turbo, the second most accurate; none = off)")
    p.add_argument("--no-action-captions", action="store_true",
                   help="keep every *...* placeholder (default: each filled with a suggested action in your style -- "
                        "a vision model looks at the frames there; listed as suggestions to check)")
    p.add_argument("--action-model", default="local", metavar="NAME",
                   help="the model of the action suggestions: local (Qwen3-VL-2B on this computer's GPU, the "
                        "default), big (Qwen3-VL-4B: twice the memory), none, or a Hugging Face model id")
    p.add_argument("--caption-recheck-model", default="large-v3", metavar="NAME",
                   help="words the transcription is unsure of (low confidence, music / noise under them, cut at an "
                        "edit point, heard otherwise by --caption-check-model) are transcribed again from the RAW with "
                        "this model, the whole sentence around them (default large-v3; none = off)")
    p.add_argument("--no-ae", action="store_true",
                   help="do not open After Effects automatically (run output/build_ae_project.jsx yourself)")
    p.add_argument("--ae-timeout", default=600.0, type=float, metavar="SECONDS",
                   help="how long to wait for After Effects to save recreated_edit.aep (default 600)")
    p.add_argument("--skip-preview", action="store_true", help="do not render preview_recreation.mp4")
    p.add_argument("--skip-compare", action="store_true", help="do not render compare.mp4")
    p.add_argument("--no-swap", action="store_true",
                   help="never swap --competitor/--raw even if they look reversed")
    p.add_argument("--quick-checks", action="store_true", help=argparse.SUPPRESS)   # check-all: no AE recreation checks
    p.add_argument("--no-recreation-checks", action="store_true",
                   help="18 Nov: do not run the frame-by-frame checks of the After Effects recreation (the movement "
                        "between frames, the cuts, the framing of each frame, the check video, the audio, speed and "
                        "framing). They only fill report.md -- a Premiere run's PASS / OK with a note / FAIL and its "
                        "notes come from the checks of 1_edit.xml, which always run. On a 46 s Short with 244 "
                        "segments they took 13 minutes on the laptop")
    p.add_argument("--raw-stretch", default="auto", metavar="auto|off|W:H",
                   help="night 15: a competitor that shows the RAW stretched sideways (a 4:3 episode pulled out to 16:9) -- auto: found from a few frames where the sound placed it; off: never; W:H (e.g. 4:3): the RAW's pixels that many times wider")
    p.add_argument("--music", default="", metavar="FILE",
                   help="night 15: a song on A2 of 1_edit.xml (after the edit is checked; A1 untouched) -- SceneProof")
    p.add_argument("--music-start", type=float, default=0.0, metavar="S", help="the song from this far in (s)")
    p.add_argument("--music-split", type=float, default=0.0, metavar="S",
                   help="cut the song there (sequence s): each piece at its own level (--music-gains)")
    p.add_argument("--music-gains", default="0", metavar="DB,DB", help="the levels before / after the cut, e.g. 5,-1")
    p.add_argument("--music-volume", type=float, default=None, metavar="DB",
                   help="day 16: your song Volume Level (SceneProof 8.5), added to each piece's --music-gains "
                        "(+13.5 / +7.5 dB); the Hard Limiter + Amplify: the preset 'CorrectVolume' (assets/premiere; Open in Premiere writes the Clip Gain into the saved project)")
    p.add_argument("--force-inputs", action="store_true",
                   help="skip the wrong-input checks: by default the run stops at once (before converting anything) "
                        "when the competitor is longer than a Short (3 minutes), almost as long as the RAW or longer, "
                        "the same video, or the two files look swapped -- and (night 11) when a quick look at their sound "
                        "and picture, in seconds, finds that the competitor does not come from this RAW (WRONG PAIR); "
                        "with this option it runs anyway (and swaps two files that look reversed, as before)")
    p.add_argument("--allow-short-raw", action="store_true",
                   help="skip only the input check \"the competitor is almost as long as the RAW\" (you know which "
                        "file is the RAW: a short RAW for a Short about as long); every other input check and the "
                        "quick WRONG PAIR check still run (unlike --force-inputs)")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging on the console")
    p.add_argument("--version", action="version", version=f"match_cuts {__version__}")
    return p


def config_from_args(args: argparse.Namespace, competitor: str | None = None, raw: str | None = None) -> Config:
    """Config for pipeline.run from parsed arguments (resolved input paths override the arguments)."""
    cfg = Config()
    cfg.competitor = str(competitor or args.competitor or DEFAULTS["competitor"])
    cfg.raw = str(raw or args.raw or DEFAULTS["raw"])
    cfg.out_dir = str(args.out)
    cfg.work_dir = str(args.work)
    cfg.layout_mode = args.layout
    cfg.comp_size = args.comp_size
    cfg.fps_mode = args.fps
    cfg.workers = int(args.workers)
    cfg.force_conform = bool(args.force_conform)
    cfg.ae_time_mode = args.ae_time_mode
    cfg.audio_sync = str(getattr(args, "audio_sync", "raw") or "raw")
    cfg.verbose = bool(args.verbose)
    cfg.skip_preview = bool(args.skip_preview)
    cfg.run_ae = not bool(getattr(args, "no_ae", False))
    cfg.premiere = bool(getattr(args, "premiere", False))
    cfg.premiere_min_move = float(getattr(args, "min_move", 250.0))
    cfg.keep_silence = bool(getattr(args, "keep_silence", False))
    cfg.keep_speed = True                   # every run: the edit is made at 100 % (--keep-speed: the old switch)
    # 5 Dec: a Compilation's part is 1:1 -- every clip at the competitor's own speed, on its own frames (at 100 % the
    # Batman part ran 5.18 s instead of 5.33 s and its clips came 3-5 frames early). The app sets this for those only.
    import os
    if os.environ.get("MATCH_CUTS_COMPETITOR_SPEED", "").strip() not in ("", "0"):
        cfg.keep_speed = False
        # ... and the competitor's own pictures where it cut away or froze (F&F: its Vin Diesel freeze was replaced
        # by the RAW picture of the sound playing there -- "B-roll follows the audio")
        cfg.premiere_follow_audio = False
    cfg.premiere_speed = float(getattr(args, "speed", 100.0) or 100.0) / 100.0
    cfg.sequence_fps = str(getattr(args, "sequence_fps", "raw") or "raw")
    cfg.premiere_mirror = bool(getattr(args, "mirror", False))
    cfg.premiere_follow_speaker = bool(getattr(args, "follow_speaker", False))
    if getattr(args, "frame", None):
        cfg.frame_png = str(args.frame)
    elif cfg.premiere and not getattr(args, "no_frame", False):
        from .frame import default_frame
        d = default_frame()                       # your template: every --premiere run unless --no-frame
        cfg.frame_png = str(d) if d is not None else ""
    if cfg.frame_png and getattr(args, "frame_size", None):
        cfg.frame_size = str(args.frame_size)
    if getattr(args, "watermark", None):
        cfg.watermark_png = str(args.watermark)
        cfg.watermark_opacity = float(getattr(args, "watermark_opacity", 75.0) or 75.0)
    cfg.remove_silence = bool(getattr(args, "remove_silence", False))
    cfg.premiere_scene_cuts = not bool(getattr(args, "no_scene_split", False))
    cfg.premiere_normal_audio = not bool(getattr(args, "audio_lines", False))
    cfg.premiere_min_clip_frames = max(0, int(getattr(args, "min_clip", 10)))
    db = getattr(args, "silence_db", None)
    cfg.silence_db = None if db is None else float(db)
    cfg.min_silence = float(getattr(args, "min_silence", 0.3))
    cfg.pad_before = float(getattr(args, "pad_before", 0.03))
    cfg.allow_repeats = bool(getattr(args, "allow_repeats", False))
    cfg.pad_after = float(getattr(args, "pad_after", 0.05))
    cfg.ae_timeout_s = float(getattr(args, "ae_timeout", 600.0))
    cfg.skip_compare = bool(args.skip_compare)
    cfg.no_broll = bool(getattr(args, "no_broll", False))
    cfg.captions = str(getattr(args, "captions", "auto") or "auto")
    cfg.voiceover = str(getattr(args, "voiceover", None) or "")
    cfg.caption_model = str(getattr(args, "caption_model", None) or "large-v3")
    cfg.caption_check_model = str(getattr(args, "caption_check_model", None) or "large-v3-turbo")
    cfg.caption_recheck_model = str(getattr(args, "caption_recheck_model", None) or "large-v3")
    cfg.action_captions = not bool(getattr(args, "no_action_captions", False))
    cfg.action_model = str(getattr(args, "action_model", None) or "local")
    if args.seed is not None:
        cfg.seed = int(args.seed)
    cfg.check_determinism = bool(getattr(args, "check_determinism", False))
    cfg.force_inputs = bool(getattr(args, "force_inputs", False))
    cfg.raw_stretch = str(getattr(args, "raw_stretch", None) or "auto")
    cfg.music_file = str(getattr(args, "music", "") or "")
    cfg.music_start_s = float(getattr(args, "music_start", 0.0) or 0.0)
    cfg.music_split_s = float(getattr(args, "music_split", 0.0) or 0.0)
    cfg.music_gains_db = str(getattr(args, "music_gains", "0") or "0")
    cfg.music_volume_db = getattr(args, "music_volume", None)
    cfg.quick_checks = bool(getattr(args, "quick_checks", False))
    cfg.recreation_checks = not bool(getattr(args, "no_recreation_checks", False))
    if getattr(args, "fast", False):
        cfg.apply_fast()
    else:
        cfg.compare_fast = bool(getattr(args, "compare_fast", False))
    lab_settings(cfg)
    return cfg


def lab_settings(cfg: Config, env: dict | None = None) -> list[str]:
    """7 Nov, the night lab only (work\\night_lab\\runner.py sets MOVIERECAPS_NIGHT_LAB=1): MATCH_CUTS_LAB_SET
    ("full_res=1,comp_search_stride=1") changes those analysis settings of this run, after --fast. Without both
    variables nothing changes. Returns what it set ("name=value")."""
    import os
    env = os.environ if env is None else env
    spec = str(env.get("MATCH_CUTS_LAB_SET") or "").strip()
    if not spec or str(env.get("MOVIERECAPS_NIGHT_LAB") or "") != "1":
        return []
    done = []
    for part in spec.split(","):
        key, _, val = part.partition("=")
        key, val = key.strip(), val.strip()
        if not key or not hasattr(cfg, key) or key.startswith("_"):
            continue
        old = getattr(cfg, key)
        try:
            if isinstance(old, bool):
                new = val.lower() in ("1", "true", "yes", "on")
            elif isinstance(old, int):
                new = int(val)
            elif isinstance(old, float):
                new = float(val)
            else:
                new = val
        except ValueError:
            continue
        setattr(cfg, key, new)
        done.append(f"{key}={new}")
    if done:
        print(f"match_cuts night lab settings: {', '.join(done)}", file=sys.stderr, flush=True)
    return done


# ---------------------------------------------------------------------------------------------
# Input auto-detection
# ---------------------------------------------------------------------------------------------

def quick_probe(path: str | Path) -> dict:
    """Display size (rotation + SAR applied) and duration of a video via one ffprobe call (no decode)."""
    cmd = [ffprobe_bin(), "-v", "error", "-select_streams", "v:0", "-show_entries",
           "stream=width,height,sample_aspect_ratio,duration:stream_side_data=rotation:stream_tags=rotate:format=duration",
           "-of", "json", str(path)]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        raise InputError(f"cannot read {path}: {res.stderr.strip()[-300:]}")
    d = json.loads(res.stdout or "{}")
    streams = d.get("streams") or []
    if not streams:
        raise InputError(f"{path} has no video stream")
    s = streams[0]
    w, h = int(s.get("width") or 0), int(s.get("height") or 0)
    sar = s.get("sample_aspect_ratio") or "1:1"
    try:
        n, dd = (int(x) for x in sar.split(":"))
        sar_f = Fraction(n, dd) if n > 0 and dd > 0 else Fraction(1)
    except ValueError:
        sar_f = Fraction(1)
    rot = 0
    for sd in s.get("side_data_list") or []:
        if "rotation" in sd:
            rot = int(float(sd["rotation"]))
    if not rot and (s.get("tags") or {}).get("rotate"):
        rot = int(float(s["tags"]["rotate"]))
    dw, dh = int(round(w * float(sar_f))), h
    if abs(rot) % 180 == 90:
        dw, dh = dh, dw
    dur = s.get("duration") or (d.get("format") or {}).get("duration") or 0.0
    return {"path": str(path), "width": dw, "height": dh, "rotation": rot, "duration": float(dur)}


def _is_portrait(p: dict) -> bool:
    return p["height"] > p["width"]


def order_pair(a: dict, b: dict, dur_tol: float = 0.01) -> tuple[dict, dict, str] | None:
    """(competitor, raw, reason) by the prompt rule (portrait one, else shorter); None if ambiguous."""
    pa, pb = _is_portrait(a), _is_portrait(b)
    if pa != pb:
        return (a, b, "portrait") if pa else (b, a, "portrait")
    da, db = a["duration"], b["duration"]
    if abs(da - db) <= dur_tol * max(da, db, 1e-9):
        return None
    return (a, b, "shorter") if da < db else (b, a, "shorter")


def resolve_inputs(competitor: str | None, raw: str | None, input_dir: str | Path = "./input",
                   no_swap: bool = False) -> tuple[str, str, list[str]]:
    """Resolve (competitor, raw, notes). Explicit/default paths that look reversed are swapped (with a
    note); missing defaults are auto-detected among the videos of ``input_dir``."""
    notes: list[str] = []
    c = competitor or DEFAULTS["competitor"]
    r = raw or DEFAULTS["raw"]
    if Path(c).is_file() and Path(r).is_file():
        if no_swap:
            return c, r, notes
        pc, pr = quick_probe(c), quick_probe(r)
        order = order_pair(pc, pr)
        if order is not None and order[0]["path"] == pr["path"]:
            notes.append(f"inputs look reversed ({order[2]} rule: {Path(r).name} "
                         f"{pr['width']}x{pr['height']} {pr['duration']:.1f}s vs {Path(c).name} "
                         f"{pc['width']}x{pc['height']} {pc['duration']:.1f}s) -> swapped: competitor={r}, raw={c}")
            return r, c, notes
        return c, r, notes
    if competitor and not Path(competitor).is_file():
        raise InputError(f"competitor file not found: {competitor}")
    if raw and not Path(raw).is_file():
        raise InputError(f"raw file not found: {raw}")
    d = Path(input_dir)
    vids = sorted(p for p in d.glob("*") if p.is_file() and p.suffix.lower() in VIDEO_EXTS) if d.is_dir() else []
    known = [p for p in (competitor, raw) if p]
    if known:
        vids = [v for v in vids if v.resolve() != Path(known[0]).resolve()]
        if len(vids) != 1:
            raise InputError(f"{'--competitor' if competitor else '--raw'} given but the other file cannot be "
                             f"determined ({len(vids)} other videos in {d}); pass both --competitor and --raw")
        other = str(vids[0])
        c, r = (competitor, other) if competitor else (other, raw)
        notes.append(f"auto-detected {'raw' if competitor else 'competitor'}: {other}")
        c2, r2, more = resolve_inputs(c, r, input_dir, no_swap)
        return c2, r2, notes + more
    if len(vids) != 2:
        raise InputError(f"expected {DEFAULTS['competitor']} and {DEFAULTS['raw']}, or exactly two videos in {d} "
                         f"(found {len(vids)}: {[v.name for v in vids]}); pass --competitor and --raw")
    # night 11 (pairing.py): names win over length -- raw* is the RAW, comp* / competitor* the competitor; else the
    # longer one when the lengths are more than 20 % apart; else a portrait one next to a landscape one is the
    # competitor; else it stops with the question (name the RAW raw.mp4, or pass --competitor and --raw)
    from .pairing import pick_pair
    probes = {v: quick_probe(v) for v in vids}
    p = pick_pair(vids, lambda v: probes[v]["duration"] or None,
                  lambda v: (probes[v]["width"], probes[v]["height"]))
    if p.raw is None or len(p.competitors) != 1:
        raise InputError(f"{p.why}; or pass --competitor and --raw")
    notes.append(f"auto-detected ({p.why}): competitor={p.competitors[0]}, raw={p.raw}")
    return str(p.competitors[0]), str(p.raw), notes


# ---------------------------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------------------------

def headline(result: dict) -> str:
    """Overall verdict (DESIGN §7 D5): 'PASS', 'PASS (criterion 6 not verified: <reason>)' or 'FAIL' --
    derived from the exit code, so the headline and the exit status never disagree."""
    code = result.get("exit_code", 1)
    if result.get("headline"):
        return str(result["headline"])
    try:
        from . import pipeline
        return pipeline.headline_for(result.get("criteria") or {}, result.get("checks") or {}, code)
    except Exception:  # noqa: BLE001 - verify not importable: fall back to the exit code alone
        return {0: "PASS", 2: "ERROR", 3: "PASS (some criterion not verified)"}.get(int(code), "FAIL")


def _fmt_time(s: float | None) -> str:
    if s is None:
        return "-"
    s = float(s)
    return f"{int(s // 60)}m{int(round(s % 60)) % 60:02d}s" if s >= 60 else f"{s:.0f}s"


def quality_lines(result: dict) -> list[str]:
    """The run time, how thorough the matching was (the full-resolution pass) and what that changed against
    --fast (Task 5)."""
    ctx = result.get("context")
    cfg = getattr(ctx, "cfg", None)
    if cfg is None:
        return []
    from . import gpu
    total = (result.get("timings") or {}).get("total")
    where = f"the GPU: {gpu.device_name()}" if getattr(cfg, "gpu", False) else "no GPU"
    out = [f"Run time: {_fmt_time(total)} ({'--fast' if cfg.fast else 'thorough, the default'}; {where})"]
    if cfg.fast:
        return out
    fr = getattr(ctx, "full_res", None) or {}
    if fr.get("why_not"):
        out.append(f"  Full resolution: not run ({fr['why_not']})")
    rc = fr.get("recheck")
    if rc:
        out.append(f"  Uncertain frames re-checked at full resolution: {rc['frames']}: {rc['narrowed']} narrowed "
                   f"({rc['decided']} decided), {rc.get('overruled', 0)} decided against the proxy (full resolution "
                   f"clearly sure), {rc['kept']} still within noise, {rc['outside']} left to the proxy")
    vf = fr.get("verify")
    if vf:
        out.append(f"  Every frame and cut at full resolution: {vf.get('summary')}")
    fc = getattr(ctx, "fast_compare", None) or {}
    if fc.get("error"):
        out.append(f"  Against --fast: not compared ({fc['error']})")
    elif fc:
        out.append(f"  Against --fast: {fc.get('summary')}; the --fast analysis of this video takes "
                   f"{_fmt_time(fc.get('fast_seconds'))}, the thorough one took {_fmt_time(fc.get('thorough_seconds'))}")
    return out


def format_summary(result: dict, out_dir: str | Path, max_warnings: int = 5, max_rows: int = 12) -> str:
    """The end-of-run summary: overall headline, pass/fail per criterion, the files to use (the run folder's
    1_edit.xml and 2_captions.srt; 3_captions_styled.prproj comes from the restyle command; everything else in
    extras/), what to check by hand (B-ROLL REPLACED spots, uncertain / NOT-IN-RAW spots, captions worth a look),
    the first warnings, and the run folder."""
    crit = result.get("criteria") or {}
    checks = result.get("checks") or {}
    lines = []
    lines.append(f"match_cuts result: {headline(result)}")
    rcfg = getattr(result.get("context"), "cfg", None)
    if rcfg is not None and getattr(rcfg, "premiere", False):
        k = float(getattr(rcfg, "premiere_speed", 1.0) or 1.0)
        fr = getattr(result.get("context"), "frame", None)
        from .config import rate_text
        sr = str(getattr(rcfg, "premiere_seq_rate", "") or "")
        lines.append(f"  Speed: {100 * k:g} %" + (" (the default)" if abs(k - 1.0) < 1e-9 else
                                                  " (--speed: made at 100 %, 1_edit.xml plays it this fast)")
                     + (f"; frame: {Path(fr.path).name} on V2, {rcfg.premiere_size} sequence" if fr is not None else "")
                     + (f"; sequence {rate_text(sr)} fps" + (" (the RAW's rate)" if str(getattr(
                         rcfg, "sequence_fps", "raw")) == "raw" else " (--sequence-fps)") if sr else ""))
    for key, label in [] if result.get("raw_only") else CRITERIA_LABELS:
        c = crit.get(key) or {}
        st = STATUS_TEXT.get(c.get("status"), (c.get("status") or "not run").upper())
        lines.append(f"  {label:<30} {st:<6} {c.get('summary', '')}")
    for key, label in (("s9_7_determinism", "9.7 determinism"), ("s9_8_deliverables", "9.8 deliverables"),
                       ("s9_9_full_res", "9.9 full resolution"), ("hard_checks_not_run", "1_edit.xml hard checks"),
                       ("inputs_unchanged", "inputs unchanged")):
        chk = checks.get(key) or {}
        if chk:
            st = STATUS_TEXT.get(chk.get("status"), str(chk.get("status") or "not run").upper())
            lines.append(f"  {label:<30} {st:<6} {chk.get('summary', '')}")
    if result.get("raw_only"):
        ex = getattr(result.get("context"), "exports", None) or {}
        x = ex.get("xml") or {}
        lines.append(f"  {'1_edit.xml check':<30} {'PASS' if ex.get('ok') else 'FAIL':<6} {x.get('clips', 0)} clips, "
                     f"every clip covers the window with one fixed framing, {x.get('framing_changes', 0)} framing "
                     "changes" + ("" if ex.get("ok") else f"; {'; '.join((ex.get('errors') or [])[:3])}"))
    else:
        lines.append("  (PASS* = passed with listed, explained exceptions; N/A = could not be verified on this machine)")
    run = Path(str(result.get("run_dir") or out_dir))
    paths = result.get("paths") or {}
    ctx = result.get("context")
    premiere = bool(getattr(getattr(ctx, "cfg", None), "premiere", False))
    lines.append("Files:")
    lines.append(f"  {run_folders.EDIT_XML:<26} {paths.get('xml') or 'not written'}")
    cap = getattr(ctx, "captions", None) or {}
    no_caps = ("NOT WRITTEN -- this edit has no captions: "
               + str(cap.get("error") or next((w for w in cap.get("warnings") or [] if "not written" in str(w)),
                                               "see extras/report.md")))
    lines.append(f"  {run_folders.CAPTIONS_SRT:<26} {paths.get('captions') or no_caps}")
    if premiere:
        lines.append(f"  {run_folders.STYLED_PRPROJ:<26} import both into Premiere, upgrade the captions to graphics, "
                     'save, then: python -m match_cuts restyle "<project>.prproj"')
    if paths.get("jsx"):
        lines.append(f"  {'build_ae_project.jsx':<26} {paths['jsx']}")
    extras = Path(paths["report"]).parent if paths.get("report") else run / run_folders.EXTRAS
    lines.append(f"  {run_folders.EXTRAS:<26} {extras} (report.md, cutlist, EDL, verify.json, preview, compare, debug, "
                 "media, log)")
    hc = result.get("checklist")
    if hc is not None:
        lines.append("Check by hand:")
        for key, title in (("broll", "B-ROLL REPLACED spots"), ("spots", "Uncertain / NOT-IN-RAW / retimed spots"),
                           ("captions", "Captions worth a look")):
            rows = list(hc.get(key) or [])
            lines.append(f"  {title}: {len(rows) if rows else 'none'}")
            lines += [f"    {r}" for r in rows[:max_rows]]
            if len(rows) > max_rows:
                lines.append(f"    ... {len(rows) - max_rows} more in {run_folders.EXTRAS}/report.md")
        if hc.get("other_video"):
            rows = list(hc["other_video"])
            lines.append(f"  Other video (not in RAW), left empty on purpose: {len(rows)}")
            lines += [f"    {r}" for r in rows[:max_rows]]
        if "audio" in hc:
            rows = list(hc.get("audio") or [])
            lines.append(f"  V1 clips without their audio on A1 (on purpose): {len(rows) if rows else 'none'}")
            lines += [f"    {r}" for r in rows[:max_rows]]
        if hc.get("links"):
            rows = list(hc["links"])
            lines.append(f"  Linked clips: {rows[0]}")
            lines += [f"    {r}" for r in rows[1:max_rows + 1]]
        for r in hc.get("raw_media") or []:       # day 13: the original RAW in Premiere (or why a converted copy)
            lines.append(f"  The RAW in Premiere: {r}")
        if hc.get("edit_fixes"):                                 # day 13: notes the tool fixed in the edit itself
            rows = list(hc["edit_fixes"])
            lines.append(f"  Fixed in the edit by itself: {len(rows)}")
            lines += [f"    {r}" for r in rows[:max_rows]]
        if hc.get("people"):
            rows = list(hc["people"])
            lines.append(f"  The person speaking in the picture: {rows[0]}")
            shown = [r for r in rows[1:] if not r.startswith("not checked")]
            lines += [f"    {r}" for r in shown]                       # every re-framed clip, with its time
            rest = len(rows) - 1 - len(shown)
            if rest:
                lines.append(f"    ... {rest} clip(s) not checked (nobody in the picture / another video): "
                             f"{run_folders.EXTRAS}/report.md")
        for r in hc.get("caption_recheck") or []:
            lines.append(f"  Unclear caption words: {r}")
        if "caption_stutters" in hc:
            rows = list(hc.get("caption_stutters") or [])
            lines.append(f"  Caption stutters kept once: {len(rows) if rows else 'none'}")
            lines += [f"    {r}" for r in rows[:max_rows]]
        if "caption_timing" in hc:
            rows = list(hc.get("caption_timing") or [])
            off = [r for r in rows if "frames late" in r or "frames early" in r]
            unheard = [r for r in rows if "not heard" in r]
            lines.append(f"  Captions off their first word: {len(off) if off else 'none'}"
                         + ("" if off or unheard else f" ({rows[0]})" if rows else ""))
            lines += [f"    {r}" for r in off[:max_rows]]
            if unheard:
                lines.append(f"  Captions whose words my edit does not play: {len(unheard)}")
                lines += [f"    {r}" for r in unheard[:max_rows]]
        for r in hc.get("caption_rules") or []:
            lines.append(f"  Caption rules (captions changed / flagged per rule): {r}")
        if "caption_doubtful" in hc:
            rows = list(hc.get("caption_doubtful") or [])
            lines.append(f"  Doubtful caption lines (written as they are -- check them): {len(rows) if rows else 'none'}")
            lines += [f"    {r}" for r in rows[:30]]
            if len(rows) > 30:
                lines.append(f"    ... {len(rows) - 30} more in {run_folders.EXTRAS}/debug/captions.json")
        if hc.get("caption_censored"):
            rows = list(hc["caption_censored"])
            lines.append(f"  Captions censored (caption_censor.txt): {len(rows)}")
            lines += [f"    {r}" for r in rows[:max_rows]]
        for r in hc.get("asr") or []:
            lines.append(f"  Speech recognition: {r}")
        if hc.get("caption_score"):
            rows = list(hc["caption_score"])
            lines.append(f"  Caption score: {rows[0]}")
            lines += [f"    {r}" for r in rows[1:]]
        if hc.get("cut_score"):
            lines.append(f"Cut score: {hc['cut_score'][0]}")
        talk = list(hc.get("speech") or [])
        if talk:
            lines.append(f"Cuts moved off speech: {talk[0]}")
            lines += [f"  {r}" for r in talk[1:]]
        sil = list(hc.get("silence") or [])
        if sil:
            lines.append(f"Silences: {sil[0]}")
            lines += [f"  {r}" for r in sil[1:]]
        rep = list(hc.get("repeats") or [])
        if rep:
            lines.append(f"Repeats: {rep[0]}")
            lines += [f"  {r}" for r in rep[1:]]
    lines += quality_lines(result)
    warns = list(result.get("warnings") or [])
    if warns:
        lines.append(f"Warnings: {len(warns)}" + (f" (the first {max_warnings}; all in {run_folders.EXTRAS}/report.md)"
                                                  if len(warns) > max_warnings else ""))
        for w in warns[:max_warnings]:
            lines.append(f"  - {w}")
    lines.append(f"Run folder: {run}")
    return "\n".join(lines)


def _tolerant_console() -> None:
    """Console text the terminal cannot encode (cp1252 / cp437 on Windows when output is redirected) is
    replaced instead of raising UnicodeEncodeError; files are always written as UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def main(argv: Sequence[str] | None = None) -> int:
    _tolerant_console()
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["restyle"]:                  # python -m match_cuts restyle PROJECT.prproj
        from .restyle import main as restyle_main
        return restyle_main(argv[1:])
    if argv[:1] == ["check-all"]:                # python -m match_cuts check-all: every test video, one scorecard
        from .check_all import main as check_all_main
        return check_all_main(argv[1:])
    if argv[:1] == ["batch"]:                    # python -m match_cuts batch FOLDER: every video of a folder
        from .batch import main as batch_main
        return batch_main(argv[1:])
    if argv[:1] == ["learn"]:                    # python -m match_cuts learn PROJECT.prproj: learn from your edit
        from .learn import main as learn_main
        return learn_main(argv[1:])
    parser = build_parser()
    args = parser.parse_args(argv)
    raw_only = args.competitor is None and args.raw is not None        # no competitor: the edit from the RAW alone
    if getattr(args, "frame", None) and getattr(args, "no_frame", False):
        print("match_cuts: --frame and --no-frame: give one of them (no frame at all: --no-frame)", file=sys.stderr)
        return 2
    try:
        if raw_only:
            if not Path(args.raw).is_file():
                raise InputError(f"raw file not found: {args.raw}")
            comp, raw, notes = "", str(args.raw), []
        else:
            force = bool(getattr(args, "force_inputs", False))
            comp, raw, notes = resolve_inputs(args.competitor, args.raw, args.input_dir, args.no_swap or not force)
            if not force:                       # wrong inputs stop here, before anything is converted (night 6)
                from . import inputs_check
                pc, pr = quick_probe(comp), quick_probe(raw)
                found = inputs_check.problems(pc, pr, bool(getattr(args, "allow_short_raw", False)))
                if found:
                    print("match_cuts: " + inputs_check.message(pc, pr, found), file=sys.stderr)
                    return 2
    except InputError as e:
        print(f"match_cuts: {e}", file=sys.stderr)
        return 2
    if args.voiceover and not Path(args.voiceover).is_file():
        print(f"match_cuts: voice-over file not found: {args.voiceover}", file=sys.stderr)
        return 2
    if raw_only and (abs(float(getattr(args, "speed", 100.0) or 100.0) - 100.0) > 1e-9 or getattr(args, "frame", None)):
        print("match_cuts: --speed and --frame need a competitor (--competitor): the RAW-only edit does not take them "
              "yet", file=sys.stderr)
        return 2
    if abs(float(getattr(args, "speed", 100.0) or 100.0) - 100.0) > 1e-9 and not (args.premiere or raw_only):
        print("match_cuts: --speed changes the Premiere edit (1_edit.xml): add --premiere", file=sys.stderr)
        return 2
    if getattr(args, "frame", None):
        if not (args.premiere or raw_only):
            print("match_cuts: --frame changes the Premiere edit (1_edit.xml): add --premiere", file=sys.stderr)
            return 2
        try:
            from .frame import load_frame
            load_frame(args.frame)                       # a readable PNG with a transparent hole, or stop here
        except Exception as e:  # noqa: BLE001 - said to the user
            print(f"match_cuts: --frame {args.frame}: {e}", file=sys.stderr)
            return 2
    if getattr(args, "watermark", None):
        if not args.premiere or raw_only:
            print("match_cuts: --watermark goes into the Premiere edit (1_edit.xml): add --premiere (and a competitor)",
                  file=sys.stderr)
            return 2
        try:
            from PIL import Image
            with Image.open(args.watermark) as im:      # a readable picture, or stop here
                im.load()
        except Exception as e:  # noqa: BLE001 - said to the user
            print(f"match_cuts: --watermark {args.watermark}: not a readable PNG ({type(e).__name__}: {e})",
                  file=sys.stderr)
            return 2
    for n in notes:
        print(f"match_cuts: WARNING: {n}", file=sys.stderr)
    cfg = config_from_args(args, comp, raw)
    if raw_only:
        cfg.competitor, cfg.premiere = "", True          # the RAW-only edit is the Premiere sequence
        cfg.frame_png = cfg.frame_size = ""              # ... without a frame (it takes no --frame yet)
    # each run its own numbered folder in --out: 1_edit.xml / 2_captions.srt there, everything else in its extras/
    base = Path(cfg.out_dir)
    prev = run_folders.newest_run_dir(base)
    if getattr(args, "run_dir", None):
        run_dir = Path(args.run_dir)
        paused = run_dir / run_folders.EXTRAS / PAUSED_FILE
        if getattr(args, "resume", False) and paused.is_file():
            paused.unlink()                          # night 15: Resume -- the same folder, the log goes on (a run
            #                                          paused in its last steps writes its 1_edit.xml again)
            print(f"match_cuts: resuming the paused run in {run_dir}", file=sys.stderr)
        elif (run_dir / run_folders.EDIT_XML).exists() or (run_dir / run_folders.EXTRAS).exists():
            print(f"match_cuts: --run-dir {run_dir} holds a run already", file=sys.stderr)
            return 2
        run_dir.mkdir(parents=True, exist_ok=True)
        prev = None
    else:
        run_dir = run_folders.new_run_dir(base)
    cfg.deliver_dir, cfg.out_dir = str(run_dir), str(run_dir / run_folders.EXTRAS)
    if prev is not None and (prev / run_folders.EXTRAS / "cutlist.json").is_file():
        cfg.previous_out_dir = str(prev / run_folders.EXTRAS)          # s9_7: compared with the previous run
    from . import pipeline, stage_limits
    try:
        if raw_only:
            from .raw_only import run_raw_only
            result = run_raw_only(cfg)
        else:
            result = pipeline.run(cfg)
    except KeyboardInterrupt:
        print("match_cuts: interrupted", file=sys.stderr)
        print(f"Run folder: {run_dir}", file=sys.stderr)
        return 130
    except stage_limits.StageTooLong as e:    # 26 Nov: a stage passed its time limit -- the queue goes on
        msg = str(e) or stage_limits.WORDS
        logging.getLogger("match_cuts").error("the run stopped: %s", msg)
        print(f"match_cuts: ERROR: {msg}", file=sys.stderr)
        print(f"Run folder: {run_dir}", file=sys.stderr)
        return 2
    except pipeline.NotInRaw as e:            # night 6: the competitor's scenes are not in this RAW
        print(f"match_cuts: {e}", file=sys.stderr)
        print(f"Run folder: {run_dir}", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 - reported to the user with the log location
        print(f"match_cuts: ERROR: {type(e).__name__}: {e}", file=sys.stderr)
        try:                                  # 16 Nov: "details in the log" -- the log now has where it stopped
            logging.getLogger("match_cuts").error("the run stopped: %s: %s\n%s", type(e).__name__, e,
                                                  traceback.format_exc())
        except Exception:  # noqa: BLE001
            pass
        if cfg.verbose:
            traceback.print_exc()
        print(f"match_cuts: details in {Path(cfg.out_dir) / 'match_cuts.log'}", file=sys.stderr)
        print(f"Run folder: {run_dir}", file=sys.stderr)
        return 2
    if notes:
        result.setdefault("warnings", [])
        result["warnings"] = notes + [w for w in result["warnings"] if w not in notes]
    result.setdefault("run_dir", str(run_dir))
    print(format_summary(result, run_dir))
    return int(result.get("exit_code", 1))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
