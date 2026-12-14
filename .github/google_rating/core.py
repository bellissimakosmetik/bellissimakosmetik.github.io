"""Validate one Bellissima rating snapshot and patch only its existing HTML card.

The HTML is never serialized again. HTMLParser identifies exact source ranges;
small replacements preserve everything outside the selected card byte for byte.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from html import escape
from html.parser import HTMLParser
import math
import re
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo


PLACE_ID = "ChIJQeaBoQXjlkcRJ_JtEpUITtI"
EXPECTED_PLACE_ID = PLACE_ID
SCHEMA_VERSION = 1
BERLIN = ZoneInfo("Europe/Berlin")
_FIELDS = frozenset(
    ("schemaVersion", "placeId", "rating", "reviewCount",
     "checkedDate", "checkedAt", "source")
)
_SOURCES = frozenset(("published-baseline", "google-maps-public"))
_RATING_TEXT = re.compile(
    r"(?:Rated\s+)?(?P<value>[0-9](?:[.,][0-9])?)"
    r"(?:\s+(?:(?:von|out\s+of)\s+5"
    r"(?:\s+(?:Stern(?:e|en)?|stars?))?"
    r"|Stern(?:e|en)?|stars?))?",
    re.IGNORECASE,
)
_COUNT_SUFFIX = re.compile(
    r"\s+(?:Google[- ]?)?(?:Bewertung(?:en)?|Rezension(?:en)?|reviews?|ratings?)$",
    re.IGNORECASE,
)
_GROUPED_COUNT = re.compile(
    r"[1-9][0-9]{0,2}(?P<separator>[., ])[0-9]{3}"
    r"(?:(?P=separator)[0-9]{3})*"
)
_UTC_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|\+00:00)"
)
_VOID_TAGS = frozenset(
    ("area", "base", "br", "col", "embed", "hr", "img",
     "input", "link", "meta", "param", "source", "track", "wbr")
)


class RatingDataError(ValueError):
    """A snapshot or a scraped number is missing, ambiguous, or invalid."""


class HtmlPatchError(ValueError):
    """The expected unique, correctly linked rating card cannot be patched."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_rating(value: str | int | float) -> float:
    """Parse a displayed average, including Google's German/English star labels."""
    if isinstance(value, bool):
        raise RatingDataError("A boolean is not a star rating.")
    if isinstance(value, str):
        match = _RATING_TEXT.fullmatch(value.strip())
        if match is None:
            raise RatingDataError("The star rating is not an unambiguous displayed number.")
        number = float(match.group("value").replace(",", "."))
    elif type(value) in (int, float):
        try:
            number = float(value)
        except OverflowError as exc:
            raise RatingDataError("The star rating is outside the supported range.") from exc
    else:
        raise RatingDataError("The star rating must be text or a number.")
    if not math.isfinite(number) or not 1 <= number <= 5:
        raise RatingDataError("The star rating must be finite and between 1 and 5.")
    return number


def parse_count(value: str | int) -> int:
    """Parse an exact count; accept full thousands groups, never abbreviations."""
    if type(value) is int:
        number = value
    elif isinstance(value, str):
        text = value.strip().translate({0x00A0: " ", 0x202F: " ", 0x2009: " "})
        text = _COUNT_SUFFIX.sub("", text).strip()
        if text.startswith("(") and text.endswith(")"):
            text = _COUNT_SUFFIX.sub("", text[1:-1].strip()).strip()
        if re.fullmatch(r"[0-9]+", text):
            digits = text
        elif _GROUPED_COUNT.fullmatch(text):
            digits = re.sub(r"[., ]", "", text)
        else:
            raise RatingDataError("The review count is not an exact, unambiguous integer.")
        try:
            number = int(digits)
        except ValueError as exc:
            raise RatingDataError("The review count is invalid.") from exc
    else:
        raise RatingDataError("The review count must be text or an integer.")
    if number < 1:
        raise RatingDataError("The review count must be at least one.")
    return number


def validate_record(record: dict) -> dict:
    """Return a validated copy of the exact snapshot schema, without comparing counts.

    Review deletions and lower average ratings are legitimate updates. Only a
    published baseline may lack an acquisition timestamp.
    """
    if not isinstance(record, dict) or set(record) != _FIELDS:
        raise RatingDataError("The snapshot must contain exactly the version 1 fields.")
    if type(record["schemaVersion"]) is not int or record["schemaVersion"] != SCHEMA_VERSION:
        raise RatingDataError("Unsupported snapshot schema version.")
    if record["placeId"] != PLACE_ID:
        raise RatingDataError("The snapshot belongs to a different Google place.")
    if type(record["rating"]) not in (int, float):
        raise RatingDataError("The snapshot rating must be a JSON number.")
    rating = parse_rating(record["rating"])
    if type(record["reviewCount"]) is not int:
        raise RatingDataError("The snapshot reviewCount must be a JSON integer.")
    count = parse_count(record["reviewCount"])
    source = record["source"]
    if not isinstance(source, str) or source not in _SOURCES:
        raise RatingDataError("Unsupported snapshot source.")

    checked_date_text = record["checkedDate"]
    if not isinstance(checked_date_text, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}", checked_date_text
    ):
        raise RatingDataError("checkedDate must be an ISO calendar date.")
    try:
        checked_date = date.fromisoformat(checked_date_text)
    except ValueError as exc:
        raise RatingDataError("checkedDate is not a valid calendar date.") from exc
    now = _utc_now()
    if checked_date > now.astimezone(BERLIN).date():
        raise RatingDataError("checkedDate cannot be in the future.")

    checked_at_text = record["checkedAt"]
    normalized_at = None
    if checked_at_text is None:
        if source != "published-baseline":
            raise RatingDataError("A Google Maps acquisition must have checkedAt.")
    else:
        if not isinstance(checked_at_text, str) or not _UTC_TIMESTAMP.fullmatch(checked_at_text):
            raise RatingDataError("checkedAt must be an ISO timestamp with an explicit UTC zone.")
        try:
            checked_at = datetime.fromisoformat(checked_at_text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise RatingDataError("checkedAt is not a valid UTC timestamp.") from exc
        if checked_at.utcoffset() != timedelta(0) or checked_at > now:
            raise RatingDataError("checkedAt must be in UTC and cannot be in the future.")
        if checked_at.astimezone(BERLIN).date() != checked_date:
            raise RatingDataError("checkedDate must match checkedAt in Europe/Berlin.")
        normalized_at = checked_at.isoformat().replace("+00:00", "Z")

    return {
        "schemaVersion": SCHEMA_VERSION,
        "placeId": PLACE_ID,
        "rating": rating,
        "reviewCount": count,
        "checkedDate": checked_date.isoformat(),
        "checkedAt": normalized_at,
        "source": source,
    }


@dataclass
class _Element:
    tag: str
    attrs: list[tuple[str, str | None]]
    classes: frozenset[str]
    duplicate_class: bool
    start: int
    open_end: int
    raw_start: str
    parent: _Element | None
    close_start: int | None = None
    end: int | None = None
    explicit_close: bool = False

    def attribute(self, name: str) -> str | None:
        values = [value for key, value in self.attrs if key == name]
        if len(values) > 1:
            raise HtmlPatchError(f"Duplicate {name} attributes in the rating card.")
        return values[0] if values else None


class _CardParser(HTMLParser):
    def __init__(self, source: str):
        super().__init__(convert_charrefs=False)
        self.source = source
        self.line_starts = [0] + [match.end() for match in re.finditer("\n", source)]
        self.elements: list[_Element] = []
        self.stack: list[_Element] = []
        self.errors: list[str] = []

    def _offset(self) -> int:
        line, column = self.getpos()
        return self.line_starts[line - 1] + column

    @staticmethod
    def within_card(element: _Element | None) -> bool:
        while element is not None:
            if "home-reviews" in element.classes:
                return True
            element = element.parent
        return False

    def _start(self, tag: str, attrs: list, self_closing: bool) -> None:
        raw = self.get_starttag_text()
        class_values = [value or "" for name, value in attrs if name == "class"]
        start = self._offset()
        node = _Element(
            tag, attrs, frozenset(" ".join(class_values).split()),
            len(class_values) > 1, start, start + len(raw), raw,
            self.stack[-1] if self.stack else None,
        )
        self.elements.append(node)
        if self_closing or tag in _VOID_TAGS:
            node.close_start = node.open_end
            node.end = node.open_end
        else:
            self.stack.append(node)

    def handle_starttag(self, tag: str, attrs: list) -> None:
        self._start(tag, attrs, False)

    def handle_startendtag(self, tag: str, attrs: list) -> None:
        self._start(tag, attrs, True)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index].tag != tag:
                continue
            for orphan in self.stack[index + 1:]:
                if self.within_card(orphan):
                    self.errors.append("Unclosed nested element in the rating card.")
            node = self.stack[index]
            node.close_start = self._offset()
            closing_end = self.source.find(">", node.close_start)
            node.end = closing_end + 1 if closing_end >= 0 else None
            node.explicit_close = closing_end >= 0
            del self.stack[index:]
            return
        if self.stack and self.within_card(self.stack[-1]):
            self.errors.append("Unexpected closing tag in the rating card.")


def _attribute_spans(raw: str) -> list[tuple[str, int, int, int | None, int | None, str | None]]:
    """Locate attributes lexically without matching attribute-like text in values."""
    opening = re.match(r"<[^\s/>]+", raw)
    if opening is None:
        raise HtmlPatchError("Invalid opening tag in the rating card.")
    index = opening.end()
    spans = []
    while index < len(raw):
        while index < len(raw) and raw[index].isspace():
            index += 1
        if index >= len(raw) or raw[index] == ">" or raw.startswith("/>", index):
            break
        name_match = re.match(r"[^\s=/>]+", raw[index:])
        if name_match is None:
            raise HtmlPatchError("Invalid attribute in the rating card.")
        start = index
        name = name_match.group()
        index += len(name)
        name_end = index
        while index < len(raw) and raw[index].isspace():
            index += 1
        value_start = value_end = quote = None
        if index < len(raw) and raw[index] == "=":
            index += 1
            while index < len(raw) and raw[index].isspace():
                index += 1
            if index >= len(raw):
                raise HtmlPatchError("Missing attribute value in the rating card.")
            if raw[index] in ("'", '"'):
                quote = raw[index]
                value_start = index + 1
                value_end = raw.find(quote, value_start)
                if value_end < 0:
                    raise HtmlPatchError("Unclosed attribute in the rating card.")
                index = value_end + 1
            else:
                value_start = index
                while index < len(raw) and not raw[index].isspace() and raw[index] != ">":
                    index += 1
                value_end = index
        attribute_end = index if value_start is not None else name_end
        spans.append((name.lower(), start, attribute_end, value_start, value_end, quote))
    return spans


def _set_attribute(node: _Element, name: str, value: str) -> tuple[int, int, str]:
    matches = [span for span in _attribute_spans(node.raw_start) if span[0] == name]
    if len(matches) > 1:
        raise HtmlPatchError(f"Duplicate {name} attributes in the rating card.")
    encoded = escape(value, quote=True)
    if not matches:
        offset = len(node.raw_start) - 1
        return (node.start + offset, node.start + offset, f' {name}="{encoded}"')
    _, start, end, value_start, value_end, quote = matches[0]
    if quote is not None:
        return (node.start + value_start, node.start + value_end, encoded)
    return (node.start + start, node.start + end, f'{name}="{encoded}"')


def _star_markup(rating: float) -> str:
    if rating == 5:
        return "★★★★★"
    percentage = format(rating * 20, ".4f").rstrip("0").rstrip(".")
    return (
        '<span style="position:relative;display:inline-block">'
        '<span style="opacity:.25">★★★★★</span>'
        '<span style="position:absolute;top:0;left:0;'
        f'width:{percentage}%;overflow:hidden;white-space:nowrap">'
        "★★★★★</span></span>"
    )


def render_html(html: str, record: dict) -> str:
    """Return the original HTML with only one correctly identified card updated."""
    snapshot = validate_record(record)
    if not isinstance(html, str) or not html:
        raise HtmlPatchError("The input HTML must be nonempty text.")
    parser = _CardParser(html)
    parser.feed(html)
    parser.close()
    cards = [node for node in parser.elements if "home-reviews" in node.classes]
    if len(cards) != 1:
        raise HtmlPatchError("Expected exactly one .home-reviews card.")
    card = cards[0]
    if parser.errors or card.duplicate_class or not card.explicit_close:
        raise HtmlPatchError("The rating card has malformed or ambiguous HTML.")
    descendants = [
        node for node in parser.elements
        if card.open_end <= node.start < card.close_start
    ]

    def unique(class_name: str) -> _Element:
        matches = [node for node in descendants if class_name in node.classes]
        if len(matches) != 1:
            raise HtmlPatchError(f"Expected exactly one .{class_name} inside .home-reviews.")
        node = matches[0]
        if node.duplicate_class or not node.explicit_close or node.end > card.close_start:
            raise HtmlPatchError(f"Malformed .{class_name} element.")
        return node

    score = unique("home-reviews__score")
    count = unique("home-reviews__count")
    checked = unique("home-reviews__date")
    stars = unique("home-reviews__stars")
    link = unique("home-reviews__link")
    if len({node.start for node in (score, count, checked, stars, link)}) != 5:
        raise HtmlPatchError("Rating card fields must be distinct elements.")
    try:
        url = urlsplit(link.attribute("href") or "")
        place_ids = parse_qs(url.query, keep_blank_values=True).get("query_place_id", [])
        valid_link = (
            link.tag == "a"
            and url.scheme == "https"
            and url.hostname in ("google.com", "www.google.com", "maps.google.com")
            and url.username is None and url.password is None
            and url.port in (None, 443)
            and (url.path == "/maps" or url.path.startswith("/maps/"))
            and place_ids == [PLACE_ID]
        )
    except ValueError as exc:
        raise HtmlPatchError("The Google Maps profile link is invalid.") from exc
    if not valid_link:
        raise HtmlPatchError("The rating card must link to the expected Bellissima place.")

    rating_text = f'{snapshot["rating"]:.1f}'.replace(".", ",")
    date_text = date.fromisoformat(snapshot["checkedDate"]).strftime("%d.%m.%Y")
    patches = [
        (score.open_end, score.close_start, rating_text),
        _set_attribute(score, "aria-label", f"{rating_text} von 5 Sternen"),
        (count.open_end, count.close_start, f'{snapshot["reviewCount"]} Google-Bewertungen'),
        (checked.open_end, checked.close_start, f"Stand: {date_text}"),
        (stars.open_end, stars.close_start, _star_markup(snapshot["rating"])),
    ]
    patches.sort(key=lambda patch: (patch[0], patch[1]))
    previous_end = card.open_end
    for start, end, _ in patches:
        if start < previous_end or end < start or end > card.close_start:
            raise HtmlPatchError("Rating card update ranges overlap or escape the card.")
        previous_end = end
    result = html
    for start, end, replacement in reversed(patches):
        result = result[:start] + replacement + result[end:]
    return result
