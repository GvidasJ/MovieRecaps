"""Pipeline orchestration S0..S10 (DESIGN.md §1, §2.5; prompt Stages 0-10).

``run(cfg)`` executes every stage in order, calling the stage modules strictly through their
DESIGN.md §5 signatures. Everything the stages produce is kept in one :class:`Context`, which
``verify.verify_all`` and ``report.write_report`` read.

Caching (DESIGN §1): the stage modules that take a ``cache`` cache themselves (probe, proxies,
layout, RawIndex, conform via ``.conform.json``). The pipeline caches the stages whose functions
do not take one -- AudioHints (``audio_align``), anchors (``sparse_search``) and the refined FrameMap
plus the pass-2 overlay masks (``frame_map``) -- under ``WORK_DIR/cache/<stage>/<key>`` with
``key = stage_key(stage, competitor hash, RAW hash, cfg.analysis_params())`` (anchors and FrameMap also
key on the layout geometry, its static-pixel mask and the starting overlay masks, on BOTH passes:
``visual_pass_key_parts``). Freshly computed
values are always written first and re-read from the cache file, so a first run and a cached
re-run see bit-identical inputs (criterion 9.7).

S5.4 -> S6 (segmentation, phase solve, audio per segment, audio-informed phase, cutlist assembly) is
never cached: it is what ``verify`` s9_7 re-runs from the cached FrameMap/AudioHints in a fresh context.

Decision log (DESIGN §7 D6): every cached stage's records are captured when it computes and stored in
``WORK_DIR/cache/decisions/<stage>-<key>.jsonl``; a cache hit replays them (``cached: true``), so a
re-run's ``decisions.jsonl`` holds the same evidence. The log of each run is copied to
``OUTPUT_DIR/debug/decisions.jsonl`` (the one the report links).

Also here: the D2 box refinement against RAW (re-running S5.2 + S5.3 once when the box changes), the
long-RAW proxy windows re-derived from the cached FrameMap on both cache branches, the D3 audio-informed
phase, the deliverables record (``ctx.exports``) and the D5 exit codes / headline.
"""
from __future__ import annotations

import contextlib
import copy
import dataclasses
import glob
import hashlib
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import traceback
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

import numpy as np

from . import __version__
from . import phase_solve as _ps
from . import run_folders
from .common import (STAGE_VERSION, Cache, DecisionLog, configure_pools, dump_json, ffmpeg_bin, ffprobe_bin, file_hash,
                     fmt_seconds, fps_str, json_default, limit_native_threads, load_decisions, log, null_dlog,
                     params_hash, replace_file, save_decisions, seed_everything, set_blas_threads, setup_logging,
                     stage_heartbeat, stage_key, timecode)
from .config import Config
from .geometry import Sim
from .model import (AudioHints, Cutlist, FrameMap, Layout, Segment, Status, StreamInfo, cutlist_layout)

CUTLIST_VERSION = 1
MOCK_SCENARIOS = ("default", "media_missing", "new_project_null", "no_marker_property")   # DESIGN §5 export_ae
MAIN_COMP_NAME = "Recreated Edit"
PHASE_TAU = 1e-6            # frame tolerance of the phase LP (DESIGN §2.1)
DEFAULT_SEG_AUDIO = {"in_offset_frames": 0, "out_offset_frames": 0, "pitch_preserved": None,
                     "lag_ms": None, "corr": None, "exception": None,
                     "phase_source": None,      # 'audio' | 'video': what placed raw_in inside its interval (D3)
                     "lag_ms_video": None,      # lag at the video-only raw_in (lag_ms = residual after D3); both
                                                # relative to the run's A/V offset cutlist.audio.av_offset (D9)
                     "line": None}              # FX-14: the audio line this segment's audio follows instead of its
                                                # picture map (video-only retime / uncertain / placeholder), or None


# ---------------------------------------------------------------------------------------------
# Context
# ---------------------------------------------------------------------------------------------

@dataclass
class Context:
    """Everything one run produces. Attributes are filled stage by stage (None = not reached)."""

    cfg: Config
    env: dict = field(default_factory=dict)
    dlog: DecisionLog = field(default_factory=null_dlog)
    cache: Cache | None = None
    # --- inputs (S2) ---
    comp_input: StreamInfo | None = None      # probe of the user's original COMPETITOR file
    raw_input: StreamInfo | None = None       # probe of the user's original RAW file
    comp_conform: Any = None                  # conform.ConformResult
    raw_conform: Any = None
    comp_info: StreamInfo | None = None       # probe of the AE-imported files (analysis uses ONLY these)
    raw_info: StreamInfo | None = None
    # --- analysis (S3..S5.3) ---
    comp_proxy: Any = None                    # model.Proxy
    raw_proxy: Any = None
    comp_audio: np.ndarray | None = None      # mono float32 at audio_sr, sample 0 = video t 0
    raw_audio: np.ndarray | None = None
    audio_sr: int = 16000
    layout: Layout | None = None
    overlays: Any = None                      # layout.OverlayMasks
    hints: AudioHints | None = None
    index: Any = None                         # visual_match.RawIndex (None on a FrameMap cache hit)
    anchors: list = field(default_factory=list)
    fm_pre: FrameMap | None = None            # refine output, as cached (input of S5.4)
    fm: FrameMap | None = None                # after segmentation (saved to <work>/frame_map.npz)
    picture_retry: dict | None = None         # night 8: the picture searched again (picture_retry.retry's result)
    raw_stretch: Any = None                   # night 15: the RAW's pixels this many times wider (stretch.check), or None
    full_res: dict = field(default_factory=dict)      # fullres.py: the re-check (S5.5) and the verification (S9)
    fast_compare: dict = field(default_factory=dict)  # what the thorough default changed against --fast (S6)
    full_frames: Any = None                   # (competitor, RAW) fullres.FrameStore, decoded once for both
    # --- S5.4..S6 ---
    segments: list[Segment] = field(default_factory=list)
    audio_result: dict = field(default_factory=dict)
    cutlist: Cutlist | None = None
    main_fps: Fraction | None = None
    main_size: tuple[int, int] | None = None
    # --- S7..S9 ---
    plan: dict | None = None
    mock: dict = field(default_factory=dict)          # scenario -> mock-run record
    ae_run: dict = field(default_factory=dict)        # Stage 7.6 (AE app) result
    exports: dict = field(default_factory=dict)       # export_xml_edl.validate_exports result
    preview: dict = field(default_factory=dict)       # render_preview result
    captions: dict = field(default_factory=dict)      # captions.run_captions result (captions.srt + report data)
    broll: dict = field(default_factory=dict)         # --no-broll: broll.apply_no_broll result (export cut list + lists)
    silence: dict = field(default_factory=dict)       # silence.plan_premiere: the silences cut out of the Premiere export
    speech: Any = None                                # speech.SpeechMap of the RAW: no cut lands inside speech
    shots: Any = None                                 # the RAW's shot changes (s; shots.py): no flash frame
    people: Any = None                                # speakers.Context: who is in the picture and who speaks
    keep_map: Any = None                              # --keep-speed: keep_speed.KeepMap (competitor frame -> edit)
    premiere_xml: Any = None                          # write_premiere_xml's result (the re-framed clips ...)
    frame: Any = None                                 # --frame: frame.Frame (the PNG and its hole)
    premiere_cutlist: Any = None                      # the cut list 1_edit.xml was written from (premiere_plan's)
    stereo: dict = field(default_factory=dict)        # the stereo copy 1_edit.xml plays (a 5.1 RAW; stereo.py)
    edit_media: dict = field(default_factory=dict)    # day 13: the RAW files 1_edit.xml plays (edit_media.prepare)
    pair: Any = None                                  # day 14: S1's answer (pair_check.Result: where the sound is)
    excerpt: Any = None                               # day 14: the piece of the movie the run analyses (excerpt.py)
    unmirrored: int = 0                               # segments whose competitor mirror the Premiere edit took off
    finish: dict = field(default_factory=dict)        # --speed / --frame: what the last step did (stage_finish)
    verify: dict = field(default_factory=dict)
    # --- bookkeeping ---
    paths: dict[str, str] = field(default_factory=dict)
    timings: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)            # everything (report + CLI)
    analysis_warnings: list[str] = field(default_factory=list)   # known before S5.4 -> cutlist.warnings
    errors: list[dict] = field(default_factory=list)             # non-fatal stage errors (S7/S8)
    unchecked: list[str] = field(default_factory=list)           # hard checks of 1_edit.xml that could not run
    input_stats: dict = field(default_factory=dict)               # {input path: (size, mtime)} when the run started
    previous_cutlist: dict | None = None                          # cutlist.json of the previous run (s9_7)
    keys: dict[str, str] = field(default_factory=dict)           # cache keys used

    # -- helpers ------------------------------------------------------------------------------
    @property
    def comp_fps(self) -> Fraction:
        return Fraction(self.comp_info.fps)

    @property
    def raw_fps(self) -> Fraction:
        return Fraction(self.raw_info.fps)

    @property
    def n_comp(self) -> int:
        return int(self.comp_info.nb_frames)

    def warn(self, msg: str, analysis: bool = False) -> None:
        """Record a warning (analysis=True: it also goes into cutlist.warnings)."""
        log.warning(msg)
        if msg not in self.warnings:
            self.warnings.append(msg)
        if analysis and msg not in self.analysis_warnings:
            self.analysis_warnings.append(msg)


@contextlib.contextmanager
def _stage(ctx: Context, name: str) -> Iterator[None]:
    """Time a stage; long stages log progress / a heartbeat at least every cfg.progress_log_s (common.Progress,
    common.stage_heartbeat), so the console is never silent for long. 26 Nov: every stage has a time limit
    (stage_limits: far above its normal time) -- past it the stage is stopped with "this step took too long: <the
    step>" and the run ends, so the queue goes on."""
    from . import stage_limits
    log.info("== %s", name)
    t0 = time.perf_counter()
    try:
        with stage_limits.watch(name, getattr(ctx.cfg, "out", None)), stage_heartbeat(name):
            yield
    finally:
        dt = time.perf_counter() - t0
        ctx.timings[name] = round(ctx.timings.get(name, 0.0) + dt, 3)
        log.info("   %s: %.2fs", name, dt)


def _soft(ctx: Context, name: str, fn: Callable[[], Any]) -> tuple[bool, Any]:
    """Run an export step; an exception is recorded (ctx.errors + warning) instead of aborting, so
    verification and the report still explain what failed. Returns (ok, value)."""
    try:
        return True, fn()
    except Exception as e:  # noqa: BLE001 - recorded, logged with traceback, surfaced in verify/report
        log.error("%s failed: %s\n%s", name, e, traceback.format_exc())
        ctx.errors.append({"stage": name, "error": f"{type(e).__name__}: {e}"})
        ctx.warn(f"{name} failed: {type(e).__name__}: {e}")
        ctx.dlog.record("pipeline", "stage_error", step=name, error=str(e))
        return False, None


# ---------------------------------------------------------------------------------------------
# S0 environment
# ---------------------------------------------------------------------------------------------

def _tool_version(binary: str | None) -> str | None:
    if not binary:
        return None
    try:
        res = subprocess.run([binary, "-version"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"version\s+n?(\d+(?:\.\d+)*)", res.stdout or "")
    return m.group(1) if m else None


def _version_tuple(v: str | None) -> tuple[int, ...]:
    if not v:
        return ()
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def _natural_key(s: str) -> list:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def find_after_effects(system: str | None = None, roots: dict[str, str] | None = None) -> dict:
    """Search the standard After Effects install locations (prompt Stage 0).

    Windows: ``C:\\Program Files\\Adobe\\Adobe After Effects *\\Support Files\\{AfterFX,aerender}.exe``;
    macOS: ``/Applications/Adobe After Effects */{Adobe After Effects *.app, aerender}``. The newest
    version (natural sort of the folder name) wins. ``roots`` overrides the base folders (tests).
    ``MATCH_CUTS_NO_AE=1`` in the environment: After Effects counts as not installed (the test suite sets it, so
    no test run -- in this process or a CLI it starts -- ever opens the After Effects of the machine).
    """
    system = system or platform.system()
    out: dict[str, Any] = {"ae_app": None, "aerender": None, "ae_version": None, "ae_app_name": None}
    if roots is None and os.environ.get("MATCH_CUTS_NO_AE", "").strip() not in ("", "0"):
        return out
    if system == "Windows":
        base = (roots or {}).get("Windows", r"C:\Program Files\Adobe")
        dirs = sorted(glob.glob(os.path.join(base, "Adobe After Effects *")), key=_natural_key, reverse=True)
        for d in dirs:
            sf = os.path.join(d, "Support Files")
            app, rnd = os.path.join(sf, "AfterFX.exe"), os.path.join(sf, "aerender.exe")
            if os.path.exists(app) or os.path.exists(rnd):
                out.update(ae_app=app if os.path.exists(app) else None,
                           aerender=rnd if os.path.exists(rnd) else None,
                           ae_version=os.path.basename(d).replace("Adobe After Effects", "").strip(),
                           ae_app_name=os.path.basename(d))
                break
    elif system == "Darwin":
        base = (roots or {}).get("Darwin", "/Applications")
        dirs = sorted(glob.glob(os.path.join(base, "Adobe After Effects *")), key=_natural_key, reverse=True)
        for d in dirs:
            apps = sorted(glob.glob(os.path.join(d, "Adobe After Effects*.app")), key=_natural_key, reverse=True)
            rnd = os.path.join(d, "aerender")
            if apps or os.path.exists(rnd):
                out.update(ae_app=apps[0] if apps else None, aerender=rnd if os.path.exists(rnd) else None,
                           ae_version=os.path.basename(d).replace("Adobe After Effects", "").strip(),
                           ae_app_name=os.path.splitext(os.path.basename(apps[0]))[0] if apps else None)
                break
    return out


def find_node() -> str | None:
    node = shutil.which("node")
    if node:
        return node
    for cand in ("/opt/node22/bin/node", "/usr/local/bin/node", "/usr/bin/node"):
        if os.path.exists(cand):
            return cand
    return None


def check_env() -> dict:
    """S0: OS, ffmpeg/ffprobe (>= 5.1 preferred), Python package versions, Node (for the ES3/AE mock)
    and After Effects / aerender (optional)."""
    import importlib.metadata as md

    ff, fp = shutil.which(ffmpeg_bin()), shutil.which(ffprobe_bin())
    ffv, fpv = _tool_version(ff), _tool_version(fp)
    versions: dict[str, str | None] = {}
    for dist in ("numpy", "scipy", "opencv-contrib-python-headless", "opencv-contrib-python", "opencv-python",
                 "av", "soundfile", "matplotlib", "opentimelineio", "scenedetect"):
        try:
            versions[dist] = md.version(dist)
        except md.PackageNotFoundError:
            continue
    try:
        import cv2
        versions["cv2"] = cv2.__version__
    except Exception:  # pragma: no cover - reported, never fatal here
        versions["cv2"] = None
    node = find_node()
    node_v = None
    if node:
        try:
            node_v = subprocess.run([node, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                                    timeout=30).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            node_v = None
    env = {
        "os": platform.system(), "platform": platform.platform(), "python": sys.version.split()[0],
        "cpu_count": os.cpu_count(), "ffmpeg": ff, "ffprobe": fp, "ffmpeg_version": ffv, "ffprobe_version": fpv,
        "ffmpeg_ok": bool(ff and fp and _version_tuple(ffv) >= (5, 1)),
        "versions": versions, "node": node, "node_version": node_v, "tool_version": __version__,
    }
    env.update(find_after_effects())
    return env


# ---------------------------------------------------------------------------------------------
# Timeline fps / comp size (DESIGN §2.4, §2.5)
# ---------------------------------------------------------------------------------------------

def resolve_main_fps(cfg: Config, comp_fps: Fraction, raw_fps: Fraction) -> Fraction:
    """main_fps = comp_fps unless fps_mode == 'source' or layout_mode == 'source' (then raw_fps)."""
    if cfg.fps_mode == "source" or cfg.layout_mode == "source":
        return Fraction(raw_fps)
    return Fraction(comp_fps)


def to_main_frame(k: int, comp_fps: Fraction, main_fps: Fraction) -> int:
    """K = floor(k * main_fps / comp_fps + 1/2) (exact rational arithmetic)."""
    if Fraction(main_fps) == Fraction(comp_fps):
        return int(k)
    return math.floor(Fraction(int(k)) * Fraction(main_fps) / Fraction(comp_fps) + Fraction(1, 2))


def main_frame_count(n_comp: int, comp_fps: Fraction, main_fps: Fraction) -> int:
    return to_main_frame(n_comp, comp_fps, main_fps)


def fps_mapping_errors(segments: list[Segment], comp_fps: Fraction, main_fps: Fraction) -> tuple[float, dict[int, dict]]:
    """Per-segment cut errors when MAIN runs on a different grid (DESIGN §2.5).

    Returns (max |error_s| over all cut points, {seg.id: {K_in, K_out, err_in_s, err_out_s}})."""
    per: dict[int, dict] = {}
    worst = Fraction(0)
    for s in segments:
        k_in, k_out = to_main_frame(s.comp_in, comp_fps, main_fps), to_main_frame(s.comp_out, comp_fps, main_fps)
        e_in = Fraction(k_in) / Fraction(main_fps) - Fraction(s.comp_in) / Fraction(comp_fps)
        e_out = Fraction(k_out) / Fraction(main_fps) - Fraction(s.comp_out) / Fraction(comp_fps)
        worst = max(worst, abs(e_in), abs(e_out))
        per[s.id] = {"K_in": k_in, "K_out": k_out, "err_in_s": fmt_seconds(float(e_in)),
                     "err_out_s": fmt_seconds(float(e_out))}
    return fmt_seconds(float(worst)), per


def parse_size(value: str) -> tuple[int, int] | None:
    """'1080x1920' -> (1080, 1920); 'competitor' -> None."""
    if value is None or str(value).strip().lower() in ("", "competitor"):
        return None
    m = re.fullmatch(r"\s*(\d+)\s*[xX]\s*(\d+)\s*", str(value))
    if not m:
        raise ValueError(f"invalid comp size {value!r} (expected WxH or 'competitor')")
    w, h = int(m.group(1)), int(m.group(2))
    if not (4 <= w <= 30000 and 4 <= h <= 30000):
        raise ValueError(f"comp size {w}x{h} outside AE's [4, 30000] range")
    return w, h


def resolve_main_size(cfg: Config, comp_wh: tuple[int, int], raw_wh: tuple[int, int]) -> tuple[int, int]:
    """MAIN comp size per layout mode (DESIGN §2.4). In match mode a --comp-size with a different
    aspect than the competitor is rejected (r = min(Wt/Wc, Ht/Hc) must reproduce both sides)."""
    req = parse_size(cfg.comp_size)
    if cfg.layout_mode == "source":
        return int(raw_wh[0]), int(raw_wh[1])
    if cfg.layout_mode == "fill":
        return req if req else (1080, 1920)
    if req is None:
        return int(comp_wh[0]), int(comp_wh[1])
    wc, hc = comp_wh
    r = min(req[0] / wc, req[1] / hc)
    if abs(wc * r - req[0]) > 1.0 or abs(hc * r - req[1]) > 1.0:
        raise ValueError(f"--comp-size {req[0]}x{req[1]} does not keep the competitor aspect {wc}x{hc}; "
                         "match layout needs a proportional size (use --layout fill for other aspects)")
    return req


# ---------------------------------------------------------------------------------------------
# Phase solve (S6) -- DESIGN §2.1, §5 phase_solve
# ---------------------------------------------------------------------------------------------

def segment_time_mode(seg: Segment) -> str:
    """'remap' for freeze / reverse / ramps (time_remap_keys or speed <= 0), else 'stretch'."""
    if seg.time_remap_keys or (seg.speed is not None and seg.speed <= 0):
        return "remap"
    return "stretch"


def remap_raw_seconds(keys: list[dict], k: float) -> float | None:
    """Linear interpolation of time_remap_keys [{comp_frame, raw_seconds}] at comp frame k (held
    outside the key range)."""
    ks = sorted(keys, key=lambda d: float(d["comp_frame"]))
    if not ks:
        return None
    if k <= float(ks[0]["comp_frame"]):
        return float(ks[0]["raw_seconds"])
    if k >= float(ks[-1]["comp_frame"]):
        return float(ks[-1]["raw_seconds"])
    for a, b in zip(ks[:-1], ks[1:]):
        ka, kb = float(a["comp_frame"]), float(b["comp_frame"])
        if ka <= k <= kb:
            u = 0.0 if kb == ka else (k - ka) / (kb - ka)
            return float(a["raw_seconds"]) + u * (float(b["raw_seconds"]) - float(a["raw_seconds"]))
    return float(ks[-1]["raw_seconds"])


def code_hash() -> str:
    """Hash of the package's own source files (match_cuts/*.py + ae_mock/*.js): the s9_7 comparison with a
    previous run only applies when the code is identical too (edits without a STAGE_VERSION bump would
    otherwise be reported as non-determinism)."""
    import hashlib
    root = Path(__file__).resolve().parent
    h = hashlib.blake2b(digest_size=10)
    for p in sorted(list(root.glob("*.py")) + list((root / "ae_mock").glob("*.js"))):
        h.update(p.name.encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def segment_constraints(seg: Segment, fm: FrameMap) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(ks, lo, hi) phase constraints of a segment: MATCH frames in [comp_in, comp_out) with their soft
    ranges (fallback: ambiguous-identical range, then the argmax)."""
    k0, k1 = max(0, int(seg.comp_in)), min(fm.n, int(seg.comp_out))
    if k1 <= k0:
        e = np.zeros(0, np.int64)
        return e, e.copy(), e.copy()
    ks = np.arange(k0, k1)
    sel = (fm.status[k0:k1] == Status.MATCH) & (fm.flip[k0:k1] == bool(seg.flip_h))
    ks = ks[sel]
    raw = fm.raw[ks].astype(np.int64)
    lo = np.where(fm.soft_lo[ks] >= 0, fm.soft_lo[ks], np.where(fm.raw_lo[ks] >= 0, fm.raw_lo[ks], raw)).astype(np.int64)
    hi = np.where(fm.soft_hi[ks] >= 0, fm.soft_hi[ks], np.where(fm.raw_hi[ks] >= 0, fm.raw_hi[ks], raw)).astype(np.int64)
    lo = np.minimum(lo, raw)
    hi = np.maximum(hi, raw)
    ok = raw >= 0
    ks, lo, hi = ks[ok].astype(np.int64), lo[ok], hi[ok]
    # extra constraints of frames that are not MATCH in the FrameMap (the A/B frames chosen on crossfade
    # blend frames): segment.py keeps them as seg.__dict__['_phase_extra'] = {k: (lo, hi)}; a future
    # Segment.extra_constraints [[k, lo, hi], ...] field is read too
    extra = [list(x) for x in (getattr(seg, "extra_constraints", None) or [])]
    extra += [[int(k), int(v[0]), int(v[1])] for k, v in sorted((seg.__dict__.get("_phase_extra") or {}).items())
              if int(seg.comp_in) <= int(k) < int(seg.comp_out)]
    if extra:
        e = np.asarray(extra, np.int64).reshape(-1, 3)
        have = set(ks.tolist())
        e = e[[int(k) not in have for k in e[:, 0]]]
        if len(e):
            order = np.argsort(np.concatenate([ks, e[:, 0]]), kind="stable")
            ks = np.concatenate([ks, e[:, 0]])[order]
            lo = np.concatenate([lo, e[:, 1]])[order]
            hi = np.concatenate([hi, e[:, 2]])[order]
    return ks, lo, hi


def max_consistent_subset(ks: np.ndarray, lo: np.ndarray, hi: np.ndarray, comp_in: int, u: float,
                          tau: float = PHASE_TAU) -> np.ndarray:
    """Largest set of frames whose tolerant x-intervals [lo-u*d-tau, hi+1-u*d+tau] share a point
    (interval stabbing sweep; x = raw_fps*raw_in in frames, d = k - comp_in). Returns a bool mask."""
    if len(ks) == 0:
        return np.zeros(0, bool)
    d = (ks - comp_in).astype(np.float64)
    a = lo.astype(np.float64) - u * d - tau
    b = hi.astype(np.float64) + 1.0 - u * d + tau
    ev = sorted([(float(x), 0) for x in a] + [(float(x), 1) for x in b])   # starts before ends at ties
    best, cur, best_x = -1, 0, float(a[0])
    for x, typ in ev:
        if typ == 0:
            cur += 1
            if cur > best:
                best, best_x = cur, x
        else:
            cur -= 1
    return (a <= best_x + 1e-12) & (b >= best_x - 1e-12)


def solve_segment_phase(seg: Segment, fm: FrameMap, comp_fps: Fraction, raw_fps: Fraction, cfg: Config,
                        dlog: DecisionLog, phase=None) -> list[str]:
    """Fill raw_in_seconds / raw_in_interval(_both) / ae_margin_ms / tie_frames / raw_in_frame /
    raw_out_frame of one segment with phase_solve.solve_raw_in (soft ranges, DESIGN §5). Returns
    the warnings raised. Frames the model cannot explain (isolated argmax errors) are dropped by a
    max-consistent-subset sweep, listed in the notes and logged -- never silently."""
    if phase is None:
        from . import phase_solve as phase
    warnings: list[str] = []
    if seg.type != "raw":
        return warnings
    name = f"S{seg.id:02d}"
    if segment_time_mode(seg) == "remap":
        seg.time_mode = "remap"
        if seg.time_remap_keys:
            r0 = remap_raw_seconds(seg.time_remap_keys, seg.comp_in)
            r1 = remap_raw_seconds(seg.time_remap_keys, seg.comp_out - 1)
            seg.raw_in_seconds = fmt_seconds(r0)
            seg.raw_in_frame = int(math.floor(r0 * float(raw_fps) + 1e-9))
            seg.raw_out_frame = int(math.floor(r1 * float(raw_fps) + 1e-9))
        elif seg.raw_in_seconds is None:
            seg.uncertain = True
            warnings.append(f"{name}: remap segment without time-remap keys (speed {seg.speed}) - uncertain")
        dlog.record("phase_solve", "remap_segment", segment=seg.id, keys=len(seg.time_remap_keys),
                    raw_in_seconds=seg.raw_in_seconds)
        return warnings
    seg.time_mode = "stretch"
    ks, lo, hi = segment_constraints(seg, fm)
    v = float(seg.speed)
    if seg.raw_in_seconds is not None and seg.raw_in_interval is not None:
        return _adopt_segment_phase(seg, fm, ks, lo, hi, comp_fps, raw_fps, cfg, dlog, phase)
    if len(ks) == 0:
        seg.uncertain = True
        if seg.raw_in_seconds is not None:
            warnings.append(f"{name}: no matched frame constrains the phase; keeping the segmentation's raw_in "
                            f"{seg.raw_in_seconds:.6f}s - uncertain")
        elif seg.raw_in_frame is not None:
            seg.raw_in_seconds = fmt_seconds((seg.raw_in_frame + 0.25) / float(raw_fps))
            warnings.append(f"{name}: no matched frame constrains the phase; raw_in placed inside RAW frame "
                            f"{seg.raw_in_frame} - uncertain")
        else:
            warnings.append(f"{name}: no matched frame and no RAW frame - cannot place the segment")
        dlog.record("phase_solve", "unconstrained", segment=seg.id, raw_in_frame=seg.raw_in_frame)
        return warnings
    res = phase.solve_raw_in(ks, lo, hi, seg.comp_in, v, comp_fps, raw_fps)
    dropped: list[int] = []
    if not res.get("ok", False):
        u = v * float(raw_fps) / float(comp_fps)
        keep = max_consistent_subset(ks, lo, hi, seg.comp_in, u)
        dropped = [int(k) for k in ks[~keep]]
        res2 = phase.solve_raw_in(ks[keep], lo[keep], hi[keep], seg.comp_in, v, comp_fps, raw_fps)
        dlog.record("phase_solve", "infeasible_outliers_dropped", segment=seg.id, speed=v, dropped=dropped,
                    n_frames=int(len(ks)), ok_after=bool(res2.get("ok", False)))
        res = res2
        if dropped:
            seg.notes = _append_note(seg.notes, f"phase-solve outlier frames (model shows its own frame): "
                                                f"{_ranges_str(dropped)}")
            too_many = len(dropped) > max(1, int(0.01 * len(ks)))
            if too_many:
                seg.uncertain = True
            warnings.append(f"{name}: {len(dropped)} matched frame(s) inconsistent with one linear time map "
                            f"({_ranges_str(dropped)})" + (" - segment marked uncertain" if too_many else ""))
        if not res.get("ok", False):
            seg.uncertain = True
            warnings.append(f"{name}: phase solve infeasible even after dropping outliers - uncertain "
                            "(frame blending / VFR?)")
    if res.get("raw_in") is None:
        # still no LP answer: centre of the max-consistent region of the tolerant constraints
        u = v * float(raw_fps) / float(comp_fps)
        keep = max_consistent_subset(ks, lo, hi, seg.comp_in, u)
        d = (ks[keep] - seg.comp_in).astype(np.float64)
        a = float(np.max(lo[keep] - u * d)) if keep.any() else float(lo[0])
        b = float(np.min(hi[keep] + 1.0 - u * d)) if keep.any() else float(lo[0] + 1)
        res = {**res, "raw_in": 0.5 * (a + b) / float(raw_fps),
               "interval_floor": [a / float(raw_fps), b / float(raw_fps)] if b >= a else None,
               "interval_both": None, "margin_ms": max(0.0, 0.5 * (b - a)) / float(raw_fps) * 1000.0}
    warnings += _fill_phase_fields(seg, fm, res, comp_fps, raw_fps, cfg, phase)
    dlog.record("phase_solve", "raw_in", segment=seg.id, source="pipeline", speed=v, n_constraints=int(len(ks)),
                raw_in_seconds=seg.raw_in_seconds, interval_floor=seg.raw_in_interval,
                interval_both=seg.raw_in_interval_both, margin_ms=seg.ae_margin_ms, slack=res.get("slack"),
                tie_frames=seg.tie_frames, dropped=dropped, **_slack_evidence(seg, comp_fps, raw_fps, cfg))
    return warnings


def _adopt_segment_phase(seg: Segment, fm: FrameMap, ks: np.ndarray, lo: np.ndarray, hi: np.ndarray,
                         comp_fps: Fraction, raw_fps: Fraction, cfg: Config, dlog: DecisionLog, phase) -> list[str]:
    """segment.py already phase-solved this segment on its own constraint set (which also knows its
    excluded and blend frames): keep that solution, validate it against the FrameMap and fill the
    derived fields. Frames whose AE-rule RAW frame falls outside their soft range are listed."""
    warnings: list[str] = []
    name = f"S{seg.id:02d}"
    v = float(seg.speed)
    ties = {int(k) for k in seg.tie_frames}
    viol = []
    for k, a, b in zip(ks.tolist(), lo.tolist(), hi.tolist()):
        j = int(phase.ae_frame(float(seg.raw_in_seconds), v, int(k), int(seg.comp_in), comp_fps, raw_fps))
        if not (a <= j <= b) and k not in ties:
            viol.append(int(k))
    if viol:
        seg.notes = _append_note(seg.notes, f"frames outside their soft range at this raw_in: {_ranges_str(viol)}")
        warnings.append(f"{name}: {len(viol)} matched frame(s) outside their soft RAW range at the segmentation's "
                        f"raw_in ({_ranges_str(viol)})")
    a, b = (float(x) for x in seg.raw_in_interval)
    margin = seg.ae_margin_ms
    if margin is None:
        margin = max(0.0, min(float(seg.raw_in_seconds) - a, b - float(seg.raw_in_seconds))) * 1000.0
    res = {"raw_in": float(seg.raw_in_seconds), "interval_floor": [a, b], "interval_both": seg.raw_in_interval_both,
           "margin_ms": margin, "tie_frames": sorted(ties)}
    warnings += _fill_phase_fields(seg, fm, res, comp_fps, raw_fps, cfg, phase)
    dlog.record("phase_solve", "raw_in", segment=seg.id, source="segment", speed=v, n_constraints=int(len(ks)),
                raw_in_seconds=seg.raw_in_seconds, interval_floor=seg.raw_in_interval,
                interval_both=seg.raw_in_interval_both, margin_ms=seg.ae_margin_ms, tie_frames=seg.tie_frames,
                violations=viol, **_slack_evidence(seg, comp_fps, raw_fps, cfg))
    return warnings


def _fill_phase_fields(seg: Segment, fm: FrameMap, res: dict, comp_fps: Fraction, raw_fps: Fraction, cfg: Config,
                       phase) -> list[str]:
    """Write a phase solution into the segment (9-decimal seconds), mark tie frames in the FrameMap,
    derive raw_in_frame / raw_out_frame with the AE rule. raw_in is re-placed over the WHOLE layer
    [comp_in, comp_out) inside the solved interval (floor∩round, else floor): the midpoint of the breakpoint
    cell with the most slack for every frame (FX-10; the solve only saw the frames up to its last
    constraint). ae_margin_ms = the exact floor-rule slack of the written raw_in over every frame."""
    warnings: list[str] = []
    v = float(seg.speed)
    raw_in = float(res["raw_in"])
    fl = res.get("interval_floor")
    both = res.get("interval_both")
    allowed = both or fl
    if allowed and v > 0 and float(allowed[1]) > float(allowed[0]) and \
            float(allowed[0]) - 1e-9 <= raw_in <= float(allowed[1]) + 1e-9:
        raw_in = float(_ps.place_raw_in(allowed, seg.comp_in, seg.comp_out, v, comp_fps, raw_fps,
                                        round_rule=bool(both))["raw_in"])
    seg.raw_in_seconds = fmt_seconds(raw_in)
    seg.raw_in_interval = [fmt_seconds(fl[0]), fmt_seconds(fl[1])] if fl else None
    seg.raw_in_interval_both = [fmt_seconds(both[0]), fmt_seconds(both[1])] if both else None
    ties = sorted({int(k) for k in (res.get("tie_frames") or [])} | {int(k) for k in seg.tie_frames})
    seg.tie_frames = ties
    for k in ties:
        if 0 <= k < fm.n:
            fm.tie[k] = True
    _refresh_phase_after_move(seg, fm, comp_fps, raw_fps, phase)
    if seg.ae_margin_ms is None and res.get("margin_ms") is not None:
        seg.ae_margin_ms = round(float(res["margin_ms"]), 6)
    # AE-rule safety is judged on the FINAL segments (after the audio-informed phase) in
    # flag_ae_rule_sensitive(); nothing to report here
    return warnings


def _group_shift_s(seg: Segment, c0: int, comp_fps: Fraction) -> float:
    """RAW seconds a time-line member's raw_in lies after the line's raw_in at c0: v·(comp_in − c0)/comp_fps."""
    return float(seg.speed) * float(Fraction(int(seg.comp_in) - int(c0)) / Fraction(comp_fps))


def time_line_groups(segments: list[Segment], dlog: DecisionLog | None = None) -> list[list[Segment]]:
    """The time-tied groups of the segmentation (``Segment.time_line``, FX-04 2): segments with the same group id
    that show ONE RAW time line. A group is used only as maximal runs of >= 2 ADJACENT forward stretch members at
    the same speed with a raw_in (a member the segmentation re-solved on its own, a gap or another speed splits
    it; logged). Returns the runs in competitor order."""
    by_id: dict[int, list[Segment]] = {}
    for s in sorted(segments, key=lambda s: (s.comp_in, s.id)):
        if getattr(s, "time_line", None) is not None:
            by_id.setdefault(int(s.time_line), []).append(s)
    out: list[list[Segment]] = []
    for gid in sorted(by_id):
        run: list[Segment] = []
        runs: list[list[Segment]] = []
        for s in by_id[gid]:
            ok = (s.type == "raw" and segment_time_mode(s) != "remap" and s.time_mode != "remap"
                  and s.raw_in_seconds is not None and s.speed is not None and math.isfinite(float(s.speed))
                  and float(s.speed) > 0 and bool(s.raw_in_interval))
            if ok and run and int(run[-1].comp_out) == int(s.comp_in) and float(run[-1].speed) == float(s.speed):
                run.append(s)
                continue
            if len(run) > 1:
                runs.append(run)
            run = [s] if ok else []
        if len(run) > 1:
            runs.append(run)
        if dlog is not None and (len(runs) != 1 or sum(len(r) for r in runs) != len(by_id[gid])):
            dlog.record("phase_solve", "time_line_split", time_line=gid,
                        members=[s.id for s in by_id[gid]], runs=[[s.id for s in r] for r in runs])
        out.extend(runs)
    return sorted(out, key=lambda r: (r[0].comp_in, r[0].id))


def _group_interval(group: list[Segment], comp_fps: Fraction) -> tuple[list[float] | None, list[float] | None]:
    """(floor, floor∩round) raw_in intervals of a time-line group at its first member's comp_in: the
    intersection of every member's own interval shifted back along the line (one shared solve gives the same
    interval up to the 9-decimal rounding; floor∩round only when every member has one)."""
    c0 = int(group[0].comp_in)
    fl = [-math.inf, math.inf]
    both: list[float] | None = [-math.inf, math.inf]
    for s in group:
        sh = _group_shift_s(s, c0, comp_fps)
        fl = [max(fl[0], float(s.raw_in_interval[0]) - sh), min(fl[1], float(s.raw_in_interval[1]) - sh)]
        if both is not None and s.raw_in_interval_both:
            both = [max(both[0], float(s.raw_in_interval_both[0]) - sh),
                    min(both[1], float(s.raw_in_interval_both[1]) - sh)]
        else:
            both = None
    if not (fl[1] > fl[0]):
        return None, None
    if both is not None and not (both[1] > both[0]):
        both = None
    return fl, both


def _set_group_raw_in(group: list[Segment], raw_in0: float, fm: FrameMap, comp_fps: Fraction, raw_fps: Fraction,
                      phase) -> None:
    """Write one line's raw_in into every member: raw_in_i = raw_in0 + v·(comp_in_i − c0)/comp_fps as a 9-decimal
    value; each member's exact slack (ae_margin_ms) and tie frames are then recomputed over its own frames."""
    c0 = int(group[0].comp_in)
    for s in group:
        s.raw_in_seconds = fmt_seconds(float(raw_in0) + _group_shift_s(s, c0, comp_fps))
        _refresh_phase_after_move(s, fm, comp_fps, raw_fps, phase)


def place_time_lines(segments: list[Segment], fm: FrameMap, comp_fps: Fraction, raw_fps: Fraction, cfg: Config,
                     dlog: DecisionLog, phase=None) -> list[str]:
    """Re-place every time-tied group as ONE line (DESIGN §5 segment.py time ties, §7.3): solve_segment_phase
    placed each member in the breakpoint cells of its OWN frames, so the members of one RAW line could drift
    apart by up to the interval width (two layers of one continuous clip showing different sub-frame phases).
    Here the line's raw_in at the first member's comp_in is the max-min-slack cell midpoint of EVERY frame of
    the whole group inside the members' common interval (floor∩round when all have it, else floor;
    ``phase_solve.place_raw_in``), and every member gets that line at its own comp_in (one common shift). Each
    member's exact slack is then checked on its own layer (ae_margin_ms). Returns warnings (none expected)."""
    if phase is None:
        from . import phase_solve as phase
    warnings: list[str] = []
    for group in time_line_groups(segments, dlog):
        c0, c1 = int(group[0].comp_in), int(group[-1].comp_out)
        v = float(group[0].speed)
        fl, both = _group_interval(group, comp_fps)
        ids = [s.id for s in group]
        if fl is None:
            warnings.append(f"time line S{ids[0]:02d}-S{ids[-1]:02d}: the members' raw_in intervals do not overlap; "
                            "each keeps its own phase")
            dlog.record("phase_solve", "time_line_skipped", segments=ids, reason="no common raw_in interval")
            continue
        allowed = both or fl
        before = [s.raw_in_seconds for s in group]
        p = _ps.place_raw_in(allowed, c0, c1, v, comp_fps, raw_fps, round_rule=bool(both))
        _set_group_raw_in(group, float(p["raw_in"]), fm, comp_fps, raw_fps, phase)
        dlog.record("phase_solve", "time_line_placed", segments=ids, comp_range=[c0, c1], speed=v,
                    interval=[round(allowed[0], 9), round(allowed[1], 9)], rule="both" if both else "floor",
                    raw_in=round(float(p["raw_in"]), 9), cell_half_frames=round(float(p["half"]), 12),
                    raw_in_before=before, raw_in_after=[s.raw_in_seconds for s in group],
                    ae_margin_ms=[s.ae_margin_ms for s in group])
    return warnings


def _slack_evidence(seg: Segment, comp_fps: Fraction, raw_fps: Fraction, cfg: Config) -> dict:
    """Decision-log fields of the AE floor-rule slack of a solved segment (FX-10)."""
    info = phase_slack(seg, comp_fps, raw_fps)
    if info is None:
        return {"ae_phase": "n/a"}
    return {"ae_phase": ae_phase_class(info, cfg), "ae_slack_frames": round(info["slack_frames"], 12),
            "ae_slack_k": info["k"], "ae_cell_half_frames": round(info["cell_half"], 12),
            "ae_best_slack_frames": None if info["best"] is None else round(info["best"], 12),
            "ae_video_pinned": info["video_pinned"]}


def time_line_spans(segments: list[Segment]) -> dict[int, tuple[int, int]]:
    """{segment id: (c0, c1)} the competitor range of the time line each time-tied member belongs to."""
    return {int(s.id): (int(g[0].comp_in), int(g[-1].comp_out)) for g in time_line_groups(segments) for s in g}


def phase_slack(seg: Segment, comp_fps: Fraction, raw_fps: Fraction,
                line: tuple[int, int] | None = None) -> dict | None:
    """AE floor-rule slack of a 'raw' stretch segment as written (DESIGN §2.1, FX-10), or None (no raw_in,
    remap / freeze / reverse: their keys are judged by the export).

    slack        exact minimum over EVERY frame of [comp_in, comp_out) of the distance of raw_fps·(raw_in +
                 v·(t_k − t_in)) to the nearest integer (RAW frames, Fraction; raw_in / v as written)
    k            the frame at that minimum
    cell_half    half the breakpoint cell (of every frame) around raw_in: the most slack any raw_in showing
                 exactly the same frames can have; cell_ms its width
    best         the most slack any raw_in of the solved interval (floor∩round, else floor) can have = half its
                 widest cell (None without an interval)
    video_pinned no breakpoint inside that interval: the measured frames pin raw_in to ONE cell

    ``line`` = (c0, c1): the segment is a member of a time-tied group spanning comp frames [c0, c1)
    (``time_line_spans``) whose raw_in follows the group's ONE line: the cell / best / pinned of that line
    (breakpoints of every frame of the group) decide, the slack stays the layer's own."""
    if seg.type != "raw" or seg.raw_in_seconds is None or segment_time_mode(seg) == "remap" or seg.time_mode == "remap":
        return None
    v = float(seg.speed)
    if not (math.isfinite(v) and v > 0) or seg.comp_out <= seg.comp_in:
        return None
    s, k = _ps.exact_min_slack(seg.raw_in_seconds, v, seg.comp_in, seg.comp_in, seg.comp_out, comp_fps, raw_fps)
    c0, c1, sh = int(seg.comp_in), int(seg.comp_out), 0.0
    if line is not None and int(line[0]) <= c0 and c1 <= int(line[1]) and (int(line[0]), int(line[1])) != (c0, c1):
        c0, c1 = int(line[0]), int(line[1])
        sh = _group_shift_s(seg, c0, comp_fps)
    lc = _ps.layer_cell(float(seg.raw_in_seconds) - sh, c0, c1, v, comp_fps, raw_fps)
    allowed = seg.raw_in_interval_both or seg.raw_in_interval
    best, video_pinned = None, False
    if allowed and float(allowed[1]) > float(allowed[0]):
        p = _ps.place_raw_in([float(allowed[0]) - sh, float(allowed[1]) - sh], c0, c1, v, comp_fps, raw_fps,
                             round_rule=bool(seg.raw_in_interval_both))
        best, video_pinned = float(p["best_half"]), bool(p["pinned"])
    return {"slack": s, "slack_frames": float(s), "slack_ms": float(s / Fraction(raw_fps)) * 1000.0, "k": int(k),
            "cell_half": float(lc["half"]), "cell_ms": (float(lc["cell"][1]) - float(lc["cell"][0])) * 1000.0,
            "best": best, "video_pinned": video_pinned}


def ae_phase_class(info: dict | None, cfg: Config) -> str:
    """'ok' (exact slack >= cfg.ae_slack_tol_frames); 'pinned': below it because the breakpoint cell raw_in
    lies in is itself narrower than 2 x the tolerance -- the frame-rate cadence pins the phase (by the
    measured frames, or by the audio in-point inside a seconds-wide static interval) and raw_in keeps at
    least half of that cell's slack: maximal information, not a risk once exported frame-exact; 'razor': below
    it although its cell allows more (raw_in next to a breakpoint of some frame -- the real run's S32 k594,
    S26 k440): a real razor-edge risk; 'n/a': no stretch phase."""
    if info is None:
        return "n/a"
    tol = float(getattr(cfg, "ae_slack_tol_frames", 0.01))
    s = float(info["slack"])
    if s >= tol:
        return "ok"
    h = float(info["cell_half"])
    if h < tol and s >= 0.5 * h:
        return "pinned"
    return "razor"


def ae_rule_sensitive(seg: Segment, cfg: Config, comp_fps: Fraction, raw_fps: Fraction,
                      line: tuple[int, int] | None = None) -> bool:
    """A real AE timing risk (FX-10): the exact floor-rule slack of the written raw_in is below
    cfg.ae_slack_tol_frames although its breakpoint cell allows more ('razor'), or the phase is pinned by
    the cadence but the configured --ae-time-mode keeps the layer in stretch / remap mode (no frame-exact
    export removes the risk). A pinned phase exported frame-exact is information, not a risk; no
    floor∩round overlap alone is not a risk either (AE samples with the floor rule). ``line``: see phase_slack
    (a time-tied member pinned by its group's line is pinned, not razor)."""
    cls = ae_phase_class(phase_slack(seg, comp_fps, raw_fps, line), cfg)
    if cls == "razor":
        return True
    return cls == "pinned" and str(getattr(cfg, "ae_time_mode", "auto") or "auto") in ("stretch", "remap")


def flag_ae_rule_sensitive(segments: list[Segment], cfg: Config, comp_fps: Fraction, raw_fps: Fraction) -> list[str]:
    """Tag the AE-rule-sensitive segments (``ae_rule_sensitive``) in their notes (and only them) and return
    ONE aggregated warning. Cadence-pinned phases are NOT warnings: the report lists them as information
    ('phase pinned by cadence (±0.083 ms)') and the export makes those layers frame-exact."""
    rows = []
    mode = str(getattr(cfg, "ae_time_mode", "auto") or "auto")
    tol = float(getattr(cfg, "ae_slack_tol_frames", 0.01))
    spans = time_line_spans(segments)
    for s in segments:
        s.notes = "; ".join(p for p in (s.notes or "").split("; ")
                            if p and p != "AE-rule-sensitive" and not p.startswith("AE-rule-sensitive ("))
        info = phase_slack(s, comp_fps, raw_fps, spans.get(int(s.id)))
        if ae_rule_sensitive(s, cfg, comp_fps, raw_fps, spans.get(int(s.id))):
            s.notes = _append_note(s.notes, f"AE-rule-sensitive (slack {info['slack_ms']:.6f} ms at frame {info['k']})")
            rows.append((s.id, info))
    if not rows:
        return []
    shown = ", ".join(f"S{i:02d} {inf['slack_ms']:.6f} ms @ {inf['k']}" for i, inf in rows[:12]) + \
        (f" (+{len(rows) - 12} more)" if len(rows) > 12 else "")
    how = ("exported frame-exact (time-remap HOLD keys at j + 0.25)" if mode in ("auto", "frames") else
           f"kept in {mode} mode as requested: After Effects may show a neighbouring RAW frame there "
           "(--ae-time-mode auto exports them frame-exact)")
    return [f"{len(rows)} segment(s) have an AE floor-rule slack below {tol:g} RAW frame at the written raw_in "
            f"({shown}); {how}"]


def _append_note(notes: str, extra: str) -> str:
    if not notes:
        return extra
    if extra in notes:
        return notes
    return f"{notes}; {extra}"


# ---------------------------------------------------------------------------------------------
# Audio-informed phase (S6, DESIGN §7 D3)
# ---------------------------------------------------------------------------------------------

AUDIO_PHASE_NARROW_S = 0.1       # analyze_segments_audio searches the per-segment lag within +-100 ms
AUDIO_PHASE_WIDE_MAX_S = 60.0    # cap of the half-width of the wider search for static / ambiguous segments
AUDIO_PHASE_WIDE_PAD_S = 0.02    # the wide search reaches this far past the feasible range on both sides
AUDIO_PHASE_MARGIN_FRAC = 0.05   # D3 margin: 5 % of the breakpoint cell (at least ae_slack_tol_frames, at most its half)
AUDIO_PHASE_WIDE_GAIN = 0.02     # a wide-search peak must beat a strong narrow peak by this much
AUDIO_PHASE_MIN_RANGE_S = 0.25   # shortest audio range the wide search correlates
_AE_EPS = 1e-9


def audio_phase_margin(cell_frames: float, tol_frames: float = 0.01) -> float:
    """Margin (RAW frames) the audio-informed raw_in keeps from the edges of its breakpoint cell (DESIGN §7
    D3, FX-10): ``min(cell / 2, max(5 % of the cell, tol_frames))``. Expressed in CELLS -- the pieces of the
    feasible interval between the floor-rule breakpoints of EVERY frame of the layer -- never in integer
    milliseconds: 1 ms is 24/1001 frame of a 23.976 source, so a raw_in 1.000 ms from a binding edge puts the
    frame 30 comp frames later exactly on a frame boundary (the real run's S26 k440). The tolerance gets
    phase_solve.TAU (1e-6 frame) on top so the 9-decimal rounding of raw_in (<= 3e-8 frame) cannot take the
    slack below it. A cell narrower than that gets its midpoint (the most slack it has)."""
    w = max(0.0, float(cell_frames))
    return min(w / 2.0, max(AUDIO_PHASE_MARGIN_FRAC * w, float(tol_frames) + _ps.TAU))


def audio_phase_interval(seg: Segment) -> tuple[list[float] | None, str]:
    """The interval the audio-informed raw_in must stay in: floor∩round when it exists, else floor."""
    if seg.raw_in_interval_both:
        return [float(seg.raw_in_interval_both[0]), float(seg.raw_in_interval_both[1])], "both"
    if seg.raw_in_interval:
        return [float(seg.raw_in_interval[0]), float(seg.raw_in_interval[1])], "floor"
    return None, ""


def _pre_segment_columns(fm: FrameMap) -> dict[str, np.ndarray]:
    """refine's own measurement (segment.py keeps it as 'pre_segment_*'; DESIGN §7 D4), else the
    current columns."""
    d = fm.__dict__["d"]
    return {k: np.asarray(d.get("pre_segment_" + k, d[k])) for k in ("status", "raw", "raw_lo", "raw_hi", "flip")}


def preserved_frames_interval(seg: Segment, fm: FrameMap, raw_in_s: float, comp_fps: Fraction, raw_fps: Fraction,
                              both: bool) -> tuple[float, float, int]:
    """raw_in range (seconds) that keeps every frame of the segment the current raw_in shows correctly
    (AE floor rule; with ``both`` also round-to-nearest) on a RAW frame inside refine's measured range
    [raw_lo, raw_hi]. Returns (lo_s, hi_s, frames used). Moving raw_in inside it never changes a frame
    that criterion 3 counts as exact."""
    k0, k1 = max(0, int(seg.comp_in)), min(fm.n, int(seg.comp_out))
    if k1 <= k0:
        return -math.inf, math.inf, 0
    cols = _pre_segment_columns(fm)
    ks = np.arange(k0, k1)
    rf = float(Fraction(raw_fps))
    u = float(seg.speed) * float(Fraction(raw_fps) / Fraction(comp_fps))
    d = (ks - int(seg.comp_in)).astype(np.float64)
    x = rf * float(raw_in_s)
    lo, hi = cols["raw_lo"][ks].astype(np.int64), cols["raw_hi"][ks].astype(np.int64)
    rw = cols["raw"][ks].astype(np.int64)
    lo = np.where(lo >= 0, np.minimum(lo, rw), rw)
    hi = np.where(hi >= 0, np.maximum(hi, rw), rw)
    meas = (cols["status"][ks] == Status.MATCH) & (cols["flip"][ks] == bool(seg.flip_h)) & (rw >= 0)
    j_f = np.floor(x + u * d + _AE_EPS)
    sel_f = meas & (j_f >= lo) & (j_f <= hi)
    lows = [lo[sel_f] - u * d[sel_f]]
    highs = [hi[sel_f] + 1.0 - u * d[sel_f] - 2 * _AE_EPS]
    n = int(sel_f.sum())
    if both:
        j_r = np.floor(x + u * d + 0.5)
        sel_r = meas & (j_r >= lo) & (j_r <= hi)
        lows.append(lo[sel_r] - 0.5 - u * d[sel_r])
        highs.append(hi[sel_r] + 0.5 - u * d[sel_r] - 2 * _AE_EPS)
    lo_all, hi_all = np.concatenate(lows), np.concatenate(highs)
    a = float(lo_all.max()) / rf if lo_all.size else -math.inf
    b = float(hi_all.min()) / rf if hi_all.size else math.inf
    return a, b, n


def _sliding_ncc(c: np.ndarray, r: np.ndarray) -> np.ndarray:
    """Normalised correlation of ``c`` (length n) with every length-n window of ``r`` (both mean-removed
    per window): array of length len(r) - n + 1; entry o compares c[i] with r[o + i]."""
    import scipy.fft as sfft
    c = np.asarray(c, np.float64)
    r = np.asarray(r, np.float64)
    n, m = c.size, r.size
    if n < 2 or m < n:
        return np.zeros(0)
    c0 = c - c.mean()
    ec = float(np.dot(c0, c0))
    if ec <= 1e-18:
        return np.zeros(m - n + 1)
    N = sfft.next_fast_len(m + n, real=True)
    num = sfft.irfft(sfft.rfft(r, N) * np.conj(sfft.rfft(c0, N)), N)[: m - n + 1]
    cs = np.concatenate([[0.0], np.cumsum(r)])
    cs2 = np.concatenate([[0.0], np.cumsum(r * r)])
    s1, s2 = cs[n:] - cs[:-n], cs2[n:] - cs2[:-n]
    den = np.sqrt(np.maximum(s2 - s1 * s1 / n, 0.0) * ec)
    return np.where(den > 1e-12, num / np.maximum(den, 1e-300), 0.0)


def _segment_audio_range(seg: Segment, comp_fps: Fraction, sr: int, n_comp: int) -> tuple[int, int]:
    """Comp audio samples [a, b) of a segment's own audio (J/L offsets applied, crossfade overlaps
    excluded) -- the range analyze_segments_audio measures."""
    def tr(t: dict | None) -> int:
        return int(t.get("duration_frames") or 0) if t and str(t.get("type", "")) == "crossfade" else 0
    au = seg.audio or {}
    din, dout = tr(seg.transition_in), tr(seg.transition_out)
    k_a = seg.comp_in + (din if din else int(au.get("in_offset_frames") or 0))
    k_b = seg.comp_out - (dout if dout else -int(au.get("out_offset_frames") or 0))
    fr = Fraction(comp_fps)
    a = max(0, int(round(Fraction(int(k_a)) * sr / fr)))
    b = min(int(n_comp), int(round(Fraction(int(k_b)) * sr / fr)))
    return a, b


def wide_audio_lag(seg: Segment, comp_y: np.ndarray, raw_y: np.ndarray, sr: int, comp_fps: Fraction,
                   max_lag_s: float, resample: Callable | None = None,
                   centre_lag_s: float = 0.0) -> tuple[float, float] | None:
    """Lag (s, positive = the RAW-rebuilt audio is LATE, xcorr_lag's convention) and peak NCC of a
    stretch segment's rebuilt audio against the competitor within centre_lag_s +- max_lag_s (lags are
    relative to the segment's current raw_in; ``centre_lag_s`` centres the search on the feasible
    interval rather than on raw_in): the rebuilt track is rendered over the segment's audio range
    shifted by centre_lag_s and widened by max_lag_s on both sides, and the competitor range slides
    across it, so large lags keep the full overlap. The integer-sample peak is then refined on a
    lag-compensated render with ``audio_align.xcorr_lag`` (band-limited sub-sample peak; its NCC is the
    returned peak, so wide-band audio at a half-sample offset is not under-scored). None when the
    segment has too little audio."""
    from . import audio_align
    if resample is None:
        resample = audio_align.resample_at
    comp = np.asarray(comp_y, np.float32).reshape(-1)
    raw = np.asarray(raw_y, np.float32).reshape(-1)
    if comp.size == 0 or raw.size == 0 or seg.raw_in_seconds is None:
        return None
    a, b = _segment_audio_range(seg, comp_fps, sr, comp.size)
    if b - a < int(AUDIO_PHASE_MIN_RANGE_S * sr):
        return None
    L = int(round(max(0.0, float(max_lag_s)) * sr))
    v = float(seg.speed)
    t_in = float(Fraction(int(seg.comp_in)) / Fraction(comp_fps))
    cutoff = min(1.0, 1.0 / max(abs(v), 1e-6))

    def render(n0: int, n1: int, shift_s: float = 0.0) -> np.ndarray:
        t = np.arange(n0, n1, dtype=np.float64) / sr + shift_s
        return resample(raw, (float(seg.raw_in_seconds) + v * (t - t_in)) * sr, cutoff=cutoff)

    c0 = float(centre_lag_s)
    ncc = _sliding_ncc(comp[a:b], render(a - L, b + L, c0))
    if ncc.size == 0:
        return None
    i = int(np.argmax(ncc))
    off = 0.0
    if 0 < i < ncc.size - 1:
        ym, y0, yp = float(ncc[i - 1]), float(ncc[i]), float(ncc[i + 1])
        den = ym - 2.0 * y0 + yp
        if den < 0:
            off = float(np.clip(0.5 * (ym - yp) / den, -0.5, 0.5))
    lag = c0 + (i + off - L) / sr
    # rebuilt(t) ~ comp(t - lag)  =>  rebuilt(t + lag) ~ comp(t): measure what is left on that render
    delta, peak = audio_align.xcorr_lag(comp[a:b], render(a, b, lag), sr, 2.0 / sr + 1e-4)
    if peak >= float(ncc[i]):
        return lag + float(delta), float(np.clip(peak, -1.0, 1.0))
    return lag, float(np.clip(ncc[i], -1.0, 1.0))


def _refresh_phase_after_move(seg: Segment, fm: FrameMap, comp_fps: Fraction, raw_fps: Fraction, phase) -> None:
    """Derived phase fields after raw_in was (re)placed: raw_in/out frames (AE rule), ae_margin_ms = the
    exact floor-rule slack of the written raw_in over EVERY frame of the segment (ms, FX-10), timing-tie
    frames at the new raw_in."""
    v = float(seg.speed)
    seg.raw_in_frame = int(phase.ae_frame(seg.raw_in_seconds, v, seg.comp_in, seg.comp_in, comp_fps, raw_fps))
    seg.raw_out_frame = int(phase.ae_frame(seg.raw_in_seconds, v, seg.comp_out - 1, seg.comp_in, comp_fps, raw_fps))
    if math.isfinite(v) and v > 0 and seg.comp_out > seg.comp_in:
        sl, _k = _ps.exact_min_slack(seg.raw_in_seconds, v, seg.comp_in, seg.comp_in, seg.comp_out, comp_fps, raw_fps)
        seg.ae_margin_ms = round(float(sl / Fraction(raw_fps)) * 1000.0, 6)
    ks, lo, hi = segment_constraints(seg, fm)
    if len(ks):
        tie_slack = float(getattr(phase, "TIE_SLACK", 1e-4))
        u = v * float(Fraction(raw_fps) / Fraction(comp_fps))
        pos = float(Fraction(raw_fps)) * float(seg.raw_in_seconds) + u * (ks - int(seg.comp_in)).astype(np.float64)
        slack = np.minimum(pos - lo, hi + 1.0 - pos)
        new_ties = {int(k) for k in ks[(slack >= -PHASE_TAU) & (slack < tie_slack)]}
        if new_ties:
            seg.tie_frames = sorted(set(int(k) for k in seg.tie_frames) | new_ties)
            for k in new_ties:
                if 0 <= k < fm.n:
                    fm.tie[k] = True


def audio_informed_phase(segments: list[Segment], audio_result: dict, fm: FrameMap, comp_y: np.ndarray | None,
                         raw_y: np.ndarray | None, sr: int, comp_fps: Fraction, raw_fps: Fraction, cfg: Config,
                         dlog: DecisionLog, phase=None, resample: Callable | None = None,
                         av_offset_s: float = 0.0) -> tuple[list[int], list[str]]:
    """DESIGN §7 D3: pick raw_in inside its feasible interval from the sample-precise audio lag.

    The video phase solve leaves raw_in at the midpoint of a breakpoint cell (the centre of the floor∩round
    interval for exact frames), a quarter RAW frame after the frame boundary an NLE in-point sits on (8.3 ms
    at 30p, 10.4 ms at 24p). For every 'raw' stretch segment whose first-pass audio correlation is >=
    cfg.verify_audio_strong_corr with no audio exception, the target ``raw_in + v * residual`` (lag_ms = the
    residual lag after the run's A/V offset ``av_offset_s`` (D9); > 0 = the rebuilt audio is late, i.e.
    raw_in too small) is placed inside raw_in_interval_both (else raw_in_interval) ∩ the range that keeps
    every correctly shown matched frame (refine's measurement) on its RAW frame, in BREAKPOINT CELLS of
    every frame of the layer (FX-10, ``phase_solve.place_raw_in``): the cell containing the target, or the
    nearest one, and the target clamped to ``audio_phase_margin`` (5 % of that cell, at least the slack
    tolerance, at most its half) from its edges -- never an integer-millisecond margin, so no frame of the
    layer lands on a frame boundary (a cadence-narrow cell gets its midpoint: pinned by the audio). A target
    outside that video-feasible range by more than cfg.audio_lag_tol_ms (competitor time) does not move
    raw_in at all (the audio says nothing usable about the phase); those segments are listed in ONE
    run-level warning. Segments whose interval is wider than +-100 ms in competitor time (static /
    ambiguous-identical shots) also get a wider search, centred on that feasible range (+ the offset) and
    covering all of it (half-width capped at AUDIO_PHASE_WIDE_MAX_S).

    A TIME-TIED group (``time_line_groups``: segments showing one RAW line) moves as ONE line: its residual is
    the weighted mean (audio seconds x corr^2) of its confidently correlated members' residuals -- which must
    agree within cfg.audio_lag_tol_ms, else the group keeps its video phase --, the feasible range is the
    intersection of every member's range shifted along the line, the target is placed in the breakpoint cells
    of every frame of the whole group, and every member gets the same shift (the members never drift apart).

    Sets seg.audio['phase_source'] ('audio' when the audio target placed raw_in | 'video') and seg.audio['lag_ms_video'] (the
    first-pass residual); the caller re-runs analyze_segments_audio so lag_ms becomes the residual at the
    new raw_in. Returns (ids moved, warnings)."""
    if phase is None:
        from . import phase_solve as phase
    per = (audio_result or {}).get("segments") or {}
    measured = (audio_result or {}).get("_measured") or {}
    status = (audio_result or {}).get("status")
    strong = float(getattr(cfg, "verify_audio_strong_corr", 0.8))
    comp = np.zeros(0, np.float32) if comp_y is None else np.asarray(comp_y, np.float32).reshape(-1)
    raw = np.zeros(0, np.float32) if raw_y is None else np.asarray(raw_y, np.float32).reshape(-1)
    moved: list[int] = []
    warnings: list[str] = []
    far: list[tuple[list[int], float]] = []    # (segments, ms outside the feasible range): kept at the video phase
    tol_ms = float(getattr(cfg, "audio_lag_tol_ms", 10.0))
    slack_tol = float(getattr(cfg, "ae_slack_tol_frames", 0.01))
    rf_f = float(Fraction(raw_fps))

    def evaluate(s: Segment) -> dict:
        """The segment's own D3 inputs: its audio candidate (lag s, corr, how) or None + why; for a stretch
        segment with a phase ('struct') its interval and the preserved-frames range at its current raw_in."""
        au = {**DEFAULT_SEG_AUDIO, **(s.audio or {})}
        upd = per.get(s.id, per.get(str(s.id))) or {}
        au.update({k: v for k, v in upd.items() if k in ("lag_ms", "corr", "exception")})
        au["lag_ms_video"] = au.get("lag_ms")
        au["phase_source"] = "video"
        s.audio = au
        ev: dict[str, Any] = {"segment": s.id, "lag_ms_video": au.get("lag_ms"), "corr": au.get("corr"),
                              "exception": au.get("exception"), "raw_in_video": s.raw_in_seconds}
        out: dict[str, Any] = {"seg": s, "ev": ev, "cand": None, "why": None, "struct": False}
        # ('audio_replaced' runs still try the wide search below: a run whose every segment is a static shot
        # misplaced by > 100 ms looks replaced to the +-100 ms search; the strong-corr gate keeps genuinely
        # replaced audio out)
        no_audio = f"run audio status {status}" if status == "no_audio" else None
        v = float(s.speed) if s.speed is not None else float("nan")
        if segment_time_mode(s) == "remap" or s.time_mode == "remap" or not math.isfinite(v) or v <= 0:
            out["why"] = no_audio or "not a stretch segment"
            return out
        if s.raw_in_seconds is None:
            out["why"] = no_audio or "no raw_in"
            return out
        interval, kind = audio_phase_interval(s)
        if interval is None or interval[1] <= interval[0]:
            out["why"] = no_audio or "no feasible raw_in interval"
            return out
        old = float(s.raw_in_seconds)
        p_lo, p_hi, n_keep = preserved_frames_interval(s, fm, old, comp_fps, raw_fps, kind == "both")
        lo_e, hi_e = max(interval[0], p_lo), min(interval[1], p_hi)
        out.update(v=v, old=old, interval=interval, kind=kind, width=interval[1] - interval[0], p_lo=p_lo, p_hi=p_hi,
                   n_keep=n_keep, lo_e=lo_e, hi_e=hi_e, struct=True)
        if no_audio:
            out["why"] = no_audio
            return out
        exc = au.get("exception")
        if exc in ("not_in_raw", "no_audio", "pitch_preserved"):
            out["why"] = f"audio exception {exc}"
            return out
        if au.get("line"):
            out["why"] = "its audio follows an audio line, not its picture (FX-14)"
            return out
        cand = None
        if exc is None and au.get("lag_ms") is not None and au.get("corr") is not None and float(au["corr"]) >= strong:
            cand = (float(au["lag_ms"]) / 1000.0, float(au["corr"]), "xcorr")
        half_comp_s = 0.5 * out["width"] / v
        if half_comp_s > AUDIO_PHASE_NARROW_S and comp.size and raw.size:
            # centred on the reachable range (not on raw_in) and covering all of it: an in-point anywhere in
            # a wide ambiguous interval is found even when raw_in sits off-centre
            c_lo, c_hi = (lo_e, hi_e) if hi_e > lo_e else (interval[0], interval[1])
            centre_lag = (0.5 * (c_lo + c_hi) - old) / v + float(av_offset_s)
            max_lag = min(0.5 * (c_hi - c_lo) / v + AUDIO_PHASE_WIDE_PAD_S, AUDIO_PHASE_WIDE_MAX_S)
            wide = wide_audio_lag(s, comp, raw, sr, comp_fps, max_lag, resample=resample, centre_lag_s=centre_lag)
            if wide is not None:
                wide = (wide[0] - float(av_offset_s), wide[1])           # residual after the run's offset
            ev["wide_search"] = {"max_lag_s": round(max_lag, 6), "centre_lag_ms": round(centre_lag * 1000.0, 3),
                                 "lag_ms": None if wide is None else round(wide[0] * 1000.0, 3),
                                 "corr": None if wide is None else round(wide[1], 4)}
            if wide is not None and wide[1] >= strong and (cand is None or wide[1] > cand[1] + AUDIO_PHASE_WIDE_GAIN):
                cand = (wide[0], wide[1], "xcorr_wide")
        if cand is None:
            out["why"] = f"audio not confidently aligned (corr {au.get('corr')} < {strong} or exception {exc})"
        out["cand"] = cand
        return out

    def skip(e: dict, reason: str, **extra: Any) -> None:
        dlog.record("phase_solve", "audio_phase_skipped", reason=reason, **extra, **e["ev"])

    def place(c0: int, c1: int, v: float, lo_e: float, hi_e: float, target: float, kind: str) -> dict | str:
        """D3 placement of a target over the comp frames [c0, c1) (FX-10 cells, margin in cells), or why not."""
        if (hi_e - lo_e) * rf_f <= 2 * _ps.SLACK_MERGE:
            return f"feasible range {max(0.0, hi_e - lo_e) * 1000:.6f} ms leaves no room to move"
        pl = _ps.place_raw_in([lo_e, hi_e], c0, c1, v, comp_fps, raw_fps, target_s=target,
                              margin=lambda w: audio_phase_margin(w, slack_tol), round_rule=kind == "both")
        c_lo, c_hi = (float(x) for x in pl["cell"])
        cell_f = (c_hi - c_lo) * rf_f
        return {"raw_in": float(pl["raw_in"]), "cell": (c_lo, c_hi), "cell_f": cell_f,
                "margin_f": min(pl["half"], audio_phase_margin(cell_f, slack_tol))}

    groups = time_line_groups(segments)
    first_of = {id(g[0]): g for g in groups}
    in_group = {id(s) for g in groups for s in g}
    for s in sorted(segments, key=lambda s: (s.comp_in, s.id)):
        if s.type != "raw":
            continue
        if id(s) in in_group and id(s) not in first_of:
            continue                                   # handled with its time line's first member
        unit = first_of.get(id(s), [s])
        evals = [evaluate(m) for m in unit]
        if len(unit) == 1:
            e = evals[0]
            if e["cand"] is None:
                skip(e, e["why"])
                continue
            lag_s, corr, how = e["cand"]
            v, old, lo_e, hi_e = e["v"], e["old"], e["lo_e"], e["hi_e"]
            target = old + v * lag_s
            out_ms = max(lo_e - target, target - hi_e, 0.0) / v * 1000.0
            e["ev"].update(raw_in_audio_target=round(target, 9), outside_ms=round(out_ms, 3),
                           av_offset_ms=round(float(av_offset_s) * 1000.0, 3))
            if out_ms > tol_ms:
                # the audio implies an in-point the picture rules out: keep the video placement (never shrink the
                # AE margin towards an edge the audio does not actually reach)
                far.append(([int(s.id)], out_ms if target > hi_e else -out_ms))
                skip(e, f"audio target {out_ms:.1f} ms outside the video-feasible range (> {tol_ms:g} ms)")
                continue
            pl = place(s.comp_in, s.comp_out, v, lo_e, hi_e, target, e["kind"])
            if isinstance(pl, str):
                skip(e, pl)
                continue
            c_lo, c_hi = pl["cell"]
            new = fmt_seconds(pl["raw_in"])
            if not (c_lo < new < c_hi):          # the 9-decimal rounding left a cell narrower than 1 ns
                skip(e, f"rounded raw_in outside its {pl['cell_f']:.3g}-frame breakpoint cell")
                continue
            clamped = abs(new - target) > 5e-10
            s.audio["phase_source"] = "audio"
            rec = dict(e["ev"], raw_in=new, shift_ms=round((new - old) * 1000.0, 6),
                       lag_ms_used=round(lag_s * 1000.0, 3), corr_used=round(corr, 4), source=how, interval=e["kind"],
                       interval_s=[round(e["interval"][0], 9), round(e["interval"][1], 9)],
                       cell_s=[round(c_lo, 9), round(c_hi, 9)], cell_frames=round(pl["cell_f"], 9),
                       margin_frames=round(pl["margin_f"], 9), margin_ms=round(pl["margin_f"] / rf_f * 1000.0, 6),
                       preserved_range_s=[None if not math.isfinite(e["p_lo"]) else round(e["p_lo"], 9),
                                          None if not math.isfinite(e["p_hi"]) else round(e["p_hi"], 9)],
                       preserved_frames=e["n_keep"], clamped=clamped, speed=v)
            if abs(new - old) <= 5e-10:
                dlog.record("phase_solve", "audio_phase", moved=False, **rec)
                continue
            s.raw_in_seconds = new
            _refresh_phase_after_move(s, fm, comp_fps, raw_fps, phase)
            rec.update(raw_in_frame=s.raw_in_frame, raw_out_frame=s.raw_out_frame, ae_margin_ms=s.ae_margin_ms)
            dlog.record("phase_solve", "audio_phase", moved=True, **rec)
            moved.append(int(s.id))
            if how == "xcorr_wide":
                s.notes = _append_note(s.notes, f"raw_in placed by a wide audio search (lag {lag_s * 1000:+.1f} ms "
                                                f"inside a {e['width'] * 1000:.0f} ms feasible interval)")
            continue

        # ---- a time-tied group: ONE line, one common shift ------------------------------------------
        ids = [m.id for m in unit]
        live = evals
        if not all(e["struct"] for e in live):
            for e in live:
                skip(e, e["why"] if not e["struct"] else "a member of its time line has no stretch phase", time_line=ids)
            continue
        c0, c1 = int(unit[0].comp_in), int(unit[-1].comp_out)
        v = live[0]["v"]
        contrib = [e for e in live if e["cand"] is not None]
        if not contrib:
            for e in live:
                skip(e, e["why"] or "no member of its time line is confidently aligned", time_line=ids)
            continue
        lags = np.array([e["cand"][0] for e in contrib], np.float64)
        wts = []
        for e in contrib:
            mm = measured.get(e["seg"].id, measured.get(str(e["seg"].id))) or {}
            dur = float(mm.get("dur_s") or e["seg"].length / float(Fraction(comp_fps)))
            wts.append(dur * e["cand"][1] ** 2)
        wts = np.asarray(wts, np.float64)
        lag_s = float(np.dot(wts, lags) / wts.sum())
        spread_ms = float(lags.max() - lags.min()) * 1000.0
        members = [{"segment": e["seg"].id, "lag_ms": round(e["cand"][0] * 1000.0, 3), "corr": round(e["cand"][1], 4),
                    "source": e["cand"][2], "weight": round(float(w), 6)} for e, w in zip(contrib, wts)]
        if spread_ms > tol_ms:
            for e in live:
                skip(e, f"its time line's members disagree by {spread_ms:.1f} ms (> {tol_ms:g} ms): one line cannot "
                        "follow both", time_line=ids, members=members)
            continue
        both = all(e["kind"] == "both" for e in live)
        lo_e, hi_e = -math.inf, math.inf
        for e in live:
            m = e["seg"]
            sh = _group_shift_s(m, c0, comp_fps)
            if both:
                a, b = e["lo_e"], e["hi_e"]
            else:
                a_i, b_i = (float(x) for x in m.raw_in_interval)
                p_lo, p_hi, _n = preserved_frames_interval(m, fm, e["old"], comp_fps, raw_fps, False)
                a, b = max(a_i, p_lo), min(b_i, p_hi)
            lo_e, hi_e = max(lo_e, a - sh), min(hi_e, b - sh)
        old0 = live[0]["old"]
        target = old0 + v * lag_s
        out_ms = max(lo_e - target, target - hi_e, 0.0) / v * 1000.0
        grp = {"time_line": ids, "members": members, "lag_ms_used": round(lag_s * 1000.0, 3),
               "members_spread_ms": round(spread_ms, 3), "raw_in_audio_target": round(target, 9),
               "outside_ms": round(out_ms, 3), "av_offset_ms": round(float(av_offset_s) * 1000.0, 3)}
        if not (hi_e > lo_e) or out_ms > tol_ms:
            if hi_e > lo_e:
                far.append((ids, out_ms if target > hi_e else -out_ms))
            for e in live:
                skip(e, (f"audio target {out_ms:.1f} ms outside the time line's video-feasible range (> {tol_ms:g} ms)"
                         if hi_e > lo_e else "the time line's members have no common feasible range"), **grp)
            continue
        pl = place(c0, c1, v, lo_e, hi_e, target, "both" if both else "floor")
        if isinstance(pl, str):
            for e in live:
                skip(e, pl, **grp)
            continue
        c_lo, c_hi = pl["cell"]
        news = [fmt_seconds(pl["raw_in"] + _group_shift_s(m, c0, comp_fps)) for m in unit]
        if not all(c_lo < x - _group_shift_s(m, c0, comp_fps) < c_hi for x, m in zip(news, unit)):
            for e in live:
                skip(e, f"rounded raw_in outside the time line's {pl['cell_f']:.3g}-frame breakpoint cell", **grp)
            continue
        new0 = pl["raw_in"]
        did_move = abs(new0 - old0) > 5e-10
        if did_move:
            _set_group_raw_in(unit, new0, fm, comp_fps, raw_fps, phase)
        for e in live:
            m = e["seg"]
            m.audio["phase_source"] = "audio"
            rec = dict(e["ev"], **grp, raw_in=m.raw_in_seconds, shift_ms=round((new0 - old0) * 1000.0, 6), own_audio=e["why"],
                       source="time_line", interval="both" if both else "floor",
                       cell_s=[round(c_lo, 9), round(c_hi, 9)], cell_frames=round(pl["cell_f"], 9),
                       margin_frames=round(pl["margin_f"], 9), margin_ms=round(pl["margin_f"] / rf_f * 1000.0, 6),
                       clamped=abs(new0 - target) > 5e-10, speed=v)
            if did_move:
                rec.update(raw_in_frame=m.raw_in_frame, raw_out_frame=m.raw_out_frame, ae_margin_ms=m.ae_margin_ms)
            dlog.record("phase_solve", "audio_phase", moved=did_move, **rec)
            if did_move:
                moved.append(int(m.id))
    if far:
        def lab(ids: list[int]) -> str:
            return f"S{ids[0]:02d}" if len(ids) == 1 else f"S{ids[0]:02d}-S{ids[-1]:02d} (one time line)"
        shown = ", ".join(f"{lab(i)} {d:+.1f} ms" for i, d in far[:12]) + (f" (+{len(far) - 12} more)" if len(far) > 12 else "")
        n_far = sum(len(i) for i, _ in far)
        warnings.append(f"audio-informed phase (D3): {n_far} segment(s) keep their video phase because their audio "
                        f"in-point lies more than {tol_ms:g} ms outside the video-feasible interval after the run's "
                        f"A/V offset {float(av_offset_s) * 1000.0:+.1f} ms ({shown})")
        dlog.record("phase_solve", "audio_phase_far", segments=[x for i, _ in far for x in i],
                    outside_ms=[round(d, 3) for _, d in far], av_offset_ms=round(float(av_offset_s) * 1000.0, 3),
                    tol_ms=tol_ms)
    return moved, warnings


def _ranges(frames: list[int]) -> list[tuple[int, int]]:
    """Sorted ints -> inclusive runs [(a, b), ...]."""
    fr = sorted(set(int(f) for f in frames))
    out: list[tuple[int, int]] = []
    for f in fr:
        if out and f == out[-1][1] + 1:
            out[-1] = (out[-1][0], f)
        else:
            out.append((f, f))
    return out


def _ranges_str(frames: list[int], limit: int = 12) -> str:
    rs = _ranges(frames)
    parts = [f"{a}" if a == b else f"{a}-{b}" for a, b in rs[:limit]]
    if len(rs) > limit:
        parts.append(f"... (+{len(rs) - limit} runs)")
    return ", ".join(parts)


# ---------------------------------------------------------------------------------------------
# Cutlist assembly (S6)
# ---------------------------------------------------------------------------------------------

def media_block(info: StreamInfo, conf: Any, source: StreamInfo | None) -> dict:
    """cutlist.competitor / cutlist.raw block for the AE-imported file ``info``."""
    file_rel = getattr(conf, "file_rel", "") or ""
    file_abs = getattr(conf, "file_abs", "") or str(Path(info.path).resolve())
    src_path = getattr(conf, "source_path", "") or (source.path if source else info.path)
    w = int(info.display_width or info.width)
    h = int(info.display_height or info.height)
    fps = Fraction(info.fps)
    return {
        "file": file_rel or file_abs,
        "file_rel": file_rel,
        "file_abs": file_abs,
        "source_path": str(src_path),
        "width": w, "height": h,
        "fps": fps_str(fps),
        "frames": int(info.nb_frames),
        "duration_s": fmt_seconds(info.nb_frames / float(fps)) if fps else 0.0,
        "conformed": bool(getattr(conf, "conformed", False)),
        "conform_reason": conform_reason(info, conf, source),
        "container": info.container, "codec": info.vcodec, "profile": info.vprofile, "pix_fmt": info.pix_fmt,
        "has_audio": bool(info.has_audio), "audio_codec": info.acodec,
        "audio_sample_rate": int(info.a_sample_rate or 0), "audio_channels": int(info.a_channels or 0),
        "hash": info.file_hash,
        "source_hash": source.file_hash if source else info.file_hash,
        "source_issues": list(source.ae_issues) if source else list(info.ae_issues),
    }


def conform_reason(info: StreamInfo, conf: Any, source: StreamInfo | None) -> str:
    """Deterministic conform reason for cutlist.json (conform's own wording can depend on the state of
    output/media, e.g. 'hardlink' on the first run vs 'same' on a re-run; the report shows that text)."""
    issues = list(source.ae_issues) if source is not None else []
    if getattr(conf, "conformed", False):
        if source is not None and source.fps and info.fps and Fraction(source.fps) != Fraction(info.fps):
            issues.append(f"frame rate {fps_str(Fraction(source.fps))} fps is not a normal one, converted to "
                          f"{fps_str(Fraction(info.fps))} fps")
        return "conformed: " + (", ".join(issues) if issues else "forced (--force-conform)")
    if not getattr(conf, "file_rel", "") and getattr(conf, "file_abs", ""):
        return "AE-safe: referenced by absolute path (large file)"
    return "AE-safe: used unchanged"


def overlays_detected(layout: Layout, n_frames: int) -> list[dict]:
    """Detected creative overlays (never recreated): static zones + caption timings (prompt Stage 4)."""
    out: list[dict] = []
    for z in layout.zones:
        out.append({"type": z.type, "comp_in": 0 if z.comp_in is None else int(z.comp_in),
                    "comp_out": int(n_frames) if z.comp_out is None else int(z.comp_out),
                    "x": float(z.x), "y": float(z.y), "w": float(z.w), "h": float(z.h),
                    "static": bool(z.static), "text": z.text, "notes": z.notes})
    for c in layout.captions:
        d = {"type": c.get("type", "captions")}
        for k in ("comp_in", "comp_out"):
            if k in c:
                d[k] = int(c[k])
        for k in ("x", "y", "w", "h"):
            if k in c:
                d[k] = float(c[k])
        for k, v in c.items():
            if k not in d and k != "type":
                d[k] = v
        out.append(d)
    out.sort(key=lambda d: (d.get("comp_in", 0), str(d.get("type")), d.get("y", 0.0), d.get("x", 0.0)))
    return out


def placeholder_label(seg: Segment, comp_fps: Fraction) -> str:
    return (f"MISSING - not in RAW ({timecode(seg.comp_in, comp_fps)}-{timecode(seg.comp_out, comp_fps)}, "
            f"frames {seg.comp_in}-{seg.comp_out - 1})")


def segment_warnings(segments: list[Segment], comp_fps: Fraction, audio_result: dict) -> list[str]:
    """Deterministic warnings derived from the segments (go into cutlist.warnings)."""
    out: list[str] = []
    for s in segments:
        name = f"S{s.id:02d}"
        if s.type == "not_in_raw":
            out.append(f"NOT-IN-RAW: comp frames {s.comp_in}-{s.comp_out - 1} "
                       f"({timecode(s.comp_in, comp_fps)}-{timecode(s.comp_out, comp_fps)}) - placeholder '{s.label}'")
        if s.type == "uncertain":
            out.append(f"UNCERTAIN: comp frames {s.comp_in}-{s.comp_out - 1} "
                       f"({timecode(s.comp_in, comp_fps)}-{timecode(s.comp_out, comp_fps)}) - '{s.label}' "
                       "(neither matched nor NOT-IN-RAW: rebuild by hand from the guide layer)")
        elif s.uncertain:
            out.append(f"{name}: uncertain ({s.notes or 'see decisions.jsonl'})")
        if s.unsnapped and s.type == "raw":
            out.append(f"{name}: speed {s.speed:.4f} could not be snapped to a common value")
        if s.frame_mix:
            out.append(f"{name}: competitor used frame-blend retiming at speed {s.speed:g} - verified path, exported "
                       "with AE Frame Mix")
        elif s.retime and s.retime != "none":
            out.append(f"{name}: competitor used {s.retime} retiming - AE Frame Blending only approximates it")
        if s.type == "raw" and s.speed not in (0, 1) and (s.audio or {}).get("pitch_preserved"):
            out.append(f"{name}: competitor preserved pitch at speed {s.speed:.3f}; AE's time stretch changes pitch")
    status = (audio_result or {}).get("status")
    if status == "audio_replaced":
        out.append("competitor audio does not match RAW anywhere (audio replaced): mapping is visual-only")
    elif status == "no_audio":
        out.append("no usable audio in competitor and/or RAW: mapping is visual-only")
    return out


def build_cutlist(ctx: Context, segments: list[Segment], audio_result: dict, seg_warnings: list[str]) -> Cutlist:
    """Assemble cutlist.json (prompt Stage 6 schema + DESIGN §3 extras). Deterministic: no wall-clock
    values except provenance.timings (excluded from the determinism comparison)."""
    cfg = ctx.cfg
    comp_fps, raw_fps = ctx.comp_fps, ctx.raw_fps
    main_fps = ctx.main_fps or resolve_main_fps(cfg, comp_fps, raw_fps)
    max_err, per = fps_mapping_errors(segments, comp_fps, main_fps)
    if main_fps != comp_fps:
        for s in segments:
            p = per[s.id]
            if p["err_in_s"] or p["err_out_s"]:
                s.notes = _append_note(s.notes, f"MAIN fps {fps_str(main_fps)}: cut error in {p['err_in_s'] * 1000:+.3f} ms, "
                                                f"out {p['err_out_s'] * 1000:+.3f} ms")
    comp_block = media_block(ctx.comp_info, ctx.comp_conform, ctx.comp_input)
    raw_block = media_block(ctx.raw_info, ctx.raw_conform, ctx.raw_input)
    main_size = ctx.main_size or resolve_main_size(cfg, (comp_block["width"], comp_block["height"]),
                                                   (raw_block["width"], raw_block["height"]))
    settings = {
        "layout_mode": cfg.layout_mode, "comp_size": cfg.comp_size, "main_size": [int(main_size[0]), int(main_size[1])],
        "fps_mode": cfg.fps_mode, "main_fps": fps_str(main_fps), "fps_source_max_error_s": max_err,
        "ae_time_mode": cfg.ae_time_mode, "ae_slack_tol_frames": cfg.ae_slack_tol_frames,
        "criteria_exact": bool(main_fps == comp_fps),
        "audio_sync": str(getattr(cfg, "audio_sync", "raw") or "raw"),     # D9: raw | competitor (export audio)
    }
    audio_block = {k: v for k, v in (audio_result or {}).items()
                   if k not in ("segments", "added_audio") and not str(k).startswith("_")}
    audio_block.setdefault("status", "ok")
    audio_block.setdefault("notes", [])
    audio_block["analysis_sr"] = int(ctx.audio_sr)
    audio_block["competitor_has_audio"] = bool(ctx.comp_info.has_audio)
    audio_block["raw_has_audio"] = bool(ctx.raw_info.has_audio)
    if ctx.hints is not None and len(ctx.hints.comp_t):
        audio_block["hint_windows"] = int(len(ctx.hints.comp_t))
        audio_block["hint_windows_confident"] = int(ctx.hints.confident(cfg.audio_min_conf).sum())
    warnings: list[str] = []
    seg_warnings = [w for w in seg_warnings if "AE-rule-sensitive" not in w] + flag_ae_rule_sensitive(segments, cfg, comp_fps, raw_fps)
    for w in list(ctx.analysis_warnings) + list(seg_warnings):
        if w not in warnings:
            warnings.append(w)
    if main_fps != comp_fps:
        warnings.append(f"MAIN comp runs at {fps_str(main_fps)} (fps_mode={cfg.fps_mode}, layout={cfg.layout_mode}): "
                        f"cuts rounded to the nearest MAIN frame, max error {max_err * 1000:.3f} ms; "
                        "criteria 2/6 are exact only with --fps competitor")
    provenance = {
        "tool": "match_cuts", "version": __version__,
        "input_hashes": {"competitor": ctx.comp_input.file_hash if ctx.comp_input else ctx.comp_info.file_hash,
                         "raw": ctx.raw_input.file_hash if ctx.raw_input else ctx.raw_info.file_hash},
        "analysed_hashes": {"competitor": ctx.comp_info.file_hash, "raw": ctx.raw_info.file_hash},
        "analysis_params_hash": params_hash(cfg.analysis_params()),
        "analysis_params": cfg.analysis_params(),
        "stage_versions": dict(sorted(STAGE_VERSION.items())),
        "code_hash": code_hash(),
        "seed": cfg.seed,
        "ffmpeg_version": ctx.env.get("ffmpeg_version"),
        "timings": dict(ctx.timings),
    }
    layout_block = cutlist_layout(ctx.layout, cfg.layout_mode) if ctx.layout is not None else {"mode": cfg.layout_mode}
    return Cutlist(
        version=CUTLIST_VERSION, competitor=comp_block, raw=raw_block, layout=layout_block,
        segments=sorted(segments, key=lambda s: (s.comp_in, s.id)),
        overlays_detected=overlays_detected(ctx.layout, ctx.n_comp) if ctx.layout is not None else [],
        added_audio=list((audio_result or {}).get("added_audio", [])), audio=audio_block, settings=settings,
        warnings=warnings, provenance=provenance)


def _normalise_segments(segments: list[Segment], comp_fps: Fraction, dlog: DecisionLog) -> list[Segment]:
    segs = sorted(segments, key=lambda s: (s.comp_in, s.id))
    ids = [s.id for s in segs]
    if len(set(ids)) != len(ids):
        for i, s in enumerate(segs, start=1):
            s.id = i
        dlog.record("pipeline", "segments_renumbered", reason="duplicate ids", old_ids=ids)
    for s in segs:
        s.audio = {**DEFAULT_SEG_AUDIO, **(s.audio or {})}
        if s.type == "not_in_raw" and not s.label:
            s.label = placeholder_label(s, comp_fps)
    return segs


def apply_segment_audio(segments: list[Segment], audio_result: dict) -> None:
    per = (audio_result or {}).get("segments", {}) or {}
    for s in segments:
        upd = per.get(s.id, per.get(str(s.id)))
        if upd:
            s.audio = {**DEFAULT_SEG_AUDIO, **(s.audio or {}), **upd}


def rebase_segment_lags(segments: list[Segment], audio_result: dict, delta_ms: float) -> None:
    """Per-segment residual lags measured around one offset, re-expressed around another (DESIGN §7 D9):
    lag_ms += delta_ms (= old offset - new offset, ms) in audio_result and on the segments."""
    per = (audio_result or {}).get("segments", {}) or {}
    dicts = {id(d): d for d in list(per.values()) + [s.audio for s in segments if s.audio]}
    for d in dicts.values():
        if d.get("lag_ms") is not None:
            d["lag_ms"] = round(float(d["lag_ms"]) + float(delta_ms), 3)


def published_av_offset(offset: dict, audio_result: dict, cfg: Config) -> dict:
    """cutlist.audio.av_offset (DESIGN §7 D9): the run's measured offset (xcorr convention, ms), its
    interval and support, the audio switch baseline of the final pass and the export sync mode."""
    pub = {k: v for k, v in (offset or {}).items() if k != "lag_s"}
    sw = (audio_result or {}).get("_switch_baseline") or {}
    pub["switch_baseline_ms"] = sw.get("ms")
    pub["switch_baseline"] = {k: v for k, v in sw.items() if k != "ms"}
    pub["sync_mode"] = str(getattr(cfg, "audio_sync", "raw") or "raw")
    return pub


def side_scorer(ctx: Context) -> Any:
    """fullres.SideScorer -- criterion 2 of segment.py at full resolution -- in the thorough default with a GPU,
    else None (the proxy decides, as in --fast)."""
    from . import fullres, visual_match
    if fullres.available(ctx.cfg) or ctx.comp_info is None or ctx.raw_info is None or ctx.raw_proxy is None:
        return None
    try:
        workers = gpu_workers(ctx.cfg, "criterion 2 at full resolution")
        allowed = visual_match.AllowedMasks(ctx.layout, ctx.overlays, ctx.comp_proxy, ctx.cfg)
        return fullres.SideScorer(ctx.comp_info, ctx.raw_info, allowed, tuple(ctx.raw_proxy.full_size),
                                  int(ctx.raw_info.nb_frames), workers=workers)
    except Exception as e:  # noqa: BLE001 - the proxy decides then
        log.warning("criterion 2 at full resolution not available (%s: %s): the proxy decides", type(e).__name__, e)
        return None


def segment_and_assemble(ctx: Context, fm_pre: FrameMap, dlog: DecisionLog, debug_dir: Path
                         ) -> tuple[FrameMap, list[Segment], dict, Cutlist]:
    """S5.4 -> S6: segmentation + framing, phase solve, audio per segment, Cutlist.

    Works on a copy of ``fm_pre`` (segment.py marks BLEND/tie frames and model-consistent m(k)).
    This is exactly what verify s9_7 re-runs in a fresh context."""
    from . import audio_align, segment
    cfg = ctx.cfg
    fm = fm_pre.copy()
    Path(debug_dir).mkdir(parents=True, exist_ok=True)
    full = side_scorer(ctx)
    try:
        segments = segment.build_segments(fm, ctx.comp_proxy, ctx.raw_proxy, ctx.layout, ctx.overlays, cfg, dlog,
                                          debug_dir, hints=ctx.hints, full_scorer=full)
    finally:
        if full is not None:
            full.close()
    segments = _normalise_segments(list(segments), ctx.comp_fps, dlog)
    seg_warn: list[str] = []
    for s in segments:
        seg_warn.extend(solve_segment_phase(s, fm, ctx.comp_fps, ctx.raw_fps, cfg, dlog))
    # a time-tied group keeps ONE line: placed once over all its members' frames (each member above saw only its own)
    seg_warn.extend(place_time_lines(segments, fm, ctx.comp_fps, ctx.raw_fps, cfg, dlog))
    comp_y = ctx.comp_audio if ctx.comp_audio is not None else np.zeros(0, np.float32)
    raw_y = ctx.raw_audio if ctx.raw_audio is not None else np.zeros(0, np.float32)

    def analyse(offset_s: float, pass_name: str) -> dict:
        return audio_align.analyze_segments_audio(segments, comp_y, raw_y, ctx.audio_sr, ctx.comp_fps, cfg, dlog,
                                                  av_offset_s=offset_s, pass_name=pass_name) or {}
    # D9: the competitor's global A/V offset -- a prior from the S5.1 windows centres the first pass, the
    # precise offset comes from that pass; every later audio consumer works on residuals around it
    prior = audio_align.av_offset_prior(ctx.hints, segments, ctx.comp_fps, cfg, dlog)
    if not prior.get("accepted") and len(comp_y) and len(raw_y):
        # too few long S5.1 windows: one wide per-segment search instead (offsets beyond the +-100 ms residual search)
        probe = audio_align.av_offset_probe(segments, comp_y, raw_y, ctx.audio_sr, ctx.comp_fps, cfg, dlog,
                                            raw_fps=ctx.raw_fps)
        if probe.get("accepted"):
            prior = {**prior, **probe, "windows_reason": prior.get("reason")}
    g0 = float(prior["lag_s"])
    audio_result = analyse(g0, "video_phase")
    apply_segment_audio(segments, audio_result)
    offset = audio_align.av_offset_estimate(segments, audio_result, cfg, dlog, prior=prior, raw_fps=ctx.raw_fps)
    g = float(offset["lag_s"])
    if abs(g - g0) > 1e-3:
        # the first pass was centred elsewhere: redo it around g (its exceptions are judged on the residual)
        audio_result = analyse(g, "video_phase")
        apply_segment_audio(segments, audio_result)
    elif g != g0:
        rebase_segment_lags(segments, audio_result, (g0 - g) * 1000.0)
    # D3: audio-informed phase inside the video-feasible interval, then re-measure (lag_ms = residual)
    moved, warns = audio_informed_phase(segments, audio_result, fm, comp_y, raw_y, ctx.audio_sr, ctx.comp_fps,
                                        ctx.raw_fps, cfg, dlog, av_offset_s=g)
    seg_warn.extend(warns)
    if moved or audio_result.get("_av_offset_s", g) != g:
        audio_result = analyse(g, "audio_phase")
        apply_segment_audio(segments, audio_result)
        for s in segments:
            if s.id in moved:
                dlog.record("phase_solve", "audio_phase_residual", segment=s.id,
                            lag_ms_video=(s.audio or {}).get("lag_ms_video"), lag_ms=(s.audio or {}).get("lag_ms"),
                            corr=(s.audio or {}).get("corr"), raw_in_seconds=s.raw_in_seconds)
    audio_result["av_offset"] = published_av_offset(offset, audio_result, cfg)
    seg_warn.extend(layout_period_warnings(segments, ctx.layout, cfg.layout_mode, dlog))
    seg_warn.extend(segment_warnings(segments, ctx.comp_fps, audio_result))
    cutlist = build_cutlist(ctx, segments, audio_result, seg_warn)
    return fm, segments, audio_result, cutlist


LAYOUT_SLIVER_FRAMES = 2    # segment.merge_tiny joins a 1-2 frame sliver across a period boundary (D1)


def _transition_len(t: Any) -> int:
    if t is None:
        return 0
    d = t if isinstance(t, dict) else dict(vars(t))
    return int(d.get("duration_frames") or 0)


def transition_overlap_frames(seg: Segment, segments: list[Segment]) -> set[int]:
    """Frames of ``seg`` inside a DECLARED transition overlap with a neighbour of the other framing (one
    of the pair carries a per-segment box, the other none): the overlap [B.comp_in, A.comp_out) of a
    pair A -> B whose A.transition_out or B.transition_in lasts exactly that many frames (the overlap
    rule of verify's c1). During such a dissolve the competitor shows both framings, so a layout-period
    boundary detected inside it is not a framing error of either segment (export_ae keys the upper
    layer; review R2-5 / D1-c1-transition)."""
    out: set[int] = set()
    if seg.type != "raw":
        return out
    for nb in segments:
        # a RAW neighbour of the other framing, or a dip segment carrying the canvas box (the same neighbour
        # set as verify.boxless_fullscreen_frames, so the warning and c1 never disagree)
        if nb is seg or nb.type not in ("raw", "dip") or bool(nb.box) == bool(seg.box):
            continue
        for x, y in ((seg, nb), (nb, seg)):          # x outgoing, y incoming
            lo, hi = int(y.comp_in), int(x.comp_out)
            if not (int(x.comp_in) <= lo < hi <= int(y.comp_out)):
                continue
            if hi - lo in (_transition_len(x.transition_out), _transition_len(y.transition_in)):
                out.update(range(max(lo, int(seg.comp_in)), min(hi, int(seg.comp_out))))
    return out


def period_mismatch_frames(seg: Segment, a: int, b: int, segments: list[Segment],
                           fullscreen: list[tuple[int, int]] | None = None) -> tuple[list[int], dict]:
    """Frames of RAW segment ``seg`` whose framing contradicts the fullscreen period [a, b): a boxless
    segment's frames inside it, a boxed (whole-canvas) segment's frames outside it (and outside every
    other fullscreen period in ``fullscreen``, half-open ranges). Not counted (the rule of
    verify.boxless_fullscreen_frames, mirrored for boxed segments): frames inside a declared
    transition overlap with a neighbour of the other framing (``transition_overlap_frames``), and a
    merged sliver -- the remaining frames form ONE run of at most LAYOUT_SLIVER_FRAMES frames at the
    period boundary of a segment that continues across it and lies mostly on the correct side (the
    detected boundary is off by a frame or two). Returns (unexplained frames, exempt evidence)."""
    k0, k1 = int(seg.comp_in), int(seg.comp_out)
    if seg.box:
        spans = [(int(a), int(b))] + [(int(x), int(y)) for x, y in (fullscreen or [])]
        wrong = [k for k in range(k0, k1) if not any(x <= k < y for x, y in spans)]
    else:
        wrong = list(range(max(a, k0), min(b, k1)))
    if not wrong:
        return [], {}
    tr = transition_overlap_frames(seg, segments)
    rest = [k for k in wrong if k not in tr]
    sliver: list[int] = []
    runs = _ranges(rest)
    if len(runs) == 1 and len(rest) <= LAYOUT_SLIVER_FRAMES and (k1 - k0) - len(wrong) > len(wrong):
        r0, r1 = runs[0]
        if seg.box:      # outside the period, touching it, the segment continuing inside
            at_edge = (r1 == a - 1 and k1 > a) or (r0 == b and k0 < b)
        else:            # inside the period, touching its edge, the segment continuing outside
            at_edge = (r0 == a and k0 < a) or (r1 == b - 1 and k1 > b)
        if at_edge:
            sliver, rest = rest, []
    ev = {}
    if len(rest) + len(sliver) < len(wrong):
        ev["transition_frames"] = [[x, y] for x, y in _ranges([k for k in wrong if k in tr])]
    if sliver:
        ev["sliver_frames"] = [[x, y] for x, y in _ranges(sliver)]
    return rest, ev


def layout_period_warnings(segments: list[Segment], layout: Layout | None, layout_mode: str,
                           dlog: DecisionLog | None = None) -> list[str]:
    """Fullscreen periods are reproduced per segment (DESIGN §7 D1: segment.py gives the segments inside
    one ``box`` = the whole canvas; export_ae / render_preview place them in MAIN without the Video Box
    mask). Warn only where that cannot happen: a RAW segment overlapping a fullscreen period without its
    own box (it would be clipped to the Video Box) or a boxed one straddling the period boundary --
    except frames inside a declared transition overlap with a neighbour of the other framing and merged
    1-2 frame slivers at the boundary (``period_mismatch_frames``; the same rule as verify's c1), which
    are logged as explained."""
    out: list[str] = []
    if layout is None or layout_mode != "match":
        return out
    raw = sorted((s for s in segments if s.type == "raw"), key=lambda s: (s.comp_in, s.id))
    neighbours = sorted(segments, key=lambda s: (s.comp_in, s.id))   # raw + dip neighbours of transitions
    full = [(int(p.comp_in), int(p.comp_out)) for p in layout.periods if p.mode == "fullscreen"]
    boxed_seen: set[int] = set()      # a boxed segment spanning adjacent fullscreen periods is judged once
    for a, b in full:
        boxless: list[str] = []
        straddle: list[str] = []
        for s in raw:
            if not (s.comp_in < b and s.comp_out > a) or (s.box and a <= s.comp_in and s.comp_out <= b):
                continue
            if s.box:
                if int(s.id) in boxed_seen:
                    continue
                boxed_seen.add(int(s.id))
            bad, ev = period_mismatch_frames(s, a, b, neighbours, full)
            if ev and dlog is not None:
                dlog.record("layout", "period_boundary_explained", segment=s.id, period=[a, b - 1],
                            has_box=bool(s.box), unexplained=[[x, y] for x, y in _ranges(bad)], **ev)
            if not bad:
                continue
            (straddle if s.box else boxless).append(f"S{s.id:02d} (frames {_ranges_str(bad)})")
        if boxless:
            out.append(f"frames {a}-{b - 1} are fullscreen in the competitor but {', '.join(boxless)} carry no "
                       "per-segment box: exported inside the Video Box (the fullscreen shot is cropped)")
        if straddle:
            out.append(f"{', '.join(straddle)} straddle the fullscreen period {a}-{b - 1}: part of the segment is "
                       "shown with the wrong layout")
    return out


# ---------------------------------------------------------------------------------------------
# Pipeline-level caches (stages whose functions take no cache)
# ---------------------------------------------------------------------------------------------

def _analysis_key(ctx: Context, stage: str, *extra: Any) -> str:
    return stage_key(stage, ctx.comp_info.file_hash, ctx.raw_info.file_hash, ctx.cfg.analysis_params(), *extra)


# -- decision capture / replay across cache hits (DESIGN §7 D6) --------------------------------------

def decisions_path(ctx: Context, stage: str, key: str) -> Path:
    """work/cache/decisions/<stage>-<key>.jsonl: the records a cached stage emitted when it computed."""
    return ctx.cache.path("decisions", f"{stage}-{key}", ".jsonl")


def store_decisions(ctx: Context, stage: str, key: str, records: list[dict]) -> None:
    save_decisions(decisions_path(ctx, stage, key), records)


def replay_decisions(ctx: Context, stage: str, key: str, fresh: list[dict] | None = None) -> int:
    """Replay a cached stage's stored records into this run's log (cached=true, cache_key). Records the
    stage emitted again in this run (``fresh``, e.g. a measurement done before a nested cache hit) are not
    repeated. Returns the number replayed; a missing store (a cache entry written before D6) is logged,
    never fatal."""
    p = decisions_path(ctx, stage, key)
    if not p.exists():
        ctx.dlog.record("pipeline", "decisions_not_cached", step=stage, cache_key=key,
                        note="cache entry predates the decision store; only the cache hit is logged")
        return 0
    seen: dict[str, int] = {}
    for r in fresh or []:
        s = json.dumps(r, sort_keys=True)
        seen[s] = seen.get(s, 0) + 1
    todo = []
    for r in load_decisions(p):
        s = json.dumps(r, sort_keys=True)
        if seen.get(s):
            seen[s] -= 1
            continue
        todo.append(r)
    return ctx.dlog.replay(todo, cached=True, cache_key=key)


def _is_cache_hit(rec: dict, stages: tuple[str, ...] | None) -> bool:
    dec = str(rec.get("decision", ""))
    if not (dec == "cache_hit" or dec.endswith("_cache_hit")):
        return False
    return stages is None or str(rec.get("stage")) in stages


def self_cached_stage(ctx: Context, stage: str, key: str, fn: Callable[[], Any],
                      hit_stages: tuple[str, ...] | None = None) -> Any:
    """Run a stage whose module caches itself (layout, conform, box refinement): its records are
    captured; when the module reports a cache hit (a 'cache_hit' record of ``hit_stages``) the records
    stored when it last computed are replayed, else the captured records become the store."""
    with ctx.dlog.capture(stage) as cap:
        result = fn()
    if any(_is_cache_hit(r, hit_stages) for r in cap):
        replay_decisions(ctx, stage, key, fresh=list(cap))
    else:
        store_decisions(ctx, stage, key, list(cap))
    return result


def cached_hints(ctx: Context, compute: Callable[[], AudioHints]) -> AudioHints:
    key = _analysis_key(ctx, "audio_align", int(ctx.audio_sr))
    ctx.keys["audio_align"] = key
    p = ctx.cache.path("audio_align", key, ".npz")
    if not p.exists():
        with ctx.dlog.capture("audio_align") as cap:
            hints = compute()
            tmp = p.with_name(p.stem + ".tmp.npz")
            hints.save(tmp)
        store_decisions(ctx, "audio_align", key, list(cap))
        replace_file(tmp, p)
    else:
        log.info("audio hints: cache hit %s", p.name)
        ctx.dlog.record("audio_align", "cache_hit", key=key)
        replay_decisions(ctx, "audio_align", key)
    return AudioHints.load(p)


def _anchor_to_dict(a: Any) -> dict:
    d = dataclasses.asdict(a) if dataclasses.is_dataclass(a) else dict(vars(a))
    sim = getattr(a, "sim", None)
    if isinstance(sim, Sim):
        d["sim"] = {"s": sim.s, "theta_deg": sim.theta_deg, "tx": sim.tx, "ty": sim.ty}
    return d


def _anchor_from_dict(d: dict, anchor_cls: Any) -> Any:
    d = dict(d)
    if isinstance(d.get("sim"), dict):
        d["sim"] = Sim(**{k: float(v) for k, v in d["sim"].items()})
    if dataclasses.is_dataclass(anchor_cls):
        names = {f.name for f in dataclasses.fields(anchor_cls)}
        return anchor_cls(**{k: v for k, v in d.items() if k in names})
    return anchor_cls(**d)


def cached_anchors(ctx: Context, compute: Callable[[], list], *extra: Any) -> list:
    """Anchors of the sparse search, cached as JSON (``extra`` = additional key parts, e.g. the refined
    layout of the D2 second pass)."""
    from . import visual_match
    key = _analysis_key(ctx, "sparse_search", *extra)
    ctx.keys["sparse_search"] = key
    p = ctx.cache.path("sparse_search", key, ".json")
    if p.exists():
        ctx.dlog.record("visual_match", "cache_hit", key=key)
        replay_decisions(ctx, "sparse_search", key)
        rows = ctx.cache.json("sparse_search", key, lambda: [])
    else:
        from . import checkpoint                 # 20 Nov: a paused search goes on from where it stopped
        with ctx.dlog.capture("sparse_search") as cap, checkpoint.scope(ctx.cache.root, "sparse_search", key):
            rows = ctx.cache.json("sparse_search", key, lambda: [_anchor_to_dict(a) for a in compute()])
        store_decisions(ctx, "sparse_search", key, list(cap))
    return [_anchor_from_dict(r, visual_match.Anchor) for r in rows]


def layout_key(layout: Layout | None) -> str:
    """Hash of the layout that drives matching: its geometry (box, background, zones, periods, regions)
    and the CONTENT of its static-pixel mask (visual_match excludes those pixels from the box ROI) --
    file paths and notes excluded, so it does not depend on WORK_DIR. The overlay masks are keyed
    separately (``overlays_key``: the masks a pass starts from). Canonicalised through a JSON +
    ``Layout.from_dict`` round trip, so a freshly computed layout (ints, tuples, numpy scalars) and the
    same layout re-read from its cache file give the same key."""
    if layout is None:
        return "none"
    d = Layout.from_dict(json.loads(json.dumps(layout.to_dict(), default=json_default))).to_dict()
    for k in ("static_mask_file", "overlay_mask_file", "notes"):
        d.pop(k, None)
    sm = getattr(layout, "static_mask_file", "") or ""
    return params_hash(d, "static_mask", file_hash(sm) if sm and Path(sm).is_file() else "")


def overlays_key(overlays: Any) -> str:
    """Content hash of the overlay masks S5.2 / S5.3 start from: mask shape, default dilation, and every
    frame's full mask (packed bits) -- no file path, so it does not depend on WORK_DIR."""
    if overlays is None:
        return "none"
    frames = getattr(overlays, "frames", None)
    get = getattr(overlays, "get", None)
    if not callable(frames) or not callable(get):
        return params_hash("overlays", type(overlays).__name__)
    h = hashlib.blake2b(digest_size=10)
    h.update(json.dumps([getattr(overlays, "shape", None), getattr(overlays, "dilate_px", None)],
                        default=str).encode())
    for k in sorted(int(k) for k in frames()):
        m = get(k)
        if m is None:
            continue
        h.update(b"|%d|" % k)
        h.update(np.packbits(np.asarray(m, bool)).tobytes())
    return h.hexdigest()


def visual_pass_key_parts(layout: Layout | None, overlays: Any) -> tuple:
    """Extra cache-key parts of an S5.2 + S5.3 pass (frame_map and sparse_search keys): the layout
    geometry and the starting overlay masks. BOTH passes (the first one and the D2 refined-box re-run)
    key on them, so a layout that changes -- a new layout algorithm, a refined box, other overlays --
    never reuses a FrameMap or anchors matched against another box (review R2-3)."""
    return ("layout", layout_key(layout), "overlays", overlays_key(overlays))


def frame_map_cache_paths(ctx: Context, *extra: Any) -> tuple[Path, Path]:
    key = _analysis_key(ctx, "frame_map", *extra)
    ctx.keys["frame_map"] = key
    return ctx.cache.path("frame_map", key, ".npz"), ctx.cache.path("frame_map", key, ".overlays.npz")


def frame_map_windows(fm: FrameMap, raw_fps: Fraction, comp_fps: Fraction, n_raw: int, cfg: Config
                      ) -> list[tuple[int, int]]:
    """Dense RAW windows (half-open frame ranges) around every RAW frame the FrameMap references (best
    frame, ambiguous and soft ranges, refine's pre-segmentation measurement), padded by what
    segmentation and verification read beyond them (transition search, track radius, refine radius at up
    to 2x speed; >= 2 s). Derived from the CACHED FrameMap only, so a first run and a cached re-run
    expose exactly the same frames of a sparse long-RAW proxy (real-world F5)."""
    d = fm.__dict__["d"]
    cols = [d[k] for k in ("raw", "raw_lo", "raw_hi", "soft_lo", "soft_hi") if k in d]
    cols += [d[k] for k in ("pre_segment_raw", "pre_segment_raw_lo", "pre_segment_raw_hi") if k in d]
    js = np.unique(np.concatenate([np.asarray(c, np.int64).ravel() for c in cols])) if cols else np.zeros(0, np.int64)
    js = js[(js >= 0) & (js < int(n_raw))]
    if js.size == 0:
        return []
    rf, cf = float(Fraction(raw_fps)), float(Fraction(comp_fps))
    reach = int(getattr(cfg, "transition_search", 20)) + int(getattr(cfg, "track_search_radius", 8)) \
        + int(getattr(cfg, "refine_radius", 3)) + 2
    pad = int(math.ceil(max(2.0 * rf, 2.0 * reach * rf / cf)))
    starts = np.maximum(0, js - pad)
    ends = np.minimum(int(n_raw), js + pad + 1)
    wins: list[tuple[int, int]] = []
    for a, b in zip(starts.tolist(), ends.tolist()):
        if wins and a <= wins[-1][1]:
            wins[-1] = (wins[-1][0], max(wins[-1][1], b))
        else:
            wins.append((a, b))
    return wins


def load_overlays(path: Path) -> Any:
    from . import layout as layout_mod
    return layout_mod.OverlayMasks.load(path)


def save_frame_map_cache(fm: FrameMap, overlays: Any, fm_path: Path, ov_path: Path) -> None:
    tmp = fm_path.with_name(fm_path.stem + ".tmp.npz")
    fm.save(tmp)
    ov_tmp = ov_path.with_name(ov_path.stem + ".tmp.npz")
    overlays.save(ov_tmp)
    replace_file(ov_tmp, ov_path)
    replace_file(tmp, fm_path)   # the FrameMap file last: its existence marks a complete entry


def hint_windows(hints: AudioHints, raw_fps: Fraction, n_raw: int, cfg: Config, extra_times: list[float] = ()) -> list[tuple[int, int]]:
    """Dense RAW windows (frame ranges, half-open) around confident audio hints (long-RAW proxies)."""
    ts = []
    if hints is not None and len(hints.comp_t):
        conf = hints.confident(cfg.audio_min_conf)
        ts.extend(float(t) for t in hints.raw_t[conf])
    ts.extend(float(t) for t in extra_times)
    wins: list[tuple[int, int]] = []
    for t in sorted(ts):
        a = max(0, int(math.floor((t - cfg.long_raw_window_s) * float(raw_fps))))
        b = min(int(n_raw), int(math.ceil((t + cfg.long_raw_window_s) * float(raw_fps))) + 1)
        if b <= a:
            continue
        if wins and a <= wins[-1][1]:
            wins[-1] = (wins[-1][0], max(wins[-1][1], b))
        else:
            wins.append((a, b))
    return wins


# ---------------------------------------------------------------------------------------------
# Stage 7.6: run the JSX in After Effects when it is installed
# ---------------------------------------------------------------------------------------------

def run_after_effects(env: dict, jsx_path: str | Path, timeout: float = 3600.0, poll_s: float = 2.0) -> dict:
    """Run build_ae_project.jsx in After Effects (Windows ``AfterFX.exe -r``, macOS ``osascript
    DoScriptFile``) and wait until recreated_edit.aep appears next to it (AfterFX.exe keeps running after
    the script, so the process is polled instead of waited for; After Effects is left open)."""
    jsx = Path(jsx_path).resolve()
    aep = jsx.parent / "recreated_edit.aep"
    app = env.get("ae_app")
    if not app:
        return {"status": "not_available", "reason": f"After Effects not found on {env.get('os', platform.system())}"}
    if env.get("os") == "Windows":
        cmd = [app, "-r", str(jsx)]
    elif env.get("os") == "Darwin":
        name = env.get("ae_app_name") or Path(app).stem
        cmd = ["osascript", "-e", f'tell application "{name}" to DoScriptFile "{jsx}"']
    else:
        return {"status": "not_available", "reason": f"unsupported OS {env.get('os')}"}
    before = aep.stat().st_mtime_ns if aep.exists() else None

    def saved() -> bool:
        return aep.exists() and aep.stat().st_mtime_ns != before

    log.info("S7.6: opening After Effects (%s) to run %s -- waiting up to %.0f min for %s.",
             Path(app).name, jsx.name, timeout / 60.0, aep.name)
    log.info("      If After Effects shows a dialog (save the current project? / 'Allow Scripts to Write Files'), "
             "answer it there. Press Ctrl+C here to skip this step (the run continues); --no-ae disables it.")
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                                encoding="utf-8", errors="replace")
    except OSError as e:
        return {"status": "failed", "cmd": cmd, "error": str(e)}
    t0 = time.monotonic()
    deadline = t0 + timeout
    next_note = t0 + 60.0
    last_size = -1
    interrupted = False
    try:
        while time.monotonic() < deadline:
            if saved():
                size = aep.stat().st_size
                if size == last_size and size > 0:
                    break                          # written completely
                last_size = size
            elif proc.poll() is not None and env.get("os") == "Darwin":
                break                              # osascript returned without a saved project
            if time.monotonic() >= next_note:
                log.info("      still waiting for After Effects to save %s (%.0f s / %.0f s; Ctrl+C skips)",
                         aep.name, time.monotonic() - t0, timeout)
                next_note += 60.0
            time.sleep(poll_s)
    except KeyboardInterrupt:
        interrupted = True
        log.warning("S7.6: skipped by the user (Ctrl+C); After Effects is left open -- run %s there yourself "
                    "if it did not finish", jsx.name)
    ok = saved()
    if interrupted and not ok:
        return {"status": "not_available", "cmd": cmd, "reason": "skipped by the user (Ctrl+C)"}
    rc = proc.poll()
    err = ""
    if rc is not None and proc.stderr is not None:
        err = (proc.stderr.read() or "")[-2000:]
    return {"status": "ok" if ok else "failed", "cmd": cmd, "returncode": rc, "stderr": err,
            "aep": str(aep) if ok else None,
            "error": None if ok else f"recreated_edit.aep did not appear within {timeout:.0f}s"}


# ---------------------------------------------------------------------------------------------
# Stages
# ---------------------------------------------------------------------------------------------

def _prepare_dirs(cfg: Config) -> None:
    for d in (cfg.deliver, cfg.out, cfg.work, cfg.debug_dir, cfg.media_dir, cfg.debug_dir / "cuts"):
        Path(d).mkdir(parents=True, exist_ok=True)


def _input_stat(path: str) -> tuple[int, int]:
    st = os.stat(path)
    return st.st_size, st.st_mtime_ns


def run_checks(ctx: Context, checks: dict) -> None:
    """The run's own checks, next to verification's (``checks``: ctx.verify's): an input file that changed during
    the run fails it ('inputs_unchanged'); a hard check of 1_edit.xml that could not run because its analysis failed
    (ctx.unchecked) makes it 'PASS (not checked: ...)', never a plain PASS (UNCHECKED)."""
    changed = changed_inputs(ctx.input_stats)
    if changed:                                     # the analysis mixed two versions of an input file
        msg = (f"{' and '.join(changed)} changed during the run (still being downloaded or copied, re-exported or "
               "replaced?): the result mixes two versions of the file -- run again once it is complete")
        checks["inputs_unchanged"] = {"status": "fail", "summary": msg, "failures": [msg]}
        ctx.verify.setdefault("failures", []).append(f"inputs: {msg}")
    if ctx.unchecked:
        checks[UNCHECKED] = {"status": "not_available", "not_verified": list(ctx.unchecked),
                             "summary": "not checked: " + "; ".join(ctx.unchecked)}


def changed_inputs(stats: dict) -> list[str]:
    """The inputs (``stats``: {path: _input_stat at the start}) that are no longer the files the run started with --
    still being downloaded or copied, re-exported, replaced or removed during the run."""
    return [str(p) for p, st in (stats or {}).items() if not Path(p).exists() or _input_stat(p) != st]


def _guard_paths(cfg: Config) -> None:
    """Inputs must exist, differ, and never live where outputs are written (inputs are never modified)."""
    for role, p in (("competitor", cfg.competitor), ("raw", cfg.raw)):
        if not Path(p).is_file():
            raise FileNotFoundError(f"{role} file not found: {p}")
    if Path(cfg.competitor).resolve() == Path(cfg.raw).resolve():
        raise ValueError("competitor and raw are the same file")
    protected = [Path(cfg.out_dir).resolve() / "media", Path(cfg.work_dir).resolve() / "cache"]
    for p in (cfg.competitor, cfg.raw):
        rp = Path(p).resolve()
        for d in protected:
            if rp.is_relative_to(d):
                raise ValueError(f"input {p} lives inside {d}, where outputs are written; move it first")
        if rp.parent == Path(cfg.out_dir).resolve() and rp.name in (
                "cutlist.json", "cutlist.csv", "preview_recreation.mp4", "compare.mp4", "recreated_edit.edl",
                "build_ae_project.jsx", "report.md", "verify.json", "match_cuts.log") or \
                rp.parent == cfg.deliver.resolve() and rp.name in (run_folders.EDIT_XML, run_folders.CAPTIONS_SRT):
            raise ValueError(f"input {p} would be overwritten by an output of the same name")


def stage_env(ctx: Context) -> None:
    env = check_env()
    ctx.env = env
    if not env.get("ffmpeg") or not env.get("ffprobe"):
        raise RuntimeError("ffmpeg/ffprobe not found on PATH. Install them (Linux: apt install ffmpeg; macOS: brew "
                           "install ffmpeg; Windows: winget install Gyan.FFmpeg) or set FFMPEG/FFPROBE.")
    if not env.get("ffmpeg_ok"):
        ctx.warn(f"ffmpeg {env.get('ffmpeg_version')} is older than the recommended 5.1")
    ctx.dlog.record("env", "check", os=env["os"], ffmpeg=env.get("ffmpeg_version"), node=env.get("node_version"),
                    ae_app=env.get("ae_app"), aerender=env.get("aerender"))


def _conform_key(ctx: Context, info: StreamInfo, *extra: Any) -> str:
    cfg = ctx.cfg
    return stage_key("conform", info.role, info.file_hash, str(Path(cfg.media_dir).resolve()), cfg.force_conform,
                     cfg.conform_codec, cfg.conform_h264_preset, cfg.conform_h264_crf, cfg.competitor_h264_preset,
                     cfg.competitor_h264_crf, cfg.large_file_bytes, *extra)


def surface_input_warnings(ctx: Context, probe_mod: Any) -> None:
    """probe.input_warnings(info) (e.g. a truncated / partially downloaded file whose decoded duration is
    far below the container's) for both inputs -> warnings that also go into cutlist.warnings and the
    report (real-world F8). Skipped when the probe module does not provide it."""
    fn = getattr(probe_mod, "input_warnings", None)
    if not callable(fn):
        return
    for info in (ctx.comp_input, ctx.raw_input):
        if info is None:
            continue
        try:
            found = list(fn(info) or [])
        except Exception as e:  # noqa: BLE001 - a diagnostics helper must not stop the run
            log.warning("probe.input_warnings(%s) failed: %s", info.path, e)
            continue
        for w in found:
            ctx.warn(f"{info.role} input {Path(info.path).name}: {w}", analysis=True)
            ctx.dlog.record("probe", "input_warning", role=info.role, path=info.path, warning=str(w))


STEADY_DRIFT_FRAMES = 0.5      # day 14: frames that stay within half a frame of the grid ...
STEADY_STEP_FRAMES = 0.1       # ... with every step one frame long (as close as the old VFR rule asked of each step)


def steady_timing(info: StreamInfo) -> StreamInfo | None:
    """Day 14: a RAW the probe calls VFR only because its timestamps drift slowly off the nominal grid -- every step one
    frame long (within STEADY_STEP_FRAMES: no frame dropped, doubled or shifted on its own) and every frame within half
    a frame of its slot (STEADY_DRIFT_FRAMES) -- has a constant frame rate: Ted 2's YTS x264 runs at exactly 23.976
    fps against the nominal 24000/1001, 0.181 frames apart after two hours. Frame k is frame k everywhere, so the RAW
    needs no conversion for it (the old After Effects rule converted anything above 0.1 frame -- twice in a Premiere
    run). Frames that jump around one by one (a phone's) still count as VFR. Returns a copy of ``info`` treated as
    constant (vfr off, its 'vfr' issue gone), else None."""
    if info is None or not bool(getattr(info, "vfr", False)):
        return None
    if not info.pts_file or not Path(info.pts_file).exists():
        return None                                   # (no measured timestamps: it stays as the probe said)
    from .probe import load_pts
    try:
        pts = np.asarray(load_pts(info), dtype=np.float64)
    except Exception:  # noqa: BLE001 - without its timestamps it stays as the probe said
        return None
    if len(pts) < 2 or not info.fps:
        return None
    f = float(Fraction(info.fps))
    step = float(np.max(np.abs(np.diff(pts) * f - 1.0)))
    drift = float(np.max(np.abs((pts - pts[0]) * f - np.arange(len(pts)))))
    if not (step < STEADY_STEP_FRAMES and drift < STEADY_DRIFT_FRAMES):
        return None
    return dataclasses.replace(info, vfr=False, ae_issues=[i for i in info.ae_issues if not str(i).startswith("vfr:")])


def stage_probe_conform(ctx: Context) -> None:
    from . import conform, probe
    cfg = ctx.cfg
    work = str(cfg.work)
    ctx.comp_input = probe.probe(cfg.competitor, "competitor", work, decode=True)
    ctx.raw_input = probe.probe(cfg.raw, "raw", work, decode=True)
    stretched = getattr(ctx, "raw_stretch", None)
    if stretched is not None:                      # night 15 (stretch.py): S2 converts it as wide as the competitor
        from . import stretch                      # shows it; the whole analysis and V1 use that copy
        ctx.raw_input = stretch.apply_to(ctx.raw_input, stretched)
        log.info("stretch: the RAW is analysed %.3f times as wide (%dx%d) -- the competitor shows it stretched; V1 "
                 "plays that copy", float(stretched), ctx.raw_input.display_width, ctx.raw_input.display_height)
        ctx.warn(f"the competitor shows the RAW stretched {float(stretched):.2f} times sideways (a 4:3 picture pulled "
                 "out to 16:9): the RAW was converted as wide, and V1 plays that copy -- check the framing in Premiere",
                 analysis=True)
    steady = steady_timing(ctx.raw_input)
    if steady is not None:
        log.info("the RAW's timestamps drift at most %.3f frames off the %s fps grid (under %.1f, no frame dropped or "
                 "doubled): a constant frame rate -- not converted for it", ctx.raw_input.pts_jitter,
                 fps_str(ctx.raw_input.fps), STEADY_DRIFT_FRAMES)
        ctx.dlog.record("probe", "steady_timing", role="raw", pts_jitter=round(float(ctx.raw_input.pts_jitter), 4),
                        limit=STEADY_DRIFT_FRAMES, issues_left=list(steady.ae_issues))
        ctx.raw_input = steady
    for info in (ctx.comp_input, ctx.raw_input):
        ctx.dlog.record("probe", "input", role=info.role, path=info.path, fps=fps_str(info.fps),
                        frames=info.nb_frames, vfr=info.vfr, ae_issues=info.ae_issues, rotation=info.rotation)
    surface_input_warnings(ctx, probe)
    if ctx.comp_input.vfr:
        ctx.warn(f"competitor is VFR (PTS jitter {ctx.comp_input.pts_jitter:.2f} frames): the timeline is built on "
                 f"its nominal {fps_str(ctx.comp_input.fps)} fps (frame displayed at each t_k)", analysis=True)
    if ctx.raw_input.vfr:
        ctx.warn(f"RAW is VFR (PTS jitter {ctx.raw_input.pts_jitter:.2f} frames): conformed to CFR "
                 f"{fps_str(ctx.raw_input.fps)}", analysis=True)
    ctx.raw_conform = self_cached_stage(ctx, "conform_raw",
                                        _conform_key(ctx, ctx.raw_input,
                                                     *(["steady timing"] if steady is not None else []),
                                                     *([f"stretch {stretched}"] if stretched is not None else [])),
                                        lambda: conform.conform(ctx.raw_input, "raw", cfg, ctx.dlog), ("conform",))
    ctx.comp_conform = self_cached_stage(ctx, "conform_competitor", _conform_key(ctx, ctx.comp_input),
                                         lambda: conform.conform(ctx.comp_input, "competitor", cfg, ctx.dlog),
                                         ("conform",))
    for role, res in (("raw", ctx.raw_conform), ("competitor", ctx.comp_conform)):
        ctx.dlog.record("conform", "result", role=role, path=str(res.path), conformed=bool(res.conformed),
                        reason=res.reason, verification=getattr(res, "verification", {}))
        if not Path(res.path).exists():
            raise FileNotFoundError(f"conform did not produce the {role} media file {res.path}")
        ver = getattr(res, "verification", None) or {}
        if res.conformed and ver and (ver.get("ok") is False or ver.get("passed") is False):
            raise RuntimeError(f"conformed {role} failed verification against the original: {ver}")
    # analysis happens ONLY on the files After Effects imports
    ctx.raw_info = probe.probe(str(ctx.raw_conform.path), "raw", work, decode=True)
    if steady is not None and not ctx.raw_conform.conformed:     # (the RAW itself, linked: the same steady timing)
        ctx.raw_info = steady_timing(ctx.raw_info) or ctx.raw_info
    ctx.comp_info = probe.probe(str(ctx.comp_conform.path), "competitor", work, decode=True)
    if ctx.comp_input.fps and ctx.comp_info.fps and Fraction(ctx.comp_input.fps) != Fraction(ctx.comp_info.fps):
        ctx.warn(f"the competitor runs at an odd {float(Fraction(ctx.comp_input.fps)):.3f} fps: it was converted to "
                 f"{float(Fraction(ctx.comp_info.fps)):.3f} fps (the nearest normal frame rate, same length) so the "
                 "edit fits the sequence", analysis=True)
    for info in (ctx.raw_info, ctx.comp_info):
        if info.nb_frames <= 0 or not info.fps:
            raise RuntimeError(f"{info.role} media {info.path} has no decodable video frames")
        if info.ae_issues:
            ctx.warn(f"{info.role} media {Path(info.path).name} still has AE issues after conform: "
                     f"{', '.join(info.ae_issues)}", analysis=True)
    ctx.main_fps = resolve_main_fps(ctx.cfg, ctx.comp_fps, ctx.raw_fps)
    if getattr(cfg, "premiere", False):         # the Premiere sequence: a whole number of frames per competitor frame
        from .export_xml_edl import sequence_fps
        want = Fraction(str(cfg.premiere_fps or "60"))
        seq = sequence_fps(Fraction(ctx.comp_fps), want)
        if seq != want:
            cfg.premiere_fps = fps_str(seq)
            log.info("the competitor runs at %s fps: the edit is planned on a %s fps grid instead of %s, so every cut "
                     "lands on a competitor frame", fps_str(Fraction(ctx.comp_fps)), fps_str(seq), fps_str(want))
        from .config import rate_text
        from .export_xml_edl import sequence_rate_for_raw
        sf = str(getattr(cfg, "sequence_fps", "raw") or "raw").strip().lower()
        rate = sequence_rate_for_raw(ctx.raw_fps) if sf == "raw" else Fraction(sf)
        cfg.premiere_seq_rate = fps_str(rate)        # night 7: 1_edit.xml at the RAW's own rate
        vfr = bool(getattr(ctx.raw_info, "vfr", False))
        log.info("Premiere sequence: %s fps (%s; the edit is planned on the %s fps grid and written at the sequence's "
                 "rate in the last step)", rate_text(rate),
                 ("--sequence-fps " + rate_text(Fraction(sf))) if sf != "raw" else
                 ("the RAW's own rate" if abs(float(rate) - float(Fraction(ctx.raw_fps))) < 1e-6 else
                  f"the normal Premiere rate nearest the RAW's {float(Fraction(ctx.raw_fps)):.3f} fps"
                  + (" (a variable rate)" if vfr else "")), rate_text(Fraction(str(cfg.premiere_fps))))
    ctx.main_size = resolve_main_size(ctx.cfg, (ctx.comp_info.display_width or ctx.comp_info.width,
                                                ctx.comp_info.display_height or ctx.comp_info.height),
                                      (ctx.raw_info.display_width or ctx.raw_info.width,
                                       ctx.raw_info.display_height or ctx.raw_info.height))
    ctx.dlog.record("pipeline", "timeline", main_fps=fps_str(ctx.main_fps), main_size=list(ctx.main_size),
                    comp_fps=fps_str(ctx.comp_fps), raw_fps=fps_str(ctx.raw_fps), fps_mode=ctx.cfg.fps_mode,
                    layout_mode=ctx.cfg.layout_mode)


def stage_audio(ctx: Context) -> None:
    from . import proxies
    sr = int(ctx.cfg.audio_sr)
    ctx.audio_sr = sr
    ctx.comp_audio = proxies.load_audio(ctx.comp_info, sr, ctx.cache)
    ctx.raw_audio = proxies.load_audio(ctx.raw_info, sr, ctx.cache)
    if ctx.comp_audio is None or len(ctx.comp_audio) == 0:
        ctx.warn("competitor has no audio: audio alignment skipped (visual-only mapping)", analysis=True)
    if ctx.raw_audio is None or len(ctx.raw_audio) == 0:
        ctx.warn("RAW has no audio: audio alignment skipped (visual-only mapping)", analysis=True)


def stage_align(ctx: Context) -> None:
    from . import audio_align

    def compute() -> AudioHints:
        if ctx.comp_audio is None or ctx.raw_audio is None or not len(ctx.comp_audio) or not len(ctx.raw_audio):
            return AudioHints.empty()
        return audio_align.coarse_align(ctx.comp_audio, ctx.raw_audio, ctx.audio_sr, ctx.cfg, ctx.dlog)

    ctx.hints = cached_hints(ctx, compute)
    if len(ctx.hints.comp_t):
        conf = ctx.hints.confident(ctx.cfg.audio_min_conf)
        ctx.dlog.record("audio_align", "summary", windows=int(len(ctx.hints.comp_t)), confident=int(conf.sum()))


def stage_proxies(ctx: Context) -> None:
    from . import proxies
    cfg = ctx.cfg
    ctx.comp_proxy = proxies.build_proxy(ctx.comp_info, "competitor", cfg, ctx.cache)
    windows = None
    if ctx.raw_info.duration > cfg.long_raw_s:
        windows = hint_windows(ctx.hints, ctx.raw_fps, ctx.raw_info.nb_frames, cfg)
        ctx.dlog.record("proxies", "long_raw_windows", n=len(windows), windows=windows[:200])
    ctx.raw_proxy = proxies.build_proxy(ctx.raw_info, "raw", cfg, ctx.cache, windows=windows)
    for p, info in ((ctx.comp_proxy, ctx.comp_info), (ctx.raw_proxy, ctx.raw_info)):
        if p.n != info.nb_frames:
            raise RuntimeError(f"{info.role} proxy holds {p.n} frames but the file has {info.nb_frames}")


def known_box(competitor) -> list[float] | None:
    """``<competitor>.box.json`` ({"box": [x0, y0, x1, y1]} in the competitor's own pixels, the end exclusive): the
    picture area the caller knows (4 Dec: the app's Compilation writes it for every part); None without it."""
    try:
        f = Path(str(competitor) + ".box.json")
        if not f.is_file():
            return None
        b = [float(v) for v in json.loads(f.read_text(encoding="utf-8"))["box"]]
        return b if len(b) == 4 and b[2] > b[0] and b[3] > b[1] else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def stage_layout(ctx: Context) -> None:
    from . import layout as layout_mod
    # the decision store of the self-cached layout stage: keyed like analyze_layout's own cache entry
    # (incl. LAYOUT_ALGO_VERSION), so a replay never mixes records of another layout algorithm
    known = known_box(ctx.cfg.competitor)
    key = stage_key("layout", ctx.comp_info.file_hash, ctx.cfg.analysis_params(),
                    "algo", getattr(layout_mod, "LAYOUT_ALGO_VERSION", 0), *(["known_box", known] if known else []))
    ctx.keys["layout"] = key
    if known:
        # 4 Dec (Compilation): the app knows the picture band of this competitor (a part cut out of a compilation:
        # one picture on a black canvas). A dark scene's layout was taken as a "split" (only its lit area the
        # picture) and half of the Atlanta part became NOT-IN-RAW. The box is given, everything else is measured.
        from . import picture_retry
        rx, ry = float(ctx.comp_proxy.ratio[0]), float(ctx.comp_proxy.ratio[1])
        edges = (known[0] * rx, known[1] * ry, known[2] * rx, known[3] * ry)
        ctx.layout, ctx.overlays = self_cached_stage(
            ctx, "layout", key, lambda: picture_retry.forced_layout(ctx, "the picture band the app gave", edges),
            ("layout",))
    else:
        ctx.layout, ctx.overlays = self_cached_stage(
            ctx, "layout", key,
            lambda: layout_mod.analyze_layout(ctx.comp_proxy, ctx.cfg, ctx.cache, ctx.cfg.debug_dir, ctx.dlog),
            ("layout",))
    for n in ctx.layout.notes:
        ctx.dlog.record("layout", "note", note=n)


def layout_warnings(ctx: Context) -> None:
    """Warnings about the (final, possibly RAW-refined) layout. Fullscreen periods are reproduced per
    segment (DESIGN §7 D1) and only logged; split-screen / PiP periods and extra regions are not
    reproduced (one region is recreated) and are warned."""
    lay = ctx.layout
    if lay is None:
        return
    if lay.extra_regions:
        ctx.warn(f"{len(lay.extra_regions)} extra video region(s) (split-screen / picture-in-picture) detected: "
                 "only the dominant region is recreated (see report)", analysis=True)
    for p in lay.periods:
        if p.mode in ("split", "pip"):
            ctx.warn(f"frames {p.comp_in}-{p.comp_out - 1}: {'split-screen' if p.mode == 'split' else 'picture-in-picture'}"
                     " layout: only the dominant region is recreated (After Effects cannot reproduce it from this "
                     "cutlist)", analysis=True)
    full = [[int(p.comp_in), int(p.comp_out)] for p in lay.periods if p.mode == "fullscreen"]
    if full:
        ctx.dlog.record("layout", "fullscreen_periods", periods=full,
                        handling="reproduced per segment: Segment.box = the whole canvas, placed in MAIN "
                                 "without the Video Box mask (DESIGN §7 D1)")


def _extend_raw(ctx: Context, base: Any, windows: list[tuple[int, int]]) -> Any:
    """A sparse (long-RAW) proxy extended by ``windows``; dense proxies are returned unchanged."""
    if base is None or getattr(base, "dense", True) or not windows:
        return base
    from . import proxies
    return proxies.extend_proxy(base, windows, ctx.cfg, ctx.cache)


def visual_refine_pass(ctx: Context, base_raw: Any, overlays_in: Any, label: str, *extra: Any,
                       index_raw: Any = None) -> None:
    """One S5.2 + S5.3 pass (skipped on a FrameMap cache hit, whose decisions are replayed). The RAW
    proxy the later stages see is ``base_raw`` extended by windows derived from the CACHED FrameMap on
    BOTH branches, so a cached re-run exposes the same RAW frames as the first run (real-world F5).
    ``index_raw``: the proxy whose frames the RAW index holds (night 8's denser search: only where the
    competitor's sound was found; ``extra`` must then say so); default ``base_raw``."""
    cfg = ctx.cfg
    fm_path, ov_path = frame_map_cache_paths(ctx, *extra)
    key = ctx.keys["frame_map"]
    if fm_path.exists() and ov_path.exists():
        log.info("frame map: cache hit %s", fm_path.name)
        ctx.dlog.record("refine", "cache_hit", key=key, frame_pass=label)
        replay_decisions(ctx, "frame_map", key)
    else:
        from . import refine, visual_match
        overlays = overlays_in
        with ctx.dlog.capture("frame_map") as cap:
            with _stage(ctx, f"S5.2 visual search{label}"):
                seed_everything(cfg.seed)
                ctx.index = visual_match.RawIndex.build(base_raw if index_raw is None else index_raw, cfg, ctx.cache)
                ctx.anchors = cached_anchors(ctx, lambda: visual_match.sparse_search(
                    ctx.comp_proxy, base_raw, ctx.layout, overlays, ctx.index, ctx.hints, cfg, ctx.dlog), *extra)
                ctx.dlog.record("visual_match", "summary", anchors=len(ctx.anchors))
                raw_for_refine = base_raw
                if not getattr(base_raw, "dense", True) and ctx.anchors:
                    wins = hint_windows(AudioHints.empty(), ctx.raw_fps, ctx.raw_info.nb_frames, cfg,
                                        extra_times=[a.raw / float(ctx.raw_fps) for a in ctx.anchors])
                    raw_for_refine = _extend_raw(ctx, base_raw, wins)
            from . import checkpoint             # 20 Nov: a paused refine goes on from where it stopped
            with _stage(ctx, f"S5.3 refine{label}"), checkpoint.scope(ctx.cache.root, "frame_map", fm_path.stem,
                                                                         drop=False):
                seed_everything(cfg.seed)
                fm = refine.build_frame_map(ctx.comp_proxy, raw_for_refine, ctx.layout, overlays, ctx.anchors,
                                            ctx.hints, ctx.index, cfg, ctx.cache, ctx.dlog, cfg.debug_dir)
                if fm.n != ctx.n_comp:
                    raise RuntimeError(f"FrameMap has {fm.n} rows for {ctx.n_comp} competitor frames")
                if ctx.index is not None and hasattr(ctx.index, "close_gpu"):
                    ctx.index.close_gpu()           # the searches are done: the GPU's memory for the next stages
        store_decisions(ctx, "frame_map", key, list(cap))
        save_frame_map_cache(fm, overlays, fm_path, ov_path)
        checkpoint.drop_folder(ctx.cache.root, "frame_map", fm_path.stem)   # (saved: the kept tasks go)
    # always continue from the cache files (first run == cached re-run, bit for bit)
    ctx.fm_pre = FrameMap.load(fm_path)
    ctx.overlays = load_overlays(ov_path)
    if not getattr(base_raw, "dense", True):
        wins = frame_map_windows(ctx.fm_pre, ctx.raw_fps, ctx.comp_fps, ctx.raw_info.nb_frames, cfg)
        ctx.raw_proxy = _extend_raw(ctx, base_raw, wins)
        ctx.dlog.record("proxies", "frame_map_windows", frame_pass=label, n=len(wins), windows=wins[:200],
                        frames=int(sum(b - a for a, b in wins)))
    else:
        ctx.raw_proxy = base_raw


def refine_layout_from_raw(ctx: Context) -> bool:
    """DESIGN §7 D2: re-fit the box against the warped matched RAW (pixels that agree with RAW belong to
    the video region even when static). Adopts the returned layout; True when it changed materially
    (the caller then re-runs S5.2 + S5.3 once). Skipped when layout.refine_box_from_raw is missing; a
    crash keeps the temporal-analysis box with a warning."""
    try:
        from . import layout as layout_mod
    except ImportError:  # pragma: no cover - the stage modules ship together
        return False
    fn = getattr(layout_mod, "refine_box_from_raw", None)
    if not callable(fn) or ctx.layout is None or ctx.fm_pre is None:
        ctx.dlog.record("layout", "refine_box_skipped", reason="layout.refine_box_from_raw not available"
                        if not callable(fn) else "no layout / FrameMap")
        return False
    old = ctx.layout
    fm, stills = refine_frame_map(ctx, layout_mod, old)
    key = stage_key("layout_refine", ctx.keys.get("frame_map"), layout_key(old),
                    "algo", getattr(layout_mod, "LAYOUT_ALGO_VERSION", 0), *(("stills", stills) if stills else ()))
    ctx.keys["layout_refine"] = key
    try:
        res = self_cached_stage(ctx, "layout_refine", key, lambda: fn(
            old, ctx.overlays, ctx.comp_proxy, ctx.raw_proxy, fm, ctx.cfg, ctx.cache, ctx.dlog,
            ctx.cfg.debug_dir))
    except Exception as e:  # noqa: BLE001 - the unrefined box is still a valid (if possibly small) layout
        log.error("box refinement against RAW failed: %s\n%s", e, traceback.format_exc())
        ctx.warn(f"box refinement against RAW failed ({type(e).__name__}: {e}); the box from the temporal "
                 "analysis is kept", analysis=True)
        ctx.dlog.record("layout", "refine_box_error", error=f"{type(e).__name__}: {e}")
        return False
    if isinstance(res, tuple) and len(res) == 2:
        new, changed = res
    else:
        new, changed = res, False
    if new is None:
        return False
    changed = bool(changed)
    ctx.layout = new
    ctx.dlog.record("pipeline", "box_refined_from_raw", changed=changed,
                    old_box=old.box.to_dict() if old.box else None, new_box=new.box.to_dict() if new.box else None,
                    old_background=old.background, new_background=new.background,
                    action="re-run S5.2 + S5.3 with the refined layout" if changed else "keep the FrameMap")
    return changed


NOT_FOUND_PICTURE = 0.10    # under this share of the competitor's frames matched in the RAW ...
NOT_FOUND_SOUND = 0.10      # ... and of its sound found in the RAW's sound: its scenes are not in this RAW


class NotInRaw(RuntimeError):
    """The competitor's scenes are not in this RAW (picture and sound): the run stops; cli prints the message."""


class PictureNotFound(NotInRaw):
    """Night 8: the competitor's sound is in the RAW but its picture is not, even after searching it again
    (picture_retry): the run stops instead of delivering an empty edit; cli and the batch print the message."""


class WrongPair(NotInRaw):
    """Night 11: the quick check before the long run (pair_check.py, seconds) found that the competitor does not come
    from this RAW -- neither its sound nor its picture: the run stops before anything is converted; the message
    starts with "WRONG PAIR" (cli prints it, exit 2; the batch and the app show WRONG PAIR). --force-inputs skips it."""


def stop_if_picture_not_found(ctx: Context) -> None:
    """Night 8 (a --fast run on the laptop: 100 % of the competitor's sound found in the RAW, 0 % of its picture --
    an edit with no clip, delivered as a normal one): after picture_retry searched the picture again, when it still
    finds under NOT_FOUND_PICTURE of the competitor's frames, the run stops with the PICTURE NOT FOUND (sound found)
    message. --force-inputs goes on, with that message as the first warning. Between NOT_FOUND_PICTURE and
    picture_retry.PICTURE_RETRY_BELOW the run goes on with a warning (most of the edit is missing)."""
    from . import picture_retry as PRT
    res = getattr(ctx, "picture_retry", None)
    if not res:
        return
    if res["share"] >= NOT_FOUND_PICTURE:
        if res["share"] < PRT.PICTURE_RETRY_BELOW:
            ctx.warn(f"only {100 * res['share']:.0f} % of the competitor's picture was found in the RAW although "
                     f"{100 * res['sound']:.0f} % of its sound is there, even after searching again: most of the edit "
                     "is missing -- the RAW may be a different version (for example credits squeezed at the end), "
                     "mirrored, or heavily zoomed", analysis=True)
        elif res.get("trusted"):
            ctx.warn(f"the competitor's picture was placed with lower picture scores where the sound agreed "
                     f"({100 * res['share']:.0f} % of its frames, each within {PRT.TRUST_SLACK_S:g} s of where the "
                     f"sound put it; the first search {100 * res['picture']:.0f} %) -- check every cut in Premiere",
                     analysis=True)
        elif res.get("used") != "the first search":
            ctx.warn(f"the competitor's picture was found only after searching it again ({res['used']}: "
                     f"{100 * res['share']:.0f} % of its frames; the first search {100 * res['picture']:.0f} %, its "
                     "picture area was probably measured wrong) -- check the framing in Premiere", analysis=True)
        return
    msg = PRT.not_found_message(ctx, res)
    ctx.dlog.record("inputs", "picture_not_found", picture=round(res["share"], 4), sound=round(res["sound"], 4),
                    attempts=res.get("attempts"), forced=bool(getattr(ctx.cfg, "force_inputs", False)))
    if getattr(ctx.cfg, "force_inputs", False):
        ctx.warn(msg, analysis=True)
        return
    if getattr(ctx.cfg, "premiere", False) and not getattr(ctx.cfg, "raw_movie", None):   # (a piece: run() goes on)
        from . import placed_by_sound      # night 15: never nothing -- the RAW placed by its sound, to check by hand
        pb = placed_by_sound.write(ctx)
        if pb.get("path"):
            msg += (f" A project with the RAW placed by its sound was made instead: {Path(pb['path']).name} "
                    f"({100 * pb['covered']:.0f} % of the competitor) -- placed by sound, check the framing.")
    log.error("STOPPED: %s", msg)
    raise PictureNotFound(msg)


def stop_if_not_in_raw(ctx: Context) -> None:
    """Night 6 (a Family Guy clip matched 0 % and the tool still made a full, empty 31.7 s edit): right after the
    visual search, when under NOT_FOUND_PICTURE of the competitor's frames matched a RAW frame and under
    NOT_FOUND_SOUND of its sound windows were found in the RAW's sound (S5.1; a competitor without sound: the picture
    alone), the run stops with a plain message instead of finishing an empty edit. --force-inputs goes on."""
    from .model import Status
    if getattr(ctx.cfg, "force_inputs", False) or ctx.fm_pre is None:
        return
    st = np.asarray(ctx.fm_pre.status)
    if not len(st):
        return
    pic = float(np.mean(st == Status.MATCH))
    snd = None
    h = getattr(ctx, "hints", None)
    if h is not None and len(getattr(h, "comp_t", ())):
        snd = float(np.mean(h.confident(ctx.cfg.audio_min_conf)))
    ctx.dlog.record("inputs", "found_in_raw", picture=round(pic, 4), sound=None if snd is None else round(snd, 4))
    log.info("found in the RAW: %.0f %% of the competitor's frames, %s of its sound", 100 * pic,
             "no sound to compare" if snd is None else f"{100 * snd:.0f} %")
    if pic >= NOT_FOUND_PICTURE or (snd is not None and snd >= NOT_FOUND_SOUND):
        return
    log.error("STOPPED: almost nothing of the competitor is in this RAW (%.0f %% of its frames%s found)", 100 * pic,
              "" if snd is None else f", {100 * snd:.0f} % of its sound")
    raise NotInRaw(
        f"the competitor's scenes are not in this RAW: only {100 * pic:.0f} % of its frames"
        + ("" if snd is None else f" and {100 * snd:.0f} % of its sound") + " were found in it, so I stopped instead "
        "of making an empty edit. Probably a different episode, a different version of it (4:3 instead of widescreen, "
        "censored, dubbed) or another language. Check that the RAW is the episode or movie the competitor was cut "
        f"from ({Path(ctx.cfg.competitor).name} / {Path(ctx.cfg.raw).name}); to make the edit anyway, run again with "
        "--force-inputs.")


STILL_SHARE = 0.25          # the box re-measurement against RAW: one RAW moment gives at most this share of its frames
STILL_RAW_S = 0.5           # ... one moment: RAW frames within this many seconds of each other
STILL_RATIO = 3.0           # ... and a still: the competitor plays on this many times longer than the RAW moves there
STILL_MIN_FRAMES = 8        # ... left alone when fewer frames than this would remain


def refine_frame_map(ctx: Context, layout_mod: Any, old: Layout) -> tuple[FrameMap, list[list[int]]]:
    """The frame map the box re-measurement against RAW reads, and the stills left out of it ([]: ctx.fm_pre as it is).

    The re-measurement compares ~16 confidently matched frames spread over the edit with their RAW frames
    (layout._refine_frames: consecutive groups of the confident frames). When more than STILL_SHARE of them show ONE
    moment of the RAW for far longer on the competitor -- a still it holds, or a static-looking take the first pass
    matched to one RAW frame throughout because its box held only a small part of the picture (laptop009, thorough:
    9 of 16 frames, 8.5 s of the competitor on 0.3 s of RAW, the frames wrong; the box came out 1017 px high instead
    of 1333 and the clips framed at 148 % instead of 119 %) -- that one picture's differences (its captions, a wrong
    RAW frame) decide every edge. Such a moment keeps its best frame; its other frames are left out of the
    measurement (UNRESOLVED in a copy of the frame map), so the frames come from distinct RAW moments, as a --fast
    run's do. Nothing changes (the same cache key) when no moment holds more than STILL_SHARE of the frames, or when
    fewer than STILL_MIN_FRAMES frames would be left."""
    fm0 = ctx.fm_pre
    pick = getattr(layout_mod, "_refine_frames", None)
    if fm0 is None or not callable(pick) or old is None or old.box is None or old.mode != "boxed":
        return fm0, []
    try:
        fm, stills = _left_out_stills(ctx, pick, old, fm0)
    except Exception as e:  # noqa: BLE001 - the measurement then reads every frame, as before
        log.warning("layout: the stills check before the box re-measurement failed (%s: %s); every frame is read",
                    type(e).__name__, e)
        return fm0, []
    if stills:
        log.info("layout: the box re-measurement against RAW leaves out %s (one RAW moment held by most of its "
                 "frames: a still)", "; ".join(f"{n} frames on RAW frames {lo}-{hi} ({m} of {t} picked)"
                                               for lo, hi, n, m, t in stills))
        ctx.dlog.record("layout", "refine_stills_left_out", stills=stills, share=STILL_SHARE, raw_s=STILL_RAW_S,
                        ratio=STILL_RATIO)
    return fm, stills


def _left_out_stills(ctx: Context, pick: Callable, old: Layout, fm0: FrameMap) -> tuple[FrameMap, list[list[int]]]:
    """refine_frame_map's search: up to 3 stills, each left out in a new copy of the frame map."""
    raw_fps, comp_fps = float(ctx.raw_fps), float(ctx.comp_fps)
    w = STILL_RAW_S * raw_fps
    fm, stills = fm0, []
    for _ in range(3):
        ks, _ev = pick(old, ctx.comp_proxy, ctx.raw_proxy, fm, ctx.cfg)
        if len(ks) < STILL_MIN_FRAMES:
            break
        ks = np.asarray(ks, np.int64)
        j = np.asarray(fm.raw, np.int64)[ks]
        order = np.argsort(j, kind="stable")
        js, kss = j[order], ks[order]
        a, b = 0, 0
        for i in range(js.size):                     # the most frames within STILL_RAW_S of one RAW moment
            e = int(np.searchsorted(js, js[i] + w, side="right"))
            if e - i > b - a:
                a, b = i, e
        kk, jj = kss[a:b], js[a:b]
        comp_span = float(kk.max() - kk.min()) / comp_fps
        raw_span = max(float(jj.max() - jj.min()) / raw_fps, 1.0 / raw_fps)
        if b - a <= STILL_SHARE * ks.size or comp_span < STILL_RATIO * raw_span:
            break
        lo, hi = int(jj.min() - w), int(jj.max() + w)
        rr = np.asarray(fm.raw, np.int64)
        same = np.flatnonzero((np.asarray(fm.status) == Status.MATCH) & (rr >= lo) & (rr <= hi))
        sc = np.asarray(fm.score, np.float64)[same]
        keep = int(same[int(np.nanargmax(sc))]) if np.isfinite(sc).any() else -1
        drop = same[same != keep]
        if drop.size == 0:
            break
        trial = FrameMap(fm.n, {c: np.array(v, copy=True) for c, v in fm.d.items()})
        trial.d["status"][drop] = Status.UNRESOLVED
        if len(pick(old, ctx.comp_proxy, ctx.raw_proxy, trial, ctx.cfg)[0]) < STILL_MIN_FRAMES:
            break
        fm = trial
        stills.append([lo, hi, int(drop.size), int(b - a), int(ks.size)])
    return fm, stills


def stage_visual_refine(ctx: Context) -> None:
    """S5.2 + S5.3, then the D2 box refinement against RAW; when the box changed materially S5.2 + S5.3
    run once more with the refined layout (its own cache keys)."""
    base_raw = ctx.raw_proxy                       # index frames + audio-hint windows (stage_proxies)
    overlays_pass1 = copy.deepcopy(ctx.overlays)   # layout's overlays, before refine adds residual masks
    visual_refine_pass(ctx, base_raw, ctx.overlays, "", *visual_pass_key_parts(ctx.layout, overlays_pass1))
    if refine_layout_from_raw(ctx):
        log.info("layout refined against RAW: re-running S5.2 + S5.3 with the corrected box")
        overlays_pass2 = initial_overlays(ctx.layout, overlays_pass1)
        visual_refine_pass(ctx, base_raw, overlays_pass2, " (refined box)",
                           *visual_pass_key_parts(ctx.layout, overlays_pass2))
    from . import picture_retry
    if picture_retry.needs_retry(picture_retry.matched_share(ctx.fm_pre), picture_retry.sound_share(ctx)):
        with _stage(ctx, "S5.2b picture search again"):   # night 8: the sound found, (almost) none of the picture
            ctx.picture_retry = picture_retry.retry(ctx, base_raw)
    # later stages do not use the worker pool; free spawn workers (and their kd-trees) now
    try:
        from . import visual_match
        getattr(visual_match, "shutdown_workers", lambda: None)()
    except Exception:  # noqa: BLE001 - freeing memory early is best effort
        pass


def initial_overlays(layout: Layout, fallback: Any) -> Any:
    """The overlay masks S5.2 starts from for ``layout``: the re-analysed layout's own
    ``overlay_mask_file`` (layout.refine_box_from_raw writes new ones), else a copy of ``fallback``."""
    p = getattr(layout, "overlay_mask_file", "") or ""
    if p and Path(p).exists():
        try:
            return load_overlays(Path(p))
        except Exception as e:  # noqa: BLE001 - fall back to the first pass's initial masks
            log.warning("could not load the refined layout's overlay masks %s: %s", p, e)
    return copy.deepcopy(fallback)


def release_gpu_memory(why: str) -> int | None:
    """Before the full-resolution GPU processes start (fullres.GpuPool): the GPU memory this process holds but no longer
    needs given back -- the speech models the speech map and the captions loaded (asr, align: loaded again if a later
    step needs one) and torch's cached blocks. Task 10: video4's full-resolution check (9.9) ran its 4 processes next
    to the 6.6 GB this process still held -- 15.4 of the card's 16.3 GB, and 4 times slower than in one process. Logs
    and returns what is free (bytes); does nothing without CUDA (None)."""
    import gc
    try:
        import torch
        if not torch.cuda.is_available():
            return None
        before = torch.cuda.mem_get_info()[0]
    except Exception:  # noqa: BLE001 - no CUDA: nothing to give back
        return None
    for name, fn in (("asr", "unload_all"), ("align", "unload")):
        mod = sys.modules.get(f"{__package__}.{name}")       # only what this run loaded (no import just for this)
        if mod is not None:
            getattr(mod, fn)()
    gc.collect()
    torch.cuda.empty_cache()
    free, total = torch.cuda.mem_get_info()
    log.info("%s: %.1f of %.1f GB of GPU memory free for its processes (%.1f GB given back)", why, free / 2 ** 30,
             total / 2 ** 30, (free - before) / 2 ** 30)
    return int(free)


GPU_WORKER_BYTES = 3 << 29    # 1.5 GB: what one full-resolution GPU process takes at most -- its CUDA context, its
#                               frame caches (fullres.RAW_CACHE_BYTES + COMP_CACHE_BYTES), a refinement's buffers


def gpu_workers(cfg: Config, why: str) -> int:
    """The GPU processes of a full-resolution step: cfg.full_res_workers, or as many as the GPU memory free now holds
    next to this process (GPU_WORKER_BYTES each) -- more than fit share the card by paging its memory out, many times
    slower (020's 4K RAW next to another run: 27 minutes for one segment's phase). Each frame's numbers do not depend
    on the processes (fullres), so neither do the results. Under 2: the work runs in this process (0)."""
    want = int(getattr(cfg, "full_res_workers", 0) or 0)
    free = release_gpu_memory(why)
    if free is None or want < 2:
        return want
    n = min(want, max(0, int(free // GPU_WORKER_BYTES) - 1))       # one share kept for this process
    n = n if n >= 2 else 0
    if n < want:
        log.info("%s: %s instead of %d GPU processes -- %.1f GB of GPU memory free (another program on the GPU?)",
                 why, f"{n} GPU processes" if n else "this process alone", want, free / 2 ** 30)
    return n


def _full_frames(ctx: Context) -> tuple[Any, Any]:
    from . import fullres
    if ctx.full_frames is None:
        ctx.full_frames = (fullres.FrameStore(ctx.comp_info), fullres.FrameStore(ctx.raw_info))
    return ctx.full_frames


def stage_full_res(ctx: Context) -> None:
    """S5.5 (the thorough default, fullres.recheck): the slightly uncertain matched frames re-checked at full
    resolution on the GPU before the cuts are decided. The re-checked FrameMap is cached under a key of its own and
    becomes THE frame map (ctx.keys['frame_map']), so s9_7's re-run from the caches reads exactly the same one."""
    from . import fullres, visual_match
    from .model import Status
    cfg = ctx.cfg
    why = fullres.available(cfg)
    ctx.full_res = {"why_not": why}
    if why or ctx.fm_pre is None:
        return
    key = stage_key("fullres_recheck", ctx.keys.get("frame_map"), fullres.VERSION, fullres.NEIGHBOURS,
                    fullres.MAX_CANDS, fullres.DECIDE, fullres.BLUR_PX, fullres.REFINE_ITERS)
    fm_path = ctx.cache.path("frame_map", key, ".npz")
    ov_path = ctx.cache.path("frame_map", key, ".overlays.npz")
    js_path = ctx.cache.path("frame_map", key, ".fullres.json")
    if fm_path.exists() and ov_path.exists() and js_path.exists():
        res = json.loads(js_path.read_text(encoding="utf-8"))
        log.info("full-resolution re-check: cache hit %s", fm_path.name)
    else:
        try:
            workers = gpu_workers(cfg, "full-resolution re-check")
            comp_st, raw_st = _full_frames(ctx)
            allowed = visual_match.AllowedMasks(ctx.layout, ctx.overlays, ctx.comp_proxy, cfg)
            fm, res = fullres.recheck(ctx.fm_pre, comp_st, raw_st, allowed, tuple(ctx.raw_proxy.full_size),
                                      int(ctx.raw_info.nb_frames), int(Status.MATCH), ctx.dlog,
                                      workers=workers)
        except Exception as e:  # noqa: BLE001 - the proxy analysis stands; said in the summary
            log.error("full-resolution re-check failed: %s\n%s", e, traceback.format_exc())
            ctx.full_res["why_not"] = f"the re-check failed ({type(e).__name__}: {e})"
            ctx.warn(f"full-resolution re-check failed ({type(e).__name__}: {e}): the proxy analysis is used as it is")
            return
        save_frame_map_cache(fm, ctx.overlays, fm_path, ov_path)
        dump_json(res, js_path)
    ctx.fm_pre = FrameMap.load(fm_path)
    ctx.overlays = load_overlays(ov_path)
    ctx.keys["frame_map"] = key
    ctx.full_res["recheck"] = res
    log.info("full-resolution re-check: %d uncertain frame(s): %d narrowed (%d decided), %d within noise, "
             "%d outside the soft range (kept), %.1f s", res["frames"], res["narrowed"], res["decided"], res["kept"],
             res["outside"], res.get("seconds", 0.0))


def stage_segments(ctx: Context) -> None:
    cfg = ctx.cfg
    prev = Path(cfg.previous_out_dir or cfg.out) / "cutlist.json"     # the previous run's (s9_7 compares them)
    if prev.exists():
        try:
            ctx.previous_cutlist = json.loads(prev.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            ctx.previous_cutlist = None
    # the layout used by S5.4+ is persisted and re-read, so this run and the s9_7 re-run use the same object
    dump_json(ctx.layout.to_dict(), cfg.work / "layout.json")
    ctx.layout = Layout.from_dict(json.loads((cfg.work / "layout.json").read_text(encoding="utf-8")))
    ctx.fm, ctx.segments, ctx.audio_result, ctx.cutlist = segment_and_assemble(ctx, ctx.fm_pre, ctx.dlog, cfg.debug_dir)
    ctx.fm.save(cfg.work / "frame_map.npz")
    for w in ctx.cutlist.warnings:
        if w not in ctx.warnings:
            ctx.warnings.append(w)
    write_cutlist(ctx)


def analysis_start(ctx: Context) -> dict:
    """What S5.2 starts from (the layout and overlays before refine adds to them, the RAW proxy, the cache keys so
    far): the --fast comparison (stage_fast_compare) starts from the same point."""
    return {"layout": copy.deepcopy(ctx.layout), "overlays": copy.deepcopy(ctx.overlays), "raw_proxy": ctx.raw_proxy,
            "keys": dict(ctx.keys), "analysis_warnings": list(ctx.analysis_warnings)}


def stage_fast_compare(ctx: Context, start: dict) -> None:
    """S6 (thorough runs, cfg.compare_fast): the analysis a --fast run would make of the same video -- S5.2 + S5.3 +
    S5.4-S6 with the --fast settings (the shared stage caches; its own work sub-folder for the files a stage writes
    directly) -- and what the thorough analysis changed against it (compare_cutlists): the end summary's
    'Thoroughness' line. Never changes this run's results."""
    cfg = ctx.cfg
    fcfg = cfg.fast_twin()
    fcfg.gpu = cfg.gpu
    fcfg.out_dir = str(Path(cfg.out_dir) / "fast_compare")
    fcfg.work_dir = str(Path(cfg.work_dir) / "fast_compare")
    fcfg.deliver_dir = fcfg.out_dir
    fcfg.previous_out_dir = ""
    for d in (fcfg.out_dir, fcfg.work_dir):
        Path(d).mkdir(parents=True, exist_ok=True)
    f = dataclasses.replace(ctx, cfg=fcfg, dlog=DecisionLog(Path(fcfg.work_dir) / "decisions.jsonl", truncate=True),
                            layout=start["layout"], overlays=start["overlays"], raw_proxy=start["raw_proxy"],
                            keys=dict(start["keys"]), analysis_warnings=list(start["analysis_warnings"]), warnings=[],
                            timings={}, errors=[], unchecked=[], index=None, anchors=[], fm_pre=None, fm=None,
                            segments=[], audio_result={}, cutlist=None, full_res={}, full_frames=None, fast_compare={})
    t = time.perf_counter()
    try:
        stage_visual_refine(f)
        f.fm, f.segments, f.audio_result, f.cutlist = segment_and_assemble(f, f.fm_pre, f.dlog, fcfg.debug_dir)
    except Exception as e:  # noqa: BLE001 - the comparison is information; this run's results stand
        log.error("the --fast comparison failed: %s\n%s", e, traceback.format_exc())
        ctx.fast_compare = {"error": f"{type(e).__name__}: {e}"}
        return
    finally:
        f.dlog.close()
    ctx.fast_compare = compare_cutlists(ctx.segments, f.segments, ctx.n_comp, ctx.comp_fps, ctx.raw_fps,
                                        int(ctx.raw_info.nb_frames))
    ctx.fast_compare["fast_seconds"] = round(time.perf_counter() - t, 1)
    ctx.fast_compare["thorough_seconds"] = round(sum(v for k, v in ctx.timings.items()
                                                     if k.startswith(("S5.2", "S5.3", "S5.5", "S5.4-S6"))), 1)
    log.info("the --fast analysis of this video: %s", ctx.fast_compare.get("summary"))


def shown_frames(segments: Sequence[Segment], n: int, comp_fps: Fraction, raw_fps: Fraction, n_raw: int
                 ) -> dict[int, tuple[str, int | None]]:
    """Per competitor frame: (segment type, the RAW frame shown -- None but for a RAW segment)."""
    from .verify import seg_shown
    out: dict[int, tuple[str, int | None]] = {}
    for sg in segments:
        for k in range(max(0, int(sg.comp_in)), min(int(n), int(sg.comp_out))):
            if sg.type == "raw":
                sh = seg_shown(sg, k, comp_fps, raw_fps, n_raw)
                out[k] = ("raw", int(sh[0]) if sh is not None else None)
            else:
                out[k] = (str(sg.type), None)
    return out


def compare_cutlists(thorough: Sequence[Segment], fast: Sequence[Segment], n: int, comp_fps: Fraction,
                     raw_fps: Fraction, n_raw: int) -> dict:
    """What the thorough analysis changed against the --fast one: cuts placed differently (matched within 3
    frames), cuts only one of them has, frames showing another RAW frame (by one frame / more), frames of another
    kind (matched vs NOT-IN-RAW / uncertain), uncertain segments. {..., summary, examples}."""
    T = shown_frames(thorough, n, comp_fps, raw_fps, n_raw)
    F = shown_frames(fast, n, comp_fps, raw_fps, n_raw)
    other_raw = [(k, F[k][1], T[k][1]) for k in sorted(set(T) & set(F)) if T[k][0] == F[k][0] == "raw"
                 and T[k][1] is not None and F[k][1] is not None and T[k][1] != F[k][1]]
    by_one = sum(1 for _k, a, b in other_raw if abs(a - b) == 1)
    other_kind = [(k, F[k][0], T[k][0]) for k in sorted(set(T) & set(F)) if T[k][0] != F[k][0]]
    ct = sorted({int(sg.comp_in) for sg in thorough if int(sg.comp_in) > 0})
    cf = sorted({int(sg.comp_in) for sg in fast if int(sg.comp_in) > 0})
    only_t, only_f = [c for c in ct if c not in cf], [c for c in cf if c not in ct]
    moved = []
    for c in list(only_t):
        near = [d for d in only_f if abs(d - c) <= 3]
        if near:
            d = min(near, key=lambda x: (abs(x - c), x))
            moved.append((d, c))
            only_t.remove(c)
            only_f.remove(d)

    def unc(segs: Sequence[Segment]) -> int:
        return sum(1 for sg in segs if sg.type == "uncertain" or getattr(sg, "uncertain", False))
    out = {"cuts_thorough": len(ct), "cuts_fast": len(cf), "cuts_moved": len(moved), "cuts_added": len(only_t),
           "cuts_dropped": len(only_f), "frames_other_raw": len(other_raw), "frames_other_raw_by_one": by_one,
           "frames_other_kind": len(other_kind), "uncertain_thorough": unc(thorough), "uncertain_fast": unc(fast),
           "examples": {"moved": moved[:10], "added": only_t[:10], "dropped": only_f[:10],
                        "other_raw": other_raw[:10], "other_kind": other_kind[:10]}}
    parts = []
    if moved:
        by = ", ".join(sorted({f"{c - d:+d}" for d, c in moved}))
        parts.append(f"{len(moved)} cut(s) placed differently (by {by} frame(s))")
    if only_t:
        parts.append(f"{len(only_t)} cut(s) only the thorough matching finds")
    if only_f:
        parts.append(f"{len(only_f)} --fast cut(s) gone")
    if other_raw:
        parts.append(f"{len(other_raw)} frame(s) showing another RAW frame ({by_one} of them by one frame)")
    if other_kind:
        parts.append(f"{len(other_kind)} frame(s) of another kind (matched / NOT-IN-RAW / uncertain)")
    if out["uncertain_thorough"] != out["uncertain_fast"]:
        parts.append(f"uncertain segments {out['uncertain_fast']} -> {out['uncertain_thorough']}")
    out["summary"] = "; ".join(parts) if parts else "the same cut list"
    return out


def stage_broll(ctx: Context) -> None:
    """--no-broll (broll.py): the export cut list with the cutaways over continuous RAW audio replaced by the main
    clip. ctx.cutlist stays faithful (verification, preview, s9_7). A failure only warns: the export is then the
    faithful edit."""
    follow = bool(getattr(ctx.cfg, "premiere", False) and getattr(ctx.cfg, "premiere_follow_audio", True))
    if not (getattr(ctx.cfg, "no_broll", False) or follow):
        return
    from . import broll
    try:
        ctx.broll = broll.apply_no_broll(ctx.cutlist, ctx.comp_audio, ctx.raw_audio, int(ctx.audio_sr), ctx.cfg,
                                         follow_audio=follow, hints=ctx.hints, speech_of=competitor_speech(ctx))
        ctx.broll["follow_audio"] = follow
    except Exception as e:  # noqa: BLE001 - the faithful export is still a valid deliverable
        log.error("--no-broll failed: %s\n%s", e, traceback.format_exc())
        ctx.broll = {"error": f"{type(e).__name__}: {e}", "replaced": [], "kept": []}
        ctx.warn(f"--no-broll not applied: {type(e).__name__}: {e}")
        return
    ctx.dlog.record("broll", "no_broll", replaced=ctx.broll["replaced"], kept=ctx.broll["kept"])
    if follow and getattr(ctx.cfg, "premiere_normal_audio", True):
        # every picture plays its own sound on A1 (1_edit.xml): the captions and the preview hear that sound too --
        # mike005: under the clip that plays on over a meme the captions copied the meme's "hey" / "oh" while A1
        # says "okay you got her today" (what you wrote)
        for s in ctx.broll["cutlist"].segments:
            if (s.audio or {}).get("mute"):
                s.audio = {k: v for k, v in s.audio.items() if k != "mute"}
    if ctx.broll["replaced"] or ctx.broll.get("other_video"):
        p = ctx.cfg.debug_dir / "cutlist_no_broll.json"
        ctx.broll["cutlist"].save(p)
        ctx.broll["path"] = ctx.paths["broll"] = str(p)
    for n in ctx.broll.get("notes") or []:
        log.info("--no-broll: %s", n)


OTHER_MARGIN_S = 1.0       # the second opinion on a stretch: its own audio, this far around it


def competitor_speech(ctx: Context) -> Any:
    """``speech_of(t0, t1)`` for broll.apply_no_broll: the words [(as said, start s, end s, prob)] the competitor's
    audio says in [t0, t1) (competitor seconds; a word counts where its middle is), transcribed with the captions'
    model (cached) -- from the whole competitor audio (Whisper on a short cut-out piece can miss its speech, or
    invent some, by a sample's difference), and when that hears no speech there, from the stretch's own audio as a
    second opinion: the surer of the two. None when there is nothing to transcribe with (no other-video detection
    then: warned once)."""
    from . import broll, transcribe
    y = ctx.comp_audio
    if y is None or not len(y):
        return None
    err = transcribe.available()
    sr = int(ctx.audio_sr)
    model = str(getattr(ctx.cfg, "caption_model", "large-v3") or "large-v3")
    language = str(getattr(ctx.cfg, "caption_language", "en") or "") or None
    told: list[bool] = []
    whole: list[Any] = []

    def words_in(a: int, b: int) -> list[Any]:
        return transcribe.transcribe_words(y[a:b], sr, model, language, ctx.cache)

    def sure(ws: list[tuple]) -> int:
        return sum(1 for w in ws if w[3] >= broll.OTHER_MIN_PROB)

    def speech_of(t0: float, t1: float) -> list[tuple[str, float, float, float]] | None:
        if err:
            if not told:
                told.append(True)
                ctx.warn(f"NOT-IN-RAW stretches not checked for another video's speech: {err}")
            return None
        try:
            if not whole:
                log.info("other video: transcribing the competitor's audio (%.1f s) to look for speech that is not "
                         "in the RAW under the NOT-IN-RAW stretches", len(y) / float(sr))
                whole.append(words_in(0, len(y)))
            best = [(w.raw or w.text, float(w.start), float(w.end), float(w.prob)) for w in whole[0]
                    if t0 <= 0.5 * (float(w.start) + float(w.end)) < t1]
            if not broll.is_speech(best):
                a, b = max(0, int((t0 - OTHER_MARGIN_S) * sr)), min(len(y), int(math.ceil((t1 + OTHER_MARGIN_S) * sr)))
                off = a / float(sr)
                own = [(w.raw or w.text, off + float(w.start), off + float(w.end), float(w.prob)) for w in words_in(a, b)
                       if t0 <= off + 0.5 * (float(w.start) + float(w.end)) < t1]
                best = own if sure(own) > sure(best) else best
        except Exception as e:  # noqa: BLE001 - e.g. no model download: the stretch is handled as before
            ctx.warn(f"the competitor's audio at {t0:.2f}-{t1:.2f} s could not be transcribed ({type(e).__name__}: "
                     f"{e}): not checked for another video's speech")
            return None
        return best
    return speech_of


def export_cutlist(ctx: Context) -> Cutlist:
    """The cut list the XML / EDL / CSV are written from: --no-broll's when it replaced something, else the faithful one."""
    cl = (ctx.broll or {}).get("cutlist") if isinstance(ctx.broll, dict) else None
    return cl if cl is not None else ctx.cutlist


def write_cutlist(ctx: Context) -> Path:
    ctx.cutlist.provenance["timings"] = dict(ctx.timings)
    p = ctx.cfg.out / "cutlist.json"
    ctx.cutlist.save(p)
    ctx.paths["cutlist"] = str(p)
    return p


def footage_meta(ctx: Context) -> dict:
    """{basename: {width, height, fps_num, fps_den, frames, has_audio}} for export_ae / the mock."""
    out = {}
    for info in (ctx.raw_info, ctx.comp_info):
        fps = Fraction(info.fps)
        out[Path(info.path).name] = {"width": int(info.display_width or info.width),
                                     "height": int(info.display_height or info.height),
                                     "fps_num": fps.numerator, "fps_den": fps.denominator,
                                     "frames": int(info.nb_frames), "has_audio": bool(info.has_audio)}
    return out


def stage_ae(ctx: Context) -> None:
    from . import export_ae
    cfg = ctx.cfg
    if getattr(cfg, "premiere", False):         # Premiere-only: no AE plan, no JSX, no mock, no After Effects
        ctx.ae_run = {"status": "not_available", "reason": "Premiere-only run (--premiere): no After Effects export"}
        log.info("S7: skipped (--premiere: Premiere-only, no After Effects export)")
        return
    meta = footage_meta(ctx)
    ok, plan = _soft(ctx, "S7 ae_plan", lambda: export_ae.ae_plan(ctx.cutlist, cfg, meta))
    if not ok or plan is None:
        return
    ctx.plan = plan
    dump_json(ctx.plan, cfg.work / "ae_plan.json")
    jsx = cfg.out / "build_ae_project.jsx"
    ok, _ = _soft(ctx, "S7 write_jsx", lambda: export_ae.write_jsx(ctx.cutlist, ctx.plan, jsx, cfg))
    if not ok or not jsx.exists():
        return
    ctx.paths["jsx"] = str(jsx)
    for scenario in MOCK_SCENARIOS:
        ok, rec = _soft(ctx, f"S7 mock run ({scenario})",
                        lambda s=scenario: export_ae.run_jsx_in_mock(jsx, meta, scenario=s))
        ctx.mock[scenario] = rec if ok and rec is not None else {
            "status": "error", "error": (ctx.errors[-1]["error"] if ctx.errors else "no record")}
    dump_json(ctx.mock, cfg.work / "ae_mock_runs.json")
    if not ctx.env.get("ae_app"):
        ctx.ae_run = {"status": "not_available",
                      "reason": f"After Effects not installed on this machine ({ctx.env.get('os')})"}
    elif not getattr(cfg, "run_ae", True):
        ctx.ae_run = {"status": "not_available", "reason": "skipped (--no-ae): run build_ae_project.jsx in After Effects"}
    else:
        ctx.ae_run = run_after_effects(ctx.env, jsx, timeout=float(getattr(cfg, "ae_timeout_s", 600.0)))
    if ctx.ae_run.get("status") == "ok":
        ctx.paths["aep"] = ctx.ae_run["aep"]
    elif ctx.ae_run.get("status") == "failed":
        ctx.warn(f"After Effects run failed: {ctx.ae_run.get('error') or str(ctx.ae_run.get('stderr', ''))[-300:]}")


def match_preview_usable(ctx: Context) -> bool:
    """preview_recreation.mp4 is itself a match-geometry render at competitor size and fps."""
    cfg = ctx.cfg
    if cfg.layout_mode != "match" or ctx.main_fps != ctx.comp_fps:
        return False
    req = parse_size(cfg.comp_size)
    if req is not None and tuple(req) != (int(ctx.cutlist.competitor["width"]), int(ctx.cutlist.competitor["height"])):
        return False
    p = ctx.paths.get("preview")
    return bool(p) and Path(p).exists()


def match_render_context(ctx: Context) -> Any:
    """render_preview.RenderContext for a match-geometry render at competitor size and fps."""
    from . import render_preview
    cl = ctx.cutlist
    return render_preview.make_context(cl, ctx.cfg, layout_mode="match",
                                       target_size=(int(cl.competitor["width"]), int(cl.competitor["height"])),
                                       fps=ctx.comp_fps)


DELIVERABLES = (   # (name, path under the run's extras folder; the xml in the run folder): checked by s9_8
    ("jsx", "build_ae_project.jsx"), ("aep", "recreated_edit.aep"), ("cutlist", "cutlist.json"),
    ("csv", "cutlist.csv"), ("xml", run_folders.EDIT_XML), ("edl", "recreated_edit.edl"),
    ("preview", "preview_recreation.mp4"), ("compare", "compare.mp4"), ("debug_mapping", "debug/mapping.png"),
    ("debug_scores", "debug/scores.png"), ("debug_layout", "debug/layout.png"))
DIAGNOSTIC_DELIVERABLES = ("debug_mapping", "debug_scores", "debug_layout")   # missing -> listed, never a failure


def stage_exports(ctx: Context) -> None:
    from . import export_xml_edl, render_preview
    cfg, cl, out = ctx.cfg, ctx.cutlist, ctx.cfg.out
    ex = export_cutlist(ctx)                  # --no-broll: cutaways replaced (the preview / compare stay faithful)
    csv, xml, edl = out / "cutlist.csv", cfg.deliver / run_folders.EDIT_XML, out / "recreated_edit.edl"
    produced: dict[str, bool] = {}
    produced["csv"], _ = _soft(ctx, "S8 cutlist.csv", lambda: export_xml_edl.write_csv(ex, csv))
    premiere = bool(getattr(cfg, "premiere", False))
    rp = None
    if premiere:
        ex, rp = premiere_plan(ctx, ex)
        ex = premiere_media(ctx, ex)            # day 13: V1 plays the original RAW, A1 its stereo sound (5.1 ...)
        ctx.premiere_cutlist = ex
        produced["xml"], ctx.premiere_xml = _soft(ctx, "S8 Premiere XML",
                                                  lambda: export_xml_edl.write_premiere_xml(ex, xml, cfg, rp))
    else:
        produced["xml"], _ = _soft(ctx, "S8 FCP7 XML", lambda: export_xml_edl.write_fcp7_xml(ex, xml, cfg))
    produced["edl"], _ = _soft(ctx, "S8 EDL", lambda: export_xml_edl.write_edl(ex, edl, cfg))
    for key, p in (("csv", csv), ("xml", xml), ("edl", edl)):
        if produced[key] and p.exists():
            ctx.paths[key] = str(p)
    validation: dict = {"ok": False, "errors": ["XML/EDL not written: validation not run"]}
    if produced["xml"] and produced["edl"] and xml.exists() and edl.exists():
        ok, res = _soft(ctx, "S8 validate exports", lambda: (
            export_xml_edl.validate_premiere_exports(ex, xml, edl, cfg, rp, ctx.speech, ctx.shots) if premiere
            else export_xml_edl.validate_exports(ex, xml, edl)))
        validation = res if ok and isinstance(res, dict) else {"ok": False, "errors": ["validation raised"]}
        if validation.get("gaps"):
            ctx.warn(f"Premiere XML: {len(validation['gaps'])} clip(s) leave part of the template window uncovered -- "
                     "the run fails: " + "; ".join(validation["gaps"]))
        if validation.get("repeat_problems"):
            ctx.warn(f"Premiere XML: {len(validation['repeat_problems'])} repeat(s) of RAW footage / audio left -- the "
                     "run fails: " + "; ".join(validation["repeat_problems"]))
        if validation.get("item_problems"):
            ctx.warn(f"Premiere XML: {len(validation['item_problems'])} item(s) Premiere would skip or misplace on "
                     "import -- the run fails: " + "; ".join(validation["item_problems"]))
        if validation.get("speech_problems"):
            ctx.warn(f"Premiere XML: {len(validation['speech_problems'])} audio cut(s) inside speech -- the run "
                     "fails: " + "; ".join(validation["speech_problems"]))
        if validation.get("link_problems"):
            ctx.warn(f"Premiere XML: {len(validation['link_problems'])} clip(s) not linked one to one with their "
                     "audio / picture -- the run fails: " + "; ".join(validation["link_problems"]))
        if validation.get("person_problems"):
            ctx.warn(f"Premiere XML: {len(validation['person_problems'])} clip(s) do not show the person speaking -- "
                     "the run fails: " + "; ".join(validation["person_problems"]))
        if validation.get("audio_problems"):
            ctx.warn(f"Premiere XML: {len(validation['audio_problems'])} A1 problem(s) -- every audio clip must carry "
                     "the audio chain (its normalisation, Volume 0 dB, Panner 0, nothing else but its speed), unmuted, "
                     "without keyframes; the run fails: " + "; ".join(validation["audio_problems"]))
        if validation.get("transition_problems"):
            ctx.warn(f"Premiere XML: {len(validation['transition_problems'])} transition(s) -- every cut must be a hard "
                     "cut; the run fails: " + "; ".join(validation["transition_problems"]))
        if validation.get("sync_problems"):
            ctx.warn(f"Premiere XML: {len(validation['sync_problems'])} sound problem(s) -- A1 must be each picture's "
                     "own RAW sound, with no jump or stutter at a cut; the run fails: "
                     + "; ".join(validation["sync_problems"]))
        if validation.get("ending_problems"):
            ctx.warn("Premiere XML: the edit does not end on the competitor's last RAW moment -- the run fails: "
                     + "; ".join(validation["ending_problems"]))
        warn_flash_silence(ctx, validation)
        if validation.get("ok") is not True:
            ctx.warn(f"XML/EDL re-parse validation failed: {validation.get('errors') or validation.get('error')}")
    ctx.exports = dict(validation)
    if not cfg.skip_preview:
        # --frame: preview_recreation.mp4 becomes your edit seen through the frame (stage_finish); the competitor-timed
        # recreation the checks and compare.mp4 read goes to debug/
        prev = (cfg.debug_dir / "recreation_check.mp4") if ctx.frame is not None else out / "preview_recreation.mp4"
        prev.parent.mkdir(parents=True, exist_ok=True)
        with _stage(ctx, "S8.preview"):
            ok, res = _soft(ctx, "S8 preview_recreation.mp4",
                            lambda: render_preview.render_preview(cl, ctx.raw_info.path, prev, cfg))
            ctx.preview = res if ok and isinstance(res, dict) else {}
        produced["preview"] = ok
        if ok and prev.exists():
            ctx.paths["preview"] = str(prev)
    if not cfg.skip_compare:
        cmp_path = out / "compare.mp4"
        produced["compare"] = False
        with _stage(ctx, "S8.compare"):
            if match_preview_usable(ctx):
                ok, src = True, ctx.paths["preview"]
            else:
                ok, src = _soft(ctx, "S8 match-geometry render context", lambda: match_render_context(ctx))
            if ok and src is not None:
                produced["compare"], _ = _soft(ctx, "S8 compare.mp4", lambda: render_preview.render_compare(
                    ctx.comp_info.path, src, cl, cmp_path, cfg))
        if produced["compare"] and cmp_path.exists():
            ctx.paths["compare"] = str(cmp_path)
    ctx.exports.update(collect_deliverables(ctx, produced))


def premiere_media(ctx: Context, ex: Cutlist) -> Cutlist:
    """Day 13, keep the original RAW: the files 1_edit.xml plays (edit_media.prepare) -- V1 the original RAW (hard
    linked / copied into extras/media as raw.<ext>, an .mkv remuxed), A1 the same file's sound or, for 5.1 / a sound
    that starts late / another codec, a stereo WAV made with the analysis copy's own audio steps (checked sample-exact
    against it). An original Premiere cannot place frame for frame (VFR, rotation, ...): a CRF 17 slow copy, and the
    report and the summary say why. The analysis, the cut list and every cache keep the analysed copy, which is removed
    at the end of the run (drop_analysis_copy). Anything failing here: the day-12 way (stereo_for_premiere) and a
    warning."""
    import copy as _copy
    if getattr(ctx, "raw_conform", None) is None or getattr(ctx, "raw_input", None) is None \
            or getattr(ctx, "raw_info", None) is None:
        return stereo_for_premiere(ctx, ex)
    from . import edit_media
    try:
        res = edit_media.prepare(ctx.raw_input, ctx.raw_info, ctx.raw_conform, ctx.cfg, ctx.cfg.media_dir)
    except Exception as e:  # noqa: BLE001 - the edit is still made, on the analysed copy as before
        log.error("the RAW for Premiere: %s\n%s", e, traceback.format_exc())
        ctx.warn(f"the original RAW could not be placed for Premiere ({type(e).__name__}: {e}) -- 1_edit.xml plays the "
                 "tool's converted copy, as before day 13")
        return stereo_for_premiere(ctx, ex)
    if getattr(ctx, "excerpt", None) is not None and res.get("line"):     # run 19: it is the piece, not the movie
        res["line"] = (str(res["line"]).replace("V1 plays the original RAW (", "V1 plays the piece of the movie the run "
                                                "analysed, for now (", 1)
                       + " -- at the end of the run 1_edit.xml is moved onto the movie itself")
    ctx.edit_media = res
    ctx.dlog.record("premiere", "edit_media", picture={k: v for k, v in res["picture"].items() if k != "check"},
                    sound={k: v for k, v in (res.get("sound") or {}).items() if k != "sync"},
                    sync=(res.get("sound") or {}).get("sync"), line=res.get("line"))
    log.info("the RAW for Premiere: %s", res.get("line"))
    if res.get("fallback") and res["picture"].get("how") == "checked_copy":
        ctx.warn(f"the original RAW cannot be used in Premiere as it is ({res['fallback']}) -- 1_edit.xml plays the "
                 f"copy the tool made once in S2, extras/media/{res['picture'].get('name')} "
                 f"({res['picture'].get('encoder')}; not converted a second time)")
    elif res.get("fallback"):
        ctx.warn(f"the original RAW cannot be used in Premiere as it is ({res['fallback']}) -- 1_edit.xml plays a "
                 f"converted copy, extras/media/{res['picture'].get('name')} (H.264 CRF {edit_media.DELIVERY_CRF}, "
                 f"preset {edit_media.DELIVERY_PRESET})")
    out = _copy.copy(ex)
    out.raw = edit_media.premiere_block(ex.raw, res, ctx.cfg.out_dir)
    return out


def drop_analysis_copy(ctx: Context) -> dict:
    """Day 13: once the run is finished (checked, report written), the tool's converted analysis copy
    (media/raw_ae.<ext>) goes -- 1_edit.xml plays the original RAW (premiere_media); edit_media.drop_analysis_copy says
    when it is kept. Premiere runs only; never fails the run."""
    em = getattr(ctx, "edit_media", None) or {}
    conf = getattr(ctx, "raw_conform", None)
    pic = (em.get("picture") or {}).get("path")
    if not getattr(ctx.cfg, "premiere", False) or not pic or conf is None or not bool(getattr(conf, "conformed", False)):
        return {}
    from . import edit_media
    try:
        xmls = sorted({p for d in (Path(ctx.cfg.deliver), Path(ctx.cfg.out_dir)) if d.is_dir() for p in d.glob("*.xml")})
        res = edit_media.drop_analysis_copy(conf.path, pic, xmls, getattr(ctx.cfg, "raw", None))
    except Exception as e:  # noqa: BLE001 - the run is done; at worst the copy stays
        log.warning("the analysis copy %s could not be removed (%s: %s)", Path(conf.path).name, type(e).__name__, e)
        return {}
    if res.get("removed"):
        log.info("the analysis copy media/%s removed (%.2f GB) -- 1_edit.xml plays media/%s", Path(conf.path).name,
                 res["bytes"] / 1024 ** 3, Path(pic).name)
    else:
        log.info("the analysis copy media/%s kept (%s)", Path(conf.path).name, res.get("why") or "?")
    ctx.dlog.record("premiere", "drop_analysis_copy", **res)
    return res


def stereo_for_premiere(ctx: Context, ex: Cutlist) -> Cutlist:
    """A RAW whose sound has more than two channels (5.1, 7.1: an echo in Premiere -- the surround channels mixed in;
    your laptop009 fix used a stereo file): 1_edit.xml plays ``media/raw_stereo.<ext>`` instead -- the RAW's picture
    copied as it is and one stereo track of its dialogue (front left / right + centre; stereo.py). The analysis, the
    cut list and the caches keep the RAW itself. A copy that fails: the RAW as it is, with the old warning. Day 12:
    raw_stereo is the run's one RAW file -- the analysis copy is removed when the run is done (one_raw_file)."""
    import copy as _copy
    n_ch = int(ex.raw.get("audio_channels") or 0) if bool(ex.raw.get("has_audio", True)) else 0
    if n_ch <= 2 or getattr(ctx, "raw_conform", None) is None:
        return ex
    from . import stereo
    src = Path(ctx.raw_conform.path)
    try:
        res = stereo.stereo_copy(src, Path(ctx.cfg.media_dir) / (stereo.NAME + (src.suffix.lower() or ".mp4")))
    except Exception as e:  # noqa: BLE001 - the edit is still made, on the RAW's own sound
        log.error("stereo copy failed: %s\n%s", e, traceback.format_exc())
        ctx.warn(f"the RAW's audio has {n_ch} channels (5.1?) and its stereo copy failed ({type(e).__name__}: {e}): "
                 f"1_edit.xml puts it on A1 as one {n_ch}-channel clip -- check in Premiere that A1 plays the dialogue "
                 "(the centre channel) without an echo")
        return ex
    ctx.dlog.record("premiere", "stereo_copy", **res)
    ctx.stereo = res
    out = _copy.copy(ex)
    out.raw = stereo.stereo_block(ex.raw, res["path"], ctx.cfg.out_dir)
    return out


def one_raw_file(ctx: Context) -> dict:
    """Day 12: one RAW file per run. A 5.1 RAW's 1_edit.xml plays media/raw_stereo.<ext> (stereo_for_premiere: the
    picture copied as it is, stereo sound) -- once the run is finished (checked, report written), the analysis copy
    (media/raw.<ext>: a hard link / copy of the RAW, or media/raw_ae.<ext>: its conform) is removed, so the run folder
    holds the RAW once (stereo.one_raw_file says when it is kept). Premiere runs only (an After Effects project imports
    the analysis copy). Never fails the run."""
    st = getattr(ctx, "stereo", None) or {}
    conf = getattr(ctx, "raw_conform", None)
    if not getattr(ctx.cfg, "premiere", False) or not st.get("path") or conf is None:
        return {}
    from . import stereo
    try:
        xmls = sorted({p for d in (Path(ctx.cfg.deliver), Path(ctx.cfg.out_dir)) if d.is_dir()
                       for p in d.glob("*.xml")})
        res = stereo.one_raw_file(conf.path, st["path"], xmls, getattr(ctx.cfg, "raw", None))
    except Exception as e:  # noqa: BLE001 - the run is done; at worst the copy stays
        log.warning("one RAW file: could not remove the analysis copy %s (%s: %s)", Path(conf.path).name,
                    type(e).__name__, e)
        return {}
    name, single = Path(conf.path).name, Path(st["path"]).name
    if res.get("removed"):
        gb = res["bytes"] / 1024 ** 3
        log.info("one RAW file: media/%s removed (%.2f GB%s) -- 1_edit.xml plays media/%s, the same picture with "
                 "stereo sound; the run folder holds the RAW once", name, gb,
                 ", a hard link of the downloaded RAW: no space freed" if not res["freed"] else "", single)
    else:
        log.info("one RAW file: media/%s kept (%s)", name, res.get("why") or "?")
    ctx.dlog.record("premiere", "one_raw_file", **res)
    return res


def premiere_plan(ctx: Context, ex: Cutlist) -> tuple[Cutlist, Any]:
    """The Premiere export's plan of the export cut list ``ex``: a speed-change sliver inside one take plays on
    (export_xml_edl.play_on_slivers), then the RAW's speech map, shot changes and people, the speech-safe cuts and the
    silences and repeats taken out. Returns (the cut list written, the ripple of its cuts)."""
    from .export_xml_edl import join_takes, no_transitions, play_on_slivers, snap_takes, take_jump_s
    # never a transition (night 5): every dissolve of the competitor is a hard cut on its middle frame
    ex, hard = no_transitions(ex)
    for d in hard:
        ctx.dlog.record("premiere", "dissolve_hardened", **d)
        if d["cut"] is None:
            log.info("Premiere: S%02d's fade to / from black dropped (no transition: a hard cut)", d["segments"][0])
        else:
            log.info("Premiere: the %d-frame dissolve S%02d|S%02d is a hard cut at competitor frame %d (no "
                     "transitions)", d["frames"], d["segments"][0], d["segments"][1], d["cut"])
    # day 17 (task 7): look-alike scenes -- where the competitor's sound plays one RAW take straight through, the
    # pieces of look-alike RAW frames go on that take's line (sound_takes; MATCH_CUTS_SOUND_TAKES)
    from . import sound_takes
    ex, by_sound = sound_takes.apply(ctx, ex)
    for d in by_sound:
        ctx.dlog.record("premiere", "sound_take", **d)
    if by_sound:
        log.info("Premiere: %d piece(s) put on the take the sound plays (look-alike frames): %s", len(by_sound),
                 ", ".join(f"S{d['segment']:02d} ({d['how']})" for d in by_sound[:40]))
    # run 18 (task 3): a piece put on a RAW moment another piece plays (a cartoon's held drawing) goes where its sound
    # is, when its picture is the same there -- the repeat removal then has nothing of the competitor to cut
    from . import repeat_sound
    ex, by_sound2 = repeat_sound.apply(ctx, ex)
    for d in by_sound2:
        ctx.dlog.record("premiere", "repeat_by_sound", **d)
    if by_sound2:
        log.info("Premiere: %d piece(s) on a RAW moment another piece plays put where the competitor's sound is (the "
                 "same picture there): %s", len(by_sound2),
                 ", ".join(f"S{d['segment']:02d} RAW {d['from']:.2f} -> {d['to']:.2f} s" for d in by_sound2[:40]))
    # the pieces of one continuous RAW take play as one (night 5, laptop009): no jump or stutter inside a take; a
    # piece that starts on a RAW shot change keeps the competitor's timing there (night 6, laptop004's flash)
    ex, takes, joined = join_takes(ex, take_shot_changes(ctx, ex), getattr(ctx.cfg, "premiere_normal_audio", True))
    for d in joined:
        ctx.dlog.record("premiere", "take_joined", **d)
    if joined:
        log.info("Premiere: %d piece(s) of one continuous RAW take play on its line (%d within %.0f ms of it, %d "
                 "starting on a RAW shot change at their own moment, %d freezes of the take's frame played on, %d "
                 "doubted slivers played over): %s", len(joined),
                 sum(1 for d in joined if d["how"] == "continues"), 1000 * take_jump_s(ex.raw_fps),
                 sum(1 for d in joined if d["how"] == "on a shot change"),
                 sum(1 for d in joined if d["how"] == "freeze played on"),
                 sum(1 for d in joined if d["how"] == "played over"),
                 ", ".join(f"S{d['segment']:02d} ({1000 * d['jump_s']:+.0f} ms)" for d in joined))
    if getattr(ctx.cfg, "keep_speed", False):
        from .keep_speed import keep_speed
        n0 = int(ex.competitor["frames"])
        ex, ctx.keep_map = keep_speed(ex)
        ex = snap_takes(ex, takes)
        n1 = int(ex.competitor["frames"])
        changed = sum(1 for s in ex.segments if s.type == "raw") if ctx.keep_map.stretched else 0
        ctx.dlog.record("premiere", "keep_speed", frames_before=n0, frames_after=n1, knots=ctx.keep_map.knots)
        log.info("every RAW clip at 100 %% (--speed changes the edit afterwards) -- the edit runs %.2f s instead of the "
                 "competitor's %.2f s (%d RAW clip(s), the same moments in the same order)", n1 / float(ex.comp_fps),
                 n0 / float(ex.comp_fps), changed)
        if not ctx.keep_map.stretched:
            log.info("100 %%: the competitor changes no clip's speed -- nothing to do")
    if not getattr(ctx.cfg, "premiere_mirror", False):
        from .export_xml_edl import unmirror
        ex, n_mirror = unmirror(ex)
        if n_mirror:
            ctx.dlog.record("premiere", "unmirrored", segments=n_mirror)
            log.info("Premiere: the competitor's mirror taken off %d segment(s) -- the same part of the RAW, the right "
                     "way round, as in your finished edits (--mirror keeps it)", n_mirror)
            ctx.unmirrored = n_mirror
    ex, slivers = play_on_slivers(ex)
    for d in slivers:
        ctx.dlog.record("premiere", "sliver_played_on", **d)
        if "jump_s" in d:
            log.info("Premiere: S%02d (%d frames, %.0f ms off its take) plays on the take's line", d["segment"],
                     d["comp_out"] - d["comp_in"], 1000 * d["jump_s"])
        else:
            log.info("Premiere: S%02d (%d frames at %.0f %%) plays at 100 %% inside its take", d["segment"],
                     d["comp_out"] - d["comp_in"], 100 * d["speed"])
    ctx.speech = speech_of(ctx, ex)
    ctx.shots = shots_of(ctx, ex)
    ctx.cfg.premiere_shots = ctx.shots           # from here on V1 cuts land on the RAW's shot changes (snap_to_shots)
    ctx.people = people_of(ctx, ex)
    ctx.cfg.premiere_people = ctx.people         # from here on premiere_clips frames on the person speaking
    ctx.silence = repeat_plan(ctx, ex, silence_plan(ctx, ex))
    rp = ctx.silence.get("ripple")
    beats = ctx.silence.get("beats") or []
    # the short action-captioned beats on the final timeline: the silence check leaves their quiet alone
    ctx.cfg.premiere_beats = [(rp.map(a), rp.map(b)) for a, b in beats] if rp is not None else list(beats)
    return ex, rp


def silence_lines(plan: dict) -> list[str]:
    """The end summary's silence lines: the totals, then every removed silence (its time in the edit before the
    removal, its length, where the cut now is)."""
    from .silence import tc
    if not plan:
        return []
    if plan.get("off"):
        end = plan.get("ending") or {}
        return [f"kept ({plan['off']})"] + ([f"the ending: the competitor closes on {end['cut_s']:.2f} s not from the RAW "
                                             f"(a meme / outro): cut -- the edit ends on its last RAW moment"]
                                           if end else [])
    if plan.get("error"):
        return [f"not removed ({plan['error']})"]
    from .silence import settings_line
    rows = plan.get("rows") or []
    head = (f"{len(rows)} removed, {plan['removed_s']:.2f} s in all; length {tc(plan['old_s'])} -> {tc(plan['new_s'])}"
            if rows else f"none found; length {tc(plan.get('old_s', 0))}")
    return [head, settings_line(plan)] + [f"{tc(r['start_s'])}-{tc(r['end_s'])}  {r['len_s']:.2f} s  (cut at "
                                          f"{tc(r['new_at_s'])} in the new edit)" for r in rows]


def repeat_plan(ctx: Context, cl: Cutlist, plan: dict) -> dict:
    """repeats.add_to_plan: the repeats of RAW footage / audio cut out of the Premiere export with the silences (one
    ripple); a failure warns and leaves them (the XML's repeat check then fails the run)."""
    from . import repeats
    try:
        out = repeats.add_to_plan(plan, cl, ctx.cfg)
    except Exception as e:  # noqa: BLE001 - reported; the hard check decides
        log.error("repeat removal failed: %s\n%s", e, traceback.format_exc())
        ctx.warn(f"repeats not removed: {type(e).__name__}: {e}")
        return plan
    rows = out["repeats"]["rows"]
    log.info("repeat removal: %d repeats cut (%.2f s)", len(rows), out["repeats"]["removed_s"])
    ctx.dlog.record("repeats", "removed", rows=rows, left=len(out["repeats"]["left"]))
    return out


def person_lines(ctx: Context) -> list[str]:
    """The end summary's person lines (speakers.py): how the clips' people were checked on the final XML, every clip
    re-framed to show the person speaking (with its time in the edit) and every problem (which fails the run)."""
    ex = getattr(ctx, "exports", None) or {}
    pp = getattr(getattr(ctx, "people", None), "people", None)
    n = ex.get("person_counts") or {}
    probs = list(ex.get("person_problems") or [])
    rows = list((getattr(ctx, "premiere_xml", None) or {}).get("reframed") or [])
    head = (f"{n.get('clips', 0)} V1 clips checked ({n.get('speaker', 0)} with the person speaking found by "
            f"{getattr(pp, 'asd', '?')}, {n.get('biggest face', 0)} the biggest face, {n.get('a person', 0)} nobody "
            f"speaking, {n.get('nobody', 0)} nobody in the picture); {len(rows)} re-framed to show the person speaking"
            + (f"; {len(probs)} PROBLEM(S) -- the run fails" if probs else ""))
    return ([head] + [f"{r['tc']}  {r['label']}: {r['note']}" for r in rows] + [f"PROBLEM: {p}" for p in probs] +
            [f"not checked: {e}" for e in ex.get("person_exceptions") or []])


def link_lines(exports: dict) -> list[str]:
    """The end summary's linked-clips lines (export_xml_edl.premiere_link_problems on the final XML): how many V1
    clips are linked to their own A1 clip, then every clip left unlinked on purpose and every problem (which fails
    the run)."""
    n = exports.get("link_counts") or {}
    probs, exc = list(exports.get("link_problems") or []), list(exports.get("link_exceptions") or [])
    head = (f"{n.get('linked', 0)} of {n.get('v1', 0)} V1 clips linked to their own A1 clip ({n.get('a1', 0)} A1 "
            "clips): move, trim or cut one and its audio goes with it" +
            (f"; {len(exc)} not linked on purpose" if exc else "") +
            (f"; {len(probs)} PROBLEM(S) -- the run fails" if probs else ""))
    return [head] + [f"not linked on purpose: {e}" for e in exc] + [f"PROBLEM: {p}" for p in probs]


def repeat_lines(plan: dict) -> list[str]:
    """The end summary's repeat lines: how many were removed, then each with both times (the edit before the
    removal, sequence timecode), the RAW it repeats and where the cut now is."""
    rep = (plan or {}).get("repeats")
    if rep is None:
        return []
    fps = Fraction(rep.get("fps") or "60")
    rows = rep.get("rows") or []
    head = (f"{len(rows)} removed, {rep['removed_s']:.2f} s in all" if rows else "none found") + \
        ("; repeats over 0.5 s kept (--allow-repeats)" if rep.get("allow") else "")
    out = [head]
    for r in rows:
        what = "a stutter at a cut" if r["kind"] == "stutter" else "the same moment twice"
        out.append(f"{timecode(int(r['a']), fps)}-{timecode(int(r['b']), fps)} {r['track']} {r['removed']} repeated "
                   f"{timecode(int(r['copy'][0]), fps)}-{timecode(int(r['copy'][1]), fps)} {r['kept']} (RAW "
                   f"{r['raw_s'][0]:.2f}-{r['raw_s'][1]:.2f} s, {r['len_s']:.2f} s): {what}, removed {r['why']}; cut "
                   f"at {timecode(int(r['new_at']), fps)} in the new edit")
    for d in rep.get("left") or []:
        out.append(f"{d['track']} {d['removed']} / {d['kept']} RAW {d['raw'][0] / float(fps):.2f}-"
                   f"{d['raw'][1] / float(fps):.2f} s: not removed (inside a cross dissolve)")
    return out


ACTION_BEAT_MAX_S = 1.0     # an action-captioned beat this short is kept whole (action_beats); a longer one is not


def action_beats(ctx: Context) -> list[tuple[int, int]]:
    """The short beats (ACTION_BEAT_MAX_S) the competitor shows an action caption over ("*looks over*": its burned-in
    captions, read by caption_ocr -- cached, the captions stage reads the same), as sequence frames of the Premiere
    plan before its cuts: the speech-safe cuts and the silence removal keep them whatever is heard there -- a quick
    reaction is content (021: the 0.5 s "*looks over*" shot after "gentlemen" was trimmed to a 5-frame flash; you kept
    its 0.5 s). Longer ones follow the usual rules: you cut 021's 1.4 s "*disgusted*" and 2.2 s "*laughing*" the
    competitor showed. [] when the competitor has no readable captions."""
    try:
        from . import caption_ocr
        from .captions import _read_spans, is_action_text
        from .export_xml_edl import premiere_factor, premiere_settings
        layout = getattr(ctx.cutlist, "layout", None) or {}
        info = ctx.comp_info
        wh = (int(info.display_width or info.width), int(info.display_height or info.height))
        if caption_ocr.caption_band(layout, wh) is None or caption_ocr.available():
            return []
        spans = _read_spans(ctx, layout, ctx.comp_fps).get("spans") or []
        fac = premiere_factor(ctx.comp_fps, premiere_settings(ctx.cfg)["fps"])
        km = ctx.keep_map if ctx.keep_map is not None and ctx.keep_map.stretched else None
        out, names = [], []
        for d in spans:
            if is_action_text(str(d.get("ocr") or "").strip()):
                a, b = int(d["comp_in"]), int(d["comp_out"])
                if (b - a) / float(ctx.comp_fps) > ACTION_BEAT_MAX_S + 1e-9:
                    continue                    # a long reaction: the usual rules (you cut 021's 1.4 s "*disgusted*")
                names.append(f"{str(d.get('ocr')).strip()} ({timecode(a, ctx.comp_fps)}, {(b - a) / float(ctx.comp_fps):.2f} s)")
                if km is not None:
                    a, b = km.map(a), km.map(b)
                out.append((a * fac, b * fac))
        if out:
            log.info("action captions on the competitor: %d short beat(s) kept whatever is heard there: %s", len(out),
                     ", ".join(names)[:400])
        return out
    except Exception as e:  # noqa: BLE001 - the cuts are planned without them
        log.warning("action captions not read for the cuts (%s: %s)", type(e).__name__, e)
        return []


def sound_elsewhere_beats(ctx: Context, cl: Cutlist) -> list[tuple[int, int]]:
    """repeat_sound.sound_elsewhere as sequence frames of the Premiere plan before its cuts (as action_beats): the
    pieces whose picture is not where the competitor's sound is -- their A1 is not the competitor's sound, so its
    quiet there is no pause to cut."""
    try:
        from . import repeat_sound
        from .export_xml_edl import premiere_factor, premiere_settings
        ranges = repeat_sound.sound_elsewhere(ctx, cl)
        if not ranges:
            return []
        fac = premiere_factor(ctx.comp_fps, premiere_settings(ctx.cfg)["fps"])
        km = ctx.keep_map if ctx.keep_map is not None and ctx.keep_map.stretched else None
        out = [((km.map(a) if km is not None else a) * fac, (km.map(b) if km is not None else b) * fac)
               for a, b in ranges]
        log.info("silence removal: %d piece(s) whose picture is not where the competitor's sound is -- no pause cut "
                 "there (A1 is not the competitor's sound): %s", len(out),
                 ", ".join(f"{timecode(a, ctx.comp_fps)}-{timecode(b, ctx.comp_fps)}" for a, b in ranges[:20]))
        return out
    except Exception as e:  # noqa: BLE001 - the silences are planned without it
        log.warning("silence removal: the sound check not used (%s: %s)", type(e).__name__, e)
        return []


def silence_plan(ctx: Context, cl: Cutlist) -> dict:
    """silence.plan_premiere of the Premiere export. With --remove-silence: the speech-safe cuts (ctx.speech), then the
    silences of the RAW audio under my clips; by default neither ({'off': ...}: the competitor's cut points, the edit
    ends on its last RAW moment). A failure warns and keeps every silence (and every cut where the plan put it: the
    speech check then decides)."""
    from . import silence
    from .config import cuts_pauses, removes_silence
    remove = removes_silence(ctx.cfg)
    pauses = cuts_pauses(ctx.cfg)             # the default (night 6): the pauses inside the takes, carefully
    beats = action_beats(ctx) if (remove or pauses) else []
    if (remove or pauses) and os.environ.get("MATCH_CUTS_PAUSE_SOUND_CHECK", "").strip() == "1":
        beats = beats + sound_elsewhere_beats(ctx, cl)    # run 18 (task 3): OFF -- it cost video37 a caption and a cut
    try:
        plan = silence.plan_premiere(cl, ctx.raw_audio, int(ctx.audio_sr), ctx.cfg, words_reader(ctx),
                                     ctx.speech if (remove or pauses) else None, remove=remove or pauses,
                                     shots=ctx.shots, keep=beats, pauses=pauses)
        if not remove:
            if not pauses:
                plan["off"] = "--keep-silence"
            plan["speech"] = dict(plan.get("speech") or {}, off="the competitor's cut points are kept (the default; "
                                                                "--remove-silence moves the cuts off speech)")
            plan = with_ending(ctx, cl, plan)
        plan["pauses"] = pauses
        plan["beats"] = beats
    except Exception as e:  # noqa: BLE001 - the uncut edit is still a valid deliverable
        log.error("silence removal failed: %s\n%s", e, traceback.format_exc())
        ctx.warn(f"silences not removed: {type(e).__name__}: {e}")
        return {"error": f"{type(e).__name__}: {e}"}
    moved = (plan.get("speech") or {}).get("rows") or []
    log.info("speech-safe cuts: %d cut(s) moved; silence removal: %d silences cut (%.2f s; %.2f s -> %.2f s); %s",
             len(moved), len(plan["rows"]), plan["removed_s"], plan["old_s"], plan["new_s"],
             silence.settings_line(plan))
    ctx.dlog.record("silence", "removed", rows=plan["rows"], levels=plan["levels"], settings=plan["settings"],
                    moved=moved)
    return plan


def competitor_ending(ctx: Context, cl: Cutlist) -> int | None:
    """The sequence frame (the Premiere plan of ``cl``, before any cut) where the competitor's last RAW moment ends
    when it closes on something that is not from the RAW -- a meme or outro over its own sound (no RAW audio line
    under it, FX-14) -- else None. mike005: the competitor ends on a 1 s meme after the last line; the clip before
    played on over it (and into the next line) and you cut that, ending on the competitor's last RAW frame."""
    from .export_xml_edl import premiere_factor, premiere_settings
    segs = sorted(ctx.cutlist.segments, key=lambda s: int(s.comp_in))        # the competitor's edit as matched
    raw = [s for s in segs if s.type == "raw"]
    if not raw:
        return None
    end = max(int(s.comp_out) for s in raw)
    after = [s for s in segs if int(s.comp_in) >= end]
    last = max(raw, key=lambda s: int(s.comp_out))
    if not after or any((s.audio or {}).get("line") for s in after) or last.transition_out:
        return None                       # it ends on the RAW, its RAW sound runs on, or it dissolves into the end
    km = ctx.keep_map if ctx.keep_map is not None and ctx.keep_map.stretched else None
    e = int(km.map(end)) if km is not None else end
    fac = premiere_factor(cl.comp_fps, premiere_settings(ctx.cfg)["fps"])
    n = int(cl.competitor["frames"]) * fac
    return e * fac if e * fac < n else None


def with_ending(ctx: Context, cl: Cutlist, plan: dict) -> dict:
    """The default plan with the competitor's closing insert cut off (competitor_ending): the edit ends on the
    competitor's last RAW moment, nothing filled in after it; cfg.premiere_ending holds that frame for the XML's
    ending check (None: the end of the edit)."""
    from .export_xml_edl import premiere_settings
    from .silence import Cut, Ripple
    ctx.cfg.premiere_ending = None
    a = competitor_ending(ctx, cl)
    old = plan.get("ripple")
    if a is None or old is None or old.before is not None:
        return plan
    f = float(premiere_settings(ctx.cfg)["fps"])
    n = old.n_frames
    rp = Ripple([c for c in old.cuts if c.b <= a] + [Cut(a, n, a / f, n / f)], n)
    ctx.cfg.premiere_ending = a
    log.info("the competitor ends on %.2f s that are not from the RAW (a meme / outro over its own sound): cut -- "
             "the edit ends on its last RAW moment, %.2f s", (n - a) / f, a / f)
    return dict(plan, ripple=rp, cuts=[(c.a, c.b) for c in rp.cuts], new_s=round(rp.new_frames / f, 3),
                ending={"from_s": round(a / f, 3), "cut_s": round((n - a) / f, 3)})


def speech_of(ctx: Context, cl: Cutlist) -> Any:
    """The RAW's speech map (speech.py) for the speech-safe cuts and the hard speech check, or None (no RAW audio /
    it failed: warned): the RAW's loudness everywhere, its words where the edit plays it (+- SPEECH_MARGIN_S) --
    transcribed with the recheck model (medium.en; the captions' model with --caption-recheck-model none) and,
    as a second opinion on what was said, the captions' model."""
    from . import silence, speech, transcribe
    from .export_xml_edl import premiere_audio, premiere_clips, premiere_settings
    if ctx.raw_audio is None or not len(ctx.raw_audio) or not bool(cl.raw.get("has_audio", True)):
        return None
    try:
        sr = int(ctx.audio_sr)
        dur = len(ctx.raw_audio) / float(sr)
        f = float(premiere_settings(ctx.cfg)["fps"])
        clips, _, _ = premiere_clips(cl, ctx.cfg)
        heard = []
        for it in premiere_audio(cl, clips, ctx.cfg):
            a, b = sorted((it["in"] / f, it["out"] / f))
            heard.append((max(0.0, a - SPEECH_MARGIN_S), min(dur, b + SPEECH_MARGIN_S)))
        heard = _merge_ranges(heard)
        words = also = None
        models = []
        if transcribe.available() is None and heard:
            cfg = ctx.cfg
            cap = str(getattr(cfg, "caption_model", "large-v3") or "large-v3")
            rec = str(getattr(cfg, "caption_recheck_model", "") or "")
            main = str(getattr(cfg, "speech_map_model", "") or "") or (rec if rec.lower() not in ("", "none") else cap)
            language = str(getattr(cfg, "caption_language", "en") or "") or None
            words = raw_words(ctx, heard, main, language)
            models.append(main)
            if cap != main and words is not None and not getattr(cfg, "fast", False):
                also = raw_words(ctx, heard, cap, language)
                models.append(cap)
        else:
            ctx.warn("speech-safe cuts: no transcription here -- speech told from silence by loudness alone")
        sm = speech.speech_map(ctx.raw_audio, sr, silence.Settings.from_cfg(ctx.cfg), words, also,
                               heard if words is not None else None)
        sm.levels["models"] = models
        n_breath = sum(1 for s in sm.sounds if not s.speech)
        log.info("speech map of the RAW: %d sounds (%d breaths / noises), %s words (%s)", len(sm.sounds), n_breath,
                 "no" if words is None else len(words), ", ".join(models) or "no transcript")
        return sm
    except Exception as e:  # noqa: BLE001 - the plan's cuts stay; the run cannot be checked for cuts inside speech
        log.error("speech map failed: %s\n%s", e, traceback.format_exc())
        ctx.warn(f"speech map failed ({type(e).__name__}: {e}): cuts not moved off speech, not checked")
        ctx.unchecked.append(f"no audio cut inside speech (the speech map failed: {type(e).__name__}: {e})")
        return None


SPEECH_MARGIN_S = 3.0      # the RAW transcribed this far around what the edit plays (a cut may move that far)


def people_of(ctx: Context, cl: Cutlist) -> Any:
    """Who is in the picture and who speaks where the edit plays the RAW (people.py: YuNet faces, Light-ASD speaking
    scores on the GPU when there is one), as the speakers.Context the Premiere framing and its hard check use (the
    RAW's speech from ctx.speech, its shot changes over the whole RAW when the analysis proxy holds every frame --
    the 250 px rule holds only inside one shot --, else where the edit plays it); None when it cannot be done (no
    RAW video, it failed: warned -- the framing is then the competitor's and not checked for the person speaking)."""
    from . import people, shots, speakers
    from .export_xml_edl import premiere_clips, premiere_settings
    from .transcribe import resample
    if not getattr(ctx.cfg, "premiere", False) or getattr(ctx.cfg, "people", True) is False:
        return None
    try:
        info = ctx.raw_info
        f = float(premiere_settings(ctx.cfg)["fps"])
        clips, _, _ = premiere_clips(cl, ctx.cfg)
        ranges = [tuple(sorted((c.src_in / f, c.src_out / f))) for c in clips]
        audio16 = None
        if ctx.raw_audio is not None and len(ctx.raw_audio):
            audio16 = resample(ctx.raw_audio, int(ctx.audio_sr))
        proxy = getattr(ctx, "raw_proxy", None)
        whole = None
        if proxy is not None and getattr(proxy, "index_map", None) is None:
            whole = shots.seconds(shots.raw_shot_changes(info, None, ctx.cache, proxy), Fraction(info.fps))
        cuts = whole if whole is not None else list(ctx.shots or [])
        pp = people.analyse(str(info.path), float(info.fps), ranges, audio16, cuts, ctx.cache, info.file_hash)
        speech = [(s.s0, s.s1) for s in ctx.speech.sounds if s.speech] if ctx.speech is not None else []
        sp = speakers.Context(pp, speech, cuts if (whole is not None or ctx.shots is not None) else None,
                              (float(cl.raw["width"]), float(cl.raw["height"])))
        log.info("people of the RAW: %d faces tracked, speaking scored by %s; %d shot changes for the framing",
                 len(pp.tracks), pp.asd, len(cuts))
        return sp
    except Exception as e:  # noqa: BLE001 - the edit is still made with the competitor's framing
        log.error("people analysis failed: %s\n%s", e, traceback.format_exc())
        ctx.warn(f"who is speaking could not be found ({type(e).__name__}: {e}): the framing is the competitor's and "
                 "is not checked for the person speaking")
        ctx.unchecked.append(f"the person speaking in the picture (who speaks could not be found: {type(e).__name__}: "
                             f"{e})")
        return None


def take_shot_changes(ctx: Context, cl: Cutlist) -> list[float]:
    """The RAW's shot changes (RAW seconds) where the competitor's cut list ``cl`` plays it, for join_takes: a piece
    starting on one keeps the competitor's timing. [] when they cannot be found (logged; shots_of warns later)."""
    from . import shots
    try:
        cf = float(Fraction(cl.comp_fps))
        ranges = []
        for s in cl.segments:
            if s.type == "raw" and s.raw_in_seconds is not None and not s.time_remap_keys:
                t0 = float(s.raw_in_seconds)
                t1 = t0 + float(s.speed) * (int(s.comp_out) - int(s.comp_in)) / cf
                ranges.append((min(t0, t1), max(t0, t1)))
        if not ranges:
            return []
        ks = shots.raw_shot_changes(ctx.raw_info, ranges, ctx.cache, getattr(ctx, "raw_proxy", None))
        return shots.seconds(ks, Fraction(ctx.raw_info.fps))
    except Exception as e:  # noqa: BLE001 - the takes are then joined on their lines (the flash check still runs)
        log.error("RAW shot changes for the takes failed: %s\n%s", e, traceback.format_exc())
        return []


def shots_of(ctx: Context, cl: Cutlist | None = None) -> list[float] | None:
    """The RAW's shot changes (RAW seconds; shots.py) where the edit plays it (``cl``; None: the whole RAW), for the
    flash-frame rules and check; None when they could not be found (warned: the run is not checked for flashes)."""
    from . import shots
    from .export_xml_edl import premiere_clips, premiere_settings
    try:
        info = ctx.raw_info
        ranges = None
        if cl is not None:
            f = float(premiere_settings(ctx.cfg)["fps"])
            clips, _, _ = premiere_clips(cl, ctx.cfg)
            ranges = [tuple(sorted((c.src_in / f, c.src_out / f))) for c in clips]
        ks = shots.raw_shot_changes(info, ranges, ctx.cache, getattr(ctx, "raw_proxy", None))
        out = shots.seconds(ks, Fraction(info.fps))
        log.info("RAW shot changes: %d where the edit plays it%s", len(out),
                 (": " + ", ".join(f"{t:.2f} s" for t in out[:12])) if out else "")
        return out
    except Exception as e:  # noqa: BLE001 - the edit is still made; flashes are then not guarded / checked
        log.error("RAW shot changes failed: %s\n%s", e, traceback.format_exc())
        ctx.warn(f"RAW shot changes not found ({type(e).__name__}: {e}): flash frames not guarded or checked")
        ctx.unchecked.append(f"no flash frames at a cut (the RAW's shot changes could not be found: {type(e).__name__}: "
                             f"{e})")
        return None


def warn_flash_silence(ctx: Context, v: dict) -> None:
    """The run warnings of the flash and silence-across-cut checks (both fail the run)."""
    if v.get("flash_problems"):
        ctx.warn(f"Premiere XML: {len(v['flash_problems'])} flash frame(s) -- a piece of a RAW shot under "
                 "0.25 s at a cut; the run fails: " + "; ".join(v["flash_problems"]))
    if v.get("silence_problems"):
        ctx.warn(f"Premiere XML: {len(v['silence_problems'])} cut(s) with more silence than --pad-after + "
                 "--pad-before -- the run fails: " + "; ".join(v["silence_problems"]))


def _merge_ranges(rs: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for a, b in sorted(rs):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def raw_words(ctx: Context, ranges: list[tuple[float, float]], model: str, language: str | None) -> list | None:
    """The words of the RAW in ``ranges`` (s), timed on the RAW (each range transcribed on its own, cached by
    content), or None when the transcription failed (warned)."""
    from . import transcribe
    sr = int(ctx.audio_sr)
    out = []
    try:
        for a, b in ranges:
            i0, i1 = int(round(a * sr)), int(round(b * sr))
            for w in transcribe.transcribe_words(ctx.raw_audio[i0:i1], sr, model, language, ctx.cache):
                out.append(dataclasses.replace(w, start=w.start + i0 / sr, end=w.end + i0 / sr))
    except Exception as e:  # noqa: BLE001 - e.g. the model download failed
        ctx.warn(f"speech-safe cuts: no word timings from {model} ({type(e).__name__}: {e}); loudness alone")
        return None
    return out


BIG_MOVE_S = 0.23          # a cut moved this far out (a clip playing on / starting earlier to keep out of a sound): you
#                            undid every such move on video017/018 (7 of 7) and kept the smaller ones -- flagged


def big_move(r: dict, fps: float = 60.0) -> bool:
    """A speech-safe row that moved a cut outwards by BIG_MOVE_S or more (the clip plays on / starts earlier)."""
    out = (r.get("edge") == "end" and r.get("frames", 0) > 0) or (r.get("edge") == "start" and r.get("frames", 0) < 0)
    return out and abs(int(r.get("frames", 0))) / fps >= BIG_MOVE_S - 1e-9


def speech_lines(plan: dict) -> list[str]:
    """The end summary's lines on the speech-safe cuts: how many cuts were moved off speech (and how), then each --
    a move out of BIG_MOVE_S or more flagged to check by hand."""
    sp = (plan or {}).get("speech")
    if not sp:
        return []
    if sp.get("off"):
        return [f"off: {sp['off']}"]
    if not sp.get("on"):
        return ["not checked (no speech map of the RAW)"]
    rows = sp.get("rows") or []
    lv = sp.get("levels") or {}
    models = ", ".join(lv.get("models") or []) or "loudness alone"
    head = (f"{sum(1 for r in rows if r['edge'] in ('start', 'end'))} clip edge(s) moved, "
            f"{sum(1 for r in rows if r['edge'] == 'whole')} clip(s) left with nothing to play removed "
            f"(words: {models})" if rows else f"no cut needed moving (words: {models})")
    big = sum(1 for r in rows if big_move(r))
    if big:
        head += (f"; {big} moved out {BIG_MOVE_S:g} s or more -- CHECK BY HAND (you undid every move this big on "
                 "video017/018)")
    out = [head]
    for r in rows:
        if r["edge"] == "whole":
            out.append(f"{r['clip']}: removed -- the clip before it now plays all it had (RAW {r['from_s']:.2f}-"
                       f"{r['to_s']:.2f} s)")
        elif r["edge"] == "audio line":
            out.append(f"{r['clip']}: its audio line moved {r['frames']:+d} frame(s) so A1 plays on where the picture "
                       "does not cut")
        elif r["edge"] == "dissolve":
            out.append(f"{r['clip']}: the A1 cut under its cross dissolve slid {r['frames']:+d} frame(s) out of speech")
        else:
            how = ("plays on" if r["frames"] > 0 else "ends earlier") if r["edge"] == "end" else \
                ("starts later" if r["frames"] > 0 else "starts earlier")
            out.append(f"{r['clip']} {how} by {abs(r['frames'])} frame(s): RAW {r['from_s']:.2f} -> "
                       f"{r['to_s']:.2f} s{' (was inside speech)' if r.get('inside') else ''}"
                       f"{(' -- ' + repr(r['said'])) if r.get('said') else ''}"
                       + (f" -- CHECK BY HAND: {abs(r['frames']) / 60.0:.2f} s out" if big_move(r) else ""))
    return out


def words_reader(ctx: Context):
    """``words_of(y)`` for the silence removal: the words heard in 16 kHz audio y (faster-whisper, the captions'
    model, cached by audio content), or None when transcription is not available here -- the cuts then follow the
    loudness alone (said in the summary)."""
    from . import transcribe
    if transcribe.available() is not None:
        return None
    cfg = ctx.cfg
    model = str(getattr(cfg, "caption_model", "large-v3") or "large-v3")
    language = str(getattr(cfg, "caption_language", "en") or "") or None

    def words_of(y):
        try:
            return transcribe.transcribe_words(y, int(ctx.audio_sr), model, language, ctx.cache)
        except Exception as e:  # noqa: BLE001 - e.g. the model download failed: loudness alone
            ctx.warn(f"silence removal: no word timings ({type(e).__name__}: {e}); cuts from loudness alone")
            return None
    return words_of


def collect_deliverables(ctx: Context, produced: dict[str, bool] | None = None) -> dict:
    """The prompt's deliverables after S7/S8 (REQ-6, DESIGN §7 D5): ``files`` {name: path | None (not
    produced by THIS run)}, ``skipped`` {name: reason} (explicitly skipped: --skip-preview/--skip-compare,
    the .aep when After Effects is not installed), ``missing`` [names; debug plots go to
    ``missing_diagnostics``], ``ok`` / ``validation_ok`` (the XML/EDL re-parse validation passed) and
    ``errors`` (its errors). report.md / verify.json are written after
    verification (a failure there is a run error, exit 2) and added to ``files`` by the pipeline later."""
    cfg, out = ctx.cfg, ctx.cfg.out
    produced = dict(produced or {})
    files: dict[str, str | None] = {}
    skipped: dict[str, str] = {}
    for name, rel in DELIVERABLES:
        p = (cfg.deliver if name == "xml" else out) / rel
        ok = produced.get(name, True)
        if name == "jsx":
            ok = bool(ctx.paths.get("jsx"))
        elif name == "cutlist":
            ok = ctx.cutlist is not None
        elif name == "aep":
            st = (ctx.ae_run or {}).get("status")
            if st != "ok":
                if st in (None, "not_available"):
                    skipped[name] = (ctx.ae_run or {}).get("reason") or "After Effects not installed on this machine"
                files[name] = None
                continue
            p = Path(ctx.ae_run.get("aep") or p)
        elif name == "preview" and cfg.skip_preview:
            skipped[name] = "--skip-preview"
            files[name] = None
            continue
        elif name == "preview" and ctx.paths.get("preview"):
            p = Path(ctx.paths["preview"])            # --frame: the competitor-timed one is debug/recreation_check.mp4
        elif name == "compare" and cfg.skip_compare:
            skipped[name] = "--skip-compare"
            files[name] = None
            continue
        files[name] = str(p) if ok and p.exists() else None
    for name, conf in (("media_raw", ctx.raw_conform), ("media_competitor", ctx.comp_conform)):
        mp = getattr(conf, "path", None) if conf is not None else None
        files[name] = str(mp) if mp and Path(mp).exists() else None
    missing = [k for k, v in files.items() if v is None and k not in skipped and k not in DIAGNOSTIC_DELIVERABLES]
    missing_diag = [k for k in DIAGNOSTIC_DELIVERABLES if files.get(k) is None]
    val_ok = ctx.exports.get("ok") is True if isinstance(ctx.exports, dict) else False
    errors = list((ctx.exports or {}).get("errors") or []) if not val_ok else []
    return {"files": files, "skipped": skipped, "missing": missing, "missing_diagnostics": missing_diag,
            "ok": val_ok, "validation_ok": val_ok, "errors": errors}


def deliverables_check(ctx: Context) -> dict:
    """Pipeline-side 's9_8_deliverables' (used when verify does not provide it): every deliverable exists
    unless explicitly skipped, the XML/EDL re-parse validation passed, no S7/S8 stage error."""
    ex = ctx.exports if isinstance(ctx.exports, dict) else {}
    files = ex.get("files") or {}
    skipped = ex.get("skipped") or {}
    missing = [k for k, p in files.items() if k not in skipped and k not in DIAGNOSTIC_DELIVERABLES
               and (not p or not Path(p).exists())]
    warns = [f"debug file missing: {k}" for k in DIAGNOSTIC_DELIVERABLES if k in files and not files.get(k)]
    fails = [f"deliverable missing: {k}" for k in missing]
    if not files:
        fails.append("no deliverables recorded (S7/S8 did not run)")
    if ex.get("ok") is not True:
        errs = list(ex.get("errors") or [])
        fails.append(f"XML/EDL validation did not pass: {'; '.join(map(str, errs[:5])) or 'not run'}")
    fails += [f"stage error: {e.get('stage')}: {e.get('error')}" for e in ctx.errors]
    n_ok = sum(1 for k, p in files.items() if p and k not in missing)
    summary = (f"{n_ok} deliverables present" + (f", skipped: {', '.join(sorted(skipped))}" if skipped else "")
               if not fails else f"{len(fails)} problem(s): {fails[0]}")
    return {"status": "fail" if fails else "pass", "summary": summary, "missing": missing,
            "skipped": dict(skipped), "failures": fails, "warnings": warns, "source": "pipeline"}


def stage_captions(ctx: Context) -> None:
    """captions.srt (captions.py): never fails the run -- a problem is a warning and a note in the report. Each part
    has a time limit (captions.PART_LIMIT_S, 24 Nov): one that runs too long stops with a warning, the edit goes on."""
    from . import captions
    from .common import TooLong, time_limit
    lim = captions.PART_LIMIT_S
    try:
        with time_limit(lim["captions"], "the captions"):
            ctx.captions = captions.run_captions(ctx)
    except (Exception, TooLong) as e:  # noqa: BLE001 - captions are an extra: the edit stands on its own
        log.error("captions failed: %s\n%s", e, traceback.format_exc())
        ctx.captions = {"error": f"{type(e).__name__}: {e}"}
        ctx.warn(f"captions.srt not written: {type(e).__name__}: {e}")
    if ctx.captions.get("path"):
        ctx.paths["captions"] = ctx.captions["path"]
        try:
            with time_limit(lim["after-pass"], "the captions' after-pass"):
                post_captions_step(ctx)
        except TooLong as e:                    # the captions as the caption step wrote them
            ctx.captions["post"] = {"error": str(e), "pairs": [], "retimed": []}
            ctx.warn(f"captions: {e} -- the captions stay as written")
    if ctx.captions.get("placeholders") and bool(getattr(ctx.cfg, "action_captions", True)):
        # night 9: each *...* placeholder filled with a suggested action (a vision model on the frames the edit shows
        # there and the lines said around it, in your style; unsure: the placeholder stays) -- never fails the run
        from . import action_captions
        try:
            with time_limit(lim["action captions"], "the action captions"):
                action_captions.fill_run(ctx)
        except (Exception, TooLong) as e:  # noqa: BLE001 - the placeholders stay
            log.error("action captions failed: %s\n%s", e, traceback.format_exc())
            ctx.captions["actions"] = {"error": f"{type(e).__name__}: {e}", "suggested": [], "kept": []}
            ctx.warn(f"no action suggested for the *...* placeholders ({type(e).__name__}: {e}) -- they stay")


def write_pause_list(ctx: Context) -> None:
    """Night 15 (task 13): 3_pauses.txt next to 1_edit.xml -- every pause of pause_list.MIN_PAUSE_S or more between
    two words inside one of its clips, with its timecode (the captions' words, at the edit's --speed); nothing is cut.
    In no cached stage; never fails the run."""
    from . import pause_list
    caps = ctx.captions if isinstance(getattr(ctx, "captions", None), dict) else {}
    words = caps.get("words_final") or []
    k = float(getattr(ctx.cfg, "premiere_speed", 1.0) or 1.0)
    if words and abs(k - 1.0) > 1e-9:
        words = [[w[0], float(w[1]) / k, float(w[2]) / k] for w in words]
    res = pause_list.write(Path(ctx.cfg.deliver_dir), words)
    if isinstance(getattr(ctx, "finish", None), dict):
        ctx.finish["pauses"] = {"path": res.get("path"), "n": len(res.get("pauses") or []), "error": res.get("error")}
    if res.get("path"):
        found = res.get("pauses") or []
        log.info("pauses: %d inside the clips (%.2f s or more, %.2f s in all) listed in %s -- nothing cut", len(found),
                 pause_list.MIN_PAUSE_S, sum(x["seconds"] for x in found), pause_list.FILE_NAME)


def post_captions_step(ctx: Context) -> None:
    """Day 13 (post_captions.py, in no cached stage): the pairs kept together joined (caption rule 9, where it is
    safe) and the captions timed on the edit's transcript moved onto the sound 1_edit.xml plays where the two
    disagree -- never fails the run (a problem: the captions stay as written, and the report says why)."""
    from . import post_captions
    try:
        post_captions.run(ctx)
    except Exception as e:  # noqa: BLE001 - the captions as the caption step wrote them
        log.error("captions after-pass failed: %s\n%s", e, traceback.format_exc())
        ctx.captions["post"] = {"error": f"{type(e).__name__}: {e}", "pairs": [], "retimed": []}


def prepare_frame(ctx: Context) -> Any:
    """--frame (frame.py): the frame PNG copied into the run's media folder (1_edit.xml points at the copy, so the run
    keeps working when the input moves), the Premiere sequence set to its size and the window to its hole, and
    extras/frame.json written; the Frame, or None without --frame (a frame that cannot be read stops the run: the
    command line checked it already)."""
    cfg = ctx.cfg
    if not getattr(cfg, "premiere", False) or not str(getattr(cfg, "frame_png", "") or ""):
        return None
    import shutil
    from . import frame as frame_mod
    src = Path(cfg.frame_png)
    cfg.media_dir.mkdir(parents=True, exist_ok=True)
    dst = cfg.media_dir / ("frame" + (src.suffix.lower() or ".png"))
    if src.resolve() != dst.resolve():
        shutil.copyfile(src, dst)
    cfg.frame_png = str(dst.resolve())
    fr = frame_mod.apply_to_config(cfg)
    frame_mod.write_info(fr, cfg, cfg.out / "frame.json")
    x, y, w, h = cfg.premiere_window
    log.info("--frame %s (%dx%d): its transparent hole is x %.0f-%.0f, y %.0f-%.0f on the %s sequence -- every clip "
             "covers it; the PNG goes on V2", src.name, fr.width, fr.height, x, x + w, y, y + h, cfg.premiere_size)
    ctx.paths["frame"] = str(dst)
    return fr


def prepare_watermark(ctx: Context) -> str:
    """--watermark (night 10): the channel's watermark PNG copied into the run's media folder as watermark.png
    (1_edit.xml points at the copy: the run folder holds its own media); its path, or '' without --watermark."""
    cfg = ctx.cfg
    if not getattr(cfg, "premiere", False) or not str(getattr(cfg, "watermark_png", "") or ""):
        return ""
    import shutil
    src = Path(cfg.watermark_png)
    cfg.media_dir.mkdir(parents=True, exist_ok=True)
    dst = cfg.media_dir / ("watermark" + (src.suffix.lower() or ".png"))
    if src.resolve() != dst.resolve():
        shutil.copyfile(src, dst)
    cfg.watermark_png = str(dst.resolve())
    log.info("--watermark %s: on its own track above the frame for the whole edit -- Scale filling the sequence, "
             "Opacity %g %%, Blend Mode Overlay", src.name, float(getattr(cfg, "watermark_opacity", 75.0)))
    ctx.paths["watermark"] = str(dst)
    return str(dst)


def stage_finish(ctx: Context) -> None:
    """The Premiere edit's last step, after it was made, checked and captioned at 100 %: --speed (1_edit.xml and
    2_captions.srt played that fast -- the 100 % versions stay in extras/ as edit_100pct.xml / captions_100pct.srt) and
    --frame (preview_recreation.mp4 = 1_edit.xml seen through the frame). A problem is a warning: the 100 % edit then
    stays (with --speed) and the run fails its 1_edit.xml check."""
    cfg = ctx.cfg
    k = float(getattr(cfg, "premiere_speed", 1.0) or 1.0)
    xml = cfg.deliver / run_folders.EDIT_XML
    plan = Fraction(str(cfg.premiere_fps or "60"))
    rate = Fraction(str(getattr(cfg, "premiere_seq_rate", None) or plan))
    if abs(k - 1.0) <= 1e-9 and rate == plan and xml.exists() and plan_rate_fixes(cfg):
        fix_at_plan_rate(ctx, k, rate)         # 18 Nov: --sequence-fps 60 -- the day-13 fixes on the 60 fps sequence
    if (abs(k - 1.0) > 1e-9 or rate != plan) and xml.exists():
        from .config import rate_text
        what = " and ".join(([f"--speed {100 * k:g}"] if abs(k - 1.0) > 1e-9 else []) +
                            ([f"the RAW's {rate_text(rate)} fps"] if rate != plan else []))
        ok, res = _soft(ctx, "S8 --speed / frame rate", lambda: apply_final(ctx, k, rate))
        ctx.finish["speed"] = res if ok and isinstance(res, dict) else {"error": f"1_edit.xml at {what} failed",
                                                                         "speed": k}
        probs = (ctx.finish["speed"].get("problems") or []) if ok else [f"writing 1_edit.xml at {what} failed"]
        if ok and rate != plan and isinstance(ctx.exports, dict):
            # the checks run again on the delivered XML speak for it (its own timecodes); the others (speech, silence,
            # person, gap, other video, ending) read the 60 fps plan
            redo = ("XML ITEM", "XML EMPTY", "XML REPEAT", "XML FLASH", "XML AUDIO", "XML TRANSITION", "XML LINK",
                    "XML SYNC")
            kept = [e for e in ctx.exports.get("errors") or [] if not str(e).startswith(redo)]
            ctx.exports["errors"] = kept
            ctx.exports["ok"] = not kept
            ctx.exports["validation_ok"] = not kept
        if probs:
            ctx.warn(f"1_edit.xml at {what}: {len(probs)} problem(s) -- the run fails: " + "; ".join(probs[:6]))
            if isinstance(ctx.exports, dict):
                ctx.exports["ok"] = False
                ctx.exports["validation_ok"] = False   # what the deliverables check reads ("exports NOT validated")
                ctx.exports.setdefault("speed_problems", []).extend(probs)
                ctx.exports.setdefault("errors", []).extend(probs[:10])
    if ctx.frame is not None and not cfg.skip_preview and xml.exists():
        from . import premiere_preview
        dst = cfg.out / "preview_recreation.mp4"
        ok, res = _soft(ctx, "S8 framed preview", lambda: premiere_preview.render(xml, dst, cfg, ctx.frame))
        ctx.finish["preview"] = res if ok and isinstance(res, dict) else {"error": "not rendered"}
        if ok and dst.exists():
            ctx.paths["framed_preview"] = str(dst)


PLAN_RATE_FIXES = True        # 18 Nov: a sequence asked for at the planning rate gets the day-13 / run-18 fixes too
REDO_KINDS = ("XML ITEM", "XML EMPTY", "XML REPEAT", "XML FLASH", "XML AUDIO", "XML TRANSITION", "XML LINK", "XML SYNC")


def plan_rate_fixes(cfg: Any) -> bool:
    """The delivered sequence was asked for by its rate (--sequence-fps 60: the app, for a video that gets Topaz) --
    not "the RAW's rate" (the default: there the fixes are made after the rate change, as before)."""
    return PLAN_RATE_FIXES and str(getattr(cfg, "sequence_fps", "raw") or "raw").strip().lower() not in ("raw", "")


def fix_at_plan_rate(ctx: Context, k: float, rate: Fraction) -> dict | None:
    """18 Nov (the projects' notes: flash frames and "the RAW skips N ms: one take, cut" on almost every 60 fps edit):
    1_edit.xml written again with export_xml_edl's own fixes -- a sliver of the next / last RAW shot at the edit's end
    / start cut off, a flash of one or two RAW frames at a cut moved onto the RAW's shot change, a frame skipped
    inside one take played again -- which until now were only made on a sequence at the RAW's rate. 2_captions.srt
    follows what moved. Kept ONLY when it is no worse: the new edit's own hard checks (items, empty, repeats,
    flashes, audio, transitions, links, sync) find no more than the checked edit's did, and nothing else (a frame of
    it that plays another moment than the checked edit: XML RATE) -- else 1_edit.xml and 2_captions.srt are put back
    exactly as they were. Returns apply_final's result when it was kept, else None."""
    cfg = ctx.cfg
    xml = cfg.deliver / run_folders.EDIT_XML
    srt = cfg.deliver / run_folders.CAPTIONS_SRT
    try:
        was_xml = xml.read_bytes()
        was_srt = srt.read_bytes() if srt.exists() else None
    except OSError:
        return None
    was_px = dict(ctx.premiere_xml) if isinstance(ctx.premiere_xml, dict) else ctx.premiere_xml
    was_caps = (ctx.paths or {}).get("captions")
    old = [str(e) for e in ((ctx.exports or {}).get("errors") or []) if str(e).startswith(REDO_KINDS)] \
        if isinstance(ctx.exports, dict) else []
    ok, res = _soft(ctx, "S8 fixes at the sequence's rate", lambda: apply_final(ctx, k, rate, fix_plan=True))
    fixes = list((ctx.premiere_xml or {}).get("edit_fixes") or []) if isinstance(ctx.premiere_xml, dict) else []
    probs = [str(p) for p in (res.get("problems") or [])] if ok and isinstance(res, dict) else None
    why = ""
    if probs is None:
        why = "it could not be written"
    elif not fixes:
        why = "nothing to fix"
    elif not all(p.startswith(REDO_KINDS) for p in probs):
        why = "a check that is not one of the edit's own found something: " + "; ".join(
            p for p in probs if not p.startswith(REDO_KINDS))[:300]
    elif len(probs) > len(old):
        why = f"its checks find {len(probs)} thing(s), the checked edit's {len(old)}"
    if why:
        try:                                    # exactly as it was
            xml.write_bytes(was_xml)
            if was_srt is not None:
                srt.write_bytes(was_srt)
        except OSError as e:
            ctx.warn(f"1_edit.xml could not be put back after the fixes were not kept: {e}")
        ctx.premiere_xml = was_px
        if was_caps is not None:
            ctx.paths["captions"] = was_caps
        if why != "nothing to fix":
            log.info("1_edit.xml: the fixes on the %s fps sequence were not kept (%s) -- the edit as it was",
                     fps_str(rate), why)
        ctx.dlog.record("premiere", "plan_rate_fixes", kept=False, why=why, fixes=fixes[:10])
        return None
    if isinstance(ctx.exports, dict):           # the delivered XML's own checks speak for it now (as at another rate)
        kept = [e for e in ctx.exports.get("errors") or [] if not str(e).startswith(REDO_KINDS)]
        ctx.exports["errors"] = kept + probs[:10]
        ctx.exports["ok"] = not ctx.exports["errors"]
        ctx.exports["validation_ok"] = not ctx.exports["errors"]
        if probs:
            ctx.exports.setdefault("speed_problems", []).extend(probs)
    ctx.finish["speed"] = res
    log.info("1_edit.xml: fixed by itself on the %s fps sequence -- %s; its checks now find %d thing(s) (before: %d)",
             fps_str(rate), "; ".join(fixes)[:600], len(probs), len(old))
    if probs:
        ctx.warn(f"1_edit.xml: {len(probs)} thing(s) left to look at after the fixes: " + "; ".join(probs[:6]))
    ctx.dlog.record("premiere", "plan_rate_fixes", kept=True, fixes=fixes[:20], left=probs[:20], before=old[:20])
    return res


def apply_speed(ctx: Context, k: float) -> dict:
    """--speed alone (the sequence at the planning rate): apply_final."""
    return apply_final(ctx, k, None)


def apply_final(ctx: Context, k: float, rate: Fraction | None = None, fix_plan: bool = False) -> dict:
    """The finished edit as you get it: 1_edit.xml written again from the same plan -- every clip k times as fast
    (--speed: export_xml_edl.retime_edit) and the sequence at ``rate`` (night 7: the RAW's own rate,
    export_xml_edl.rerate_edit) -- and 2_captions.srt timed to it (each caption's start and end / k, onto the new
    frames the cuts went to); the checked files kept in extras/ (edit_100pct.xml / captions_100pct.srt with --speed,
    else edit_60fps.xml / captions_60fps.srt). Checked: the new XML's items, its frame track, every clip against the
    checked edit (speed_problems at the planning rate; at another rate final_xml_problems: the hard checks on its own
    numbers and every frame against the checked edit)."""
    import shutil
    from . import export_xml_edl as X
    from .captions import read_srt
    cfg = ctx.cfg
    xml = cfg.deliver / run_folders.EDIT_XML
    plan = Fraction(str(X.premiere_settings(cfg)["fps"]))
    rate = Fraction(rate) if rate is not None else plan
    tag = "100pct" if abs(k - 1.0) > 1e-9 else f"{X.rate_text(plan)}fps"
    base = cfg.out / f"edit_{tag}.xml"
    shutil.copyfile(xml, base)
    ex = ctx.premiere_cutlist
    rp = (ctx.silence or {}).get("ripple") if isinstance(ctx.silence, dict) else None
    res = X.write_premiere_xml(ex, xml, cfg, rp, speed=k, seq_rate=rate if rate != plan else None,
                               fix_plan_rate=bool(fix_plan))
    if isinstance(ctx.premiere_xml, dict):      # the end summary's times: the delivered edit's (its re-framed clips,
        ctx.premiere_xml = dict(ctx.premiere_xml, reframed=res.get("reframed") or [], fps=res.get("fps"),  # the
                                edit_fixes=res.get("edit_fixes") or [], end_cut=res.get("end_cut"))  # day-13 fixes)
    probs = X.premiere_item_problems(xml)
    if str(getattr(cfg, "frame_png", "") or ""):
        probs += X.frame_track_problems(xml, X.parse_premiere_xml(xml)["duration"])
    if str(getattr(cfg, "watermark_png", "") or ""):
        probs += X.watermark_track_problems(xml, X.parse_premiere_xml(xml)["duration"],
                                            float(getattr(cfg, "watermark_opacity", X.WATERMARK_OPACITY) or
                                                  X.WATERMARK_OPACITY))
    if rate == plan and not fix_plan:
        probs += X.speed_problems(base, xml, k)
    elif not probs:
        from .config import removes_silence
        probs += X.final_xml_problems(base, xml, k, getattr(cfg, "premiere_shots", None), ctx.raw_fps,
                                      removes_silence(cfg), bool(getattr(cfg, "allow_repeats", False)),
                                      int((res.get("end_cut") or {}).get("frames") or 0),
                                      [(int(j["put"]), int(j["frames"])) for j in res.get("take_jumps") or []],
                                      int((res.get("start_cut") or {}).get("frames") or 0))
    srt = cfg.deliver / run_folders.CAPTIONS_SRT
    both = abs(k - 1.0) > 1e-9 and rate != plan     # --speed at the RAW's rate: the fast edit on the 60 fps grid kept too
    sped = f"{100 * k:g}pct_{X.rate_text(plan)}fps"  # (check-all scores it: run_folders.planned_files)
    if both:
        X.write_premiere_xml(ex, cfg.out / f"edit_{sped}.xml", cfg, rp, speed=k)
    caps_n = 0
    if srt.exists():
        shutil.copyfile(srt, cfg.out / f"captions_{tag}.srt")
        rows = read_srt(srt)
        caps_n = len(rows)
        if both:
            (cfg.out / f"captions_{sped}.srt").write_text(scaled_srt(rows, k, float(plan)), encoding="utf-8",
                                                          newline="\n")
        pos_map = {int(a): int(b) for a, b in (res.get("pos_map") or {}).items()}
        moved = rate == plan and any(a != b for a, b in pos_map.items())    # 18 Nov: fixed at the planning rate
        srt.write_text(scaled_srt(rows, k, float(plan)) if rate == plan and not moved
                       else final_srt(rows, k, plan, rate, pos_map), encoding="utf-8", newline="\n")
        if ctx.captions.get("path"):
            ctx.paths["captions"] = str(srt)
    x0, x1 = X.parse_premiere_xml(base), X.parse_premiere_xml(xml)
    out = {"speed": k, "fps": fps_str(rate), "plan_fps": fps_str(plan), "clips": res.get("clips"), "captions": caps_n,
           "problems": probs, "seconds_100": round(x0["duration"] / float(plan), 3),
           "seconds": round(x1["duration"] / float(rate), 3), "base_xml": str(base)}
    log.info("1_edit.xml: %d clips%s%s -- %.2f s (the checked edit: %.2f s); %d captions timed to it; %s",
             res.get("clips") or 0, f" at {100 * k:g} %" if abs(k - 1.0) > 1e-9 else "",
             f" on a {X.rate_text(rate)} fps sequence (the RAW's rate)" if rate != plan else "", out["seconds"],
             out["seconds_100"], caps_n, "every check OK" if not probs else f"{len(probs)} problem(s)")
    ctx.dlog.record("premiere", "speed", **{kk: v for kk, v in out.items() if kk != "problems"}, problems=probs[:20])
    return out


def final_srt(rows: list[dict], k: float, plan: Fraction, rate: Fraction, pos_map: dict[int, int] | None = None
              ) -> str:
    """The SRT (captions.read_srt rows) on the finished sequence: each caption's start and end on the planning grid
    (``plan`` fps), / k as retime_edit rounds the cuts, then onto the frame of ``rate`` the cut at that place went to
    (``pos_map``: write_premiere_xml's, a caption starting on a cut still does), else the nearest; back to back stays
    back to back; a caption left shorter than 2 frames goes into the one before (captions.MIN_CAPTION_FRAMES)."""
    from .captions import MIN_CAPTION_FRAMES, frame_ms, ms_tc
    plan, rate = Fraction(plan), Fraction(rate)
    r = rate / plan
    pm = pos_map or {}

    def at(x: int) -> int:
        if rate == plan:
            return int(pm.get(int(x), int(x)))            # (18 Nov: fixed at the planning rate -- what moved)
        return pm[x] if x in pm else int(math.floor(Fraction(int(x)) * r + Fraction(1, 2)))
    caps = []
    for row in rows:
        f0 = int(round(float(row["start_ms"]) * float(plan) / 1000.0))
        f1 = int(round(float(row["end_ms"]) * float(plan) / 1000.0))
        if abs(k - 1.0) > 1e-9:
            f0, f1 = int(round(f0 / k)), int(round(f1 / k))
        text = "\n".join(line.strip() for line in str(row["text"]).splitlines() if line.strip())
        caps.append([at(f0), at(f1), text])
    out: list[list] = []
    prev_end = 0
    for a, b, text in caps:
        a = max(a, prev_end)
        b = max(b, a)
        if b - a < (MIN_CAPTION_FRAMES if rate != plan else 1):
            if out and out[-1][1] == a:
                out[-1][1] = b
            prev_end = max(prev_end, b)
            continue
        out.append([a, b, text])
        prev_end = b
    return "\n".join(f"{i}\n{ms_tc(frame_ms(a, rate))} --> {ms_tc(frame_ms(b, rate))}\n{text}\n"
                     for i, (a, b, text) in enumerate(out, start=1))


def scaled_srt(rows: list[dict], k: float, fps: float) -> str:
    """The SRT (captions.read_srt rows) with every caption starting and ending k times sooner (--speed): its frames of
    the sequence / k, rounded as retime_edit rounds the cuts (a caption that starts on a cut still does), written like
    captions.srt_text."""
    from .captions import frame_ms, ms_tc
    blocks = []
    prev_end = 0
    for i, r in enumerate(rows, start=1):
        f0 = int(round(float(r["start_ms"]) * fps / 1000.0))          # the 100 % edit's sequence frames
        f1 = int(round(float(r["end_ms"]) * fps / 1000.0))
        a = max(int(round(f0 / k)), prev_end)
        b = max(a + 1, int(round(f1 / k)))
        prev_end = b
        text = "\n".join(line.strip() for line in str(r["text"]).splitlines() if line.strip())
        blocks.append(f"{i}\n{ms_tc(frame_ms(a, Fraction(fps)))} --> {ms_tc(frame_ms(b, Fraction(fps)))}\n{text}\n")
    return "\n".join(blocks)


def full_res_check(ctx: Context) -> dict | None:
    """s9_9 (the thorough default, fullres.verify): every frame and every cut of the cut list at full resolution
    on the GPU, with verification's own layout masks. None when the pass does not run (--fast / no GPU)."""
    from . import fullres
    from . import verify as verify_mod
    if fullres.available(ctx.cfg) or not ctx.segments or getattr(ctx.cfg, "quick_checks", False) \
            or not getattr(ctx.cfg, "recreation_checks", True):
        return None                                  # (--quick-checks: check-all does not score it; 18 Nov:
        #                                              --no-recreation-checks -- a check of the recreation too)
    try:
        workers = gpu_workers(ctx.cfg, "9.9 full resolution")
        comp_st, raw_st = _full_frames(ctx)
        fm = ctx.fm if ctx.fm is not None else ctx.fm_pre
        res = fullres.verify(ctx.segments, ctx.n_comp, comp_st, raw_st, verify_mod._allowed_fn(ctx),
                             tuple(ctx.raw_proxy.full_size), ctx.comp_fps, ctx.raw_fps, int(ctx.raw_info.nb_frames),
                             pair_label=None if fm is None else np.asarray(fm.pair_label),
                             workers=workers)
    except Exception as e:  # noqa: BLE001 - an extra check that could not run: said, c1-c6 still decide
        log.error("full-resolution verification could not run: %s\n%s", e, traceback.format_exc())
        ctx.warn(f"full-resolution verification could not run ({type(e).__name__}: {e})")
        res = {"status": "not_available", "summary": f"could not run: {type(e).__name__}: {e}", "failures": []}
    finally:
        ctx.full_frames = None                       # the decoded frames are not needed after this
    ctx.full_res["verify"] = {k: v for k, v in res.items() if k != "rows"}
    log.info("verify s9_9_full_res: %s (%s)", res["status"], res["summary"])
    return res


def stage_verify(ctx: Context) -> None:
    from . import verify
    try:
        ctx.verify = verify.verify_all(ctx)
    except Exception as e:  # noqa: BLE001 - a crashed verification is a failed verification
        log.error("verification crashed: %s\n%s", e, traceback.format_exc())
        ctx.verify = verify.crashed_result(f"{type(e).__name__}: {e}")
    checks = ctx.verify.setdefault("checks", {})
    full = full_res_check(ctx)
    if full is not None:
        checks["s9_9_full_res"] = full
        if full["status"] == "fail":
            ctx.verify.setdefault("failures", []).extend(f"s9_9 full resolution: {f}" for f in full["failures"])
    if "s9_8_deliverables" not in checks:           # D5: deliverables count like every other check
        chk = deliverables_check(ctx)
        checks["s9_8_deliverables"] = chk
        if chk["status"] == "fail":
            ctx.verify.setdefault("failures", []).extend(f"s9_8 deliverables: {f}" for f in chk["failures"])
    run_checks(ctx, checks)
    p = ctx.cfg.out / "verify.json"
    dump_json(ctx.verify, p)
    ctx.paths["verify"] = str(p)
    ctx.dlog.record("verify", "criteria",
                    criteria={k: (v or {}).get("status") for k, v in ctx.verify.get("criteria", {}).items()},
                    checks={k: (v or {}).get("status") for k, v in ctx.verify.get("checks", {}).items()},
                    failures=ctx.verify.get("failures", [])[:50])
    for f in ctx.verify.get("failures", []):
        ctx.warn(f"verification: {f}")
    for w in (ctx.verify.get("checks", {}).get("s9_7_determinism") or {}).get("warnings", []):
        ctx.warn(w)


def stage_report(ctx: Context) -> None:
    from . import report
    p = ctx.cfg.out / "report.md"
    report.write_report(ctx, p)
    ctx.paths["report"] = str(p)


def _collect_paths(ctx: Context) -> None:
    out, top = ctx.cfg.out, ctx.cfg.deliver
    for key, p in (("xml", top / run_folders.EDIT_XML), ("captions", top / run_folders.CAPTIONS_SRT),
                   ("jsx", out / "build_ae_project.jsx"), ("aep", out / "recreated_edit.aep"),
                   ("cutlist", out / "cutlist.json"), ("csv", out / "cutlist.csv"), ("edl", out / "recreated_edit.edl"),
                   ("preview", out / "preview_recreation.mp4"), ("compare", out / "compare.mp4"),
                   ("report", out / "report.md"), ("verify", out / "verify.json"), ("media", out / "media"),
                   ("debug", out / "debug")):
        if p.exists():
            ctx.paths[key] = str(p)
    # this run's decision log is copied next to its report (debug/decisions.jsonl) when the run ends, so
    # every report links its own evidence even when WORK_DIR is shared by several clip pairs
    ctx.paths["decisions"] = str(ctx.cfg.debug_dir / "decisions.jsonl")
    ctx.paths["log"] = str(ctx.cfg.out / "match_cuts.log")
    ctx.paths["frame_map"] = str(ctx.cfg.work / "frame_map.npz")


def other_video_row(ctx: Context, m: dict, fps: Fraction) -> str:
    """One stretch of another video for the end summary: where it is, how long, where the competitor shows it, and
    how its captions were made."""
    a, b = int(m["in"]), int(m["out"])
    cap = next((r for r in (ctx.captions or {}).get("other_video") or [] if r.get("a") == a and r.get("b") == b), None)
    where = (f"; competitor {timecode(int(round(cap['t0'] * float(ctx.comp_fps))), Fraction(ctx.comp_fps))}-"
             f"{timecode(int(round(cap['t1'] * float(ctx.comp_fps))), Fraction(ctx.comp_fps))}" if cap else "")
    how = ("; captions: " + ", ".join(f"{n} {k}" for k, n in sorted(cap["how"].items())) if cap and cap.get("how") else
           "; no captions (no speech heard there)" if cap else "")
    return (f"{m['name']}: {(b - a) / float(fps):.2f} s{where} -- V1 and A1 left empty, put the other video "
            f"there{how}")


def hand_checks(ctx: Context) -> dict[str, list[str]]:
    """What to check by hand (the end-of-run summary, since report.md sits in extras/): the B-ROLL REPLACED spots and
    the uncertain / NOT-IN-RAW / retimed spots as 1_edit.xml marks them (sequence timecodes), the V1 clips with no
    audio on A1 on purpose ("audio"), the captions worth a look (the lists of the report's Captions section) and how
    many unclear caption words were rechecked."""
    cfg = ctx.cfg
    out: dict[str, list[str]] = {"broll": [], "spots": [], "captions": []}
    xml = ctx.paths.get("xml")
    if getattr(cfg, "premiere", False) and xml and Path(xml).exists():
        from .export_xml_edl import OTHER_VIDEO, _seq_rate, parse_premiere_xml, premiere_settings
        fps = Fraction(premiere_settings(cfg)["fps"])
        try:
            x_ = parse_premiere_xml(xml)
            markers = x_["markers"]
            fps = _seq_rate(x_)                 # the delivered sequence's own timecodes (night 7: the RAW's rate)
        except Exception as e:  # noqa: BLE001 - the summary lists what it can
            markers = []
            out["spots"].append(f"(the markers of {Path(xml).name} could not be read: {type(e).__name__}: {e})")
        for m in markers:
            span = f"{timecode(int(m['in']), fps)}-{timecode(int(m['out']), fps)}"
            name, comment = str(m.get("name") or ""), str(m.get("comment") or "")
            if name.startswith("B-ROLL REPLACED"):
                what = "the previous clip keeps playing" if "keeps playing" in comment else "the RAW of the audio there"
                out["broll"].append(f"{span}  {name}: {what}")
            elif name.startswith(OTHER_VIDEO):
                out.setdefault("other_video", []).append(other_video_row(ctx, m, fps))
            else:
                out["spots"].append(f"{span}  {name}: {comment[:90]}")
    elif ctx.cutlist is not None:
        fps = Fraction(ctx.comp_fps)
        for sg in ctx.cutlist.segments:
            if sg.type in ("uncertain", "not_in_raw"):
                out["spots"].append(f"{timecode(int(sg.comp_in), fps)}-{timecode(int(sg.comp_out), fps)}  "
                                    f"S{int(sg.id):02d}: {str(sg.label or sg.type)[:90]}")
        for r in (ctx.broll or {}).get("replaced") or []:
            out["broll"].append(f"{timecode(int(r['comp_in']), fps)}-{timecode(int(r['comp_out']), fps)}  "
                                f"B-ROLL REPLACED S{int(r['segment']):02d}: {r.get('showed', '')} replaced")
    exports = getattr(ctx, "exports", None)
    if getattr(cfg, "premiere", False) and isinstance(exports, dict) and "audio_exceptions" in exports:
        out["audio"] = list(exports.get("audio_exceptions") or [])
    if getattr(cfg, "premiere", False) and isinstance(exports, dict) and "link_counts" in exports:
        out["links"] = link_lines(exports)
    if getattr(cfg, "premiere", False) and getattr(ctx, "people", None) is not None:
        out["people"] = person_lines(ctx)
    em = getattr(ctx, "edit_media", None) or {}
    as_before = (em.get("picture") or {}).get("how") == "analysis" and (em.get("sound") or {}).get("how") != "wav"
    if getattr(cfg, "premiere", False) and em.get("line") and not as_before:   # day 13: which RAW files it plays
        out["raw_media"] = [str(em["line"])]
    px = getattr(ctx, "premiere_xml", None)      # day 13: small edit notes the tool fixed by itself
    if getattr(cfg, "premiere", False) and isinstance(px, dict) and px.get("edit_fixes"):
        out["edit_fixes"] = list(px["edit_fixes"])
    try:                                         # which speech model ran where (the GPU, or the CPU and why)
        from .transcribe import summary as asr_summary
        out["asr"] = asr_summary()
    except Exception:  # noqa: BLE001 - the summary must not fail the run
        pass
    comp = str(getattr(cfg, "competitor", "") or "")
    if (ctx.captions or {}).get("path") and comp and Path(comp).is_file():
        try:                                     # a test video with an answer key: how close my captions come
            from .caption_score import for_run, summary_lines
            from .common import file_hash
            got = for_run(comp, file_hash(comp), cfg.deliver, raw=str(getattr(cfg, "raw", "") or "") or None)
            if got is not None:
                out["caption_score"] = summary_lines(*got)
        except Exception as e:  # noqa: BLE001 - the summary must not fail the run
            out["caption_score"] = [f"(could not be scored: {type(e).__name__}: {e})"]
    if comp and Path(comp).is_file() and (Path(cfg.deliver) / "1_edit.xml").is_file():
        try:                                     # ... and how close my cuts come to the user's own edit
            from . import edit_score
            from .common import file_hash
            got = edit_score.for_run(comp, file_hash(comp), cfg.deliver, raw=str(getattr(cfg, "raw", "") or "") or None)
            if got is not None:
                out["cut_score"] = [f"{got[1].line()} -- answer key tests/real/{got[0]}"]
        except Exception as e:  # noqa: BLE001 - the summary must not fail the run
            out["cut_score"] = [f"(could not be scored: {type(e).__name__}: {e})"]
    cap = ctx.captions or {}

    def tc(c: dict) -> str:
        return f"{c.get('start_tc', '?')}-{c.get('end_tc', '?')}"
    rows = [f"{tc(c)}  *...* placeholder: write the action there" for c in cap.get("placeholders") or []]
    act_model = (cap.get("actions") or {}).get("model", "a vision model")
    rows += [f"{tc(r)}  '{r['text']}': a suggested action (what the picture shows, {act_model}) -- check it"
             for r in (cap.get("actions") or {}).get("suggested") or []]
    rules = cap.get("rules") or {}
    if rules:
        from .caption_rules import RULES
        order = {"flagged": 0, "changed": 1}
        rows += [f"{tc(r)}  '{r['text']}': rule {r['rule']} ({RULES[int(r['rule'])]}) -- {r['detail']}"
                 for r in sorted(rules.get("rows") or [], key=lambda r: (order.get(r["kind"], 2), r["start"]))]
    cn = cap.get("competitor_notes") or {}
    rows += [f"{tc(r)}  '{r['text']}': the competitor's caption could not be read, written from the words heard"
             for r in cn.get("from_transcript") or []]
    rows += [f"{tc(r)}  the competitor's caption could not be read and no words were heard: left out"
             for r in cn.get("unreadable") or []]
    rows += [f"{tc(r)}  '{r['text']}': completely inside a removed silence -- dropped"
             for r in cap.get("silence_dropped") or []]
    rows += [f"{tc(c)}  '{c['text']}': the OCR was unsure (readings {c.get('variants')})"
             for c in cap.get("captions") or [] if c.get("mode") == "competitor" and c.get("reads")
             and (float(c.get("agreement") or 1) < 0.6 or float(c.get("score") or 1) < 0.8)]
    rows += [f"{tc(c)}  '{c['text']}': {len(c['text'])} characters (the 24-character cap)"
             for c in cap.get("over_cap") or [] if c.get("mode") != "competitor"]
    rows += [(f"{tc(w)}  '{w['caption']}'" if w.get("caption") else f"{float(w['time']):.2f}s  '{w['text']}'")
             + f": rule 7 (weak last word) -- '{w['text']}' kept ({w['reason']})" for w in cap.get("weak_kept") or []]
    rows += [f"{float(x['time']):.2f}s  {x['kind']}: {x['detail']}" for x in cap.get("flags") or []]
    rc = cap.get("recheck") or {}
    if rc:
        from .captions import ms_tc
        from .report import heard
        rows += [f"{ms_tc(int(round(r['time'] * 1000)))}-{ms_tc(int(round(r['end'] * 1000)))}  "
                 f"'{r['text'] or '(nothing)'}': still unclear after the {rc.get('source', 'RAW')} recheck "
                 f"({r['why']}); heard: {heard(r)}" for r in rc.get("unclear") or []]
        out["caption_recheck"] = ([f"not done: {rc['error']}"] if rc.get("error") else
                                  [f"{rc.get('rechecked', 0)} word{'' if rc.get('rechecked') == 1 else 's'} "
                                   f"rechecked against the {rc.get('source', 'RAW')} ({rc.get('model')}), "
                                   f"{rc.get('changed', 0)} changed"])
    rows += [f"{tc(c)}  '{c['text']}': shorter than 2 frames -- left out" for c in cap.get("too_short_dropped") or []]
    if cap.get("doubtful") is not None:                # night 7: written anyway, listed for a look
        out["caption_doubtful"] = [f"{d['line']}: rule {d['rule']} ({d['name']})" for d in cap.get("doubtful") or []]
    if cap.get("error"):
        rows.append(f"{run_folders.CAPTIONS_SRT} was not written: {cap['error']}")
    out["captions"] = rows
    if cap.get("censored"):
        out["caption_censored"] = [f"{r['tc']}  '{r['was']}' -> '{r['now']}'" for r in cap["censored"]]
    if cap.get("stutters") is not None:
        out["caption_stutters"] = [f"{r['start_tc']}-{r['end_tc']}  '{r['was']}' -> '{r['now']}'"
                                   for r in cap.get("stutters") or []]
    if cap.get("timing_off") is not None:
        rows_t = cap["timing_off"]
        out["caption_timing"] = ([f"{r['start_tc']} '{r['text']}': starts {abs(r['off'])} frames "
                                  f"{'late' if r['off'] > 0 else 'early'} (spoken at {r['spoken_tc']})"
                                  for r in rows_t if r["off"] is not None] +
                                 [f"{r['start_tc']} '{r['text']}': its first word is not heard in my edit (the "
                                  "competitor's audio) -- timing left as copied" for r in rows_t if r["off"] is None])
        if not rows_t:
            out["caption_timing"] = [f"every caption starts within 2 frames of its first word "
                                     f"({cap.get('timed', 0)} moved to the speech)"]
        out["caption_timing"] += [f"{r['start_tc']}-{r['end_tc']} '{r['text']}': not heard in my edit (the "
                                  "competitor's audio there is not mine) -- left out"
                                  for r in cap.get("unheard_dropped") or []]
        out["caption_timing"] += [f"{r['start_tc']}-{r['end_tc']} '{r['text']}': speech of my edit with no "
                                  "competitor caption -- written from the transcript" for r in cap.get("filled") or []]
    if rules:
        from .caption_rules import summary_line
        out["caption_rules"] = [summary_line(rules)]
    out["speech"] = speech_lines(getattr(ctx, "silence", None) or {})
    out["silence"] = silence_lines(getattr(ctx, "silence", None) or {})
    out["repeats"] = repeat_lines(getattr(ctx, "silence", None) or {})
    return out


EXIT_PASS, EXIT_FAIL, EXIT_ERROR, EXIT_NOT_VERIFIED = 0, 1, 2, 3
OK_CRITERION_STATUSES = ("pass", "pass_with_exceptions")


def exit_code_for(criteria: dict, checks: dict | None = None) -> int:
    """DESIGN §7 D5: 0 = every criterion c1..c6 pass / pass_with_exceptions and no Stage 9 check (s9_7
    determinism, s9_8 deliverables, ...) failed; 1 = something failed (or a criterion is missing / has an
    unknown status); 3 = nothing failed but some criterion is not_available (e.g. criterion 6 without
    Node.js and After Effects). 2 (run error) is returned by the CLI when the run raises."""
    from .verify import CRITERIA
    if not criteria or any(c not in criteria for c in CRITERIA):
        return EXIT_FAIL
    st = [(criteria.get(c) or {}).get("status") for c in CRITERIA]
    if any((v or {}).get("status") == "fail" for v in criteria.values()):
        return EXIT_FAIL
    if any((v or {}).get("status") == "fail" for v in (checks or {}).values()):
        return EXIT_FAIL
    if any(s not in OK_CRITERION_STATUSES + ("not_available",) for s in st):
        return EXIT_FAIL
    if any(s == "not_available" for s in st) or not_verified(checks):
        return EXIT_NOT_VERIFIED
    return EXIT_PASS


UNCHECKED = "hard_checks_not_run"     # the checks entry listing the hard checks of 1_edit.xml that could not run


def not_verified(checks: dict | None) -> list[str]:
    """What a run could not check although it should have (the checks' ``not_verified`` lists: a hard check of
    1_edit.xml whose analysis failed) -- such a run is 'PASS (... not verified ...)', exit code 3, never a plain
    PASS."""
    return [str(r) for v in (checks or {}).values() for r in ((v or {}).get("not_verified") or [])]


def _criterion_number(key: str) -> str:
    m = re.match(r"c(\d+)", str(key))
    return m.group(1) if m else str(key)


def headline_for(criteria: dict, checks: dict | None = None, code: int | None = None) -> str:
    """The overall verdict line (DESIGN §7 D5): 'PASS', 'PASS (criterion 6 not verified: <reason>)' or
    'FAIL' ('ERROR' for exit code 2)."""
    code = exit_code_for(criteria, checks) if code is None else int(code)
    if code == EXIT_PASS:
        return "PASS"
    if code == EXIT_ERROR:
        return "ERROR"
    if code == EXIT_NOT_VERIFIED:
        from .verify import CRITERIA
        na = [(k, criteria.get(k) or {}) for k in CRITERIA if (criteria.get(k) or {}).get("status") == "not_available"]
        nums = ", ".join(_criterion_number(k) for k, _ in na)
        parts = ([f"{'criterion' if len(na) == 1 else 'criteria'} {nums} not verified: "
                  + "; ".join(str(c.get("summary") or "not available").strip()[:160] for _, c in na)] if na else [])
        nv = not_verified(checks)
        if nv:
            parts.append("not checked: " + "; ".join(r[:160] for r in nv))
        return f"PASS ({'; '.join(parts) or 'not verified'})"
    return "FAIL"


def resolve_gpu(cfg: Config) -> list[str]:
    """cfg.gpu becomes whether the GPU is really used (so the cache keys say what was computed); without one, the
    every-frame RAW index (it needs the exact GPU search) falls back to the sampled one. Returns notes for the
    summary."""
    from . import gpu
    notes = []
    why = gpu.available() if cfg.gpu else "turned off"
    if cfg.gpu and why:
        notes.append(f"no GPU for the cut matching ({why}): the RAW index is searched with FLANN on the CPU")
    cfg.gpu = bool(cfg.gpu and not why)
    if not cfg.gpu and cfg.raw_index_every_frame:
        cfg.raw_index_every_frame = False
        cfg.index_max_descriptors = min(int(cfg.index_max_descriptors), 2_000_000)
        if not cfg.fast:
            notes.append("the RAW index samples the RAW (every frame needs the GPU search)")
    return notes


def run(cfg: Config) -> dict:
    """Run S0..S10 (``run_once``). Day 14: a run that analysed only a piece of the movie (excerpt.py) and found too
    little of the competitor in it (NOT IN RAW / PICTURE NOT FOUND), or whose missing stretches' sound is in the movie
    outside the piece (excerpt.rest_check), is made again on the whole movie."""
    from . import excerpt
    try:
        res = run_once(cfg)
    except NotInRaw as e:
        if isinstance(e, WrongPair) or not getattr(cfg, "raw_movie", None):
            raise
        log.warning("piece of the movie: %s -- the run is made again on the whole movie", str(e).splitlines()[0][:300])
        excerpt.drop_piece(cfg)
        return run_once(cfg)
    ctx = res.get("context")
    if ctx is not None and getattr(ctx, "excerpt", None) is not None:
        rest = excerpt.rest_check(ctx)
        ctx.finish["excerpt_rest"] = rest
        if rest.get("looked"):
            log.info("piece of the movie: %d stretch(es) of the competitor the piece did not show looked for in the "
                     "whole movie by their sound: %s (%.1f s)", rest["looked"],
                     f"{len(rest['found'])} found outside the piece" if rest.get("found") else "not in the movie",
                     float(rest.get("seconds") or 0.0))
        if rest.get("found"):
            log.warning("piece of the movie: %d stretch(es) of the competitor it did not show are in the movie outside "
                        "it (%s) -- the run is made again on the whole movie", len(rest["found"]),
                        "; ".join(f"{f['comp'][0]:.1f}-{f['comp'][1]:.1f} s at {f['movie_at'][0]:.0f} s"
                                  for f in rest["found"][:3]))
            excerpt.drop_piece(cfg)
            return run_once(cfg)
    return res


def run_once(cfg: Config) -> dict:
    """Run S0..S10. Returns {criteria, checks, failures, warnings, paths, timings, exit_code, context}."""
    _guard_paths(cfg)
    _prepare_dirs(cfg)
    setup_logging(cfg.verbose, log_file=cfg.out / "match_cuts.log")       # this run's log, in its extras folder
    limit_native_threads()                 # before the first FFT (DESIGN D7 fork hygiene)
    prev_blas = set_blas_threads(1)        # small products only: faster and CPU-count independent (DESIGN D7)
    configure_pools(stall_s=cfg.pool_stall_timeout_s, progress_s=cfg.progress_log_s,
                    max_failures=cfg.pool_max_failures)
    log.info("match_cuts %s: competitor=%s raw=%s out=%s work=%s layout=%s comp_size=%s fps=%s", __version__,
             cfg.competitor, cfg.raw, cfg.out_dir, cfg.work_dir, cfg.layout_mode, cfg.comp_size, cfg.fps_mode)
    ctx = Context(cfg=cfg, dlog=DecisionLog(cfg.work / "decisions.jsonl", truncate=True), cache=Cache(cfg.work))
    for note in resolve_gpu(cfg):
        ctx.warn(note)
    ctx.frame = prepare_frame(ctx)
    prepare_watermark(ctx)
    if abs(float(getattr(cfg, "premiere_speed", 1.0) or 1.0) - 1.0) > 1e-9:
        log.info("--speed %g: the edit is made at 100 %%, then 1_edit.xml plays it at %g %%",
                 100.0 * cfg.premiere_speed, 100.0 * cfg.premiere_speed)
    stats = {p: _input_stat(p) for p in (cfg.competitor, cfg.raw)}
    ctx.input_stats = dict(stats)
    seed_everything(cfg.seed)
    from . import eta
    clock = eta.install(cfg, cfg.competitor, cfg.raw)     # "40 % -- about 6 min left; whole run: ..." (night 6)
    from . import stage_limits                            # 26 Nov: the stages' time limits grow with these lengths
    stage_limits.begin_run(cfg.out, getattr(clock, "comp_s", None), getattr(clock, "raw_s", None))
    t_all = time.perf_counter()
    try:
        with _stage(ctx, "S0 env"):
            stage_env(ctx)
        with _stage(ctx, "S1 pair check"):        # night 11: a competitor from another RAW stops here, in seconds
            from . import pair_check
            ctx.pair = pair_check.stop_if_wrong_pair(ctx)
            from . import stretch                 # night 15: a competitor that stretched the RAW sideways (4:3 -> 16:9)
            ctx.raw_stretch = stretch.check(ctx)
        if not getattr(cfg, "raw_movie", None) and ctx.raw_stretch is None:   # (stretched: V1 plays the whole copy)  # day 14: a long RAW whose sound was found -- only that piece of it
            from . import excerpt
            if not excerpt.applies(cfg, ctx.pair):
                with _stage(ctx, "S1.5 piece of the movie"):
                    excerpt.prepare(ctx, ctx.pair)
            else:
                log.info("piece of the movie: no (%s) -- the whole RAW is analysed", excerpt.applies(cfg, ctx.pair))
        with _stage(ctx, "S2 probe+conform"):
            stage_probe_conform(ctx)
        with _stage(ctx, "S3 audio"):
            stage_audio(ctx)
        with _stage(ctx, "S5.1 audio align"):
            stage_align(ctx)
        with _stage(ctx, "S3 proxies"):
            stage_proxies(ctx)
        with _stage(ctx, "S4 layout"):
            stage_layout(ctx)
        start = analysis_start(ctx)
        stage_visual_refine(ctx)
        stop_if_not_in_raw(ctx)         # night 6: almost nothing of the competitor in this RAW -- stop, say why
        stop_if_picture_not_found(ctx)  # night 8: its sound found, its picture not even after searching again
        layout_warnings(ctx)
        with _stage(ctx, "S5.5 full-res re-check"):
            stage_full_res(ctx)
        with _stage(ctx, "S5.4-S6 segments+cutlist"):
            stage_segments(ctx)
        if cfg.compare_fast and not cfg.fast:
            with _stage(ctx, "S6 --fast comparison"):
                stage_fast_compare(ctx, start)
        with _stage(ctx, "S6 no-broll"):
            stage_broll(ctx)
        with _stage(ctx, "S7 AE project"):
            stage_ae(ctx)
        with _stage(ctx, "S8 exports"):
            stage_exports(ctx)
        with _stage(ctx, "S8 captions"):
            stage_captions(ctx)
        if getattr(cfg, "premiere", False):
            with _stage(ctx, "S8 speed + frame"):
                stage_finish(ctx)
            write_pause_list(ctx)       # night 15: 3_pauses.txt -- the pauses inside clips you may take out
        with _stage(ctx, "S9 verify"):
            stage_verify(ctx)
        if getattr(cfg, "music_file", "") and getattr(cfg, "premiere", False):
            from . import music                    # night 15: the channel's song on A2, after the checks (SceneProof)
            ctx.finish["music"] = music.apply(ctx)
        ctx.timings["total"] = round(time.perf_counter() - t_all, 3)
        write_cutlist(ctx)             # final timings; everything else unchanged since S6
        _collect_paths(ctx)
        with _stage(ctx, "S10 report"):
            stage_report(ctx)
        if isinstance(ctx.exports, dict) and isinstance(ctx.exports.get("files"), dict):
            for key in ("report", "verify"):
                ctx.exports["files"][key] = ctx.paths.get(key)
        # 21 Dec: the steps after the report say their own names (the row said "Writing the report" for 20 min
        # while these ran) -- a stage line each, read by batch.latest_progress / stage_names
        log.info("== S11 tidying the RAW files")
        one_raw_file(ctx)              # day 12: a 5.1 RAW leaves one RAW file in the run folder (raw_stereo)
        drop_analysis_copy(ctx)        # day 13: 1_edit.xml plays the original RAW -- the converted copy goes
        if ctx.excerpt is not None:    # day 14: the edit moved onto the movie, the piece deleted
            log.info("== S11 putting the edit on the whole movie")
            from . import excerpt
            ctx.finish["excerpt"] = excerpt.finish(ctx)
        if getattr(cfg, "premiere", False):    # day 16: 1_edit.xml plays only the movie's piece (+- 10 min)
            log.info("== S11 keeping only the scene")
            from . import keep_piece
            ctx.finish["keep_piece"] = keep_piece.finish(ctx)
    finally:
        eta.uninstall(clock, ctx.timings if "total" in ctx.timings and not getattr(cfg, "quick_checks", False)
                      else None)              # a finished run's times: the history (not check-all's: its caches)
        for p, st in stats.items():
            if Path(p).exists() and _input_stat(p) != st:
                log.error("INPUT FILE CHANGED DURING THE RUN: %s", p)
        ctx.dlog.close()
        copy_decision_log(cfg)
        if prev_blas is not None:
            set_blas_threads(prev_blas)
    criteria = ctx.verify.get("criteria", {})
    checks = ctx.verify.get("checks", {})
    code = exit_code_for(criteria, checks)
    try:
        checklist = hand_checks(ctx)
    except Exception as e:  # noqa: BLE001 - the summary must not fail the run
        checklist = {"broll": [], "spots": [], "captions": [f"(could not list: {type(e).__name__}: {e})"]}
    return {"criteria": criteria, "checks": checks, "failures": ctx.verify.get("failures", []),
            "warnings": list(ctx.warnings), "paths": dict(ctx.paths), "timings": dict(ctx.timings),
            "exit_code": code, "headline": headline_for(criteria, checks, code), "context": ctx,
            "run_dir": str(cfg.deliver), "checklist": checklist}


def copy_decision_log(cfg: Config) -> Path | None:
    """<out>/debug/decisions.jsonl = this run's complete decision log (REQ-5)."""
    src, dst = cfg.work / "decisions.jsonl", cfg.debug_dir / "decisions.jsonl"
    try:
        if src.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".tmp")
            shutil.copyfile(src, tmp)
            replace_file(tmp, dst)
            return dst
    except OSError as e:
        log.warning("could not copy the decision log to %s: %s", dst, e)
    return None


# ---------------------------------------------------------------------------------------------
# Fresh-context re-run for determinism (verify s9_7)
# ---------------------------------------------------------------------------------------------

def _readonly(a: np.ndarray | None) -> np.ndarray | None:
    if a is None:
        return None
    v = a.view()
    v.flags.writeable = False
    return v


def fresh_context_from_cache(ctx: Context, rerun_dir: Path | None = None) -> Context:
    """A new Context holding only cached analysis inputs of S5.4: probe results (deep copies), the
    read-only proxies/audio, layout from <work>/layout.json, overlays + FrameMap + AudioHints re-read
    from their cache files. No in-memory state of the first assembly is shared."""
    cfg = copy.deepcopy(ctx.cfg)
    rerun_dir = Path(rerun_dir or (cfg.work / "verify_rerun"))
    rerun_dir.mkdir(parents=True, exist_ok=True)
    new = Context(cfg=cfg, env=copy.deepcopy(ctx.env), dlog=DecisionLog(rerun_dir / "decisions.jsonl", truncate=True),
                  cache=Cache(cfg.work))
    for name in ("comp_input", "raw_input", "comp_info", "raw_info"):
        info = getattr(ctx, name)
        setattr(new, name, StreamInfo.from_dict(info.to_dict()) if info is not None else None)
    new.comp_conform = copy.deepcopy(ctx.comp_conform)
    new.raw_conform = copy.deepcopy(ctx.raw_conform)
    new.comp_proxy, new.raw_proxy = ctx.comp_proxy, ctx.raw_proxy       # read-only memmaps (cache files)
    new.comp_audio, new.raw_audio = _readonly(ctx.comp_audio), _readonly(ctx.raw_audio)
    new.audio_sr = ctx.audio_sr
    lay_path = cfg.work / "layout.json"
    new.layout = (Layout.from_dict(json.loads(lay_path.read_text(encoding="utf-8"))) if lay_path.exists()
                  else copy.deepcopy(ctx.layout))
    new.main_fps, new.main_size = ctx.main_fps, ctx.main_size
    new.analysis_warnings = list(ctx.analysis_warnings)
    new.keys = dict(ctx.keys)
    hk = ctx.keys.get("audio_align")
    hp = new.cache.path("audio_align", hk, ".npz") if hk else None
    new.hints = AudioHints.load(hp) if hp is not None and hp.exists() else copy.deepcopy(ctx.hints)
    fk = ctx.keys.get("frame_map")
    fm_path = new.cache.path("frame_map", fk, ".npz") if fk else None
    ov_path = new.cache.path("frame_map", fk, ".overlays.npz") if fk else None
    if fm_path is not None and fm_path.exists():
        new.fm_pre = FrameMap.load(fm_path)
        new.overlays = load_overlays(ov_path)
    else:
        new.fm_pre = ctx.fm_pre.copy()
        new.overlays = copy.deepcopy(ctx.overlays)
    return new


def rerun_assembly(ctx: Context, rerun_dir: Path | None = None) -> Cutlist:
    """Re-run S5.4 -> S6 from the caches in a fresh context; returns the new Cutlist."""
    new = fresh_context_from_cache(ctx, rerun_dir)
    try:
        _, _, _, cutlist = segment_and_assemble(new, new.fm_pre, new.dlog, Path(rerun_dir or (ctx.cfg.work / "verify_rerun")) / "debug")
    finally:
        new.dlog.close()
    return cutlist
