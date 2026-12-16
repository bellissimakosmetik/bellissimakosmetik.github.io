#!/usr/bin/env python3
"""Check or publish Bellissima's two aggregate Google rating values.

No website visitor runs this code. Publishing changes index.html and last-good.json
in one Git commit, based on the latest main revision, without force-pushing.
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from core import render_html, validate_record


REPOSITORY = "bellissimakosmetik/bellissimakosmetik.github.io"
BRANCH = "main"
DATA_PATH = ".github/google_rating/last-good.json"
SITE_URL = "https://bellissima-rastatt.de/"


class PublishError(RuntimeError):
    pass


class ApiError(PublishError):
    def __init__(self, status: int, method: str, path: str):
        self.status = status
        super().__init__(f"GitHub API: HTTP {status} for {method} {path}")


def record_time(record: dict) -> datetime:
    if record["checkedAt"]:
        return datetime.fromisoformat(record["checkedAt"].replace("Z", "+00:00"))
    return datetime.fromisoformat(record["checkedDate"] + "T00:00:00").replace(tzinfo=ZoneInfo("Europe/Berlin"))


def choose_record(cached: dict, observed: dict | None) -> dict:
    """Never roll back a newer observation during a concurrent Hugo deploy."""
    cached = validate_record(cached)
    if observed is None:
        return cached
    observed = validate_record(observed)
    if record_time(observed) < record_time(cached):
        return cached
    # One successful unchanged observation per Berlin date is enough to persist.
    fields = ("rating", "reviewCount", "checkedDate", "source")
    if all(cached[key] == observed[key] for key in fields):
        return cached
    return observed


def prepare_update(html: str, cached_json: str, observed: dict | None) -> tuple[dict, str, str]:
    """Validate everything before any mutation, including the target HTML."""
    selected = choose_record(json.loads(cached_json), observed)
    rendered = render_html(html, selected)
    serialized = json.dumps(selected, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    return selected, rendered, serialized


class GitHub:
    def __init__(self, token: str):
        if not token:
            raise PublishError("GITHUB_TOKEN is required for publishing.")
        self.token = token

    def request(self, method: str, path: str, payload: dict | None = None):
        # Never pass this authorization header to the public site or a Google URL.
        url = f"https://api.github.com/repos/{REPOSITORY}/{path}"
        data = None if payload is None else json.dumps(payload, allow_nan=False).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-03-10",
            "User-Agent": "bellissima-google-rating-update",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = Request(url, data=data, headers=headers, method=method)
        try:
            with urlopen(request, timeout=30) as response:
                raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise PublishError("Unexpectedly large GitHub API response.")
                return json.loads(raw) if raw else None
        except HTTPError as exc:
            # Do not log response bodies or credentials.
            raise ApiError(exc.code, method, path) from None

    def file(self, path: str, revision: str) -> str:
        result = self.request("GET", f"contents/{path}?ref={revision}")
        if result.get("encoding") != "base64":
            raise PublishError(f"Unsupported content encoding for {path}.")
        encoded = "".join(result["content"].split())
        return base64.b64decode(encoded, validate=True).decode("utf-8")


def commit_update(api: GitHub, observed: dict | None) -> tuple[str, dict, bool]:
    for attempt in range(3):
        head = api.request("GET", f"git/ref/heads/{BRANCH}")["object"]["sha"]
        commit = api.request("GET", f"git/commits/{head}")
        html = api.file("index.html", head)
        cached_json = api.file(DATA_PATH, head)
        record, rendered, serialized = prepare_update(html, cached_json, observed)
        changes = []
        for path, before, after in (
            ("index.html", html, rendered),
            (DATA_PATH, cached_json, serialized),
        ):
            if before != after:
                changes.append({"path": path, "mode": "100644", "type": "blob", "content": after})
        if not changes:
            return head, record, False
        tree = api.request("POST", "git/trees", {"base_tree": commit["tree"]["sha"], "tree": changes})
        created = api.request("POST", "git/commits", {
            "message": f"Update Google rating summary ({record['checkedDate']})",
            "tree": tree["sha"],
            "parents": [head],
            "author": {
                "name": "github-actions[bot]",
                "email": "41898282+github-actions[bot]@users.noreply.github.com",
            },
        })
        try:
            api.request("PATCH", f"git/refs/heads/{BRANCH}", {"sha": created["sha"], "force": False})
            return created["sha"], record, True
        except ApiError as exc:
            if exc.status not in (409, 422) or attempt == 2:
                raise
            # Re-read both files from the new HEAD and patch them again. Do not
            # replay old index.html over a concurrent source-repository deploy.
            print("Main changed during publishing; applying the rating to its newest revision.")
    raise PublishError("Could not publish after three concurrent-update attempts.")


def read_live_html(revision: str) -> str:
    request = Request(
        SITE_URL + "?rating_check=" + revision,
        headers={"User-Agent": "bellissima-google-rating-check", "Cache-Control": "no-cache"},
    )
    with urlopen(request, timeout=20) as response:
        raw = response.read(2_000_001)
        if len(raw) > 2_000_000:
            raise PublishError("Unexpectedly large homepage response.")
        return raw.decode("utf-8")


def ensure_pages_build(api: GitHub, revision: str) -> None:
    # A ref update can already have started Pages. Allow time for it to appear
    # before requesting a build, since competing builds can cancel one another.
    for attempt in range(2):
        if attempt:
            time.sleep(8)
        build = api.request("GET", "pages/builds/latest")
        if build.get("commit") == revision:
            if build.get("status") in ("queued", "building", "built"):
                print(f"Using existing Pages build for {revision[:12]}.")
                return
            break
    api.request("POST", "pages/builds")


def deploy_and_verify(api: GitHub, revision: str, record: dict, *, deadline_seconds: int = 360) -> dict:
    ensure_pages_build(api, revision)
    deadline = time.monotonic() + deadline_seconds
    verified_builds: set[str] = {revision}
    repairs = 0
    while time.monotonic() < deadline:
        build = api.request("GET", "pages/builds/latest")
        built_sha = build.get("commit", "")
        if build.get("status") == "errored" and built_sha == revision:
            raise PublishError("GitHub Pages reported a failed build; the valid data remains in Git.")
        if build.get("status") == "built" and built_sha:
            if built_sha not in verified_builds:
                comparison = api.request("GET", f"compare/{revision}...{built_sha}")
                if comparison.get("status") in ("ahead", "identical"):
                    verified_builds.add(built_sha)
            if built_sha in verified_builds:
                try:
                    live_html = read_live_html(built_sha)
                    if render_html(live_html, record) == live_html:
                        print(f"Pages build {built_sha[:12]} and the public rating card are verified.")
                        return record
                    if built_sha != revision and repairs < 2:
                        # A source PAT deploy may have landed after our commit.
                        # Repair it here rather than blocking its queued restore
                        # job behind our shared concurrency lock for six minutes.
                        new_revision, new_record, changed = commit_update(api, None)
                        if new_revision != revision or new_record != record:
                            revision, record = new_revision, new_record
                            verified_builds = {revision}
                        if changed:
                            repairs += 1
                            ensure_pages_build(api, revision)
                            print("Restored saved rating after a concurrent Hugo deploy; verifying its new build.")
                except (URLError, TimeoutError, ValueError):
                    # The CDN can lag behind a completed build for a short time.
                    pass
        time.sleep(10)
    raise PublishError("The public rating card was not verified before timeout.")


def summary(record: dict, message: str) -> None:
    text = (
        f"{message}\n\n"
        f"Google: **{record['rating']:.1f} / 5**, **{record['reviewCount']} Bewertungen**.\n\n"
        f"Erfolgreich geprüft am **{record['checkedDate']}** (Europe/Berlin).\n"
    )
    print(text)
    output = os.environ.get("GITHUB_STEP_SUMMARY")
    if output:
        with open(output, "a", encoding="utf-8") as file:
            file.write(text + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    check = subcommands.add_parser("check", help="Validate locally without changing any file or repository")
    check.add_argument("--live", action="store_true", help="Read the public Google summary once")
    check.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    publish = subcommands.add_parser("publish", help="Update main and request/verify its Pages build")
    publish.add_argument("--mode", choices=("refresh", "restore"), required=True)
    args = parser.parse_args(argv)
    try:
        observed = None
        refresh = (args.command == "check" and args.live) or (args.command == "publish" and args.mode == "refresh")
        if refresh:
            from scrape import fetch_rating
            # Fetch and validate before any GitHub mutation. Failures leave both
            # previous numbers and the displayed observation date unchanged.
            observed = validate_record(fetch_rating())
            print(
                f"Google Maps initEmbed, Profil bestätigt um {observed['checkedAt']}: "
                f"{observed['rating']:.1f} / 5, {observed['reviewCount']} Bewertungen."
            )
        if args.command == "check":
            record, _, _ = prepare_update(
                (args.root / "index.html").read_text(encoding="utf-8"),
                (args.root / DATA_PATH).read_text(encoding="utf-8"),
                observed,
            )
            summary(record, "Dry run passed. No files or website were changed.")
            return 0
        if os.environ.get("GITHUB_REPOSITORY") != REPOSITORY or os.environ.get("GITHUB_REF") != f"refs/heads/{BRANCH}":
            raise PublishError("Publishing is restricted to this repository's main branch in GitHub Actions.")
        api = GitHub(os.environ.get("GITHUB_TOKEN", ""))
        pages = api.request("GET", "pages")
        if pages.get("source") != {"branch": BRANCH, "path": "/"}:
            raise PublishError("Pages no longer uses main/root; update the deployment integration first.")
        revision, record, changed = commit_update(api, observed)
        print("Committed aggregate rating update." if changed else "The aggregate rating is already current.")
        record = deploy_and_verify(api, revision, record)
        summary(record, "Google-Bewertung veröffentlicht und auf der Website geprüft.")
        return 0
    except Exception as exc:
        # No downloaded HTML, individual reviews, access tokens, or traceback in logs.
        print(f"::error::{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
