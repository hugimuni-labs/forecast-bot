"""forecast-bot: fetch questions, check forecasts, post them.

    python -m forecastbot fetch TOURNAMENT [TOURNAMENT ...] [-o questions.json] [--post-ids 1,2,3]
    python -m forecastbot pending TOURNAMENT [...]          (the watcher a scheduled sense runs)
    python -m forecastbot prepare TOURNAMENT [...] --dir runs/<stamp>
    python -m forecastbot round prepare [fall-futureeval-2026] --claude-5h PCT --grok-week PCT --me grok|claude
    python -m forecastbot round post --dir RUN
    python -m forecastbot park
    python -m forecastbot brief questions.json [QUESTION_ID ...] [-d briefs/]
    python -m forecastbot check questions.json FORECASTS
    python -m forecastbot post questions.json FORECASTS [--receipts receipts.jsonl] [--dry-run]
    python -m forecastbot closed HELD_DIR [--move-to runs]  (run folders whose questions have all closed)

FORECASTS is a JSON file or a directory of one-entry q<ID>.json files.

The forecasting itself is done by a reader (an agent body) between `round prepare`
and `round post`, following METHOD.md. This tool never forecasts. `round prepare`
names each question's engine; the body forecasts only its own, then molts if the
other engine still has questions. `round post` checks, posts, moves closed run
folders into the repo and commits them. Publishing stays a separate call.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import api, payload, questions
from . import round as rnd

# The repository this package was imported from. round post commits closed run
# folders here whatever the caller's working directory is: a body that runs it
# from another checkout (its marked call cannot start with a cd) must not commit
# the folders into that checkout (2026-12-15 04:42Z, they landed in another repo).
REPO_ROOT = Path(__file__).resolve().parents[1]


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
        # Missed and error lines below are not held for this. Only `pending` waits
        # until the earliest question is inside the prepare skip plus 70 minutes.
        if not rnd.keep_pending([minutes_left(r) for r in recs], a.min_minutes):
            recs = []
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
    engines = _load_engines(a.engines) if getattr(a, "engines", None) else {}
    if engines:
        bare = [r[1]["question_id"] for r in good if r[1]["question_id"] not in engines]
        if bare:
            print("error: no engine assigned for " + " ".join(f"q{q}" for q in bare), file=sys.stderr)
            return 2
    receipts = open(a.receipts, "a") if a.receipts else None
    failed = 0
    try:
        for entry, rec, body, com, warn, _ in good:
            qid = rec["question_id"]
            line = {"at": _now(), "question_id": qid, "post_id": rec["post_id"], "url": rec["url"],
                    "type": rec["type"], "sent": payload.summary(body, rec)}
            assigned = engines.get(qid)
            if assigned:
                line["engine"] = assigned["engine"]
                if assigned.get("fallback"):
                    line["fallback"] = True
                    if assigned.get("fallback_reason"):
                        line["fallback_reason"] = assigned["fallback_reason"]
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
            tag = ""
            if "engine" in line:
                tag = f" engine={line['engine']}" + (" fallback" if line.get("fallback") else "")
                if line.get("fallback_reason"):
                    tag += f" ({line['fallback_reason']})"
            print(f"{line['status']:<28} q{qid}{tag} {line['sent']}")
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


def _load_engines(path: str) -> dict[int, dict]:
    data = json.loads(Path(path).read_text())
    return {int(row["question_id"]): row for row in data["questions"]}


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


def cmd_round_prepare(a) -> int:
    """Phase one: a run folder, one brief each, and the engine that forecasts it."""
    if a.me not in ("grok", "claude"):
        print("--me is grok or claude", file=sys.stderr)
        return 2
    outside = [t for t in a.tournament if t not in rnd.SEASON_TOURNAMENTS]
    if outside:
        print(f"error: the season is {' '.join(rnd.SEASON_TOURNAMENTS)} only; not {' '.join(outside)}",
              file=sys.stderr)
        return 2
    token = api.token_from_env()
    if not token and not a.anonymous:
        print("METACULUS_TOKEN is not set (or pass --anonymous to prepare without filtering)", file=sys.stderr)
        return 2
    d = Path(a.dir) if a.dir else rnd.HELD_DIR / rnd.stamp(datetime.now(timezone.utc))
    if (d / "questions.json").exists():
        print(f"error: {d} already holds a round; pass that --dir to round post, do not prepare again", file=sys.stderr)
        return 2
    made_dir = not d.exists()
    (d / "briefs").mkdir(parents=True, exist_ok=True)
    (d / "entries").mkdir(exist_ok=True)
    recs, skipped, _ = gather(a.tournament, token, a.min_minutes, pending=bool(token))
    recs.sort(key=lambda r: r.get("scheduled_close_time") or "")
    if a.limit:
        recs = recs[: a.limit]
    (d / "questions.json").write_text(json.dumps(
        {"fetched_at": _now(), "tournament": a.tournament, "authenticated": bool(token),
         "skipped": skipped, "questions": recs}, indent=1, ensure_ascii=False) + "\n")
    if not recs:
        # An empty questions list counts as closed, so a no-op round must not leave a folder.
        if made_dir:
            shutil.rmtree(d)
        else:
            (d / "questions.json").unlink(missing_ok=True)
            shutil.rmtree(d / "briefs", ignore_errors=True)
            shutil.rmtree(d / "entries", ignore_errors=True)
        print("dir -")
        print("nothing pending")
        print(f"mine {a.me}: -")
        print("other: -")
        return 0
    print(f"dir {d}")
    assignments = [rnd.assign_engine(r["question_id"], a.claude_5h, a.grok_week) for r in recs]
    (d / "engines.json").write_text(json.dumps(
        {"claude_5h_pct": a.claude_5h, "grok_week_pct": a.grok_week, "me": a.me,
         "questions": assignments}, indent=1) + "\n")
    by_id = {row["question_id"]: row for row in assignments}
    for r in recs:
        qid = r["question_id"]
        brief = d / "briefs" / f"q{qid}.md"
        brief.write_text(questions.brief(r))
        row = by_id[qid]
        fallback = f" fallback ({row['fallback_reason']})" if row["fallback"] else ""
        print(f"q{qid} {r['type']} closes {r['scheduled_close_time']} "
              f"({minutes_left(r):.0f} min) engine {row['engine']}{fallback} brief {brief}")
    mine = [row for row in assignments if row["engine"] == a.me]
    other: dict[str, list] = {}
    for row in assignments:
        if row["engine"] != a.me:
            other.setdefault(row["engine"], []).append(row)

    def names(rows: list) -> str:
        return " ".join(f"q{row['question_id']}" for row in rows) or "-"

    print(f"mine {a.me}: {names(mine)}")
    if not other:
        print("other: -")
    else:
        for engine, rows in other.items():
            print(f"other {engine}: {names(rows)}")
    return 0


def cmd_round_post(a) -> int:
    """Phase two: check, post, move folders whose questions have closed, commit those."""
    code = 0
    if a.dir:
        d = Path(a.dir)
        engines = d / "engines.json"
        if not engines.is_file():
            print(f"error: {engines} is missing; round prepare writes it", file=sys.stderr)
            return 2
        questions = d / "questions.json"
        entries = d / "entries"
        check = io_capture(["check", str(questions), str(entries)])
        (d / "check.txt").write_text(check[1])
        print(check[1], end="")
        if any(entries.glob("*.json")):
            code = main([
                "post", str(questions), str(entries),
                "--receipts", str(d / "receipts.jsonl"),
                "--engines", str(engines),
                "--min-minutes", str(a.min_minutes),
            ])
    held = Path(a.held) if a.held else (str(Path(a.dir).parent) if a.dir else str(rnd.HELD_DIR))
    move_to = Path(a.move_to).resolve()
    repo = Path(a.repo).resolve()
    if repo != move_to and repo not in move_to.parents:
        print(f"refused: --move-to {move_to} is outside --repo {repo}", file=sys.stderr)
        return 2
    moved_out, moved_err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(moved_out), contextlib.redirect_stderr(moved_err):
        closed_code = main(["closed", str(held), "--move-to", str(move_to)])
    if moved_err.getvalue():
        print(moved_err.getvalue(), file=sys.stderr, end="")
    if closed_code != 0:
        return closed_code
    for line in moved_out.getvalue().splitlines():
        folder = Path(line.strip())
        if not folder.is_dir():
            continue
        sha = rnd.commit_paths(repo, [folder], rnd.run_commit_message(folder))
        if sha:
            print(f"committed {sha} {folder}")
    if any(moved_out.getvalue().splitlines()):
        print("publish stays a separate call: brnrd runtime publish forecast-bot")
    return code


def io_capture(argv: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main(argv)
    return code, buf.getvalue()


def cmd_park(a) -> int:
    """Stop and start the watcher, then print the two park commands from its first line.

    The parks themselves are not run here. Each is a separate call.
    """
    ledger = Path(a.ledger) if a.ledger else rnd.default_ledger_file()
    offset = rnd.append_offset(ledger)
    hours = rnd.hours_until(datetime.now(timezone.utc))
    if hours <= 0:
        print("season has ended; not starting the watcher", file=sys.stderr)
        return 0
    stop = subprocess.run(
        ["brnrd", "runtime", "sense", "watch", "--stop"], capture_output=True, text=True)
    stop_text = (stop.stdout or "") + (stop.stderr or "")
    if stop.returncode != 0 and "no sense" not in stop_text:
        print(stop_text, file=sys.stderr, end="")
        return stop.returncode
    if stop_text.strip():
        print(stop_text, file=sys.stderr, end="" if stop_text.endswith("\n") else "\n")
    start = subprocess.run(
        rnd.sense_start_argv(hours, a.checkout, a.token_file), capture_output=True, text=True)
    start_text = (start.stdout or "") + (start.stderr or "")
    if start_text.strip():
        print(start_text, file=sys.stderr, end="" if start_text.endswith("\n") else "\n")
    if start.returncode != 0:
        return start.returncode
    fact = rnd.wait_first_said(ledger, offset, a.sense, a.timeout)
    if fact is None:
        # The loom writes no sense.said for a pass that printed nothing, so a
        # quiet first pass (nothing near close, no miss) never gives a first
        # line (2026-12-15 04:45Z). A run that is still alive parks with an
        # empty <known>: a later pending line wakes the rounds, and an old miss
        # printed late costs at most one guard wake.
        run = rnd.run_from_start(start_text)
        if run is None or rnd.run_exited_after(ledger, offset, run):
            print(f"error: no first line from {a.sense} within {a.timeout:.0f}s", file=sys.stderr)
            return 1
        print(f"quiet: {run} said nothing within {a.timeout:.0f}s; known is empty", file=sys.stderr)
        sys.stdout.write(rnd.park_report(""))
        return 0
    sys.stdout.write(rnd.park_report(str((fact.get("data") or {}).get("line") or "")))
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
    w.add_argument("--min-minutes", type=float, default=rnd.PREPARE_MIN_MINUTES,
                   help="ignore questions closing sooner than this; pending wakes only once the earliest is within this plus 70 minutes")
    w.add_argument("--missed-hours", type=float, default=24, help="report questions closed this recently with no forecast")
    w.set_defaults(fn=cmd_pending)

    r = sub.add_parser("prepare", help="first half of a round: pending questions and their briefs in one folder")
    r.add_argument("tournament", nargs="+")
    r.add_argument("--dir", required=True)
    r.add_argument("--min-minutes", type=float, default=rnd.PREPARE_MIN_MINUTES, help="skip questions closing sooner than this")
    r.add_argument("--limit", type=int, default=0, help="at most this many questions")
    r.add_argument("--anonymous", action="store_true", help="allow running without a token (no filtering of ours)")
    r.set_defaults(fn=cmd_prepare)

    n = sub.add_parser("round", help="a round's scripted half: prepare, then check, post, closed, commit")
    nsub = n.add_subparsers(dest="phase", required=True)
    np = nsub.add_parser("prepare", help="pending questions, a brief each, and the engine that forecasts it")
    np.add_argument("tournament", nargs="*", default=list(rnd.SEASON_TOURNAMENTS),
                    help="default and only accepted value: " + " ".join(rnd.SEASON_TOURNAMENTS))
    np.add_argument("--dir", help="run folder; default is a new stamp under ~/.cache/forecast-bot/runs")
    np.add_argument("--min-minutes", type=float, default=rnd.PREPARE_MIN_MINUTES)
    np.add_argument("--limit", type=int, default=12, help="at most this many questions, soonest close first")
    np.add_argument("--anonymous", action="store_true")
    np.add_argument("--claude-5h", type=float, required=True, help="claude's 5-hour window, percent left")
    np.add_argument("--grok-week", type=float, required=True, help="grok's week, percent left")
    np.add_argument("--me", required=True, help="this body's engine: grok or claude")
    np.set_defaults(fn=cmd_round_prepare)
    no = nsub.add_parser("post", help="check, post, move closed folders into the repo, commit them")
    no.add_argument("--dir", help="the run folder round prepare printed; omit when there was nothing to forecast")
    no.add_argument("--held", help="folder of runs still waiting for close; default is the parent of --dir")
    no.add_argument("--move-to", default=str(REPO_ROOT / "runs"), help="where closed folders are committed from; default is runs/ in the repo this package came from")
    no.add_argument("--repo", default=str(REPO_ROOT), help="git repository that receives the commit; default is the repo this package came from; nothing is pushed")
    no.add_argument("--min-minutes", type=float, default=5)
    no.set_defaults(fn=cmd_round_post)

    pk = sub.add_parser("park", help="restart the watcher and print the two park commands")
    pk.add_argument("--ledger", help="facts jsonl; default is this install's loom ledger")
    pk.add_argument("--timeout", type=float, default=90)
    pk.add_argument("--checkout", default=str(rnd.CHECKOUT))
    pk.add_argument("--token-file", default=str(rnd.TOKEN_FILE))
    pk.add_argument("--sense", default=rnd.SENSE)
    pk.set_defaults(fn=cmd_park)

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
    s.add_argument("--engines", help="engines.json from round prepare; every receipt then names its engine")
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
