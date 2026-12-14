"""The unattended round: post's safeguards and the watcher, with the API mocked."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from forecastbot import __main__ as cli
from forecastbot import api

FIX = json.loads((Path(__file__).parent / "fixtures" / "bot_testing_area_posts.json").read_text())
REASON = "Base rate first: " + "x" * 250


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _binary_post(post_id, qid, closes_in_min):
    now = datetime.now(timezone.utc)
    return {"id": post_id, "title": f"Q{qid}", "nr_forecasters": 1, "question": {
        "id": qid, "title": f"Q{qid}", "type": "binary", "status": "open",
        "open_time": _iso(now - timedelta(hours=1)),
        "scheduled_close_time": _iso(now + timedelta(minutes=closes_in_min)),
        "scheduled_resolve_time": _iso(now + timedelta(days=1)),
        "description": "", "resolution_criteria": "r", "fine_print": "", "scaling": {}}}


def _run(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli.main(argv)
    return code, out.getvalue()


class Post(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        recs, _ = cli.questions.records_from_posts([_binary_post(1, 11, 120), _binary_post(2, 22, 3)])
        (d / "q.json").write_text(json.dumps({"questions": recs}))
        (d / "e").mkdir()
        for qid in (11, 22):
            (d / "e" / f"q{qid}.json").write_text(json.dumps({"question_id": qid, "probability": 0.3, "comment": REASON}))
        self.d = d
        self.env = mock.patch.dict(os.environ, {"METACULUS_TOKEN": "t"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def receipts(self):
        return {r["question_id"]: r for r in map(json.loads, (self.d / "r.jsonl").read_text().splitlines())}

    def test_readback_failure_is_posted_not_failed(self):
        calls = {"n": 0}

        def reads(qids, token):
            calls["n"] += 1
            if calls["n"] == 1:
                return {}  # nothing forecast yet
            raise api.ApiError(502, "bad gateway", "x")

        with mock.patch.object(api, "my_forecasts", side_effect=reads), \
             mock.patch.object(api, "submit_forecast_and_comment", return_value=(201, {})) as sub:
            code, out = _run(["post", str(self.d / "q.json"), str(self.d / "e"), "--receipts", str(self.d / "r.jsonl")])
        r = self.receipts()
        self.assertEqual(r[11]["status"], "posted, read-back failed")
        self.assertEqual(sub.call_count, 1)  # q22 closes in 3 min: never sent
        self.assertTrue(r[22]["status"].startswith("refused: closes in"))
        self.assertEqual(code, 0)

    def test_posted_with_readback(self):
        def reads(qids, token):
            if reads.n == 0:
                reads.n += 1
                return {}
            return {11: [{"start_time": 1797200000.0, "end_time": None, "forecast_values": [0.7, 0.3]}]}
        reads.n = 0
        with mock.patch.object(api, "my_forecasts", side_effect=reads), \
             mock.patch.object(api, "submit_forecast_and_comment", return_value=(201, {})):
            _run(["post", str(self.d / "q.json"), str(self.d / "e"), "--receipts", str(self.d / "r.jsonl")])
        r = self.receipts()[11]
        self.assertEqual(r["status"], "posted")
        self.assertEqual(r["read_back"], "Forecast: 30.0% Yes")

    def test_already_forecast_is_skipped(self):
        live = {11: [{"start_time": 1.0, "end_time": None, "forecast_values": [0.5, 0.5]}]}
        with mock.patch.object(api, "my_forecasts", return_value=live), \
             mock.patch.object(api, "submit_forecast_and_comment") as sub:
            _run(["post", str(self.d / "q.json"), str(self.d / "e"), "--receipts", str(self.d / "r.jsonl")])
        self.assertEqual(sub.call_count, 0)
        self.assertEqual(self.receipts()[11]["status"], "skipped: already forecast")


class Watcher(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"METACULUS_TOKEN": "t"})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_lines_for_new_nothing_for_ours_or_closing(self):
        posts = [_binary_post(1, 11, 120), _binary_post(2, 22, 120), _binary_post(3, 33, 10)]
        ours = {22: [{"start_time": 1.0, "end_time": None}]}
        with mock.patch.object(api, "list_open_posts", return_value=posts), \
             mock.patch.object(api, "list_recent_closed_posts", return_value=[]), \
             mock.patch.object(api, "my_forecasts", side_effect=lambda q, t: {k: v for k, v in ours.items() if k in q}):
            _, out = _run(["pending", "minibench"])
        self.assertEqual([l.split()[1] for l in out.splitlines()], ["q11"])

    def test_idle_prints_nothing(self):
        with mock.patch.object(api, "list_open_posts", return_value=[]), \
             mock.patch.object(api, "list_recent_closed_posts", return_value=[]):
            _, out = _run(["pending", "minibench"])
        self.assertEqual(out, "")

    def test_missed(self):
        closed = _binary_post(4, 44, -60)
        closed["question"]["status"] = "closed"
        with mock.patch.object(api, "list_open_posts", return_value=[]), \
             mock.patch.object(api, "list_recent_closed_posts", return_value=[closed]), \
             mock.patch.object(api, "my_forecasts", return_value={44: []}):
            _, out = _run(["pending", "minibench"])
        self.assertTrue(out.startswith("missed q44 closed"))

    def test_error_is_a_line(self):
        with mock.patch.object(api, "list_open_posts", side_effect=api.ApiError(403, "Invalid token", "u")):
            code, out = _run(["pending", "minibench"])
        self.assertTrue(out.startswith("error:"))
        self.assertEqual(code, 0)

    def test_no_token_is_a_line(self):
        with mock.patch.dict(os.environ, {"METACULUS_TOKEN": "", "METACULUS_TOKEN_FILE": ""}):
            _, out = _run(["pending", "minibench"])
        self.assertTrue(out.startswith("error: no Metaculus token"))


class TokenFile(unittest.TestCase):
    def test_reads_first_line(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as f:
            f.write("abc123\n")
        try:
            with mock.patch.dict(os.environ, {"METACULUS_TOKEN": "", "METACULUS_TOKEN_FILE": f.name}):
                self.assertEqual(api.token_from_env(), "abc123")
        finally:
            os.unlink(f.name)


if __name__ == "__main__":
    unittest.main()


class TestClosed(unittest.TestCase):
    def _run(self, root, name, closes):
        d = root / name
        (d / "entries").mkdir(parents=True)
        (d / "questions.json").write_text(json.dumps({"questions": [
            {"question_id": i, "scheduled_close_time": _iso(c)} for i, c in enumerate(closes)]}))
        return d

    def test_only_folders_with_every_question_closed_move(self):
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            held, runs = root / "held", root / "runs"
            self._run(held, "a-closed", [now - timedelta(hours=2), now - timedelta(minutes=1)])
            self._run(held, "b-one-open", [now - timedelta(hours=1), now + timedelta(minutes=30)])
            self._run(held, "c-nothing-pending", [])
            (held / "d-no-questions").mkdir()
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(cli.main(["closed", str(held), "--move-to", str(runs)]), 0)
            self.assertEqual(sorted(p.name for p in runs.iterdir()), ["a-closed", "c-nothing-pending"])
            self.assertIn("skipped", err.getvalue())
            self.assertIn("d-no-questions", err.getvalue())
            self.assertEqual(sorted(p.name for p in held.iterdir()), ["b-one-open", "d-no-questions"])
            self.assertIn("a-closed", out.getvalue())

    def test_refuses_to_overwrite(self):
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            held, runs = root / "held", root / "runs"
            self._run(held, "a", [now - timedelta(hours=1)])
            (runs / "a").mkdir(parents=True)
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["closed", str(held), "--move-to", str(runs)]), 1)
            self.assertTrue((held / "a").is_dir())

    def test_missing_held_folder_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["closed", str(Path(tmp) / "none")]), 0)
            self.assertEqual(out.getvalue(), "")

    def test_unparsable_close_time_is_skipped_aloud(self):
        with tempfile.TemporaryDirectory() as tmp:
            held = Path(tmp) / "held"
            (held / "x").mkdir(parents=True)
            (held / "x" / "questions.json").write_text(json.dumps(
                {"questions": [{"question_id": 1, "scheduled_close_time": "14 December"}]}))
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                self.assertEqual(cli.main(["closed", str(held), "--move-to", str(Path(tmp) / "runs")]), 0)
            self.assertTrue((held / "x").is_dir())
            self.assertIn("skipped", err.getvalue())

    def test_fractional_seconds_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            held, runs = Path(tmp) / "held", Path(tmp) / "runs"
            (held / "f").mkdir(parents=True)
            (held / "f" / "questions.json").write_text(json.dumps(
                {"questions": [{"question_id": 1, "scheduled_close_time": "2026-12-14T10:00:00.123Z"},
                               {"question_id": 2, "scheduled_close_time": "2026-12-14T09:00:00"}]}))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["closed", str(held), "--move-to", str(runs)]), 0)
            self.assertTrue((runs / "f").is_dir())
