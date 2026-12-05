"""A ZIP OF EVERY FINISHED PROJECT, to send to your friend (night 15, task 7; day 16, task 2: the WHOLE folder).

When a project's edit is done (flow.record_edit, in the background) it gets ``<project folder name>.zip`` (without
emoji) -- 7 Nov: NEXT TO its folder (D:\\Shared\\Projects\\<name>.zip: the one file that stays when the folder goes,
core.archive) -- made again when its files change later (Open in Premiere saved its .prproj); the PC's round at the
app's start (and every 10 minutes, core.archive.tidy) does the projects made before, and remakes a zip of the older
kind (night 15's had only the edit files; one inside the folder goes once the new one is made).

In it, under one folder named after the project (without emoji), **everything in the project folder with the same
folders inside**: ``edit\\`` (1_edit.xml, the captions, extras\\media -- the RAW or its piece, the WAV, the frame ...),
``logs\\``, the competitor clip, project.json, template.png, title.txt, titles_found.txt ... and ``HOW TO OPEN.txt``.

* Videos, sounds and pictures are STORED (not compressed again: fast and lossless); text is compressed.
* Never in it: a zip (itself, an older one, any .zip / .7z / .rar), a half-written file (.tmp / .part / .aria2), the
  work locks. One file that is the same file twice (a hard link: the RAW and edit\\extras\\media\\raw.mp4) goes in
  once -- the copy the edit plays -- and HOW TO OPEN says where the other one was.
* A file the XML plays from OUTSIDE the project folder: put in ``outside\\`` when it is small (under BIG_BYTES), else
  left out and said (on the shared drive the edit finds it there; elsewhere: send it yourself).
* The zip is not made when it would leave its drive under MIN_FREE free (the zip is about as big as the folder).
* Day 17: the zip is made only for a project on ANOTHER drive than Windows' own (D:\\Shared\\Projects, a network
  folder), never in input\\downloads on C: (5 automatic zips there filled 15.7 GB of C: in 1.5 hours).

Nothing is ever deleted or moved: the zip is written next to them (a temporary file renamed into place).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import shutil
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

BIG_BYTES = 200 * 1024 ** 2          # a file from OUTSIDE the project this big is not put in (the movie, its WAV)
MIN_FREE = 40 * 1024 ** 3            # the drive keeps at least this much free after the zip
FIT_BYTES = 950 * 1000 ** 2          # 7 Nov (your call: one zip you drop into Discord, Nitro: 1 GB): every zip stays
                                     #   under this -- the biggest video in it (the Topaz picture) goes in as a
                                     #   lighter copy when the whole would be more; the project keeps the full one
FIT_MARGIN = 8 * 1000 ** 2          # room kept for the zip's own headers and the small files' growth
FIT_ENV = "MOVIERECAPS_ZIP_FULL"     # "1": no lighter copy (the zip as big as the folder)
FIT_VERSION = 2                      # a zip over the limit made by an older try is made again once
INFO = ".zipinfo.json"               # in the zip: which file is a lighter copy (and of how many bytes)
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
HOW_TO = "HOW TO OPEN.txt"
MARK = b"MovieRecaps project zip v2 (day 16): the whole project folder"
STORE = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".mts", ".m2ts", ".ts", ".flv", ".wmv", ".mxf",
         ".wav", ".m4a", ".aac", ".mp3", ".flac", ".ogg", ".opus", ".png", ".jpg", ".jpeg", ".webp", ".gif",
         ".psd", ".zip", ".7z", ".gz", ".prproj"}       # (.prproj is gzip inside)
NEVER = {".zip", ".7z", ".rar", ".tmp", ".part", ".aria2", ".crdownload"}
NEVER_NAMES = {".movierecaps.lock", "project.json.lock", "thumbs.db", "desktop.ini"}
NO_TRIGGER = {"project.json"}        # changes often (the board's moves): no reason alone to make the zip again
STALE_TMP_S = 3600


def _path_of_url(u: str) -> Path | None:
    """file://host/Share/a%20b.mp4 -> \\\\host\\Share\\a b.mp4; file:///D:/x.mp4 -> D:\\x.mp4."""
    if not u:
        return None
    p = urllib.parse.urlparse(u)
    path = urllib.parse.unquote(p.path)
    if p.netloc and p.netloc.lower() != "localhost":
        return Path("//" + p.netloc + path)
    if re.match(r"^/[A-Za-z]:", path):
        path = path[1:]
    return Path(path) if path else None


def xml_media(xml: Path) -> list[Path]:
    """Every file the XML plays (its pathurls), once each, in order."""
    out: list[Path] = []
    try:
        root = ET.parse(xml).getroot()
    except (OSError, ET.ParseError):
        return out
    for el in root.iter("pathurl"):
        p = _path_of_url((el.text or "").strip())
        if p is not None and p not in out:
            out.append(p)
    return out


def reach(p: Path) -> Path:
    """The file as this computer reaches it: the PC's own \\\\192.168.101.11\\Shared\\... is its D:\\Shared\\...
    (learn_hub.for_pc) when the network path itself can not be read here."""
    try:
        if p.exists():
            return p
        from .learn_hub import for_pc
        q = Path(for_pc(p))
        return q if q.exists() else p
    except Exception:  # noqa: BLE001
        return p


def on_share(p: Path) -> bool:
    """A file your friend reaches over the network: a \\\\server\\share path, or the shared folder D:\\Shared."""
    s = str(p).replace("/", "\\").lower()
    return s.startswith("\\\\") or s.startswith("d:\\shared\\")


def plain_name(project: Path) -> str:
    """The zip's name and its folder's: the project's without emoji (Premiere's XML import fails in a folder named
    with emoji: names.plain)."""
    try:
        from .names import plain
        return plain(project.name) or "project"
    except Exception:  # noqa: BLE001
        return project.name


def zip_path(project: Path) -> Path:
    """7 Nov: the zip sits NEXT TO the project folder -- D:\\Shared\\Projects\\<name>.zip -- the one file that stays when
    the folder goes (core.archive). project.json's "zip" names it when the plain name was taken by another project."""
    project = Path(project)
    try:
        name = ((_project_data(project).get("zip") or {}).get("file") or "").strip()
    except Exception:  # noqa: BLE001
        name = ""
    return project.parent / (name or f"{plain_name(project)}.zip")


def old_zip_path(project: Path) -> Path:
    """Where the zip was before 7 Nov: inside the project folder."""
    return Path(project) / f"{plain_name(Path(project))}.zip"


def _project_data(project: Path) -> dict:
    from . import projects as P
    d = P.read_json(Path(project) / P.FILE, tries=2)
    return d if isinstance(d, dict) else {}


def _owner(z: Path) -> str:
    """The project folder a zip was made from (the first line of its HOW TO OPEN), '' when it cannot be read."""
    try:
        with zipfile.ZipFile(z) as zf:
            how = next((n for n in zf.namelist() if n.endswith("/" + HOW_TO)), None)
            return zf.read(how).decode("utf-8", "replace").splitlines()[0].strip() if how else ""
    except (OSError, zipfile.BadZipFile, IndexError, KeyError):
        return ""


def _free_name(project: Path) -> Path:
    """The zip's place next to the folder: <plain name>.zip, or (2), (3) ... when another project's zip has it."""
    base = plain_name(project)
    for k in range(1, 50):
        z = project.parent / (f"{base}.zip" if k == 1 else f"{base} ({k}).zip")
        if not z.exists() or _owner(z) in ("", project.name):
            return z
    return project.parent / f"{base} ({int(time.time())}).zip"


def _skipped(f: Path) -> bool:
    n = f.name.lower()
    return n in NEVER_NAMES or f.suffix.lower() in NEVER or n.endswith(".zip.tmp") or ".part" in f.suffixes or (
        # 4 Dec: Premiere's own auto-saves of a project that stayed open, and a build's half-written captions file
        f.parent.name.lower() == "adobe premiere pro auto-save" or n.endswith(".captions.tmp"))


def _inside(p: Path, folder: Path) -> Path | None:
    """``p``'s path inside ``folder`` (None when it is not in it), compared as this computer reaches both."""
    for a in (p, reach(p)):
        try:
            return Path(os.path.abspath(a)).relative_to(Path(os.path.abspath(folder)))
        except ValueError:
            continue
    return None


def _key(f: Path):
    try:
        st = f.stat()
    except OSError:
        return None
    return (st.st_dev, st.st_ino) if st.st_ino else None


VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".mts", ".m2ts", ".ts", ".flv", ".wmv", ".mxf"}


def _unplayed_video(f: Path, rel: str, played_names: set, runs: set) -> bool:
    """7 Nov: a big video OUTSIDE the edit folders that no edit plays -- the downloaded RAW, its conversion, an older
    piece -- stays out of the zip (the PC now makes its projects right in D:\\Shared\\Projects: the RAW is in the folder
    too). Never a file of an edit folder (edit, edit-2, cuts ...: everything there goes in, as before), never a file
    whose name the edit plays, never when no edit could be read (nothing to compare with)."""
    if not played_names or f.suffix.lower() not in VIDEO_EXT:
        return False
    first = rel.split("/", 1)[0].lower()
    if "/" in rel and (first in runs or first.startswith(("edit", "cuts"))):
        return False
    if f.name.lower() in played_names:
        return False
    try:
        return f.stat().st_size > BIG_BYTES
    except OSError:
        return False


def _normal_picture(f: Path, played_names: set) -> bool:
    """7 Nov (your call: only the enhanced picture stays): in a project whose edit plays the Topaz picture, a big video
    the edit does not play -- edit\\extras\\media\\raw.mp4, the normal RAW's piece -- stays out of the zip, in the edit
    folders too."""
    if f.suffix.lower() not in VIDEO_EXT or f.name.lower() in played_names:
        return False
    try:
        if f.stat().st_size > BIG_BYTES:
            return True
        # 18 Nov (The Best Business Idea (2), made again as a test: its 199 MB raw.mov was 1 MB under the limit, went
        # into the zip, and the enhanced picture was squeezed to 7 Mb/s to make room): the RAW's own piece in an
        # edit's media folder (raw.mov / raw.mp4 / raw_ae.mp4), whatever its size -- no clip plays it any more
        return f.parent.name.lower() == "media" and f.stem.lower() in ("raw", "raw_ae") and f.stat().st_size > 0
    except OSError:
        return False


CHECK_PICTURES = ("verify_failures", "cuts", "low_confidence")   # folders of edit*\extras\debug: pictures of the checks
CHECK_WHY = "a check picture (not needed to open the edit): left out so the videos keep their quality"


def _check_picture(arc: str) -> bool:
    """18 Nov: a picture the tool's checks wrote (edit*/extras/debug/verify_failures, cuts, low_confidence) -- up to
    275 MB in one zip (The Worst Timing In Its Always Sunny), room the enhanced picture then paid for with its
    quality. Premiere needs none of them."""
    parts = arc.lower().split("/")
    return len(parts) >= 6 and parts[2] == "extras" and parts[3] == "debug" and parts[4] in CHECK_PICTURES \
        and parts[-1].endswith((".png", ".jpg", ".jpeg"))


def without_check_pictures(put: list[tuple[Path, str]], limit: int | None = None
                           ) -> tuple[list[tuple[Path, str]], list[tuple[Path, str]]]:
    """(the files to put in, the check pictures left out) -- they are only left out when the zip would be over
    ``limit`` (FIT_BYTES) with them: a small project keeps everything, as before."""
    limit = FIT_BYTES if limit is None else limit
    total = 0
    for f, _a in put:
        try:
            total += f.stat().st_size
        except OSError:
            pass
    if total <= limit:
        return put, []
    out = [(f, a) for f, a in put if _check_picture(a)]
    return [(f, a) for f, a in put if not _check_picture(a)], out


def members(project: Path, run_dir: Path | None = None,
            leave_unplayed: bool = True) -> tuple[list[tuple[Path, str]], list[tuple[Path, str]]]:
    """(the files to put in -- (file, name in the zip) --, the files left out -- (file, why)). ``leave_unplayed``
    (7 Nov): a big video outside the edit folders that no edit plays stays out (False: the zip a folder becomes when
    you keep the whole RAW -- Settings -> Projects -> Keep only the scene off)."""
    project = Path(project)
    top = plain_name(project)
    put: list[tuple[Path, str]] = []
    left: list[tuple[Path, str]] = []
    plays: list[Path] = []                       # what the edits play (their copy goes in first of two hard links)
    for xml in sorted(project.glob("edit*/1_edit.xml")) + ([Path(run_dir) / "1_edit.xml"] if run_dir else []):
        for m in xml_media(xml):
            if m not in plays:
                plays.append(m)
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(project):
        dirnames.sort()
        for n in sorted(filenames):
            f = Path(dirpath) / n
            if not _skipped(f) and not (n == HOW_TO and Path(dirpath) == project):   # (an unzipped one's: made new)
                files.append(f)
    played = {os.path.normcase(os.path.abspath(reach(m))) for m in plays}
    files.sort(key=lambda f: (os.path.normcase(os.path.abspath(f)) not in played,))      # the played copy first
    played_names = {m.name.lower() for m in plays}
    runs = {x.parent.name.lower() for x in project.glob("*/1_edit.xml")} | ({Path(run_dir).name.lower()}
                                                                             if run_dir else set())
    try:
        rec = _project_data(project).get("enhance")
        enhanced = isinstance(rec, dict) and rec.get("state") == "used" and any(
            "enhanced" in n for n in played_names)
    except Exception:  # noqa: BLE001
        enhanced = False
    seen: dict = {}
    for f in files:
        k = _key(f)
        rel = f.relative_to(project).as_posix()
        if k is not None and k in seen:
            left.append((f, f"the same file as {seen[k]} (a hard link): copy that one here if you need it"))
            continue
        if leave_unplayed and enhanced and _normal_picture(f, played_names):
            left.append((f, "the normal picture: the edit plays the enhanced one (it stays in the project folder "
                            "while it is there)"))
            continue
        if leave_unplayed and _unplayed_video(f, rel, played_names, runs):
            left.append((f, "a video the edit does not play (the downloaded RAW, its conversion or an older piece): "
                            "it stays in the project folder"))
            continue
        if k is not None:
            seen[k] = rel
        put.append((f, f"{top}/{rel}"))
    names = {a.lower() for _f, a in put}
    for where in plays:                          # a file the edit plays from outside the project folder
        if _inside(where, project) is not None:
            continue
        m = reach(where)
        try:
            size = m.stat().st_size
        except OSError:
            left.append((where, "not found where the edit points"))
            continue
        if size > BIG_BYTES:
            left.append((where, "on the shared drive (the edit finds it there)" if on_share(where) else
                         f"too big to send in the zip ({size / 1024 ** 3:.1f} GB) -- send it yourself"))
            continue
        arc, k = f"{top}/outside/{m.name}", 2
        while arc.lower() in names:
            arc = f"{top}/outside/{m.stem}-{k}{m.suffix}"
            k += 1
        names.add(arc.lower())
        put.append((m, arc))
    return put, left


def _built_project(project: Path, run_dir: Path | None) -> str:
    """The name of the run's Premiere project when the app built and checked it (project.json "premiere"), else ''."""
    try:
        rec = _project_data(project).get("premiere")
        if isinstance(rec, dict) and rec.get("ok") and rec.get("file") and run_dir and \
                (Path(run_dir) / rec["file"]).is_file():
            return str(rec["file"])
    except Exception:  # noqa: BLE001
        pass
    return ""


def how_to(project: Path, put: list[tuple[Path, str]], left: list[tuple[Path, str]],
           run_dir: Path | None = None, light: dict | None = None) -> str:
    run = Path(run_dir).name if run_dir else "edit"          # (a Just cuts project's run folder is "cuts")
    built = _built_project(project, run_dir)            # 4 Dec: the project Premiere built itself
    if built:
        lines = [f"{project.name}", "", "HOW TO OPEN", "",
                 "1. Unzip this anywhere (it keeps the project's own folders: edit, logs ...).",
                 f"2. Double-click {run}\\{built} -- it opens in Premiere Pro 2024 (24.0) or newer, with every clip,",
                 "   the captions and the sound in place. All its files are inside this folder.",
                 f"3. {run}\\1_edit.xml is only a backup (File > Import in Premiere, if the project ever fails).", ""]
    else:
        lines = [f"{project.name}", "", "HOW TO OPEN", "",
                 "1. Unzip this anywhere (it keeps the project's own folders: edit, logs ...).",
                 f"2. In Premiere: File > Import, pick {run}\\1_edit.xml (or open a .prproj when there is one).",
                 f"3. Every file the edit plays is in this folder ({run}\\extras\\media: the RAW or its piece, its sound,",
                 "   the frame, the watermark, the song). When Premiere asks where one is, point it at that folder.", ""]
    if left:
        lines += ["LEFT OUT (not in this zip):"]
        for f, why in left:
            lines.append(f"  - {f.name}: {why}")
            lines.append(f"      {f}")
        lines.append("")
    if light and light.get("files"):
        for arc, d in light["files"].items():
            lines += ["LIGHTER COPY (so the zip stays under 1 GB, for Discord):",
                      f"  - {arc.split('/', 1)[1]}: the same picture, length and sound at {d['mbps']} Mb/s instead "
                      f"of {d['from_mbps']} Mb/s ({d['bytes'] / 1e6:.0f} MB instead of {d['from_bytes'] / 1e6:.0f} MB)",
                      "    -- the full one is in the project folder on the PC (until the folder becomes this zip)", ""]
    elif light and light.get("why"):
        lines += [f"NOT MADE SMALLER: {light['why']}", ""]
    lines += [f"IN THIS ZIP: {len(put)} files"] + [f"  - {arc.split('/', 1)[1]}" for _f, arc in put] + [""]
    return "\r\n".join(lines)


def _is_v2(z: Path) -> bool:
    try:
        with zipfile.ZipFile(z) as zf:
            return zf.comment == MARK
    except (OSError, zipfile.BadZipFile):
        return False


def needs_zip(project: Path, run_dir: Path, leave_unplayed: bool = True) -> bool:
    """No zip yet, a zip of the older kind (night 15: only the edit files), or a file changed after it was made
    (project.json alone does not count: the board changes it)."""
    z = zip_path(project)
    if not (Path(run_dir) / "1_edit.xml").is_file() or not drive_ok(project):
        return False
    if not z.is_file() or not _is_v2(z):
        return True
    t = z.stat().st_mtime
    try:                                         # 7 Nov: a zip over 1 GB made before the lighter copy existed
        if z.stat().st_size > FIT_BYTES and os.environ.get(FIT_ENV) != "1" and \
                int(zip_info(z).get("v") or (1 if zip_info(z).get("tried") else 0)) < FIT_VERSION:
            return True
    except OSError:
        pass
    put, _left = members(project, run_dir, leave_unplayed)
    try:                                         # 7 Nov: a file in the zip that should not be there any more (the
        want = {a for _f, a in put}               #   normal RAW, put in a moment before it left the folder)
        with zipfile.ZipFile(z) as zf:
            had = [i for i in zf.infolist() if not i.filename.endswith("/" + HOW_TO) and not i.is_dir()]
        if any(i.filename not in want and i.file_size > BIG_BYTES for i in had):
            return True
    except (OSError, zipfile.BadZipFile):
        return True
    for f, _a in put:
        if f.name.lower() in NO_TRIGGER and f.parent == Path(project):
            continue
        try:
            if f.stat().st_mtime > t:
                return True
        except OSError:
            continue
    return False


def drive_ok(project: Path) -> bool:
    """Day 17: a zip only for a project NOT on Windows' own drive (C:): D:\\Shared\\Projects, another drive or a
    \\\\server\\share. (MOVIERECAPS_ZIP_ANY_DRIVE=1 lets the app's tests zip their temp folders on C:.)"""
    if os.environ.get("MOVIERECAPS_ZIP_ANY_DRIVE") == "1":
        return True
    s = os.path.abspath(str(project)).replace("/", "\\")
    if s.startswith("\\\\"):
        return True
    drive = os.path.splitdrive(s)[0].upper()
    return bool(drive) and drive != (os.environ.get("SystemDrive") or "C:").upper()


def _free_after(folder: Path, need: int) -> int:
    try:
        return shutil.disk_usage(folder).free - need
    except OSError:
        return MIN_FREE


def _me() -> str:
    """This computer and process, in a file name ("gvidas-pc-1234")."""
    try:
        from . import machine as M
        who = f"{M.host()}-{M.which(None) if hasattr(M, 'which') else ''}"
    except Exception:  # noqa: BLE001
        who = os.environ.get("COMPUTERNAME", "pc")
    return re.sub(r"[^A-Za-z0-9-]+", "-", f"{who}-{os.getpid()}").strip("-").lower()


ZIP_LOCK_STALE_S = 3 * 3600          # a zip lock older than this: its computer stopped while writing


def _take_zip_lock(z: Path) -> Path | None:
    """``<zip>.lock`` made with O_EXCL (one computer writes a zip at a time); None when another one is writing it
    now. A lock older than ZIP_LOCK_STALE_S is taken over."""
    lk = z.with_name(z.name + ".lock")
    for _try in range(2):
        try:
            fd = os.open(str(lk), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"who": _me(), "at": time.time()}))
            return lk
        except FileExistsError:
            try:
                if time.time() - lk.stat().st_mtime > ZIP_LOCK_STALE_S:
                    lk.unlink()
                    continue
            except OSError:
                pass
            return None
        except OSError:
            return None
    return None


def _clean_tmp(z: Path) -> None:
    """Zips cut short (the app closed while it wrote them): <zip>.tmp, <zip>.<who>.tmp and their lighter copies."""
    for tmp in [z.with_name(z.name + ".tmp")] + list(z.parent.glob(glob_escape(z.name) + ".*.tmp")):
        try:
            if tmp.is_file() and time.time() - tmp.stat().st_mtime > STALE_TMP_S:
                tmp.unlink()
        except OSError:
            pass


def glob_escape(name: str) -> str:
    import glob
    return glob.escape(name)


def zip_info(z: Path) -> dict:
    """The zip's own note (INFO): {"tried": bool, "files": {arc: {...}}, "why": ...}; {} for none / unreadable."""
    try:
        with zipfile.ZipFile(z) as zf:
            n = next((x for x in zf.namelist() if x.endswith("/" + INFO)), None)
            d = json.loads(zf.read(n).decode("utf-8")) if n else {}
            return d if isinstance(d, dict) else {}
    except (OSError, zipfile.BadZipFile, ValueError, KeyError):
        return {}


def _probe(f: Path) -> dict:
    """{"dur": seconds, "abps": the sound's bits per second} of a video ({} when ffprobe cannot read it)."""
    from match_cuts.common import ffprobe_bin
    try:
        r = subprocess.run([ffprobe_bin(), "-v", "error", "-show_entries", "format=duration:stream=codec_type,bit_rate",
                            "-of", "json", str(f)], capture_output=True, text=True, timeout=120,
                           creationflags=NO_WINDOW)
        d = json.loads(r.stdout or "{}")
        dur = float((d.get("format") or {}).get("duration") or 0.0)
        abps = sum(float(x.get("bit_rate") or 0) for x in d.get("streams") or [] if x.get("codec_type") == "audio")
        return {"dur": dur, "abps": abps or 320e3} if dur > 0 else {}
    except Exception:  # noqa: BLE001
        return {}


def _encode(src: Path, dst: Path, vbps: int) -> bool:
    """The picture again at ``vbps`` (H.265 10-bit: the graphics card's encoder, else x265), the sound copied."""
    from match_cuts.common import ffmpeg_bin
    head = [ffmpeg_bin(), "-hide_banner", "-nostdin", "-v", "error", "-y", "-i", str(src), "-map", "0:v:0",
            "-map", "0:a?"]
    tail = ["-c:a", "copy", "-tag:v", "hvc1", "-movflags", "+faststart", "-f", "mp4", str(dst)]
    b = str(int(vbps))
    tries = [["-c:v", "hevc_nvenc", "-profile:v", "main10", "-pix_fmt", "p010le", "-rc", "cbr", "-b:v", b,
              "-maxrate", b, "-bufsize", str(2 * int(vbps)), "-preset", "p5"],
             ["-c:v", "libx265", "-pix_fmt", "yuv420p10le", "-preset", "fast", "-b:v", b, "-maxrate", b,
              "-bufsize", str(2 * int(vbps)), "-x265-params", "log-level=error"]]
    for mid in tries:
        try:
            r = subprocess.run(head + mid + tail, capture_output=True, timeout=3 * 3600, creationflags=NO_WINDOW)
            if r.returncode == 0 and dst.is_file() and dst.stat().st_size > 0:
                return True
        except Exception:  # noqa: BLE001
            pass
        try:
            dst.unlink(missing_ok=True)
        except OSError:
            pass
    return False


def _from_old_zip(old_zip: Path | None, arc: str, src: Path, out: Path, most: float) -> bool:
    """18 Nov: the lighter copy of ``src`` that the project's older zip already holds (its note says which file it
    was made from, by its size; the zip is newer than the file), copied out to ``out`` -- so a zip made again
    because a small file changed does not encode the picture a second time. False when there is none that fits."""
    try:
        if old_zip is None or not old_zip.is_file():
            return False
        d = (zip_info(old_zip).get("files") or {}).get(arc) or {}
        if int(d.get("from_bytes") or -1) != src.stat().st_size or old_zip.stat().st_mtime < src.stat().st_mtime:
            return False
        with zipfile.ZipFile(old_zip) as zf:
            i = zf.getinfo(arc)
            if i.file_size != int(d.get("bytes") or -2) or i.file_size > most:
                return False
            with zf.open(i) as r, open(out, "wb") as w:
                shutil.copyfileobj(r, w, 8 << 20)
        return out.stat().st_size == i.file_size
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        try:
            out.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def fit(put: list[tuple[Path, str]], work: Path, limit: int | None = None,
        old_zip: Path | None = None) -> tuple[list[tuple[Path, str]], dict]:
    """7 Nov: the files of a zip over ``limit`` (FIT_BYTES): the big videos go in as lighter copies made next to
    ``work`` (``<work>.light<k>.tmp``: deleted after the zip) -- the same picture, length and sound, at one bitrate
    for all of them (a video already lighter than that stays as it is), as high as fits. Returns (the files to put
    in, the note for the zip: {} when nothing had to be done)."""
    limit = FIT_BYTES if limit is None else limit
    if os.environ.get(FIT_ENV) == "1":
        return put, {}
    sizes = []
    for f, _a in put:
        try:
            sizes.append(f.stat().st_size)
        except OSError:
            sizes.append(0)
    total = sum(sizes)
    if total <= limit:
        return put, {}
    vids = []
    for i, (f, _a) in enumerate(put):
        if f.suffix.lower() in VIDEO_EXT and sizes[i] > 5 * 1000 ** 2:
            pr = _probe(f)
            if pr:
                vids.append((i, sizes[i], pr))
    if not vids:
        return put, {"tried": True, "why": "it has no video to make lighter"}
    fixed = total - sum(sz for _i, sz, _p in vids)
    room = limit - fixed - FIT_MARGIN
    if room < sum(sz for _i, sz, _p in vids) // 20:
        return put, {"tried": True, "why": f"the files besides the videos are already {fixed / 1e9:.2f} GB"}

    def used(rate: float) -> float:                     # bytes at one bitrate (a lighter video keeps its own)
        return sum(min(sz, (rate + p["abps"]) * p["dur"] / 8) for _i, sz, p in vids)
    lo_r, hi_r = 0.0, max(sz * 8 / p["dur"] for _i, sz, p in vids)
    for _k in range(40):
        mid = (lo_r + hi_r) / 2
        lo_r, hi_r = (mid, hi_r) if used(mid) <= room else (lo_r, mid)
    rate = lo_r * 0.95
    if rate < 2e6:
        return put, {"tried": True, "why": "the videos are too long to fit at a good quality"}
    new, files, outs = list(put), {}, []
    reused: list[str] = []
    for k, (i, sz, pr) in enumerate(sorted(vids, key=lambda v: -v[1])):
        if sz <= (rate + pr["abps"]) * pr["dur"] / 8:
            continue
        src, arc = put[i]
        out = Path(f"{work}.light{k}.tmp")
        vbps = rate
        ok = _from_old_zip(old_zip, arc, src, out, (rate + pr["abps"]) * pr["dur"] / 8 * 1.03)
        if ok:
            reused = reused + [arc]
        for _try in range(0 if ok else 2):
            if not _encode(src, out, int(vbps)):
                break
            pr2 = _probe(out)
            if not pr2 or abs(pr2["dur"] - pr["dur"]) > 0.1:
                break
            got = out.stat().st_size
            share = sz / sum(s for _j, s, _p in vids)
            if got <= (rate + pr["abps"]) * pr["dur"] / 8 * 1.03 or got <= room * share:
                ok = True
                break
            vbps *= ((rate + pr["abps"]) * pr["dur"] / 8) / got * 0.97
        if not ok:
            out.unlink(missing_ok=True)
            for o in outs:
                o.unlink(missing_ok=True)
            return put, {"tried": True, "why": f"{src.name} could not be made lighter"}
        outs.append(out)
        new[i] = (out, arc)
        files[arc] = {"bytes": out.stat().st_size, "from_bytes": sz, "mbps": round(out.stat().st_size * 8 / pr["dur"] / 1e6),
                      "from_mbps": round(sz * 8 / pr["dur"] / 1e6)}
    if sum(f.stat().st_size for f, _a in new) > limit:
        for o in outs:
            o.unlink(missing_ok=True)
        return put, {"tried": True, "why": "the lighter copies did not fit"}
    return new, {"tried": True, "files": files, **({"reused": reused} if reused else {})}


_MAKING: set = set()
_MAKING_LOCK = threading.Lock()


def make(project: Path, run_dir: Path | None = None, leave_unplayed: bool = True,
         any_drive: bool = False) -> Path | None:
    """The project's zip (written whole); None without a finished edit or without the space -- or while another
    thread makes the same one. 7 Nov: next to the folder (zip_path); the older one inside the folder then goes.
    Never raises."""
    tmp = None
    locks: list[Path] = []
    key = os.path.normcase(os.path.abspath(str(project)))
    with _MAKING_LOCK:
        if key in _MAKING:
            return None
        _MAKING.add(key)
    try:
        project = Path(project)
        run_dir = Path(run_dir) if run_dir else project / "edit"
        if not (run_dir / "1_edit.xml").is_file() or not (any_drive or drive_ok(project)):
            return None
        if _project_data(project).get("compilation_part"):
            return None                                  # 4 Dec: a Compilation's part: the compilation is zipped
        try:                                             # 4 Dec: the ready Premiere project goes into the zip
            from . import ppro_build                     #   (Settings -> Build in Premiere directly; never raises)
            ppro_build.ensure_project(project, run_dir)
        except Exception:  # noqa: BLE001
            pass
        put, left = members(project, run_dir, leave_unplayed)
        z = zip_path(project)
        if z.exists() and _owner(z) not in ("", project.name):
            z = _free_name(project)                     # another project's zip has this name
        _clean_tmp(z)
        need = sum(f.stat().st_size for f, _a in put if f.exists())
        if _free_after(project, need) < MIN_FREE:
            return None
        lock = _take_zip_lock(z)                         # 10 Nov: two computers wrote one zip at once (Suspicious
        if lock is None:                                 #   Friend: its picture broken inside) -- one at a time
            return None
        locks.append(lock)
        me = _me()
        tmp = z.with_name(f"{z.name}.{me}.tmp")
        put, pictures = without_check_pictures(put)      # 18 Nov: before any video is made lighter
        left = left + [(f, CHECK_WHY) for f, _a in pictures]
        put, light = fit(put, Path(f"{z}.{me}"), old_zip=z if z.is_file() and _is_v2(z) else None)
        lighter = [f for f, _a in put if re.search(r"\.light\d*\.tmp$", f.name)]
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as zf:
            for f, arc in put:
                store = f.suffix.lower() in STORE or f in lighter
                zf.write(f, arc, compress_type=zipfile.ZIP_STORED if store else zipfile.ZIP_DEFLATED)
            zf.writestr(f"{plain_name(project)}/{HOW_TO}", how_to(project, put, left, run_dir, light))
            if light:
                zf.writestr(f"{plain_name(project)}/{INFO}", json.dumps(dict(light, v=FIT_VERSION), indent=1))
            zf.comment = MARK
        with zipfile.ZipFile(tmp) as zf:                 # 10 Nov: read back whole before it is the zip
            bad = zf.testzip()
        if bad is not None:
            raise RuntimeError(f"{bad} reads back damaged from the zip")
        for f in lighter:
            f.unlink(missing_ok=True)
        os.replace(tmp, z)
        try:
            if z.name != f"{plain_name(project)}.zip" or (_project_data(project).get("zip") or {}).get("file"):
                from . import projects as P
                P.load(project).update(zip={"file": z.name})
        except Exception:  # noqa: BLE001
            pass
        old = old_zip_path(project)
        try:                                             # the older zip inside the folder: the same project twice
            if old.is_file() and os.path.normcase(str(old)) != os.path.normcase(str(z)):
                with zipfile.ZipFile(old) as zf:
                    mine = zf.comment == MARK
                if mine:
                    old.unlink()
        except (OSError, zipfile.BadZipFile):
            pass
        return z
    except Exception:  # noqa: BLE001 - a zip that can not be made never stops anything
        try:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
                for x in Path(tmp).parent.glob(Path(str(tmp)[:-len(".tmp")]).name + ".light*.tmp"):
                    x.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
        return None
    finally:
        for lk in locks:
            try:
                lk.unlink(missing_ok=True)
            except OSError:
                pass
        with _MAKING_LOCK:
            _MAKING.discard(key)


def make_later(project: Path, run_dir: Path | None = None) -> threading.Thread:
    """``make`` in a thread of its own (a whole project with its RAW takes a while: the queue never waits for it)."""
    t = threading.Thread(target=make, args=(project, run_dir), name="share_zip", daemon=True)
    t.start()
    return t


def size_text(n: int | None) -> str:
    """'1.6 GB', '230 MB', '0.4 MB'; '' for None."""
    if n is None:
        return ""
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.1f} GB"
    return f"{n / 1024 ** 2:.0f} MB" if n >= 10 * 1024 ** 2 else f"{n / 1024 ** 2:.1f} MB"


def zip_size(project: Path) -> int | None:
    """The size of the project's zip (None: none yet)."""
    try:
        return zip_path(Path(project)).stat().st_size
    except OSError:
        return None


def run_dir_of(folder: Path, step: dict) -> Path:
    run_dir = folder / "edit"
    if step.get("run_dir") and Path(step["run_dir"]).name and (folder / Path(step["run_dir"]).name).is_dir():
        run_dir = folder / Path(step["run_dir"]).name
    return run_dir


def sweep(root: Path) -> list[Path]:
    """The finished projects under ``root`` (project.json: the edit done) whose zip is missing, old or of the older
    kind: made."""
    from . import projects as P
    made: list[Path] = []
    try:
        folders = [p for p in Path(root).iterdir() if (p / P.FILE).is_file()]
    except OSError:
        return made
    for folder in sorted(folders):
        try:
            step = (P.read_json(folder / P.FILE).get("steps") or {}).get("edit") or {}
        except Exception:  # noqa: BLE001
            continue
        if step.get("state") != P.DONE:
            continue
        run_dir = run_dir_of(folder, step)
        if needs_zip(folder, run_dir):
            z = make(folder, run_dir)
            if z is not None:
                made.append(z)
    return made
