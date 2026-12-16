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

# Two carefully bounded public page loads; none attempts to bypass access checks.
# Google Maps can show a search-only shell to anonymous CI browsers.
FETCH_TIMEOUT_SECONDS = 175
HEADER_TIMEOUT_SECONDS = 45
POLL_INTERVAL_SECONDS = 0.6
ALTERNATIVE_MAPS_URL = (
    'https://www.google.com/maps?q=place_id:' + PLACE_ID + '&hl=de'
)

_BERLIN = ZoneInfo("Europe/Berlin")
_REJECT_ALL = re.compile(r"^(?:Alle ablehnen|Reject all)$", re.IGNORECASE)
_STAR_LABEL = re.compile(r"^[1-5](?:[.,]\d)?\s+(?:Stern(?:e)?|stars?)$", re.IGNORECASE)
_COUNT_LABEL = re.compile(
    r"^[0-9][0-9.,\s]*\s+(?:Rezension(?:en)?|Bewertung(?:en)?|reviews?|ratings?)$",
    re.IGNORECASE,
)
# Google's public place header may expose only ONE role=img aria-label in
# headless Chrome. The other number can still be visually rendered as text.
# Parse only the exact, unique .F7nice summary's visible "5,0 (80)" shape.
_VISIBLE_SUMMARY = re.compile(
    r"(?P<rating>[1-5](?:[.,]\d)?)\s*\(\s*(?P<count>[0-9][0-9.,\s]*)\s*\)"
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
    search_terms = parse_qs(parts.query).get('q')
    if search_terms and any(term.startswith('place_id:') and term != 'place_id:' + PLACE_ID for term in search_terms):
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
    if not isinstance(labels, list) or len(labels) not in (1, 2):
        raise ScrapeError("Die zusammengefassten Bewertungszahlen fehlen oder sind mehrdeutig.")
    labels = [_text(label) for label in labels]
    star_labels = [label for label in labels if _STAR_LABEL.fullmatch(label)]
    count_labels = [label for label in labels if _COUNT_LABEL.fullmatch(label)]
    if len(star_labels) > 1 or len(count_labels) > 1:
        raise ScrapeError("Die Bewertungsübersicht enthält doppelte Werte.")
    if len(star_labels) + len(count_labels) != len(labels):
        raise ScrapeError("Die Bewertungsübersicht enthält unbekannte Zahlenlabels.")

    visible = snapshot.get("summaryVisibleText")
    visible_match = (
        _VISIBLE_SUMMARY.fullmatch(_text(visible)) if visible is not None else None
    )
    visible_rating = visible_count = None
    if visible_match:
        try:
            visible_rating = parse_rating(visible_match.group("rating"))
            visible_count = parse_count(visible_match.group("count"))
        except RatingDataError:
            raise ScrapeError("Die sichtbaren Bewertungszahlen sind ungültig.") from None

    try:
        if len(labels) == 1:
            # The second value must be available as the exactly scoped visible
            # aggregate, and the remaining ARIA label must corroborate it.
            if visible_match is None:
                raise ScrapeError("Die zweite Bewertungszahl ist nicht eindeutig sichtbar.")
            if star_labels and parse_rating(star_labels[0]) != visible_rating:
                raise ScrapeError("Sterne aus Text und Barrierefreiheitslabel widersprechen sich.")
            if count_labels and parse_count(count_labels[0]) != visible_count:
                raise ScrapeError("Bewertungszahlen aus Text und Label widersprechen sich.")
            rating_value, count_value = visible_rating, visible_count
        else:
            if len(star_labels) != 1 or len(count_labels) != 1:
                raise ScrapeError("Google liefert keine eindeutigen zusammengefassten Bewertungszahlen.")
            rating_value, count_value = parse_rating(star_labels[0]), parse_count(count_labels[0])
            # If the visible summary has the canonical rating/count shape, it may
            # not contradict either value. This also protects against stale DOM.
            if visible_match and (rating_value, count_value) != (visible_rating, visible_count):
                raise ScrapeError("Sichtbare Bewertungszahlen und Labels widersprechen sich.")

    except RatingDataError:
        raise ScrapeError("Google lieferte ungültige Bewertungszahlen.") from None

    observed_at = checked_at if checked_at is not None else datetime.now(timezone.utc)
    if not isinstance(observed_at, datetime) or observed_at.tzinfo is None:
        raise ScrapeError("Der Zeitpunkt des erfolgreichen Abrufs ist ungültig.")
    observed_at = observed_at.astimezone(timezone.utc).replace(microsecond=0)
    try:
        return validate_record(
            {
                "schemaVersion": 1,
                "placeId": PLACE_ID,
                "rating": rating_value,
                "reviewCount": count_value,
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


def _diagnostic(stage: str, counts: Mapping[str, int]) -> str:
    """Diagnostics contain only structural counts; no page text or visitor data."""
    keys = ('main', 'heading', 'summary', 'address', 'website', 'labels', 'reject')
    return stage + ' (' + ', '.join(f'{key}={counts.get(key, 0)}' for key in keys) + ')'


async def _wait_for_header(page: Any) -> dict[str, Any]:
    deadline = time.monotonic() + HEADER_TIMEOUT_SECONDS
    consent_clicked = False
    consent_clicked_at: float | None = None
    last_kind = 'loading'
    diagnostics: dict[str, int] = {}

    while time.monotonic() < deadline:
        kind = _page_kind(page.url)
        last_kind = kind
        await _assert_no_challenge(page)
        if kind == "consent":
            # The normal redirect may take a moment after the single click.
            if consent_clicked:
                if consent_clicked_at is not None and time.monotonic() - consent_clicked_at > 8:
                    raise ScrapeError("Google blieb auf der Einwilligungsseite; der Abruf wurde abgebrochen.")
            elif await _reject_consent(page, already_clicked=False):
                consent_clicked = True
                consent_clicked_at = time.monotonic()
            diagnostics = {"reject": await page.get_by_role('button', name=_REJECT_ALL).count()}
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
            continue

        main = page.get_by_role("main", name=BUSINESS_NAME, exact=True)
        main_count = await main.count()
        diagnostics = {'main': main_count}
        if main_count > 1:
            raise ScrapeError("Google Maps zeigt mehrere passende Unternehmensbereiche.")
        if main_count == 0:
            # Consent can be an overlay under the regular /maps URL, not a
            # redirect to consent.google.com. Only click its explicit 'Reject all'.
            reject = page.get_by_role('button', name=_REJECT_ALL)
            diagnostics['reject'] = await reject.count()
            if not consent_clicked and diagnostics['reject']:
                consent_clicked = await _reject_consent(page, already_clicked=False)
                consent_clicked_at = time.monotonic()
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
        diagnostics.update({
            'heading': counts['headingCount'],
            'summary': counts['summaryCount'],
            'address': counts['addressCount'],
            'website': counts['websiteCount'],
        })
        if any(count > 1 for count in counts.values()):
            raise ScrapeError("Der Google-Unternehmenskopf enthält mehrdeutige Angaben.")
        if any(count == 0 for count in counts.values()):
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
            continue

        labels = summary.locator('[role="img"][aria-label]')
        label_count = await labels.count()
        diagnostics['labels'] = label_count
        if label_count > 2:
            raise ScrapeError("Die Google-Bewertungsübersicht enthält mehrdeutige Zahlenlabels.")
        if label_count < 1:
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
            continue
        visible_text = await summary.inner_text()
        if label_count == 1 and not _VISIBLE_SUMMARY.fullmatch(_text(visible_text)):
            # The second value has not loaded, or the layout changed again.
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
            continue

        # Only the unique business summary and identity fields leave the browser.
        return {
            "pageUrl": page.url,
            "mainCount": main_count,
            "mainLabel": await main.get_attribute("aria-label"),
            "heading": await heading.inner_text(),
            "address": await address.get_attribute("aria-label"),
            "website": await website.get_attribute("href"),
            "summaryLabels": [await labels.nth(i).get_attribute("aria-label") for i in range(label_count)],
            "summaryVisibleText": visible_text,
            **counts,
        }

    raise ScrapeError(
        "Google Maps lieferte keine vollständige Unternehmensübersicht; Diagnose: "
        + _diagnostic(last_kind, diagnostics)
    )


async def _fetch_async() -> dict[str, Any]:
    # Import lazily so parsing, HTML updates and offline tests need no browser.
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        raise ScrapeError("Playwright ist für den öffentlichen Google-Abruf nicht installiert.") from None

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True, timeout=15_000)
        try:
            context = await browser.new_context(
                locale='de-DE', timezone_id='Europe/Berlin',
                viewport={'width': 1365, 'height': 850},
            )
            page = await context.new_page()
            page.set_default_timeout(5_000)
            failures: list[str] = []
            for i, url in enumerate((MAPS_URL, ALTERNATIVE_MAPS_URL), start=1):
                try:
                    response = await page.goto(url, wait_until='domcontentloaded', timeout=30_000)
                    if response is None:
                        raise ScrapeError('Google Maps lieferte keine bestätigte öffentliche Seite.')
                    if response.status == 429:
                        raise ScrapeError('Google begrenzt die Abrufe (HTTP 429); der bisherige Stand bleibt erhalten.')
                    if response.status in (401, 403):
                        raise ScrapeError(f'Google verweigert den öffentlichen Zugriff (HTTP {response.status}).')
                    if response.status >= 400:
                        raise ScrapeError(f'Die Google-Maps-Seite antwortet mit HTTP {response.status}.')
                    snapshot = await _wait_for_header(page)
                    return parse_header_snapshot(snapshot)
                except ScrapeError as exc:
                    # No retry on authentication, captcha, traffic throttling or block.
                    message = str(exc)
                    if any(term in message.lower() for term in (
                        'blockiert', 'anmeldung', 'captcha', 'http 429',
                        'verweigert', 'einwilligungsseite erneut',
                    )):
                        raise
                    failures.append(f'Weg {i}: {message}')
            raise ScrapeError(' | '.join(failures))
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
