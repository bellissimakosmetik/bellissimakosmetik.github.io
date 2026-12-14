"""Read Bellissima's two public aggregate rating values without an API key.

Only the business header is read. Review text, reviewer details, screenshots,
cookies and browser profiles are neither collected nor persisted. Google can
change or restrict this public page; an unavailable or ambiguous result is an
error, never a replacement value.
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timezone
from typing import Any, Mapping
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from core import RatingDataError, parse_count, parse_rating, validate_record


PLACE_ID = "ChIJQeaBoQXjlkcRJ_JtEpUITtI"
BUSINESS_NAME = "Bellissima Kosmetik & Head Spa"
WEBSITE_HOST = "bellissima-rastatt.de"
MAPS_URL = (
    "https://www.google.com/maps/search/?api=1"
    "&query=Bellissima+Kosmetik+%26+Head+Spa+Rastatt"
    f"&query_place_id={PLACE_ID}&hl=de"
)

FETCH_TIMEOUT_SECONDS = 80
HEADER_TIMEOUT_SECONDS = 30
POLL_INTERVAL_SECONDS = 0.4

_BERLIN = ZoneInfo("Europe/Berlin")
_REJECT_ALL = re.compile(r"^(?:Alle ablehnen|Reject all)$", re.IGNORECASE)
_STAR_LABEL = re.compile(r"^[1-5](?:[.,]\d)?\s+(?:Stern(?:e)?|stars?)$", re.IGNORECASE)
_COUNT_LABEL = re.compile(
    r"^[0-9][0-9.,\s]*\s+(?:Rezension(?:en)?|Bewertung(?:en)?|reviews?|ratings?)$",
    re.IGNORECASE,
)
_ADDRESS = re.compile(r"\b76437\s+Rastatt\b", re.IGNORECASE)
_CAPTCHA_SELECTOR = (
    '#captcha-form, form[action*="/sorry/"], input[name="captcha"], '
    'iframe[title*="recaptcha" i], iframe[title*="hcaptcha" i], '
    'iframe[src*="/recaptcha/api2/bframe"]'
)


class ScrapeError(RuntimeError):
    """The public page did not provide a safe, unambiguous aggregate result."""


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise ScrapeError("Die öffentliche Bewertungsübersicht ist unvollständig.")
    return " ".join(value.split())


def _page_kind(url: str) -> str:
    """Classify only known Google navigation destinations; never bypass gates."""
    try:
        parts = urlsplit(url)
        hostname = (parts.hostname or "").lower()
    except (TypeError, ValueError):
        raise ScrapeError("Google Maps lieferte eine ungültige Seitenadresse.") from None

    if parts.scheme != "https":
        raise ScrapeError("Die erwartete öffentliche Google-Maps-Seite wurde nicht geöffnet.")
    if hostname == "consent.google.com":
        return "consent"
    if hostname == "accounts.google.com":
        raise ScrapeError("Google verlangt eine Anmeldung; der Abruf wurde abgebrochen.")
    if hostname == "sorry.google.com" or parts.path.startswith("/sorry"):
        raise ScrapeError("Google blockiert den automatisierten Abruf; der bisherige Stand bleibt erhalten.")
    if hostname not in {"www.google.com", "maps.google.com"}:
        raise ScrapeError("Die erwartete öffentliche Google-Maps-Seite wurde nicht geöffnet.")
    if not (parts.path == "/maps" or parts.path.startswith("/maps/")):
        raise ScrapeError("Die erwartete öffentliche Google-Maps-Seite wurde nicht geöffnet.")

    # Google may replace the search URL with its canonical /maps/place/ URL.
    # If a place ID remains in the URL, it must still identify this business.
    place_ids = parse_qs(parts.query).get("query_place_id")
    if place_ids is not None and place_ids != [PLACE_ID]:
        raise ScrapeError("Google Maps zeigt nicht das festgelegte Unternehmensprofil.")
    return "maps"


def _verify_website(url: Any) -> None:
    try:
        parts = urlsplit(_text(url))
        hostname = (parts.hostname or "").lower()
        valid = parts.scheme in {"http", "https"} and hostname in {
            WEBSITE_HOST,
            "www." + WEBSITE_HOST,
        }
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise ScrapeError("Die Website im Google-Profil stimmt nicht mit Bellissima überein.")


def parse_header_snapshot(
    snapshot: Mapping[str, Any], *, checked_at: datetime | None = None
) -> dict[str, Any]:
    """Validate the small, explicitly scoped business-header DOM snapshot.

    The snapshot contains identity fields and the ARIA labels from the unique
    `.F7nice` summary, never labels gathered from the review list or whole page.
    This pure function also allows offline regression checks of real header data.
    """
    if not isinstance(snapshot, Mapping):
        raise ScrapeError("Die öffentliche Bewertungsübersicht ist unvollständig.")
    if _page_kind(_text(snapshot.get("pageUrl"))) != "maps":
        raise ScrapeError("Die Google-Einwilligungsseite enthält keine bestätigten Bewertungsdaten.")
    if snapshot.get("mainCount") != 1 or snapshot.get("summaryCount") != 1:
        raise ScrapeError("Der Unternehmensbereich oder seine Bewertungsübersicht ist nicht eindeutig.")
    if snapshot.get("headingCount") != 1:
        raise ScrapeError("Der Unternehmensname konnte nicht eindeutig geprüft werden.")
    if (
        _text(snapshot.get("mainLabel")) != BUSINESS_NAME
        or _text(snapshot.get("heading")) != BUSINESS_NAME
    ):
        raise ScrapeError("Der Unternehmensname im Google-Profil stimmt nicht mit Bellissima überein.")
    if snapshot.get("addressCount") != 1 or not _ADDRESS.search(_text(snapshot.get("address"))):
        raise ScrapeError("Die Adresse im Google-Profil konnte nicht als 76437 Rastatt bestätigt werden.")
    if snapshot.get("websiteCount") != 1:
        raise ScrapeError("Die Website im Google-Profil konnte nicht eindeutig geprüft werden.")
    _verify_website(snapshot.get("website"))

    labels = snapshot.get("summaryLabels")
    if not isinstance(labels, list) or len(labels) != 2:
        raise ScrapeError("Die beiden zusammengefassten Bewertungszahlen fehlen oder sind mehrdeutig.")
    labels = [_text(label) for label in labels]
    star_labels = [label for label in labels if _STAR_LABEL.fullmatch(label)]
    count_labels = [label for label in labels if _COUNT_LABEL.fullmatch(label)]
    if len(star_labels) != 1 or len(count_labels) != 1:
        raise ScrapeError("Google liefert keine eindeutig lesbaren zusammengefassten Bewertungszahlen.")

    observed_at = checked_at if checked_at is not None else datetime.now(timezone.utc)
    if not isinstance(observed_at, datetime) or observed_at.tzinfo is None:
        raise ScrapeError("Der Zeitpunkt des erfolgreichen Abrufs ist ungültig.")
    observed_at = observed_at.astimezone(timezone.utc).replace(microsecond=0)
    try:
        return validate_record(
            {
                "schemaVersion": 1,
                "placeId": PLACE_ID,
                "rating": parse_rating(star_labels[0]),
                "reviewCount": parse_count(count_labels[0]),
                "checkedAt": observed_at.isoformat().replace("+00:00", "Z"),
                "checkedDate": observed_at.astimezone(_BERLIN).date().isoformat(),
                "source": "google-maps-public",
            }
        )
    except RatingDataError:
        raise ScrapeError("Google lieferte ungültige Bewertungszahlen oder einen ungültigen Abrufzeitpunkt.") from None


async def _reject_consent(page: Any, *, already_clicked: bool) -> bool:
    """Reject optional consent once; never accept all or interact with sign-in."""
    if already_clicked:
        raise ScrapeError("Google zeigt die Einwilligungsseite erneut; der Abruf wurde abgebrochen.")
    buttons = page.get_by_role("button", name=_REJECT_ALL)
    count = await buttons.count()
    if count == 0:
        return False
    if count != 1:
        raise ScrapeError("Die Ablehnen-Schaltfläche auf Googles Einwilligungsseite ist nicht eindeutig.")
    await buttons.click(timeout=5_000)
    return True


async def _assert_no_challenge(page: Any) -> None:
    _page_kind(page.url)
    if await page.locator(_CAPTCHA_SELECTOR).count():
        raise ScrapeError("Google verlangt eine CAPTCHA-Prüfung; der automatisierte Abruf wurde abgebrochen.")


async def _wait_for_header(page: Any) -> dict[str, Any]:
    deadline = time.monotonic() + HEADER_TIMEOUT_SECONDS
    consent_clicked = False
    consent_clicked_at: float | None = None

    while time.monotonic() < deadline:
        kind = _page_kind(page.url)
        await _assert_no_challenge(page)
        if kind == "consent":
            # The normal redirect may take a moment after the single click.
            if consent_clicked:
                if consent_clicked_at is not None and time.monotonic() - consent_clicked_at > 8:
                    raise ScrapeError("Google blieb auf der Einwilligungsseite; der Abruf wurde abgebrochen.")
            elif await _reject_consent(page, already_clicked=False):
                consent_clicked = True
                consent_clicked_at = time.monotonic()
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
            continue

        main = page.get_by_role("main", name=BUSINESS_NAME, exact=True)
        main_count = await main.count()
        if main_count > 1:
            raise ScrapeError("Google Maps zeigt mehrere passende Unternehmensbereiche.")
        if main_count == 0:
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
            continue

        heading = main.locator("h1")
        summary = main.locator(".F7nice")
        address = main.locator('button[data-item-id="address"]')
        website = main.locator('a[data-item-id="authority"]')
        counts = {
            "headingCount": await heading.count(),
            "summaryCount": await summary.count(),
            "addressCount": await address.count(),
            "websiteCount": await website.count(),
        }
        if any(count > 1 for count in counts.values()):
            raise ScrapeError("Der Google-Unternehmenskopf enthält mehrdeutige Angaben.")
        if any(count == 0 for count in counts.values()):
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
            continue

        labels = summary.locator('[role="img"][aria-label]')
        label_count = await labels.count()
        if label_count > 2:
            raise ScrapeError("Die Google-Bewertungsübersicht enthält mehrdeutige Zahlenlabels.")
        if label_count < 2:
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
            continue

        # Only these two aggregate labels and identity fields leave the browser.
        return {
            "pageUrl": page.url,
            "mainCount": main_count,
            "mainLabel": await main.get_attribute("aria-label"),
            "heading": await heading.inner_text(),
            "address": await address.get_attribute("aria-label"),
            "website": await website.get_attribute("href"),
            "summaryLabels": [await labels.nth(i).get_attribute("aria-label") for i in range(2)],
            **counts,
        }

    raise ScrapeError("Die bestätigte Google-Bewertungsübersicht wurde innerhalb des Zeitlimits nicht geladen.")


async def _fetch_async() -> dict[str, Any]:
    # Import lazily so parsing, HTML updates and offline tests need no browser.
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        raise ScrapeError("Playwright ist für den öffentlichen Google-Abruf nicht installiert.") from None

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, timeout=15_000)
        try:
            context = await browser.new_context(locale="de-DE", timezone_id="Europe/Berlin")
            page = await context.new_page()
            page.set_default_timeout(5_000)
            response = await page.goto(MAPS_URL, wait_until="domcontentloaded", timeout=30_000)
            if response is None:
                raise ScrapeError("Google Maps lieferte keine bestätigte öffentliche Seite.")
            if response.status == 429:
                raise ScrapeError("Google begrenzt die Abrufe (HTTP 429); der bisherige Stand bleibt erhalten.")
            if response.status >= 400:
                raise ScrapeError("Google Maps ist derzeit nicht öffentlich abrufbar.")
            snapshot = await _wait_for_header(page)
            return parse_header_snapshot(snapshot)
        finally:
            await browser.close()


def fetch_rating() -> dict[str, Any]:
    """Return a validated observation; never write files or silently use a fallback."""
    try:
        return asyncio.run(asyncio.wait_for(_fetch_async(), timeout=FETCH_TIMEOUT_SECONDS))
    except ScrapeError:
        raise
    except TimeoutError:
        raise ScrapeError("Der öffentliche Google-Abruf hat das Zeitlimit überschritten.") from None
    except Exception:
        # Do not leak browser traces or page contents into Actions logs.
        raise ScrapeError("Der öffentliche Google-Abruf ist fehlgeschlagen; der bisherige Stand bleibt erhalten.") from None
