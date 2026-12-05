# Report -- 5 Dec 2026: the laptop's Compilation test fixed, and the Short made again on the PC

For Gvidas. The short part first, the details after it. (The 4 Dec report is further down, unchanged.)

## The short part

- **All 6 problems of the laptop's test are fixed** (each: what was wrong and what I changed is in the table below).
- **The Short was made again from the Compilation page on this PC**, a fresh folder, end to end: split into its **4
  parts** (Elf too), the 3 movies found in `D:\Shared\Movies`, 3 edits **PASS**, **the PC's own Topaz** on the 3
  parts (8 minutes, one small piece each), the Premiere project built and checked, the zip made.
- **Elf is not on this PC** (searched on every drive). Its part waits for the file: the row says "need the movie file:
  Elf" with the button **"Add the movie file..."**. The other parts finished anyway; Elf's 4.9 s are empty in the
  timeline until you add the file -- then the compilation is made again by itself (Elf edited, Topaz, joined, zipped).
- **The finished zip: `D:\Shared\Projects\2026-12-05_Compilation h4n_-7_7Pqs.zip` (575 MB, under 1 GB)**. Inside:
  `edit\2026-12-05_Compilation h4n_-7_7Pqs_edit.prproj` (double-click it) and `HOW TO OPEN.txt`.
- **The checker does NOT pass yet** -- what is the same, what is not, and why, is in "The checker" below. In short:
  the headline and the titles pass; the pictures match at 0.96 (The Mask), 0.87 (Batman), 0.84 (F&F); the captions
  overlap 81 %. What still differs are things the Short did that the app cannot copy: an old-film scratch texture over
  each part's end, and its sound is not the movies' sound (a mix of its own). Its brightening (colour grade), its
  slight stretching of pictures and its moving crop ARE copied now.

## What you must do

1. **Laptop:** close the app, `git pull`, open the app. The Compilation page shows its rows with their parts again.
2. **For Elf:** Compilation page -> the row "Actors Who Refused..." -> part 4 "Elf" -> **Add the movie file...**
   (any file with "Elf" in its name). Everything else goes by itself.
3. Nothing else. Compilations are now made in **"Save projects to"** when that folder is on the computer itself (the
   PC: `D:\Shared\Projects`); see "Also found" for why.

## What was wrong, what I changed

| # | your problem | what was wrong | what I changed |
|---|---|---|---|
| 1 | an empty row on the Compilation page, also after a restart | the row is a "card" that already has its own layout; the code put a SECOND layout on it, which Qt silently refuses -- the title, the parts and the buttons were never shown | everything goes into the card's own layout; the parts are rebuilt as one block each time; a new **Go on** button; the row's last words are saved in `compilation.json` and shown again after a restart; a folder still waiting to be downloaded comes back too |
| 2 | Elf was joined to The Mask | OCR read nothing under Elf's picture (one short italic word on a 2160 px wide strip), and a shot without a title was joined to the part before. Also found: **this Short changes its title 24 frames AFTER the picture changes movie** (The Mask's first 24 frames still say "The Fast and the Furious") | a new part starts where the title's LETTERS change (their pixels, whatever OCR reads), and it starts at the picture's own last cut before that (the picture changing source). OCR reads the title again on the letters' own box when the whole strip reads nothing ("Elf" is read now). Result: Batman 0-5.33 s, F&F 5.33-10.10, The Mask 10.10-17.03, **Elf 17.03-21.93** |
| 3 | mini cuts joined; a freeze "to redo by hand" | the parts were edited with your normal rules: cuts of a few frames joined into the clip before, pauses cut out, "keep the previous framing under 250 px", continuous pieces joined, every clip at 100 % speed, "B-roll follows the audio", a freeze "played on" as moving picture -- and Premiere's build cannot set a clip's speed at all | a part is edited **1:1**: no mini cuts (`--min-clip 0`), no pause cut (`--keep-silence`), every clip its own framing (`--min-move 0`), the mirror kept, a repeated moment kept, the competitor's freezes and cutaways kept (`--audio-lines`, no B-roll replacing), **the competitor's own clip speeds** (new switch), no joining of pieces. **A freeze becomes a still of its exact frame** on the timeline, and **a slowed / sped-up clip is written into its own clip** with exactly the frames the Short shows (Batman has one at 50 %: it showed black before). Batman now has **9 picture clips** (5 moving + 4 freezes, the laptop's had 3) -- nothing left to do by hand |
| 4 | Topaz pieces sent twice; "_all" thrown away, bigger "_all2" | three senders for one part: the edit's own end, the compilation's script, and the app's 5-minute sweep (it sends a piece for every finished edit whose piece is "skipped"); whoever came second made a new piece and removed the first | **one run per compilation** (a lock file with a heartbeat: a second run, from the page or a script, says "another run works on this compilation" and stops); **one piece per part** (a send lock per project; never a second piece while the first is alive); the app's sweep leaves compilation parts alone; the part's own edit no longer sends. The piece is **only what the part plays, 1 s around it** (Batman: 7.4 s / 6.5 MB -- the laptop's was 25.6 s / 33 MB) |
| 5 | the computer's own Topaz, also from the page | parts were marked "for the PC" even on the laptop, and the PC's Topaz worker is OFF by default (only the laptop enhances) -- so nothing enhanced them | each compilation has **its own Topaz folder** (`<compilation>\topaz`: nobody else's worker looks there, no name clash with `D:\Shared\Enhance`) and **the compilation's run enhances its pieces itself, on the computer it runs on**, one part after another, then takes them back and swaps them in. The same from the page and from a script. On this PC: 3 parts in 8 minutes |
| 6 | Batman kept the whole movie | a piece's start must make every clip's shift a whole number on ITS scale; for a 60 fps clip of a 23.976 fps movie that is a multiple of 400 frames -- the old code did not count the clip's scale, failed, and kept the whole 1.6 GB movie | the step counts the clip's scale; for a compilation part, when no keyframe fits, the piece is **cut on its exact frame and encoded again** (CRF 12) and checked frame by frame against the movie as before. Batman: **2867 MB -> 61 MB**; F&F 86 MB; The Mask 70 MB |

### Also found and fixed on the way

- **The zip was never made on this PC**: the page made compilations in `input\downloads` (on C:), and since day 17 no
  zip is made on C:. Compilations are now made in "Save projects to" when that folder is on this computer
  (`D:\Shared\Projects`: the movies' drive, so every part's movie is a hard link, not a 1.6 GB copy); a compilation's
  zip is made on any drive (on the laptop too).
- `frame_rgb` (one frame of the Short) gave the NEXT frame -- headline, titles and captions were read one frame late.
- Yesterday's caption code (`competitor_captions`) was called but had never been committed: on the laptop the
  compilation silently fell back to the parts' own captions. Committed.
- **Every text on the picture is now cut out of the Short itself**: the captions AND the name card at the end of every
  part ("Keaton (hated the new Batman style)", "Vin Diesel (F&F 2 felt too rushed)" ...) -- white letters with their
  dark outline, on their exact frames, read by OCR to be sure they are letters (37 texts in this Short). The drawn
  captions (font measured) stay only as a fallback: for this Short the measure had picked Barlow 124 px, much too big.
- **Every clip's Scale / Position is fitted again on the Short's own frame** (the part's edit fills the frame's hole and
  centres the person speaking: every clip was 2-3 % too big and 18 px aside), and **every clip's in point** (+-8
  frames, the best match with the Short's pictures: Batman's clips were 4-6 frames off).
- **The Short shows each movie frame 2 or 3 times** (23.976 fps in a 60 fps video); Topaz's 60 fps picture invents
  the pictures in between. Each Topaz clip now holds the Topaz frame at its movie frame's own moment -- the Short's
  pattern -- written at the size it is shown (a 4K clip at 45 % is wasted, and Premiere took 10 minutes over them).
- **The Short's moving crop**: in F&F's moving shots the Short's picture moves against the movie's frame by frame;
  each clip's position is measured on the Short every 4 frames and every baked frame is moved by its own measure.
- **The Short's colour grade**: it brightened the picture (F&F about 2.5x, the others 1.3-1.5x). Each part's grade is
  measured on the Short (each colour channel, on the aligned pictures) and put into its clips and freezes.
- The movie list is searched again when a title is not found (yesterday's list did not have `D:\Shared\Movies`).
- **Premiere stopped answering** after a "close the project" that never came back (every job after it waited 10
  minutes; it happened on every build of this compilation's project after its clips were baked -- Premiere 24.0 with
  that project, not a message box: none was open). A close now waits 90 s; then, only if the project open in
  Premiere is that very file (the app's own build), Premiere is ended -- a Premiere with anything else open is never
  ended. The build saves the project before it closes it: the last build passed its check this way. A build that failed half way now keeps its own file's
  fingerprint (the next build refused it as "not built by the app").
- When a clip got its own file, the first clip's `<file>` (which holds the media's whole description; the others only
  name it) went with it, and the later clips lost their media. The description now moves to the next clip.

## The checker (Premiere renders the project; every frame against the Short)

Each run I fixed what the checker showed and made it again (the runs below are the same Short; the newest last).

| | first run (old code) | run 2 | **now (run 10, the last)** |
|---|---|---|---|
| headline (difference, 0-255; pass <= 6) | 1.4 PASS | 1.4 PASS | **1.4 PASS** |
| titles under the picture | 0.9 PASS | 0.5 PASS | **0.66 PASS** |
| caption letters overlap (pass >= 0.6) | 0.08 | 0.80 | **0.81** |
| Batman picture (ZNCC, 1 = the same) | 0.73 | 0.76 | **0.87** |
| F&F picture | 0.46 | 0.62 | **0.84** |
| The Mask picture | 0.74 | 0.85 | **0.96** |
| Elf | -- | -- | no movie file: empty |
| the zip | none (C:) | 923 MB | **575 MB** |

**Still not the same, and why** (checked one by one):
1. **Elf**: no movie file on this PC -- its 294 frames are empty. Add the file and it is made.
2. **The picture, frame by frame** (the averages above are good, but many single frames are still under the
   checker's strict 0.90):
   the competitor had stretched pictures 1-3 % taller and moved its crop inside F&F's moving shots (up to 48 px):
   both are now measured on the Short and baked into each clip, frame by frame (F&F 0.74 -> 0.84). What is left:
   frames under the scratch texture (3.), the dark first shot of Batman, and in the moving shots the moment itself
   is sometimes a frame off (the competitor's speed changes inside a clip). (The Short is also 2160x3804, not exactly
   9:16; I measured that this 1 % is NOT what costs the likeness.)
3. **The old-film texture**: the last ~1.5 s of every part has scratches and dust drawn over the picture. That is an
   overlay the competitor added; there is no such file here to copy.
4. **The sound**: the Short's sound is not the movies' own sound track: its waveform matches the copy's at only
   -0.04 (Batman), -0.16 (F&F), 0.36 (The Mask) (1 = the same), it is 2-5x louder, with loud moments where the movie is
   quiet; the edit's own sound step found the movie's sound in only 4 of 18 / 10 of 16 / 7 of 24 windows. The copy
   plays the movie's real sound. (Copying the Short's sound would be the competitor's mix, not the movie: your call.)
5. **Cuts**: The Mask's cuts are all on the same frames; F&F's on 511 too. Batman's first cut is 1 frame off (57 /
   58: the dark first shot -- the known weak spot of the picture search), and F&F's cuts 384 / 440 are on the timeline at
   384 / 440 but the checker's cut finder does not see them in the copy (the dark, softer copy's picture changes less
   at those cuts than its threshold). Batman's 4 freezes show as 3 extra "cuts" in the copy (each freeze is its own
   still; in the Short the texture hides the steps).
6. **Captions**: 81 % overlap on average; the frames that fail are the ones under the scratch texture (letters
   crossed by scratches) and one-frame starts / ends.

## Tests

- New: `tools\app\tests\test_compilation_5dec.py` (25 tests: the row's parts and buttons after a restart, the split
  by title and picture, 1:1 switches, freeze stills, one piece per part, one run per compilation, small pieces,
  exact-frame pieces, text cut-out, the media description handed on, a hung Premiere ended only when it holds
  that very project). All compilation + Premiere build tests: 39 passed.
- Full suites (GPU hidden): **app 1580 passed, 15 skipped, 0 failed** (on the final code); **match_cuts 1752 passed, 102 skipped, 1
  failed** -- `test_every_raw_frame_is_indexed_and_searched_exactly_on_the_gpu` hit its time limit while my compilation
  was baking on the CPU at the same moment; run alone afterwards it passes (20 s). I did not change that code.

## Space (nothing of yours deleted; all of this is mine and can go)

| folder | size | what |
|---|---|---|
| `D:\Shared\Projects\2026-12-05_Compilation h4n_-7_7Pqs` + `.zip` | 0.55 + 0.57 GB | **the result** (keep) |
| `D:\Shared\Projects\2026-12-05_Compilation-stopped-test h4n_-7_7Pqs` | 6.1 GB | a run I stopped to fix the speed and framing |
| `D:\Shared\Projects\2026-12-05_Compilation-run2-test h4n_-7_7Pqs` + `.zip` | 0.96 + 0.92 GB | run 2 |
| `D:\Shared\Projects\_check_h4n_-7_7Pqs_r2` .. `_r6` | 0.3 GB | the checker's renders and results |
| `input\downloads\2026-12-05_Compilation h4n_-7_7Pqs` + `.zip`, `input\downloads\_check_h4n_-7_7Pqs_c1` | 1.3 GB | the first run (C:) |
| `work\h5` | small | my scripts: `page_run.py` (drives the Compilation page), `check_run.py` (render + checker), a project file of a stopped build in `moved_aside` |

The laptop's own pieces of last night are still in `D:\Shared\Enhance` (`2026-12-05_01-batman_all2...`,
`..._02-the-fast-and-the-furious_all2...`, `..._03-the-mask_all2...`): I did not touch them. With the new code they are
not needed any more; they can go when the laptop's app is closed.

## For the next Claude session

- Compilation code: `core\compilation.py` (`title_parts`: title + picture split; `title_mask`, `read_title`),
  `core\compilation_parts.py` (`run` with `RunLock`, `edit_part` with `ONE_TO_ONE_ARGS` / `ONE_TO_ONE_ENV`,
  `send_piece`, `topaz_here`, `_freeze_stills`, `refit_framing`, `refit_timing`, `measure_grade`, `measure_moves`,
  `bake_retimed`
  (speeds, frame holds, grade, shown size), `_drop_file`, `compilations_root`), `core\compilation_text.py`
  (`band_texts`, `outlined_fast`), `core\compilation_check.py` (now per part, with sound per part).
- match_cuts: `MATCH_CUTS_COMPETITOR_SPEED=1` (competitor speeds, no B-roll replacing), `MATCH_CUTS_KEEP_EXACT_CUT=1`
  (keep_piece's exact-frame piece; retimed clips rounded). Neither is on for your normal videos.
- `work\h5\page_run.py <link>` / `--go-on <folder part>`: the Compilation page driven like a person (offscreen);
  `work\h5\check_run.py <folder> <tag>`: Premiere render + checker.
- Next steps for 1:1: `measure_moves` copies a moving crop (every 4 frames, translation); a speed change INSIDE a
  clip (the moment drifting) could be measured the same way per frame; then the texture / sound questions above
  (both need your decision).

---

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
