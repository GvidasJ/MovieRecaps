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
| 3 | build the edit inside Premiere (clips, framing, frame, watermark, sound) | done for the picture and sound, tested |
| 4 | captions as styled text in Premiere | in progress |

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
