# Report -- 24 Nov 2026, the session on the laptop (Claude Code)

For Gvidas. The short part first, the details after it.

## What you must do

1. **Laptop:** close the app, open it again (the fix is already on this laptop). Then press Try again on
   "The Funniest Note In Its Always Sunny in Philadelphia". Its edit should now finish in a few minutes, captions
   included.
2. **PC:** close the app, `git pull` in the MovieRecaps folder, open the app again.

## What was wrong

The edit was not stuck on the GPU. It was stuck in **one Python loop**, in the captions' "length" rule (rule 6:
a caption has at most 20 characters and 4 words, else it is cut into smaller captions).

- This competitor shows **one very long caption**: 51 words, on screen from 13.6 s to 28.4 s ("I'm not
  remembering that I don't think I wrote that one Of course you did ... Any guess Come on").
- To cut a caption, the old code tried **every way** to cut it into 2 pieces, then every way into 3 pieces, and so on,
  and kept the best one. That is fine for a caption of 6-10 words. For 51 words it needs at least 13 pieces, and
  before it gets there it has to try about **100 000 000 000** ways. On one CPU core that takes days. That is the
  "one Python, exactly one core, 8 %" you saw in Task Manager.
- How I found it: I copied the project to `work\h24\proj`, ran the app's own edit command on the copy (the app
  closed), and when it reached S8 captions I looked inside the running Python with **py-spy** (now installed in
  `.venv`). Every look showed the same place: `caption_rules.py`, `_best_split`, called by the length rule. Its
  variables showed the caption: 51 words, trying 7 pieces (the fewest that fit is 13).

## What I changed

1. **The cutting itself (the cause).** The new code first counts the fewest pieces the caption can have (each
   piece as full as it may be). Then it looks only at cuts into that many pieces, in the same order as before, and
   it drops a way of cutting as soon as it cannot beat the best one already found. So it gives **exactly the same
   captions as before** (checked against the old code on 3000 random captions: no difference), but the 51-word caption
   takes 1 millisecond instead of days. As a guard it also stops after 200 000 tries and keeps the best cut found.
2. **A time limit on every part of the captions step**, so a loop like this can never block an edit again. If a
   part takes too long, it is stopped, a warning goes in the log and the report, and the edit goes on and finishes:

   | part | limit | if it is stopped |
   |---|---|---|
   | the second speech model | 20 min | the captions use the first model's words |
   | the learned glossary check | 10 min | the words as heard |
   | the recheck of unclear words | 20 min | the words before the recheck |
   | the hard rules (where this loop was) | 3 min | the captions are written without the rules: look at them in Premiere |
   | the whole captions step | 45 min | no captions file; the edit is still delivered |
   | the captions' after-pass | 5 min | the captions stay as written |
   | the action captions (`*...*`) | 15 min | the placeholders stay |

   The normal captions step on this laptop takes 25 s to 11 min (the times of your earlier runs), so the limits
   are far above normal. Python code stops at once. A speech model running on the GPU stops as soon as that
   piece of GPU work ends.

Files: `tools\match_cuts\match_cuts\caption_rules.py` (the cutting), `common.py` (`time_limit`, `TooLong`),
`captions.py` (`PART_LIMIT_S` and the limits inside the step), `pipeline.py` (the limits around the step). New
tests: `tools\match_cuts\tests\test_caption_hang_24nov.py` (7).

## The proof

- **Before the fix** (the copy, the same command as the app): stuck in S8 captions, the same last line as yours
  ("45 unclear words rechecked ... 5 still unclear"). I stopped it after 2 minutes, once py-spy had shown the loop.
- **After the fix** (the same copy): **S8 captions 47 s**, the edit **PASS**, `2_captions.srt` written (29
  captions; the 51-word one is now normal short captions, e.g. "didn't pass hey just" | "throw out a guess" | "Any
  guess come on"). The run also put back one skipped frame at 00:00:07:37 by itself (this happens after the
  captions, so your stuck runs never got there).
- The copy's result is in `work\h24\proj\edit2` (1_edit.xml, 2_captions.srt), if you want to open it.
- **All tests:** see the last section.

## What I did NOT do

- I did not touch your real project. Its edit folders `edit` and `edit-2` are still there, as they were. Try again
  makes a new one.
- I did not change why the competitor's caption is that long: it is the competitor's own grouping of 15 seconds of
  speech, and the "follow the competitor" style keeps their grouping. The length rule cuts it, as it should.

## Space

`work\h24\proj` holds a copy of this video's RAW and the two test runs: 3.1 GB. **C: is almost full** (about 6 GB
free while the tests ran). This folder can go when you have looked at it; nothing of yours was deleted.

## For the next Claude session

- py-spy is in `.venv` (`.venv\Scripts\py-spy.exe dump --pid N --locals`): the quickest way to see where a stuck run is.
- `common.time_limit(seconds, what)` stops a block with `TooLong` (a BaseException, so an `except Exception` inside
  the block does not swallow it). Catch it with `except (Exception, TooLong)`.
- Scripts of today: `work\h24` (`run.ps1 -Tag NAME`: the app's edit command on the copy; `suites.ps1 -Tag NAME`:
  both test suites; `same_split.py`: the new cutting against the old one).
