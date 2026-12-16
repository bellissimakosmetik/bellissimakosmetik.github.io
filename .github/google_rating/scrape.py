"""Read the public Bellissima Maps embed, without executing its JavaScript."""

from __future__ import annotations

from datetime import datetime, timezone
from html.parser import HTMLParser
from http.client import HTTPException, HTTPSConnection
import json
import re
import time

from core import BERLIN, PLACE_ID, RatingDataError, parse_count, parse_rating, validate_record


BUSINESS_NAME = "Bellissima Kosmetik & Head Spa"
WEBSITE_HOST = "bellissima-rastatt.de"
CID = "15154059232500642343"
# Canonical destination of /maps?cid=<CID>&output=embed&hl=en.
EMBED_PATH = f"/maps/embed?origin=mfe&pb=!1m3!3m2!1m1!4s{CID}!3m1!1sen!5m1!1sen"
MAX_BYTES = 256 * 1024
_INIT = re.compile(r"\binitEmbed\s*\(\s*")
_COUNT = re.compile(r"([1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+) reviews?")


class ScrapeError(RuntimeError):
    """No trustworthy pair of aggregate values was available."""


class _EmbedParser(HTMLParser):
    """Only decode the JSON argument of one inline initEmbed call."""

    def __init__(self):
        super().__init__()
        self.in_script = False
        self.payload = None

    def handle_starttag(self, tag, attrs):
        self.in_script = tag == "script" and "src" not in dict(attrs)

    def handle_endtag(self, tag):
        self.in_script = False

    def handle_data(self, data):
        if not self.in_script:
            return
        for match in _INIT.finditer(data):
            if self.payload is not None:
                raise ScrapeError("Google Maps lieferte mehrere Einbettungsdatensätze.")
            try:
                payload, end = json.JSONDecoder().raw_decode(data, match.end())
            except (ValueError, RecursionError):
                raise ScrapeError("Ungültige JSON-Daten in der Google-Maps-Einbettung.") from None
            if not isinstance(payload, list) or not data[end:].lstrip().startswith(");"):
                raise ScrapeError("Unerwartetes Format des initEmbed-Aufrufs.")
            self.payload = payload


def parse_embed(html: str, *, checked_at: datetime | None = None) -> dict:
    parser = _EmbedParser()
    parser.feed(html)
    parser.close()
    if parser.payload is None:
        raise ScrapeError("Die Google-Maps-Seite enthält keine eindeutige Einbettung.")

    # Confirmed on the Actions runner. Never search arbitrary nested arrays,
    # mix records, or substitute a stored count when the summary is incomplete.
    try:
        place = parser.payload[21][3]
        cid, name, address = place[0][3], place[1], place[2]
        domain, place_id = place[11][1], place[27]
        score, label = place[3], place[4]
    except (IndexError, TypeError, KeyError):
        raise ScrapeError("Unvollständiger Google-Maps-Profildatensatz in initEmbed[21][3].") from None
    if cid != CID or place_id != PLACE_ID:
        raise ScrapeError("CID oder Place-ID im Google-Profil stimmt nicht mit Bellissima überein.")
    if name != BUSINESS_NAME or domain not in (WEBSITE_HOST, "www." + WEBSITE_HOST):
        raise ScrapeError("Name oder Domain im Google-Profil stimmt nicht mit Bellissima überein.")
    # Google includes the country on some hosted runners, even with hl=en.
    towns = ("76437 Rastatt", "76437 Rastatt, Germany")
    if not isinstance(address, list) or not any(line in towns for line in address):
        raise ScrapeError("Die Google-Profiladresse konnte nicht als 76437 Rastatt bestätigt werden.")

    match = _COUNT.fullmatch(" ".join(label.split())) if isinstance(label, str) else None
    if not match or type(score) not in (int, float):
        raise ScrapeError("Sterne oder exakte Anzahl der Google-Bewertungen fehlen.")
    try:
        rating = parse_rating(score)
        count = parse_count(match.group(1))
    except RatingDataError:
        raise ScrapeError("Die Google-Bewertungszahlen sind ungültig.") from None
    if rating != round(rating, 1):
        raise ScrapeError("Google lieferte keine auf eine Nachkommastelle ausgewiesene Bewertung.")

    observed = checked_at if checked_at is not None else datetime.now(timezone.utc)
    if not isinstance(observed, datetime) or observed.tzinfo is None:
        raise ScrapeError("Der Abrufzeitpunkt benötigt eine Zeitzone.")
    observed = observed.astimezone(timezone.utc).replace(microsecond=0)
    return validate_record({
        "schemaVersion": 1,
        "placeId": place_id,
        "rating": rating,
        "reviewCount": count,
        "checkedAt": observed.isoformat().replace("+00:00", "Z"),
        "checkedDate": observed.astimezone(BERLIN).date().isoformat(),
        "source": "google-maps-public",
    })


def _read_embed() -> str:
    # HTTPSConnection follows no redirects. No cookies, API keys or GitHub headers.
    connection = HTTPSConnection("www.google.com", timeout=15)
    try:
        connection.request("GET", EMBED_PATH, headers={
            "User-Agent": "bellissima-google-rating-update",
            "Cache-Control": "no-cache",
        })
        response = connection.getresponse()
        if response.status in (502, 503, 504):
            raise OSError("Temporary upstream error")
        if response.status != 200:
            raise ScrapeError(f"Google Maps antwortete mit HTTP {response.status}.")
        if response.headers.get_content_type() != "text/html":
            raise ScrapeError("Unerwarteter Inhaltstyp von Google Maps.")
        raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ScrapeError("Die Google-Maps-Einbettung ist unerwartet groß.")
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ScrapeError("Ungültige Zeichenkodierung der Google-Maps-Einbettung.") from None
    finally:
        connection.close()


def fetch_rating() -> dict:
    """Retry a transient transport failure once. Never retry a block or bad data."""
    for attempt in range(2):
        try:
            html = _read_embed()
            break
        except (OSError, HTTPException):
            if attempt:
                raise ScrapeError("Google Maps war nach zwei Abrufversuchen nicht erreichbar.") from None
            time.sleep(3)
    return parse_embed(html)
