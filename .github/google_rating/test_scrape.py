"""Regression tests for the public Maps response seen by the Actions runner."""

from datetime import datetime, timezone
import json
import unittest
from unittest.mock import patch

from scrape import (
    CID, EMBED_PATH, MAX_BYTES, PLACE_ID, ScrapeError, fetch_rating, parse_embed,
)


def runner_payload():
    # Run 49905983430, English embed. Omit unrelated fields and tracking values.
    place = [None] * 40
    place[0] = [None, None, None, "15154059232500642343"]
    place[1] = "Bellissima Kosmetik & Head Spa"
    place[2] = ["Dr.-Schleyer-Straße 20", "Richard-Wagner-Ring 66", "76437 Rastatt"]
    place[3] = 5
    place[4] = "80 reviews"
    place[11] = [None, "bellissima-rastatt.de", None, None]
    place[27] = "ChIJQeaBoQXjlkcRJ_JtEpUITtI"
    data = [None] * 33
    data[21] = [None, None, None, place]
    return data


def embed(data):
    argument = json.dumps(data, ensure_ascii=False).replace("&", r"\u0026")
    return f'<script nonce="ignored">function onEmbedLoad() {{\n  initEmbed({argument});\n}}</script>'


class EmbedTests(unittest.TestCase):
    def test_runner_record_and_berlin_date(self):
        observed = datetime(2020, 12, 14, 23, 30, tzinfo=timezone.utc)
        record = parse_embed(embed(runner_payload()), checked_at=observed)
        self.assertEqual(record, {
            "schemaVersion": 1, "placeId": PLACE_ID,
            "rating": 5.0, "reviewCount": 80,
            "checkedAt": "2020-12-14T23:30:00Z", "checkedDate": "2020-12-15",
            "source": "google-maps-public",
        })

    def test_runner_address_includes_country(self):
        # Run 49906848763 returned this variant on all three runners.
        data = runner_payload()
        data[21][3][2][-1] = "76437 Rastatt, Germany"
        self.assertEqual(parse_embed(embed(data))["reviewCount"], 80)

    def test_summer_time(self):
        observed = datetime(2020, 7, 1, 22, 30, tzinfo=timezone.utc)
        self.assertEqual(parse_embed(embed(runner_payload()), checked_at=observed)["checkedDate"],
                         "2020-07-02")

    def test_naive_observation_time_is_rejected(self):
        with self.assertRaises(ScrapeError):
            parse_embed(embed(runner_payload()), checked_at=datetime(2020, 1, 1))

    def test_live_values_can_decrease_or_grow(self):
        for score, label, count in [(4.8, "78 reviews", 78), (3, "1 review", 1),
                                     (4.9, "1,234\u00a0reviews", 1234)]:
            with self.subTest(label=label):
                data = runner_payload()
                data[21][3][3:5] = [score, label]
                record = parse_embed(embed(data))
                self.assertEqual((record["rating"], record["reviewCount"]), (score, count))

    def test_all_profile_fields_must_match(self):
        for index, value in [
            (0, [None, None, None, "other"]), (1, "Bellissima Karlsruhe"),
            (2, ["76131 Karlsruhe"]), (2, ["76437 Rastatt elsewhere"]),
            (11, [None, "bellissima-rastatt.de.example.org"]), (27, "wrong-place"),
            (0, None), (11, []), (27, None),
        ]:
            with self.subTest(index=index, value=value):
                data = runner_payload()
                data[21][3][index] = value
                with self.assertRaises(ScrapeError):
                    parse_embed(embed(data))

    def test_star_only_profile_cannot_use_another_records_count(self):
        data = runner_payload()
        data[21][3][4] = None
        data[21].append(runner_payload()[21][3])
        with self.assertRaises(ScrapeError):
            parse_embed('<div class="F7nice">5,0</div>' + embed(data) + '80 reviews')

    def test_ambiguous_or_missing_counts(self):
        for value in [False, 80, None, "", "0 reviews", "-1 reviews", "1.2K reviews",
                      "1.234 reviews", "1,2 reviews", "80+", "80", "80 reviews 81 reviews"]:
            with self.subTest(value=value):
                data = runner_payload()
                data[21][3][4] = value
                with self.assertRaises(ScrapeError):
                    parse_embed(embed(data))

    def test_bad_rating(self):
        for value in [True, None, "5", 0, 5.1, 4.99, float("nan"), float("inf")]:
            with self.subTest(value=value):
                data = runner_payload()
                data[21][3][3] = value
                with self.assertRaises(ScrapeError):
                    parse_embed(embed(data))

    def test_expected_path_is_required(self):
        for data in [None, [], {}, [None] * 22, runner_payload()[21], [runner_payload()]]:
            with self.subTest(data=data), self.assertRaises(ScrapeError):
                parse_embed(embed(data))

    def test_malformed_ambiguous_or_non_script_data(self):
        valid = embed(runner_payload())
        for html in [
            "", "<form>Sign in</form>", "<div>5,0 (80)</div>",
            valid + valid, valid.replace(");", "); initEmbed([]);"),
            valid.replace(");", ", anotherArgument);"), valid.replace("initEmbed(", "initEmbed(foo("),
            valid.replace("script", "div"), valid.replace("nonce", "src"), f"<!--{valid}-->",
        ]:
            with self.subTest(html=html[:40]), self.assertRaises(ScrapeError):
                parse_embed(html)


class FetchTests(unittest.TestCase):
    def setUp(self):
        transport = patch("scrape.HTTPSConnection")
        self.addCleanup(transport.stop)
        self.transport = transport.start()
        self.connection = self.transport.return_value
        self.response = self.connection.getresponse.return_value
        self.response.status = 200
        self.response.headers.get_content_type.return_value = "text/html"
        self.response.read.return_value = embed(runner_payload()).encode()

    def test_fetch_is_a_bounded_anonymous_request(self):
        self.assertEqual(fetch_rating()["reviewCount"], 80)
        self.transport.assert_called_once_with("www.google.com", timeout=15)
        request = self.connection.request.call_args
        self.assertEqual(request.args, ("GET", EMBED_PATH))
        self.assertIn(CID, EMBED_PATH)
        self.assertEqual(set(request.kwargs["headers"]), {"User-Agent", "Cache-Control"})
        self.response.read.assert_called_once_with(MAX_BYTES + 1)
        self.connection.close.assert_called_once()

    def test_redirect_block_or_authentication_stops_immediately(self):
        for status in (301, 302, 401, 403, 404, 429):
            with self.subTest(status=status):
                self.connection.reset_mock()
                self.response.status = status
                with self.assertRaisesRegex(ScrapeError, str(status)):
                    fetch_rating()
                self.response.read.assert_not_called()
                self.connection.request.assert_called_once()
                self.connection.close.assert_called_once()

    def test_invalid_body_is_not_retried_or_logged(self):
        for raw in [b"private", b"private\xff", b"private" + b" " * MAX_BYTES]:
            self.connection.reset_mock()
            self.response.read.return_value = raw
            with self.assertRaises(ScrapeError) as error:
                fetch_rating()
            self.assertNotIn("private", str(error.exception))
            self.connection.request.assert_called_once()

    def test_wrong_content_type_is_rejected(self):
        self.response.headers.get_content_type.return_value = "application/json"
        with self.assertRaises(ScrapeError):
            fetch_rating()

    @patch("scrape.time.sleep")
    def test_transient_timeout_can_recover(self, sleep):
        self.connection.getresponse.side_effect = [TimeoutError(), self.response]
        self.assertEqual(fetch_rating()["reviewCount"], 80)
        sleep.assert_called_once()
        self.assertEqual(self.connection.close.call_count, 2)

    @patch("scrape.time.sleep")
    def test_persistent_gateway_failure_stops_after_one_retry(self, sleep):
        self.response.status = 503
        with self.assertRaises(ScrapeError):
            fetch_rating()
        sleep.assert_called_once()
        self.assertEqual(self.connection.request.call_count, 2)


if __name__ == "__main__":
    unittest.main()
