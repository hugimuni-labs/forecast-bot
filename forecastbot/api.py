"""Plain HTTP access to the Metaculus API, standard library only.

Endpoints and payload fields are read from Metaculus's own server code
(github.com/Metaculus/metaculus, BSD-2-Clause): questions/urls.py,
questions/views.py, questions/serializers/common.py, comments/serializers/common.py.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("METACULUS_API_BASE", "https://www.metaculus.com/api")
USER_AGENT = "forecast-bot/0.1 (+https://github.com/hugimuni-labs/forecast-bot)"


class ApiError(Exception):
    def __init__(self, status: int, body: str, url: str):
        super().__init__(f"HTTP {status} from {url}: {body[:500]}")
        self.status = status
        self.body = body
        self.url = url


def token_from_env() -> str | None:
    """METACULUS_TOKEN, or the first line of the file METACULUS_TOKEN_FILE names
    (a file outside any repository, readable only by its owner)."""
    tok = os.environ.get("METACULUS_TOKEN", "").strip()
    if not tok and os.environ.get("METACULUS_TOKEN_FILE"):
        try:
            with open(os.path.expanduser(os.environ["METACULUS_TOKEN_FILE"])) as f:
                tok = f.readline().strip()
        except OSError:
            tok = ""
    return tok or None


def _request(method: str, path: str, *, params=None, body=None, token=None, tries=4):
    url = path if path.startswith("http") else f"{BASE}/{path.lstrip('/')}"
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params, doseq=True)
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Token {token}"
    delay = 2.0
    for attempt in range(tries):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read().decode()
                return resp.status, (json.loads(raw) if raw.strip() else {})
        except urllib.error.HTTPError as e:
            text = e.read().decode(errors="replace")
            # Retry only what is plainly transient; a 4xx is an answer.
            if e.code in (429, 502, 503, 504) and attempt < tries - 1:
                wait = delay
                try:
                    wait = max(wait, float(e.headers.get("Retry-After", 0)))
                except (TypeError, ValueError):
                    pass
                if wait > 120:
                    raise ApiError(e.code, f"rate limited, retry after {wait:.0f}s", url) from None
                time.sleep(wait)
                delay *= 2
                continue
            raise ApiError(e.code, text, url) from None
        except urllib.error.URLError as e:
            if attempt < tries - 1:
                time.sleep(delay)
                delay *= 2
                continue
            raise ApiError(0, str(e.reason), url) from None
    raise AssertionError("unreachable")


def get(path, params=None, token=None):
    return _request("GET", path, params=params, token=token)[1]


def post(path, body, token):
    return _request("POST", path, body=body, token=token)


_IDS: dict[str, int] = {}


def tournament_id(tournament: str, token=None) -> int:
    """A tournament slug or id -> its numeric id (projects/tournaments/<slug>/),
    looked up once per process."""
    if str(tournament).isdigit():
        return int(tournament)
    if tournament not in _IDS:
        _IDS[tournament] = int(get(f"projects/tournaments/{tournament}/", token=token)["id"])
    return _IDS[tournament]


def list_open_posts(tournament: str, token=None, page_size=100, max_pages=10):
    """Every open post of a tournament (id or slug), page by page.

    The slug is turned into an id first: a filter the API does not recognise
    would widen the list to the whole site, so the pages are capped too.
    """
    params = {
        "tournaments": tournament_id(tournament, token),
        "statuses": "open",
        "limit": page_size,
        "offset": 0,
        "include_description": "true",
    }
    posts = []
    url = "posts/"
    for _ in range(max_pages):
        page = get(url, params=params, token=token)
        results = page.get("results", [])
        posts.extend(results)
        url = page.get("next")
        params = None  # `next` carries its own query string
        # The API filters after paging, so a page can come back short, and it
        # offers `next` even past the end (read 2026-12-13): stop at an empty page.
        if not url or not results:
            return posts
        time.sleep(1)
    raise ApiError(0, f"more than {max_pages * page_size} open posts; is the tournament filter right?", url)


def list_recent_closed_posts(tournament: str, token=None, limit=50):
    """The most recently opened closed posts of a tournament (one page)."""
    params = {"tournaments": tournament_id(tournament, token), "statuses": "closed",
              "limit": limit, "order_by": "-open_time"}
    return get("posts/", params=params, token=token).get("results", [])


def get_post(post_id: int, token=None):
    return get(f"posts/{post_id}/", token=token)


def my_forecasts(question_ids: list[int], token: str) -> dict[int, list[dict]]:
    """The token owner's forecasts per question (questions/bulk-forecast-read/)."""
    if not question_ids:
        return {}
    _, data = _request(
        "POST", "questions/bulk-forecast-read/", body={"question_ids": question_ids}, token=token
    )
    return {r["question_id"]: r.get("forecasts") or [] for r in data.get("results", [])}


def submit_forecast_and_comment(forecast: dict, comment: dict, token: str):
    """One question's forecast and its comment in one atomic call.

    questions/bulk-forecast-comment/ creates both in one transaction, so a
    forecast never lands without the comment the prize rules require. If the
    endpoint is missing (404/405), fall back to the two older endpoints.
    """
    try:
        return post("questions/bulk-forecast-comment/", {"forecasts": [forecast], "comments": [comment]}, token)
    except ApiError as e:
        if e.status not in (404, 405):
            raise
    post("questions/forecast/", [forecast], token)
    return post("comments/create/", comment, token)
