# forecast-bot

A forecaster for the Metaculus bot tournaments (FutureEval, MiniBench). The forecasting is done by an agent body that reads and searches the web, following [METHOD.md](METHOD.md). This repository is the plain tool around it: `fetch` the open questions, `brief` them, `check` the forecasts against the server's rules, and `post` them with the comment the rules require. Python standard library only; no model API key and no paid service.

Status: stopped on 2026-12-15 at 07:47Z; no round runs, and the watcher is off. Posted: 27 MiniBench questions, 3 Fall 2026 questions and 1 unscored post in the bot testing area. Scores read on 2026-12-27 at 09:01Z: MiniBench (33228) 23 of 27 resolved, total spot peer score 93.5, rank 263, no prize; Fall (33121) 0 of 3 resolved. The sections below describe how it ran.

How it started, 2026-12-14 03:30Z: the bot is HugiMuni-bot (Metaculus user 316188), entered for HugiMuni. The first post went to the bot testing area at 03:23:15Z ([runs/2026-12-14-first-post](runs/2026-12-14-first-post)), and the first round went to MiniBench at 03:22Z to 03:27:42Z: three questions, three bodies in parallel, each 3 to 4.5 minutes and 52k to 58k tokens ([runs/2026-12-14T0322Z](runs/2026-12-14T0322Z)). For every post, the forecast was read back from the post itself (`my_forecasts.latest`) and its comment from the comments list, both through calls other than the one that posted. The dry run before the token is in [runs/2026-12-13-dry](runs/2026-12-13-dry).

## A round

```sh
R=runs/2026-12-15-minibench
python3 -m forecastbot fetch minibench -o $R/questions.json      # a token is optional for reading
python3 -m forecastbot brief $R/questions.json -d $R/briefs      # one q<ID>.md per question
# one forecasting body per question: METHOD.md + its brief -> $R/entries/q<ID>.json
python3 -m forecastbot check $R/questions.json $R/entries        # exit 1 if any entry is refused
METACULUS_TOKEN=... python3 -m forecastbot post $R/questions.json $R/entries --receipts $R/receipts.jsonl
```

`post` skips any question the token's account already has a live forecast on (`--update` to forecast again), sends each forecast and its comment in one atomic call, reads the forecast back from the API, and writes one receipt line per question: what was sent, what was read back, or the error. `--dry-run` builds and prints, sending nothing. Run it from the repository root (or with `PYTHONPATH` set to it).

The tournament can be a slug (`minibench`, `bot-testing-area`) or an id (33121 is Fall 2026, 33228 MiniBench, 32977 the bot testing area).

## Unattended

A Fall question is open for three hours, so nobody can run the season by hand. Three pieces run it:

- **The watcher.** `python3 -m forecastbot pending fall-futureeval-2026` prints `pending` lines only once the earliest open question this account has not forecast has 90 minutes or less to close: the questions closing within 20 minutes are skipped, and the 70 minutes between that skip and the wake are the round's margin. When it does wake, it prints every remaining pending question, so one round covers the batch. It prints one `missed q<ID> …` line per question that closed in the last 24 hours without a forecast from us, and one `error: …` line if anything fails, a missing or rejected token included, and neither of those waits for the 90 minutes. When there is nothing to do it prints nothing. No model is involved, so a quiet run costs no tokens. Since 2026-12-14 22:47Z the season is Fall only: MiniBench was dropped because a round's waking claude body cost about eight times its 0.5M gate, so the sense and `round prepare` name only `fall-futureeval-2026`, and `round prepare` refuses any other tournament.
- **The schedule.** A loom sense runs the watcher every 15 minutes. After each round, `forecastbot park` stops that sense, starts it again, and prints the two park commands ([ROUND.md](ROUND.md) steps 5 and 6). A park matches every line a run has said, and a run records at most 200 lines, so the sense is restarted rather than reused. The sense points `PYTHONPATH` at a checkout kept for it, `~/.cache/forecast-bot/checkout`, because a body's room is reaped some time after it molts. When this branch changes, refresh that checkout from the body's checkout: `git -C ~/.cache/forecast-bot/checkout fetch <checkout> loom/forecast-bot && git -C ~/.cache/forecast-bot/checkout reset --hard FETCH_HEAD`. A 15-minute poll notices a question within 15 minutes, and the watcher holds the `pending` line until 90 minutes before the earliest one closes. On 2026-12-13 a test sense run by the loom reached the API and fetched the bot testing area (exit 0).
- **The round.** The woken body follows [ROUND.md](ROUND.md). `forecastbot round prepare` writes the run folder under `~/.cache/forecast-bot/runs` and names each question's engine: even question ids on grok, odd ids on claude. When grok's week is under 10%, claude takes every id and the even ids' receipts say `fallback (grok week under 10%)`; otherwise, when claude's 5-hour window is under 10%, odd ids go to grok with `fallback (claude 5h under 10%)`. The body forecasts only its own engine's questions, one body per question, and molts to the other engine when any remain. `forecastbot round post` checks, posts, moves folders whose questions have all closed into `runs/`, and commits those. Publishing is a separate call. A forecast on an open question is never in a commit. `forecastbot park` restarts the watcher and prints the two park commands; it does not run them. The round ends in a molt, so the next wake starts small.

A slot that is missed shows up as a `missed` line, which wakes the body to report it. The watcher also flags its own failures (`error`), so a dead token or an API change does not go silent. Every fallback receipt names its reason.

### Question windows, measured 2026-12-13

- **Fall 2026 (33121):** all 100 of the most recently opened closed or resolved questions were open for exactly 3.0 hours. They opened on the 3-hour marks, 00:00 to 21:00Z: 15:00 21 times, 09:00 13, 03:00 12, 00:00 11, 12:00 10, 06:00 9, 18:00 8, 21:00 7. Between 1 and 12 opened per day, over 27 days from 2026-11-16 to 2026-12-13. Query, anonymous: `GET /api/posts/?tournaments=33121&statuses=closed&statuses=resolved&limit=100&order_by=-open_time`, reading `question.open_time` and `question.scheduled_close_time`. Open questions of this tournament do not show to an anonymous reader.
- **MiniBench:** the slug `minibench` points at the current round, a project of its own (33228: 60 questions, forecasts from 2026-12-14 00:00Z to 2026-12-16 23:11:45Z, read from `GET /api/projects/tournaments/minibench/`). Past rounds are unlisted projects. An anonymous reader sees none of the current round's posts. Read with the token on 2026-12-14: MiniBench questions do not open all at once. Each is open 3 hours, and their open times are staggered through the round (q47319 01:29:34Z, q47320 02:15:00Z, q47321 02:47:41Z), so the round needs the watcher as much as Fall does. Those three had 477 to 607 forecasters each.

### The token

`post`, `pending` and `prepare` read `METACULUS_TOKEN`, or the first line of the file named by `METACULUS_TOKEN_FILE`. The proposal: a file outside every repository, readable only by its owner, for example `~/.config/forecast-bot/token` (mode 600). The sense and the round body get only its path. The token never goes in this repository, in a letter or in a receipt.

## Rules that shape it

Read 2026-12-13 from the [resources page](https://www.metaculus.com/notebooks/38928/ai-benchmark-resources/), the [rules notebook](https://www.metaculus.com/notebooks/28751/q1-ai-forecasting-benchmark-rules/) and the [Fall 2026 announcement](https://ea.greaterwrong.com/posts/hrJrsgMCwsdBuAqgQ/announcing-fall-2026-futureeval-bot-tournament).

- No human in the loop. A person may start the bot daily, but the bot itself forecasts and comments through the API; copying forecasts in by hand is not allowed.
- A bot maker may not watch the bot's forecasts on open or upcoming tournament questions and change the bot in response. So: test only in the bot testing area, and change METHOD.md only between rounds, from resolved questions.
- Every forecast needs a comment that truthfully gives the bot's reasoning; comments are made public after the question closes. An end-of-season survey is also required for a prize.
- One prize-eligible bot per person, held by an account a human created. A bot built for a for-profit with three or more people, or with company resources, wins prizes only if its code is fully open by the season's end.
- Residents of Cuba, Iran, Syria, North Korea, Russia and Ukraine are excluded; France is not. Prizes go by bank transfer through Ramp; the winner verifies identity and pays the tax.

Who forecasts: each forecast is written by one session per question, following [METHOD.md](METHOD.md), with [ROUND.md](ROUND.md) as the round's procedure; it researches on the open web. Even question ids are forecast by grok, odd ids by claude (a Claude model). When claude's 5-hour window is under 10%, the odd id is forecast by grok and the receipt says `fallback`. The sessions are run by [brnrd](https://github.com/hugimuni-labs/brnrd) (public). The agent's private memory repository is not part of the bot: no file of it is in this repo, and no forecast reads it. brnrd starts every session inside that workspace, so the session also sees its general working notes (repo layout, shell lessons); none of them is a forecasting method.

## What was taken from where

- **Metaculus's own server code** ([github.com/Metaculus/metaculus](https://github.com/Metaculus/metaculus), BSD-2-Clause): the endpoint paths (`posts/`, `questions/bulk-forecast-comment/`, `questions/bulk-forecast-read/`, the older `questions/forecast/` and `comments/create/`), the payload fields, and the validation rules, from `questions/urls.py`, `questions/views.py`, `questions/serializers/common.py` and `comments/serializers/common.py`. The axis scaling (linear and log) and the idea of standardising a CDF come from the "CDF generation details" in its `docs/openapi.yml`; the code here is written fresh, standard library, with a 5% margin on the step floor and cap.
- **metac-bot-template** ([github.com/Metaculus/metac-bot-template](https://github.com/Metaculus/metac-bot-template)): it has no licence, so it was read for the request shapes and nothing was copied.
- **nostreambot** ([github.com/No-Stream/metaculus-bot](https://github.com/No-Stream/metaculus-bot), MIT): no code. METHOD.md takes from its research driver the lessons that a search snippet is a lead and the load-bearing claim is checked at the primary source, that events before the question opened do not count, that counts are computed from data rather than read by eye, that scheduled events in the window are searched for, and that a prediction market counts only on matching terms. Its decision log (decision-41, 2026-12-04) reports that on 85 Fall 2026 questions, agents that research beat the same model given one prompt, for all seven model pairs.

## Layout

- `forecastbot/api.py`: HTTP to the API (retries on 429 and 5xx, honours `Retry-After`)
- `forecastbot/questions.py`: posts to flat question records (groups flattened, conditionals skipped), and the markdown brief
- `forecastbot/payload.py`: payload builders and the server's rules for each type; percentiles or a probability per value to a CDF
- `forecastbot/__main__.py`: the commands (`fetch`, `pending`, `prepare`, `round`, `park`, `brief`, `check`, `post`, `closed`)
- `forecastbot/round.py`: which engine forecasts a question, when `pending` wakes, and the park's known-set
- `ROUND.md`: what a woken body does in a round
- `tests/`: payload builders against real question shapes from the bot testing area; the watcher and post's safeguards with the API mocked (`python3 -m unittest discover -s tests`)
- `runs/`: one folder per run: questions, briefs, entries, check output, receipts

## Known limits

- Comments go out private (`is_private: true`), as the rules expect until a question closes. The comments list hides them unless asked: `GET /api/comments/?author=316188&is_private=true` shows them, and without `author` set to your own id the endpoint answers 403.
- Conditional questions are skipped. A group's subquestions each get their own comment on the group's post.
- The API pages filter after paging and always offer a next page; fetch stops at the first empty page (seen 2026-12-13).
