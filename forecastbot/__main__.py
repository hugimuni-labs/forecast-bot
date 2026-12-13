"""forecast-bot: fetch questions, check forecasts, post them.

    python -m forecastbot fetch TOURNAMENT [TOURNAMENT ...] [-o questions.json] [--post-ids 1,2,3]
    python -m forecastbot brief questions.json [QUESTION_ID ...] [-d briefs/]
    python -m forecastbot check questions.json FORECASTS
    python -m forecastbot post questions.json FORECASTS [--receipts receipts.jsonl] [--dry-run]

FORECASTS is a JSON file or a directory of one-entry q<ID>.json files.

The forecasting itself is done by a reader (an agent body) between `brief`
and `check`, following METHOD.md. This tool never forecasts.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import api, payload, questions


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_questions(path: str) -> dict[int, dict]:
    data = json.loads(Path(path).read_text())
    return {q["question_id"]: q for q in data["questions"]}


def _load_forecasts(path: str) -> list[dict]:
    """A forecasts file ({"forecasts": [...]} or a list), or a directory of
    one-entry files (q<ID>.json), so bodies forecasting in parallel never
    write the same file."""
    p = Path(path)
    if p.is_dir():
        return [json.loads(f.read_text()) for f in sorted(p.glob("*.json"))]
    data = json.loads(p.read_text())
    if isinstance(data, dict):
        return data["forecasts"] if "forecasts" in data else [data]
    return data


def cmd_fetch(a) -> int:
    if not a.tournament and not a.post_ids:
        print("name a tournament (or --post-ids)", file=sys.stderr)
        return 2
    token = api.token_from_env()
    recs, skipped, n_posts, seen = [], [], 0, set()
    if a.post_ids:
        posts = [api.get_post(int(p), token=token) for p in a.post_ids.split(",")]
        r, skipped = questions.records_from_posts(posts)
        recs, n_posts = r, len(posts)
    else:
        for t in a.tournament:
            posts = api.list_open_posts(t, token=token)
            r, sk = questions.records_from_posts(posts)
            n_posts += len(posts)
            skipped += sk
            for rec in r:
                if rec["question_id"] not in seen:  # a question can sit in two projects
                    seen.add(rec["question_id"])
                    recs.append({**rec, "tournament": t})
    out = {
        "fetched_at": _now(),
        "tournament": a.tournament,
        "authenticated": bool(token),
        "skipped": skipped,
        "questions": recs,
    }
    Path(a.output).write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    print(f"{len(recs)} open questions from {n_posts} posts -> {a.output}")
    if not recs and not token:
        print("  none open to an anonymous reader: bots-only tournaments show open questions"
              " only with a bot's token (METACULUS_TOKEN); seen 2026-12-13 on 33121")
    for r in recs:
        mine = " (already forecast)" if r.get("my_forecast_start_time") else ""
        print(f"  q{r['question_id']:<7} {r['type']:<15} closes {r['scheduled_close_time']}  {r['title'][:70]}{mine}")
    for s in skipped:
        print(f"  skipped: {s}")
    return 0


def cmd_brief(a) -> int:
    qs = _load_questions(a.questions)
    ids = [int(i) for i in a.ids] if a.ids else list(qs)
    if a.dir:
        Path(a.dir).mkdir(parents=True, exist_ok=True)
    for qid in ids:
        if qid not in qs:
            print(f"q{qid}: not in {a.questions}", file=sys.stderr)
            return 1
        text = questions.brief(qs[qid])
        if a.dir:
            p = Path(a.dir) / f"q{qid}.md"
            p.write_text(text)
            print(p)
        else:
            print(text)
    return 0


def build_all(qs: dict[int, dict], forecasts: list[dict]):
    """[(entry, rec, forecast payload, comment payload, warnings, error)]"""
    rows, seen = [], set()
    for entry in forecasts:
        qid = entry.get("question_id")
        rec = qs.get(qid)
        if rec is None:
            rows.append((entry, None, None, None, [], f"question {qid} is not in the questions file"))
            continue
        if qid in seen:
            rows.append((entry, rec, None, None, [], "a second forecast for the same question"))
            continue
        seen.add(qid)
        try:
            body, warn = payload.build(entry, rec)
            com = payload.comment(entry, rec, body)
            rows.append((entry, rec, body, com, warn, None))
        except payload.ForecastError as e:
            rows.append((entry, rec, None, None, [], str(e)))
    return rows


def cmd_check(a) -> int:
    qs = _load_questions(a.questions)
    rows = build_all(qs, _load_forecasts(a.forecasts))
    bad = 0
    for entry, rec, body, com, warn, err in rows:
        qid = entry.get("question_id")
        kind = rec["type"] if rec else "?"
        if err:
            bad += 1
            print(f"ERR  q{qid} {kind}: {err}")
            continue
        print(f"OK   q{qid} {kind}: {payload.summary(body, rec)}")
        for w in warn:
            print(f"     warning: {w}")
    unforecast = [q for q in qs if q not in {e.get("question_id") for e in _load_forecasts(a.forecasts)}]
    print(f"{len(rows) - bad} ok, {bad} with errors, {len(unforecast)} open questions without a forecast")
    if a.payloads:
        Path(a.payloads).write_text(json.dumps(
            [{"forecast": b, "comment": c} for _, _, b, c, _, e in rows if not e], indent=1) + "\n")
    return 1 if bad else 0


def cmd_post(a) -> int:
    token = api.token_from_env()
    if not token and not a.dry_run:
        print("METACULUS_TOKEN is not set; nothing posted (use --dry-run to see the payloads)", file=sys.stderr)
        return 2
    qs = _load_questions(a.questions)
    rows = build_all(qs, _load_forecasts(a.forecasts))
    good = [r for r in rows if not r[5]]
    for entry, *_rest in [r for r in rows if r[5]]:
        print(f"refused q{entry.get('question_id')}: {_rest[-1]}")
    existing = {}
    if token and not a.update:
        now = datetime.now(timezone.utc).timestamp()
        for qid, fcs in api.my_forecasts([r[1]["question_id"] for r in good], token).items():
            live = [f for f in fcs if f.get("end_time") is None or f["end_time"] > now]
            if live:
                existing[qid] = live
    receipts = open(a.receipts, "a") if a.receipts else None
    failed = 0
    try:
        for entry, rec, body, com, warn, _ in good:
            qid = rec["question_id"]
            line = {"at": _now(), "question_id": qid, "post_id": rec["post_id"], "url": rec["url"],
                    "type": rec["type"], "sent": payload.summary(body, rec)}
            if a.dry_run:
                line["status"] = "dry-run"
                print(json.dumps({"forecast": body, "comment": com})[:400])
            elif existing.get(qid):
                line["status"] = "skipped: already forecast"
                line["existing_start_time"] = _iso(existing[qid][-1].get("start_time"))
            else:
                try:
                    api.submit_forecast_and_comment(body, com, token)
                    back = api.my_forecasts([qid], token).get(qid) or []
                    if back:
                        latest = back[-1]
                        line["status"] = "posted"
                        line["read_back_start_time"] = _iso(latest.get("start_time"))
                        line["read_back"] = _readback_summary(latest, rec)
                    else:
                        line["status"] = "sent, but no forecast read back"
                        failed += 1
                except api.ApiError as e:
                    line["status"] = f"failed: HTTP {e.status}"
                    line["error"] = e.body[:1000]
                    failed += 1
            print(f"{line['status']:<28} q{qid} {line['sent']}")
            if receipts:
                receipts.write(json.dumps(line, ensure_ascii=False) + "\n")
                receipts.flush()
    finally:
        if receipts:
            receipts.close()
    return 1 if failed or len(good) < len(rows) else 0


def _iso(ts) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _readback_summary(fc: dict, rec: dict) -> str:
    """What the API says we forecast, in the same words as what we sent."""
    vals = fc.get("forecast_values") or fc.get("continuous_cdf")
    if not vals:
        return json.dumps(fc)[:300]
    t = rec["type"]
    if t == "binary":
        return payload.summary({"probability_yes": vals[-1]}, rec)
    if t == "multiple_choice":
        opts = rec["all_options_ever"] or rec["options"]
        return payload.summary({"probability_yes_per_category": {o: v for o, v in zip(opts, vals) if v is not None}}, rec)
    return payload.summary({"continuous_cdf": vals}, rec)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="forecastbot", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fetch", help="open questions of a tournament to one JSON file")
    f.add_argument("tournament", nargs="*", default=[],
                   help="one or more tournament ids or slugs (minibench 33121 bot-testing-area)")
    f.add_argument("-o", "--output", default="questions.json")
    f.add_argument("--post-ids", help="comma-separated post ids instead of the whole tournament")
    f.set_defaults(fn=cmd_fetch)

    b = sub.add_parser("brief", help="questions as markdown for the forecaster")
    b.add_argument("questions")
    b.add_argument("ids", nargs="*")
    b.add_argument("-d", "--dir", help="write one q<ID>.md per question here")
    b.set_defaults(fn=cmd_brief)

    c = sub.add_parser("check", help="validate a forecasts file against the questions")
    c.add_argument("questions")
    c.add_argument("forecasts")
    c.add_argument("--payloads", help="also write the built API payloads here")
    c.set_defaults(fn=cmd_check)

    s = sub.add_parser("post", help="submit forecasts and comments (needs METACULUS_TOKEN)")
    s.add_argument("questions")
    s.add_argument("forecasts")
    s.add_argument("--receipts", default="receipts.jsonl")
    s.add_argument("--dry-run", action="store_true", help="build and print, send nothing")
    s.add_argument("--update", action="store_true", help="forecast again where we already have one")
    s.set_defaults(fn=cmd_post)

    a = p.parse_args(argv)
    try:
        return a.fn(a)
    except api.ApiError as e:
        print(f"API error: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
