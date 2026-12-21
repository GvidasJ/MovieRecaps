# Report -- 21 Dec 2026, the laptop (Claude Code, one hour)

For Gvidas. All 5 jobs are done, tested, committed and pushed (branch `claude/new-session-ol4era`).

## What you must do

1. **Laptop and PC:** close the app (every open copy of it), `git pull` on the PC, open the app again.
   From now on only one copy can be open.
2. **Patrick Janes Animal Test In The Mentalist:** after the pull, press **Topaz again** on its row. It now sends a
   small piece of only the played parts (about 1 minute, not the whole episode -- see "Second half hour" below).
3. **Franks Biggest Discovery In Its Always Sunny** (captions missing): press Try again once. It made a new run before;
   now a Try again on a video like this makes only the captions (see job 4). Its row may still say FAIL from 20 Dec
   -- the new rule counts for runs that end from now on.

## What I fixed

### 1. One app only
- Before: you could open the app many times, and every copy ran the queue and Topaz.
- Now: the first app takes a lock for the whole computer (a Windows "mutex", for every user). A second start sees
  the lock, tells the open app to come to the front, and closes itself.
- Files: `tools/app/mr_app/core/single.py` (new), `tools/app/mr_app/app.py`.
- Tests: `tools/app/tests/test_single_21dec.py` (3).

### 2. No Topaz means no Topaz
- What went wrong on 20 Dec: you pressed No Topaz, then Topaz crashed (code 3221225477). The crash wrote
  "failed" into project.json **over** "off" (the "no_topaz" mark stayed, but nobody looked at it). The retry only looked
  at "failed", so it sent a new piece (`_all2`).
- Now: every place that sends a piece -- the end of the edit, the retry after a failure, the sweep over all projects,
  the compilation, and the piece maker itself as the last door -- reads project.json from the disk again right before
  it sends. If the video is set to No Topaz, nothing is sent. A failure that comes in for such a video puts the state
  back to "off" and the zip is made.
- "Topaz again" still works: it clears the mark.
- Files: `core/enhance.py` (`topaz_refused`, `keep_off`), `core/enhance_swap.py`, `core/compilation_parts.py`.
- Tests: `tools/app/tests/test_no_topaz_21dec.py`.

### 3. Small Topaz pieces always
- What went wrong: for the Patrick Jane video the edit uses clips from all over the 43.5 min episode (the log says:
  "the found places +- 2 min are more than 60 % of the RAW"). The piece goes from the first clip to the last clip
  (+-10 s), so it was almost the whole episode: over 5 GB. keep_piece failing ("2993 frames, not 3000") only meant the
  edit kept playing the whole episode file; it was not the reason for the size.
- Now: **a piece is never longer than 3 minutes.** If the clips are spread wider than that, no piece is sent; the row
  says "too long for Topaz: the edit's clips are spread over 29:10 of the RAW, a Topaz piece is at most 3:00 -- not
  sent, the normal RAW stays". The video finishes with its zip. The sweep does not try it again.
- Also: if the keyframes around a short span would make the copied piece longer than 3 min, the piece is made as an
  exact encoded window instead.
- The piece maker refuses a long span before it even reads the RAW (a second guard).
- Files: `core/enhance.py` (`MAX_SEND_S = 180`), `core/enhance_swap.py`.
- Tests: `tools/app/tests/test_small_piece_21dec.py` (4).

### 4. Missing captions is not a failed edit
- Before: when the captions step was cut off, the check said "deliverables: fail -- 2_captions.srt MISSING" and the
  whole edit was FAIL (no Topaz, no zip).
- Now: if the **only** problem is the missing captions file, the edit is "OK with a note". Topaz and the zip go on.
  The note says: "the edit is fine, only its captions are missing (Try again makes only the captions)".
- The row shows **Try again** for such a video. It goes on in the **same** edit folder (the app's Pause/Resume way:
  every step that was finished comes from the cache in seconds), so in practice only the captions are made again.
- If another file is missing too, or 1_edit.xml is empty, it is still FAIL (as before).
- Files: `tools/match_cuts/match_cuts/batch.py`, `tools/app/mr_app/tools/download_tool.py`.
- Tests: `tools/app/tests/test_captions_missing_21dec.py` (5); one old test (`test_night7.py`) that checked the old
  rule now checks the new one.

### 5. "No Topaz" and "Topaz again" in every state
- Before: the buttons came only after the edit (when the row had its Topaz step).
- Now: they are on the row in every state -- waiting, while the edit runs, after a FAIL, after a stop, when done.
  Not on "Just cuts" rows (no Topaz there) and not once the edit already plays the enhanced picture.
- Pressing No Topaz while the edit runs holds: the end of the edit sends nothing (job 2).
- Tests: in `test_no_topaz_21dec.py`.

## Tests I ran (only the ones for the code I changed, as you asked)
- Job 1: test_single_21dec, test_crash_log_20nov -- 8 passed.
- Job 2: the new tests + no_topaz_21nov, enhance_run20, compilation_4dec/5dec, cover_all_7nov, enhance_replaced_7nov,
  keep_piece_app_day16, retry_19nov, topaz_18nov, piece_not_moved_17nov, parts_failed_20nov, swap_ends_19nov --
  all passed.
- Job 3: the new tests + the Topaz tests above + topaz_parts_18nov -- 88 passed.
- Job 4: the new tests + match_cuts night7, night8, run19_one_raw, verify; app core, fixes_day12, newvideo_ui,
  extra_day12 -- all passed.
- Job 5: no_topaz 21dec/21nov, enhance_run20, newvideo_ui, captions_missing, rows_keep_run18 -- all passed. (A
  "RowList already deleted" line is printed after the tests end; it is a timer after the test window closed, the
  tests pass.)
- I did NOT run the full suites (too slow on the laptop). Run them on the PC once.

## What is left
- **Captions-only Try again** reuses Resume. If the caches in `work\cache` were cleaned, the resumed run makes those
  steps again (slower, but the result is the same).
- I did not try the single-app lock with two real windows on the screen (the tests start a second process and check
  the lock and the "come to the front" message). Try it once: double-click the shortcut twice.
- The Match cuts tab's own queue rows did not get the captions-only Try again (only the New video row has it).

## Second half hour: spread-out edits get Topaz again

- Before (after job 3): a video whose clips are spread over the episode got no Topaz at all.
- Now: when the stretch from the first clip to the last is longer than 3 minutes, the app cuts out **only the played
  parts** (each clip +-1 s, 10 s before the first and after the last, gaps over 2 s left out), joins them into one
  small piece and sends that. The **3-minute limit counts only that footage**, not the gaps between. If the played
  parts themselves are over 3 minutes, nothing is sent and the row says so ("the edit plays 3:40 ...").
- How the picture comes back on the right frame: Topaz enhances each part on its own (as it already did for "only
  the played parts"), so the enhanced file looks exactly like before. The project remembers the parts as places in the
  long stretch, and the swap uses that, as before.
- If Topaz cannot do the parts, it does not fall back to the "whole piece" (a joined piece has no whole); it counts
  as a failed try and the app tries again (at most 3 times, as before).
- **Proof on a copy of Patrick Jane** (only its small files copied; its edit read the original RAW, nothing of yours
  was written): the clips are spread over **30.8 min** of the episode. The piece became **3 parts, 60 s, 232 MB**
  (before: the whole episode, over 5 GB). Then I ran the app's Topaz worker on it in its test mode (a plain ffmpeg
  upscale in place of real Topaz, so the frames can be checked in seconds), took it back and swapped it in:
  **15 of 15 clips play the enhanced picture, 0 left on the normal RAW**, and the swap's own frame check found each
  clip's frame with a match of 1.00 (half a second off gives a lower match, so it is the right frame). I deleted the
  copy afterwards.
- Files: `core/enhance.py` (`make_joined_piece`; the worker never falls back to the whole piece for a joined one),
  `core/enhance_swap.py` (`_joined_plan`, `_send_joined`; `play_ranges` takes `max_ranges`, a joined piece may have up
  to 200 parts).
- Tests: `test_small_piece_21dec.py` (6, one cuts a real small video). The Topaz tests (cover_all, retry, topaz,
  parts, parts_failed, parts_seek, enhance_run20, compilation_5dec, swap_ends, no_topaz) -- 107 passed.
- Not proven with the **real** Topaz (it would take too long on the laptop). The first real one: watch its row.

## Third half hour: no terminal windows, nothing to select again after a restart

### No terminal windows, ever
- Why they popped up: the app runs without a console (pythonw), so every console program it started -- ffmpeg,
  ffprobe, Topaz, yt-dlp, git, nvidia-smi, PowerShell, cmd, the python helpers -- got its own new window (Windows
  Terminal on this laptop).
- Now there is **one helper** (`tools/match_cuts/match_cuts/no_window.py`). It hooks Python's own way of starting a
  program (`subprocess.Popen`, which `run`, `check_output` and libraries like yt-dlp all use), so **every** child is
  started with "no window" and a hidden start-up. It switches on as soon as the app or the tool is loaded, so nothing
  can forget it. Explorer and Premiere (opened on purpose) get no console but keep their own window.
- The desktop shortcut already points to `pythonw.exe` (checked on this laptop). New: if the app is ever started with
  the console `python.exe`, it starts itself again with `pythonw.exe` and the console one closes.
- A test (`test_no_window_21dec.py`) reads all the code: no `os.system` / `os.popen` / new-console flag anywhere, and
  every script outside the two packages that starts a program must switch the helper on. A new call cannot skip it.
- Not seen with my own eyes (I cannot see the screen): open the app once and tell me if any window still flashes.

### Nothing to select again after a restart
- What was wrong: the Match cuts queue wrote its rows only when the app **closed normally**. If the app was killed
  (a crash, the PC off), every change since it opened was lost. A video being made at that moment came back as FAIL
  with "Try again".
- Now:
  - the queue writes its rows **as soon as one changes** (looked at every 2 s);
  - a video that was being made when the app was killed waits first in the queue, and **the queue starts by
    itself** 3 s after the app opens (no question asked);
  - a paused video stays paused (Resume is still yours to press, as before);
  - New video rows were already written at every change; now, when they come back, they also read their Topaz state
    from `project.json` (which every button writes at once): a piece with Topaz ("Topaz again") is watched and taken
    back by itself, "No Topaz" stays (its row shows "Topaz again"), "Topaz comes after the edit" stays.
- Test (`test_restart_21dec.py`): states changed, the app **killed** (no normal close), opened again, every row
  checked -- and the queue started by itself. One old test (run 18) that expected "FAIL + Try again" after a kill now
  expects the new way.
- Tests run: no_window, single, core, crash_log, match_cuts test_cli; restart, rows_keep_run18, no_topaz (both),
  pause_night15, queue_day12, queue_ui, one_at_a_time, newvideo_ui, captions_missing -- all passed.

## Fourth part (one hour): the window never freezes, the row shows the real step, Topaz is safe

### 1. The window never freezes
- **A watchdog** now runs in the app. The window's thread "beats" every 0.2 s; a background thread watches it. When
  the window does not answer for **more than 1 second**, the app writes into **crash.log**
  (`%APPDATA%\MovieRecaps\crash.log`) how long it hung and **exactly where it was** (the code it was running most
  of that time, and where it started). So the next "Not responding" tells us its cause. Send me crash.log after one.
- Fixed now: the New video rows' Topaz look read every row's project.json **on the window's thread** every few
  seconds (slow when the network is slow). That reading is in the background now.
- I looked through the rest (the Enhance page, the rows, the main window's timers): their disk and network reads
  were already in the background. The watchdog will find any that are left.
- Test with a **fake slow network folder** (every read of it waits 5 s): the window answered at once and read
  nothing of that folder itself. And a test where the window is blocked 1.6 s on purpose: crash.log names the
  function.
- Files: `core/watchdog.py` (new), `app.py`, `tools/download_tool.py`. Tests: `test_window_free_21dec.py`.

### 2. The row shows the real step
- Why it said "Writing the report" for 20 minutes: after the report the tool still keeps only the movie's piece, and
  then the app cuts the Topaz piece, joins clips, makes the zip. None of these said anything, so the row kept the
  last text.
- Now the row shows: **"Tidying the RAW files"**, **"Putting the edit on the whole movie"**, **"Keeping only the
  scene"** (in the tool), then **"Joining the clips of one take"**, **"Cutting the piece for Topaz -- 120 MB"** (the
  MB grow every 2 s while it is cut), **"Putting the enhanced picture in"**, **"Keeping only the scene"**,
  **"Making the zip"** (in the app).
- The Premiere project is built inside the zip step (its own thread, after the row is finished) -- it does not say
  its own name on the edit row yet.
- Files: `match_cuts/pipeline.py`, `match_cuts/stage_names.py`, `core/flow.py`, `core/enhance_swap.py`,
  `tools/match_cuts_tool.py`. Tests: `test_row_step_21dec.py` (3).

### 3. Topaz on the laptop is safe
- **Never during an edit:** before, Topaz waited only for the queue's own edit. Now it waits for **any** edit on
  this computer: every running Match cuts process counts (a Just cuts run, a compilation part, one started by hand).
  The edit still waits for Topaz, as before.
- **After a Topaz crash** (code 3221225477 or any crash): the next try of that piece, and the next piece, wait until
  the graphics card is free -- asked from **nvidia-smi**: no other program using 500 MB or more of it, and at least
  70 % of its memory free. At most 20 minutes; then it goes on and says so.
- **"Topaz again" while the Enhance folder was offline:** before, it was retried only for edits from the last 3 days,
  every 30 minutes. Now a "Topaz again" that could not send its piece is sent by itself **as soon as the folder
  answers again** (looked at every 2 minutes), however old the edit is.
- Files: `core/gpu_turn.py` (new), `core/enhance.py`. Tests: `test_topaz_safe_21dec.py` (6).
- Not done: the compilation's own Topaz run (it runs Topaz itself, not through the worker) is not seen by the queue's
  "wait for Topaz" -- a queue edit could start while a compilation's Topaz runs. Rare (you start compilations by hand).

### Tests run (only for what changed)
window_free, enhance_run20, no_topaz (both), restart, single, newvideo_ui; row_step, flow, console_night15, core,
queue_ui, cover_all, small_piece, match_cuts night6; topaz_safe, topaz_18nov, topaz_resume, retry, parts_failed,
piece_not_moved -- all passed.

## Fifth part: why one video went to Topaz 4 times, and one Topaz run per video

(Where this part says something else than the parts above -- "tries again", "sent by itself when the folder answers",
"at most 3 times" -- this part is right.)

### 1. The cause (The Smoothest Undercover Agent In The Mentalist)
- All 3 finished results were refused for the same reason, before the swap was even tried (`logs\topaz_failed.log`):
  **the file had 5583 frames, the app wanted exactly 5585.** It was not clips left outside ("kept") and not "does not
  line up with the edit".
- Why: this morning's joined piece has its 8 parts back to back (0-356, 356-536 ...). The check of the parts
  (`valid_ranges`) refused parts that touch, so the laptop saw no parts and enhanced the piece in one go (5583
  frames). The project keeps the same parts with the gaps between them, so it waited for 8 separate parts (5585).
  Every retry was made the same way, so it could only fail again.
- project.json's "23 clip(s) were not enhanced" is only the text of the re-send, not a reason.
- Fixed: parts of a joined piece may touch, so the laptop makes them one by one (exactly 5585). A joined piece that
  comes back enhanced in one go is accepted too, each clip put on its exact frame.
- **Proof on a copy** (your piece and your edit; an ffmpeg upscale in place of Topaz): a 5583-frame file is accepted,
  **23 of 23 clips play it**; the fixed laptop way gives 5585 frames, 23 of 23. 1251 real Topaz frames were left from
  the stopped 4th try: the 6 clips in them show the right RAW frame (match 0.87-1.00, higher than half a second off).
- **The real project could not be repaired without Topaz:** the app deleted each refused file, so none of the 3 is left
  (not in the project, not in the Enhance folder). Nothing was changed in the project. It needs one "Topaz again".
- The swap's note for this video: the clip at 0-228 may show one frame of the next shot at its end -- look at it.
- From now on a refused file is moved to `Enhance\_to_delete`, never deleted.

### 2. One Topaz run per video
- Topaz starts once, after the video's own edit, or when you press **Topaz again**. The rule is in the one function
  that sends pieces (`enhance_swap.cover_all`), so nothing can go around it.
- Removed: the retry ladder (`_again`, `MAX_REDOS`), "clips not enhanced yet" after the swap, the sweep's re-send (also
  "the folder is back online" and after a restart). A new edit of the same video does not start a second run either.
- Inside a run: Topaz that had made frames and then crashed or hung does not start over, and parts that came out wrong
  do not start the whole piece. Topaz that failed before its first frame may still start again with less memory.
- The exception stays: a run cut off by the network or a closed app goes on from where it stopped (the same piece).
- **Topaz again** is now on the row after every run that did not work, when a piece could not be sent (the row says
  why), and when some clips stayed on the normal RAW. A piece still in the line is not sent twice.
- Every part's start is checked before Topaz starts (seconds), not after an hour.
- Also fixed: a joined piece whose last clip ends within 10 s of the RAW's end could not be cut, so it was never sent.
- A project whose Topaz failed or was not sent keeps its RAW for 3 days (Topaz again needs it).

Files: `core/enhance.py`, `core/enhance_swap.py`, `core/archive.py`, `tools/download_tool.py`. New tests:
`test_one_run_21dec.py`; old tests that expected a re-send now check that nothing is sent. The Topaz, New video,
archive, zip, restart and compilation tests pass. The full suites were not run.

## Rules kept
Nothing of yours was deleted or changed: no project, video, zip or .prproj touched. I only read the Patrick Jane and
Frank projects' logs. All tests ran on temp folders. No API keys written, no logins.
