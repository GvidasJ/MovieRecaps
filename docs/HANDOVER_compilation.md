# Report -- 4 Dec 2026: Compilation + "Build in Premiere directly" (Claude Code on the PC)

For Gvidas. Written while I work: every step is added when it is done. The short part first.

## What you must know first

- **Premiere version on this PC: Adobe Premiere Pro 2024, version 24.0.0** (`D:\Adobe\Adobe Premiere Pro 2024`).
  Your friend needs **Premiere Pro 2024 (24.0) or newer** to open the projects.
- **The 4 test movies are NOT on this PC** (Whiplash, 12 Years a Slave, Forrest Gump, Fences: I searched every
  video file on C: and D:). I did not download them (your rule). See "Testing" below for what I did instead.

## Steps

| # | step | state |
|---|---|---|
| 1 | find how your commentary setup controls Premiere | done |
| 2 | a bridge into Premiere that starts by itself | done, tested in Premiere 24.0 |
| 3 | build the edit inside Premiere (clips, framing, frame, watermark, sound) | done, tested |
| 4 | captions as styled text in Premiere (your POPW style) | done, tested |
| 5 | "Build in Premiere directly" in the queue, the zip, "unzip on another computer" test | done, tested with the real Topaz |
| 6 | Compilation: split the Short, read titles, find the movies | done, tested on the Oscars Short and a test compilation |
| 7 | Compilation: each part edited, joined into one timeline, checker | in progress |

## Step 1 -- how your commentary setup does it

It is `D:\_video_creation` (its own Claude Code project). It does **not** import XML and does not use After Effects
for the cut. A small panel inside Premiere ("GJ SFX + Overlays", a CEP extension) watches a folder; Claude writes a
script file (ExtendScript, `.jsx`) and a "job" file there, the panel runs the script inside Premiere and writes the
answer back. The scripts import the files, place every clip with `overwriteClip`, set the framing, save. The
captions are written into the saved project file as text graphics copied from one of your own styled captions
(`prproj_caps_build.py`). Its panel must be opened by hand (Window > Extensions) -- that is the one thing I changed.

## Step 2 -- the MovieRecaps bridge

- The same way, but our own panel (`assets\premiere\cep\com.movierecaps.bridge`) is **invisible and starts by itself
  when Premiere starts**. Nothing to open, nothing to click: the queue can build one project after another.
- The app copies it into `%APPDATA%\Adobe\CEP\extensions` and turns on the switch Premiere needs for it (the same
  switch your commentary panel already uses). The same code works on the laptop.
- Tested: Premiere closed -> the app starts it with a project -> the bridge answers after 19 s ("24.0.0").
- A message box that Premiere shows during a job (for example "File Import Failure") would stop everything: the app
  now closes it after 3 s and writes its title into the log.

## Step 3 -- the edit built inside Premiere

The app reads the edit from the run's own `1_edit.xml` (every flow writes it; after Topaz it plays the enhanced
picture) and Premiere builds it clip by clip -- **no XML import**:
the media into a bin, a 1080x1920 **60 fps** sequence, every clip on its exact frame, the framing (scale, position,
rotation), the frame PNG, the watermark (75 %, **Overlay**), the sound with its level, then save.

Test (a copy of "The Best Business Idea In Key and Peele (2)", 118 clips): built in **18 s**; every clip read back
from Premiere is on the same start, end and source frame as the edit (0 differences); position 426.0 / 1120.2 px,
scale 135.26 % (the same as the edit's own note); watermark Overlay 75 %. The saved project keeps the media as
**relative paths** (`.\extras\media\...`).

Things I found on the way (fixed): a relative file path made Premiere show "File Import Failure"; placing a picture
with "video only" in/out points put the clip at the wrong time (now "all", then the clip's own in point is set to the
exact tick).

## Step 4 -- captions as real Premiere text, in your style

- Premiere 2024's scripting cannot make a text graphic. So I did it the way your commentary setup does
  (`prproj_caps_build.py`): one styled caption of yours is copied for every caption (new ids, its words, its times)
  onto an empty track of the saved project -- while Premiere has it closed. The donor is your POPW caption from
  `reference\popw_reference.prproj` (font, size, colour, outline, position, the pop) -- the style the app's own
  "restyle" gives. Then **Premiere opens the project again and every caption is read back**: a project Premiere
  would call damaged never leaves the app.
- Test: 92 captions, all on V4 at their frames, the project opened with no message; Premiere's own render shows them
  in the POPW style (white bold, black outline, centred).

## Step 5 -- in the queue, the zip, another computer

- **Settings -> Build in Premiere directly** (On by default). When a video's zip is made (after Topaz is swapped
  in), the app first lets Premiere build `<title>.prproj` in the edit folder (about 15-30 s), opens it again and
  checks it: one sequence 1080x1920 60 fps, every clip on its frames, every caption there, no media offline. Only a
  project that passed is named in "HOW TO OPEN" ("Double-click edit\<title>.prproj ... 1_edit.xml is only a
  backup"). If Premiere is not installed or anything fails, the zip is made as before (the reason is in
  project.json -> "premiere").
- If Premiere was closed, the app opens it for the build and closes it again after (it would keep the files locked,
  and the clean-up could not turn the folder into its zip). If YOU have Premiere open with your own project, the app
  builds next to it and leaves Premiere and your project open.
- A `.prproj` the app did not build (your own, saved by you) is never touched.
- **A real video end to end** (copy of "The Funniest Misread In Its Always Sunny", DVD RAW, in `D:\hc\e2e_dvd`):
  edit PASS (190 s) -> real Topaz (157 s) -> "5 of 5 V1 clips play it" -> Premiere project built and checked in
  16 s (12 clips, 24 captions) -> zip 327 MB with the `.prproj` inside.
- **Unzipped on "another computer"**: unzipped into `D:\hc_unzip_test`, the original folder moved away (so the old
  paths really do not exist, like on your friend's PC), Premiere closed, the `.prproj` opened the way a double-click
  opens it: **no "Link Media" window, 0 files offline**, every clip points into the unzipped folder, V1 plays
  `raw_enhanced.mp4` (Topaz), 24 captions on V4. Premiere rendered it: Topaz picture, frame, headline, watermark,
  captions all there. (Premiere finds the files through the relative paths only when the old paths are gone -- on
  this PC an unzipped copy may still point at the original folder while it exists; that is fine.)
- Found and fixed on the way: Premiere's render ("exportAsMediaDirect") works only with `\` in its paths ("Unknown
  Error" with `/`); my message-closer closed Premiere's export window ("User has cancelled the export") -- it now
  leaves export and popup windows alone.

## Step 6 -- Compilation: the Short split into its parts

- **The 4 movies of the test Short are not on this PC.** I made an index of every video file on C: and D: (3056
  files over 50 MB): no Whiplash, 12 Years a Slave, Forrest Gump or Fences. The app never downloads movies.
- The test Short ("Scenes That Won Actors Their Oscars", 2160x3840, 24 fps, 43 s) is split by the app in 21 s:
  the picture band (y 1016-2864), 16 shots, the headline "Scenes that won actors their Oscars" (read by OCR), and
  **4 parts by the title under the picture**: Whiplash (frames 0-245), 12 Years a Slave (246-525), Forrest Gump
  (526-748), Fences (749-1018). Each part says **"need the movie file: <title>"**.
- **Movie files you must give the app for the Oscars Short:** Whiplash (2014), 12 Years a Slave (2013), Forrest
  Gump (1994), Fences (2016) -- any file whose name holds the title's words (e.g. `Forrest.Gump.1994.1080p...mkv`).
- **A test compilation made from your RAWs** (`tools\compilation_test\make_test_compilation.py`, the Oscars
  layout: black canvas, headline, picture band, captions of the real dialogue, title under the picture; 26 s, 24
  fps; Atlanta S03E08, Scrubs S02E12, The Office "Search Committee"; in `D:\hc\testcomp`): split into exactly the
  3 parts it was made of (part ends on frames 204 and 408 = 8.5 s and 17.0 s, exact), headline read, all 3 movie
  files found on this PC.

## Step 7 -- Compilation: parts edited, joined, built, zipped, checked

**How it works now (the new page "Compilation", on the Match cuts tab next to Queue and Learn):** paste Shorts
links (one per line), press Add. One after another: download -> split into parts -> find each movie on this PC ->
every part becomes a normal project of the app inside the compilation's folder (`parts\NN <title>`; competitor =
that part, cut on its exact frames; RAW = the movie, a hard link, no copy) -> each part's edit (60 fps, the same
matching as your single-RAW videos) -> Topaz once per part (the app's own Topaz worker, PC or laptop) -> the swap ->
the parts joined into one timeline -> the Premiere project -> the zip. A missing movie: the part shows **"need the
movie file: <title>"** in red with a button **"Add the movie file..."**; the compilation goes on when you give it.

The joined timeline: V1 the pictures, V2 the frame (the Short's own black canvas with a hole for the picture), then
the headline, the titles and the captions on their own tracks; A1 the sound.
- **Headline and titles** are taken from the Short itself (white letters on its black background -> a transparent
  picture): the same letters, size, colour and place, to the pixel.
- **Captions**: the words and times come from each part's edit; their LOOK is measured on the competitor: every
  condensed / caption font on this PC is drawn with the same words and the best match wins, then its size, outline
  and place. Test: it found the right font (Oswald Medium) and the exact size (58) by itself. The text keeps the
  competitor's own punctuation and capitals (read from its frame). In a compilation the captions are pictures in the
  competitor's look, not your POPW Premiere text (that would not be 1:1).

**The checker** (`core\compilation_check.py`): Premiere renders the built project; every competitor frame is compared
with the copy's frame at the same moment: the picture (same source frame, not the frame before / after), every cut
on the same frame, the headline and title areas (pixel difference), the captions (on / off on the same frame +-1,
letters overlapping), the sound (offset and likeness).

**First full test** (the test compilation, real Topaz, `D:\hc\cmp1`): all 3 part edits PASS (155-190 s each), real
Topaz on all 3 parts (7-14 min each), joined, Premiere project built, zip 891 MB. The checker: headline PASS
(difference 0.38 of 255), titles PASS (0.10); the PICTURE did not pass -- it found the cause: my split measured the
picture band 4 % too tall (the titles under it change from part to part and counted as "moving picture"), and the
edit enlarges every clip to cover its frame's hole -> every clip 4 % too big. Fixed (the band is now exact: 508-1432,
as made). Also fixed: two captions overlapping on one track (Premiere cut one short).

Found on the way, important for you: **`work\cache` points to `D:\mr_cache`, and that folder was gone** (deleted to
free space?). Every edit on this PC stopped at once ("Cannot create a file when that file already exists"). I made
the empty folder again and the app now makes it again by itself.

**Second and third full runs** (`D:\hc\cmp2`, `D:\hc\cmp3`, real Topaz each time, about 45 minutes each):
- Found and fixed: the test Short's picture starts 0.062 s after its sound (normal for mp4). Cutting a part "by frame
  number at 24 fps" shifted it 2 frames, and its sound was cut from 0 s: every part 2 frames late, sound 140 ms off.
  Parts are now cut and read by their decoded frame number, the sound from the picture's own start (checked: the
  part's frame k is exactly the Short's frame first+k, all along).
- Run 3, checker: **headline PASS** (difference 0.38 of 255), **titles PASS** (0.09), the caption font and size
  found right (Oswald Medium 58), **cuts: 6 of 8 on the very same frame** (203, 212, 299, 333, 502, 621).
- **Not the same yet** (the checker says FAIL, and why):
  1. **Atlanta's first shot** (a very dark scene, frames 0-106): the copy shows another picture. The matcher found
     no anchor in the first second of that dark shot (its log: the first anchor at frame 30) and the shot was
     placed wrong. Dark scenes are a known weak spot of the picture search; the single-RAW flow would have
     marked it the same way.
  2. **One part border 2 frames early** (the copy changes to The Office at frame 405, the competitor at 407) and
     **two extra cuts inside the Office part** (434, 466): part of that part plays another moment of the episode.
  3. Because of 1 and 2: the sound check (100 ms, likeness 0.64) and the caption check (captions over a wrong
     picture read differently) fail too; on the parts that are right the captions sit on the same frames.
  4. The caption OUTLINE is measured 6 px where the test video used 4 (ffmpeg's and Premiere's outlines are drawn
     differently); the letters themselves overlap the competitor's well.
- The Premiere project of the compilation was built and checked (40 clips: 3 parts, frame, headline, titles, 21
  captions; no message) and the zip made (892 MB).

## Tests

- All app tests: **1556 passed, 14 skipped** (full suite, GPU hidden, after all of today's changes). New:
  `test_ppro_build_4dec.py` (6), `test_compilation_4dec.py` (8). Two old tests were out of date and are updated
  (`test_tabs.py`: the new Compilation page; `test_uploads.py`: LeoKnowsYou replaced LouLaughs on 26 Nov).
- The match_cuts tool was not changed today.

## What you must do

1. **PC:** nothing to install. Open the app as always (it uses the new code from its next start). The first time
   it builds a Premiere project, Premiere opens by itself for about a minute and closes again. If Premiere is
   already open when it builds, close Premiere once and open it again (the bridge is loaded when Premiere starts).
2. **Laptop:** close the app, `git pull` in the MovieRecaps folder, open the app. The bridge installs itself into
   Premiere the first time. The laptop needs Premiere Pro 2024 (24.0) or newer too.
3. **Your friend:** Premiere Pro 2024 (24.0) or newer. Unzip, double-click `edit\<title>.prproj`. Nothing to relink.
4. **For the Oscars Short:** give the app the 4 movie files (Compilation page -> each red row -> "Add the movie
   file..."): Whiplash, 12 Years a Slave, Forrest Gump, Fences.
5. Do not want the Premiere project? Settings -> Build in Premiere directly -> Off (the zip is then as before).

## Space (nothing of yours deleted; all of this is mine and can go)

| folder | size | what |
|---|---|---|
| `D:\hc\cmp1`, `cmp2`, `cmp3`, `cmp4` | 2.7 GB each | the test compilation's 4 full runs (parts, Topaz, zips) |
| `D:\hc\ptall`, `ptall2`, `pt2`, `pt3`, `ptmc*` | about 13 GB | the tests' temporary folders |
| `D:\hc\work_dvd` | 2.3 GB | the caches of the DVD end-to-end run |
| `D:\hc\e2e_dvd`, `D:\hc_unzip_test` | 0.9 + 0.9 GB | the DVD end-to-end run and its unzipped copy |
| `D:\hc\bi2`, `bi2.zip`, `_old_c` | 1.8 GB | the copy of "Business Idea (2)" used for the first Premiere builds |
| `D:\hc\src`, `testcomp`, `oscars`, `oscars_q` | 0.5 GB | test inputs (the Oscars Short, the test compilation) |
| `work\hc` | 59 MB | my scripts (comp_run.py, comp_finish.py, friend_open.py ...) |

Free now: C: 50 GB, D: 862 GB. `D:\mr_cache` (the tool's cache, made again today) fills up again by itself.

## For the next Claude session

- New: `core\ppro_bridge.py` (the bridge: `install`, `ensure_running`, `run`, `MESSAGES`), `core\ppro_build.py`
  (`plan` from 1_edit.xml, `build`, `ensure_project` = the queue step, `render`, `project_op`, `quit_premiere`),
  `core\ppro_captions.py` (styled captions into a saved .prproj), `core\ppro_dialogs.py`; the scripts Premiere runs:
  `assets\premiere\jsx\*.jsx`; the extension: `assets\premiere\cep\com.movierecaps.bridge`.
- Compilation: `core\compilation.py` (analyze, find_movie), `core\compilation_parts.py` (parts, edit_part, join,
  finish, run), `core\compilation_text.py` (headline / titles from the Short, the caption look),
  `core\compilation_check.py` (the checker), `tools\compilation_tool.py` (the page);
  `tools\compilation_test\make_test_compilation.py` makes the test compilation; `work\hc\comp_run.py` +
  `comp_finish.py` run one end to end (isolated settings / Enhance folder).
- match_cuts: `pipeline.known_box` -- `<competitor>.box.json` gives the layout stage a known picture area.
- Premiere traps found today: `exportAsMediaDirect` and `encodeSequence` need `\` paths; the bridge must not close
  export windows; `projectItem.setInPoint(t, 1)` (video only) places the clip at its in point -- use 4; Premiere keeps
  media files open after `closeDocument` (quit it to free them); it uses the relative paths only when the absolute
  ones are gone.
