# forecast-bot

A forecaster for the Metaculus bot tournaments (FutureEval, MiniBench). The forecasting is done by an agent body that reads and searches the web, following [METHOD.md](METHOD.md). This repository is the plain tool around it: `fetch` the open questions, `brief` them, `check` the forecasts against the server's rules, and `post` them with the comment the rules require. Python standard library only; no model API key and no paid service.

Status, 2026-12-13 23:45Z: fetch and check have run against the live API. A dry run had five fresh bodies forecast five bot-testing-area questions, one of each type, by METHOD.md, in parallel: all five pass `check`; each took 2.5 to 4 minutes and 50k to 65k tokens. See [runs/2026-12-13-dry](runs/2026-12-13-dry) (briefs, entries with their comments, check output, built payloads). Nothing has ever been posted: there is no token yet, so `post` is tested only up to the request (`--dry-run`), and both posting endpoints answer 403 without a token, so they exist.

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

## Rules that shape it

Read 2026-12-13 from the [resources page](https://www.metaculus.com/notebooks/38928/ai-benchmark-resources/), the [rules notebook](https://www.metaculus.com/notebooks/28751/q1-ai-forecasting-benchmark-rules/) and the [Fall 2026 announcement](https://ea.greaterwrong.com/posts/hrJrsgMCwsdBuAqgQ/announcing-fall-2026-futureeval-bot-tournament).

- No human in the loop. A person may start the bot daily, but the bot itself forecasts and comments through the API; copying forecasts in by hand is not allowed.
- A bot maker may not watch the bot's forecasts on open or upcoming tournament questions and change the bot in response. So: test only in the bot testing area, and change METHOD.md only between rounds, from resolved questions.
- Every forecast needs a comment that truthfully gives the bot's reasoning; comments are made public after the question closes. An end-of-season survey is also required for a prize.
- One prize-eligible bot per person, held by an account a human created. A bot built for a for-profit with three or more people, or with company resources, wins prizes only if its code is fully open by the season's end.
- Residents of Cuba, Iran, Syria, North Korea, Russia and Ukraine are excluded; France is not. Prizes go by bank transfer through Ramp; the winner verifies identity and pays the tax.

## What was taken from where

- **Metaculus's own server code** ([github.com/Metaculus/metaculus](https://github.com/Metaculus/metaculus), BSD-2-Clause): the endpoint paths (`posts/`, `questions/bulk-forecast-comment/`, `questions/bulk-forecast-read/`, the older `questions/forecast/` and `comments/create/`), the payload fields, and the validation rules, from `questions/urls.py`, `questions/views.py`, `questions/serializers/common.py` and `comments/serializers/common.py`. The axis scaling (linear and log) and the idea of standardising a CDF come from the "CDF generation details" in its `docs/openapi.yml`; the code here is written fresh, standard library, with a 5% margin on the step floor and cap.
- **metac-bot-template** ([github.com/Metaculus/metac-bot-template](https://github.com/Metaculus/metac-bot-template)): it has no licence, so it was read for the request shapes and nothing was copied.
- **nostreambot** ([github.com/No-Stream/metaculus-bot](https://github.com/No-Stream/metaculus-bot), MIT): no code. METHOD.md takes from its research driver the lessons that a search snippet is a lead and the load-bearing claim is checked at the primary source, that events before the question opened do not count, that counts are computed from data rather than read by eye, that scheduled events in the window are searched for, and that a prediction market counts only on matching terms. Its decision log (decision-41, 2026-12-04) reports that on 85 Fall 2026 questions, agents that research beat the same model given one prompt, for all seven model pairs.

## Layout

- `forecastbot/api.py`: HTTP to the API (retries on 429 and 5xx, honours `Retry-After`)
- `forecastbot/questions.py`: posts to flat question records (groups flattened, conditionals skipped), and the markdown brief
- `forecastbot/payload.py`: payload builders and the server's rules for each type; percentiles or a probability per value to a CDF
- `forecastbot/__main__.py`: the commands
- `tests/`: payload builders against real question shapes from the bot testing area (`python3 -m unittest discover -s tests`)
- `runs/`: one folder per run: questions, briefs, entries, check output, receipts

## Known limits

- `post` has never reached the live API with a token. Before a tournament, post one bot-testing-area question and read it back.
- Conditional questions are skipped. A group's subquestions each get their own comment on the group's post.
- The API pages filter after paging and always offer a next page; fetch stops at the first empty page (seen 2026-12-13).
