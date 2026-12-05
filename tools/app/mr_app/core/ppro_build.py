"""Build a video's Premiere project inside Premiere itself (4 Dec 2026, "build the Premiere project directly").

The owner: "a ready .prproj my friend can open with a double-click: all media inside the project folder with
relative paths, the 60 fps sequence built, every clip playing the Topaz-enhanced picture, captions ... titles and
music on their tracks. No After Effects anywhere. 1_edit.xml stays only as a backup."

How (the way of his commentary setup, D:\\_video_creation): Premiere runs our scripts through the MovieRecaps bridge
(ppro_bridge.py). The edit is read from the run's own 1_edit.xml (what every flow writes -- the normal single-RAW
flow and a Compilation alike -- after the Topaz swap it plays the enhanced picture), never imported as XML:

1. ``plan(xml)``: every clip of every track (frames at the sequence's rate), its framing (FCP7 "center" is a
   fraction of the SOURCE picture: Premiere's Position px = sequence centre + horiz * source width ...), opacity,
   blend (texturize = Overlay = 15), audio level; the media mapped to files inside the run folder
   (extras\\media\\<name>, the enhanced picture) so the project only points inside the project folder;
2. a copy of the empty Premiere 2024 project (assets\\premiere\\empty_project.prproj) as ``<title>.prproj`` in the
   run folder; Premiere opens it, ``build_edit.jsx`` imports the media, makes the sequence (size, 60 fps), places
   every clip on its exact tick, sets framing / blend / levels, saves;
3. the captions (2_captions.srt) as styled text graphics: ``ppro_captions.add`` writes them into the saved project
   (the commentary setup's prproj_caps_build way, the POPW style donor), then Premiere opens it again and reads
   every clip back (``check``): the saved project must open without a message and hold what the plan says.
"""
from __future__ import annotations

import json
import shutil
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from . import paths

OVERLAY = 15                   # Premiere's Opacity > Blend Mode value for Overlay (night 10: 19 / 15 in a saved project)
BIN = "MovieRecaps media"


class BuildError(RuntimeError):
    pass


def jsx_dir() -> Path:
    return paths.assets_dir() / "premiere" / "jsx"


def _url_to_path(url: str) -> Path:
    u = urllib.parse.unquote(url)
    for pre in ("file://localhost/", "file:///", "file://"):
        if u.startswith(pre):
            u = u[len(pre):]
            break
    return Path(u)


def _rate(el) -> float:
    tb = float(el.findtext("rate/timebase") or 0)
    return tb * 1000 / 1001 if (el.findtext("rate/ntsc") or "").upper() == "TRUE" else tb


def _local(src: Path, xml_dir: Path) -> Path:
    """The media file inside the run folder: the XML's own path when it is inside, else the same name under
    extras\\media (a run folder moved or unzipped elsewhere), else the XML's path (outside: reported)."""
    try:
        src.resolve().relative_to(xml_dir.parent.resolve())
        if src.is_file():
            return src
    except (ValueError, OSError):
        pass
    for cand in (xml_dir / "extras" / "media" / src.name, xml_dir / src.name, xml_dir.parent / src.name):
        if cand.is_file():
            return cand
    return src


@dataclass
class Plan:
    project: str = ""
    sequence: str = ""
    width: int = 1080
    height: int = 1920
    fps: float = 60.0
    duration: int = 0
    sample_rate: int = 48000
    media: list = field(default_factory=list)
    video: list = field(default_factory=list)
    audio: list = field(default_factory=list)
    first_video: str = ""
    extra_video: int = 2                              # empty video tracks on top: captions, then titles
    outside: list = field(default_factory=list)       # media the XML points to outside the run folder

    def js(self) -> dict:
        d = dict(self.__dict__)
        d["bin"] = BIN
        d.pop("outside", None)
        return d


def plan(xml: Path) -> Plan:
    xml = Path(xml).resolve()            # Premiere is handed absolute paths only (a relative one: "File Import Failure")
    root = ET.parse(xml).getroot()
    seq = root.find(".//sequence")
    if seq is None:
        raise BuildError(f"{xml.name} has no sequence")
    p = Plan(sequence=seq.findtext("name") or xml.stem, fps=_rate(seq) or 60.0,
             duration=int(float(seq.findtext("duration") or 0)))
    sc = seq.find("media/video/format/samplecharacteristics")
    if sc is not None:
        p.width = int(sc.findtext("width") or 1080)
        p.height = int(sc.findtext("height") or 1920)
    files: dict[str, dict] = {}                 # file id -> {id, path, w, h}
    for f in root.iter("file"):
        fid = f.get("id")
        if fid and f.findtext("pathurl"):
            src = _url_to_path(f.findtext("pathurl"))
            loc = _local(src, xml.parent)
            w = f.findtext("media/video/samplecharacteristics/width")
            h = f.findtext("media/video/samplecharacteristics/height")
            files[fid] = {"id": fid, "path": str(loc).replace("\\", "/"), "w": float(w) if w else None,
                          "h": float(h) if h else None, "name": f.findtext("name") or loc.name}
            if not loc.is_file():
                p.outside.append(str(src))
    used: dict[str, dict] = {}
    for kind, out in (("video", p.video), ("audio", p.audio)):
        for t in seq.findall(f"media/{kind}/track"):
            clips = []
            for c in t.findall("clipitem"):
                f = c.find("file")
                fid = f.get("id") if f is not None else None
                if fid not in files:
                    continue
                used[fid] = files[fid]
                d = {"media": fid, "start": int(float(c.findtext("start"))), "end": int(float(c.findtext("end"))),
                     "in": int(float(c.findtext("in") or 0)), "enabled": (c.findtext("enabled") or "TRUE") != "FALSE"}
                name = files[fid]["name"].lower()
                d["still"] = name.endswith((".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".psd"))
                if kind == "video":
                    _motion(c, d, files[fid], p)
                    if (c.findtext("compositemode") or "").strip() == "texturize":
                        d["blend"] = OVERLAY
                else:
                    for eff in c.iter("effect"):
                        if eff.findtext("effectid") == "audiolevels":
                            for par in eff.findall("parameter"):
                                if par.findtext("parameterid") == "level" and par.findtext("value"):
                                    d["level"] = float(par.findtext("value"))
                clips.append(d)
            out.append(clips)
    while p.video and not p.video[-1]:
        p.video.pop()
    while p.audio and not p.audio[-1]:
        p.audio.pop()
    p.media = [{"id": k, "path": v["path"]} for k, v in used.items()]
    first = next((c for tr in p.video for c in tr if not c["still"]), None) or next((c for tr in p.video for c in tr), None)
    if first is None:
        raise BuildError(f"{xml.name} has no picture")
    p.first_video = first["media"]
    if not p.duration:
        p.duration = max(c["end"] for tr in p.video + p.audio for c in tr)
    return p


def _motion(c, d: dict, f: dict, p: Plan) -> None:
    for eff in c.iter("effect"):
        eid = eff.findtext("effectid")
        for par in eff.findall("parameter"):
            pid = par.findtext("parameterid")
            if eid == "basic" and pid == "scale" and par.findtext("value"):
                d["scale"] = float(par.findtext("value"))
            elif eid == "basic" and pid == "rotation" and par.findtext("value"):
                r = float(par.findtext("value"))
                if r:
                    d["rotation"] = r
            elif eid == "basic" and pid == "center":
                hz = float(par.findtext("value/horiz") or 0)
                vt = float(par.findtext("value/vert") or 0)
                sw, sh = f.get("w") or p.width, f.get("h") or p.height
                d["pos"] = [p.width / 2 + hz * sw, p.height / 2 + vt * sh]
            elif eid == "opacity" and pid == "opacity" and par.findtext("value"):
                d["opacity"] = float(par.findtext("value"))


def new_project(prproj: Path) -> Path:
    """A fresh project file (a byte copy of Premiere 2024's own empty project), never over an existing one."""
    from . import premiere
    prproj = Path(prproj)
    if prproj.exists():
        raise BuildError(f"{prproj.name} exists already")
    prproj.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(premiere.template(), prproj)
    return prproj


def build(xml: Path, prproj: Path, save: bool = True, timeout: float = 900.0) -> dict:
    """Premiere builds the edit of ``xml`` into ``prproj`` (made fresh when missing). Returns the read-back."""
    from . import ppro_bridge
    p = plan(xml)
    if p.outside:
        raise BuildError("these files are not in the run folder: " + "; ".join(p.outside))
    prproj = Path(prproj)
    fresh = not prproj.exists()
    if fresh:
        new_project(prproj)
    p.project = str(prproj.resolve()).replace("\\", "/")
    ppro_bridge.ensure_running(prproj)
    if fresh:          # an older project of that name may still be open in Premiere (its file gone): not that one
        project_op("close", prproj)
    code = ("var PLAN = " + json.dumps(p.js()) + ";\nPLAN.save = " + ("true" if save else "false") + ";\n"
            "$.evalFile(new File(" + json.dumps(str(jsx_dir() / "build_edit.jsx").replace("\\", "/")) + "));")
    res = ppro_bridge.run_json(code, timeout, "build")
    res["plan"] = {"video": [len(t) for t in p.video], "audio": [len(t) for t in p.audio]}
    res["mismatch"] = compare(p, res)
    return res


def compare(p: Plan, res: dict) -> list[str]:
    """Every planned clip read back from Premiere on the same frames (start, end, source in)."""
    out = []
    for kind, tracks in (("V", p.video), ("A", p.audio)):
        for i, clips in enumerate(tracks):
            got = res.get("tracks", {}).get(f"{kind}{i + 1}", [])
            if len(got) != len(clips):
                out.append(f"{kind}{i + 1}: {len(got)} clips in Premiere, {len(clips)} planned")
            for c, g in zip(sorted(clips, key=lambda c: c["start"]), got):
                if abs(g[0] - c["start"]) > 0.01 or abs(g[1] - c["end"]) > 0.01 or (
                        not c["still"] and abs(g[2] - c["in"]) > 0.01):
                    out.append(f"{kind}{i + 1} {c['start']}-{c['end']} in {c['in']}: Premiere has "
                               f"{g[0]}-{g[1]} in {g[2]}")
    return out


def project_op(op: str, prproj: Path, save: bool = False, timeout: float = 600.0) -> dict:
    """open / close / read a project through the bridge (project_ops.jsx)."""
    from . import ppro_bridge
    ops = {"op": op, "project": str(Path(prproj).resolve()).replace("\\", "/"), "save": save}
    code = ("var OPS = " + json.dumps(ops) + ";\n$.evalFile(new File("
            + json.dumps(str(jsx_dir() / "project_ops.jsx").replace("\\", "/")) + "));")
    if op != "close":
        ppro_bridge.ensure_running(Path(prproj))
    elif not ppro_bridge.alive():
        return {"ok": True, "errors": [], "open_projects": 0}       # (Premiere closed: nothing is open)
    return ppro_bridge.run_json(code, timeout, op)


def h264_preset() -> Path | None:
    """Premiere's own "Match Source - High bitrate" H.264 preset (its install folder; the laptop's may differ)."""
    from . import premiere
    exe = premiere.find()
    if exe is None:
        return None
    d = exe.parent / "MediaIO" / "systempresets" / "4E49434B_48323634"
    for name in ("01 - Match Source - High bitrate.epr", "00 - Match Source - High bitrate.epr"):
        if (d / name).is_file():
            return d / name
    found = sorted(d.glob("*High bitrate.epr")) if d.is_dir() else []
    return found[0] if found else None


def render(prproj: Path, out: Path, first: int = -1, last: int = -1, sequence: str = "",
           timeout: float = 3600.0) -> dict:
    """Premiere renders the project's sequence (frames ``first``..``last``, or all) to ``out`` (H.264)."""
    from . import ppro_bridge
    preset = h264_preset()
    if preset is None:
        raise BuildError("Premiere's H.264 preset was not found")
    rs = {"project": str(Path(prproj).resolve()).replace("\\", "/"), "sequence": sequence,
          "preset": str(preset), "out": str(Path(out).resolve()),     # Windows paths: with "/" Premiere says "Unknown Error"
          "from": first, "to": last}
    code = ("var RS = " + json.dumps(rs) + ";\n$.evalFile(new File("
            + json.dumps(str(jsx_dir() / "render_sequence.jsx").replace("\\", "/")) + "));")
    ppro_bridge.ensure_running(Path(prproj))
    return ppro_bridge.run_json(code, timeout, "render", close_messages=False)


# ---------------------------------------------------------------------------------------------------------------------
# the step of the queue: a ready project in every finished video (share_zip.make calls it before the zip)
# ---------------------------------------------------------------------------------------------------------------------

_LOCK = threading.Lock()          # one build at a time (two zips in two threads: the second waits)
CAPTIONS = "2_captions.srt"


def wanted() -> bool:
    import os
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("MOVIERECAPS_PREMIERE_TESTS"):
        return False                       # the tests never start the real Premiere (unless one asks for it)
    try:
        from . import settings
        return bool(getattr(settings.load(), "premiere_direct", True))
    except Exception:  # noqa: BLE001
        return True


def _sha(p: Path) -> str:
    import hashlib
    h = hashlib.sha1()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _record(project: Path) -> dict:
    try:
        from . import projects as P
        r = P.load(project).data.get("premiere")
        return r if isinstance(r, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_record(project: Path, rec: dict) -> None:
    try:
        from . import projects as P
        P.load(project).update(premiere=rec)
    except Exception:  # noqa: BLE001
        pass


def target_for(run_dir: Path) -> Path:
    from . import premiere
    return premiere.project_for(Path(run_dir) / "1_edit.xml")


def ensure_project(project: Path, run_dir: Path | None = None, force: bool = False) -> dict:
    """The finished video's Premiere project ``<title>.prproj`` in its run folder, built by Premiere itself (when the
    setting is on and Premiere is installed) and checked by opening it again. Kept as it is when it was built from
    this very 1_edit.xml and nobody changed it since; a project there that the app did not build (yours) is never
    touched. The outcome goes into project.json ("premiere"). Never raises."""
    project = Path(project)
    run_dir = Path(run_dir) if run_dir else project / "edit"
    xml = run_dir / "1_edit.xml"
    t0 = time.time()
    try:
        if not wanted():
            return {"ok": False, "why": "off in Settings"}
        if not xml.is_file():
            return {"ok": False, "why": "no 1_edit.xml"}
        from . import premiere
        if premiere.find() is None:
            rec = {"ok": False, "why": "Premiere Pro is not installed on this computer"}
            _save_record(project, rec)
            return rec
        target = target_for(run_dir)
        old = _record(project)
        xml_m = round(xml.stat().st_mtime, 3)
        if target.exists():
            mine = old.get("file") == target.name and old.get("sha") == _sha(target)
            if not mine:
                return {"ok": False, "why": f"{target.name} is there already and was not built by the app: not "
                                            f"touched", "file": target.name}
            if old.get("ok") and old.get("xml_mtime") == xml_m and not force:
                return dict(old, already=True)
        with _LOCK:
            was_running = premiere.state().running
            try:
                rec = _build_checked(project, run_dir, xml, target)
            finally:
                if not was_running:        # 4 Dec: Premiere keeps the media open after a project closes: the
                    quit_premiere()        #   clean-up round could not make the folder its zip ("in use")
        rec.update(seconds=round(time.time() - t0, 1), xml_mtime=xml_m,
                   built=time.strftime("%Y-%m-%dT%H:%M:%S"))
        if rec.get("ok"):
            rec["sha"] = _sha(target)
        else:
            try:                           # 5 Dec: a build that failed half way left ITS file: still the app's own
                if target.exists() and target.stat().st_mtime >= t0 - 1:      # (else every next build refused it:
                    rec["sha"], rec["file"] = _sha(target), target.name       #  "was not built by the app")
            except OSError:
                pass
        _save_record(project, rec)
        return rec
    except Exception as e:  # noqa: BLE001 - the zip and the queue go on without it
        rec = {"ok": False, "why": f"{type(e).__name__}: {e}"[:500], "seconds": round(time.time() - t0, 1)}
        try:                               # 5 Dec: the file this very build wrote stays the app's own (see above)
            tg = target_for(Path(run_dir) if run_dir else Path(project) / "edit")
            if tg.exists() and tg.stat().st_mtime >= t0 - 1:
                rec["sha"], rec["file"] = _sha(tg), tg.name
        except Exception:  # noqa: BLE001
            pass
        _save_record(project, rec)
        return rec


CLOSE_WAIT_S = 90.0


def _close_or_end(target: Path) -> None:
    """Close the app's own project in Premiere. 5 Dec: Premiere 24.0's closeDocument never came back for a
    compilation's project (saved already: the build saves before it closes) and every later job waited -- when the
    close does not answer in CLOSE_WAIT_S and the project in Premiere's title is this very file, Premiere is ended."""
    import subprocess
    from . import ppro_bridge, premiere
    try:
        project_op("close", target, timeout=CLOSE_WAIT_S)
        return
    except ppro_bridge.BridgeError:
        pass
    st = premiere.state()
    own = st.project is not None and Path(st.project).resolve() == Path(target).resolve()
    if st.running and st.pid and own:
        subprocess.run(["taskkill", "/PID", str(st.pid), "/T", "/F"], capture_output=True, timeout=60)
        time.sleep(5)
        return
    raise ppro_bridge.BridgeError(f"Premiere did not close {Path(target).name} (and has another project open)")


def _build_checked(project: Path, run_dir: Path, xml: Path, target: Path) -> dict:
    from . import ppro_bridge, ppro_captions
    p = plan(xml)
    if p.outside:
        return {"ok": False, "why": "files not in the project folder: " + "; ".join(p.outside)}
    if target.exists():                        # the app's own, from an older 1_edit.xml (checked by the caller)
        target.unlink()
    n_msgs = len(ppro_bridge.MESSAGES)
    res = build(xml, target)
    rec = {"file": target.name, "sequence": p.sequence, "clips": sum(len(t) for t in p.video + p.audio),
           "premiere": (ppro_bridge.alive() or {}).get("host", "")}
    if not res.get("ok") or res.get("mismatch"):
        _close_or_end(target)
        rec.update(ok=False, why="; ".join((res.get("errors") or []) + (res.get("mismatch") or []))[:500])
        return rec
    _close_or_end(target)
    caps = ppro_captions.read_srt(run_dir / CAPTIONS) if (run_dir / CAPTIONS).is_file() else []
    cap_track = len(p.video) + 1
    if caps:
        tmp = target.with_name(target.stem + ".captions.tmp")
        r = ppro_captions.add(target, tmp, caps, track=cap_track, sequence=p.sequence, fps=p.fps)
        tmp.replace(target)
        rec["captions"] = r["captions"]
    back = project_op("read", target)
    _close_or_end(target)
    rec["messages"] = ppro_bridge.MESSAGES[n_msgs:]
    why = check(p, back, rec.get("captions", 0), cap_track)
    rec.update(ok=not why, why="; ".join(why)[:500])
    return rec


def check(p: Plan, back: dict, captions: int, cap_track: int) -> list[str]:
    """The project as Premiere opens it again: no error, no offline media, one sequence of the plan's size, every
    clip on its frames, every caption there."""
    why = list(back.get("errors") or [])
    if back.get("offline"):
        why.append("media offline in Premiere: " + ", ".join(back["offline"]))
    seqs = back.get("sequences") or []
    if len(seqs) != 1:
        return why + [f"{len(seqs)} sequences in the project"]
    s = seqs[0]
    if (s.get("width"), s.get("height")) != (p.width, p.height):
        why.append(f"sequence {s.get('width')}x{s.get('height')}")
    if abs(TPS_FRAME(p.fps) - float(s.get("frame_ticks") or 0)) > 1:
        why.append("sequence frame rate is not the plan's")
    why += compare(p, {"tracks": s.get("tracks") or {}})
    got = len((s.get("tracks") or {}).get(f"V{cap_track}", []))
    if got != captions:
        why.append(f"{got} captions in Premiere, {captions} written")
    return why


def TPS_FRAME(fps: float) -> float:
    return 254016000000 / fps


def quit_premiere(wait_s: float = 60.0) -> bool:
    """Close Premiere the app started for a build -- only when no project is open in it (nothing of yours)."""
    import subprocess
    from . import premiere, ppro_bridge
    st = premiere.state()
    if not st.running:
        return True
    try:
        n = int(ppro_bridge.run("app.projects.numProjects", 30, "count").strip() or "1")
    except Exception:  # noqa: BLE001
        return False
    if n:
        return False
    subprocess.run(["taskkill", "/PID", str(st.pid)], capture_output=True)
    t0 = time.time()
    while time.time() - t0 < wait_s:
        if not premiere.state().running:
            return True
        time.sleep(1)
    return False
