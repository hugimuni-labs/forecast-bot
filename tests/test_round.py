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
from forecastbot import round as rnd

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
        posts = [_binary_post(1, 11, 80), _binary_post(2, 22, 80), _binary_post(3, 33, 10)]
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

    def test_round_post_commits_into_the_package_repo_from_any_cwd(self):
        # 2026-12-15 04:42Z: a body ran round post from another git checkout
        # (a marked call cannot start with a cd) and the closed folders were
        # moved and committed into that checkout. The default is the package's repo.
        import subprocess
        now = datetime.now(timezone.utc)
        ident = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                 "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, ident):
            root = Path(tmp)
            pkg, other, held = root / "pkg", root / "other", root / "held"
            for repo in (pkg, other):
                repo.mkdir()
                subprocess.run(["git", "init", "-q", str(repo)], check=True)
            self._run(held, "2026-12-14T2029Z", [now - timedelta(hours=1)])
            cwd = os.getcwd()
            os.chdir(other)
            try:
                with mock.patch.object(cli, "REPO_ROOT", pkg), \
                        contextlib.redirect_stderr(io.StringIO()):
                    code, out = _run(["round", "post", "--held", str(held)])
            finally:
                os.chdir(cwd)
            self.assertEqual(code, 0)
            self.assertIn("committed", out)
            self.assertTrue((pkg / "runs" / "2026-12-14T2029Z" / "questions.json").is_file())
            self.assertFalse((other / "runs").exists())
            log = subprocess.run(["git", "-C", str(other), "log", "--oneline"], capture_output=True, text=True)
            self.assertEqual(log.stdout, "")

    def test_round_post_refuses_move_to_outside_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code, _ = _run(["round", "post", "--held", str(root / "held"),
                                "--repo", str(root / "a"), "--move-to", str(root / "b" / "runs")])
            self.assertEqual(code, 2)
            self.assertIn("outside", err.getvalue())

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


class WakeMargin(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"METACULUS_TOKEN": "t"})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_margin_is_70_minutes_above_the_prepare_skip(self):
        self.assertEqual(rnd.PENDING_MARGIN_MINUTES, 70)
        self.assertEqual(rnd.PREPARE_MIN_MINUTES, 20)
        self.assertTrue(rnd.keep_pending([20 + 70], 20))
        self.assertFalse(rnd.keep_pending([20 + 70 + 0.01], 20))
        # the margin rides on whatever skip the watcher was given
        self.assertTrue(rnd.keep_pending([30 + 70], 30))
        self.assertFalse(rnd.keep_pending([30 + 70 + 1], 30))
        self.assertFalse(rnd.keep_pending([], 20))

    def test_cli_follows_the_margin_constant(self):
        """A hardcoded 90 would ignore a changed margin. The command must not."""
        with mock.patch.object(rnd, "PENDING_MARGIN_MINUTES", 10):
            soon = [_binary_post(1, 11, 25)]  # 20 + 10 = 30, so 25 wakes
            late = [_binary_post(1, 11, 40)]  # 40 does not
            with mock.patch.object(api, "list_open_posts", return_value=late), \
                 mock.patch.object(api, "list_recent_closed_posts", return_value=[]), \
                 mock.patch.object(api, "my_forecasts", return_value={}):
                _, out = _run(["pending", "minibench"])
            self.assertNotIn("pending", out)
            with mock.patch.object(api, "list_open_posts", return_value=soon), \
                 mock.patch.object(api, "list_recent_closed_posts", return_value=[]), \
                 mock.patch.object(api, "my_forecasts", return_value={}):
                _, out = _run(["pending", "minibench"])
            self.assertIn("pending q11", out)

    def test_far_question_is_quiet_and_a_near_one_wakes_the_batch(self):
        far = [_binary_post(1, 11, 150)]
        with mock.patch.object(api, "list_open_posts", return_value=far), \
             mock.patch.object(api, "list_recent_closed_posts", return_value=[]), \
             mock.patch.object(api, "my_forecasts", return_value={}):
            _, out = _run(["pending", "minibench"])
        self.assertEqual(out, "")
        batch = [_binary_post(1, 11, 80), _binary_post(2, 12, 150)]
        with mock.patch.object(api, "list_open_posts", return_value=batch), \
             mock.patch.object(api, "list_recent_closed_posts", return_value=[]), \
             mock.patch.object(api, "my_forecasts", return_value={}):
            _, out = _run(["pending", "minibench"])
        ids = [line.split()[1] for line in out.splitlines()]
        self.assertEqual(ids, ["q11", "q12"])

    def test_a_miss_or_an_error_is_not_held_for_the_batch(self):
        far = [_binary_post(1, 11, 150)]
        closed = _binary_post(4, 44, -60)
        closed["question"]["status"] = "closed"
        with mock.patch.object(api, "list_open_posts", return_value=far), \
             mock.patch.object(api, "list_recent_closed_posts", return_value=[closed]), \
             mock.patch.object(api, "my_forecasts", return_value={44: []}):
            _, out = _run(["pending", "minibench"])
        self.assertEqual(out.splitlines(), [out.strip()])
        self.assertTrue(out.startswith("missed q44 closed"))
        self.assertNotIn("pending", out)
        with mock.patch.object(api, "list_open_posts", side_effect=api.ApiError(503, "down", "u")):
            _, out = _run(["pending", "minibench"])
        self.assertTrue(out.startswith("error:"))


class Engines(unittest.TestCase):
    def test_even_grok_odd_claude_and_fallback_under_10(self):
        self.assertEqual(rnd.assign_engine(10, 50), {"question_id": 10, "engine": "grok", "fallback": False})
        self.assertEqual(rnd.assign_engine(11, 50), {"question_id": 11, "engine": "claude", "fallback": False})
        self.assertEqual(rnd.assign_engine(11, 10), {"question_id": 11, "engine": "claude", "fallback": False})
        self.assertEqual(rnd.assign_engine(11, 9.99), {"question_id": 11, "engine": "grok", "fallback": True,
                                                       "fallback_reason": "claude 5h under 10%"})
        self.assertEqual(rnd.assign_engine(10, 1), {"question_id": 10, "engine": "grok", "fallback": False})

    def test_grok_week_under_10_gives_claude_every_id(self):
        self.assertEqual(rnd.assign_engine(10, 50, 10), {"question_id": 10, "engine": "grok", "fallback": False})
        self.assertEqual(rnd.assign_engine(10, 50, 9.99), {"question_id": 10, "engine": "claude", "fallback": True,
                                                           "fallback_reason": "grok week under 10%"})
        self.assertEqual(rnd.assign_engine(11, 50, 9.99), {"question_id": 11, "engine": "claude", "fallback": False})
        # both low: grok's week does not come back within hours, claude's window does
        self.assertEqual(rnd.assign_engine(11, 1, 5)["engine"], "claude")
        self.assertEqual(rnd.assign_engine(10, 1, 5)["engine"], "claude")

    def _prepare(self, d, pct, me, grok_week=50, tournament=("fall-futureeval-2026",)):
        posts = [_binary_post(1, 11, 100), _binary_post(2, 10, 80)]
        with mock.patch.object(api, "list_open_posts", return_value=posts) as listed, \
             mock.patch.object(api, "my_forecasts", return_value={}):
            code, out = _run(["round", "prepare", *tournament, "--dir", str(d),
                              "--claude-5h", str(pct), "--grok-week", str(grok_week), "--me", me, "--anonymous"])
        self.assertEqual(code, 0, out)
        self.assertEqual([c.args[0] for c in listed.call_args_list], ["fall-futureeval-2026"])
        return out

    def test_prepare_defaults_to_fall_and_refuses_minibench(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self._prepare(Path(tmp) / "run", 50, "grok", tournament=())
            self.assertIn("mine grok: q10", out)
            with mock.patch.object(api, "list_open_posts") as listed:
                code, out = _run(["round", "prepare", "minibench", "fall-futureeval-2026",
                                  "--dir", str(Path(tmp) / "other"), "--claude-5h", "50",
                                  "--grok-week", "50", "--me", "grok", "--anonymous"])
            self.assertEqual(code, 2)
            listed.assert_not_called()
            self.assertFalse((Path(tmp) / "other").exists())

    def test_prepare_gives_claude_every_id_when_grok_week_is_under_10(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "run"
            out = self._prepare(d, 50, "claude", grok_week=8)
            engines = json.loads((d / "engines.json").read_text())
        self.assertIn("engine claude fallback (grok week under 10%)", out)
        self.assertIn("mine claude: q10 q11", out)
        self.assertIn("other: -", out)
        self.assertEqual(engines["grok_week_pct"], 8)

    def test_prepare_prints_mine_and_other(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "run"
            out = self._prepare(d, 50, "grok")
        self.assertIn("engine grok", out)
        self.assertIn("engine claude", out)
        self.assertIn("mine grok: q10", out)
        self.assertIn("other claude: q11", out)
        # soonest close first: q10 at 80 min, then q11 at 100
        self.assertLess(out.index("q10 "), out.index("q11 "))

    def test_prepare_fallback_when_claude_is_under_10(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "run"
            out = self._prepare(d, 1, "grok")
            engines = json.loads((d / "engines.json").read_text())
        self.assertIn("engine grok fallback (claude 5h under 10%)", out)
        self.assertIn("mine grok: q10 q11", out)
        self.assertIn("other: -", out)
        odd = next(row for row in engines["questions"] if row["question_id"] == 11)
        self.assertEqual(odd, {"question_id": 11, "engine": "grok", "fallback": True,
                               "fallback_reason": "claude 5h under 10%"})

    def test_receipt_names_the_engine_and_says_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            recs, _ = cli.questions.records_from_posts([_binary_post(1, 11, 120)])
            (d / "q.json").write_text(json.dumps({"questions": recs}))
            (d / "e").mkdir()
            (d / "e" / "q11.json").write_text(json.dumps({"question_id": 11, "probability": 0.3, "comment": REASON}))
            (d / "engines.json").write_text(json.dumps({"questions": [
                {"question_id": 11, "engine": "grok", "fallback": True}]}))
            def reads(qids, token):
                if reads.n == 0:
                    reads.n += 1
                    return {}
                return {11: [{"start_time": 1797200000.0, "end_time": None, "forecast_values": [0.7, 0.3]}]}
            reads.n = 0
            with mock.patch.dict(os.environ, {"METACULUS_TOKEN": "t"}), \
                 mock.patch.object(api, "my_forecasts", side_effect=reads), \
                 mock.patch.object(api, "submit_forecast_and_comment", return_value=(201, {})):
                code, out = _run(["post", str(d / "q.json"), str(d / "e"),
                                  "--receipts", str(d / "r.jsonl"), "--engines", str(d / "engines.json")])
            self.assertEqual(code, 0, out)
            receipt = json.loads((d / "r.jsonl").read_text())
            self.assertEqual(receipt["engine"], "grok")
            self.assertTrue(receipt["fallback"])
            self.assertIn("engine=grok fallback", out)


class ParkMath(unittest.TestCase):
    FIRST = (
        "missed q47331 closed 2026-12-14T10:01:22Z\n"
        "missed q47332 closed 2026-12-14T10:04:03Z\n"
        "missed q47333 closed 2026-12-14T11:38:15Z\n"
        "missed q47184 closed 2026-12-13T18:00:00Z\n"
        "missed q47220 closed 2026-12-13T18:00:00Z"
    )

    def test_known_matches_the_live_first_line(self):
        self.assertEqual(rnd.known_from_line(self.FIRST), "47331 |47332 |47333 |47184 |47220 ")

    def test_expects_keep_a_new_miss_and_every_error(self):
        rounds, guard = rnd.expect_commands("47331 |47332 ")
        self.assertIn("missed q(?!47331 |47332 )", rounds)
        self.assertIn("pending|error|", rounds)
        self.assertNotIn("pending", guard)
        self.assertIn("--wish w-2kfh1jkfpf1t", rounds)
        self.assertIn("--wish w-t5u0zvrqno4w", guard)
        self.assertIn("--until 2027-01-07T00:00:00Z", rounds)

    def test_empty_known_still_matches_a_miss(self):
        _, guard = rnd.expect_commands("")
        self.assertIn("missed ", guard)
        self.assertNotIn("(?!", guard)

    def test_pending_on_the_first_line_says_not_to_park(self):
        report = rnd.park_report("pending q47350 binary closes 2026-12-14T20:00:00Z (minibench)\n" + self.FIRST)
        self.assertTrue(report.startswith("wake: pending\n"))
        self.assertIn("known: 47350 |47331 |47332 |47333 |47184 |47220 ", report)
        quiet = rnd.park_report(self.FIRST)
        self.assertTrue(quiet.startswith("wake: park\n"))

    def test_first_said_is_the_new_run_only(self):
        old = {"kind": "sense.said", "id": "sense.said:sense:old#1",
               "data": {"sense": "forecast-bot/watch", "line": "missed q1 closed x"}}
        new = {"kind": "sense.said", "id": "sense.said:sense:new#1",
               "data": {"sense": "forecast-bot/watch", "line": "missed q2 closed y"}}
        other = {"kind": "sense.said", "id": "sense.said:sense:zzz#1",
                 "data": {"sense": "inbox/loomload", "line": "READY"}}
        with tempfile.NamedTemporaryFile("w", delete=False) as handle:
            handle.write(json.dumps(old) + "\n")
            cut = handle.tell()
            handle.write(json.dumps(other) + "\n")
            handle.write(json.dumps(new) + "\n")
            path = Path(handle.name)
        try:
            fact = rnd.first_said_after(path, cut, "forecast-bot/watch")
            self.assertEqual(fact["data"]["line"], "missed q2 closed y")
            self.assertIsNone(rnd.first_said_after(path, path.stat().st_size, "forecast-bot/watch"))
        finally:
            path.unlink()

    def _park(self, ledger_lines_after_start):
        """Run park with the sense calls mocked; the ledger gains the given facts once start returns."""
        import subprocess as sp
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".jsonl") as handle:
            handle.write(json.dumps({"kind": "sense.said", "id": "sense.said:sense:old#1",
                                     "data": {"sense": "forecast-bot/watch", "line": "pending q1 x"}}) + "\n")
            path = Path(handle.name)

        def run(argv, **kw):
            if "--stop" in argv:
                with path.open("a") as f:
                    f.write(json.dumps({"kind": "sense.exited", "id": "sense.exited:sense:old",
                                        "data": {"run": "sense:old", "sense": "forecast-bot/watch"}}) + "\n")
                return sp.CompletedProcess(argv, 0, "stopping sense:old\n", "")
            with path.open("a") as f:
                for fact in ledger_lines_after_start:
                    f.write(json.dumps(fact) + "\n")
            return sp.CompletedProcess(argv, 0, "sense watch \u00b7 run sense:new1 \u00b7 pid 1\n", "")

        try:
            err = io.StringIO()
            with mock.patch.object(cli.subprocess, "run", side_effect=run), contextlib.redirect_stderr(err):
                code, out = _run(["park", "--ledger", str(path), "--timeout", "0.3"])
            return code, out, err.getvalue()
        finally:
            path.unlink()

    def test_park_quiet_first_pass_parks_with_empty_known(self):
        code, out, err = self._park([])
        self.assertEqual(code, 0)
        self.assertIn("wake: park", out)
        self.assertIn("known: \n", out)
        self.assertIn("--wish w-2kfh1jkfpf1t", out)
        self.assertIn("quiet: sense:new1", err)

    def test_park_new_run_exited_without_a_line_is_an_error(self):
        dead = {"kind": "sense.exited", "id": "sense.exited:sense:new1",
                "data": {"run": "sense:new1", "sense": "forecast-bot/watch"}}
        code, out, err = self._park([dead])
        self.assertEqual(code, 1)
        self.assertIn("no first line", err)

    def test_park_reads_the_new_runs_first_line(self):
        said = {"kind": "sense.said", "id": "sense.said:sense:new1#1",
                "data": {"sense": "forecast-bot/watch", "line": "missed q47333 closed x"}}
        code, out, err = self._park([said])
        self.assertEqual(code, 0)
        self.assertIn("known: 47333 ", out)

    def test_sense_command_names_the_checkout_and_the_season(self):
        argv = rnd.sense_start_argv(535, "/cache/checkout", "/config/token")
        self.assertEqual(argv[:8], ["brnrd", "runtime", "sense", "watch", "--every", "15m", "--for", "535h"])
        self.assertIn("METACULUS_TOKEN_FILE=/config/token", argv)
        self.assertIn("PYTHONPATH=/cache/checkout", argv)
        self.assertEqual(argv[-1], "fall-futureeval-2026")
        self.assertNotIn("minibench", argv)


class RoundPostCommits(unittest.TestCase):
    def test_closed_folder_is_committed_and_the_open_one_stays(self):
        now = datetime.now(timezone.utc)
        env = os.environ.copy()
        env.update({
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
            "METACULUS_TOKEN": "t",
        })
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, env, clear=False):
            root = Path(tmp)
            repo, held = root / "repo", root / "held"
            (repo / "runs").mkdir(parents=True)
            import subprocess
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, env=env)
            old = held / "2026-12-14T1413Z"
            (old).mkdir(parents=True)
            (old / "questions.json").write_text(json.dumps({"questions": [
                {"question_id": 47341, "scheduled_close_time": _iso(now - timedelta(minutes=5))}]}))
            current = held / "2026-12-14T1700Z"
            (current / "entries").mkdir(parents=True)
            recs, _ = cli.questions.records_from_posts([_binary_post(1, 12, 80)])
            (current / "questions.json").write_text(json.dumps({"questions": recs}))
            (current / "entries" / "q12.json").write_text(json.dumps(
                {"question_id": 12, "probability": 0.4, "comment": REASON}))
            (current / "engines.json").write_text(json.dumps({"questions": [
                {"question_id": 12, "engine": "grok", "fallback": False}]}))

            def reads(qids, token):
                if reads.n == 0:
                    reads.n += 1
                    return {}
                return {12: [{"start_time": 1797200000.0, "end_time": None, "forecast_values": [0.6, 0.4]}]}
            reads.n = 0
            with mock.patch.object(api, "my_forecasts", side_effect=reads), \
                 mock.patch.object(api, "submit_forecast_and_comment", return_value=(201, {})):
                code, out = _run(["round", "post", "--dir", str(current), "--held", str(held),
                                  "--move-to", str(repo / "runs"), "--repo", str(repo)])
            self.assertEqual(code, 0, out)
            self.assertTrue((repo / "runs" / "2026-12-14T1413Z").is_dir())
            self.assertTrue((held / "2026-12-14T1700Z").is_dir())
            self.assertIn("committed ", out)
            self.assertIn("publish stays a separate call", out)
            receipt = json.loads((current / "receipts.jsonl").read_text())
            self.assertEqual(receipt["engine"], "grok")
            self.assertNotIn("fallback", receipt)
            message = subprocess.run(
                ["git", "-C", str(repo), "log", "-1", "--format=%s"],
                capture_output=True, text=True, check=True, env=env).stdout.strip()
            self.assertTrue(message.startswith("runs: round 1413Z (q47341), closed "), message)
