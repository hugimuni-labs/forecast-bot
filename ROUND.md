# Round: what a woken body does

A body is woken when the watcher prints a `pending` line, or a new `missed` or `error` line. It runs one round and molts, so the next wake starts with a small context. No person reads or changes a forecast. Nobody changes METHOD.md after seeing a forecast on an open question.

Paths: `R` is this repository's root. `H` is `~/.cache/forecast-bot/runs`, where a round's folder waits until its last question has closed. The token comes from `METACULUS_TOKEN` or the file `METACULUS_TOKEN_FILE` names. A call that reaches Metaculus, or that reads `~/.cache/forecast-bot` or `~/.config/forecast-bot`, starts with its network mark and runs outside the sandbox.

Engines are fixed, before any score: an even question id is forecast by grok, an odd id by claude. When claude's 5-hour window is under 10%, the odd id goes to grok and its receipt says `fallback`, and that row is left out of the comparison. A body forecasts only the ids of its own engine. It cannot start a forecaster on the other engine, so when any ids remain it molts with `--body` set to that engine and the run directory in the carry. The body that forecasts the last engine runs phase two. Forecasting stays one body per question: putting the research in the waking body is what the 0.5M-with-reads gate measures, and it does not fit.

## Steps

0. **Fuel.** `brnrd runtime body`. If the Claude week is under 15% with more than a day to its reset, drop `minibench` from step 1 and forecast Fall only. Read the Claude session percent (the 5-hour window) and this body's shell (`grok` or `claude`).
1. **Prepare.** From `R`:
   `python3 -m forecastbot round prepare minibench fall-futureeval-2026 --claude-5h <percent> --me <grok|claude>`
   Phase one writes `$H/<stamp>/` (questions, briefs, `engines.json`) and prints each brief with its engine, then `mine` and `other`. It skips questions this account already forecast and questions closing within 20 minutes, and it takes at most 12, soonest close first. `nothing pending` means there is nothing to forecast: go to step 4 with no `--dir`.
2. **Forecast the `mine` ids only.** One forecasting body per brief, same engine as this body, at most three at a time. With more than three, take them in the order printed and start the next as one finishes. Each body is told the path of its brief, not the brief's text:
   > You are a forecaster. Read `R/METHOD.md` whole and follow it. Your question: the brief path from step 1. Research with your web tools (about 10 to 15 lookups). Write one JSON entry to `$D/entries/q<ID>.json` and nothing else. Run `python3 -m forecastbot check $D/questions.json $D/entries/q<ID>.json` from `R` until it prints OK. Do not post or send anything. Report the forecast and the start and end time.
   The entry has to pass check by 15 minutes before the question closes.
3. **The other engine, if any.** If `other` is not `-`, molt. `--body` is that engine. The carry names `$D` and says: do not prepare again; forecast the `other` ids as in step 2; then steps 4 to 6. Stop there. The body that wakes from that carry does not run step 1.
4. **Post.** Only the body that has no `other` left:
   `python3 -m forecastbot round post --dir $D`
   (omit `--dir` when step 1 printed `nothing pending`). Phase two checks, posts, and writes one receipt per question. The receipt names the engine; a fallback row says `fallback`. It refuses questions closing within 5 minutes and skips anything already forecast. An entry that check refused gets one retry by a body told the error. Then it runs `closed` on `$H` and commits each folder it moved into `runs/`. It does not publish. A folder stays in `$H` until every question in it has passed its scheduled close, so a published folder never shows a forecast on an open question. When nothing has closed, nothing is committed. `~/.cache/forecast-bot` is never swept by a disk clean-up: until a folder is committed, the copy there is the only one.
5. **Publish, then restart the watcher.** Publishing is its own marked call: `brnrd runtime publish forecast-bot`, and only when step 4 printed `committed`. Then the park command, one marked unsandboxed call:
   `python3 -m forecastbot park`
   It stops the sense `watch`, starts it again for the hours left until 2027-01-07, waits for the new run's first line, and prints `wake`, `known`, and two `expect` commands. It does not park. If it exits non-zero, run it once more; if it still fails, write to the inbox. If `wake: pending`, a question is already open: go back to step 0 once, and do not park on this run. A `pending` line is printed only once the earliest unforecast question has 90 minutes or less to close (the 20-minute skip plus 70 minutes to finish). A `missed` or `error` line is printed at once, and the guard park is there to see it.
6. **Park, then molt.** Run the two `expect` commands the park command printed, each as its own marked call, alone, in the order printed. The first parks the rounds on w-2kfh1jkfpf1t. The second parks the guard on w-t5u0zvrqno4w and matches only a new `missed` or `error` line. `<known>` is every id on the new run's first line, each followed by a space, joined by `|`. Both wishes are delivered together after the season. Never park on w-4rwzu7dfkx5g, which is delivered, and never put an `at:` stage in front of either park. Read both parks back (the board's "2 waiting"). Then molt, so the next pending boot is a fresh body. When this body is not grok, molt with `--body grok`: the next round starts on the engine that can take the even ids, and the odd ids too while claude's window is under 10%.

Write to the inbox only about what needs a person: an `error` line, a `missed` line, or a failed post, each with its receipt line. A round that posted needs no letter.

The round park matches any line the run has said since it started, a run records at most 200 lines and then goes quiet, and without `(?m)` a new `missed` line behind the known ones never wakes anyone. Restarting the sense each round is what makes the park mean "something new".

## Time

A question is open for 3 hours, in Fall and in MiniBench. The watcher polls every 15 minutes and wakes when the earliest unforecast question is inside 90 minutes of closing, so one round takes the questions that are open then, and 70 minutes remain after the 20-minute skip. Measured before this shape: a question's own forecast was a few minutes, and the waking body's cost was the context it re-read on every call. The scripted half is one prepare and one post, so that context stays the orchestration.
