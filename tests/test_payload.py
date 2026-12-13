"""Payload builders against real question shapes (bot testing area, 2026-12-13).

Run: python -m unittest discover -s tests   (or pytest)
"""

import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

from forecastbot import payload, questions
from forecastbot.payload import ForecastError

FIX = json.loads((Path(__file__).parent / "fixtures" / "bot_testing_area_posts.json").read_text())
NOW = datetime(2026, 12, 13, 23, 30, tzinfo=timezone.utc)
RECS, SKIPPED = questions.records_from_posts(FIX["results"], now=NOW)
Q = {r["question_id"]: r for r in RECS}

NUMERIC_OPEN = Q[46451]      # 4M..10M, both bounds open, 200 outcomes
NUMERIC_NEG = Q[43325]       # -35..0, both open
DISCRETE_CLOSED = Q[43322]   # 0..15 officials, closed both, 16 outcomes
DISCRETE_71 = Q[45708]       # 0.1..0.8 step 0.01, open both, 71 outcomes
DATE = Q[43326]              # 2022-05-29..2027-05-27, closed lower, open upper
MC = Q[46450]
BINARY = Q[43332]
REASON = "Base rate first: " + "x" * 250


def server_ok(body, rec):
    """Every rule the server applies, re-derived here independently of payload.py."""
    if rec["type"] == "binary":
        p = body["probability_yes"]
        return 0.001 <= p <= 0.999 and body["continuous_cdf"] is None
    if rec["type"] == "multiple_choice":
        d = body["probability_yes_per_category"]
        return (set(d) == set(rec["options"]) and all(0.001 <= v <= 0.999 for v in d.values())
                and abs(sum(d.values()) - 1) < 1e-5)
    s = rec["scaling"]
    n = s["inbound_outcome_count"]
    c = [round(v, 10) for v in body["continuous_cdf"]]
    steps = [round(b - a, 9) for a, b in zip(c, c[1:])]
    return (len(c) == n + 1
            and min(steps) >= round(0.01 / n, 9)
            and max(steps) <= 0.2 * 200 / n
            and (c[0] >= 0.001 if s["open_lower_bound"] else c[0] == 0.0)
            and (c[-1] <= 0.999 if s["open_upper_bound"] else c[-1] == 1.0))


class Records(unittest.TestCase):
    def test_every_type_present_and_groups_flattened(self):
        self.assertEqual({r["type"] for r in RECS}, {"binary", "multiple_choice", "numeric", "discrete", "date"})
        group = [r for r in RECS if r["post_id"] == 43325]
        self.assertEqual(sorted(r["question_id"] for r in group), [43329, 43330])  # resolved members dropped
        self.assertTrue(all(r["group_label"] for r in group))

    def test_closed_questions_dropped(self):
        later = datetime(2027, 1, 2, tzinfo=timezone.utc)
        recs, _ = questions.records_from_posts(FIX["results"], now=later)
        self.assertNotIn(43332, {r["question_id"] for r in recs})  # closes 2026-12-31

    def test_brief_has_criteria_and_bounds(self):
        text = questions.brief(DISCRETE_CLOSED, today="2026-12-14")
        self.assertIn("## Resolution criteria", text)
        self.assertIn("(closed)", text)
        self.assertIn("16 outcomes", text)


class Binary(unittest.TestCase):
    def test_ok(self):
        body, warn = payload.build({"probability": 0.23}, BINARY)
        self.assertEqual(body, {"question": 43332, "probability_yes": 0.23,
                                "probability_yes_per_category": None, "continuous_cdf": None})
        self.assertEqual(warn, [])

    def test_percent_refused(self):
        with self.assertRaises(ForecastError):
            payload.build({"probability": 23}, BINARY)

    def test_zero_refused_extreme_warned(self):
        with self.assertRaises(ForecastError):
            payload.build({"probability": 0.0}, BINARY)
        _, warn = payload.build({"probability": 0.005}, BINARY)
        self.assertTrue(warn)


class MultipleChoice(unittest.TestCase):
    def test_floor_and_sum(self):
        body, _ = payload.build({"probabilities": {"Democratic Party": 0.6, "Republican Party": 0.4, "Other": 0.0}}, MC)
        self.assertTrue(server_ok(body, MC))
        self.assertAlmostEqual(sum(body["probability_yes_per_category"].values()), 1.0, places=9)

    def test_no_floor_needed_leaves_numbers_alone(self):
        body, _ = payload.build({"probabilities": {"Democratic Party": 0.67, "Republican Party": 0.315, "Other": 0.015}}, MC)
        self.assertEqual(body["probability_yes_per_category"],
                         {"Democratic Party": 0.67, "Republican Party": 0.315, "Other": 0.015})

    def test_missing_option_refused(self):
        with self.assertRaises(ForecastError):
            payload.build({"probabilities": {"Democratic Party": 0.6, "Republican Party": 0.4}}, MC)

    def test_bad_sum_refused(self):
        with self.assertRaises(ForecastError):
            payload.build({"probabilities": {"Democratic Party": 0.6, "Republican Party": 0.6, "Other": 0.1}}, MC)


class Continuous(unittest.TestCase):
    def test_numeric_percentiles_land_where_asked(self):
        pct = {"5": 6.2e6, "25": 6.8e6, "50": 7.1e6, "75": 7.4e6, "95": 8.0e6}
        body, _ = payload.build({"percentiles": pct}, NUMERIC_OPEN)
        self.assertTrue(server_ok(body, NUMERIC_OPEN))
        med = payload.quantile(body["continuous_cdf"], 0.5, NUMERIC_OPEN)
        self.assertLess(abs(med - 7.1e6), 0.03e6)  # standardising moves it a little, not much

    def test_numeric_percentiles_beyond_open_bounds(self):
        pct = {"10": -40, "50": -20, "90": 3}
        body, _ = payload.build({"percentiles": pct}, NUMERIC_NEG)
        self.assertTrue(server_ok(body, NUMERIC_NEG))
        c = body["continuous_cdf"]
        self.assertGreater(c[0], 0.05)        # about 10%+ below -35
        self.assertLess(c[-1], 0.95)          # about 10%- above 0

    def test_very_narrow_numeric_is_capped_not_refused(self):
        pct = {"5": 7.09e6, "50": 7.1e6, "95": 7.11e6}
        body, _ = payload.build({"percentiles": pct}, NUMERIC_OPEN)
        self.assertTrue(server_ok(body, NUMERIC_OPEN))

    def test_decreasing_values_refused(self):
        with self.assertRaises(ForecastError):
            payload.build({"percentiles": {"25": 7e6, "50": 6e6}}, NUMERIC_OPEN)

    def test_discrete_closed_pmf(self):
        pmf = {"0": 0.05, "1": 0.15, "2": 0.3, "3": 0.25, "4": 0.15, "5": 0.1}
        body, _ = payload.build({"pmf": pmf}, DISCRETE_CLOSED)
        self.assertTrue(server_ok(body, DISCRETE_CLOSED))
        c = body["continuous_cdf"]
        self.assertEqual(len(c), 17)
        self.assertAlmostEqual(c[3] - c[2], 0.3 * (1 - payload.UNIFORM_WEIGHT) + payload.UNIFORM_WEIGHT / 16, places=6)

    def test_discrete_closed_percentiles_at_the_bound(self):
        body, _ = payload.build({"percentiles": {"10": 0, "50": 2, "90": 5}}, DISCRETE_CLOSED)
        self.assertTrue(server_ok(body, DISCRETE_CLOSED))

    def test_discrete_pmf_off_grid_refused(self):
        with self.assertRaises(ForecastError):
            payload.build({"pmf": {"2.5": 1.0}}, DISCRETE_CLOSED)

    def test_discrete_71_percentiles(self):
        body, _ = payload.build({"percentiles": {"10": 0.2, "50": 0.35, "90": 0.55}}, DISCRETE_71)
        self.assertTrue(server_ok(body, DISCRETE_71))

    def test_date_iso_percentiles(self):
        pct = {"10": "2027-01-15", "50": "2027-08-01", "90": "2029-01-01"}
        body, _ = payload.build({"percentiles": pct}, DATE)
        self.assertTrue(server_ok(body, DATE))
        self.assertEqual(body["continuous_cdf"][0], 0.0)

    def test_date_puts_nothing_before_today(self):
        # range opens 2022-05-29 (closed); 5th percentile 2027-05-25
        pct = {"5": "2027-05-25", "50": "2029-03-01", "95": "2036-01-01"}
        body, _ = payload.build({"percentiles": pct, "lowest": "2026-12-14"}, DATE)
        self.assertTrue(server_ok(body, DATE))
        c = body["continuous_cdf"]
        today = int(200 * payload.to_location(payload._value("2026-12-14", "date"), DATE["scaling"]))
        # before today only the server's even 1% floor is left
        self.assertLess(c[today], 0.0105 * today / 200 + 1e-6)
        # the 5% of the 5th percentile sits between today and 2027-05-25
        self.assertGreater(c[-1] - c[today], 0.05)

    def test_lowest_above_a_percentile_refused(self):
        with self.assertRaises(ForecastError):
            payload.build({"percentiles": {"5": "2026-01-01", "50": "2028-01-01"}, "lowest": "2026-12-14"}, DATE)

    def test_numeric_highest(self):
        body, _ = payload.build({"percentiles": {"5": 6.0e6, "50": 7e6, "95": 8e6}, "highest": 8.2e6}, NUMERIC_OPEN)
        self.assertTrue(server_ok(body, NUMERIC_OPEN))
        hi = int(200 * payload.to_location(8.2e6, NUMERIC_OPEN["scaling"])) + 1
        c = body["continuous_cdf"]
        self.assertLess(c[-1] - c[hi], 0.0105 * (200 - hi) / 200 + 1e-6)

    def test_every_numeric_shape_passes_server_rules(self):
        for rec in (NUMERIC_OPEN, NUMERIC_NEG, DISCRETE_CLOSED, DISCRETE_71, DATE):
            s = rec["scaling"]
            lo, hi = s["range_min"], s["range_max"]
            for spread in (0.001, 0.05, 0.3, 2.0):
                mid = lo + (hi - lo) * 0.4
                w = (hi - lo) * spread
                pct = {"5": mid - w, "50": mid, "95": mid + w}
                body, _ = payload.build({"percentiles": pct, "lowest": None}, rec)
                self.assertTrue(server_ok(body, rec), (rec["question_id"], spread))


class Comment(unittest.TestCase):
    def test_comment_shape_and_forecast_shown(self):
        body, _ = payload.build({"probability": 0.23}, BINARY)
        c = payload.comment({"comment": REASON}, BINARY, body)
        self.assertEqual(c["on_post"], 43327)
        self.assertTrue(c["is_private"] and c["included_forecast"])
        self.assertTrue(c["text"].endswith("Forecast: 23.0% Yes"))

    def test_short_comment_refused(self):
        body, _ = payload.build({"probability": 0.23}, BINARY)
        with self.assertRaises(ForecastError):
            payload.comment({"comment": "looks unlikely"}, BINARY, body)


if __name__ == "__main__":
    unittest.main()
