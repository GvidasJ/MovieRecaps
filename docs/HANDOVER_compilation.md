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
  fps; Atlanta S03E08, Scrubs S02E12, The Office "Search Committee"; in `D:\hc	estcomp`): split into exactly the
  3 parts it was made of (part ends on frames 204 and 408 = 8.5 s and 17.0 s, exact), headline read, all 3 movie
  files found on this PC.
