"""Captions (and titles) as real Premiere text graphics in the owner's caption style (4 Dec 2026).

The way of his commentary setup (D:\\_video_creation\\Claude tools\\prproj_caps_build.py, tested there in Premiere
24.0 "without any message"): one styled caption of his own is the donor; for every caption its objects are copied
(new ids), its text and its times set, and the copies put on an empty video track of the saved project. ExtendScript
in Premiere 2024 cannot make a text graphic itself; this writes the saved file while Premiere has it CLOSED, then
Premiere opens it again and reads every caption back (ppro_build.check) -- a project Premiere would call damaged
never leaves the app.

The donor is the POPW caption of reference\\popw_reference.prproj (the style the app's own ``restyle`` gives your
captions: font, size, colour, outline, position and its pop animation, which starts on the caption's first frame).
A project without the POPW style item gets it first (restyle_scripts\\injectstyle.py, the restyle tool's own way).

Only the copied objects and the one track's item list are written; nothing else of the project changes.
"""
from __future__ import annotations

import base64
import gzip
import random
import re
import struct
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

from . import paths

TPS = 254016000000
STYLE_SCRIPT = paths.REPO / "tools" / "match_cuts" / "match_cuts" / "restyle_scripts" / "injectstyle.py"


def donor_path() -> Path:
    return paths.REPO / "reference" / "popw_reference.prproj"


class CaptionError(RuntimeError):
    pass


@dataclass
class Cap:
    start: float          # seconds on the sequence
    end: float
    text: str             # "\n" = a new line


def read_srt(srt: Path) -> list[Cap]:
    out = []
    t = Path(srt).read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n")

    def sec(s: str) -> float:
        h, m, rest = s.strip().replace(".", ",").split(":")
        s2, ms = rest.split(",")
        return int(h) * 3600 + int(m) * 60 + int(s2) + int(ms) / 1000
    for block in re.split(r"\n\s*\n", t.strip()):
        lines = [ln for ln in block.split("\n") if ln.strip() != ""]
        k = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if k is None:
            continue
        a, b = lines[k].split("-->")
        text = "\n".join(lines[k + 1:]).strip()
        if text:
            out.append(Cap(sec(a), sec(b.split()[0]), text))
    return out


def _unpack(p: Path) -> str:
    raw = Path(p).read_bytes()
    return (gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw).decode("utf-8")


def _objects(x: str) -> dict[str, tuple[str, int, int]]:
    objs = {}
    for m in re.finditer(r'\n\t<(\w+) (ObjectID|ObjectUID)="([^"]+)"[^>]*>', x):
        tag = m.group(1)
        end = x.find("\n\t</" + tag + ">", m.start())
        objs[m.group(3)] = (tag, m.start(), end + len("\n\t</" + tag + ">"))
    return objs


def _hashes(*docs: str) -> dict[str, str]:
    h = {}
    for s in docs:
        for m in re.finditer(r'BinaryHash="([^"]+)">([^<]*)<', s):
            if m.group(2).strip() and m.group(1) not in h:
                h[m.group(1)] = m.group(2).strip()
    return h


def text_of(blob: bytes) -> tuple[int, str] | None:
    """Where a Source Text value keeps its words: the last ``length + UTF-8 + \\0 + padding`` of the value."""
    for p in range(len(blob) - 5, 3, -1):
        n = struct.unpack_from("<I", blob, p)[0]
        end = p + 4 + n
        if 0 < n < 10000 and end < len(blob) and blob[end] == 0 and len(blob) - end <= 4 \
                and all(b == 0 for b in blob[end:]):
            try:
                return p, blob[p + 4:end].decode("utf-8")
            except UnicodeDecodeError:
                continue
    return None


def make_blob(donor: bytes, text: str) -> bytes:
    found = text_of(donor)
    if not found:
        raise CaptionError("the donor caption's text could not be found in its value")
    p = found[0]
    t = text.replace("\r\n", "\n").replace("\n", "\r").encode("utf-8")
    b = bytearray(donor[:p] + struct.pack("<I", len(t)) + t + b"\0")
    b += b"\0" * ((-len(b)) % 4)
    struct.pack_into("<I", b, 0, len(b) - 12)          # the value's own size field (prproj_caps_build)
    return bytes(b)


def _with_style(x: str, donor: Path) -> str:
    if "<StyleProjectItem" in x:
        return x
    with tempfile.TemporaryDirectory() as td:
        d, t, o = Path(td) / "donor.xml", Path(td) / "target.xml", Path(td) / "out.xml"
        d.write_text(_unpack(donor), encoding="utf-8", newline="")
        t.write_text(x, encoding="utf-8", newline="")
        r = subprocess.run([sys.executable, "-I", str(STYLE_SCRIPT), str(d), str(t), str(o)],
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0 or not o.exists():
            raise CaptionError("the caption style could not be put into the project: " + (r.stderr or r.stdout)[-400:])
        return o.read_text(encoding="utf-8")


def _walk(d: str, do: dict, start: str) -> list[str]:
    order: list[str] = []
    stack = [start]
    while stack:
        i = stack.pop()
        if i in order or i not in do or do[i][0] == "StyleProjectItem":
            continue
        order.append(i)
        refs = list(dict.fromkeys(re.findall(r'Object(?:U)?Ref="([^"]+)"', d[do[i][1]:do[i][2]])))
        stack.extend(reversed(refs))
    return order


def _donor_caption(d: str) -> tuple[str, list[str]]:
    """The donor's first caption on its track with the most captions (a text graphic: a "Source Text" value), and
    its objects in order."""
    do = _objects(d)
    best = None
    for tid, (tag, s, e) in do.items():
        if tag != "VideoClipTrack":
            continue
        items = re.findall(r'<TrackItem Index="\d+" ObjectRef="(\d+)"/>', d[s:e])
        texts = [i for i in items if i in do and any(
            do[o][0] == "ArbVideoComponentParam" and "Source Text" in d[do[o][1]:do[o][2]] for o in _walk(d, do, i))]
        if texts and (best is None or len(texts) > len(best)):
            best = texts
    if not best:
        raise CaptionError("the donor project has no styled caption")
    return best[0], _walk(d, do, best[0])


def _sequence_tracks(x: str, xo: dict, sequence: str | None) -> list[tuple[int, str]]:
    seqs = []
    for m in re.finditer(r'\n\t<Sequence ObjectUID="([^"]+)"', x):
        b = x[xo[m.group(1)][1]:xo[m.group(1)][2]]
        seqs.append((re.search(r"<Name>([^<]*)</Name>", b).group(1), b))
    pick = next((b for n, b in seqs if sequence is None or n == sequence), None)
    if pick is None:
        raise CaptionError(f"sequence {sequence!r} not found in the project")
    groups = {xo[r][0]: r for r in re.findall(r'<Second ObjectRef="(\d+)"', pick) if r in xo}
    vg = groups.get("VideoTrackGroup")
    if not vg:
        raise CaptionError("the sequence has no video track group")
    g = x[xo[vg][1]:xo[vg][2]]
    return [(int(i), u) for i, u in re.findall(r'<Track Index="(\d+)" ObjectURef="([^"]+)"', g)]


def add(src: Path, dst: Path, caps: list[Cap], track: int, sequence: str | None = None, fps: float = 60.0,
        donor: Path | None = None) -> dict:
    """Write ``caps`` as styled text graphics on video track ``track`` (1 = V1; it must be empty) of the saved project
    ``src`` into ``dst`` (gzip, like Premiere). Returns a report: captions written, the track."""
    donor = Path(donor or donor_path())
    if Path(src).resolve() == Path(dst).resolve():
        raise CaptionError("the output must be another file than the source")
    x = _with_style(_unpack(src), donor)
    d = _unpack(donor)
    xo, do = _objects(x), _objects(d)
    tracks = _sequence_tracks(x, xo, sequence)
    want = next((u for i, u in tracks if i == track - 1), None)
    if want is None:
        raise CaptionError(f"the sequence has no track V{track}")
    tb = x[xo[want][1]:xo[want][2]]
    if "<TrackItems" in tb:
        raise CaptionError(f"V{track} is not empty")
    tpl, order = _donor_caption(d)
    db = lambda i: d[do[i][1]:do[i][2]]
    txt = next((o for o in order if do[o][0] == "ArbVideoComponentParam" and "Source Text" in db(o)), None)
    sub = next((o for o in order if do[o][0] == "SubClip"), None)
    if not txt or not sub:
        raise CaptionError("the donor caption has no Source Text / SubClip")
    if "<InPoint>" not in db(sub):       # the POPW donor: the in / out are in the clip the SubClip points to
        ref = re.search(r'<Clip ObjectRef="(\d+)"', db(sub))
        if not ref or "<InPoint>" not in db(ref.group(1)):
            raise CaptionError("the donor caption's in / out points were not found")
        sub = ref.group(1)
    hashdata = _hashes(d, x)
    tblob = base64.b64decode(hashdata[re.search(r'StartKeyframeValue Encoding="base64" BinaryHash="([^"]+)"',
                                                db(txt)).group(1)])
    maxid = max(int(k) for k in xo if k.isdigit())
    newobjs, items, rep = [], [], []
    tpf = TPS / fps
    for c in sorted(caps, key=lambda c: c.start):
        st = round(c.start * fps) * tpf
        en = round(c.end * fps) * tpf
        if en <= st:
            continue
        idmap = {}
        for o in order:
            if o.isdigit():
                maxid += 1
                idmap[o] = str(maxid)
            else:
                idmap[o] = str(uuid.uuid4())
        blob = base64.b64encode(make_blob(tblob, c.text)).decode()
        for o in order:
            b = db(o)
            b = re.sub(r'(Object(?:U)?(?:ID|Ref)=")([^"]+)(")', lambda m: m.group(1) + idmap.get(m.group(2), m.group(2)) + m.group(3), b)
            b = re.sub(r"<ClipID>[^<]+</ClipID>", lambda m: "<ClipID>%s</ClipID>" % uuid.uuid4(), b)
            b = re.sub(r'BinaryHash="([^"]+)">[^<]*',
                       lambda m: 'BinaryHash="%s">%s\n' % (_newhash(), hashdata[m.group(1)]), b)
            if o == tpl:
                b = re.sub(r"<Start>\d+</Start>", "<Start>%d</Start>" % round(st), b, 1)
                b = re.sub(r"<End>\d+</End>", "<End>%d</End>" % round(en), b, 1)
            if o == sub:
                inp = int(re.search(r"<InPoint>(-?\d+)</InPoint>", b).group(1))
                b = re.sub(r"<OutPoint>-?\d+</OutPoint>", "<OutPoint>%d</OutPoint>" % (inp + round(en - st)), b, 1)
            if o == txt:
                b = re.sub(r'(StartKeyframeValue Encoding="base64" BinaryHash="[^"]+">)[^<]*',
                           lambda m: m.group(1) + blob + "\n", b, 1)
            newobjs.append(b)
        items.append((st, idmap[tpl]))
        rep.append((round(st / tpf), round(en / tpf), c.text))
    lst = "".join('\n\t\t\t\t\t<TrackItem Index="%d" ObjectRef="%s"/>' % (k, r) for k, (_s, r) in enumerate(items))
    if lst:
        if '<ClipItems Version="3">' not in tb:
            raise CaptionError("unknown track layout")
        tb2 = tb.replace('<ClipItems Version="3">', '<ClipItems Version="3">\n\t\t\t\t<TrackItems Version="1">'
                         + lst + "\n\t\t\t\t</TrackItems>", 1)
        x = x[:xo[want][1]] + tb2 + x[xo[want][2]:]
    i = x.rfind("\n</PremiereData>")
    x = x[:i] + "".join(newobjs) + x[i:]
    import xml.dom.minidom
    xml.dom.minidom.parseString(x.encode("utf-8"))           # well-formed, or nothing is written
    tmp = Path(str(dst) + ".tmp")
    with gzip.open(tmp, "wb") as f:
        f.write(x.encode("utf-8"))
    tmp.replace(dst)
    return {"captions": len(items), "track": track, "objects_each": len(order), "frames": rep}


def _newhash() -> str:
    return str(uuid.uuid4())[:-12] + "%012x" % random.getrandbits(48)
