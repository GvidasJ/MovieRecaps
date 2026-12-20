# Report -- 21 Dec 2026, the laptop (Claude Code, one hour)

For Gvidas. All 5 jobs are done, tested, committed and pushed (branch `claude/new-session-ol4era`).

## What you must do

1. **Laptop and PC:** close the app (every open copy of it), `git pull` on the PC, open the app again.
   From now on only one copy can be open.
2. **Patrick Janes Animal Test In The Mentalist:** this video will not get Topaz now (see job 3). It finishes with the
   normal picture. That is on purpose.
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
- **Spread-out edits get no Topaz now.** To enhance a video like Patrick Jane, the app would need to send **several
  small pieces** (one per group of clips) and put them back together. That is a bigger job for the PC.
- **Captions-only Try again** reuses Resume. If the caches in `work\cache` were cleaned, the resumed run makes those
  steps again (slower, but the result is the same).
- I did not try the single-app lock with two real windows on the screen (the tests start a second process and check
  the lock and the "come to the front" message). Try it once: double-click the shortcut twice.
- The Match cuts tab's own queue rows did not get the captions-only Try again (only the New video row has it).

## Rules kept
Nothing of yours was deleted or changed: no project, video, zip or .prproj touched. I only read the Patrick Jane and
Frank projects' logs. All tests ran on temp folders. No API keys written, no logins.
