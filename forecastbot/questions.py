"""Turn Metaculus posts into flat question records a forecaster can read.

A post holds one question, a group of questions (each forecast on its own),
or a conditional pair. Groups are flattened, one record per open subquestion;
conditionals are skipped (the bot tournaments have not used them).
"""

from __future__ import annotations

from datetime import datetime, timezone

TYPES = ("binary", "multiple_choice", "numeric", "discrete", "date")
SITE = "https://www.metaculus.com"


def _scaling(q: dict) -> dict | None:
    s = q.get("scaling") or {}
    if q.get("type") not in ("numeric", "discrete", "date"):
        return None
    return {
        "range_min": s.get("range_min"),
        "range_max": s.get("range_max"),
        "nominal_min": s.get("nominal_min"),
        "nominal_max": s.get("nominal_max"),
        "zero_point": s.get("zero_point"),
        "open_lower_bound": bool(s.get("open_lower_bound", q.get("open_lower_bound"))),
        "open_upper_bound": bool(s.get("open_upper_bound", q.get("open_upper_bound"))),
        "inbound_outcome_count": s.get("inbound_outcome_count") or q.get("inbound_outcome_count") or 200,
    }


def _record(post: dict, q: dict, group: dict | None) -> dict:
    """One question record. For a group subquestion the group's text is the
    question's text and the subquestion's label says which member it is."""
    text_src = group if group else q
    rec = {
        "question_id": q["id"],
        "post_id": post["id"],
        "url": f"{SITE}/questions/{post['id']}/",
        "type": q.get("type"),
        "title": post.get("title") if not group else f"{post.get('title')} [{q.get('label') or q.get('title')}]",
        "group_label": q.get("label") if group else None,
        "description": text_src.get("description") or q.get("description") or "",
        "resolution_criteria": text_src.get("resolution_criteria") or q.get("resolution_criteria") or "",
        "fine_print": text_src.get("fine_print") or q.get("fine_print") or "",
        "unit": q.get("unit") or "",
        "options": q.get("options"),
        "all_options_ever": q.get("all_options_ever") or q.get("options"),
        "scaling": _scaling(q),
        "open_time": q.get("open_time"),
        "scheduled_close_time": q.get("scheduled_close_time"),
        "scheduled_resolve_time": q.get("scheduled_resolve_time"),
        "nr_forecasters": post.get("nr_forecasters"),
        "status": q.get("status"),
    }
    latest = ((q.get("my_forecasts") or {}).get("latest") or {})
    rec["my_forecast_start_time"] = latest.get("start_time")
    return rec


def _is_open(q: dict, now: datetime) -> bool:
    if q.get("status") != "open":
        return False
    close = q.get("scheduled_close_time")
    if close:
        try:
            if datetime.fromisoformat(close.replace("Z", "+00:00")) <= now:
                return False
        except ValueError:
            pass
    return True


def records_from_posts(posts: list[dict], now: datetime | None = None, open_only: bool = True) -> tuple[list[dict], list[str]]:
    """(records, skipped notes). `open_only=False` keeps closed questions too."""
    now = now or datetime.now(timezone.utc)
    out, skipped = [], []
    for post in posts:
        if post.get("question"):
            pairs = [(post["question"], None)]
        elif post.get("group_of_questions"):
            g = post["group_of_questions"]
            pairs = [(q, g) for q in g.get("questions", [])]
        elif post.get("conditional"):
            skipped.append(f"post {post['id']}: conditional, not supported")
            continue
        else:
            skipped.append(f"post {post['id']}: no question in post")
            continue
        for q, g in pairs:
            if q.get("type") not in TYPES:
                skipped.append(f"post {post['id']} q {q.get('id')}: type {q.get('type')!r} not supported")
                continue
            if open_only and not _is_open(q, now):
                continue
            out.append(_record(post, q, g))
    out.sort(key=lambda r: (r["scheduled_close_time"] or "", r["question_id"]))
    return out, skipped


def brief(rec: dict, today: str | None = None) -> str:
    """A question as markdown, for the forecasting body to read."""
    today = today or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%MZ")
    lines = [
        f"# {rec['title']}",
        "",
        f"- question {rec['question_id']} · post {rec['post_id']} · {rec['url']}",
        f"- type: {rec['type']}" + (f" · unit: {rec['unit']}" if rec.get("unit") else ""),
        f"- opened {rec['open_time']} · forecasts close {rec['scheduled_close_time']} · resolves {rec['scheduled_resolve_time']}",
        f"- today: {today}",
    ]
    if rec["type"] == "multiple_choice":
        lines.append(f"- options: {', '.join(repr(o) for o in rec['options'])}")
    s = rec.get("scaling")
    if s:
        lo = "open" if s["open_lower_bound"] else "closed"
        hi = "open" if s["open_upper_bound"] else "closed"
        if rec["type"] == "date":
            lo_d = datetime.fromtimestamp(s["range_min"], timezone.utc).date()
            hi_d = datetime.fromtimestamp(s["range_max"], timezone.utc).date()
            lines.append(f"- range: {lo_d} ({lo}) to {hi_d} ({hi})")
        else:
            lo_v = s["nominal_min"] if s["nominal_min"] is not None else s["range_min"]
            hi_v = s["nominal_max"] if s["nominal_max"] is not None else s["range_max"]
            lines.append(
                f"- range: {lo_v} ({lo}) to {hi_v} ({hi})"
                + (f" · log scale, zero point {s['zero_point']}" if s.get("zero_point") is not None else "")
                + (f" · {s['inbound_outcome_count']} outcomes" if rec["type"] == "discrete" else "")
            )
    lines += [
        "",
        "## Resolution criteria",
        rec["resolution_criteria"].strip() or "(none given)",
        "",
        "## Fine print",
        rec["fine_print"].strip() or "(none given)",
        "",
        "## Background",
        rec["description"].strip() or "(none given)",
        "",
    ]
    return "\n".join(lines)
