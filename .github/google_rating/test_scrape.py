"""Offline checks for the exact public business-header extraction boundary."""

from __future__ import annotations

import copy
import sys
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from scrape import (
    BUSINESS_NAME,
    MAPS_URL,
    ALTERNATIVE_MAPS_URL,
    PLACE_ID,
    _diagnostic,
    ScrapeError,
    _page_kind,
    _reject_consent,
    fetch_rating,
    parse_header_snapshot,
)


OBSERVED_AT = datetime(2020, 12, 14, 23, 30, 0, tzinfo=timezone.utc)


def header_snapshot() -> dict:
    # Snapshot of the observed .F7nice ARIA labels; no review content is needed.
    return {
        "pageUrl": MAPS_URL,
        "mainCount": 1,
        "mainLabel": BUSINESS_NAME,
        "headingCount": 1,
        "heading": BUSINESS_NAME,
        "summaryCount": 1,
        "summaryLabels": ["5,0\u00a0Sterne ", "79 Rezensionen"],
        "addressCount": 1,
        "address": "Adresse: Bahnhofstraße 25, 76437 Rastatt",
        "websiteCount": 1,
        "website": "https://bellissima-rastatt.de/",
    }


class HeaderExtractionTests(unittest.TestCase):
    def parse(self, snapshot: dict) -> dict:
        return parse_header_snapshot(snapshot, checked_at=OBSERVED_AT)

    def test_observed_german_header_yields_only_validated_aggregate_record(self) -> None:
        snapshot = header_snapshot()
        original = copy.deepcopy(snapshot)
        self.assertEqual(
            self.parse(snapshot),
            {
                "schemaVersion": 1,
                "placeId": PLACE_ID,
                "rating": 5.0,
                "reviewCount": 79,
                "checkedAt": "2020-12-14T23:30:00Z",
                "checkedDate": "2020-12-15",
                "source": "google-maps-public",
            },
        )
        self.assertEqual(snapshot, original)

    def test_english_labels_and_thousands_separators(self) -> None:
        snapshot = header_snapshot()
        snapshot["summaryLabels"] = ["4.9 stars", "1,234 reviews"]
        record = self.parse(snapshot)
        self.assertEqual((record["rating"], record["reviewCount"]), (4.9, 1234))

    def test_german_grouped_count_and_reversed_labels(self) -> None:
        snapshot = header_snapshot()
        snapshot["summaryLabels"] = ["1.234 Rezensionen", "4,8 Sterne"]
        record = self.parse(snapshot)
        self.assertEqual((record["rating"], record["reviewCount"]), (4.8, 1234))

    def test_berlin_summer_date_uses_local_day(self) -> None:
        record = parse_header_snapshot(
            header_snapshot(),
            checked_at=datetime(2020, 7, 1, 22, 30, tzinfo=timezone.utc),
        )
        self.assertEqual(record["checkedDate"], "2020-07-02")

    def test_wrong_business_or_location_cannot_supply_rating(self) -> None:
        for field, value in [
            ("mainLabel", "Bellissima Karlsruhe"),
            ("heading", "Bellissima Karlsruhe"),
            ("address", "Adresse: 76131 Karlsruhe"),
            ("website", "https://another-business.example/"),
            ("website", "https://bellissima-rastatt.de.attacker.example/"),
            ("website", "https://bellissima-rastatt.de@attacker.example/"),
        ]:
            with self.subTest(field=field, value=value):
                snapshot = header_snapshot()
                snapshot[field] = value
                with self.assertRaises(ScrapeError):
                    self.parse(snapshot)

    def test_missing_or_ambiguous_identity_and_header_are_rejected(self) -> None:
        for field in ["mainCount", "headingCount", "summaryCount", "addressCount", "websiteCount"]:
            for value in [0, 2]:
                with self.subTest(field=field, value=value):
                    snapshot = header_snapshot()
                    snapshot[field] = value
                    with self.assertRaises(ScrapeError):
                        self.parse(snapshot)

    def test_individual_review_stars_are_not_aggregate_values(self) -> None:
        for labels in [["5 Sterne"], ["5 Sterne", "4 Sterne"], ["5,0 Sterne", "79 Rezensionen", "1 Stern"]]:
            with self.subTest(labels=labels):
                snapshot = header_snapshot()
                snapshot["summaryLabels"] = labels
                with self.assertRaises(ScrapeError):
                    self.parse(snapshot)

    def test_review_list_fields_cannot_substitute_for_header(self) -> None:
        snapshot = header_snapshot()
        snapshot["summaryLabels"] = []
        snapshot["reviewLabels"] = ["5,0 Sterne", "79 Rezensionen"]
        with self.assertRaises(ScrapeError):
            self.parse(snapshot)

    def test_invalid_or_abbreviated_numbers_do_not_replace_existing_values(self) -> None:
        for labels in [
            ["5,1 Sterne", "79 Rezensionen"],
            ["0 Sterne", "79 Rezensionen"],
            ["NaN Sterne", "79 Rezensionen"],
            ["4,99 Sterne", "79 Rezensionen"],
            ["5,0 Sterne", "0 Rezensionen"],
            ["5,0 Sterne", "1,2 Tsd. Rezensionen"],
            ["5,0 Sterne", "12.34 Rezensionen"],
            ["5,0 Sterne", "-79 Rezensionen"],
            ["5,0 Sterne", None],
        ]:
            with self.subTest(labels=labels):
                snapshot = header_snapshot()
                snapshot["summaryLabels"] = labels
                with self.assertRaises(ScrapeError):
                    self.parse(snapshot)

    def test_one_aria_label_can_be_correlated_with_exact_visible_summary(self) -> None:
        for aria in ("5,0 Sterne", "80 Rezensionen"):
            with self.subTest(aria=aria):
                snapshot = header_snapshot()
                snapshot["summaryLabels"] = [aria]
                snapshot["summaryVisibleText"] = "5,0\n(80)"
                record = self.parse(snapshot)
                self.assertEqual((record["rating"], record["reviewCount"]), (5.0, 80))

    def test_one_aria_label_fallback_handles_grouped_counts(self) -> None:
        snapshot = header_snapshot()
        snapshot["summaryLabels"] = ["4.9 stars"]
        snapshot["summaryVisibleText"] = "4.9\n(1,234)"
        record = self.parse(snapshot)
        self.assertEqual((record["rating"], record["reviewCount"]), (4.9, 1234))

    def test_one_aria_label_cannot_trust_unscoped_or_ambiguous_numbers(self) -> None:
        for text in (None, "5,0", "79 reviews", "5,0 (79) 1 Stern", "5,0 (1,2 Tsd.)", "4,99 (80)", "5,0 (0)", "5,0 (12.34)"):
            with self.subTest(text=text):
                snapshot = header_snapshot()
                snapshot["summaryLabels"] = ["5,0 Sterne"]
                if text is not None:
                    snapshot["summaryVisibleText"] = text
                with self.assertRaises(ScrapeError):
                    self.parse(snapshot)

    def test_one_aria_label_must_match_visible_summary(self) -> None:
        for aria, text in (
            ("4,9 Sterne", "5,0 (80)"),
            ("79 Rezensionen", "5,0 (80)"),
            ("4 Sterne", "5,0 (80)"),
            ("4,8 Sterne und 80 Rezensionen", "4,8 (80)"),
        ):
            with self.subTest(aria=aria):
                snapshot = header_snapshot()
                snapshot["summaryLabels"] = [aria]
                snapshot["summaryVisibleText"] = text
                with self.assertRaises(ScrapeError):
                    self.parse(snapshot)

    def test_two_aria_labels_cannot_contradict_visible_numbers(self) -> None:
        snapshot = header_snapshot()
        snapshot["summaryLabels"] = ["5,0 Sterne", "79 Rezensionen"]
        snapshot["summaryVisibleText"] = "5,0\n(80)"
        with self.assertRaises(ScrapeError):
            self.parse(snapshot)

    def test_structured_summary_recovers_a_single_aria_label_without_full_combined_text(self) -> None:
        for aria in ("5,0 Sterne", "80 Rezensionen"):
            for whole in ("5,0 80", "5,0", "(80)", "5,0 • (80)"):
                with self.subTest(aria=aria, whole=whole):
                    snap = header_snapshot()
                    snap["summaryLabels"] = [aria]
                    snap["summaryVisibleText"] = whole
                    snap["summaryParts"] = [
                        {"visibleText": "5,0", "textContent": "5,0"},
                        {"visibleText": "(80)", "textContent": "(80)"},
                    ]
                    result = self.parse(snap)
                    self.assertEqual((result["rating"], result["reviewCount"]), (5.0, 80))

    def test_two_fields_allow_secondary_text_content_when_inner_text_is_empty(self) -> None:
        snap = header_snapshot()
        snap["summaryLabels"] = ["5,0 Sterne"]
        snap["summaryVisibleText"] = "5,0"
        snap["summaryParts"] = [
            {"visibleText": "5,0", "textContent": "5,0"},
            {"visibleText": "", "textContent": "(80)"},
        ]
        self.assertEqual(self.parse(snap)["reviewCount"], 80)
        snap["summaryLabels"] = ["80 Rezensionen"]
        snap["summaryParts"] = [
            {"visibleText": "", "textContent": "5,0"},
            {"visibleText": "(80)", "textContent": "(80)"},
        ]
        self.assertEqual(self.parse(snap)["rating"], 5.0)

    def test_structured_numeric_part_can_be_localized(self) -> None:
        snap = header_snapshot()
        snap["summaryLabels"] = ["4.9 stars"]
        snap["summaryVisibleText"] = "4.9 | 1,234"
        snap["summaryParts"] = [
            {"visibleText": "4.9", "textContent": "4.9"},
            {"visibleText": "1,234", "textContent": "1,234"},
        ]
        result = self.parse(snap)
        self.assertEqual((result["rating"], result["reviewCount"]), (4.9, 1234))

    def test_structured_summary_ambiguity_is_never_published(self) -> None:
        cases = [
            ([{"visibleText": "5,0", "textContent": "5,0"}], "5,0 Sterne"),
            ([{"visibleText": "5,0", "textContent": "5,0"},
              {"visibleText": "(80)", "textContent": "(81)"}], "5,0 Sterne"),
            ([{"visibleText": "5,0", "textContent": "5,0"},
              {"visibleText": "(80)", "textContent": "(80)"}], "79 Rezensionen"),
            ([{"visibleText": "4,9", "textContent": "4,9"},
              {"visibleText": "(80)", "textContent": "(80)"}], "5,0 Sterne"),
            ([{"visibleText": "5,0", "textContent": "5,0"},
              {"visibleText": "", "textContent": ""}], "5,0 Sterne"),
            ([{"visibleText": "5,0", "textContent": "5,0"},
              {"visibleText": "(80)", "textContent": "(80)"},
              {"visibleText": "(81)", "textContent": "(81)"}], "5,0 Sterne"),
        ]
        for parts, label in cases:
            with self.subTest(parts=parts, label=label):
                snap = header_snapshot()
                snap["summaryLabels"] = [label]
                snap["summaryVisibleText"] = "5,0 ..."
                snap["summaryParts"] = parts
                with self.assertRaises(ScrapeError):
                    self.parse(snap)

    def test_fallback_does_not_read_review_list(self) -> None:
        snap = header_snapshot()
        snap["summaryLabels"] = ["5,0 Sterne"]
        snap["summaryVisibleText"] = "5,0"
        snap["summaryParts"] = [
            {"visibleText": "5,0", "textContent": "5,0"},
            {"visibleText": "", "textContent": ""},
        ]
        snap["reviewLabels"] = ["80 Rezensionen"]
        with self.assertRaises(ScrapeError):
            self.parse(snap)

    def test_lower_valid_values_are_not_rejected_as_stale(self) -> None:
        snapshot = header_snapshot()
        snapshot["summaryLabels"] = ["4,9 Sterne", "78 Rezensionen"]
        record = self.parse(snapshot)
        self.assertEqual((record["rating"], record["reviewCount"]), (4.9, 78))

    def test_consent_login_and_challenge_pages_cannot_supply_values(self) -> None:
        for url in [
            "https://consent.google.com/m?continue=anything",
            "https://accounts.google.com/ServiceLogin",
            "https://www.google.com/sorry/index",
            "https://sorry.google.com/sorry/",
            "https://www.google.com.attacker.example/maps/place/Bellissima",
            "http://www.google.com/maps/",
        ]:
            with self.subTest(url=url):
                snapshot = header_snapshot()
                snapshot["pageUrl"] = url
                with self.assertRaises(ScrapeError):
                    self.parse(snapshot)

    def test_wrong_place_id_in_url_is_rejected(self) -> None:
        snapshot = header_snapshot()
        for url in (MAPS_URL, ALTERNATIVE_MAPS_URL):
            snapshot["pageUrl"] = url.replace(PLACE_ID, "wrong-place")
            with self.assertRaises(ScrapeError):
                self.parse(snapshot)

    def test_second_public_url_resolves_to_the_same_verified_business(self) -> None:
        self.assertIn('q=place_id:' + PLACE_ID, ALTERNATIVE_MAPS_URL)
        snapshot = header_snapshot()
        snapshot['pageUrl'] = ALTERNATIVE_MAPS_URL
        self.assertEqual(self.parse(snapshot)['reviewCount'], 79)
        snapshot['website'] = 'https://other.example/'
        with self.assertRaises(ScrapeError):
            self.parse(snapshot)

    def test_timeout_diagnostics_contain_only_structural_counts(self) -> None:
        text = _diagnostic('maps', {
            'main': 1, 'heading': 1, 'summary': 0, 'address': 1, 'website': 1,
            'labels': 0, 'reject': 0, 'raw_page': 'private review data',
        })
        self.assertIn('summary=0', text)
        self.assertNotIn('private review', text)
        self.assertNotIn('raw_page', text)

    def test_canonical_google_place_url_still_requires_business_identity(self) -> None:
        snapshot = header_snapshot()
        snapshot["pageUrl"] = "https://www.google.com/maps/place/Bellissima+Kosmetik+%26+Head+Spa/"
        self.assertEqual(self.parse(snapshot)["reviewCount"], 79)
        snapshot["website"] = "https://another-business.example/"
        with self.assertRaises(ScrapeError):
            self.parse(snapshot)

    def test_naive_observation_time_is_rejected(self) -> None:
        with self.assertRaises(ScrapeError):
            parse_header_snapshot(header_snapshot(), checked_at=datetime(2020, 1, 1))

    def test_missing_playwright_fails_without_network_or_writes(self) -> None:
        with patch.dict(sys.modules, {"playwright": None, "playwright.async_api": None}):
            with self.assertRaisesRegex(ScrapeError, "Playwright"):
                fetch_rating()


class _ConsentButtons:
    def __init__(self, names: list[str], clicks: list[str]):
        self.names = names
        self.clicks = clicks

    async def count(self) -> int:
        return len(self.names)

    async def click(self, **kwargs) -> None:
        if len(self.names) != 1:
            raise AssertionError("Only one clearly identified reject button may be clicked")
        self.clicks.append(self.names[0])


class _ConsentPage:
    def __init__(self, names: list[str]):
        self.names = names
        self.clicks: list[str] = []

    def get_by_role(self, role: str, *, name):
        if role != "button":
            raise AssertionError("Consent interaction must select a button")
        return _ConsentButtons([item for item in self.names if name.fullmatch(item)], self.clicks)


class ConsentTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_reject_all_is_clicked_in_supported_languages(self) -> None:
        for reject, accept in [("Alle ablehnen", "Alle akzeptieren"), ("Reject all", "Accept all")]:
            with self.subTest(reject=reject):
                page = _ConsentPage([accept, reject, "Sign in"])
                self.assertTrue(await _reject_consent(page, already_clicked=False))
                self.assertEqual(page.clicks, [reject])

    async def test_accept_button_is_never_used_as_fallback(self) -> None:
        page = _ConsentPage(["Accept all", "Sign in"])
        self.assertFalse(await _reject_consent(page, already_clicked=False))
        self.assertEqual(page.clicks, [])

    async def test_ambiguous_reject_buttons_are_not_clicked(self) -> None:
        page = _ConsentPage(["Reject all", "Alle ablehnen"])
        with self.assertRaises(ScrapeError):
            await _reject_consent(page, already_clicked=False)
        self.assertEqual(page.clicks, [])

    async def test_second_consent_click_is_refused(self) -> None:
        page = _ConsentPage(["Reject all"])
        with self.assertRaises(ScrapeError):
            await _reject_consent(page, already_clicked=True)
        self.assertEqual(page.clicks, [])

    async def test_only_google_consent_host_is_recognized(self) -> None:
        self.assertEqual(_page_kind("https://consent.google.com/m?hl=de"), "consent")
        with self.assertRaises(ScrapeError):
            _page_kind("https://consent.google.com.attacker.example/m")


if __name__ == "__main__":
    unittest.main()
