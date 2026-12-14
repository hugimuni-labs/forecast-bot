# Round: what a woken body does

A body is woken when the watcher (`forecastbot pending`, run by a loom sense) prints a `pending`, `missed` or `error` line. It runs one round and parks again. No person reads or changes a forecast. Nobody changes METHOD.md after seeing a forecast on an open question.

Paths: `R` is this repository's root. The token comes from `METACULUS_TOKEN` or the file `METACULUS_TOKEN_FILE` names. A call that reaches Metaculus from a walled shell starts with its network mark.

## Steps

0. **Fuel.** Read the Claude week gauge (`brnrd runtime body`). If it is under 15% with more than a day to its reset, drop `minibench` from step 1 and forecast Fall only. The season must not empty the shared week that other work on the same subscription runs on. MiniBench pays about 10 dollars a round at our size; its value is the score. Measured 2026-12-14: one question costs 52k to 58k tokens.
1. **Prepare.** From `R`, with `D=runs/$(date -u +%Y-%m-%dT%H%MZ)`:
   `python3 -m forecastbot prepare minibench fall-futureeval-2026 --dir $D --limit 12`
   It writes `$D/questions.json` and one brief per pending question to `$D/briefs/`. It skips questions this account already forecast and questions closing within 20 minutes. If it prints `nothing pending`, go to step 5.
2. **Forecast.** Start one forecasting body per brief, at most three at a time (the inbox's ceiling, 2026-12-14). With more than three, take them in order of closing time and start the next as soon as one finishes. Each body gets this brief, plus the time its entry must pass check, 15 minutes before its question closes:
   > You are a forecaster. Read `R/METHOD.md` whole and follow it. Your question: `R/$D/briefs/q<ID>.md`. Research with your web tools (about 10 to 15 lookups). Write one JSON entry to `R/$D/entries/q<ID>.json` and nothing else. Run `python3 -m forecastbot check $D/questions.json $D/entries/q<ID>.json` from `R` until it prints OK. Do not post or send anything. Report the forecast and the start and end time.
3. **Check.** `python3 -m forecastbot check $D/questions.json $D/entries > $D/check.txt`. An entry that is refused gets one retry by a body told the error. Questions left without an entry are named in step 4's output.
4. **Post.** `python3 -m forecastbot post $D/questions.json $D/entries --receipts $D/receipts.jsonl`. The command refuses questions closing within 5 minutes, skips anything already forecast, and writes one receipt line per question. Post an entry as soon as it passes check, without waiting for the others: running `post` again skips what is already posted (done this way in the first live round, 2026-12-14T0322Z).
5. **Record.** Commit `$D`, which holds the questions, briefs, entries, check output and receipts, and publish. Write to the inbox only about what needs a person: an `error` line, a `missed` line, or a failed post, each with its receipt line. A round that posted needs no letter; its receipts are the record.
6. **Restart the watcher, then park.** Stop the sense and start it again, then park on the new run. Each call is marked and run on its own:
   `brnrd runtime sense watch --stop`
   `brnrd runtime sense watch --every 15m --for <hours to 2027-01-07T00:00Z>h --lines '^(pending|missed|error)' -- env METACULUS_TOKEN_FILE=$HOME/.config/forecast-bot/token PYTHONPATH=$HOME/.cache/forecast-bot/checkout python3 -m forecastbot pending minibench fall-futureeval-2026`
   `brnrd runtime expect 'sense:watch~/(?m)^(pending|error|missed q(?!<known missed ids, each followed by a space, joined by |>))/' --until 2027-01-07T00:00:00Z --wish w-4rwzu7dfkx5g`
   Read the new run's first line in the ledger before parking: it must not list a question this round posted. Three reasons, found 2026-12-14T0346Z in the loom's `senses.py`. A park with a pattern matches any line the run has said since it started, not only lines said after the park, so a park on the old run fires on a question already posted, and an `at:` stage in front only delays that. A run records at most 200 lines (`SAID_MAX`) and then goes quiet while it keeps running, which on this season's traffic is about five days. And without `(?m)`, `^` anchors only at the start of the whole output, so a new `missed` line behind the known ones never wakes anyone.

## Time

Measured: five dry-run bodies working in parallel took 2.5 to 4.1 minutes each, and `prepare` takes seconds. Estimated from those numbers, with the boot, check and post included: five questions take about 7 minutes end to end. The first live round (2026-12-14T0322Z) had three bodies at once: each took 3 to 4.5 minutes, and the round took 6 minutes from prepare to the last post. At three at a time, twelve questions take about 20 minutes. A question is open for 3 hours, in Fall and in MiniBench.
