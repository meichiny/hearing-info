#!/usr/bin/env python3
"""RSS-only ingest for the hearing industry digest.

Standard library only (Python 3.9+). Reads sources.json, performs conditional GET
(ETag / Last-Modified), parses RSS 2.0 and Atom, de-duplicates by guid or
normalized URL, appends new entries to data/items.json, writes data/pending.json
for the translation/comment step, and regenerates data/items.js for the static page.

Usage:
    python3 scripts/fetch_feeds.py                 # live fetch
    python3 scripts/fetch_feeds.py --dry-run       # report only, no writes
    python3 scripts/fetch_feeds.py --only hearingtracker --fixture tests/fixture_feed.xml
"""

from __future__ import annotations

import argparse
import email.utils
import hashlib
import html
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

USER_AGENT = "Mozilla/5.0 (compatible; HearingDigest/1.0; RSS reader)"
TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "mc_cid", "mc_eid", "ref", "ref_src", "spm",
}
ATOM_NS = "{http://www.w3.org/2005/Atom}"
DC_NS = "{http://purl.org/dc/elements/1.1/}"
CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}"


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self.skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self.skip:
            self.skip -= 1

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.parts.append(data)


def html_to_text(raw: str, limit: int = 600) -> str:
    parser = _TextExtractor()
    parser.feed(html.unescape(raw or ""))
    text = re.sub(r"\s+", " ", " ".join(parser.parts)).strip()
    text = re.sub(r"\s*(Read more|Continue reading|Learn more)\s*\.?\s*$", "", text, flags=re.I)
    return text[:limit].rstrip()


def normalize_url(url: str) -> str:
    if not url:
        return ""
    parsed = urllib.parse.urlsplit(url.strip())
    query = [
        (k, v) for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in TRACKING_PARAMS
    ]
    path = parsed.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit((
        parsed.scheme.lower(), parsed.netloc.lower(), path,
        urllib.parse.urlencode(query), "",
    ))


def date_to_iso(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        return email.utils.parsedate_to_datetime(raw).astimezone(timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError, IndexError):
        pass
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc).strftime("%Y-%m-%d")
    except ValueError:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _text(node: ET.Element | None, *tags: str) -> str:
    if node is None:
        return ""
    for tag in tags:
        found = node.find(tag)
        if found is not None and found.text and found.text.strip():
            return found.text.strip()
    return ""


def parse_feed(xml_bytes: bytes, source_name: str) -> list[dict]:
    root = ET.fromstring(xml_bytes)
    entries: list[ET.Element] = []
    is_atom = root.tag == f"{ATOM_NS}feed"
    if is_atom:
        entries = root.findall(f"{ATOM_NS}entry")
    else:
        channel = root.find("channel")
        if channel is not None:
            entries = channel.findall("item")

    parsed_items: list[dict] = []
    for entry in entries:
        if is_atom:
            title = _text(entry, f"{ATOM_NS}title")
            link = ""
            for candidate in entry.findall(f"{ATOM_NS}link"):
                if candidate.get("rel", "alternate") == "alternate" and candidate.get("href"):
                    link = candidate.get("href", "")
                    break
            guid = _text(entry, f"{ATOM_NS}id") or link
            published = _text(entry, f"{ATOM_NS}published", f"{ATOM_NS}updated")
            summary_raw = _text(entry, f"{ATOM_NS}summary", f"{ATOM_NS}content")
            category = ", ".join(
                c.get("term", "") for c in entry.findall(f"{ATOM_NS}category") if c.get("term")
            )
        else:
            title = _text(entry, "title")
            link = _text(entry, "link")
            guid = _text(entry, "guid") or link
            published = _text(
                entry, "pubDate", f"{DC_NS}date", f"{ATOM_NS}updated", "updated"
            )
            summary_raw = _text(entry, "description", f"{CONTENT_NS}encoded", "content")
            category = _text(entry, "category")

        if not title or not link:
            continue
        parsed_items.append({
            "key": guid.strip() if guid.strip().startswith("http") else normalize_url(link),
            "source": source_name,
            "published_at": date_to_iso(published),
            "url": normalize_url(link),
            "title_en": html_to_text(title, 300),
            "summary_en": html_to_text(summary_raw),
            "category": category,
        })
    return parsed_items


def fetch_feed(url: str, etag: str = "", last_modified: str = "") -> tuple[bytes | None, str, str, str]:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml"}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return (
                resp.read(),
                resp.headers.get("ETag", ""),
                resp.headers.get("Last-Modified", ""),
                "ok",
            )
    except urllib.error.HTTPError as err:
        if err.code == 304:
            return None, etag, last_modified, "304"
        return None, etag, last_modified, f"HTTP {err.code}"
    except Exception as err:  # noqa: BLE001 - keep the whole batch alive on a single bad source
        return None, etag, last_modified, f"{type(err).__name__}: {err}"


def load_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def make_id(key: str) -> str:
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch RSS feeds into data/items.json")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--only", default="", help="comma-separated source name filters")
    parser.add_argument("--fixture", type=Path, default=None, help="local XML file for offline testing")
    parser.add_argument("--dry-run", action="store_true", help="do not write any files")
    args = parser.parse_args()

    data_dir = args.root / "data"
    sources = load_json(args.root / "sources.json", {"sources": []})["sources"]
    state = load_json(data_dir / "state.json", {"feeds": {}, "seen": {}})
    items = load_json(data_dir / "items.json", [])
    seen: dict = state.setdefault("seen", {})
    feeds_state: dict = state.setdefault("feeds", {})

    # Rebuild the dedup index from items.json if state.json is missing/empty,
    # so a lost state file never creates duplicate entries.
    if not seen and items:
        for it in items:
            key = normalize_url(it.get("url", ""))
            if key:
                seen[key] = {
                    "id": it.get("id", ""), "url": it.get("url", ""),
                    "source": it.get("source", ""), "first_seen": it.get("received_at", ""),
                }

    only = [s.strip().lower() for s in args.only.split(",") if s.strip()]
    selected = [
        s for s in sources
        if s.get("enabled", False) and (not only or any(f in s["name"].lower() for f in only))
    ]
    if args.fixture and not only:
        selected = selected[:1]

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    new_count = 0

    for source in selected:
        name = source["name"]
        prev = feeds_state.get(name, {})
        if args.fixture:
            xml_bytes = args.fixture.read_bytes()
            status = "fixture"
            etag, last_mod = prev.get("etag", ""), prev.get("last_modified", "")
        else:
            xml_bytes, etag, last_mod, status = fetch_feed(
                source["feed_url"], prev.get("etag", ""), prev.get("last_modified", "")
            )
        if status == "304":
            print(f"[skip] {name}: 304 Not Modified")
            continue
        if xml_bytes is None:
            print(f"[warn] {name}: {status}")
            continue
        try:
            entries = parse_feed(xml_bytes, name)
        except ET.ParseError as err:
            print(f"[warn] {name}: invalid XML ({err})")
            continue

        added = 0
        for entry in entries:
            key = normalize_url(entry["url"]) or entry["key"]
            if key in seen:
                continue
            item_id = make_id(key)
            item = {
                "id": item_id,
                "source": name,
                "published_at": entry["published_at"],
                "received_at": now,
                "url": entry["url"],
                "title_en": entry["title_en"],
                "summary_en": entry["summary_en"],
                "title_zh": "",
                "summary_zh": "",
                "comment_zh": "",
                "category": entry["category"],
                "acquisition": "rss",
                "status": "pending_translation",
            }
            items.append(item)
            seen[key] = {"id": item_id, "url": entry["url"], "source": name, "first_seen": now}
            added += 1
            new_count += 1

        feeds_state[name] = {
            "etag": etag, "last_modified": last_mod,
            "last_checked": now, "last_count": len(entries),
        }
        print(f"[ok] {name}: {len(entries)} items in feed, {added} new")

    items.sort(key=lambda x: (x.get("published_at", ""), x.get("received_at", "")), reverse=True)
    pending = [
        {k: it.get(k, "") for k in ("id", "source", "published_at", "url", "title_en", "summary_en")}
        for it in items if it.get("status") == "pending_translation"
    ]

    if args.dry_run:
        print(f"[dry-run] {new_count} new item(s), {len(pending)} pending translation(s)")
        return 0

    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "items.json").write_text(
        json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (data_dir / "pending.json").write_text(
        json.dumps(pending, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (data_dir / "state.json").write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (data_dir / "items.js").write_text(
        "window.ITEMS = " + json.dumps(items, ensure_ascii=False, indent=2) + ";\n"
        "window.ITEMS_UPDATED_AT = " + json.dumps(now) + ";\n",
        encoding="utf-8",
    )
    print(f"[done] {new_count} new item(s), {len(items)} total, {len(pending)} pending translation(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
