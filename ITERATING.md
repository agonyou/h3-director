# Iterating a take or a film

Press **Iterate until clean…** on a take or on the newest version of a film (Results tab, under its fidelity report).
You set two limits: how many rounds (default 3) and how many minutes of GPU time (default 30).

## What one round does

1. **Collect.** Every finding that is still open: new findings, ones you agreed with or marked **Wrong…** (your note
   goes into the fix), and ones that were still wrong after an earlier fix. App problems are left out, because a new
   prompt can't fix them.
2. **Second look.** The language model looks again at six frames of the clip for each finding it made itself. Only
   findings it confirms are acted on. The rest go to you as "A second look didn't confirm this: your call". Measured
   rules and your own calls and notes are trusted as they are.

   **Your notes.** Under a report, **Your notes** lets you write about one clip: **Needs fixing** (for example "the
   wrong person walks into the cantina") becomes a finding like the monitor's, and **Liked: keep it** (for example
   "the slow push-in on the door") is kept in every rewrite of that clip. The re-check asks whether a problem is gone
   and whether what you liked is still there; if a fix lost it, it comes back to you to look at.
3. **The next way of fixing each clip.**

   | Try | What changes |
   |---|---|
   | 1 | The prompt is rewritten around the findings; same seed, so the change is in the prompt |
   | 2 | The hard moment is filmed from a different camera angle (wider or closer, from the side, from behind, higher or lower, within the clip's style), and a new seed |
   | 3 | The shot is simplified (fewer actions, calmer camera, more time for the hard moment), and a new seed |
   | after that | The clip's findings go to you: "Tried 3 ways; still wrong. Your call." |

   A clip that already had the old one-off fix round starts at try 2. Black or silent clips always get a new seed.
4. **One new version.** Every clip that needs it is rendered into a single new version of the film. The other clips
   are reused. The renders wait in the shared queue, which takes turns between people as usual.
5. **Re-check.** When the version is done, the monitor re-checks only the findings it was made to fix, and the next
   round starts by itself.

The card shows the history, for example **v2** 11 open → **v3** 6 open → **v4** 1 open. Under **What each round
tried** you can see the clips and the way used in each round. Iterating survives a restart of the Director: a check
lost in the restart is run again.

## How it ends, from worst to best

| # | Outcome | What you see | What to do |
|---|---|---|---|
| 1 | **A version failed** | ⚠ "A version failed to render or was cancelled." (or a round itself failed, with the reason) | Look at the failed version's card. Fix the cause (ComfyUI, the language model), then press Iterate again on the newest good version. |
| 2 | **App problem left** | ⚠ "What is left is an app problem; a new prompt can't fix it." | The measured rules found the wrong size, frame rate or length, or a join that lost its sound. That's a bug in the Director, not in your film: report it. |
| 3 | **Out of GPU time** | ! "Stopped at the GPU time you allowed." It says how much the next round needed. | Iterate again with a bigger time limit, or fix the rest yourself. |
| 4 | **Out of rounds** | ! "Stopped after the rounds you allowed; findings are left." | Iterate again for more rounds, or decide the rest yourself. |
| 5 | **No progress** | ! "Stopped: the last round fixed nothing." | The model can't get those findings right from the prompt. Use **Fix by hand…** with your own note, change the references, or accept them. |
| 6 | **You stopped it** | ■ "You stopped it." | A version already in the queue still renders; cancel it on its card if you don't want it. |
| 7 | **Needs your call** | ! "No more automatic fixes: what is left needs your call." | Every item left was tried three ways. For each one: **Accept it**, or **Fix by hand…** (it builds on the newest version). |
| 8 | **Only checks for you** | ✓ "No findings left; some checks need your eyes or ears." | Watch it, then mark the sound, music and voices **Sounds right** (or **Wrong…**), and any "second look" items. Then **Approve**. |
| 9 | **Clean** | ✓ "Clean: nothing left to fix or check. Ready to approve." | **Approve**. |

Best of all is **9 without iterating**: the first check passes and you approve.

## Doing it by hand

**Fix by hand…** on any item opens the Fix window for that clip. Write what's wrong, press **Write the fix**, then
**Render clip N again → new film version**. It always builds on the newest version of the film, so fixes to different
clips add up in one film instead of splitting off. While a film is iterating, fixing by hand waits until the iteration
is stopped or finished.
