"""The Download tab (night 10; day 12: ONE "New video" form). Paste the RAW -- a YouTube link, a magnet link / .torrent
or a video file, recognised by itself (a small YOUTUBE / TORRENT / FILE label) -- and, optionally, the competitor (a
link or a file); pick the channel (remembered), type the headline (two lines: Enter = line 2) and the YouTube title.
The "Will make" line says what it will make before anything is pressed:

* RAW + competitor -> the **Full Match cuts edit**: download both, convert both, template, the Match cuts edit;
* only a RAW (a link or a file) -> **Just cuts**: download, convert, then a Premiere edit of the whole video cut at
  every scene change (match_cuts.just_cuts); **Add a competitor** on the finished row makes it a full run without
  downloading the RAW again;
* a torrent without its competitor is not allowed: the form asks for the competitor.

Each video is a row with one gliding bar per step and its finish time (green done, blue running). The steps WAIT FOR
YOUR BUTTONS unless **Automatic** is ON (remembered): Download finished -> Convert / Open folder; Convert finished ->
Send to Match cuts (or Make the cuts) / Open folder; then the template and the edit run by themselves. The row's
bottom line says what it waits for. No headline: Automatic ON uses the channel's default template as it is (amber
"default template", **Change headline** makes only template.png again and swaps it into the edit); Automatic OFF: the
Template step turns amber "needs a headline" with the two-line box and **Make the template**. A failed step stops the
row with a red pill and **Try again** continues from that step. "Turn off the PC when everything is done": after the
last download / convert / edit in the whole app, a 60-second warning with Cancel, then the PC turns off (never while
Premiere has unsaved work or a render runs).

Rows: running first, then waiting (newest first), then finished (newest first); a row that changes place glides; a
new row scrolls the list to the top. The run order stays the order the videos were added. Every step is core.flow's,
so the command line (steps.py) and the board do exactly the same."""
from __future__ import annotations

import itertools
import json
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QRectF, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import (QCheckBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
                               QSizePolicy, QVBoxLayout, QWidget)

from . import Tool
from ..core import jobs as J
from ..core import newvideo as NV
from ..core import paths
from ..core.enhance import NO_TOPAZ_TEXT
from ..ui import motion as M
from ..ui import theme
from ..ui import widgets as W
from ..ui.glide_list import GlideList, scroll_to_top
from ..ui.titles_block import TitlesBlock

_ids = itertools.count(1)
ROLE_NAMES = {"competitor": "Competitor", "raw": "RAW"}

# item states
QUEUED, WORKING, READY, FAILED, STOPPED, SENT = "queued", "working", "ready", "failed", "stopped", "sent"
GATED, DONE = "gated", "done"

# step states
S_WAIT, S_RUN, S_DONE, S_FAIL, S_NOTE, S_SKIP = "waiting", "running", "done", "failed", "note", "skipped"
S_ASK = "ask"                     # amber, the bar empty: the step needs something from you (the headline)

STEPS_FULL = [("download", "Download"), ("convert", "Convert ×2"), ("template", "Template"), ("edit", "Edit")]
STEPS_JUST = [("download", "Download"), ("convert", "Convert"), ("cuts", "Cuts")]
STEP_ENHANCE = ("enhance", "Enhance")      # run 20: the scene's piece enhanced on the laptop (core.enhance)

# what a row waits for
G_CONVERT, G_SEND, G_HEADLINE, G_COMP = "convert", "send", "headline", "competitor"
ENHANCE_POLL_S = 10.0                      # run 20: the Enhance folder is looked at this often for a waiting row
ONE_ENV = "MOVIERECAPS_ONE_AT_A_TIME"      # 7 Nov: "0" / "1" wins over Settings -> One video at a time (the tests)


@dataclass
class Step:
    state: str = S_WAIT
    share: float = 0.0
    text: str = ""
    finished: datetime | None = None


@dataclass
class Item:
    """One video in the Download / New video list (a project folder once its link was read)."""
    competitor_url: str
    raw_url: str = ""
    raw_file: Path | None = None
    channel: str = ""
    title: str = ""                         # YOUR headline (a line break: line 1 / line 2)
    mode: str = J.FAST
    speed: float = 100.0
    edit: bool = True                       # (night 10) when ready: into the Match cuts queue
    state: str = QUEUED
    project: Path | None = None
    name: str = ""
    files: dict = field(default_factory=lambda: {r: [0.0, "waiting"] for r in ROLE_NAMES})
    headline: str | None = None             # the competitor's headline as the title check read it (OCR)
    message: str = ""
    error: str = ""
    upload_title: str = ""                  # night 11: the title the Short is uploaded with (optional)
    id: int = field(default_factory=lambda: next(_ids))
    # day 12
    kind: str = NV.FULL                     # FULL / JUST_CUTS
    raw_torrent: str = ""                   # a magnet link or a .torrent file (the torrent engine downloads it)
    comp_file: Path | None = None           # the competitor as a file
    added: float = field(default_factory=time.time)
    started: datetime | None = None
    steps: dict = field(default_factory=dict)
    gate: str = ""                          # what the row waits for (G_*), "" = nothing
    failed_step: str = ""
    post_title: str | None = None           # section 7: None = not read yet
    video_headline: str | None = None
    default_template: bool = False
    job: Any = None                         # the Match cuts queue's job (the full edit)
    result: dict = field(default_factory=dict)
    roles: tuple = ()                       # only these files (Add a competitor: ("competitor",))
    rename_note: str = ""
    torrent_job: Any = None                 # the torrent part's TorrentJob while the RAW downloads
    torrent_widget: Any = None              # its picker / progress card inside the row
    said_pick: bool = False                 # the row says the queue asks which is the RAW
    renaming: int = 0                       # day 13: the thread of this row's own stage while it renames its folder
    enhance: bool = False                   # run 20: the scene's piece is enhanced on the laptop before the edit
    enhance_late: bool = False              # run 20: the enhanced piece came after the edit was made without it

    def __post_init__(self) -> None:
        if not self.steps:
            self.steps = {k: Step() for k, _ in self.step_list()}

    def step_list(self) -> list[tuple[str, str]]:
        if self.kind == NV.JUST_CUTS:
            return STEPS_JUST
        return STEPS_FULL[:-1] + [STEP_ENHANCE, STEPS_FULL[-1]] if self.enhance else STEPS_FULL

    def order_time(self) -> float:
        """When it counts as new for the order shown: a finished row when its last step finished (the one finished
        last on top, as the queue), any other row when it was added."""
        if self.group() == NV.FINISHED:
            ends = [s.finished.timestamp() for s in self.steps.values() if isinstance(s.finished, datetime)]
            if ends:
                return max(ends)
        return float(self.added)

    def group(self) -> int:
        if self.state == WORKING or any(s.state == S_RUN for s in self.steps.values()):
            return NV.RUNNING
        if self.state in (DONE, FAILED, STOPPED):
            return NV.FINISHED
        return NV.WAITING


def row_title(it: "Item") -> str:
    """Day 13: the video's title a New video row shows as its name (the YouTube title, the headline, the post's
    title, the headline on the competitor's video), '' before there is one."""
    try:
        from ..core import names as NM
        return NM.title_of({"upload_title": it.upload_title, "title": it.title, "post_title": it.post_title or "",
                            "video_headline": it.video_headline or ""})[0]
    except Exception:  # noqa: BLE001
        return ""


def waits_for_pick(it: "Item") -> bool:
    """The full edit sent to the Match cuts queue waits for YOU there: the two videos are about as long and their
    names do not say which is the RAW (section 4, the amber "Check which is the RAW" card). Found in the e2e run of
    day 12: the row said "it starts when the queue gets to it" for ever."""
    j = it.job
    return it.state == SENT and j is not None and J.needs_check(j)


def _topaz_from_project(it: "Item") -> None:
    """21 Dec ("nothing to select again after a restart"): a row that comes back takes its Topaz state from
    project.json (written at once by every button: No Topaz, Topaz again, the sends) -- a piece with Topaz goes on
    being watched and taken back by itself, No Topaz stays."""
    if it.project is None or it.kind == NV.JUST_CUTS:
        return
    try:
        from ..core import projects as PJ
        rec = PJ.read_json(Path(it.project) / PJ.FILE).get("enhance")
    except Exception:  # noqa: BLE001
        return
    if not isinstance(rec, dict) or not rec:
        return
    st = rec.get("state")
    if st == "off" or rec.get("no_topaz"):
        it.steps["enhance"] = Step(S_NOTE, 1.0, NO_TOPAZ_TEXT, None)
        it.enhance = True
    elif st == "sent":
        it.steps["enhance"] = Step(S_RUN, (it.steps.get("enhance") or Step()).share or 0.0, "with Topaz", None)
        it.enhance = True
    elif st == "skipped" and rec.get("after_edit"):
        cur = it.steps.get("enhance")
        if cur is None or cur.text in ("", NO_TOPAZ_TEXT):
            it.steps["enhance"] = Step(S_NOTE, 1.0, AFTER_EDIT, None)
        it.enhance = True


def captions_redo(it: "Item") -> bool:
    """21 Dec: a finished edit (OK with a note) whose only problem is its missing captions -- Try again makes only
    them (the same run folder goes on)."""
    if it.state != DONE or it.kind == NV.JUST_CUTS or it.project is None:
        return False
    try:
        from match_cuts import batch
        return batch.captions_missing(it.result) and bool((it.result or {}).get("run_dir"))
    except Exception:  # noqa: BLE001
        return False


def off_thread(fn, done, failed=None) -> None:
    """``ui.background.call`` -- the one way this page runs a disk write off the window's thread (tests replace it to
    run at once)."""
    from ..ui import background as BG
    BG.call(fn, done, failed)


def save_title(folder, title: str | None) -> None:
    """The title in the project's title.txt too (night 11: "I forget titles" -- the board and every row show it)."""
    if not folder or not (title or "").strip():
        return
    try:
        from ..core import board
        board.set_title(Path(folder), title)
    except Exception:  # noqa: BLE001 - the title is in project.json anyway
        pass


def estimate_bytes(li) -> int:
    """The room a link needs (download.LinkInfo) -- core.space.download_bytes (day 13: the one place of every
    estimate): its chosen formats' size (or bitrate x length, or a guess from its length and height) -- about 4x
    that when the picture is VP9 / AV1 and will be converted, else 1.1x."""
    try:
        from ..core import space
        return space.download_bytes(li)
    except Exception:  # noqa: BLE001
        return 0


# ---------------------------------------------------------------------------------------------------------------------
# the work: one stage (or several) of one video, in the background
# ---------------------------------------------------------------------------------------------------------------------

class StageThread(QThread):
    """Stages of one video in the background (core.flow): "download" (read the links, make the project folder,
    download / place the files), "convert" (both converted; the competitor's headline read; the titles from the post
    and on the video), "template" (the channel's template with your headline -- or, ``default``, the channel's
    default template as it is), "cuts" (Just cuts). Signals: ``named(id, folder)``, ``progress(id, role, share,
    text)``, ``done(id, result)`` -- {'ok', 'stage' (the failed one), 'error' (plain words), 'headline' ...}."""
    named = Signal(int, str)
    moved = Signal(str, str)                # day 13: a project folder renamed after its title (old, new)
    progress = Signal(int, str, float, str)
    done = Signal(int, dict)

    def __init__(self, item: Item, stages: tuple[str, ...] = ("download", "convert", "template"),
                 default_template: bool = False):
        super().__init__()
        self.item = item
        self.stages = tuple(stages)
        self.default_template = default_template
        self.cancel = threading.Event()
        self.stage = ""

    def run(self) -> None:
        from ..core import flow
        it = self.item
        out: dict = {"ok": True, "stages": list(self.stages)}
        try:
            for st in self.stages:
                self.stage = st
                if self.cancel.is_set():
                    raise flow.StepError("stopped by you")
                getattr(self, f"_{st}")(out)
            out["project"] = str(it.project) if it.project else ""
            self.done.emit(it.id, out)
        except Exception as e:  # noqa: BLE001 - said in plain words
            msg = "stopped by you" if self.cancel.is_set() else NV.plain_error(e)
            self.done.emit(it.id, {**out, "ok": False, "error": msg, "stage": self.stage,
                                   "project": str(it.project) if it.project else ""})

    def _say(self, role: str, share: float, text: str) -> None:
        self.progress.emit(self.item.id, role, float(share), str(text))

    def _project(self):
        from ..core import projects as PJ
        return PJ.load(self.item.project)

    # -- the stages --
    def _download(self, out: dict) -> None:
        from ..core import flow
        from ..core import projects as PJ
        it = self.item
        p = self._create() if it.project is None else PJ.load(it.project)
        if it.roles:
            flow.download_step(p, self._say, self.cancel, roles=tuple(it.roles))
        elif p.step("download").get("state") != PJ.DONE:
            flow.download_step(p, self._say, self.cancel)

    def _convert(self, out: dict) -> None:
        from ..core import flow
        from ..core import projects as PJ
        it = self.item
        p = self._project()
        if it.roles:
            flow.convert_step(p, self._say, self.cancel, roles=tuple(it.roles))
        elif p.step("convert").get("state") != PJ.DONE:
            flow.convert_step(p, self._say, self.cancel)
        if self.cancel.is_set():
            raise flow.StepError("stopped by you")
        p = self._project()
        comp = p.file("competitor")
        if comp is not None and comp.is_file() or it.kind == NV.FULL:
            self._say("competitor", 1.0, "reading its headline ...")
            try:
                tc = flow.title_check_step(p, title=it.title or "")
            except Exception as e:  # noqa: BLE001 - a help, never a stop
                tc = {"competitor_headline": "", "message": f"the headline could not be read ({e})"}
            out["headline"], out["check"] = tc.get("competitor_headline"), tc.get("message", "")
            if comp is not None and comp.is_file():
                self._titles(p, comp, out, list(tc.get("lines") or []))
        conv = self._project().data.get("steps", {}).get("convert") or {}
        for role in ROLE_NAMES:
            st = conv.get(role) or {}
            if isinstance(st, dict) and st:
                self._say(role, 1.0, flow.convert_text(st))

    def _titles(self, p, comp: Path, out: dict, ocr_lines: list | None = None) -> None:
        """Section 7: the headline written on the competitor's video (the vision model, its own process; broken
        where the video breaks it -- the title check's OCR lines say where; the OCR's lines when the model reads
        nothing), saved with the post's title; the folder named from them when its name says nothing."""
        from ..core import titles as TT
        it = self.item
        self._say("competitor", 1.0, "reading the headline on the video ...")
        head = TT.read_on_video(comp)
        head = TT.settle(head, ocr_lines)
        post = it.post_title if it.post_title is not None else (p.data.get("post_title") or "")
        if not post:            # "Add a competitor" (its link was not read by _create): the title yt-dlp gave it
            comp_info = p.data.get("competitor") if isinstance(p.data.get("competitor"), dict) else {}
            post = TT.post_title({"title": comp_info.get("title") or ""}) if comp_info.get("url") else ""
        out["video_headline"], out["post_title"] = head, post
        try:
            TT.save(p, post, head)
            from ..core import names as NM
            if NM.uses_titles(p.data):                # day 13: the folder follows the video's title (names.py)
                res = self._rename_row(p.folder)
                out["rename"] = res.text
            elif p.data.get("generic_name") or TT.useless(p.folder.name.split("_", 1)[-1].replace("-", " ")):
                p2, note = TT.rename_folder(p, head, post)
                out["rename"] = note
                if p2.folder != p.folder:
                    it.project = p2.folder
                    self.named.emit(it.id, str(p2.folder))
        except Exception as e:  # noqa: BLE001 - the titles are a help
            out["rename"] = f"the titles could not be saved ({e})"

    def _template(self, out: dict) -> None:
        from ..core import flow
        it = self.item
        if not it.channel:
            return
        p = self._project()
        if (it.title or "").strip():
            self._say("raw", 1.0, "making your channel's template ...")
            try:
                flow.template_step(p, it.channel, it.title)
            except Exception as e:  # noqa: BLE001
                if it.kind == NV.FULL and not self.default_template and self.stages == ("download", "convert",
                                                                                         "template"):
                    return                                  # (night 11: the edit makes it again at its start)
                raise
            out["template"] = "made"
            self._follow_title(out)
        elif self.default_template:
            self._say("raw", 1.0, "no headline: the channel's default template ...")
            flow.default_template_step(p, it.channel)
            out["template"] = "default"

    def _follow_title(self, out: dict) -> None:
        """Day 13: the headline just went into the project (the template step) -- its folder follows the title now,
        before the edit (this row is the one using it; nothing else can yet)."""
        it = self.item
        try:
            from ..core import names as NM
            from ..core import renames as RN
            if it.project is None or not NM.uses_titles(self._project().data):
                return
            res = self._rename_row(it.project)
            if res.state != RN.SAME:
                out["rename"] = res.text
        except Exception:  # noqa: BLE001 - the name is a help, never a stop
            pass

    def _rename_row(self, folder):
        """Day 13: this row's project folder renamed after its title (core.renames.request: every other row and page
        is asked whether it uses the folder -- only this row is not, it is the one asking; a Premiere project that
        plays its files keeps the name; a rename that has to wait goes on the window's list, tried every minute). The
        row and every page follow what moved."""
        from ..core import renames as RN
        it = self.item
        it.renaming = threading.get_ident()
        try:
            res = RN.request(folder)
        finally:
            it.renaming = 0
        for old, new in res.moved:
            self.moved.emit(str(old), str(new))
            if it.project is not None and Path(old) == Path(it.project):
                it.project = Path(new)
                self.named.emit(it.id, str(new))
        return res

    def _enhance(self, out: dict) -> None:
        """The row's "enhance" stage before the edit: only its note. 17 Nov (your call: "just edit, then Topaz 10
        seconds before, 10 seconds after, the zip, and that's it"): no piece is cut before the edit -- one guessed
        there was the whole 2:01 RAW for a 0:27 Short (40 minutes of Topaz), or missed clips the edit then used (The
        Best Business Idea (2): 24 clips outside it -> Topaz ran twice). The piece is cut AFTER the edit, from what it
        plays +- 10 s (enhance_swap.cover_all), on whichever computer enhances. (18 Nov: the code that cut a piece
        here -- for run 20's flow, the edit waiting for it -- is gone.)"""
        from ..core import enhance as E
        from ..core import settings as S
        p = self._project()
        s = S.load()
        rec = {"name": E.safe_name(p.folder.name), "folder": str(E.share_dir(s)), "state": "skipped",
               "why": AFTER_EDIT, "after_edit": True, "topaz_on": str(getattr(s, "enhance_where", "") or "")}
        old = p.data.get("enhance") if isinstance(p.data.get("enhance"), dict) else {}
        if old.get("no_topaz"):                           # 21 Nov: "No Topaz" stays over Try again (Topaz again
            rec = dict(rec, state="off", why=E.NO_TOPAZ_TEXT, no_topaz=True, after_edit=False)   # undoes it)
        from ..core import enhance_swap as ES             # 21 Dec: one Topaz run per video -- also over a new edit
        if ES.had_its_run(old) and not old.get("asked_again"):
            rec["topaz_ran"] = True
            if rec["state"] == "skipped":
                rec = dict(rec, why=ES.ONE_RUN_TEXT, after_edit=False, send_failed=True)
        elif old.get("asked_again"):
            rec["asked_again"] = old["asked_again"]
        p.update(enhance=None)                            # (a new try: nothing of the last one's kept)
        p.update(enhance=rec)
        out["enhance"] = rec

    def _cuts(self, out: dict) -> None:
        from ..core import flow
        p = self._project()
        p.update(channel=self.item.channel or None, title=self.item.title or None)
        res = flow.just_cuts_step(p, self._say, self.cancel)
        out["result"] = res
        if res.get("label") not in ("PASS", "OK with a note"):
            raise flow.StepError((res.get("failures") or ["the cuts were not made"])[0])

    def _create(self):
        """Read the links (the competitor's title names the folder), check the free space, make the project
        folder."""
        from ..core import download as D
        from ..core import flow, space
        from ..core import titles as TT
        it = self.item
        links: list = []                                  # day 13: what the whole video needs (core.space)
        how = ""
        name = ""
        info: dict = {}
        if it.competitor_url:
            self._say("competitor", 0.0, "reading the link ...")
            try:
                li = D.probe_link(it.competitor_url, cancel=self.cancel)
            except D.DownloadError as e:
                self._say("competitor", 0.0, f"FAILED: {e.plain}")
                raise flow.StepError(f"competitor: {e.plain}") from e
            links.append(li)
            info = dict(getattr(li, "info", None) or {})
            info.setdefault("title", li.title)
            self._say("competitor", 0.0, f"{li.title[:70]} -- {D.clock(li.duration)} ({li.why})")
            it.post_title = TT.post_title(info)
            name = it.post_title or li.title
        elif it.comp_file is not None:
            it.post_title = ""
            name = Path(it.comp_file).stem
        if it.raw_url:
            self._say("raw", 0.0, "reading the link ...")
            try:
                lr = D.probe_link(it.raw_url, cancel=self.cancel)
            except D.DownloadError as e:
                self._say("raw", 0.0, f"FAILED: {e.plain}")
                raise flow.StepError(f"RAW: {e.plain}") from e
            links.append(lr)
            self._say("raw", 0.0, f"{lr.title[:70]} -- {D.clock(lr.duration)} ({lr.why})")
            if not name:
                name = lr.title
        elif it.raw_file is not None:
            n = space.size(it.raw_file)
            try:                                              # converted next to it first: room for the new file
                from ..core import convert as C
                how = C.plan(C.inspect(it.raw_file)).how
            except Exception:  # noqa: BLE001 - not readable: the convert step says so
                pass
            self._say("raw", 0.0, f"the file {Path(it.raw_file).name} ({D.size_text(n)})")
            if not name:
                name = Path(it.raw_file).stem
        from ..core import settings as S0                 # 7 Nov: the PC makes it right in D:\Shared\Projects
        root = S0.work_root()
        # day 13: the whole video -- its downloads (or the RAW copied in), their conversions and the edit's run (the
        # tool's saved analysis, its temporary copy of a RAW it cannot read as it is) -- or it does not start
        why = space.new_video_problem(links, it.raw_file, root, how, sizer=estimate_bytes)
        if why:
            raise flow.StepError(why)
        generic = TT.useless(name)
        from ..core import names as NM               # day 13: the folder is named after the video's title
        t, src = NM.title_of({"upload_title": it.upload_title, "title": it.title, "post_title": it.post_title or ""})
        base = NM.folder_base(t, roots_len=NM.root_len(root)) if t else ""
        p = flow.new_project(it.competitor_url, it.raw_url or None, it.raw_file, it.channel or None,
                             it.title or None, root=root, name=None if generic else name,
                             just_cuts=it.kind == NV.JUST_CUTS, competitor_file=it.comp_file,
                             folder=base or None, names=NM.marker(src))
        p.update(post_title=it.post_title, generic_name=generic, kind=it.kind)
        it.project = p.folder
        save_title(p.folder, it.title)
        if it.upload_title:
            try:
                from ..core import board
                board.set_upload_title(p.folder, it.upload_title)
            except Exception:  # noqa: BLE001 - kept in the row; Edit on the board sets it again
                pass
        self.named.emit(it.id, str(p.folder))
        return p


class PrepareThread(StageThread):
    """(night 10's name) download -> convert -> template of one video in one go."""


# ---------------------------------------------------------------------------------------------------------------------
# small widgets of the form
# ---------------------------------------------------------------------------------------------------------------------

DET_COLOURS = {NV.YOUTUBE: ("#ff8a8d", "#5a2226", theme.RED_SOFT), NV.TORRENT: ("#c4b5fd", "#3b2f63", "#1a1530"),
               NV.FILE: (theme.BLUE, theme.BLUE_LINE, theme.BLUE_SOFT), NV.LINK: (theme.BLUE, theme.BLUE_LINE,
                                                                                 theme.BLUE_SOFT),
               "ok": (theme.GREEN, theme.GREEN_LINE, theme.GREEN_SOFT), "": (theme.DIM, theme.LINE2, "transparent")}


class DetLabel(QLabel):
    """The small label after a field: YOUTUBE / TORRENT / FILE / LINK / EMPTY (the reference's ``.det``)."""

    def __init__(self, text: str = "EMPTY"):
        super().__init__(text)
        self.setFont(W.mono(10, 600, 10))
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumWidth(84)
        # the box is painted (its colours fade 0.3 s to a new kind, like the reference's .det transition); the
        # stylesheet only keeps the padding and the 1 px border's room, so the size never changes
        self.setStyleSheet("border: 1px solid transparent; background: transparent; padding: 3px 8px;")
        self.kind = None
        self._from = self._to = DET_COLOURS[""]
        self.fade = M.Fader(self, self._faded)
        self.set_kind("")
        self.fade.set(1.0)

    def colours(self) -> tuple[QColor, QColor, QColor]:
        """(text, border, background) now -- part-way while it fades."""
        t = self.fade.value
        return tuple(M.mix(QColor(a), QColor(b), t) for a, b in zip(self._from, self._to))  # type: ignore[return-value]

    def set_kind(self, kind: str, text: str | None = None) -> None:
        self.kind = kind
        new = DET_COLOURS.get(kind, DET_COLOURS[""])
        self.setText(text if text is not None else NV.LABELS.get(kind, "EMPTY"))
        if new != self._to:
            self._from = tuple(c.name(QColor.NameFormat.HexArgb) for c in self.colours())
            self._to = new
            self.fade.set(0.0)
            self.fade.to(1.0)

    def _faded(self) -> None:
        fg = self.colours()[0]
        if self.styleSheet().find(fg.name(QColor.NameFormat.HexArgb)) < 0:
            self.setStyleSheet(f"color: {fg.name(QColor.NameFormat.HexArgb)}; border: 1px solid transparent; "
                               "background: transparent; padding: 3px 8px;")
        self.update()

    def paintEvent(self, e) -> None:                      # noqa: N802
        _fg, line, bg = self.colours()
        p = QPainter(self)
        W.box(p, QRectF(self.rect()), bg, line)
        p.end()
        super().paintEvent(e)


class HeadlineBox(QPlainTextEdit):
    """The two-line headline box: Enter starts line 2 (a second Enter does nothing), emoji welcome."""
    changed = Signal(str)

    def __init__(self, placeholder: str = "The fact that prison changed\nhim this much is hilarious 🔒😭"):
        super().__init__()
        self.setPlaceholderText(placeholder)
        self.setTabChangesFocus(True)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        fm = self.fontMetrics()
        self.setFixedHeight(fm.lineSpacing() * 2 + 22)
        self.textChanged.connect(lambda: self.changed.emit(self.text()))

    def keyPressEvent(self, e) -> None:                    # noqa: N802
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and "\n" in self.toPlainText():
            return                                           # two lines at most
        super().keyPressEvent(e)

    def insertFromMimeData(self, src) -> None:            # noqa: N802 - a pasted headline keeps two lines at most
        txt = NV.headline_text(src.text()) if src.hasText() else ""
        if txt:
            if "\n" in self.toPlainText():
                txt = txt.replace("\n", " ")
            self.insertPlainText(txt)

    def text(self) -> str:
        return NV.headline_text(self.toPlainText())

    def set_text(self, text: str) -> None:
        self.setPlainText(NV.headline_text(text))


class DotButton(W.Button):
    """A channel's toggle with its colour dot (the reference's ``.seg2 .dot``)."""

    def __init__(self, name: str):
        note = theme.channel_note(name)                   # 31 Oct: what the channel posts -- under its button
        super().__init__("    " + name, "Seg")
        self.channel = name
        self.setCheckable(True)
        if note:
            self.setToolTip(f"{name}: {note}")

    def paintEvent(self, e) -> None:                      # noqa: N802
        super().paintEvent(e)
        p = QPainter(self)
        tw = QFontMetrics(self._font()).horizontalAdvance(self.text())
        x = (self.width() - tw) / 2 + 2
        p.fillRect(QRectF(x, self.height() / 2 - 3.5, 7, 7), QColor(theme.channel_colour(self.channel)))
        p.end()


class ChannelButtons(QWidget):
    changed = Signal(str)

    def __init__(self, names: list[str], value: str):
        super().__init__()
        self.setObjectName("Transparent")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.buttons: dict[str, DotButton] = {}
        for n in names:
            b = DotButton(n)
            b.clicked.connect(lambda _=False, k=n: self.set(k, emit=True))
            col = QVBoxLayout()                            # 31 Oct: the button, what the channel posts under it
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(2)
            col.addWidget(b)
            note = theme.channel_note(n)
            if note:
                lab = W.label(note, "Dim")
                lab.setAlignment(Qt.AlignmentFlag.AlignHCenter)
                col.addWidget(lab)
            lay.addLayout(col)
            self.buttons[n] = b
        lay.addStretch(1)
        self.value = ""
        self.set(value)

    def set(self, value: str, emit: bool = False) -> None:
        self.value = value if value in self.buttons else (next(iter(self.buttons), ""))
        for k, b in self.buttons.items():
            b.setChecked(k == self.value)
        if emit:
            self.changed.emit(self.value)


class AutoSwitch(W.Button):
    """"Automatic: ON / OFF" with its small switch (the reference's ``#autoBtn``): green when ON. The knob glides
    (a state change, not a hover)."""

    def __init__(self, on: bool = False):
        super().__init__("", "Mini")
        self.setCheckable(True)
        self.knob = M.Fader(self, self.update, 350, 350)
        self.setChecked(on)
        self.knob.set(1.0 if on else 0.0)
        self.toggled.connect(lambda v: (self.knob.to(1.0 if v else 0.0), self._words()))
        self._words()

    def _words(self) -> None:
        self.setText("      Automatic: " + ("ON" if self.isChecked() else "OFF"))

    def sizeHint(self) -> QSize:                          # noqa: N802
        s = super().sizeHint()
        return QSize(s.width() + 8, max(s.height(), 26))

    def paintEvent(self, _e) -> None:                     # noqa: N802
        p = QPainter(self)
        r = QRectF(self.rect())
        on = self.isChecked()
        k = self.knob.value
        h = self.hover.value
        W.box(p, r, M.mix(M.mix("#141414", theme.GREEN_SOFT, k), "#1a1a1a", h * 0.3),
              M.mix(theme.LINE2, theme.GREEN_LINE, k))
        sw = QRectF(10, r.center().y() - 7, 26, 14)
        p.fillRect(sw, M.mix("#2a2a2a", theme.GREEN, k))
        p.fillRect(QRectF(sw.left() + 2 + 12 * k, sw.top() + 2, 10, 10), M.mix("#888888", "#ffffff", k))
        p.setFont(self._font())
        p.setPen(M.mix(theme.MUTED, theme.GREEN, k) if on or k > 0 else QColor(theme.MUTED))
        p.drawText(QRectF(sw.right() + 8, r.top(), r.width() - sw.right() - 8, r.height()),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   "Automatic: " + ("ON" if on else "OFF"))
        p.end()


# ---------------------------------------------------------------------------------------------------------------------
# a row: one video and its steps
# ---------------------------------------------------------------------------------------------------------------------

def _hm(dt: datetime | None) -> str:
    return dt.strftime("%H:%M") if dt else ""


class StepCell(QWidget):
    """One step: its name, its own gliding bar and its finish time ("12:41" green when done, "34 %" blue while it
    runs, amber "needs a headline", red "failed")."""

    def __init__(self, label: str):
        super().__init__()
        self.setObjectName("Transparent")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)
        self.name = QLabel(label.upper())
        self.name.setFont(W.mono(9.5, 600, 10))
        lay.addWidget(self.name)
        self.bar = W.GlideBar(4)
        lay.addWidget(self.bar)
        self.small = QLabel("")
        self.small.setFont(W.mono(10.5))
        self.small.setMinimumHeight(14)
        lay.addWidget(self.small)

    def set(self, st: Step) -> None:
        colour = {S_RUN: theme.BLUE, S_DONE: theme.GREEN, S_FAIL: theme.RED, S_NOTE: theme.AMBER,
                  S_ASK: theme.AMBER}.get(st.state, theme.DIM)
        self.name.setStyleSheet(f"color: {colour};")
        self.bar.state({S_RUN: "running", S_DONE: "pass", S_FAIL: "fail", S_NOTE: "note", S_ASK: "note"}.get(
            st.state, "waiting"))
        self.bar.set(0.0 if st.state == S_ASK else
                     1.0 if st.state in (S_DONE, S_NOTE) and st.share <= 0 else st.share)
        if st.state == S_ASK:
            txt = st.text
        elif st.state == S_RUN:
            txt = f"{int(round(100 * st.share))} %" if st.share > 0 else (st.text or "starting")
        elif st.state in (S_DONE, S_NOTE):
            txt = (st.text + " · " if st.text else "") + _hm(st.finished) if st.text or st.finished else "done"
        elif st.state == S_FAIL:
            txt = "failed"
        elif st.state == S_SKIP:
            txt = st.text or "not needed"
        else:
            txt = st.text
        self.small.setText(txt)
        self.small.setStyleSheet(f"color: {colour if st.state != S_WAIT else theme.DIM};")


class VideoRow(W.Card):
    """A video in the list (the reference's ``.pipe``): its name, channel and kind; one bar per step; the pair; the
    two real titles; what it waits for and its buttons."""

    def __init__(self, page: "DownloadPage", item: Item):
        super().__init__(margins=(16, 14, 16, 14), spacing=10)
        self.page, self.item = page, item
        self.list_row = theme.MONO_LOOK          # run 18 (Mono + red): a row of a list, a thin line under it
        top = QHBoxLayout()
        top.setSpacing(10)
        self.name = W.label("", "Name")
        self.name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top.addWidget(self.name, 1)
        self.chan = W.label("", "Small")
        top.addWidget(self.chan, 0, Qt.AlignmentFlag.AlignVCenter)
        self.kind = W.Pill("Full Match cuts")
        top.addWidget(self.kind, 0, Qt.AlignmentFlag.AlignVCenter)
        self.pill = W.Pill("waiting")
        top.addWidget(self.pill, 0, Qt.AlignmentFlag.AlignVCenter)
        self.lay.addLayout(top)
        self.steps_row = QHBoxLayout()
        self.steps_row.setSpacing(6)
        self.cells: dict[str, StepCell] = {}
        self.lay.addLayout(self.steps_row)
        self._build_steps()
        self.pipe = self.blocks = self.counters = self.wave = self.cov = self.receipt = None
        if theme.MONO_LOOK:                      # run 18: the steps as dots and lines, the running step's blocks
            from ..ui import mono_parts as MP
            self.pipe, self.blocks = MP.PipelineDots(), MP.BlockBar()
            self.lay.addWidget(self.pipe)
            self.lay.addWidget(self.blocks)
            # run 19: its edit live (the queue job's core.live numbers), then the finish receipt
            self.counters, self.wave, self.cov, self.receipt = (MP.RollCounters(), MP.WaveScan(),
                                                                MP.CoverageStrip(), MP.Receipt())
            self.cov.hide()
            self.receipt.premiere.connect(lambda: self.page.open_premiere(self.item))
            for w in (self.counters, self.wave, self.cov, self.receipt):
                self.lay.addWidget(w)
        self.pair = W.label("", "Dim", wrap=True, select=True)
        self.lay.addWidget(self.pair)
        self.extras = QVBoxLayout()                 # the torrent's file picker / progress card, while there
        self.extras.setSpacing(8)
        self.lay.addLayout(self.extras)
        self.titles = TitlesBlock()
        self.titles.use_headline.connect(self._use_headline)
        self.titles.use_title.connect(self._use_title)
        self.titles.copied.connect(lambda _t: self.page.toast("Copied ✓"))
        self.lay.addWidget(self.titles)
        self.mine = W.TitleBox(item.title, "Headline")
        self.mine.copied.connect(lambda _t: self.page.toast("Headline copied ✓"))
        self.lay.addWidget(self.mine)
        # what it waits for: the headline box / the competitor's link
        self.ask = QWidget()
        self.ask.setObjectName("Transparent")
        al = QHBoxLayout(self.ask)
        al.setContentsMargins(0, 0, 0, 0)
        al.setSpacing(8)
        self.ask_head = HeadlineBox("Headline -- press Enter for line 2 (emoji OK)")
        al.addWidget(self.ask_head, 1)
        self.ask_comp = QLineEdit()
        self.ask_comp.setPlaceholderText("the competitor's link, or its file's path")
        al.addWidget(self.ask_comp, 1)
        self.b_ask = W.Button("Make the template", "Primary")
        self.b_ask.clicked.connect(self._ask_go)
        al.addWidget(self.b_ask, 0, Qt.AlignmentFlag.AlignVCenter)
        self.b_ask_cancel = W.Button("Cancel", "Ghost")
        self.b_ask_cancel.clicked.connect(self._ask_cancel)
        al.addWidget(self.b_ask_cancel, 0, Qt.AlignmentFlag.AlignVCenter)
        self.lay.addWidget(self.ask)
        self._asking = ""                    # "headline" / "change" / "competitor"
        foot = QHBoxLayout()
        foot.setSpacing(10)
        self.started = QLabel("")
        self.started.setFont(W.mono(11))
        self.started.setStyleSheet(f"color: {theme.DIM};")
        foot.addWidget(self.started)
        foot.addStretch(1)
        self.now = W.label("", "Muted", wrap=True, select=True)
        self.now.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        foot.addWidget(self.now, 3)
        self.lay.addLayout(foot)
        from ..ui.sound_line import SoundLine
        self.sound = SoundLine()                           # run 19: the edit's sound in Premiere (the save step)
        self.lay.addWidget(self.sound)
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.b_go = W.Button("Convert", "Primary")
        self.b_go.clicked.connect(lambda: self.page.press(self.item))
        self.b_prem = W.Button("Open in Premiere", "Primary")
        self.b_prem.clicked.connect(lambda: self.page.open_premiere(self.item))
        self.b_change = W.Button("Change headline", "Small")
        self.b_change.clicked.connect(lambda: self._start_ask("change"))
        self.b_comp = W.Button("Add a competitor", "Small")
        self.b_comp.clicked.connect(lambda: self._start_ask("competitor"))
        self.b_folder = W.Button("Open folder", "Small")
        self.b_folder.clicked.connect(self._folder)
        self.b_retry = W.Button("Try again", "Small")
        self.b_retry.clicked.connect(lambda: self.page.retry(self.item))
        from ..core import another_raw as AR      # day 17: every failed or stopped row (a download stop too)
        self.b_another_raw = W.Button(AR.BUTTON, "Small")
        self.b_another_raw.setToolTip(AR.TIP)
        self.b_another_raw.clicked.connect(lambda: self.page.another_for_item(self.item, "raw"))
        self.b_another_comp = W.Button(AR.BUTTON_COMP, "Small")
        self.b_another_comp.setToolTip(AR.TIP_COMP)
        self.b_another_comp.clicked.connect(lambda: self.page.another_for_item(self.item, "competitor"))
        self.b_stop = W.Button("Stop", "Small")
        self.b_stop.clicked.connect(lambda: self.page.stop_item(self.item))
        self.b_enh = W.Button("Use the enhanced piece", "Small")      # run 20: it came after the edit was made
        self.b_enh.setToolTip("The laptop's enhanced piece came after the edit was made with the normal RAW: "
                              "check it, copy it into the project and make the edit again with it")
        self.b_enh.clicked.connect(lambda: self.page.use_enhanced(self.item))
        self.b_notopaz = W.Button("No Topaz", "Small")      # 21 Nov (your job 4): this video without Topaz
        self.b_notopaz.setToolTip("No Topaz for this video: its piece leaves the Topaz line, a Topaz working on it "
                                  "stops (on this computer or the other one), nothing sends it again, and the video "
                                  "finishes with its zip (the normal RAW's picture)")
        self.b_notopaz.clicked.connect(lambda: self.page.no_topaz(self.item))
        self.b_topaz_again = W.Button("Topaz again", "Small")
        self.b_topaz_again.setToolTip("One more Topaz run for this video (after its edit). Topaz runs once by itself; "
                                      "a failed run is not sent again until you press this")
        self.b_topaz_again.clicked.connect(lambda: self.page.topaz_again(self.item))
        self.b_remove = W.Button("Remove", "Ghost")
        self.b_remove.clicked.connect(lambda: self.page.remove_item(self.item))
        for b in (self.b_go, self.b_prem, self.b_change, self.b_comp, self.b_folder, self.b_retry,
                  self.b_another_raw, self.b_another_comp, self.b_stop, self.b_enh, self.b_notopaz,
                  self.b_topaz_again):
            btns.addWidget(b)
        btns.addStretch(1)
        btns.addWidget(self.b_remove)
        self.lay.addLayout(btns)
        self.refresh()

    def _build_steps(self) -> None:
        while self.steps_row.count():
            w = self.steps_row.takeAt(0).widget()
            if w is not None:
                w.setParent(None)
        self.cells = {}
        for k, label in self.item.step_list():
            c = StepCell(label)
            self.cells[k] = c
            self.steps_row.addWidget(c, 1)

    def add_extra(self, w: QWidget | None, remove: QWidget | None = None) -> None:
        """A card shown inside the row for a while (the torrent's picker, then its progress card)."""
        if remove is not None:
            self.extras.removeWidget(remove)
            remove.setParent(None)
            remove.deleteLater()
        if w is not None:
            self.extras.addWidget(w)

    # -- asking (the headline box, Change headline, Add a competitor) --
    def _start_ask(self, what: str) -> None:
        self._asking = what
        if what == "change":
            self.ask_head.set_text(self.item.title)
        self.refresh()
        (self.ask_comp if what == "competitor" else self.ask_head).setFocus()

    def _ask_cancel(self) -> None:
        self._asking = ""
        self.refresh()

    def _ask_go(self) -> None:
        what = self._asking or ("headline" if self.item.gate == G_HEADLINE else "")
        if what == "competitor":
            if self.page.add_competitor(self.item, self.ask_comp.text()):
                self._asking = ""
                self.ask_comp.clear()
        elif what == "change":
            if self.page.change_headline(self.item, self.ask_head.text()):
                self._asking = ""
        else:
            self.page.make_template(self.item, self.ask_head.text())
        self.refresh()

    def _use_headline(self, text: str) -> None:
        self.ask_head.set_text(text)
        if self.item.state == DONE and self.item.kind == NV.FULL or self.item.default_template:
            self._start_ask("change")
        elif not self._asking and self.item.gate != G_HEADLINE:
            self.item.title = NV.headline_text(text)        # used by the template step when it comes
            self.page.toast("Headline set -- the template uses it")
        self.refresh()

    def _use_title(self, text: str) -> None:
        self.page.set_upload_title(self.item, text)

    def _folder(self) -> None:
        """Opens the project folder -- in the background (it may be on the shared folder over the network)."""
        folder = self.item.project
        if folder is None:
            return

        def work() -> str:
            if Path(folder).exists():
                os.startfile(str(folder))                         # noqa: S606
                return ""
            from ..core import archive                    # 7 Nov: the project is one zip now -- the zip is shown
            return archive.reveal_gone(folder)
        off_thread(work, lambda r: self.page.toast(r, "note") if r else None,
                   lambda e: self.page.toast(f"The folder could not be opened: {e}", "fail"))

    # -- what it shows --
    def refresh(self) -> None:
        it = self.item
        if set(self.cells) != {k for k, _ in it.step_list()}:
            self._build_steps()
        shown = row_title(it)                              # day 13: the video's title is the name when known
        self.name.setText((shown or it.name or (it.raw_url or str(it.raw_file or "") or
                                                torrent_name(it.raw_torrent)))[:90])
        self.name.setToolTip(f"Folder: {it.project.name}" if it.project is not None and shown else "")
        self.chan.setText(it.channel or "")
        self.chan.setStyleSheet(f"color: {theme.channel_colour(it.channel)};")
        just = it.kind == NV.JUST_CUTS
        self.kind.set("Just cuts" if just else "Full Match cuts", (theme.CORAL, "#2a1812", "#5a2f22"))
        word, cols = self._pill()
        self.pill.set(word, cols)
        for k, c in self.cells.items():
            c.set(it.steps.get(k) or Step())
        if self.pipe is not None:
            self._mono(it)
        raw = it.raw_url or (Path(it.raw_file).name if it.raw_file else "") or \
            ("torrent " + torrent_name(it.raw_torrent))
        comp = it.competitor_url or (Path(it.comp_file).name if it.comp_file else "")
        self.pair.setText(f"RAW: {raw}" + (f"  ·  COMP: {comp}" if comp else "  ·  no competitor (Just cuts)"))
        self.sound.set_xml(self.page._xml_path(it) if it.state == DONE else None)   # noqa: SLF001
        has_comp = bool(comp)
        self.titles.setVisible(has_comp)
        if has_comp:
            self.titles.set(it.post_title, it.video_headline)
        self.mine.set(it.title)
        self.mine.setVisible(bool((it.title or "").strip()))
        asking = self._asking or (G_HEADLINE if it.gate == G_HEADLINE else "")
        self.ask.setVisible(bool(asking))
        self.ask_head.setVisible(asking in (G_HEADLINE, "change"))
        self.ask_comp.setVisible(asking == "competitor")
        self.b_ask.setText({"competitor": "Add and make the full edit", "change": "Change the template"}.get(
            asking, "Make the template"))
        self.b_ask_cancel.setVisible(asking in ("competitor", "change"))
        self.started.setText(f"Started {it.started.day} {theme_month(it.started)} {_hm(it.started)}"
                             if it.started else "")
        self.now.setText(self.page.now_text(it))
        self.now.setStyleSheet(f"color: {theme.RED};" if it.state == FAILED else
                               (f"color: {theme.AMBER};" if it.gate == G_HEADLINE or it.default_template or
                                waits_for_pick(it) else ""))
        busy = it.state == WORKING
        gate_word = {G_CONVERT: "Convert", G_SEND: "Make the cuts" if just else "Send to Match cuts"}.get(it.gate)
        self.b_go.setVisible(bool(gate_word) and it.state == GATED)
        if gate_word:
            self.b_go.setText(gate_word)
        done_ok = it.state == DONE and it.result.get("label") in ("PASS", "OK with a note")
        self.b_prem.setVisible(done_ok and self.page.xml_of(it) is not None)
        self.b_change.setVisible(done_ok and bool(it.channel) and self._asking != "change")
        self.b_comp.setVisible(done_ok and just and self._asking != "competitor")
        self.b_stop.setVisible(busy)
        self.b_retry.setVisible(it.state in (FAILED, STOPPED) or captions_redo(it))
        failed = it.state in (FAILED, STOPPED) or (it.state == DONE and it.result.get("label") not in
                                                   (None, "", "PASS", "OK with a note", "Cuts ready"))
        paused = it.job is not None and getattr(it.job, "state", None) == J.PAUSED      # 30 Oct: a paused edit too
        self.b_another_raw.setVisible(failed or paused)
        self.b_another_comp.setVisible(failed or paused)
        self.b_folder.setVisible(it.project is not None)
        self.b_enh.setVisible(bool(it.enhance_late) and it.state in (DONE, FAILED, STOPPED))
        es = it.steps.get("enhance") or Step()
        off = es.text == NO_TOPAZ_TEXT
        # 21 Dec: both buttons in every state of the row -- also while the edit runs and after a FAIL (until now only
        # once the row had its Topaz step, after the edit). Not on Just cuts (no Topaz there), not once the edit plays
        # the enhanced picture.
        topaz_row = (it.project is not None and it.kind != NV.JUST_CUTS
                     and (bool(it.enhance) or "enhance" in it.steps))
        self.b_notopaz.setVisible(topaz_row and not off and es.state != S_DONE)
        # 21 Dec: nothing is sent again by itself -- the button is there after every run that did not work too
        from ..core.enhance_swap import LEFT_TEXT
        again = off or (es.state == S_DONE and LEFT_TEXT in es.text) or (es.state == S_NOTE and (
            es.text != AFTER_EDIT or it.state in (DONE, FAILED)))     # (the app closed while the piece was cut)
        self.b_topaz_again.setVisible(topaz_row and again)
        self.b_remove.setEnabled(not busy and not (it.job is not None and it.job.state == J.RUNNING))

    def _mono(self, it: "Item") -> None:
        """Run 18 (Mono + red): the step cells become one line of dots (● done, ◉ running, ✕ failed, ○ waiting, and
        DONE at the end) and the running step's bar of blocks; the status word red FAILED, amber %, green PASS."""
        from ..ui import mono_parts as MP
        for c in self.cells.values():
            c.hide()
        to = {S_DONE: MP.DONE, S_NOTE: MP.DONE, S_SKIP: MP.DONE, S_RUN: MP.RUN, S_FAIL: MP.FAIL, S_ASK: MP.RUN}
        steps = [(label.replace(" ×2", ""), to.get((it.steps.get(k) or Step()).state, MP.WAIT))
                 for k, label in it.step_list()]
        ok = it.state == DONE and (it.result or {}).get("label", "PASS") in ("PASS", "OK with a note", "Cuts ready")
        ok = ok and not (it.enhance and (it.steps.get("enhance") or Step()).state == S_RUN)   # 7 Nov: Topaz too
        self.pipe.set(steps + [("Done", MP.DONE if ok else MP.WAIT)])
        run = next((k for k, _l in it.step_list() if (it.steps.get(k) or Step()).state == S_RUN), None)
        if run is not None:
            st = it.steps.get(run) or Step()
            self.blocks.set(st.share, MP.RUN, MP.eta_of(st.text))
            self.blocks.show()
            self.pill.set(f"{int(round(100 * float(st.share or 0.0)))}%",
                          (theme.AMBER, theme.AMBER_SOFT, theme.AMBER_LINE))
        elif ok:
            self.blocks.set(1.0, MP.DONE)
            self.blocks.show()
        else:
            self.blocks.hide()
        if it.state == FAILED:
            self.pill.set("FAILED", (theme.RED, theme.RED_SOFT, theme.RED_LINE))
        lv = (getattr(it.job, "live", None) if it.job is not None else None) or {}
        editing = run in ("edit", "cuts") and bool(lv)          # run 19: the edit live (core.live)
        if editing:
            frame = (lv.get("placed"), lv.get("fps")) if lv.get("placed") else None
            self.counters.set(lv.get("shots"), lv.get("captions"), frame, lv.get("frames_found"))
            self.counters.show()
            self.wave.set(lv.get("wave") or [], lv.get("duration") or 0.0, lv.get("scan"), lv.get("coverage") or [])
            self.cov.set(lv.get("duration") or 0.0, lv.get("coverage") or [], live=True)
        else:
            self.counters.hide()
            self.wave.hide()
        fin = lv.get("final") if isinstance(lv.get("final"), dict) else None
        if it.state == DONE and fin:
            self.cov.set(lv.get("duration") or 0.0, lv.get("coverage") or [])
            self.receipt.set(dict(fin, label=(it.result or {}).get("label") or fin.get("label")), shown_before=False)
        else:
            self.receipt.hide()
            if not editing:
                self.cov.hide()

    def _pill(self) -> tuple[str, tuple[str, str, str] | None]:
        it = self.item
        if it.state == FAILED:
            lab = (it.result or {}).get("label", "")
            return (lab if lab in ("WRONG PAIR", "PICTURE NOT FOUND", "NOT IN THIS RAW") else "FAIL"), None
        if it.state == STOPPED:
            return "STOPPED", None
        if it.state == DONE and it.enhance and (it.steps.get("enhance") or Step()).state == S_RUN:
            return "with Topaz", theme.pill_colours("note")          # 7 Nov: the edit waits for its Topaz picture
        if it.state == DONE:
            lab = it.result.get("label", "PASS")
            word = ("Cuts ready" if it.kind == NV.JUST_CUTS and lab == "PASS" else lab)
            if it.default_template:
                return f"{word} · default template", theme.pill_colours("note")
            return word, theme.pill_colours(lab)
        if it.gate == G_HEADLINE:
            return "needs a headline", theme.pill_colours("note")
        if it.state == GATED or waits_for_pick(it):
            return ("Check which is the RAW", theme.pill_colours("note")) if waits_for_pick(it) else \
                ("waiting for you", None)
        if it.group() == NV.RUNNING:
            return "running", None
        return "waiting", None


def torrent_name(source: str | None) -> str:
    """A torrent RAW as a row shows it: a magnet's own name (dn=, "Some.Show.S01E02"), a .torrent file's name --
    never the whole magnet link."""
    s = (source or "").strip().strip('"')
    if not s:
        return ""
    if s.lower().startswith("magnet:"):
        import urllib.parse
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(s).query)
        dn = (q.get("dn") or [""])[0].strip()
        if dn:
            return dn[:90]
        bt = next((x for x in q.get("xt", []) if x.lower().startswith("urn:btih:")), "")
        return f"magnet {bt[9:21]}…" if bt else "magnet link"
    return Path(s).name[:90]


def theme_month(dt: datetime) -> str:
    from ..core.history import MONTHS
    return MONTHS[dt.month - 1]


# ---------------------------------------------------------------------------------------------------------------------
# the list: newest on top, rows glide to their places
# ---------------------------------------------------------------------------------------------------------------------

class RowList(GlideList):
    """The Download / New video rows (day 12, integrated): the Match cuts queue's own ``ui.glide_list.GlideList``, so
    both lists behave the same -- a new row appears at its place, the others glide (0.45 s on the soft curve), a row
    that changes state glides to its new place, a row that grows or shrinks moves the rows under it smoothly.
    ``set_rows(rows)`` = the rows in the order shown (rows not given leave the list, new ones join at their place)."""

    def __init__(self):
        super().__init__(spacing=0 if theme.MONO_LOOK else 12)        # run 18 (Mono + red): a list, thin lines
        self.setObjectName("Transparent")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    @property
    def rows(self) -> list[QWidget]:
        return self.items()

    def set_rows(self, rows: list[QWidget]) -> None:
        for r in self.items():
            if r not in rows:
                self.remove(r)
        for k, r in enumerate(rows):
            if r not in self.items():
                self.insert(r, k)
        self.set_order(rows)


# ---------------------------------------------------------------------------------------------------------------------
# turn off the PC
# ---------------------------------------------------------------------------------------------------------------------

def _torrent_active(job) -> bool:
    """A torrent download under way: just started, downloading or waiting for peers (paused by you, finished, failed
    or removed: not)."""
    if job is None:
        return False
    st = str((getattr(job, "status", None) or {}).get("state") or "")
    return st in ("", "downloading", "stalled")


class ShutdownWarning(QDialog):
    """"Everything is done -- the PC turns off in 60 s" with Cancel. At 0 it asks core.shutdown (in the background)
    and turns the PC off, or -- Premiere unsaved, a render running -- says so and asks again every 30 s. Work that
    starts again meanwhile (``working()``: the page's anything_working) closes it without turning anything off --
    at each second, at each retry and once more right before the PC is turned off; ``stopped_for_work`` tells the
    page, which shows a fresh 60 s warning when that work is done."""
    stopped_for_work = Signal()

    def __init__(self, parent: QWidget, seconds: int = 60, working=None):
        super().__init__(parent)
        self.setWindowTitle("Turn off the PC")
        self.setModal(False)
        self.left = int(seconds)
        self.working = working if working is not None else getattr(parent, "anything_working", None)
        self.stop_now = False           # read by the background turn_off right before the PC is turned off
        self.for_work = False           # closed because work started again
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)
        self.text = W.label("", "Name", wrap=True)
        lay.addWidget(self.text)
        self.note = W.label("", "Muted", wrap=True)
        lay.addWidget(self.note)
        row = QHBoxLayout()
        row.addStretch(1)
        self.b_cancel = W.Button("Cancel", "Primary")
        self.b_cancel.clicked.connect(self.reject)
        row.addWidget(self.b_cancel)
        lay.addLayout(row)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._tick)
        self.cancelled = False
        self.rejected.connect(self._cancel)
        self._show()

    def start(self) -> None:
        self.show()
        self.timer.start()

    def _show(self) -> None:
        self.text.setText(f"Everything is done -- the PC turns off in {self.left} s")
        self.note.setText("Press Cancel to keep it on.")

    def _cancel(self) -> None:
        self.cancelled = True
        self.stop_now = True
        self.timer.stop()

    def _busy(self) -> bool:
        try:
            return bool(self.working and self.working())
        except Exception:  # noqa: BLE001 - cannot tell: count it as work (never turn off in doubt)
            return True

    def stop_for_work(self) -> None:
        """New work started: closed without turning the PC off ("Turn off the PC" stays ticked)."""
        if self.cancelled or self.for_work:
            return
        self.for_work = self.stop_now = True
        self.timer.stop()
        self.hide()                     # (hide, not reject: Cancel would untick "Turn off the PC")
        self.stopped_for_work.emit()

    def _tick(self) -> None:
        if self.cancelled or self.stop_now:
            return
        if self._busy():
            self.stop_for_work()
            return
        self.left -= 1
        if self.left > 0:
            self._show()
            return
        self.timer.stop()
        self.text.setText("Turning the PC off ...")
        from ..core import shutdown as SD
        from ..ui import background as BG
        BG.call(lambda: SD.turn_off(stop=lambda: self.stop_now), self._after, self._failed)

    def _failed(self, err: str) -> None:
        kind, _, msg = str(err).partition(": ")
        if not (msg and kind.isidentifier()):            # plain words only: no "SomeError:" in front
            msg = str(err)
        self._after([f"the PC could not be turned off: {msg}"])

    def _after(self, blockers: list) -> None:
        if self.cancelled or not blockers:
            return
        from ..core import shutdown as SD
        if self.for_work or SD.STOPPED_BY_WORK in blockers:
            self.stop_for_work()
            return
        self.text.setText("Not turned off yet")
        self.note.setText("; ".join(blockers) + ". It tries again every 30 s -- press Cancel to keep it on.")
        self.left = 30
        QTimer.singleShot(30000, self._retry)

    def _retry(self) -> None:
        if self.cancelled or self.stop_now:
            return
        self.left = 1
        self._tick()


# ---------------------------------------------------------------------------------------------------------------------
# the page
# ---------------------------------------------------------------------------------------------------------------------

AFTER_EDIT = "Topaz comes after the edit (it gets what the edit plays, 10 s before and after)"


def _with_topaz(folder) -> bool:
    """9 Nov: the project's piece is with Topaz now (project.json) -- also a second piece sent after its row's edit
    was done (enhance_swap.cover_all): the row keeps looking."""
    try:
        d = json.loads((Path(folder) / "project.json").read_text(encoding="utf-8"))
        return (d.get("enhance") or {}).get("state") == "sent"
    except Exception:  # noqa: BLE001
        return False


def _not_sent(folder) -> dict:
    """21 Dec: the finished edit's piece could not be sent to Topaz (enhance_swap.not_sent): {state, why}, else {}."""
    try:
        rec = json.loads((Path(folder) / "project.json").read_text(encoding="utf-8")).get("enhance") or {}
        if rec.get("state") == "skipped" and rec.get("send_failed"):
            return {"state": "failed", "why": rec.get("why") or "its piece could not be sent"}
    except Exception:  # noqa: BLE001
        pass
    return {}


class DownloadPage(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self.items: list[Item] = []
        self.rows: dict[int, VideoRow] = {}
        self.current: StageThread | None = None
        self.work: list[tuple[int, tuple[str, ...], bool]] = []    # (item id, stages, default template), in order
        self._turn_why: dict[int, str] = {}       # 7 Nov: why a row waits its turn (one video at a time)
        self.raw_file: Path | None = None
        self.comp_file: Path | None = None
        self._worked = False            # something ran since "Turn off the PC" was ticked
        self.warning: ShutdownWarning | None = None
        self.shutdown_dialog = ShutdownWarning          # (a test puts a fake here)
        try:                            # day 13: a project a row works on is not renamed meanwhile
            from ..core import renames
            renames.register_busy(self.uses_folder)
        except Exception:  # noqa: BLE001
            pass
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 22, 0, 40)
        lay.setSpacing(16)
        self.auto = AutoSwitch(NV.automatic())
        self.auto.toggled.connect(self._auto_toggled)
        self.offpc = QCheckBox("Turn off the PC when everything is done")
        self.offpc.toggled.connect(self._offpc_toggled)
        lay.addWidget(W.SectionHeader("New video", [self.auto, self.offpc]))
        lay.addWidget(W.label("Paste the RAW (a YouTube link, a magnet link or .torrent, or a video file) and, if you "
                              "have it, the competitor. Ctrl+V anywhere pastes a link here.", "Muted", wrap=True))
        self._form(lay)
        lay.addSpacing(10)
        self.count = W.label("", "Small")
        self.done_count = None
        right: list = [self.count]
        if theme.MONO_LOOK:                                  # run 19: DONE n, ticking up when a video finishes
            from ..ui import mono_parts as MP
            self.done_count = MP.DoneCount()
            right.append(self.done_count)
        lay.addWidget(W.SectionHeader("Videos", right))
        self.list = RowList()
        self.list.inserted.connect(lambda _w: scroll_to_top(self))      # a new row -> the list's top (as the queue)
        lay.addWidget(self.list)
        self.empty = W.label("Nothing here yet. Paste a link above.", "Dim")
        lay.addWidget(self.empty)
        lay.addSpacing(10)
        self.where = W.label("", "Dim", wrap=True, select=True)
        lay.addWidget(self.where)
        lay.addStretch(1)
        self.poll = QTimer(self)
        self.poll.setInterval(1000)
        self.poll.timeout.connect(self._poll)
        self.poll.start()
        self._where()
        self._detect()
        self._counts()

    # -- the form --
    def _form(self, lay: QVBoxLayout) -> None:
        form = W.Card(hover=False, margins=(16, 14, 16, 14), spacing=12)
        self.raw = QLineEdit()
        self.raw.setPlaceholderText("YouTube link, magnet link, or drop a .torrent / video file")
        self.raw.textChanged.connect(lambda _t: self._detect())
        self.raw.textEdited.connect(self._raw_typed)
        self.d_raw = DetLabel()
        pick = W.Button("File...", "Small")
        pick.clicked.connect(self._pick_raw)
        form.lay.addLayout(self._field("RAW", self.raw, [pick, self.d_raw]))
        self.comp = QLineEdit()
        self.comp.setPlaceholderText("Competitor Short link or file")
        self.comp.textChanged.connect(lambda _t: self._detect())
        self.comp.textEdited.connect(self._comp_typed)
        self.d_comp = DetLabel()
        pick2 = W.Button("File...", "Small")
        pick2.clicked.connect(self._pick_comp)
        form.lay.addLayout(self._field("Competitor (optional)", self.comp, [pick2, self.d_comp]))
        names = sorted(theme.CHANNEL_COLOURS, key=str.lower)   # the three channels at once; the channels folder is
        self.ch = ChannelButtons(names, NV.last_channel(names))  # read in the background (_check_channels: importing
        self.ch.changed.connect(NV.set_last_channel)            # it and reading the disk took ~150 ms here)
        form.lay.addLayout(self._field("Channel", self.ch, []))
        self._check_channels()
        self.head = HeadlineBox()
        self.head.changed.connect(lambda _t: self._head_ready())
        self.d_head = DetLabel()
        form.lay.addLayout(self._field("Headline (Enter = line 2)", self.head, [self.d_head]))
        self.yt = QLineEdit()
        self.yt.setPlaceholderText("the title you'll upload with")
        form.lay.addLayout(self._field("YouTube title (optional)", self.yt, []))
        self.drop = W.DropZone("Drop a video file or a .torrent here", ["RAW first, then the competitor"], big=False)
        self.drop.dropped.connect(self._dropped)
        form.lay.addWidget(self.drop)
        bot = QHBoxLayout()
        bot.setSpacing(12)
        mode = QVBoxLayout()
        mode.setSpacing(2)
        k = QLabel("WILL MAKE")
        k.setFont(W.mono(9.5, 600, 10))
        k.setStyleSheet(f"color: {theme.DIM};")
        mode.addWidget(k)
        self.will = QLabel("—")
        self.will.setFont(W.display(22, 1))
        self.will.setStyleSheet(f"color: {theme.CORAL};")
        mode.addWidget(self.will)
        bot.addLayout(mode)
        bot.addStretch(1)
        self.mode = W.Segmented([(J.FAST, "Fast"), (J.THOROUGH, "Thorough")], J.FAST)
        bot.addWidget(self.mode)
        self.speed = W.Segmented([("100", "100 %"), ("125", "125 %")], "100")
        bot.addWidget(self.speed)
        self.b_batch = W.Button("Many at once", "Small")
        self.b_batch.setCheckable(True)
        self.b_batch.toggled.connect(lambda on: (self.batch_box.setVisible(on), self.b_add_all.setVisible(on)))
        bot.addWidget(self.b_batch)
        self.b_make = W.Button("Make the video", "Primary")
        self.b_make.clicked.connect(self.add)
        bot.addWidget(self.b_make)
        form.lay.addLayout(bot)
        self.batch_box = QPlainTextEdit()
        self.batch_box.setPlaceholderText("One video per line:  RAW link | competitor link\n"
                                          "https://youtu.be/AbCdEf12345 | https://youtube.com/shorts/Zx9Yw8Vu7Ts")
        self.batch_box.setFixedHeight(110)
        self.batch_box.setVisible(False)
        form.lay.addWidget(self.batch_box)
        self.b_add_all = W.Button("Add them all", "Primary")
        self.b_add_all.clicked.connect(self.add_batch)
        self.b_add_all.setVisible(False)
        form.lay.addWidget(self.b_add_all, 0, Qt.AlignmentFlag.AlignRight)
        self.msg = W.label("", "Muted", wrap=True, select=True)
        form.lay.addWidget(self.msg)
        lay.addWidget(form)

    @staticmethod
    def _field(name: str, w: QWidget, right: list) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)
        k = QLabel(name.upper() if "(" not in name else name.split("(")[0].upper() + "(" + name.split("(", 1)[1])
        k.setFont(W.mono(9.5, 600, 10))
        k.setStyleSheet(f"color: {theme.MUTED};")
        k.setFixedWidth(150)
        k.setWordWrap(True)
        row.addWidget(k, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(w, 1)
        for r in right:
            row.addWidget(r, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    def _check_channels(self) -> None:
        """The channels folder's own names (read in the background); the buttons are made again only when they
        differ from the three built in."""
        from ..ui import background as BG

        def got(names) -> None:
            names = list(names or [])
            if not names or set(names) == set(self.ch.buttons):
                return
            old = self.ch
            want = getattr(self, "_want_channel", "")      # day 16: Try with another RAW's channel, once it is here
            new = ChannelButtons(names, want if want in names else
                                 NV.last_channel(names) if old.value not in names else old.value)
            new.changed.connect(NV.set_last_channel)
            lay = old.parentWidget().layout() if old.parentWidget() is not None else None
            if lay is None:
                return
            for i in range(lay.count()):
                sub = lay.itemAt(i).layout()
                if sub is not None and sub.indexOf(old) >= 0:
                    sub.replaceWidget(old, new)
                    new.show()
                    break
            old.setParent(None)
            old.deleteLater()
            self.ch = new
        BG.call(self._channel_names, got, lambda _e: None)

    @staticmethod
    def _channel_names() -> list[str]:
        from ..ui.template_editor import channel_names
        return channel_names() or list(theme.CHANNEL_COLOURS)

    def _where(self) -> None:
        """Where the folders go, the free space and yt-dlp's version -- read in the background (a subprocess and a
        disk: never in the window's thread)."""
        self.where.setText("The video folders go to …")

        def work():
            from ..core import settings as S0, space
            root = S0.work_root()                         # 7 Nov: the PC's own D:\Shared\Projects (a disk check)
            try:
                from ..core import download as D
                v = D.installed_version()
            except Exception:  # noqa: BLE001
                v = "?"
            return space.summary([root]), v, root

        def got(r) -> None:
            self.where.setText(f"The video folders go to {r[2]} ({r[0]})  ·  yt-dlp {r[1]} (updated at most once a day "
                               "before a download)")
        from ..ui import background as BG
        BG.call(work, got)

    def toast(self, text: str, kind: str = "ok") -> None:
        fn = getattr(self.ctx, "toast", None)
        if fn is not None:
            try:
                fn(text, kind)
            except Exception:  # noqa: BLE001
                pass

    def _detect(self) -> None:
        rk, ck = NV.kind_of(self.raw.text()), NV.kind_of(self.comp.text())
        self.d_raw.set_kind(rk)
        self.d_comp.set_kind(ck)
        self.will.setText(NV.WILL_MAKE[NV.will_make(rk, ck)])
        self.will.setStyleSheet(f"color: {theme.AMBER if NV.will_make(rk, ck) == NV.NEEDS_COMP else theme.CORAL};")

    def _head_ready(self) -> None:
        if self.head.text():
            self.d_head.set_kind("ok", "READY")
        else:
            self.d_head.set_kind("", "EMPTY")

    def paste_link(self, text: str) -> bool:
        """Ctrl+V anywhere: a link goes into the RAW's field (the competitor's when the RAW is filled already).
        False when the text is not a link."""
        t = (text or "").strip().strip('"')
        k = NV.kind_of(t)
        if k not in (NV.YOUTUBE, NV.LINK, NV.TORRENT) and not t.startswith("www."):
            return False
        if not self.raw.text().strip():
            self.raw.setText(t)
            self.raw.setFocus()
        elif not self.comp.text().strip():
            self.comp.setText(t)
            self.comp.setFocus()
        else:
            self.comp.setText(t)
        self.msg.setStyleSheet("")
        self.msg.setText("link pasted -- add the competitor if you have it, pick the channel, type the headline")
        return True

    def _raw_typed(self, _t: str) -> None:
        if self.raw_file is not None and self.raw.text() != str(self.raw_file):
            self.raw_file = None
        if self.msg.text().startswith("RAW: ") and not self.raw.text().endswith(self.msg.text()[5:]):
            self.msg.setText("")                          # the dropped file's note, now that something else is typed

    def _comp_typed(self, _t: str) -> None:
        if self.comp_file is not None and self.comp.text() != str(self.comp_file):
            self.comp_file = None

    def _filter(self) -> str:
        return "Videos and torrents (" + " ".join(f"*{e}" for e in sorted(J.VIDEO_EXTS)) + " *.torrent)"

    def _pick_raw(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "The RAW file", str(paths.repo() / "input"), self._filter())
        if f:
            self._set_raw_file(Path(f))

    def _pick_comp(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "The competitor's file", str(paths.repo() / "input"),
                                           "Videos (" + " ".join(f"*{e}" for e in sorted(J.VIDEO_EXTS)) + ")")
        if f:
            self.comp_file = Path(f)
            self.comp.setText(str(self.comp_file))

    def _dropped(self, ps: list) -> None:
        got = [Path(p) for p in ps if J.is_video(Path(p)) or str(p).lower().endswith(".torrent")]
        if not got:
            self.msg.setText("that is not a video file or a .torrent")
            return
        for f in got:
            if not self.raw.text().strip():
                self._set_raw_file(f)
            elif not self.comp.text().strip() and J.is_video(f):
                self.comp_file = f
                self.comp.setText(str(f))

    def _set_raw_file(self, f: Path) -> None:
        # a .torrent is the torrent's source (its path in the RAW field: TORRENT), not a video file to copy
        self.raw_file = None if str(f).lower().endswith(".torrent") else f
        self.raw.setText(str(f))
        self.msg.setStyleSheet("")
        self.msg.setText(f"RAW: {f.name}")

    def prefill_another_raw(self, k) -> None:
        """Day 16: "Try with another RAW" (a queue row or History): the form gets the failed video's competitor,
        channel, headline, YouTube title, mode and speed; the RAW's field is emptied and focused -- you only paste or
        pick the new RAW. ``k``: core.another_raw.Kept."""
        from ..core import another_raw as AR
        self.raw.clear()
        self.raw_file = None
        if k.competitor_file is not None:
            self.comp_file = Path(k.competitor_file)
            self.comp.setText(str(self.comp_file))
        else:
            self.comp_file = None
            self.comp.setText(k.competitor_url or "")
        if k.channel:
            self._want_channel = k.channel
            if k.channel in self.ch.buttons:
                self.ch.set(k.channel)
        self.head.set_text(k.title or "")
        self._head_ready()
        self.yt.setText(k.upload_title or "")
        if k.mode in (J.FAST, J.THOROUGH):
            self.mode.set(k.mode)
        self.speed.set("125" if abs(float(k.speed or 100.0) - 125.0) < 1e-6 else "100")
        self._detect()
        self.msg.setStyleSheet(f"color: {theme.AMBER};")
        self.msg.setText(AR.form_message(k))
        self.raw.setFocus()
        scroll_to_top(self)

    def prefill_another_comp(self, k) -> None:
        """Day 17: "Try with another competitor": the form keeps the failed video's RAW (its file when it is here: no
        new download), channel, headline, YouTube title, mode and speed; the competitor's field is emptied and
        focused -- you only paste or pick the new competitor. ``k``: core.another_raw.Kept."""
        from ..core import another_raw as AR
        self.raw.clear()
        self.raw_file = None
        if k.raw_file is not None:
            self._set_raw_file(Path(k.raw_file))
        else:
            self.raw.setText(k.raw_torrent or k.raw_url or "")
        self.comp.clear()
        self.comp_file = None
        if k.channel:
            self._want_channel = k.channel
            if k.channel in self.ch.buttons:
                self.ch.set(k.channel)
        self.head.set_text(k.title or "")
        self._head_ready()
        self.yt.setText(k.upload_title or "")
        if k.mode in (J.FAST, J.THOROUGH):
            self.mode.set(k.mode)
        self.speed.set("125" if abs(float(k.speed or 100.0) - 125.0) < 1e-6 else "100")
        self._detect()
        self.msg.setStyleSheet(f"color: {theme.AMBER};")
        self.msg.setText(AR.form_message_comp(k))
        self.comp.setFocus()
        scroll_to_top(self)

    def another_for_item(self, it: Item, what: str) -> None:
        """Day 17: a failed or stopped row's "Try with another RAW" / "... competitor" (``what``: raw / competitor):
        the form filled in from the row (its project.json read off the window's thread)."""
        from ..core import another_raw as AR

        def got(k) -> None:
            (self.prefill_another_comp if what == "competitor" else self.prefill_another_raw)(k)
        off_thread(lambda: AR.kept_from_item(it), got,
                   lambda e: self.toast(f"Try with another {what}: {e}", "fail"))

    # -- adding --
    def _item_from(self, raw_text: str, comp_text: str, raw_file: Path | None = None,
                   comp_file: Path | None = None) -> tuple[Item | None, str]:
        """An Item from the form's / a batch line's two texts, or (None, the problem in plain words)."""
        from ..core import download as D
        rk = NV.FILE if raw_file is not None else NV.kind_of(raw_text)
        ck = NV.FILE if comp_file is not None else NV.kind_of(comp_text)
        made = NV.will_make(rk, ck)
        if made is None:
            return None, "paste the RAW first: a YouTube link, a magnet link / .torrent, or a video file"
        if made == NV.NEEDS_COMP:
            return None, "a torrent needs a competitor -- add the competitor's link or file"
        it = Item("", channel=self.ch.value, title=self.head.text(), mode=self.mode.value,
                  speed=float(self.speed.value), kind=made)
        if made == NV.FULL:                                 # run 20: Settings' "Enhance the scene on the laptop first"
            from ..core import enhance as E
            it.enhance = E.sends(getattr(self.ctx, "settings", None))
        if rk == NV.FILE:
            f = raw_file or Path(NV._clean(raw_text))                      # noqa: SLF001
            if not f.is_file():
                return None, f"RAW: the file is not there: {f}"
            it.raw_file = f
        elif rk == NV.TORRENT:
            it.raw_torrent = NV._clean(raw_text)                           # noqa: SLF001
        else:
            link = D.clean_link(raw_text)
            p = D.link_problem(link)
            if p:
                return None, f"RAW: {p}"
            it.raw_url = link
        if ck == NV.FILE:
            f = comp_file or Path(NV._clean(comp_text))                    # noqa: SLF001
            if not f.is_file():
                return None, f"Competitor: the file is not there: {f}"
            it.comp_file = f
        elif ck:
            link = D.clean_link(comp_text)
            p = D.link_problem(link)
            if p:
                return None, f"Competitor: {p}"
            it.competitor_url = link
        if it.raw_url and it.competitor_url and it.raw_url == it.competitor_url:
            return None, "the RAW and the competitor are the same link"
        it.__post_init__()
        it.steps = {k: Step() for k, _ in it.step_list()}
        return it, ""

    def add(self) -> Item | None:
        """"Make the video": the form's video into the list (its first step starts by itself)."""
        raw_file = self.raw_file if self.raw_file is not None and self.raw.text() == str(self.raw_file) else None
        comp_file = self.comp_file if self.comp_file is not None and self.comp.text() == str(self.comp_file) else None
        it, prob = self._item_from(self.raw.text(), self.comp.text(), raw_file, comp_file)
        if it is None:
            self.msg.setText(prob)
            self.msg.setStyleSheet(f"color: {theme.RED};")
            return None
        it.upload_title = self.yt.text().strip()
        self.msg.setStyleSheet("")
        for w in (self.raw, self.comp, self.yt):
            w.clear()
        self.head.clear()
        self.raw_file = self.comp_file = None
        self._add_item(it)
        self.msg.setText("added -- you can paste the next one")
        return it

    def add_batch(self) -> list[Item]:
        """Many at once: one line per video, "RAW link | competitor link"."""
        pairs, probs = NV.parse_batch(self.batch_box.toPlainText())
        added = []
        for pr in pairs:
            it, prob = self._item_from(pr.raw, pr.competitor)
            if it is None:
                probs.append(f"line {pr.line}: {prob}")
                continue
            self._add_item(it)
            added.append(it)
        if added and not probs:
            self.batch_box.clear()
        self.msg.setStyleSheet(f"color: {theme.RED};" if probs else "")
        bits = ["; ".join(probs[:6])] if probs else []
        bits += [f"{len(added)} video(s) added"] if added else []
        self.msg.setText("  ·  ".join(bits) or "nothing to add: write one video per line")
        return added

    def _add_item(self, it: Item) -> None:
        self.items.append(it)
        row = VideoRow(self, it)
        self.rows[it.id] = row
        self._order(scroll_top=True)
        self._counts()
        self._save_rows()                                       # 30 Oct: kept at once (a crash lost the running row)
        if it.raw_torrent:
            self.start_torrent(it)
        else:
            self.queue(it, ("download",))

    # -- torrents (6c is another part's: its engine is called here) --
    def start_torrent(self, it: Item) -> None:
        """A torrent RAW: the torrent part's file picker inside the row (ui.torrent_panel.TorrentPicker: the files,
        sizes, seeders, free space, the biggest video ticked, Start), then its progress card (TorrentCard of the
        TorrentJob); when the download has finished, its video is the RAW's file and the row goes on like a dropped
        file (placed into the project folder, then Convert ...). Without that part in this app, said plainly."""
        try:
            from ..ui import torrent_panel as TP
        except Exception:  # noqa: BLE001 - not in this build
            self._fail(it, "download", "torrent support is coming -- for now download it yourself and drop the video "
                                       "file into RAW")
            return
        job = it.torrent_job
        if job is not None and (job.status or {}).get("state") in ("failed", "stalled", "paused"):
            it.state, it.error = WORKING, ""                 # Try again on a download that stopped: the same job
            it.message = "Trying the torrent again"
            self._step(it, "download", S_RUN, None, "downloading")
            job.resume()
            self._order()
            return
        self._drop_torrent(it)
        save_dir = self._torrent_dir()
        try:
            picker = TP.TorrentPicker(it.raw_torrent, save_dir)
        except Exception as e:  # noqa: BLE001
            self._fail(it, "download", f"the torrent could not be opened: {NV.plain_error(e)}")
            return
        row = self.rows[it.id]
        row.add_extra(picker)
        it.torrent_widget = picker
        it.state = WORKING
        it.started = it.started or datetime.now()
        it.message = "Choose the video in the torrent, then press Start"
        self._step(it, "download", S_RUN, 0.0, "choose the file")
        self._order()

        def failed(text: str) -> None:
            self._drop_torrent(it)
            self._fail(it, "download", text or "the torrent could not be read")

        def cancelled() -> None:
            self._drop_torrent(it)
            it.state, it.failed_step, it.error = STOPPED, "download", "stopped by you"
            self._step(it, "download", S_WAIT, 0.0, "stopped")
            self._refresh(it)
            self._order()

        def chosen(indexes) -> None:
            try:
                job = picker.start_job(list(indexes))
            except Exception as e:  # noqa: BLE001
                failed(NV.plain_error(e))
                return
            self._drop_torrent(it)
            self._attach_torrent(it, job, TP)
        picker.chosen.connect(chosen)
        picker.failed.connect(failed)
        picker.cancelled.connect(cancelled)

    def _drop_torrent(self, it: Item) -> None:
        """The torrent's picker / progress card out of the row (a new try, a cancel, a removed download)."""
        w, it.torrent_widget = it.torrent_widget, None
        row = self.rows.get(it.id)
        if w is not None and row is not None:
            try:
                row.add_extra(None, remove=w)
            except RuntimeError:                           # already deleted
                pass

    def _attach_torrent(self, it: Item, job, TP) -> None:
        """A running torrent download on its row: the progress card inside the row; its numbers move the Download
        bar; finished -> its video is the RAW's file and the row goes on (Convert waits for the button unless
        Automatic is ON); "nobody sharing" (stalled) only pauses it -- the card's Resume tries again; a failure stops
        the row red (Try again resumes the same download); Remove on the card stops the row. The row's video is kept
        in the app's folder under the job's id, so after a restart the download continues on a row again."""
        card = TP.TorrentCard(job)
        self.rows[it.id].add_extra(card)
        it.torrent_job, it.torrent_widget = job, card
        it.message = "Downloading the torrent"
        self._refresh(it)

        def keep() -> None:
            if job.id:
                fields = {k: getattr(it, k) for k in NV.ROW_FIELDS}
                from ..ui import background as BG
                BG.call(lambda: NV.keep_torrent_row(job.id, fields))

        def forget() -> None:
            if job.id:
                from ..ui import background as BG
                jid = job.id
                BG.call(lambda: NV.forget_torrent_row(jid))

        def progress(st: dict) -> None:
            if not getattr(job, "_mr_kept", False) and job.id:
                job._mr_kept = True                        # noqa: SLF001 - once the id is known
                keep()
            note = str(st.get("note") or "")
            if "renamed to" in note and getattr(job, "_mr_note", "") != note:
                job._mr_note = note                        # noqa: SLF001 - day 13: an old file renamed "(old)":
                self.toast(note, "note")                   # said once (the card inside the row says it too)
            if it.torrent_job is job and it.state == WORKING:
                self._torrent_progress(it, st)

        def failed(text: str) -> None:
            if it.torrent_job is not job:
                return
            if (job.status or {}).get("state") == "stalled":
                it.message = (text or NV.NO_PEERS) + " -- press Resume on the card to try again"
                self._step(it, "download", S_RUN, None, "nobody sharing")
                return
            self._fail(it, "download", text or "the torrent stopped")

        def finished(path: str) -> None:
            if it.torrent_job is not job:
                return
            forget()
            QTimer.singleShot(4000, lambda: self._drop_torrent(it) if it.torrent_widget is card else None)
            if path:
                self.torrent_finished(it, Path(path))
            else:
                self._fail(it, "download", "the torrent finished but holds no video file")

        def removed() -> None:
            if it.torrent_job is not job:
                return
            forget()
            it.torrent_job = None
            self._drop_torrent(it)
            if it.state == WORKING:
                it.state, it.failed_step, it.error = STOPPED, "download", "the download was removed"
                self._step(it, "download", S_WAIT, 0.0, "removed")
                self._refresh(it)
                self._order()
        job.progress.connect(progress)
        job.failed.connect(failed)
        job.finished.connect(finished)
        job.removed.connect(removed)

    def _torrent_progress(self, it: Item, st: dict) -> None:
        try:
            share = float(st.get("share", 0.0) or 0.0)
        except (TypeError, ValueError):
            share = 0.0
        self._worked = True
        if st.get("state") == "paused":
            it.message = "Paused -- press Resume on the card"
        else:
            it.message = " · ".join(x for x in (f"{st.get('percent', int(share * 100))} %", st.get("speed_text", ""),
                                                 f"{st.get('seeders', 0)} seeders", st.get("eta_text", "")) if x)
        self._step(it, "download", S_RUN, share * 0.98, "paused" if st.get("state") == "paused" else "downloading")

    def torrent_finished(self, it: Item, video: Path) -> None:
        """The torrent's video is downloaded: it is the RAW's file (placed into the project like a dropped file)."""
        it.raw_file = video
        it.raw_torrent = ""
        it.torrent_job = None
        self.queue(it, ("download",))

    def restore_torrents(self) -> None:
        """At the app's start (the main window calls it once): the torrent downloads that were not finished go on,
        each on a row again (its video -- competitor, channel, headline ... -- from the app's small torrent_rows.json;
        a download with no row kept becomes a row of its own, Just cuts unless a competitor is added). Nothing is
        started when there is no unfinished torrent (aria2c is not even started). Run 18: the rows kept when the app
        closed come back first (restore_rows); a torrent that goes on finds its own kept row."""
        from ..ui import background as BG
        try:
            self.restore_rows()
        except Exception:  # noqa: BLE001 - never a crash at the start
            pass

        def work():
            return NV.torrent_rows() if NV.unfinished_torrents() else None

        def got(rows) -> None:
            if rows is None:
                return
            try:
                from ..ui import torrent_panel as TP
            except Exception:  # noqa: BLE001 - not in this build
                return
            TP.restore_jobs(lambda jobs: self._restored(jobs, rows, TP))
        BG.call(work, got, lambda _e: None)

    def _restored(self, jobs: list, rows: dict, TP) -> None:
        for job in jobs:
            if any(i.torrent_job is not None and i.torrent_job.id == job.id for i in self.items):
                continue
            f = dict(rows.get(job.id) or {})
            comp_file = f.get("comp_file")
            # run 18: its own row kept when the app closed (stopped there by the close) goes on -- not a second row
            kept = next((i for i in self.items if i.torrent_job is None and i.raw_torrent and f.get("raw_torrent")
                         and i.raw_torrent == f.get("raw_torrent") and (i.competitor_url or "") ==
                         (f.get("competitor_url") or "") and i.state in (STOPPED, FAILED)), None)
            if kept is not None:
                kept.state, kept.started, kept.error, kept.failed_step = WORKING, datetime.now(), "", ""
                kept.name = kept.name or job.name or ""
                self._step(kept, "download", S_RUN, 0.0, "continues after the restart")
                job._mr_kept = True                         # noqa: SLF001 - already kept
                self._attach_torrent(kept, job, TP)
                continue
            it = Item(f.get("competitor_url") or "", raw_torrent=f.get("raw_torrent") or job.name or "torrent",
                      channel=f.get("channel") or "", title=f.get("title") or "", mode=f.get("mode") or J.FAST,
                      speed=float(f.get("speed") or 100.0), upload_title=f.get("upload_title") or "",
                      comp_file=Path(comp_file) if comp_file else None,
                      kind=f.get("kind") or (NV.FULL if (f.get("competitor_url") or comp_file) else NV.JUST_CUTS),
                      edit=bool(f.get("edit", True)))
            if f.get("added"):
                it.added = float(f["added"])
            it.name = job.name or ""
            it.state, it.started = WORKING, datetime.now()
            self.items.append(it)
            self.rows[it.id] = VideoRow(self, it)
            self._step(it, "download", S_RUN, 0.0, "continues after the restart")
            job._mr_kept = True                             # noqa: SLF001 - already kept
            self._attach_torrent(it, job, TP)
        if jobs:
            self._order(scroll_top=True)
            self._counts()
            self.toast(f"{len(jobs)} torrent download(s) continue ✓")

    @staticmethod
    def _torrent_dir() -> Path:
        """Where torrents are saved (the torrent part's Settings -> "Save torrents to"; this computer's default)."""
        try:
            from ..core import torrent as T
            return Path(T.default_dir())
        except Exception:  # noqa: BLE001 - that part not in this build
            v = NV.get_pref("torrent_dir", "")
            return Path(v) if v else Path(r"D:\Shared\Downloads\Torrents")

    # -- the work queue: one stage of one video at a time, in the order they were asked --
    def queue(self, it: Item, stages: tuple[str, ...], default_template: bool = False) -> None:
        it.state = QUEUED
        it.gate = ""
        it.error = ""
        self.work.append((it.id, tuple(stages), default_template))
        self._refresh(it)
        self._next()

    def _next(self) -> None:
        if self.current is not None:
            self._say_turns()                             # 7 Nov: a row added meanwhile says why it waits
            return
        for entry in list(self.work):
            item_id, stages, default = entry
            it = self._item(item_id)
            if it is None or it.state != QUEUED:
                self.work.remove(entry)
                continue
            if self._turn(it):                            # 7 Nov: one video at a time -- it waits its turn
                continue
            self.work.remove(entry)
            it.state = WORKING
            it.started = it.started or datetime.now()
            self._worked = True
            th = StageThread(it, stages, default)
            th.named.connect(self._named)
            if getattr(th, "moved", None) is not None:      # (day 13: a stage that renamed its project folder)
                th.moved.connect(self._moved_by_row)
            th.progress.connect(self._progress)
            th.done.connect(self._done)
            self.current = th
            self._step(it, self._display_step(it, stages[0]), S_RUN, 0.0, "starting")
            self._order()
            th.start()
            self._say_turns()
            return
        self._say_turns()
        self._counts()

    # -- 7 Nov, your call: ONE VIDEO AT A TIME --
    def _one_at_a_time(self) -> bool:
        """Settings -> "One video at a time" (on by itself); MOVIERECAPS_ONE_AT_A_TIME=0/1 wins (the tests)."""
        env = os.environ.get(ONE_ENV, "").strip()
        if env in ("0", "1"):
            return env == "1"
        s = getattr(self.ctx, "settings", None)
        if s is None:
            try:
                from ..core import settings as S0
                s = S0.load()
            except Exception:  # noqa: BLE001
                return True
        return bool(getattr(s, "one_at_a_time", True))

    def _in_making(self, o: Item) -> bool:
        """The video is still being made on this computer: a step of it runs or waits its turn, its piece is with
        Topaz (the edit waits for it), or its edit runs or waits in the started Match cuts queue. One that waits for
        YOU (a button, the headline, which is the RAW), is paused, stopped, failed or done: no."""
        if o.state in (QUEUED, WORKING):
            return True
        if o.state == GATED:
            return False                                  # (18 Nov: no gate waits for Topaz any more -- only for YOU)
        if o.state != SENT:
            return False
        j = o.job
        if j is None:
            return True                                   # on its way into the Match cuts queue
        if waits_for_pick(o):
            return False
        st = getattr(j, "state", None)
        if st == J.RUNNING:
            return True
        if st == J.READY:
            mc = (getattr(self.ctx, "pages", None) or {}).get("match_cuts")
            return bool(getattr(mc, "running", False))
        return False

    def _turn(self, it: Item) -> str:
        """Why the row's next step waits ('' = it goes now): with "One video at a time" on, a video added before it
        is still being made, or this computer runs another edit or Topaz. (Before 7 Nov the next video downloaded,
        converted and made its piece for Topaz while the edit of the one before ran: both went slower.)"""
        why = ""
        if self._one_at_a_time():
            key = (it.added, it.id)
            ahead = next((o for o in self.items if o is not it and (o.added, o.id) < key and self._in_making(o)),
                         None)
            if ahead is not None:
                name = (row_title(ahead) or ahead.name or "the video before it")[:60]
                why = f"Waiting for its turn: {name} is being made first (one video at a time)"
            else:
                mc = (getattr(self.ctx, "pages", None) or {}).get("match_cuts")
                busy = getattr(mc, "has_work", None)
                try:
                    if callable(busy) and busy():
                        why = "Waiting for its turn: an edit is running in the Match cuts queue (one video at a time)"
                except Exception:  # noqa: BLE001
                    pass
                if not why and self._topaz_here():
                    why = "Waiting for its turn: Topaz is enhancing on this computer (one video at a time)"
        if self._turn_why.get(it.id, "") != why:
            self._turn_why[it.id] = why
            self._refresh(it)
        return why

    def _topaz_here(self) -> bool:
        """Topaz is enhancing a piece on this computer right now (the Enhance page's worker)."""
        try:
            pg = (getattr(self.ctx, "pages", None) or {}).get("enhance")
            w = getattr(pg, "worker", None)
            return bool(w is not None and w.busy)
        except Exception:  # noqa: BLE001
            return False

    def _say_turns(self) -> None:
        """The other waiting rows say why they wait (the one that just started has nothing to say)."""
        waiting = {iid for iid, _s, _d in self.work}
        for it in self.items:
            if it.state == QUEUED and it.id in waiting:
                self._turn(it)
            elif self._turn_why.pop(it.id, ""):
                self._refresh(it)

    def _display_step(self, it: Item, stage: str) -> str:
        if stage == "template" and it.kind == NV.JUST_CUTS:
            return "cuts"
        return stage

    def _item(self, item_id: int) -> Item | None:
        return next((i for i in self.items if i.id == item_id), None)

    def _named(self, item_id: int, folder: str) -> None:
        it = self._item(item_id)
        if it is not None:
            it.project, it.name = Path(folder), Path(folder).name
            self._refresh(it)

    def _progress(self, item_id: int, role: str, share: float, text: str) -> None:
        it = self._item(item_id)
        if it is None or self.current is None or self.current.item.id != item_id:
            return
        if role in it.files:
            it.files[role] = [share, text]
        stage = self._display_step(it, self.current.stage or self.current.stages[0])
        roles = ("competitor", "raw") if (it.competitor_url or it.comp_file) and not it.roles else ("raw",)
        if it.roles:
            roles = tuple(it.roles)
        total = share
        if stage in ("download", "convert") and len(roles) == 2 and role in roles:
            total = (roles.index(role) + share) / 2.0
        it.message = f"{ROLE_NAMES.get(role, role)}: {text}"
        self._step(it, stage, S_RUN, total, text)

    def _step(self, it: Item, key: str, state: str, share: float | None = None, text: str | None = None) -> None:
        st = it.steps.setdefault(key, Step())
        changed = st.state != state
        st.state = state
        if share is not None:
            st.share = max(0.0, min(1.0, share))
        if text is not None:
            st.text = text
        if state in (S_DONE, S_NOTE):
            st.share = 1.0
            st.finished = datetime.now()
        self._refresh(it)
        if changed:
            self._save_rows()                                   # 30 Oct: every step change kept (a crash loses nothing)

    def _done(self, item_id: int, res: dict) -> None:
        th, self.current = self.current, None
        if th is not None:
            th.wait(2000)
        it = self._item(item_id)
        if it is not None:
            if "headline" in res:
                it.headline = res.get("headline") or ""
            if "video_headline" in res:
                it.video_headline = res.get("video_headline") or ""
            if "post_title" in res:
                it.post_title = res.get("post_title") or ""
            if res.get("rename"):
                it.rename_note = res["rename"]
            if res.get("ok"):
                for st in res.get("stages") or []:
                    key = self._display_step(it, st)
                    if st == "template" and it.kind == NV.FULL:
                        if res.get("template") == "default":
                            it.default_template = True
                            self._step(it, "template", S_NOTE, 1.0, "default template")
                        else:
                            self._step(it, "template", S_DONE, 1.0, "")
                    elif st == "template":
                        continue
                    elif st == "enhance":
                        self._enhance_said(it, res.get("enhance") or {})
                    else:
                        self._step(it, key, S_DONE, 1.0, "")
                if res.get("result"):
                    it.result = dict(res["result"])
                self.after(it, tuple(res.get("stages") or ()), res)
            else:
                stage = res.get("stage") or "download"
                if res.get("error") == "stopped by you":
                    it.state = STOPPED
                    it.error = "stopped by you"
                    it.failed_step = stage
                    self._step(it, self._display_step(it, stage), S_WAIT, None, "stopped")
                else:
                    self._fail(it, stage, res.get("error") or "failed")
                    if stage == "cuts" and isinstance(res.get("result"), dict):
                        self._learn_hook(it, res["result"])     # a Just cuts run that failed: problems_queue.md
                    from ..core import space
                    if space.is_space_error(it.error):         # day 13: no room -- the numbers, and Clean up
                        from ..ui import health
                        QTimer.singleShot(0, self, lambda e=it.error, n=it.name: health.offer_cleanup(
                            self.ctx, self, f"{n or 'New video'}: {e}"))
            self._refresh(it)
        from ..ui import health
        health.space_changed(self.ctx)                          # day 13: the strip's free space read again
        self._order()
        self._counts()
        self._save_rows()                                       # run 18: kept for the next start
        self._next()

    def _fail(self, it: Item, stage: str, error: str) -> None:
        it.state = FAILED
        it.error = NV.plain_error(error)
        it.failed_step = stage
        self._step(it, self._display_step(it, stage), S_FAIL, None, "failed")
        try:
            self.ctx.notify("New video: " + (it.name or "a video"), f"failed: {it.error}")
        except Exception:  # noqa: BLE001
            pass
        if it.project is None:                 # no project.json to keep it: History's own log (a small append)
            from ..core import history as H
            H.log_event(f"{stage.capitalize()} failed", it.raw_url or str(it.raw_file or it.raw_torrent or "")[:120],
                        it.error, H.FAIL, NV.one_line(it.title), it.channel,
                        inputs={"raw": it.raw_url or it.raw_torrent or (str(it.raw_file) if it.raw_file else ""),
                                "competitor": it.competitor_url or (str(it.comp_file) if it.comp_file else ""),
                                "headline": it.title, "upload_title": it.upload_title, "channel": it.channel,
                                "mode": it.mode, "speed": it.speed, "kind": it.kind, "step": stage})   # run 18
        self._order()

    # -- what comes after a step: wait for the button, or go on by itself (Automatic) --
    def after(self, it: Item, stages: tuple[str, ...], res: dict | None = None) -> None:
        last = stages[-1] if stages else ""
        auto = self.auto.isChecked()
        if last == "download":
            if auto:
                self.queue(it, ("convert",))
            else:
                self._gate(it, G_CONVERT)
        elif last == "convert" or last == "enhance":
            it.roles = ()
            if last == "convert" and it.enhance and (it.steps.get("enhance") or Step()).state == S_WAIT:
                self.queue(it, ("enhance",))              # run 20: the piece for the laptop first (it works on it
                return                                    #   while the row goes on: template, headline ...)
            if auto:
                self.proceed(it)
            else:
                self._gate(it, G_SEND)
        elif last == "template":
            self.send_to_edit(it, start=True)
        elif last == "cuts":
            self._finish(it, it.result or {"label": "PASS"})

    def _gate(self, it: Item, gate: str) -> None:
        it.state = GATED
        it.gate = gate
        self._refresh(it)
        self._order()

    def press(self, it: Item) -> None:
        """The row's big button: Convert, or Send to Match cuts / Make the cuts."""
        if it.gate == G_CONVERT:
            self.queue(it, ("convert",))
        elif it.gate == G_SEND:
            self.proceed(it)

    def proceed(self, it: Item) -> None:
        """After the conversion: Just cuts -> the cuts; the full edit -> the template (your headline; none: the
        default template with Automatic ON, else the row asks for the headline), then the edit."""
        it.gate = ""
        if it.kind == NV.JUST_CUTS:
            self.queue(it, ("cuts",))
            return
        if not it.channel:
            self._step(it, "template", S_SKIP, 0.0, "no channel: default frame")
            self.send_to_edit(it, start=True)
            return
        if (it.title or "").strip():
            self.queue(it, ("template",))
        elif self.auto.isChecked():
            self.queue(it, ("template",), default_template=True)
        else:
            self._step(it, "template", S_ASK, 0.0, "needs a headline")
            self._gate(it, G_HEADLINE)

    def make_template(self, it: Item, text: str) -> None:
        """"Make the template" on a row that waits for its headline."""
        text = NV.headline_text(text)
        if not text:
            self.toast("Type the headline first", "note")
            return
        it.title = text
        if it.project is not None:
            save_title(it.project, text)
            self._title_changed(it.project)             # day 13: renamed after it once the row is free
        self._step(it, "template", S_WAIT, 0.0, "")
        self.queue(it, ("template",))

    def change_headline(self, it: Item, text: str) -> bool:
        """Change headline: only template.png again, swapped into the edit (no new run) -- in the background."""
        text = NV.headline_text(text)
        if not text or it.project is None:
            self.toast("Type the headline first", "note")
            return False
        from ..core import flow
        from ..core import projects as PJ
        from ..ui import background as BG
        folder, ch = Path(it.project), it.channel

        def done(r) -> None:
            it.title = text
            it.default_template = False
            self._step(it, "template" if it.kind == NV.FULL else "cuts", S_DONE, 1.0, "")
            self.toast("New template made and swapped into the edit ✓")
            self._refresh(it)
            self._title_changed(folder)                 # day 13: the folder and files follow the title

        BG.call(lambda: flow.change_headline(PJ.load(folder), text, ch), done,
                lambda e: self.toast(f"The template could not be made: {NV.plain_error(e)}", "fail"), work=True)
        return True

    def add_competitor(self, it: Item, text: str) -> bool:
        """Add a competitor to a finished Just cuts row: the full run without downloading the RAW again."""
        from ..core import download as D
        k = NV.kind_of(text)
        if not k or k == NV.TORRENT:
            self.toast("Paste the competitor's link or its file's path", "note")
            return False
        if it.project is None:
            return False
        upd: dict = {}
        if k == NV.FILE:
            f = Path(NV._clean(text))                                      # noqa: SLF001
            if not f.is_file():
                self.toast(f"The file is not there: {f}", "fail")
                return False
            it.comp_file = f
            upd = {"source_file": str(f), "url": None}
        else:
            link = D.clean_link(text)
            p = D.link_problem(link)
            if p:
                self.toast(p, "fail")
                return False
            it.competitor_url = link
            from ..core.projects import link_id
            upd = {"url": link, "id": link_id(link)}
        folder = it.project

        def work() -> str:                                # project.json written off the window's thread
            try:
                from ..core import projects as PJ
                p = PJ.load(folder)
                p.update(competitor=upd, kind=NV.FULL)
                NV.keep_just_cuts(p)                      # its edit step is the full edit's from now on
                return ""
            except Exception as e:  # noqa: BLE001
                return NV.plain_error(e)

        def done(err: str) -> None:
            if err:
                self.toast(f"The project could not be changed: {err}", "fail")
                return
            if it not in self.items or it.kind == NV.FULL:
                return
            it.kind = NV.FULL
            it.result = {}
            it.default_template = False
            it.post_title = it.video_headline = None
            it.roles = ("competitor",)
            it.steps = {k2: Step() for k2, _ in it.step_list()}
            self.rows[it.id].refresh()
            self.queue(it, ("download",))
            self.toast("Competitor added -- the RAW is not downloaded again")

        off_thread(work, done, lambda e: self.toast(f"The project could not be changed: {NV.plain_error(e)}",
                                                    "fail"))
        return True

    def set_upload_title(self, it: Item, text: str) -> None:
        it.upload_title = " ".join((text or "").split())
        if it.project is not None:
            folder, text = it.project, it.upload_title

            def work() -> None:                           # project.json + title.txt: off the window's thread
                try:
                    from ..core import board
                    board.set_upload_title(folder, text)
                except Exception:  # noqa: BLE001
                    pass
            off_thread(work, lambda _r: self._title_changed(folder))     # day 13: the names follow the title
        if it.job is not None:
            it.job.upload_title = it.upload_title
        self.toast("YouTube title set ✓")

    def _title_changed(self, folder) -> None:
        from .match_cuts_tool import title_changed
        title_changed(self.ctx, folder)

    def send_to_edit(self, it: Item, start: bool = False, captions_only: bool = False) -> None:
        """The ready video into the Match cuts queue (its run folder: the project's 'edit'), started by itself.
        ``captions_only`` (21 Dec): the finished edit's own run folder goes on (marked as paused: the tool's --resume
        takes every finished step from its caches) -- only the missing captions are made again."""
        from ..core import flow
        from ..core import projects as PJ
        mc = self.ctx.pages.get("match_cuts") if hasattr(self.ctx, "pages") else None
        if mc is None:
            self._fail(it, "edit", "the Match cuts queue is not there")
            return
        if it.state == SENT and it.job is None:
            return                                        # being sent already (a second press)
        # project.json + title.txt written and read back (a network folder on the laptop): off the window's thread
        # (day 12 click-through: 60-140 ms here). SENT at once: "Turn off the PC" counts it as work meanwhile.
        it.state = SENT
        it.job = None
        self._step(it, "edit", S_RUN, 0.0, "going into the Match cuts queue")
        folder, channel, title, fast, speed = it.project, it.channel, it.title, it.mode == J.FAST, it.speed
        old_run = str((it.result or {}).get("run_dir") or "") if captions_only else ""

        def work():
            try:
                p = PJ.load(folder)
                p.update(channel=channel or None, title=title or None)
                save_title(p.folder, title)
                raw_name = (p.data.get("raw") or {}).get("file") if isinstance(p.data.get("raw"), dict) else None
                if raw_name and not flow.chosen_roles(p.data):
                    # the New video form's RAW field is your choice (day 12, section 4): a 30 s RAW for a 26 s Short
                    # runs instead of waiting amber in the queue (the conversion already made the longer one the RAW
                    # when the two links were in the wrong fields)
                    flow.set_roles(p.folder, raw_name, "form")
                    p = PJ.load(folder)
                job = flow.edit_job(p, fast, speed)
                if captions_only:
                    rd = Path(old_run or str(p.step("edit").get("run_dir") or ""))
                    if old_run and (rd / "1_edit.xml").is_file():
                        from ..core import pause as PZ
                        PZ.mark(rd, step="captions", plain="Try again: only the captions")
                        job.resume, job.run_dir = True, rd
                return job
            except Exception as e:  # noqa: BLE001 - said on the row in plain words
                return NV.plain_error(e)

        def done(job) -> None:
            if it.state != SENT or it.job is not None or it not in self.items:
                return                                    # removed or changed meanwhile
            if isinstance(job, str):
                self._fail(it, "edit", f"could not make the edit's job: {job}")
                return
            job.channel, job.title, job.headline = it.channel, it.title, it.headline
            job.upload_title = it.upload_title
            it.job = job
            self._step(it, "edit", S_RUN, 0.0, "in the Match cuts queue")
            mc.add_project_job(job, autostart=start)
            self._order()

        off_thread(work, done, lambda e: self._fail(it, "edit", f"could not make the edit's job: "
                                                               f"{NV.plain_error(e)}"))
        self._order()

    def _poll(self) -> None:
        """The edits in the Match cuts queue: their bars and results; and "Turn off the PC"."""
        for it in self.items:
            j = it.job
            if j is None or it.state != SENT:
                continue
            if j.state == J.RUNNING:
                self._step(it, "edit", S_RUN, float(j.percent or 0.0), j.progress or "")
                self._worked = True
            elif j.state in (J.DONE, J.STOPPED) and j.result:
                self._finish(it, dict(j.result))
            elif j.state == J.STOPPED:                   # stopped in the queue before it ran
                self._finish(it, {"label": "STOPPED"})
            elif waits_for_pick(it) != it.said_pick:     # the queue asks which is the RAW (or you picked):
                it.said_pick = waits_for_pick(it)        # said on the row
                self._refresh(it)
            self._order()
        self._enhance_poll()
        if self.current is None and self.work:
            self._next()                                  # 7 Nov: a row that waited its turn (one video at a time)
        self._check_shutdown()

    # -- run 20: the scene's piece enhanced on the laptop (core.enhance) --
    def _enhance_said(self, it: Item, rec: dict) -> None:
        """The piece's stage ended: sent (the step waits for the laptop) or skipped (why, on the row)."""
        if rec.get("state") == "sent":
            self._step(it, "enhance", S_RUN, 0.0, "with Topaz")
            self._enhance_wanted = 0.0
        elif rec.get("state") == "off":                   # 21 Nov: "No Topaz" pressed (kept over a new run)
            self._step(it, "enhance", S_NOTE, 1.0, NO_TOPAZ_TEXT)
        else:
            self._step(it, "enhance", S_NOTE, 1.0, AFTER_EDIT if rec.get("after_edit") else
                       f"not enhanced: {rec.get('why') or 'no piece'}")

    def _enhance_poll(self) -> None:
        """Every ENHANCE_POLL_S: the rows whose piece is with the laptop (or late) -- their state read from the
        Enhance folder in the background; an enhanced piece is checked and copied into the project there too."""
        now = time.monotonic()
        if getattr(self, "_enhance_busy", False) or now - getattr(self, "_enhance_wanted", 0.0) < ENHANCE_POLL_S:
            return
        # 21 Dec (the window never freezes): no project.json read here any more -- every row that may have a piece is
        # handed to the background, which reads project.json there (_with_topaz) and watches only those with Topaz
        running = [(it.id, it.project) for it in self.items if it.enhance and it.project is not None and
                   (it.steps.get("enhance") or Step()).state == S_RUN]
        maybe = [(it.id, it.project) for it in self.items if it.enhance and it.project is not None and
                 (it.steps.get("enhance") or Step()).state != S_RUN]
        from ..core.enhance import is_late
        late = [(it.id, it.project) for it in self.items if it.enhance and it.project is not None and
                (it.steps.get("enhance") or Step()).state == S_NOTE and not it.enhance_late and
                is_late((it.steps.get("enhance") or Step()).text)]          # (a late piece: its button)
        if not running and not maybe and not late:
            return
        self._enhance_busy, self._enhance_wanted = True, now

        def work():
            from ..core import enhance as E
            rows = running + [(iid, f) for iid, f in maybe if _with_topaz(f)]
            res = {iid: _not_sent(f) for iid, f in maybe}     # 21 Dec: a piece that could not be sent says why
            res.update({iid: E.watch(folder) for iid, folder in rows + late})
            return res

        def done(res) -> None:
            self._enhance_busy = False
            for iid, r in (res or {}).items():
                it = self._item(iid)
                if it is not None and r:
                    self._enhance_apply(it, r)

        def failed(_e) -> None:
            self._enhance_busy = False
        off_thread(work, done, failed)

    def _enhance_apply(self, it: Item, r: dict) -> None:
        st = (it.steps.get("enhance") or Step()).state
        what = r.get("state")
        after = (it.steps.get("enhance") or Step()).text == AFTER_EDIT      # 17 Nov: the piece was cut after the edit
        if what == "progress" and (st == S_RUN or (st == S_NOTE and after)):   # -- its row shows Topaz working too
            self._step(it, "enhance", S_RUN, float(r.get("share") or 0.0), r.get("text") or "waiting for Topaz")
            return
        if what == "late_ready":
            if not it.enhance_late:
                it.enhance_late = True
                self._refresh(it)
            return
        from ..core.enhance import is_late
        if st != S_RUN and what != "used" and not (what == "failed" and
                                                   (after or is_late((it.steps.get("enhance") or Step()).text))):
            return
        if what == "used":
            self._step(it, "enhance", S_DONE, 1.0, r.get("text") or "enhanced with Topaz")
            if r.get("swapped") and it.state == DONE and it.project is not None:
                self.toast(f"{it.name or 'The video'}: the edit plays the enhanced picture now ✓")
                fn = getattr(self.ctx, "project_done", None)       # (the laptop: its shared copy made again)
                if fn is not None:
                    try:
                        fn(type("J", (), {"project": it.project})())
                    except Exception:  # noqa: BLE001
                        pass
        elif what in ("failed", "late", "skipped"):
            self._step(it, "enhance", S_NOTE, 1.0, f"not enhanced: {r.get('why') or 'the laptop did not answer'}")
        else:
            return
        self._save_rows()

    def no_topaz(self, it: Item) -> None:
        """21 Nov (your job 4): "No Topaz" -- core.enhance.no_topaz in the background; the row says what happened."""
        if it.project is None:
            return
        folder = it.project

        def work():
            from ..core import enhance as E
            return E.no_topaz(folder)

        def done(r) -> None:
            r = r or {}
            if not r.get("ok"):
                self.toast(f"No Topaz: {r.get('why') or 'it could not be done'}", "warn")
                return
            self._step(it, "enhance", S_NOTE, 1.0, NO_TOPAZ_TEXT)
            it.enhance_late = False
            self.toast(f"{it.name or 'The video'}: {r.get('text') or NO_TOPAZ_TEXT}")
            self._save_rows()
            self._refresh(it)

        off_thread(work, done, lambda e: done({"ok": False, "why": NV.plain_error(e)}))

    def topaz_again(self, it: Item) -> None:
        """21 Nov: "Topaz again" -- the "No Topaz" undone (core.enhance.topaz_again)."""
        if it.project is None:
            return
        folder = it.project

        def work():
            from ..core import enhance as E
            return E.topaz_again(folder)

        def done(r) -> None:
            r = r or {}
            if not r.get("ok"):
                why = r.get("why") or "it could not be done"
                self.toast(f"Topaz again: {why}", "warn")
                if (it.steps.get("enhance") or Step()).state != S_DONE:      # (21 Dec: said on the row, not only in a
                    self._step(it, "enhance", S_NOTE, 1.0, f"not enhanced: {why}")               # toast that goes)
                    self._save_rows()
                    self._refresh(it)
                return
            from ..core.enhance import WITH_TOPAZ_TEXT
            sent = r.get("text") in ("sent to Topaz again", WITH_TOPAZ_TEXT)
            self._step(it, "enhance", S_RUN if sent else S_NOTE, 0.0 if sent else 1.0,
                       "with Topaz" if sent else AFTER_EDIT)
            if sent:
                self._enhance_wanted = 0.0
            self.toast(f"{it.name or 'The video'}: {r.get('text')}")
            self._save_rows()
            self._refresh(it)

        off_thread(work, done, lambda e: done({"ok": False, "why": NV.plain_error(e)}))

    def use_enhanced(self, it: Item) -> None:
        """"Use the enhanced piece": the laptop's piece came after the edit was made with the normal RAW -- it is
        checked and copied into the project, and the edit is made again with it."""
        if it.project is None:
            return
        folder = it.project
        self._step(it, "enhance", S_RUN, 0.0, "taking the enhanced piece")

        def work():
            from ..core import enhance as E
            from ..core import enhance_swap as ES
            r = E.use_late(folder)
            if r.get("ok"):                                # 7 Nov: the finished edit plays it -- no edit again
                sw = ES.swap_in(folder)
                r = dict(r, swapped=bool(sw.get("ok")), text=sw.get("text") or r.get("text"),
                         why=sw.get("why") or r.get("why"))
            return r

        def done(r) -> None:
            r = r or {}
            it.enhance_late = False
            if not r.get("ok"):
                self._step(it, "enhance", S_NOTE, 1.0, f"not enhanced: {r.get('why') or 'it could not be used'}")
                self.toast(f"The enhanced piece cannot be used: {r.get('why')}", "warn")
                return
            if "swapped" in r:                             # 7 Nov: swapped into the finished edit (or why not)
                self._step(it, "enhance", S_DONE if r["swapped"] else S_NOTE, 1.0,
                           r.get("text") if r["swapped"] else f"not swapped: {r.get('why')}")
                self.toast("The edit plays the enhanced picture now ✓" if r["swapped"] else
                           f"Not swapped: {r.get('why')}", "ok" if r["swapped"] else "warn")

        off_thread(work, done, lambda e: done({"ok": False, "why": NV.plain_error(e)}))

    def _finish(self, it: Item, res: dict) -> None:
        it.result = res
        lab = res.get("label", "FAIL")
        key = "cuts" if it.kind == NV.JUST_CUTS else "edit"
        if lab in ("PASS", "OK with a note"):
            it.state = DONE
            self._step(it, key, S_DONE if lab == "PASS" else S_NOTE, 1.0,
                        (f"{res.get('cuts')} cuts" if res.get("cuts") is not None else ""))
            self.toast("That's a wrap — edit made ✓" if it.kind == NV.FULL else "Cuts ready ✓")
            if it.kind == NV.JUST_CUTS:
                fn = getattr(self.ctx, "project_done", None)
                if fn is not None and it.project is not None:
                    try:
                        fn(type("J", (), {"project": it.project})())
                    except Exception:  # noqa: BLE001
                        pass
        elif lab == "STOPPED":
            it.state = STOPPED
            it.failed_step = key
            self._step(it, key, S_WAIT, None, "stopped")
        else:                             # day 13: a stop says why in plain words and what to do (reason_line)
            self._fail(it, key, res.get("reason_line") or (res.get("failures") or [lab])[0])
        if it.kind == NV.JUST_CUTS and lab != "STOPPED":
            self._learn_hook(it, res)
        self._refresh(it)
        self._order()
        self._save_rows()                                       # run 18: kept for the next start

    def _learn_hook(self, it: Item, res: dict) -> None:
        """A Just cuts run ended (the full edits end in the Match cuts queue, which calls the same hook): a FAIL or an
        OK with a note goes into problems_queue.md like every run; no "Waiting for your fix" card (no competitor:
        nothing to learn)."""
        try:
            from types import SimpleNamespace

            from .learn_tool import after_edit
            snap = SimpleNamespace(project=it.project, name=it.name, run_dir=res.get("run_dir"), raw=it.raw_file,
                                   competitor=None, channel=it.channel, title=it.title)
            after_edit(self.ctx, snap, dict(res), waiting_card=False)
        except Exception:  # noqa: BLE001 - the hook never breaks the row
            pass

    # -- the row's buttons --
    def retry(self, it: Item) -> None:
        """Try again: continues from the step that failed (the done ones are kept)."""
        if captions_redo(it):                            # 21 Dec: the edit is fine, only its captions are missing --
            self.send_to_edit(it, start=True, captions_only=True)       # the same run folder goes on (the finished
            return                                                      # steps from the caches): only the captions
        stage = it.failed_step or "download"
        it.error = ""
        it.result = {}
        if stage == "edit":
            self._step(it, "edit", S_WAIT, 0.0, "")
            self.send_to_edit(it, start=True)
            return
        if it.project is not None and stage in ("download", "convert"):
            try:
                from ..core import projects as PJ
                p = PJ.load(it.project)
                for s in ("download", "convert"):
                    if p.step(s).get("state") != PJ.DONE:
                        p.set_step(s, PJ.WAITING)
            except Exception:  # noqa: BLE001
                pass
        if stage == "download" and it.raw_torrent:
            self.start_torrent(it)
            return
        self._step(it, self._display_step(it, stage), S_WAIT, 0.0, "")
        self.queue(it, (stage,), default_template=it.default_template)

    # -- run 18 (task 4): History's "Try again" --
    def retry_project(self, folder, step: str = "") -> str:
        """History's Try again on a project's failure: its row here tries again from the step that failed (``step``;
        its own failed step when it has one); a project without a row here gets one (from its project.json: the
        links or files, channel, headline, YouTube title, mode and speed; the steps it finished kept). What happened,
        in plain words."""
        from .match_cuts_tool import same_folder
        mine = [i for i in self.items if i.project is not None and same_folder(i.project, folder)]
        it = next((i for i in mine if i.state in (FAILED, STOPPED)), None)
        if it is None and mine:
            return "it is on the New video list already, and not stopped"
        if it is None:
            it = self._item_of_project(Path(folder), step)
            if it is None:
                return "its project folder can't be read"
            self.items.append(it)
            self.rows[it.id] = VideoRow(self, it)
        if step and step in it.steps:
            it.failed_step = step
        self.retry(it)
        self._order(scroll_top=True)
        self._counts()
        return f"trying {it.name or 'it'} again from {it.failed_step or step or 'its first step'}"

    def _item_of_project(self, folder: Path, step: str) -> Item | None:
        """A New video row of a project (its project.json), stopped at ``step``."""
        from ..core import another_raw as AR
        from ..core import projects as PJ
        try:
            p = PJ.load(folder)
        except Exception:  # noqa: BLE001
            return None
        data = p.data
        k = AR.kept_from_project(folder)
        kind = NV.JUST_CUTS if str(data.get("kind") or "") == "just_cuts" else NV.FULL
        it = Item(k.competitor_url or "", raw_url=k.raw_url, raw_file=k.raw_file, channel=k.channel, title=k.title,
                  mode=k.mode if k.mode in (J.FAST, J.THOROUGH) else J.FAST, speed=float(k.speed or 100.0),
                  project=folder, name=folder.name, upload_title=k.upload_title, kind=kind,
                  raw_torrent=k.raw_torrent, comp_file=k.competitor_file)
        for key in it.steps:
            st = p.step("edit" if key == "cuts" else key)             # (Just cuts keeps its cuts as the edit step)
            state = str((st or {}).get("state") or "")
            it.steps[key] = Step(S_DONE if state == PJ.DONE else (S_FAIL if state == "failed" else S_WAIT),
                                 1.0 if state == PJ.DONE else 0.0, "failed" if state == "failed" else "", None)
        it.state, it.failed_step = FAILED, step or next((key for key in it.steps if it.steps[key].state == S_FAIL),
                                                          "download")
        it.error = str((p.step("edit" if it.failed_step == "cuts" else it.failed_step) or {}).get("error") or "")
        return it

    def retry_logged(self, inputs: dict) -> str:
        """History's Try again on a failure that never got a project folder (a broken link ...): the same video
        added again -- its RAW, competitor, channel, headline, YouTube title, mode and speed -- as if you pressed Add."""
        raw, comp = str(inputs.get("raw") or ""), str(inputs.get("competitor") or "")
        if not raw and not comp:
            return "nothing to try again: no link or file was kept"
        self.raw_file = None
        self.comp_file = None
        if raw and Path(raw).is_file():
            self._set_raw_file(Path(raw))
        else:
            self.raw.setText(raw)
        if comp and Path(comp).is_file():
            self.comp_file = Path(comp)
            self.comp.setText(str(self.comp_file))
        else:
            self.comp.setText(comp)
        ch = str(inputs.get("channel") or "")
        if ch:
            self._want_channel = ch
            if ch in self.ch.buttons:
                self.ch.set(ch)
        self.head.set_text(str(inputs.get("headline") or ""))
        self._head_ready()
        self.yt.setText(str(inputs.get("upload_title") or ""))
        if inputs.get("mode") in (J.FAST, J.THOROUGH):
            self.mode.set(inputs["mode"])
        self.speed.set("125" if abs(float(inputs.get("speed") or 100.0) - 125.0) < 1e-6 else "100")
        self._detect()
        it = self.add()
        return "added again" if it is not None else "the form is filled in: press Add"

    def stop_item(self, it: Item) -> None:
        w = it.torrent_widget
        if it.torrent_job is None and w is not None and hasattr(w, "cancel"):     # the torrent's file list: Cancel
            w.cancel()
            return
        mine = self.current is not None and self.current.item.id == it.id
        if it.torrent_job is not None and not mine:
            it.torrent_job.pause()                    # a torrent download: paused (Resume on its card goes on)
            it.message = "Paused -- press Resume on the card"
            self._refresh(it)
            return
        if self.current is not None and self.current.item.id == it.id:
            self.current.cancel.set()
            it.message = "stopping ..."
            self._refresh(it)

    def remove_item(self, it: Item) -> None:
        if it.state == WORKING:
            return
        self.items = [i for i in self.items if i.id != it.id]
        self.work = [w for w in self.work if w[0] != it.id]
        row = self.rows.pop(it.id, None)
        if row is not None:
            row.setParent(None)
            row.deleteLater()
        self._order()
        self._counts()
        self._save_rows()                                       # run 18: the kept list without it

    def _xml_path(self, it: Item) -> Path | None:
        rd = it.result.get("run_dir") if it.result else None
        if not rd and it.job is not None and getattr(it.job, "run_dir", None):
            rd = it.job.run_dir
        return Path(rd) / "1_edit.xml" if rd else None

    def xml_of(self, it: Item) -> Path | None:
        """The finished edit's 1_edit.xml, when it is there. Never a disk look on the window's thread (the row's
        refresh asks often and the run folder may be on the shared folder over the network): the first ask looks in
        the background and refreshes the row; the answer is remembered."""
        f = self._xml_path(it)
        if f is None:
            return None
        seen = getattr(self, "_xml_seen", None)
        if seen is None:
            seen = self._xml_seen = {}
        key = str(f)
        if key in seen:
            return f if seen[key] else None
        seen[key] = False                                   # asked once; "there" when the look says so

        def got(there) -> None:
            seen[key] = bool(there)
            if there:
                self._refresh(it)
        off_thread(f.is_file, got, lambda _e: seen.pop(key, None))
        return f if seen.get(key) else None                 # (a test's off_thread answers at once)

    def open_premiere(self, it: Item) -> None:
        xml = self._xml_path(it)
        if xml is None:
            self.toast("The edit's 1_edit.xml is not there", "fail")
            return
        from .match_cuts_tool import open_in_premiere

        def work():
            if not xml.is_file():
                from ..core import archive                # 7 Nov: the project is one zip now
                return archive.reveal_gone(xml.parent.parent) or "The edit's 1_edit.xml is not there"
            return open_in_premiere(xml)
        self.toast("Opening in Premiere…")
        off_thread(work, lambda r: self.toast(str(r)) if r else None,
                   lambda e: self.toast(f"Premiere: {e}", "fail"))

    # -- Automatic, turn off the PC --
    def _auto_toggled(self, on: bool) -> None:
        NV.set_automatic(on)
        self.toast("Automatic ON — every step runs by itself" if on else "Automatic OFF — it waits for your buttons",
                   "ok" if on else "note")
        if on:
            for it in list(self.items):                    # rows already waiting continue at once
                if it.state != GATED:
                    continue
                if it.gate == G_CONVERT:
                    self.queue(it, ("convert",))
                elif it.gate == G_SEND:
                    self.proceed(it)
                elif it.gate == G_HEADLINE:
                    self.queue(it, ("template",), default_template=True)

    def _offpc_toggled(self, on: bool) -> None:
        self._worked = on and self.anything_working()
        self.toast("The PC turns off when every video is done (60 s warning)" if on else "The PC stays on",
                   "note" if on else "ok")

    def anything_working(self) -> bool:
        """A download, a conversion or an edit running or queued to run by itself -- here or in any tab."""
        if self.current is not None or any(i.state in (QUEUED, WORKING) for i in self.items):
            return True
        if any(i.state == SENT for i in self.items):
            return True
        if any(_torrent_active(i.torrent_job) for i in self.items):
            return True
        from ..ui import background as BG
        if BG.working():                # publishing to the shared folder, Clean up, Change headline ... (work=True)
            return True
        pages = getattr(self.ctx, "pages", {}) or {}
        for k, p in pages.items():
            if p is self:
                continue
            try:
                if getattr(p, "busy", lambda: False)():
                    return True
            except Exception:  # noqa: BLE001
                continue
        mc = pages.get("match_cuts")
        if mc is not None and getattr(mc, "running", False):
            return True
        return False

    def _check_shutdown(self) -> None:
        if not self.offpc.isChecked():
            return
        if self.anything_working():
            self._worked = True
            stop = getattr(self.warning, "stop_for_work", None)
            if stop is not None and self.warning.isVisible():
                stop()                                  # work started again during the warning: not now
            return
        if not self._worked or (self.warning is not None and self.warning.isVisible()):
            return
        self._worked = False
        self.warning = self.shutdown_dialog(self)
        self.warning.rejected.connect(lambda: self.offpc.setChecked(False))
        sig = getattr(self.warning, "stopped_for_work", None)
        if sig is not None:
            sig.connect(self._stopped_for_work)
        self.warning.start()

    def _stopped_for_work(self) -> None:
        """The warning closed because work started again: a fresh 60 s warning once that work is done."""
        self._worked = True

    # -- what the rows show, their order --
    def now_text(self, it: Item) -> str:
        if it.state == FAILED:
            return f"Stopped at {it.failed_step or 'a step'}: {it.error}"
        if it.state == STOPPED:
            return "stopped by you -- Try again continues from that step"
        if it.gate == G_CONVERT:
            return "Downloaded — press Convert when you want"
        if it.gate == G_SEND:
            return ("Converted — press Make the cuts when you want" if it.kind == NV.JUST_CUTS else
                    "Converted — press Send to Match cuts when you want")
        if it.gate == G_HEADLINE:
            return "Waiting for the headline — download and convert are done"
        if it.state == DONE:
            lab = it.result.get("label", "")
            if it.kind == NV.JUST_CUTS:
                n = it.result.get("cuts")
                text = (f"Cut at {n} scene changes — open it in Premiere" if n is not None else
                        "Cuts ready — open it in Premiere")
            else:
                text = "Edit made — open it in Premiere" if lab == "PASS" else \
                    f"Edit made, with a note: {(it.result.get('notes') or [''])[0][:160]}"
            if it.default_template:
                text += " · default template used"
            enh = it.steps.get("enhance") if it.enhance else None
            if enh is not None and enh.state == S_RUN:     # 7 Nov: matched on the normal RAW, Topaz still at it
                return (text + " · Topaz is still enhancing it: the edit switches to the Topaz picture and its zip "
                               "to send is made when that is done")
            if enh is not None and enh.state in (S_DONE, S_NOTE) and enh.text:      # run 20: enhanced, or why not
                text += f" · {enh.text}"
            return text
        if it.state == SENT:
            if waits_for_pick(it):
                return ("Which one is the RAW? The two videos are about as long -- pick the RAW on its row in the "
                        "Match cuts tab, then the edit starts")
            return "The edit runs in the Match cuts queue" if it.job is not None and it.job.state == J.RUNNING else \
                "In the Match cuts queue — it starts when the queue gets to it"
        if it.state == QUEUED:
            return self._turn_why.get(it.id) or "waiting for the video before it"
        if it.state == WORKING:
            return it.message or "working"
        return ""

    def _refresh(self, it: Item) -> None:
        row = self.rows.get(it.id)
        if row is not None:
            row.refresh()

    def _order(self, scroll_top: bool = False) -> None:
        """The rows in the order shown -- the queue's rules: running on top, then waiting newest first, then finished
        with the one finished last on top (Item.order_time); they glide there. A new row scrolls the page to the top
        (the list's ``inserted``, as in the queue; ``scroll_top`` does it anyway)."""
        ordered = NV.order(self.items, added=lambda i: i.order_time())
        self.list.set_rows([self.rows[i.id] for i in ordered if i.id in self.rows])
        self._counts()                                    # "N video(s) · N running · N waiting for you" kept true
        if scroll_top:
            scroll_to_top(self)

    def _counts(self) -> None:
        n = len(self.items)
        busy = sum(1 for i in self.items if i.group() == NV.RUNNING)
        wait = sum(1 for i in self.items if i.state == GATED)
        bits = [f"{n} video(s)"] + ([f"{busy} running"] if busy else []) + ([f"{wait} waiting for you"] if wait else [])
        self.count.setText("  ·  ".join(bits) if n else "")
        self.empty.setVisible(not self.items)
        if self.done_count is not None:
            self.done_count.set(sum(1 for i in self.items if i.state == DONE and (i.result or {}).get(
                "label", "PASS") in ("PASS", "OK with a note", "Cuts ready")))

    # -- run 18 (task 4): the list stays when the app closes (core.rows_keep) --
    def closing(self) -> None:
        """The app closes: every row is kept, as it is (a step going now was stopped by the close: it comes back
        stopped at that step)."""
        self._save_rows()

    def _save_rows(self) -> None:
        if not getattr(self, "_rows_restored", False):
            return                                        # (the kept list is read first: never written over before)
        try:
            from ..core import rows_keep as RK
            RK.save_newvideo(self.items)
        except Exception:  # noqa: BLE001 - a convenience
            pass

    def restore_rows(self) -> int:
        """The rows as they were when the app closed (once, at the start, before the torrents): each with its inputs,
        steps, stop message and result -- so its buttons are there again. A step that was going comes back stopped
        at that step (Try again goes on from it); a row whose edit was in the Match cuts queue finds its queue row
        again (the same project), else it comes back stopped at the edit. How many came back."""
        if getattr(self, "_rows_restored", False):
            return 0
        self._rows_restored = True
        try:
            from ..core import rows_keep as RK
            saved = RK.load_newvideo()
        except Exception:  # noqa: BLE001
            return 0
        if not saved:
            return 0
        from .match_cuts_tool import same_folder
        mc = (getattr(self.ctx, "pages", None) or {}).get("match_cuts")
        names = {f for f in Item.__dataclass_fields__ if f not in ("id", "steps", "job", "torrent_job",
                                                                   "torrent_widget", "files")}
        n = 0
        for s in saved:
            kw = {k: v for k, v in s["kw"].items() if k in names}
            kw["competitor_url"] = kw.get("competitor_url") or ""
            try:
                it = Item(**kw)
            except TypeError:
                continue
            for k, v in s["steps"].items():
                if k in it.steps:
                    it.steps[k] = Step(v["state"] or S_WAIT, v["share"], v["text"], v["finished"])
            if it.state in (QUEUED, WORKING):            # stopped by the close, at the step that was going
                going = next((k for k, st in it.steps.items() if st.state == S_RUN), "") or it.failed_step or \
                    next((k for k, st in it.steps.items() if st.state not in (S_DONE, S_NOTE, S_SKIP)), "download")
                it.state, it.error, it.failed_step, it.message = STOPPED, RK.CLOSED_WHILE_WORKING, going, ""
                if going in it.steps:
                    it.steps[going] = Step(S_WAIT, 0.0, "stopped", None)
            elif it.state == SENT:                        # its edit in the queue: the same project's row there
                job = None
                if mc is not None and it.project is not None:
                    want = s.get("job_run_dir")
                    cands = [j for j in getattr(mc, "jobs", []) if j.project is not None
                             and same_folder(j.project, it.project)]
                    job = next((j for j in cands if want and j.run_dir is not None and str(j.run_dir) == want),
                               None) or (cands[-1] if cands else None)
                if job is not None:
                    it.job = job
                else:
                    it.state, it.error, it.failed_step = STOPPED, RK.CLOSED_WHILE_WORKING, "edit"
                    if "edit" in it.steps:
                        it.steps["edit"] = Step(S_WAIT, 0.0, "stopped", None)
            _topaz_from_project(it)                      # 21 Dec: project.json says how its Topaz stands
            self.items.append(it)
            self.rows[it.id] = VideoRow(self, it)
            n += 1
        if n:
            self._order()
            self._counts()
        return n

    def busy(self) -> bool:
        return self.current is not None

    def stop(self) -> None:
        if self.current is not None:
            self.current.cancel.set()

    # -- day 13: a project renamed after its title (core.renames) --
    def uses_folder(self, folder) -> str:
        """Why a project folder must not be renamed now: a row's step runs or waits to run in it, or it is on its way
        into the Match cuts queue ('' when none). Asked from a worker thread (it only reads the rows)."""
        from .match_cuts_tool import same_folder
        cur = self.current.item if self.current is not None else None
        for it in list(self.items):
            if it.project is None or not same_folder(it.project, folder):
                continue
            if it.renaming and it.renaming == threading.get_ident():
                continue                                  # (this row's own stage asks: it renames it itself)
            if it is cur or it.state in (QUEUED, WORKING) or (it.state == SENT and it.job is None):
                return "a New video row is working on it"
        return ""

    def _moved_by_row(self, old: str, new: str) -> None:
        """A row's stage renamed its project folder: every page follows (the window's project_moved)."""
        fn = getattr(self.ctx, "project_moved", None)
        if callable(fn):
            try:
                fn(Path(old), Path(new))
            except Exception:  # noqa: BLE001
                pass

    def moved(self, old, new) -> None:
        """A project folder was renamed: its rows point at the new place."""
        from .match_cuts_tool import rebased
        for it in self.items:
            nv = rebased(it.project, Path(old), Path(new))
            if nv is None:
                continue
            it.project = Path(nv)
            if it.name == Path(old).name:
                it.name = Path(new).name
            for attr in ("raw_file", "comp_file"):
                f = rebased(getattr(it, attr, None), Path(old), Path(new))
                if f is not None:
                    setattr(it, attr, Path(f))
            if it.id in self.rows:
                self._refresh(it)


class DownloadTool(Tool):
    key = "download"
    title = "Download"

    def page(self, ctx) -> QWidget:
        return DownloadPage(ctx)
