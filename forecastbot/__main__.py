"""forecast-bot: fetch questions, check forecasts, post them.

    python -m forecastbot fetch TOURNAMENT [TOURNAMENT ...] [-o questions.json] [--post-ids 1,2,3]
    python -m forecastbot pending TOURNAMENT [...]          (the watcher a scheduled sense runs)
    python -m forecastbot prepare TOURNAMENT [...] --dir runs/<stamp>
    python -m forecastbot brief questions.json [QUESTION_ID ...] [-d briefs/]
    python -m forecastbot check questions.json FORECASTS
    python -m forecastbot post questions.json FORECASTS [--receipts receipts.jsonl] [--dry-run]
    python -m forecastbot closed HELD_DIR [--move-to runs]  (run folders whose questions have all closed)

FORECASTS is a JSON file or a directory of one-entry q<ID>.json files.

The forecasting itself is done by a reader (an agent body) between `brief`
and `check`, following METHOD.md. This tool never forecasts.
"""

from __future__ import annotations

import argparse
import json
import shutil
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


def minutes_left(rec: dict, now: datetime | None = None) -> float:
    close = rec.get("scheduled_close_time")
    if not close:
        return float("inf")
    now = now or datetime.now(timezone.utc)
    return (datetime.fromisoformat(close.replace("Z", "+00:00")) - now).total_seconds() / 60


def live_forecast_ids(qids: list[int], token: str) -> set[int]:
    """Questions on which the token's account has a forecast still standing."""
    now = datetime.now(timezone.utc).timestamp()
    out = set()
    for qid, fcs in api.my_forecasts(qids, token).items():
        if any(f.get("end_time") is None or f["end_time"] > now for f in fcs):
            out.add(qid)
    return out


def gather(tournaments, token, min_minutes=0.0, pending=False):
    """Open questions of the tournaments: (records, skipped notes, post count).
    `pending` drops what the token's account already forecast; `min_minutes`
    drops what closes sooner than that."""
    recs, skipped, n_posts, seen = [], [], 0, set()
    for t in tournaments:
        posts = api.list_open_posts(t, token=token)
        r, sk = questions.records_from_posts(posts)
        n_posts += len(posts)
        skipped += sk
        for rec in r:
            if rec["question_id"] not in seen:  # a question can sit in two projects
                seen.add(rec["question_id"])
                recs.append({**rec, "tournament": t})
    if min_minutes:
        for rec in [r for r in recs if minutes_left(r) < min_minutes]:
            skipped.append(f"q{rec['question_id']}: closes in {minutes_left(rec):.0f} min, too soon")
            recs.remove(rec)
    if pending and token and recs:
        mine = live_forecast_ids([r["question_id"] for r in recs], token)
        recs = [r for r in recs if r["question_id"] not in mine]
    return recs, skipped, n_posts


def cmd_fetch(a) -> int:
    if not a.tournament and not a.post_ids:
        print("name a tournament (or --post-ids)", file=sys.stderr)
        return 2
    token = api.token_from_env()
    if a.post_ids:
        posts = [api.get_post(int(p), token=token) for p in a.post_ids.split(",")]
        recs, skipped = questions.records_from_posts(posts)
        n_posts = len(posts)
    else:
        recs, skipped, n_posts = gather(a.tournament, token, a.min_minutes, a.pending)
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


def cmd_pending(a) -> int:
    """The watcher a scheduled sense runs: one line per question that needs a
    forecast, one per question that closed in the last hours without one, and
    nothing at all when there is nothing to do. It never fails silently: any
    error is a line too. No model is involved, so a quiet run costs no tokens."""
    token = api.token_from_env()
    if not token:
        print("error: no Metaculus token (METACULUS_TOKEN or METACULUS_TOKEN_FILE)")
        return 0
    try:
        recs, _, _ = gather(a.tournament, token, a.min_minutes, pending=True)
        for r in recs:
            print(f"pending q{r['question_id']} {r['type']} closes {r['scheduled_close_time']} ({r['tournament']})")
        if a.missed_hours:
            now = datetime.now(timezone.utc)
            closed = []
            for t in a.tournament:
                for rec in questions.records_from_posts(api.list_recent_closed_posts(t, token), now=now, open_only=False)[0]:
                    ago = -minutes_left(rec, now) / 60
                    if 0 <= ago <= a.missed_hours:
                        closed.append(rec)
            if closed:
                mine = _any_forecast_ids([r["question_id"] for r in closed], token)
                for r in closed:
                    if r["question_id"] not in mine:
                        print(f"missed q{r['question_id']} closed {r['scheduled_close_time']}")
    except api.ApiError as e:
        print(f"error: {e}"[:300])
    return 0


def _any_forecast_ids(qids, token) -> set[int]:
    return {q for q, fcs in api.my_forecasts(qids, token).items() if fcs}


def cmd_prepare(a) -> int:
    """First half of a round: the pending questions, briefed, in one run folder."""
    token = api.token_from_env()
    if not token and not a.anonymous:
        print("METACULUS_TOKEN is not set (or pass --anonymous to prepare without filtering)", file=sys.stderr)
        return 2
    d = Path(a.dir)
    (d / "briefs").mkdir(parents=True, exist_ok=True)
    (d / "entries").mkdir(exist_ok=True)
    recs, skipped, _ = gather(a.tournament, token, a.min_minutes, pending=bool(token))
    if a.limit:
        recs = recs[: a.limit]
    (d / "questions.json").write_text(json.dumps(
        {"fetched_at": _now(), "tournament": a.tournament, "authenticated": bool(token),
         "skipped": skipped, "questions": recs}, indent=1, ensure_ascii=False) + "\n")
    if not recs:
        print("nothing pending")
        return 0
    for r in recs:
        (d / "briefs" / f"q{r['question_id']}.md").write_text(questions.brief(r))
        print(f"q{r['question_id']} {r['type']} closes {r['scheduled_close_time']} "
              f"({minutes_left(r):.0f} min) brief {d / 'briefs' / ('q%d.md' % r['question_id'])}")
    print(f"{len(recs)} to forecast; post before {min(r['scheduled_close_time'] for r in recs)}")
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
            left = minutes_left(rec)
            if left < a.min_minutes:
                line["status"] = f"refused: closes in {left:.0f} min"
            elif a.dry_run:
                line["status"] = "dry-run"
                print(json.dumps({"forecast": body, "comment": com})[:400])
            elif existing.get(qid):
                line["status"] = "skipped: already forecast"
                line["existing_start_time"] = _iso(existing[qid][-1].get("start_time"))
            else:
                try:
                    api.submit_forecast_and_comment(body, com, token)
                except api.ApiError as e:
                    line["status"] = f"failed: HTTP {e.status}"
                    line["error"] = e.body[:1000]
                    failed += 1
                else:
                    # The post is in; a failing read-back must not call it failed.
                    try:
                        back = api.my_forecasts([qid], token).get(qid) or []
                    except api.ApiError as e:
                        back = None
                        line["status"] = "posted, read-back failed"
                        line["error"] = str(e)[:500]
                    if back:
                        latest = back[-1]
                        line["status"] = "posted"
                        line["read_back_start_time"] = _iso(latest.get("start_time"))
                        line["read_back"] = _readback_summary(latest, rec)
                    elif back == []:
                        line["status"] = "sent, but no forecast read back"
                        failed += 1
            print(f"{line['status']:<28} q{qid} {line['sent']}")
            if receipts:
                receipts.write(json.dumps(line, ensure_ascii=False) + "\n")
                receipts.flush()
    finally:
        if receipts:
            receipts.close()
    entered = {r[0].get("question_id") for r in rows}
    missing = [q for q in qs if q not in entered]
    if missing:
        print(f"{len(missing)} questions in {a.questions} have no entry: " + " ".join(f"q{q}" for q in missing))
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


def _utc(stamp: str) -> datetime:
    """An API time as aware UTC: Z or an offset, with or without fractions; none means UTC."""
    dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def closed_folders(held: Path, now: datetime | None = None) -> list[Path]:
    """Run folders under ``held`` whose questions have all passed their scheduled
    close: the ones that may go public. A folder without questions.json, or with an
    unreadable one, is never closed, and says so on stderr: a folder skipped in
    silence would stay private for ever without anyone noticing."""
    now = now or datetime.now(timezone.utc)
    out = []
    for d in sorted(p for p in held.iterdir() if p.is_dir()) if held.is_dir() else []:
        try:
            qs = json.loads((d / "questions.json").read_text())["questions"]
            last = max((_utc(q["scheduled_close_time"]) for q in qs), default=None)
        except (OSError, ValueError, KeyError, TypeError) as e:
            print(f"skipped {d}: {type(e).__name__}: {e}", file=sys.stderr)
            continue
        if last is None or last <= now:
            out.append(d)
    return out


def cmd_closed(a) -> int:
    """Held run folders whose questions have all closed, one path per line; with
    --move-to, each is moved there (a folder already there is refused)."""
    held = Path(a.held)
    for d in closed_folders(held):
        if a.move_to:
            dest = Path(a.move_to) / d.name
            if dest.exists():
                print(f"error: {dest} exists; {d} left where it is", file=sys.stderr)
                return 1
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(d), str(dest))  # the hold and the repo may sit on different volumes
            print(dest)
        else:
            print(d)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="forecastbot", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fetch", help="open questions of a tournament to one JSON file")
    f.add_argument("tournament", nargs="*", default=[],
                   help="one or more tournament ids or slugs (minibench 33121 bot-testing-area)")
    f.add_argument("-o", "--output", default="questions.json")
    f.add_argument("--post-ids", help="comma-separated post ids instead of the whole tournament")
    f.add_argument("--pending", action="store_true", help="drop questions this account already forecast (needs the token)")
    f.add_argument("--min-minutes", type=float, default=0, help="drop questions closing sooner than this")
    f.set_defaults(fn=cmd_fetch)

    w = sub.add_parser("pending", help="the watcher: pending, missed and error lines, nothing when idle")
    w.add_argument("tournament", nargs="+")
    w.add_argument("--min-minutes", type=float, default=20, help="ignore questions closing sooner than this")
    w.add_argument("--missed-hours", type=float, default=24, help="report questions closed this recently with no forecast")
    w.set_defaults(fn=cmd_pending)

    r = sub.add_parser("prepare", help="first half of a round: pending questions and their briefs in one folder")
    r.add_argument("tournament", nargs="+")
    r.add_argument("--dir", required=True)
    r.add_argument("--min-minutes", type=float, default=20, help="skip questions closing sooner than this")
    r.add_argument("--limit", type=int, default=0, help="at most this many questions")
    r.add_argument("--anonymous", action="store_true", help="allow running without a token (no filtering of ours)")
    r.set_defaults(fn=cmd_prepare)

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
    s.add_argument("--min-minutes", type=float, default=5, help="refuse to post a question closing sooner than this")
    s.set_defaults(fn=cmd_post)

    k = sub.add_parser("closed", help="held run folders whose questions have all closed")
    k.add_argument("held", help="the folder rounds are written to until they close")
    k.add_argument("--move-to", help="move each closed folder into this directory (the repo's runs/)")
    k.set_defaults(fn=cmd_closed)

    a = p.parse_args(argv)
    try:
        return a.fn(a)
    except api.ApiError as e:
        print(f"API error: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
