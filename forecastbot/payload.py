"""Build and validate forecast payloads, one rule set per question type.

The rules are the server's, read from Metaculus's code (BSD-2-Clause),
questions/serializers/common.py, ForecastWriteSerializer, and the "CDF
generation details" section of docs/openapi.yml in the same repository:

- binary: 0.001 <= probability_yes <= 0.999
- multiple choice: every current option present, each in [0.001, 0.999],
  inactive options absent, the sum close to 1
- numeric, discrete, date: a CDF of inbound_outcome_count + 1 values; every
  step at least 0.01 / inbound_outcome_count and at most
  0.2 * 200 / inbound_outcome_count; an open lower bound needs cdf[0] >= 0.001,
  a closed one cdf[0] == 0; an open upper bound needs cdf[-1] <= 0.999, a closed
  one cdf[-1] == 1

The code is written here; nothing is copied from metac-bot-template, which
carries no licence.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone

DEFAULT_OUTCOMES = 200
MIN_COMMENT = 200          # characters; the rules want a comment that gives the reasoning
UNIFORM_WEIGHT = 0.0105    # the server's floor is 0.01 / N per step; 5% margin
OPEN_TAIL = 0.001          # least mass beyond an open bound, the server's rule
CAP_MARGIN = 0.95          # keep the tallest step 5% under the server's cap


class ForecastError(ValueError):
    pass


# ---------------------------------------------------------------- scaling

def _value(v, qtype):
    if qtype == "date":
        if isinstance(v, (int, float)):
            return float(v)
        s = str(v).strip().replace("Z", "+00:00")
        d = datetime.fromisoformat(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.timestamp()
    return float(v)


def to_location(x: float, s: dict) -> float:
    """Nominal value -> position on the question's axis, 0 at range_min, 1 at range_max."""
    lo, hi, z = s["range_min"], s["range_max"], s.get("zero_point")
    if z is None:
        return (x - lo) / (hi - lo)
    r = (hi - z) / (lo - z)
    arg = (x - lo) * (r - 1) + (hi - lo)
    if arg <= 0:
        return -math.inf
    return (math.log(arg) - math.log(hi - lo)) / math.log(r)


def from_location(loc: float, s: dict) -> float:
    lo, hi, z = s["range_min"], s["range_max"], s.get("zero_point")
    if z is None:
        return lo + (hi - lo) * loc
    r = (hi - z) / (lo - z)
    return lo + (hi - lo) * (r ** loc - 1) / (r - 1)


# ---------------------------------------------------------------- continuous

def _pct_key(k) -> float:
    m = re.search(r"(\d+(?:\.\d+)?)\s*$", str(k))
    if not m:
        raise ForecastError(f"percentile key {k!r} is not a number")
    p = float(m.group(1))
    if not 0 < p < 100:
        raise ForecastError(f"percentile {k!r} must be strictly between 0 and 100")
    return p / 100


def raw_cdf_from_percentiles(percentiles: dict, rec: dict, lowest=None, highest=None) -> list[float]:
    """Piecewise-linear CDF through the given percentiles, before standardising.

    `lowest` and `highest` are the least and greatest outcomes still possible
    (a date question's event cannot come before today): the outermost
    percentile's mass is spread from there, not from the question's bound.
    Beyond the outermost percentiles otherwise: a closed bound pins the CDF to
    0 or 1; an open bound continues the slope of the two outermost points,
    floored so some mass always stays outside it.
    """
    s, qtype = rec["scaling"], rec["type"]
    n = s["inbound_outcome_count"] or DEFAULT_OUTCOMES
    if len(percentiles) < 2:
        raise ForecastError("give at least two percentiles (five or more is better)")
    pts = sorted((_pct_key(k), _value(v, qtype)) for k, v in percentiles.items())
    for (p1, x1), (p2, x2) in zip(pts, pts[1:]):
        if x2 < x1:
            raise ForecastError(f"values must not fall as percentiles rise: p{p1*100:g}={x1} > p{p2*100:g}={x2}")
    half = 0.5 / n
    by_loc: dict[float, float] = {}
    for p, x in pts:
        loc = to_location(x, s)
        if not s["open_lower_bound"] and loc <= 0:
            loc = half * 0.5   # mass at a closed lower bound sits in the first bucket
        if not s["open_upper_bound"] and loc >= 1:
            loc = 1 - half * 0.5
        by_loc[loc] = max(p, by_loc.get(loc, 0.0))
    locs = sorted(by_loc)
    curve = [(l, by_loc[l]) for l in locs]
    for (l1, h1), (l2, h2) in zip(curve, curve[1:]):
        if h2 < h1:
            raise ForecastError("percentiles are not monotone once placed on the question's axis")

    # lowest and highest possible outcomes
    if lowest is not None:
        lo_loc = to_location(_value(lowest, qtype), s)
        if lo_loc > curve[0][0]:
            raise ForecastError(f"a percentile lies below 'lowest' ({lowest})")
        if lo_loc > 0:
            floor_h = OPEN_TAIL if s["open_lower_bound"] else 0.0
            curve[0:0] = [(0.0, floor_h), (lo_loc, floor_h)] if lo_loc < curve[0][0] else [(0.0, floor_h)]
    if highest is not None:
        hi_loc = to_location(_value(highest, qtype), s)
        if hi_loc < curve[-1][0]:
            raise ForecastError(f"a percentile lies above 'highest' ({highest})")
        if hi_loc < 1:
            top_h = 1 - OPEN_TAIL if s["open_upper_bound"] else 1.0
            curve += [(hi_loc, top_h), (1.0, top_h)] if hi_loc > curve[-1][0] else [(1.0, top_h)]

    # lower tail
    l1, h1 = curve[0]
    if l1 > 0:
        if not s["open_lower_bound"]:
            curve.insert(0, (0.0, 0.0))
        else:
            slope = (curve[1][1] - h1) / (curve[1][0] - l1) if len(curve) > 1 and curve[1][0] > l1 else 0
            h0 = h1 - slope * l1
            if h0 >= OPEN_TAIL or slope <= 0:
                curve.insert(0, (0.0, max(h0, OPEN_TAIL) if h0 < h1 else h1 * 0.5))
            else:
                cross = l1 - (h1 - OPEN_TAIL) / slope
                curve[0:0] = [(0.0, OPEN_TAIL), (cross, OPEN_TAIL)]
    # upper tail
    lN, hN = curve[-1]
    if lN < 1:
        if not s["open_upper_bound"]:
            curve.append((1.0, 1.0))
        else:
            prev = curve[-2] if len(curve) > 1 else (lN, hN)
            slope = (hN - prev[1]) / (lN - prev[0]) if lN > prev[0] else 0
            h1u = hN + slope * (1 - lN)
            top = 1 - OPEN_TAIL
            if h1u <= top or slope <= 0:
                curve.append((1.0, min(h1u, top) if h1u > hN else hN + (1 - hN) * 0.5))
            else:
                cross = lN + (top - hN) / slope
                curve += [(cross, top), (1.0, top)]

    def at(loc):
        if loc <= curve[0][0]:
            return curve[0][1]
        for (a, ha), (b, hb) in zip(curve, curve[1:]):
            if a <= loc <= b:
                return ha if b == a else ha + (hb - ha) * (loc - a) / (b - a)
        return curve[-1][1]

    return [at(i / n) for i in range(n + 1)]


def raw_cdf_from_pmf(pmf: dict, rec: dict, below: float = 0.0, above: float = 0.0) -> list[float]:
    """Discrete questions: probability per outcome value, plus mass beyond open bounds."""
    s = rec["scaling"]
    n = s["inbound_outcome_count"]
    step = (s["range_max"] - s["range_min"]) / n
    mass = [0.0] * n
    for k, p in pmf.items():
        v = float(k)
        j = round((v - s["range_min"]) / step - 0.5)
        if not 0 <= j < n or abs(s["range_min"] + (j + 0.5) * step - v) > step / 4:
            raise ForecastError(f"pmf value {k!r} is not one of the question's outcomes")
        if p < 0:
            raise ForecastError(f"pmf value {k!r} has negative probability")
        mass[j] += float(p)
    if below and not s["open_lower_bound"]:
        raise ForecastError("'below' must be 0 on a closed lower bound")
    if above and not s["open_upper_bound"]:
        raise ForecastError("'above' must be 0 on a closed upper bound")
    total = sum(mass) + below + above
    if not 0.98 <= total <= 1.02:
        raise ForecastError(f"pmf plus below and above sums to {total:.4f}, not 1")
    cdf = [below / total]
    for m in mass:
        cdf.append(cdf[-1] + m / total)
    return cdf


def standardise(cdf: list[float], rec: dict) -> list[float]:
    """Make a CDF the server accepts while changing it as little as possible.

    Same idea as the documented standardisation: keep the forecast's shape,
    mix in a little uniform mass so every step clears the floor, keep the
    required mass beyond open bounds, then flatten any step above the cap and
    hand its excess to the rest in proportion.
    """
    s = rec["scaling"]
    n = len(cdf) - 1
    olo, ohi = s["open_lower_bound"], s["open_upper_bound"]
    lo_to = 0.0 if olo else cdf[0]
    hi_to = 1.0 if ohi else cdf[-1]
    span = hi_to - lo_to
    if span <= 0:
        raise ForecastError("the forecast puts no probability inside the question's range")
    k = 1 - UNIFORM_WEIGHT - OPEN_TAIL * olo - OPEN_TAIL * ohi
    out = [
        k * min(max((f - lo_to) / span, 0.0), 1.0) + UNIFORM_WEIGHT * (i / n) + OPEN_TAIL * olo
        for i, f in enumerate(cdf)
    ]
    # cap the tallest steps, spreading their excess over the others
    cap = 0.2 * DEFAULT_OUTCOMES / n * CAP_MARGIN
    steps = [b - a for a, b in zip(out, out[1:])]
    inner = out[-1] - out[0]
    if max(steps) > cap:
        lo_s, hi_s = 1.0, 1.0
        while sum(min(cap, hi_s * d) for d in steps) < inner:
            hi_s *= 1.5
        for _ in range(200):
            mid = (lo_s + hi_s) / 2
            if sum(min(cap, mid * d) for d in steps) < inner:
                lo_s = mid
            else:
                hi_s = mid
        steps = [min(cap, hi_s * d) for d in steps]
        scale = inner / sum(steps)
        steps = [d * scale for d in steps]
        out = [out[0]]
        for d in steps:
            out.append(out[-1] + d)
    out = [round(v, 10) for v in out]
    if not olo:
        out[0] = 0.0
    if not ohi:
        out[-1] = 1.0
    return out


def continuous_errors(cdf: list[float], rec: dict) -> list[str]:
    """The server's checks for a continuous CDF, as a list of failures."""
    s = rec["scaling"]
    n = s["inbound_outcome_count"] or DEFAULT_OUTCOMES
    errs = []
    if len(cdf) != n + 1:
        return [f"cdf has {len(cdf)} values, the question needs {n + 1}"]
    c = [round(v, 10) for v in cdf]
    steps = [round(b - a, 9) for a, b in zip(c, c[1:])]
    lo_step, hi_step = round(0.01 / n, 9), 0.2 * DEFAULT_OUTCOMES / n
    if min(steps) < lo_step:
        errs.append(f"cdf must rise at least {lo_step} each step (smallest is {min(steps)})")
    if max(steps) > hi_step:
        errs.append(f"cdf must rise at most {hi_step} each step (largest is {max(steps)})")
    if s["open_lower_bound"] and not c[0] >= 0.001:
        errs.append("open lower bound: cdf[0] must be at least 0.001")
    if not s["open_lower_bound"] and c[0] != 0.0:
        errs.append("closed lower bound: cdf[0] must be 0")
    if s["open_upper_bound"] and not c[-1] <= 0.999:
        errs.append("open upper bound: cdf[-1] must be at most 0.999")
    if not s["open_upper_bound"] and c[-1] != 1.0:
        errs.append("closed upper bound: cdf[-1] must be 1")
    return errs


def quantile(cdf: list[float], q: float, rec: dict) -> float | None:
    """Nominal value at which the CDF reaches q (None if it lies beyond the range)."""
    n = len(cdf) - 1
    if q < cdf[0] or q > cdf[-1]:
        return None
    for i in range(n):
        a, b = cdf[i], cdf[i + 1]
        if a <= q <= b:
            loc = (i + (q - a) / (b - a)) / n if b > a else i / n
            return from_location(loc, rec["scaling"])
    return None


# ---------------------------------------------------------------- per type

def _binary(entry: dict) -> tuple[dict, list[str]]:
    p = entry.get("probability")
    if p is None:
        raise ForecastError("binary forecast needs 'probability'")
    p = float(p)
    if p > 1:
        raise ForecastError(f"probability {p} looks like a percent; give 0 to 1")
    warn = []
    if not 0.001 <= p <= 0.999:
        raise ForecastError(f"probability {p} is outside the allowed 0.001 to 0.999")
    if not 0.01 <= p <= 0.99:
        warn.append(f"probability {p} is beyond 1%/99%; the method keeps extremes for settled questions")
    return {"probability_yes": round(p, 6), "probability_yes_per_category": None, "continuous_cdf": None}, warn


def _multiple_choice(entry: dict, rec: dict) -> tuple[dict, list[str]]:
    probs = entry.get("probabilities")
    if not isinstance(probs, dict):
        raise ForecastError("multiple-choice forecast needs 'probabilities': {option: p}")
    options = rec["options"]
    missing = [o for o in options if o not in probs]
    extra = [o for o in probs if o not in options]
    if missing or extra:
        raise ForecastError(f"options must match exactly; missing {missing}, unknown {extra}")
    vals = [float(probs[o]) for o in options]
    if any(v < 0 for v in vals):
        raise ForecastError("negative probability")
    total = sum(vals)
    if not 0.98 <= total <= 1.02:
        raise ForecastError(f"probabilities sum to {total:.4f}, not 1")
    k = len(options)
    floor = 0.001
    if min(vals) / total >= floor:
        out = {o: round(v / total, 6) for o, v in zip(options, vals)}
    else:  # lift every option onto the floor, keeping the ratios of the rest
        out = {o: round(floor + (1 - floor * k) * v / total, 6) for o, v in zip(options, vals)}
    drift = 1 - sum(out.values())
    top = max(out, key=out.get)
    out[top] = round(out[top] + drift, 6)
    warn = [] if abs(total - 1) < 0.005 else [f"probabilities summed to {total:.4f}; normalised"]
    return {"probability_yes": None, "probability_yes_per_category": out, "continuous_cdf": None}, warn


def _today_if_date(rec: dict):
    """An open date question has not happened yet (it would have resolved),
    so by default nothing before today is possible. An entry overrides this
    with its own `lowest`, or `"lowest": null` for none."""
    if rec["type"] != "date":
        return None
    now = datetime.now(timezone.utc).timestamp()
    return now if rec["scaling"]["range_min"] < now < rec["scaling"]["range_max"] else None


def _continuous(entry: dict, rec: dict) -> tuple[dict, list[str]]:
    if "cdf" in entry:
        raw = [float(v) for v in entry["cdf"]]
    elif "pmf" in entry:
        if rec["type"] != "discrete":
            raise ForecastError("'pmf' is for discrete questions; give 'percentiles'")
        raw = raw_cdf_from_pmf(entry["pmf"], rec, float(entry.get("below", 0)), float(entry.get("above", 0)))
    elif "percentiles" in entry:
        lowest = entry.get("lowest", _today_if_date(rec))
        raw = raw_cdf_from_percentiles(entry["percentiles"], rec, lowest, entry.get("highest"))
    else:
        raise ForecastError(f"{rec['type']} forecast needs 'percentiles' (or 'pmf' for discrete, or a raw 'cdf')")
    n = rec["scaling"]["inbound_outcome_count"]
    if len(raw) != n + 1:
        raise ForecastError(f"cdf has {len(raw)} values, the question needs {n + 1}")
    if any(b < a - 1e-12 for a, b in zip(raw, raw[1:])):
        raise ForecastError("cdf falls somewhere; it must never decrease")
    cdf = standardise(raw, rec)
    errs = continuous_errors(cdf, rec)
    if errs:
        raise ForecastError("; ".join(errs))
    return {"probability_yes": None, "probability_yes_per_category": None, "continuous_cdf": cdf}, []


def build(entry: dict, rec: dict) -> tuple[dict, list[str]]:
    """(forecast payload for the API, warnings). Raises ForecastError."""
    t = rec["type"]
    if t == "binary":
        body, warn = _binary(entry)
    elif t == "multiple_choice":
        body, warn = _multiple_choice(entry, rec)
    elif t in ("numeric", "discrete", "date"):
        body, warn = _continuous(entry, rec)
    else:
        raise ForecastError(f"question type {t!r} not supported")
    return {"question": rec["question_id"], **body}, warn


# ---------------------------------------------------------------- display

def _fmt(x: float, rec: dict) -> str:
    if rec["type"] == "date":
        return datetime.fromtimestamp(x, timezone.utc).strftime("%Y-%m-%d")
    if rec["type"] == "discrete" and abs(x - round(x)) < 0.05:
        return f"{round(x)}"
    ax = abs(x)
    return f"{x:,.0f}" if ax >= 1000 else (f"{x:.3g}" if ax < 10 else f"{x:,.1f}")


def summary(payload: dict, rec: dict) -> str:
    """One line that shows the forecast, for the comment and the receipts."""
    if payload.get("probability_yes") is not None:
        return f"Forecast: {payload['probability_yes'] * 100:.1f}% Yes"
    if payload.get("probability_yes_per_category"):
        parts = sorted(payload["probability_yes_per_category"].items(), key=lambda kv: -kv[1])
        return "Forecast: " + ", ".join(f"{o} {p * 100:.1f}%" for o, p in parts)
    cdf = payload["continuous_cdf"]
    unit = f" {rec['unit']}" if rec.get("unit") and rec["type"] != "date" else ""
    qs = []
    for q in (0.1, 0.5, 0.9):
        v = quantile(cdf, q, rec)
        qs.append(f"{int(q * 100)}%: " + (_fmt(v, rec) + unit if v is not None else ("below range" if q < cdf[0] else "above range")))
    s = rec["scaling"]
    lo, hi = _fmt(from_location(0, s), rec), _fmt(from_location(1, s), rec)
    if s["open_lower_bound"] and cdf[0] >= 0.05:
        qs.append(f"{cdf[0] * 100:.0f}% below {lo}")
    if s["open_upper_bound"] and 1 - cdf[-1] >= 0.05:
        qs.append(f"{(1 - cdf[-1]) * 100:.0f}% above {hi}")
    return "Forecast: " + ", ".join(qs)


def comment(entry: dict, rec: dict, payload: dict) -> dict:
    """The comment the rules require, with the forecast shown at its foot."""
    text = (entry.get("comment") or "").strip()
    if len(text) < MIN_COMMENT:
        raise ForecastError(f"comment is {len(text)} characters; the rules want the reasoning written out (at least {MIN_COMMENT})")
    return {
        "on_post": rec["post_id"],
        "parent": None,
        "text": f"{text}\n\n{summary(payload, rec)}",
        "included_forecast": True,
        "is_private": True,
    }
