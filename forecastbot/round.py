"""The scripted half of a round: who forecasts, when the watcher wakes, how a park is built.

The season is Fall only (fall-futureeval-2026): MiniBench was dropped on
2026-12-14 22:47Z because a round's waking body cost about eight times the gate.
A body forecasts only the questions assigned to its own engine. Even question
ids go to grok, odd ids to claude. When grok's week is under 10%, claude takes
every id and the even ids' receipts say fallback. Otherwise, when claude's
5-hour window is under 10%, the odd ids go to grok and the receipt says
fallback. The watcher stays quiet
until the earliest unforecast question is within the prepare skip plus 70
minutes, so one wake covers a batch and still leaves that margin to post.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

PREPARE_MIN_MINUTES = 20.0
PENDING_MARGIN_MINUTES = 70.0
CLAUDE_FALLBACK_BELOW_PCT = 10.0
GROK_WEEK_FALLBACK_BELOW_PCT = 10.0
SEASON_TOURNAMENTS = ("fall-futureeval-2026",)
SEASON_END = datetime(2027, 1, 7, tzinfo=timezone.utc)
SEASON_UNTIL = "2027-01-07T00:00:00Z"
SEASON_WISH = "w-2kfh1jkfpf1t"
GUARD_WISH = "w-t5u0zvrqno4w"
HELD_DIR = Path.home() / ".cache" / "forecast-bot" / "runs"
CHECKOUT = Path.home() / ".cache" / "forecast-bot" / "checkout"
TOKEN_FILE = Path.home() / ".config" / "forecast-bot" / "token"
SENSE = "forecast-bot/watch"
_QID = re.compile(r"(?:pending|missed) q(\d+)")


def assign_engine(question_id: int, claude_5h_pct: float, grok_week_pct: float = 100.0) -> dict:
    """Even ids on grok, odd ids on claude.

    Grok's week under 10%: claude takes every id, and an even id says fallback
    with that reason. Otherwise claude's 5-hour window under 10%: odd ids fall
    back to grok.
    """
    if grok_week_pct < GROK_WEEK_FALLBACK_BELOW_PCT:
        if question_id % 2 == 0:
            return {"question_id": question_id, "engine": "claude", "fallback": True,
                    "fallback_reason": "grok week under 10%"}
        return {"question_id": question_id, "engine": "claude", "fallback": False}
    if question_id % 2 == 0:
        return {"question_id": question_id, "engine": "grok", "fallback": False}
    if claude_5h_pct < CLAUDE_FALLBACK_BELOW_PCT:
        return {"question_id": question_id, "engine": "grok", "fallback": True,
                "fallback_reason": "claude 5h under 10%"}
    return {"question_id": question_id, "engine": "claude", "fallback": False}


def keep_pending(minutes_left: list[float], min_minutes: float) -> bool:
    """Wake only once the earliest question is within ``min_minutes + 70``.

    ``min_minutes`` is the prepare skip (questions closing sooner are already
    dropped). The 70 minutes between that skip and the wake is the time a round
    has to finish. An empty list does not wake.
    """
    if not minutes_left:
        return False
    return min(minutes_left) <= min_minutes + PENDING_MARGIN_MINUTES


def known_from_line(line: str) -> str:
    """Ids on a sense's first output, each followed by a space, joined by ``|``.

    That is the ``<known>`` a park's negative lookahead uses, so a miss already
    on the new run's first line does not wake anyone.
    """
    ids, seen = [], set()
    for match in _QID.finditer(line):
        qid = match.group(1)
        if qid not in seen:
            seen.add(qid)
            ids.append(qid)
    return "|".join(f"{qid} " for qid in ids)


def _missed_clause(known: str) -> str:
    if not known:
        return "missed "
    return f"missed q(?!{known})"


def expect_commands(known: str) -> tuple[str, str]:
    """The round park and the guard park. The guard matches only error and a new miss."""
    missed = _missed_clause(known)
    rounds = (
        "brnrd runtime expect "
        f"'sense:watch~/(?m)^(pending|error|{missed})/' "
        f"--until {SEASON_UNTIL} --wish {SEASON_WISH}"
    )
    guard = (
        "brnrd runtime expect "
        f"'sense:watch~/(?m)^(error|{missed})/' "
        f"--until {SEASON_UNTIL} --wish {GUARD_WISH}"
    )
    return rounds, guard


def park_report(line: str) -> str:
    """What the body reads: whether to park, the first output, the known set, the two commands."""
    known = known_from_line(line)
    rounds, guard = expect_commands(known)
    wake = "pending" if re.search(r"(?m)^pending ", line) else "park"
    body = line.rstrip("\n")
    return f"wake: {wake}\nfirst:\n{body}\nknown: {known}\n{rounds}\n{guard}\n"


def hours_until(now: datetime, end: datetime = SEASON_END) -> int:
    seconds = (end - now).total_seconds()
    if seconds <= 0:
        return 0
    return math.ceil(seconds / 3600)


def sense_start_argv(hours: int, checkout: str, token_file: str) -> list[str]:
    return [
        "brnrd", "runtime", "sense", "watch",
        "--every", "15m",
        "--for", f"{hours}h",
        "--lines", "^(pending|missed|error)",
        "--",
        "env",
        f"METACULUS_TOKEN_FILE={token_file}",
        f"PYTHONPATH={checkout}",
        "python3", "-m", "forecastbot", "pending",
        *SEASON_TOURNAMENTS,
    ]


def stamp(now: datetime) -> str:
    return now.strftime("%Y-%m-%dT%H%MZ")


def run_commit_message(folder: Path) -> str:
    """One line in the style of the closed-round commits already on the branch."""
    data = json.loads((folder / "questions.json").read_text())
    questions = data.get("questions") or []
    ids = [q["question_id"] for q in questions]
    if not ids:
        who = "nothing pending"
    elif len(ids) <= 4:
        who = " ".join(f"q{i}" for i in ids)
    else:
        who = f"q{ids[0]} to q{ids[-1]}"
    last = max((q.get("scheduled_close_time") or "" for q in questions), default="")
    close = ""
    if "T" in last:
        close = last.split("T", 1)[1].replace("Z", "")[:8] + "Z"
    name = folder.name
    label = name.split("T", 1)[1] if "T" in name else name
    tail = f", closed {close}" if close else ""
    return f"runs: round {label} ({who}){tail}"


def commit_paths(repo: Path, paths: list[Path], message: str, env: dict | None = None) -> str | None:
    """Stage ``paths`` and commit them. Nothing is pushed. Returns the new sha, or None if there was nothing to commit."""
    if not paths:
        return None
    rels = []
    for path in paths:
        path = path.resolve()
        try:
            rels.append(str(path.relative_to(repo.resolve())))
        except ValueError:
            raise RuntimeError(f"{path} is outside {repo}") from None
    added = subprocess.run(["git", "-C", str(repo), "add", "--", *rels], capture_output=True, text=True, env=env)
    if added.returncode != 0:
        raise RuntimeError(added.stderr.strip() or "git add failed")
    quiet = subprocess.run(["git", "-C", str(repo), "diff", "--cached", "--quiet"], env=env)
    if quiet.returncode == 0:
        return None
    committed = subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", message], capture_output=True, text=True, env=env)
    if committed.returncode != 0:
        raise RuntimeError(committed.stderr.strip() or "git commit failed")
    sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True, env=env,
    )
    return sha.stdout.strip()


def append_offset(path: Path) -> int:
    return path.stat().st_size if path.exists() else 0


def first_said_after(path: Path, offset: int, sense: str) -> dict | None:
    """The first ``sense.said`` ``#1`` for ``sense`` whose line begins at or after ``offset``."""
    if not path.exists() or path.stat().st_size <= offset:
        return None
    with path.open() as handle:
        handle.seek(offset)
        if offset:
            handle.readline()  # drop a partial line the offset landed inside
        for raw in handle:
            if "sense.said" not in raw:
                continue
            try:
                fact = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if fact.get("kind") != "sense.said":
                continue
            if (fact.get("data") or {}).get("sense") != sense:
                continue
            if str(fact.get("id", "")).endswith("#1"):
                return fact
    return None


def run_from_start(text: str) -> str | None:
    """The run id ``sense start`` printed (``run sense:rz421ibvgfp7``), or None."""
    m = re.search(r"\brun (sense:[A-Za-z0-9]+)", text)
    return m.group(1) if m else None


def run_exited_after(path: Path, offset: int, run: str) -> bool:
    """Whether the ledger has a ``sense.exited`` for ``run`` at or after ``offset``."""
    if not path.exists() or path.stat().st_size <= offset:
        return False
    with path.open() as handle:
        handle.seek(offset)
        if offset:
            handle.readline()
        for raw in handle:
            if "sense.exited" not in raw or run not in raw:
                continue
            try:
                fact = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if fact.get("kind") == "sense.exited" and (fact.get("data") or {}).get("run") == run:
                return True
    return False


def wait_first_said(path: Path, offset: int, sense: str, timeout: float, sleep=time.sleep, clock=time.monotonic) -> dict | None:
    deadline = clock() + timeout
    while True:
        found = first_said_after(path, offset, sense)
        if found is not None:
            return found
        if clock() >= deadline:
            return None
        sleep(0.25)


def install_from_room_name(name: str) -> str:
    """``s-ae66-9pi89a`` -> ``ae66``. The ledger keeps one facts file per install."""
    parts = name.split("-")
    if len(parts) >= 3 and parts[0] == "s" and parts[1]:
        return parts[1]
    raise ValueError(f"not a room name: {name}")


def default_ledger_file() -> Path:
    out = subprocess.run(["brnrd", "runtime", "where"], capture_output=True, text=True, check=True).stdout
    vals = {}
    for line in out.splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            vals[key.strip()] = value.strip()
    rooms = Path(vals["rooms"])
    install = None
    for parent in [Path.cwd(), *Path.cwd().parents]:
        if parent.parent == rooms and parent.name.startswith("s-"):
            install = install_from_room_name(parent.name)
            break
    if install is None:
        raise RuntimeError("pass --ledger; this directory is not inside a brnrd room")
    return Path(vals["ledger"]) / "facts" / install / "loom.jsonl"
