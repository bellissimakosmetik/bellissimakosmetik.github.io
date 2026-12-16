"""Publishing invariants: immutable snapshots, atomic commits, and safe retries."""

from __future__ import annotations

from copy import deepcopy
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import itertools
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import update
from core import HtmlPatchError, RatingDataError, render_html


BASELINE = {
    "schemaVersion": 1,
    "placeId": "ChIJQeaBoQXjlkcRJ_JtEpUITtI",
    "rating": 5.0,
    "reviewCount": 79,
    "checkedDate": "2026-12-10",
    "checkedAt": None,
    "source": "published-baseline",
}
INDEX = Path(__file__).resolve().parents[2] / "index.html"
VALID_ENV = {
    "GITHUB_REPOSITORY": update.REPOSITORY,
    "GITHUB_REF": "refs/heads/main",
    "GITHUB_TOKEN": "test-token-never-used-for-network",
}


def observation(**changes):
    record = {
        **BASELINE,
        "checkedDate": "2026-12-11",
        "checkedAt": "2026-12-11T05:17:00Z",
        "source": "google-maps-public",
    }
    record.update(changes)
    return record


def encoded(record):
    return json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def homepage(record=BASELINE, marker="original Hugo content"):
    return f"<!-- {marker} -->" + render_html(INDEX.read_text(encoding="utf-8"), record)


class SnapshotGitHub:
    """An immutable-head API fake that can inject a concurrent source deploy."""

    def __init__(self, snapshots, *, conflicts=0, patch_error=None):
        self.snapshots = snapshots
        self.index = 0
        self.conflicts = conflicts
        self.patch_error = patch_error
        self.calls = []
        self.file_reads = []
        self.tree_payloads = []
        self.commit_payloads = []
        self.ref_payloads = []

    @property
    def current(self):
        return self.snapshots[self.index]

    def file(self, path, revision):
        assert revision == self.current["sha"], "Read must be pinned to the current immutable head"
        self.file_reads.append((path, revision))
        return self.current["html"] if path == "index.html" else encoded(self.current["record"])

    def request(self, method, path, payload=None):
        self.calls.append((method, path, deepcopy(payload)))
        if (method, path) == ("GET", "git/ref/heads/main"):
            return {"object": {"sha": self.current["sha"]}}
        if (method, path) == ("GET", f"git/commits/{self.current['sha']}"):
            return {"tree": {"sha": self.current["tree"]}}
        if (method, path) == ("POST", "git/trees"):
            self.tree_payloads.append(deepcopy(payload))
            return {"sha": f"proposed-tree-{len(self.tree_payloads)}"}
        if (method, path) == ("POST", "git/commits"):
            self.commit_payloads.append(deepcopy(payload))
            return {"sha": f"proposed-commit-{len(self.commit_payloads)}"}
        if (method, path) == ("PATCH", "git/refs/heads/main"):
            self.ref_payloads.append(deepcopy(payload))
            if self.patch_error:
                raise update.ApiError(self.patch_error, method, path)
            if self.conflicts:
                self.conflicts -= 1
                self.index += 1
                raise update.ApiError(422, method, path)
            return {"object": {"sha": payload["sha"]}}
        raise AssertionError(f"Unexpected API operation: {method} {path}")


def snapshot(sha="head-1", record=BASELINE, html=None):
    return {
        "sha": sha,
        "tree": "tree-" + sha,
        "record": deepcopy(record),
        "html": homepage(record) if html is None else html,
    }


class RecordSelectionTests(unittest.TestCase):
    def test_restore_keeps_both_values_and_original_observation_time(self):
        cached = observation(rating=4.9, reviewCount=80)
        self.assertEqual(update.choose_record(cached, None), cached)

    def test_older_live_observation_cannot_roll_back_newer_cache(self):
        cached = observation(rating=4.8, reviewCount=82, checkedAt="2026-12-11T08:30:00Z")
        self.assertEqual(update.choose_record(cached, observation()), cached)

    def test_legitimate_rating_and_count_decreases_are_kept(self):
        observed = observation(rating=4.8, reviewCount=75)
        self.assertEqual(update.choose_record(BASELINE, observed), observed)

    def test_repeat_unchanged_check_same_day_does_not_create_timestamp_churn(self):
        cached = observation()
        later = observation(checkedAt="2026-12-11T06:17:00Z")
        self.assertEqual(update.choose_record(cached, later), cached)

    def test_new_successful_day_updates_date_even_with_unchanged_numbers(self):
        cached = observation(checkedDate="2026-12-10", checkedAt="2026-12-10T05:17:00Z")
        self.assertEqual(update.choose_record(cached, observation()), observation())

    def test_same_day_verified_result_supersedes_untimed_baseline_after_berlin_midnight(self):
        observed = observation(checkedDate="2026-12-10", checkedAt="2026-12-09T23:30:00Z")
        self.assertEqual(update.choose_record(BASELINE, observed), observed)


class AtomicCommitTests(unittest.TestCase):
    def test_one_commit_contains_only_rating_html_and_durable_snapshot(self):
        api = SnapshotGitHub([snapshot()])
        observed = observation(rating=4.9, reviewCount=80)
        revision, record, changed = update.commit_update(api, observed)
        self.assertEqual((revision, record, changed), ("proposed-commit-1", observed, True))
        self.assertEqual(len(api.tree_payloads), 1)
        self.assertEqual(api.tree_payloads[0]["base_tree"], "tree-head-1")
        entries = {entry["path"]: entry for entry in api.tree_payloads[0]["tree"]}
        self.assertEqual(set(entries), {"index.html", update.DATA_PATH})
        self.assertEqual(entries["index.html"]["content"], render_html(homepage(), observed))
        self.assertEqual(json.loads(entries[update.DATA_PATH]["content"]), observed)
        self.assertEqual(api.commit_payloads[0]["parents"], ["head-1"])
        self.assertEqual(api.ref_payloads, [{"sha": "proposed-commit-1", "force": False}])

    def test_no_change_issues_no_mutating_api_calls(self):
        api = SnapshotGitHub([snapshot(record=observation())])
        _, record, changed = update.commit_update(api, None)
        self.assertFalse(changed)
        self.assertEqual(record, observation())
        self.assertTrue(all(method == "GET" for method, _, _ in api.calls))

    def test_bad_observation_or_missing_card_is_rejected_before_any_mutation(self):
        for observed, html, exception in (
            (observation(reviewCount=0), homepage(), RatingDataError),
            (observation(), "<html><body>No rating card</body></html>", HtmlPatchError),
        ):
            with self.subTest(exception=exception.__name__):
                api = SnapshotGitHub([snapshot(html=html)])
                with self.assertRaises(exception):
                    update.commit_update(api, observed)
                self.assertTrue(all(method == "GET" for method, _, _ in api.calls))

    def test_retry_uses_new_hugo_content_and_newest_cached_observation(self):
        newer = observation(rating=4.8, reviewCount=82, checkedAt="2026-12-11T08:30:00Z")
        # A concurrent Hugo push can restore baseline HTML while preserving the
        # more recent last-good.json under .github.
        fresh_html = homepage(BASELINE, "new content from concurrent Hugo deploy")
        api = SnapshotGitHub([
            snapshot(),
            snapshot("head-2", record=newer, html=fresh_html),
        ], conflicts=1)
        with redirect_stdout(StringIO()):
            revision, selected, changed = update.commit_update(api, observation())
        self.assertEqual((revision, selected, changed), ("proposed-commit-2", newer, True))
        self.assertEqual(api.tree_payloads[1]["base_tree"], "tree-head-2")
        last_entries = {entry["path"]: entry for entry in api.tree_payloads[1]["tree"]}
        self.assertEqual(set(last_entries), {"index.html"})
        self.assertEqual(last_entries["index.html"]["content"], render_html(fresh_html, newer))
        self.assertEqual(api.commit_payloads[1]["parents"], ["head-2"])
        self.assertTrue(all(payload["force"] is False for payload in api.ref_payloads))
        self.assertIn(("index.html", "head-2"), api.file_reads)
        self.assertIn((update.DATA_PATH, "head-2"), api.file_reads)

    def test_permission_failure_is_not_retried_as_a_race(self):
        api = SnapshotGitHub([snapshot()], patch_error=403)
        with self.assertRaises(update.ApiError):
            update.commit_update(api, observation())
        self.assertEqual(len(api.ref_payloads), 1)

    def test_repeated_conflicts_stop_after_three_attempts_without_force(self):
        api = SnapshotGitHub([snapshot(f"head-{i}") for i in range(4)], conflicts=3)
        with redirect_stdout(StringIO()), self.assertRaises(update.ApiError):
            update.commit_update(api, observation())
        self.assertEqual(len(api.ref_payloads), 3)
        self.assertTrue(all(payload["force"] is False for payload in api.ref_payloads))


class CommandSafetyTests(unittest.TestCase):
    def test_local_check_is_read_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / update.DATA_PATH).parent.mkdir(parents=True)
            files = {"index.html": homepage(), update.DATA_PATH: encoded(BASELINE)}
            for name, text in files.items():
                (root / name).write_text(text, encoding="utf-8")
            with patch.dict(update.os.environ, {}, clear=True), redirect_stdout(StringIO()):
                self.assertEqual(update.main(["check", "--root", directory]), 0)
            self.assertEqual({name: (root / name).read_text(encoding="utf-8") for name in files}, files)

    def test_scrape_failure_never_creates_a_github_client_or_mutates_data(self):
        failed_scraper = SimpleNamespace(fetch_rating=Mock(side_effect=RuntimeError("Google unavailable")))
        with patch.dict("sys.modules", {"scrape": failed_scraper}), patch.dict(update.os.environ, VALID_ENV, clear=True):
            with patch.object(update, "GitHub") as client, redirect_stderr(StringIO()):
                self.assertEqual(update.main(["publish", "--mode", "refresh"]), 1)
                client.assert_not_called()

    def test_wrong_repository_or_branch_is_rejected_before_api_access(self):
        for changes in ({"GITHUB_REPOSITORY": "someone/else"}, {"GITHUB_REF": "refs/heads/test"}):
            with self.subTest(changes=changes), patch.dict(update.os.environ, {**VALID_ENV, **changes}, clear=True):
                with patch.object(update, "GitHub") as client, redirect_stderr(StringIO()):
                    self.assertEqual(update.main(["publish", "--mode", "restore"]), 1)
                    client.assert_not_called()

    def test_changed_pages_configuration_stops_before_committing(self):
        client = Mock()
        client.request.return_value = {"source": {"branch": "gh-pages", "path": "/"}}
        with patch.dict(update.os.environ, VALID_ENV, clear=True), patch.object(update, "GitHub", return_value=client):
            with patch.object(update, "commit_update") as commit, redirect_stderr(StringIO()):
                self.assertEqual(update.main(["publish", "--mode", "restore"]), 1)
                commit.assert_not_called()
        client.request.assert_called_once_with("GET", "pages")


class DeploymentVerificationTests(unittest.TestCase):
    @patch.object(update.time, "sleep")
    def test_delayed_automatic_build_is_reused(self, sleep):
        api = Mock()
        api.request.side_effect = [
            {"status": "built", "commit": "previous"},
            {"status": "building", "commit": "expected"},
        ]
        update.ensure_pages_build(api, "expected")
        sleep.assert_called_once()
        self.assertTrue(all(call.args[0] == "GET" for call in api.request.call_args_list))

    @patch.object(update.time, "sleep")
    def test_missing_automatic_build_is_requested_once(self, sleep):
        api = Mock()
        api.request.return_value = {"status": "built", "commit": "previous"}
        update.ensure_pages_build(api, "expected")
        sleep.assert_called_once()
        self.assertEqual([call.args for call in api.request.call_args_list], [
            ("GET", "pages/builds/latest"), ("GET", "pages/builds/latest"),
            ("POST", "pages/builds"),
        ])

    def test_queued_build_alone_is_never_reported_as_deployed(self):
        api = Mock()
        api.request.side_effect = lambda method, path: {"status": "queued", "commit": "expected"}
        ticks = itertools.count()
        with patch.object(update.time, "monotonic", side_effect=lambda: next(ticks)):
            with patch.object(update.time, "sleep"), patch.object(update, "read_live_html") as live:
                with self.assertRaises(update.PublishError):
                    update.deploy_and_verify(api, "expected", observation(), deadline_seconds=3)
                live.assert_not_called()
        self.assertTrue(all(call.args[0] == "GET" for call in api.request.call_args_list))

    def test_success_waits_for_matching_public_card_after_completed_build(self):
        api = Mock()
        api.request.side_effect = lambda method, path: {"status": "built", "commit": "expected"}
        ticks = itertools.count()
        with patch.object(update.time, "monotonic", side_effect=lambda: next(ticks)), patch.object(update.time, "sleep"):
            with patch.object(update, "read_live_html", side_effect=[homepage(), homepage(observation())]) as live:
                with redirect_stdout(StringIO()):
                    update.deploy_and_verify(api, "expected", observation(), deadline_seconds=10)
                self.assertEqual(live.call_count, 2)

    def test_concurrent_hugo_overwrite_is_repaired_and_final_record_is_verified(self):
        api = Mock()
        builds = iter((
            {"status": "building", "commit": "expected"},
            {"status": "built", "commit": "new-hugo-head"},
            {"status": "building", "commit": "restored-head"},
            {"status": "built", "commit": "restored-head"},
        ))

        def request(method, path):
            if (method, path) == ("POST", "pages/builds"):
                return {"status": "queued"}
            if (method, path) == ("GET", "pages/builds/latest"):
                return next(builds)
            if (method, path) == ("GET", "compare/expected...new-hugo-head"):
                return {"status": "ahead"}
            raise AssertionError(f"Unexpected API operation: {method} {path}")

        api.request.side_effect = request
        newer = observation(rating=4.8, reviewCount=82, checkedAt="2026-12-11T08:30:00Z")
        ticks = itertools.count()
        pages = [homepage(BASELINE, "new Hugo content"), homepage(newer, "new Hugo content")]
        with patch.object(update.time, "monotonic", side_effect=lambda: next(ticks)), patch.object(update.time, "sleep"):
            with patch.object(update, "commit_update", return_value=("restored-head", newer, True)) as restore:
                with patch.object(update, "read_live_html", side_effect=pages), redirect_stdout(StringIO()):
                    result = update.deploy_and_verify(api, "expected", observation(), deadline_seconds=10)
        self.assertEqual(result, newer)
        restore.assert_called_once_with(api, None)
        build_requests = [call for call in api.request.call_args_list if call.args == ("POST", "pages/builds")]
        self.assertEqual(build_requests, [])

    def test_pages_build_failure_is_not_reported_as_success(self):
        api = Mock()
        api.request.return_value = {"status": "errored", "commit": "expected"}
        with patch.object(update, "read_live_html") as live:
            with self.assertRaisesRegex(update.PublishError, "failed build"):
                update.deploy_and_verify(api, "expected", observation())
            live.assert_not_called()


if __name__ == "__main__":
    unittest.main()
