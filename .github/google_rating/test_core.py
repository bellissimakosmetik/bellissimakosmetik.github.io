"""Data-integrity and byte-preservation regressions for the published rating card."""

from copy import deepcopy
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
import unittest
from unittest.mock import patch

import core


NOW = datetime(2026, 12, 14, 8, 30, tzinfo=timezone.utc)
BASELINE = {
    "schemaVersion": 1,
    "placeId": core.PLACE_ID,
    "rating": 5.0,
    "reviewCount": 79,
    "checkedDate": "2026-12-10",
    "checkedAt": None,
    "source": "published-baseline",
}
CARD = (
    '<section class="home-reviews" aria-labelledby="home-reviews-title">\n'
    '<h2 id="home-reviews-title">Was unsere Kunden sagen</h2>'
    '<span class="home-reviews__source">Bellissima Kosmetik &amp; Head Spa</span>'
    '<div class="home-reviews__scoreline">'
    '<span data-note=\'aria-label="unrelated"\' class="home-reviews__score" '
    'aria-label="5,0 von 5 Sternen">5,0</span>'
    '<span class="home-reviews__stars" aria-hidden="true">★★★★★</span></div>'
    '<p class="home-reviews__count">79 Google-Bewertungen</p>'
    '<p class="home-reviews__date">Stand: 10.12.2026</p>'
    '<a class="home-reviews__link" href="https://www.google.com/maps/search/?'
    'api=1&amp;query=Bellissima&amp;query_place_id=' + core.PLACE_ID + '">'
    'Google-Rezensionen lesen <span aria-hidden="true">↗</span></a>'
    "</section>"
)
PREFIX = (
    '<!doctype html>\r\n<html lang="de"><head>'
    '<script type="application/ld+json">{"ratingValue":5.0,"reviewCount":79}</script>'
    "</head><body><!-- ä € outside -->"
    '<p class="home-reviews__count">Do not replace 79 here</p>\n'
)
SUFFIX = '<footer data-x="79 &amp; 5,0">Original footer</footer></body></html>'


class CardContents(HTMLParser):
    """Independent output reader; does not know or use patch positions."""

    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.values = {}
        self.labels = {}
        self.active = None
        self.level = 0
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if self.active is not None:
            self.level += 1
        classes = attributes.get("class", "").split()
        for name in ("score", "count", "date", "stars"):
            if "home-reviews__" + name in classes:
                self.active = name
                self.level = 1
                self.values[name] = ""
                self.labels[name] = attributes.get("aria-label")

    def handle_endtag(self, tag):
        if self.active is not None:
            self.level -= 1
            if self.level == 0:
                self.active = None

    def handle_data(self, data):
        if self.active is not None:
            self.values[self.active] += data


class CoreTests(unittest.TestCase):
    def setUp(self):
        clock = patch("core._utc_now", return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def snapshot(self, **changes):
        result = deepcopy(BASELINE)
        result.update(changes)
        return result

    def test_google_display_numbers_in_both_locales(self):
        for text, expected in (
            ("5,0", 5.0), ("4.9", 4.9), ("5", 5.0),
            ("5,0\u00a0Sterne ", 5.0), ("4,9 von 5 Sternen", 4.9),
            ("4.9 out of 5 stars", 4.9), ("Rated 4.9 out of 5", 4.9),
        ):
            with self.subTest(text=text):
                self.assertEqual(core.parse_rating(text), expected)
        for text, expected in (
            ("79", 79), ("(79)", 79), ("79 Rezensionen", 79),
            ("79 Bewertungen", 79), ("(79) reviews", 79),
            ("1.234", 1234), ("1,234", 1234), ("1 234", 1234),
            ("1\u202f234 Rezensionen", 1234), ("1\u00a0234", 1234),
            ("1.234.567", 1234567), ("1,234,567 reviews", 1234567),
        ):
            with self.subTest(text=text):
                self.assertEqual(core.parse_count(text), expected)

    def test_ambiguous_abbreviated_and_nonfinite_numbers_are_rejected(self):
        for value in ("4,90", "4.900", "4,9 (79)", "5/5", "NaN", "5.1", "0", True,
                      float("nan"), float("inf"), 10 ** 400, None):
            with self.subTest(rating=value):
                with self.assertRaises(core.RatingDataError):
                    core.parse_rating(value)
        for value in ("1,2", "1.2", "1.2K", "1,2 Tsd.", "12.34", "1,234.567",
                      "1 23", "79.0", "79/80", "-1", "0", "(79", "79+",
                      "79 reviews reviews", "", True, 79.0, None):
            with self.subTest(count=value):
                with self.assertRaises(core.RatingDataError):
                    core.parse_count(value)

    def test_exact_schema_and_types(self):
        for changes in (
            {"schemaVersion": 2}, {"schemaVersion": True},
            {"placeId": "another-place"}, {"reviewCount": 79.0},
            {"reviewCount": True}, {"reviewCount": 0}, {"rating": "5.0"},
            {"rating": True}, {"rating": float("nan")}, {"rating": 5.1},
            {"source": "unknown"}, {"unexpected": "field"},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(core.RatingDataError):
                    core.validate_record(self.snapshot(**changes))
        missing = self.snapshot()
        del missing["checkedAt"]
        with self.assertRaises(core.RatingDataError):
            core.validate_record(missing)

    def test_snapshot_copy_and_legitimate_decreases(self):
        original = self.snapshot(rating=4.8, reviewCount=72)
        unchanged = deepcopy(original)
        result = core.validate_record(original)
        self.assertEqual(result["rating"], 4.8)
        self.assertEqual(result["reviewCount"], 72)
        self.assertEqual(original, unchanged)
        self.assertIsNot(result, original)

    def test_baseline_and_google_acquisition_timestamps(self):
        self.assertIsNone(core.validate_record(BASELINE)["checkedAt"])
        with self.assertRaises(core.RatingDataError):
            core.validate_record(self.snapshot(source="google-maps-public"))
        record = self.snapshot(
            source="google-maps-public",
            checkedAt="2026-12-10T23:30:00+00:00",
            checkedDate="2026-12-11",
        )
        self.assertEqual(core.validate_record(record)["checkedAt"], "2026-12-10T23:30:00Z")
        # Summer time changes the day at 22:00 UTC, winter time at 23:00 UTC.
        summer = self.snapshot(
            source="google-maps-public",
            checkedAt="2026-06-10T22:30:00Z",
            checkedDate="2026-06-11",
        )
        self.assertEqual(core.validate_record(summer)["checkedDate"], "2026-06-11")

    def test_invalid_future_and_wrong_local_dates_are_rejected(self):
        for changes in (
            {"checkedDate": "2026-02-30"},
            {"checkedDate": "2026-12-15"},
            {"checkedDate": "10.12.2026"},
            {"checkedAt": "2026-12-10T10:00:00"},
            {"checkedAt": "2026-12-10T10:00:00+01:00"},
            {"checkedAt": "2026-12-10T10:00:00-00:00"},
            {"checkedAt": "2026-12-10T24:00:00Z"},
            {"checkedAt": "2026-12-10T23:30:00Z", "checkedDate": "2026-12-10"},
            {"checkedAt": "2026-12-14T08:30:01Z", "checkedDate": "2026-12-14"},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(core.RatingDataError):
                    core.validate_record(self.snapshot(**changes))

    def test_only_card_fields_change_and_outside_bytes_are_identical(self):
        before = PREFIX + CARD + SUFFIX
        result = core.render_html(
            before, self.snapshot(rating=4.8, reviewCount=72, checkedDate="2026-12-12")
        )
        self.assertEqual(result[:len(PREFIX)].encode(), PREFIX.encode())
        self.assertEqual(result[-len(SUFFIX):].encode(), SUFFIX.encode())
        self.assertIn('data-note=\'aria-label="unrelated"\'', result)
        self.assertIn('Bellissima Kosmetik &amp; Head Spa', result)
        self.assertIn('query_place_id=' + core.PLACE_ID, result)
        view = CardContents(result)
        self.assertEqual(view.values["score"], "4,8")
        self.assertEqual(view.labels["score"], "4,8 von 5 Sternen")
        self.assertEqual(view.values["count"], "72 Google-Bewertungen")
        self.assertEqual(view.values["date"], "Stand: 12.12.2026")
        self.assertIn("width:96%", result)
        self.assertEqual(result.count('application/ld+json'), 1)

    def test_render_is_idempotent_and_full_stars_return_without_extra_markup(self):
        lower = self.snapshot(rating=4.9, reviewCount=78)
        once = core.render_html(CARD, lower)
        self.assertEqual(core.render_html(once, lower), once)
        self.assertIn("width:98%", once)
        self.assertEqual(core.render_html(once, BASELINE), CARD)

    def test_missing_or_duplicate_scoped_fields_fail(self):
        for class_name in (
            "home-reviews__score", "home-reviews__count", "home-reviews__date",
            "home-reviews__stars", "home-reviews__link",
        ):
            with self.subTest(missing=class_name):
                missing = CARD.replace(f'class="{class_name}"', 'class="other"', 1)
                with self.assertRaises(core.HtmlPatchError):
                    core.render_html(missing, BASELINE)
            with self.subTest(duplicate=class_name):
                doubled = CARD.replace("</section>", f'<span class="{class_name}">x</span></section>')
                with self.assertRaises(core.HtmlPatchError):
                    core.render_html(doubled, BASELINE)
        with self.assertRaises(core.HtmlPatchError):
            core.render_html(CARD + CARD, BASELINE)
        with self.assertRaises(core.HtmlPatchError):
            core.render_html(CARD.replace('class="home-reviews"', 'class="other"'), BASELINE)

    def test_wrong_profile_duplicate_place_ids_and_non_google_links_fail(self):
        for html in (
            CARD.replace(core.PLACE_ID, "another-place"),
            CARD.replace("www.google.com", "www.google.com.example.org"),
            CARD.replace("https://", "http://"),
            CARD.replace(core.PLACE_ID, core.PLACE_ID + "&amp;query_place_id=another-place"),
        ):
            with self.subTest(html=html):
                with self.assertRaises(core.HtmlPatchError):
                    core.render_html(html, BASELINE)

    def test_malformed_overlapping_or_ambiguous_attributes_fail(self):
        variants = (
            CARD.replace('aria-label="5,0 von 5 Sternen"',
                         'aria-label="5,0 von 5 Sternen" aria-label="duplicate"'),
            CARD.replace('class="home-reviews__score"',
                         'class="home-reviews__score" class="home-reviews__score"'),
            CARD.replace("</section>", ""),
            CARD.replace(">5,0</span>", ">5,0"),
            CARD.replace('class="home-reviews__score"', 'class="home-reviews__score home-reviews__count"')
                .replace('<p class="home-reviews__count">79 Google-Bewertungen</p>', ""),
        )
        for html in variants:
            with self.subTest(html=html):
                with self.assertRaises(core.HtmlPatchError):
                    core.render_html(html, BASELINE)

    def test_attribute_quote_styles_are_preserved_without_matching_data_values(self):
        input_html = CARD.replace(
            'aria-label="5,0 von 5 Sternen"', "ARIA-LABEL='5,0 von 5 Sternen'"
        )
        result = core.render_html(input_html, self.snapshot(rating=4.7))
        self.assertIn("ARIA-LABEL='4,7 von 5 Sternen'", result)
        self.assertIn('data-note=\'aria-label="unrelated"\'', result)

    def test_missing_boolean_and_unquoted_accessibility_labels_are_repaired(self):
        for replacement in ("", "aria-label", "aria-label=old"):
            with self.subTest(replacement=replacement):
                html = CARD.replace('aria-label="5,0 von 5 Sternen"', replacement)
                result = core.render_html(html, self.snapshot(rating=4.7))
                self.assertEqual(CardContents(result).labels["score"], "4,7 von 5 Sternen")
        # A boolean attribute before another attribute must retain their separation.
        html = CARD.replace(
            'class="home-reviews__score" aria-label="5,0 von 5 Sternen"',
            'aria-label class="home-reviews__score"',
        )
        result = core.render_html(html, self.snapshot(rating=4.7))
        self.assertIn('aria-label="4,7 von 5 Sternen" class="home-reviews__score"', result)

    def test_real_minified_published_index(self):
        index_path = Path(__file__).resolve().parents[2] / "index.html"
        original = index_path.read_text(encoding="utf-8")
        start = original.index("<section class=home-reviews ")
        end = original.index("</section>", start) + len("</section>")
        new_record = self.snapshot(rating=4.8, reviewCount=72, checkedDate="2026-12-12")
        rendered = core.render_html(original, new_record)
        self.assertEqual(rendered[:start].encode(), original[:start].encode())
        self.assertTrue(rendered.encode().endswith(original[end:].encode()))
        self.assertIn("Bellissima", rendered)
        view = CardContents(rendered)
        self.assertEqual(view.values["score"], "4,8")
        self.assertEqual(view.labels["score"], "4,8 von 5 Sternen")
        self.assertEqual(view.values["count"], "72 Google-Bewertungen")
        self.assertEqual(view.values["date"], "Stand: 12.12.2026")
        self.assertEqual(core.render_html(rendered, new_record), rendered)
        self.assertEqual(rendered.count("application/ld+json"), original.count("application/ld+json"))


if __name__ == "__main__":
    unittest.main()
