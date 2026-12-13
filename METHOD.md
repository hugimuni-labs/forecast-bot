# Method: how one question is forecast

Version 1.2, 2026-12-14. This page is the forecaster. It is judged by scores, so change it freely, but only between rounds and only from resolved questions: the rules forbid watching the bot's forecasts on open questions and changing the bot in response.

You get one brief (`q<ID>.md`): the question, its resolution criteria, fine print, close time and bounds. You write one entry file. You have a web search and a page reader. Spend about 10 to 15 lookups; stop when the next one would not move your number by more than a few points.

## 1. Read what resolves it

Write one line: what exactly makes it Yes, or which number on which source on which date. Note today's date, the close date and the resolve date. Fine print beats the title. Check which events count: one before the question opened counts only if the criteria include it (a running total, a list fixed when it was written). When it is unclear, say so in the comment and price the doubt.

## 2. First guess, then what would move it

Before searching, give yourself a number from what you know and write it in the entry as `first_guess` (same shape as the forecast); list the two to four facts that would move it most. The search is for those facts, not for the topic. The first guess is kept so the scores can later show what research added.

## 3. Base rate first

Find the reference class and count it: how often does this kind of thing happen in a window this long? Prefer a number you computed from data to one you remember. For a numeric question, find the latest value from the source the criteria name, with its as-of date, and how far it moved over past windows as long as the time left; that spread is the width of your distribution.

## 4. Then the news

What changed in the last weeks, and what is scheduled inside the window (votes, deadlines, releases, meetings)? Read the primary source the criteria name and quote its current state. A search snippet is a lead, never a fact; the question's own background text may be stale. If a prediction market (Polymarket, Kalshi, Manifold) or a public Metaculus question asks the same question on the same terms, weigh it heavily and say how its terms differ. The tournament question's own community forecast is hidden from bots; do not look for it.

## 5. Near the deadline

Little time left favours the status quo. If something must happen within the window and nothing is scheduled, the chance falls with every day. If the record already decides it, say so and go to the edge (see below).

## 6. The numbers

- Binary: never 0 or 1. Stay between 3% and 97% unless the record settles it; then 1% or 99%. A confident miss costs far more than a confident hit gains.
- Multiple choice: every option at least 1%; probabilities sum to 1.
- Numeric and date: at least five percentiles (5, 25, 50, 75, 95); add more (1, 10, 90, 99) where the shape needs them. Make the 5 to 95 range as wide as real past moves over the same time, then a bit wider. Check the tails against the bounds: an open bound means outcomes beyond it are possible. If some values are no longer possible, say so with `lowest` or `highest`; on a date question `lowest` is today unless you set it. The server spreads at least 1% evenly over the whole range whatever you write.
- Discrete counts: a probability per value (`pmf`) when there are few values; percentiles otherwise.

## 7. The comment

The rules require a comment that truthfully gives the reasoning; it is made public after the question closes. 150 to 400 words, plain: what the question turns on, the base rate with its numbers and source, the news that moved you, the main uncertainty, the final forecast. Nothing you did not check. Name sources by name and date.

## 8. The entry

One JSON object in its own file, then, from the repository root, `python3 -m forecastbot check <questions.json> <your entry file>` until it prints OK:

```json
{"question_id": 43332, "probability": 0.04, "first_guess": {"probability": 0.03}, "comment": "..."}
{"question_id": 46450, "probabilities": {"Democratic Party": 0.52, "Republican Party": 0.46, "Other": 0.02}, "comment": "..."}
{"question_id": 43325, "percentiles": {"5": -22, "25": -17, "50": -14.5, "75": -12, "95": -8}, "comment": "..."}
{"question_id": 43322, "pmf": {"0": 0.1, "1": 0.3, "2": 0.3, "3": 0.2, "4": 0.1}, "comment": "..."}
{"question_id": 43326, "percentiles": {"5": "2027-01-20", "50": "2027-09-01", "95": "2030-06-01"}, "comment": "..."}
```

Date values are ISO dates. For discrete questions with open bounds, `below` and `above` give the mass beyond them.
