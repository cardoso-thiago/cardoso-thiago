#!/usr/bin/env python3
"""Update README.md with weekly top album covers and list from ListenBrainz."""

from __future__ import annotations

import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

USER = os.environ.get("LISTENBRAINZ_USER", "brownstein").strip()
ROWS = int(os.environ.get("LISTENBRAINZ_ROWS", "10"))
STATS_RANGE = os.environ.get("LISTENBRAINZ_RANGE", "week").strip()
README_PATH = Path(os.environ.get("README_PATH", "README.md"))

API_BASE = "https://api.listenbrainz.org/1"
USER_AGENT = "cardoso-thiago-readme/1.0 (https://github.com/cardoso-thiago/cardoso-thiago)"
LOGO_URL = (
    "https://raw.githubusercontent.com/metabrainz/listenbrainz-server/"
    "master/frontend/img/listenbrainz_logo_icon.svg"
)

COVERS_START = "<!--START_LISTENBRAINZ_COVERS-->"
COVERS_END = "<!--END_LISTENBRAINZ_COVERS-->"
ALBUMS_START = "<!--START_LISTENBRAINZ_ALBUMS-->"
ALBUMS_END = "<!--END_LISTENBRAINZ_ALBUMS-->"


def api_get(path: str, retries: int = 4) -> tuple[int, dict | None]:
    url = f"{API_BASE}{path}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    last_err: Exception | None = None

    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                status = resp.status
                raw = resp.read().decode("utf-8").strip()
                if status == 204 or not raw:
                    return status, None
                return status, json.loads(raw)
        except json.JSONDecodeError as exc:
            if attempt < retries - 1:
                wait = 2 * (attempt + 1)
                print(f"Non-JSON response on {path} (HTTP {status}): {raw[:120]!r}, retrying in {wait}s...", file=sys.stderr)
                time.sleep(wait)
                last_err = exc
                continue
            raise
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                wait = 2 * (attempt + 1)
                print(f"HTTP {exc.code} on {path}, retrying in {wait}s...", file=sys.stderr)
                time.sleep(wait)
                last_err = exc
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as exc:
            if attempt < retries - 1:
                wait = 2 * (attempt + 1)
                print(f"Network error on {path}: {exc}, retrying in {wait}s...", file=sys.stderr)
                time.sleep(wait)
                last_err = exc
                continue
            raise

    if last_err:
        raise last_err
    return 500, None


def fetch_weekly_stats() -> list[dict]:
    status, data = api_get(
        f"/stats/user/{urllib.parse.quote(USER)}/releases?range={urllib.parse.quote(STATS_RANGE)}&count={ROWS}"
    )
    if status != 200 or not data:
        return []

    releases = data.get("payload", {}).get("releases") or []
    albums: list[dict] = []
    for rel in releases:
        release_name = (rel.get("release_name") or "").strip()
        artist_name = (rel.get("artist_name") or "").strip()
        if not release_name or not artist_name:
            continue
        artist_mbids = rel.get("artist_mbids") or []
        albums.append(
            {
                "release_name": release_name,
                "artist_name": artist_name,
                "listen_count": int(rel.get("listen_count") or 0),
                "release_mbid": (rel.get("release_mbid") or "").strip(),
                "artist_mbid": (artist_mbids[0] if artist_mbids else "").strip(),
                "caa_release_mbid": (rel.get("caa_release_mbid") or "").strip(),
                "caa_id": int(rel.get("caa_id") or 0),
            }
        )
    return albums[:ROWS]


def aggregate_from_listens(listens: list[dict]) -> list[dict]:
    buckets: dict[tuple[str, str], dict] = {}
    for item in listens:
        meta = item.get("track_metadata") or {}
        artist = (meta.get("artist_name") or "").strip()
        release = (meta.get("release_name") or "").strip()
        if not artist or not release:
            continue

        key = (artist.casefold(), release.casefold())
        ts = int(item.get("listened_at") or 0)
        mapping = meta.get("mbid_mapping") or {}
        artist_mbids = mapping.get("artist_mbids") or []
        rel_mbid = (mapping.get("release_mbid") or "").strip()
        caa_rel = (mapping.get("caa_release_mbid") or "").strip()
        caa_id = int(mapping.get("caa_id") or 0)
        art_mbid = (artist_mbids[0] if artist_mbids else "").strip()

        entry = buckets.get(key)
        if entry is None:
            buckets[key] = {
                "release_name": release,
                "artist_name": artist,
                "listen_count": 1,
                "latest_ts": ts,
                "release_mbid": rel_mbid,
                "artist_mbid": art_mbid,
                "caa_release_mbid": caa_rel,
                "caa_id": caa_id,
            }
        else:
            entry["listen_count"] += 1
            if ts > entry["latest_ts"]:
                entry["latest_ts"] = ts
            if not entry["release_mbid"] and rel_mbid:
                entry["release_mbid"] = rel_mbid
            if not entry["artist_mbid"] and art_mbid:
                entry["artist_mbid"] = art_mbid
            if (not entry["caa_release_mbid"] or not entry["caa_id"]) and caa_rel and caa_id:
                entry["caa_release_mbid"] = caa_rel
                entry["caa_id"] = caa_id

    ranked = sorted(
        buckets.values(),
        key=lambda x: (-x["listen_count"], -x["latest_ts"], x["artist_name"].casefold()),
    )
    return ranked[:ROWS]


def fetch_albums_with_fallback() -> tuple[list[dict], str]:
    albums = fetch_weekly_stats()
    if albums:
        return albums, "Top Albums - Past Week"

    # Fallback when weekly stats haven't been computed yet (HTTP 204):
    # First try listens from the past 7 days, then fall back to latest 100 listens.
    now = int(time.time())
    week_ago = now - 7 * 86400
    status, data = api_get(
        f"/user/{urllib.parse.quote(USER)}/listens?min_ts={week_ago}&count=100"
    )
    if status == 200 and data:
        week_albums = aggregate_from_listens(data.get("payload", {}).get("listens") or [])
        if len(week_albums) >= 5:
            return week_albums, "Top Albums - Past Week"

    status, data = api_get(f"/user/{urllib.parse.quote(USER)}/listens?count=100")
    if status == 200 and data:
        recent_albums = aggregate_from_listens(data.get("payload", {}).get("listens") or [])
        if recent_albums:
            return recent_albums, "Top Albums - Recent"

    return [], "Top Albums - Past Week"


def release_url(album: dict) -> str:
    if album["release_mbid"]:
        return f"https://musicbrainz.org/release/{album['release_mbid']}"
    q = urllib.parse.quote_plus(f"{album['artist_name']} {album['release_name']}")
    return f"https://musicbrainz.org/search?query={q}&type=release"


def artist_url(album: dict) -> str:
    if album["artist_mbid"]:
        return f"https://musicbrainz.org/artist/{album['artist_mbid']}"
    q = urllib.parse.quote_plus(album["artist_name"])
    return f"https://musicbrainz.org/search?query={q}&type=artist"


def cover_url(album: dict) -> str | None:
    if album["caa_release_mbid"] and album["caa_id"] > 0:
        return (
            f"https://coverartarchive.org/release/"
            f"{album['caa_release_mbid']}/{album['caa_id']}-250.jpg"
        )
    return None


def escape_md(text: str) -> str:
    return text.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def render_covers(albums: list[dict]) -> str:
    tags: list[str] = []
    for album in albums:
        img = cover_url(album)
        if not img:
            continue
        href = html.escape(release_url(album), quote=True)
        title = html.escape(f"{album['artist_name']} - {album['release_name']}", quote=True)
        tags.append(
            f'<a href="{href}"><img src="{img}" width="64" height="64" alt="{title}" title="{title}"></a>'
        )
    if not tags:
        return ""
    return f'<p align="center">{" ".join(tags)}</p>'


def render_albums_list(albums: list[dict], heading: str) -> str:
    profile_url = f"https://listenbrainz.org/user/{urllib.parse.quote(USER)}/"
    lines = [
        f'<a href="{profile_url}" target="_blank">'
        f'<img src="{LOGO_URL}" alt="ListenBrainz Logo" width="16" height="16"/>'
        f"</a> **{heading}**",
        "",
    ]
    for album in albums:
        plays = album["listen_count"]
        rel = escape_md(album["release_name"])
        art = escape_md(album["artist_name"])
        lines.append(
            f"> `{plays} ▶️` ∙ **[{rel}]({release_url(album)})** - [{art}]({artist_url(album)})<br/>"
        )
    return "\n".join(lines)


def replace_section(content: str, start: str, end: str, body: str) -> str:
    pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.DOTALL)
    replacement = f"{start}\n{body}\n{end}" if body else f"{start}\n{end}"
    if not pattern.search(content):
        raise ValueError(f"Markers {start} / {end} not found in {README_PATH}")
    return pattern.sub(lambda _: replacement, content, count=1)


def main() -> int:
    albums, heading = fetch_albums_with_fallback()
    if not albums:
        print("No ListenBrainz album data available; leaving README.md unchanged.")
        return 0

    original = README_PATH.read_text(encoding="utf-8")
    updated = replace_section(original, COVERS_START, COVERS_END, render_covers(albums))
    updated = replace_section(
        updated, ALBUMS_START, ALBUMS_END, render_albums_list(albums, heading)
    )

    if updated != original:
        README_PATH.write_text(updated, encoding="utf-8")
        print(f"Updated {README_PATH} with {len(albums)} albums ({heading}).")
    else:
        print(f"{README_PATH} is already up to date.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
