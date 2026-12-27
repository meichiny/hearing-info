#!/usr/bin/env python3
"""Sync items from MrRSS local REST API into the RSS digest repository.

Official repo: https://github.com/DevXDojo/MrRSS
API spec: https://github.com/DevXDojo/MrRSS/blob/main/docs/SERVER_MODE/swagger.json

MrRSS desktop exposes http://localhost:1234/api while running; its headless
server mode exposes the same API on a host/port you choose. This adapter reads
GET /api/feeds and GET /api/articles, maps them into data/items.json, and
reuses the de-duplication and output logic in fetch_feeds.py.

Usage:
    python3 scripts/sync_mrrss.py --dry-run
    python3 scripts/sync_mrrss.py --refresh
    python3 scripts/sync_mrrss.py --fixture tests/mrrss_fixture.json --dry-run
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_feeds import date_to_iso, html_to_text, load_json, make_id, normalize_url


def api_get(base: str, path: str, params: str = "") -> list:
    url = base.rstrip("/") + path + (("?" + params) if params else "")
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def api_post(base: str, path: str) -> None:
    req = urllib.request.Request(
        base.rstrip("/") + path, data=b"{}",
        headers={"Content-Type": "application/json"}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=30):
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync MrRSS articles into data/items.json")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--api", default="http://localhost:1234/api")
    parser.add_argument("--limit", type=int, default=200, help="articles per API page")
    parser.add_argument("--max-pages", type=int, default=5)
    parser.add_argument("--only", default="", help="comma-separated feed title filters")
    parser.add_argument("--since", default="", help="only import articles published on/after YYYY-MM-DD")
    parser.add_argument("--refresh", action="store_true", help="POST /api/refresh before pulling")
    parser.add_argument("--fixture", type=Path, default=None, help="local JSON fixture for offline test")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.fixture:
        payload = json.loads(args.fixture.read_text(encoding="utf-8"))
        feeds, articles = payload.get("feeds", []), payload.get("articles", [])
        status = "fixture"
    else:
        try:
            if args.refresh:
                api_post(args.api, "/refresh")
            feeds = api_get(args.api, "/feeds")
            articles = []
            for page in range(1, args.max_pages + 1):
                query = (
                    f"filter=all&sort_order=newest&include_original_summary=true"
                    f"&page={page}&limit={min(args.limit, 500)}"
                )
                batch = api_get(args.api, "/articles", query)
                if not isinstance(batch, list) or not batch:
                    break
                articles.extend(batch)
                if len(batch) < min(args.limit, 500):
                    break
            status = "ok"
        except (urllib.error.URLError, OSError, ValueError) as err:
            print(f"[error] Cannot reach MrRSS API at {args.api}: {err}")
            print("        Make sure MrRSS desktop is running, or start mrrss-server / --fixture.")
            return 1

    feed_map = {str(f.get("id")): f.get("title") or f.get("url") or "MrRSS" for f in feeds}
    only = [s.strip().lower() for s in args.only.split(",") if s.strip()]
    data_dir = args.root / "data"
    state = load_json(data_dir / "state.json", {"feeds": {}, "seen": {}})
    items = load_json(data_dir / "items.json", [])
    seen = state.setdefault("seen", {})
    if not seen and items:
        for it in items:
            key = normalize_url(it.get("url", ""))
            if key:
                seen[key] = {"id": it.get("id", ""), "url": it.get("url", ""),
                             "source": it.get("source", ""), "first_seen": it.get("received_at", "")}

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    new_count = 0
    for art in articles:
        source = feed_map.get(str(art.get("feed_id")), "MrRSS")
        if only and not any(f in source.lower() for f in only):
            continue
        url = normalize_url(art.get("url", ""))
        title = html_to_text(art.get("title", ""), 300)
        if not url or not title:
            continue
        published = date_to_iso(art.get("published_at", ""))
        if args.since and published < args.since:
            continue
        if url in seen:
            continue
        summary_raw = (
            art.get("original_summary") or art.get("summary")
            or art.get("content") or ""
        )
        item = {
            "id": make_id(url),
            "source": source,
            "published_at": published,
            "received_at": now,
            "url": url,
            "title_en": title,
            "summary_en": html_to_text(summary_raw),
            "title_zh": "",
            "summary_zh": "",
            "comment_zh": "",
            "category": str(art.get("category", "")),
            "acquisition": "rss-mrrss",
            "status": "pending_translation",
        }
        items.append(item)
        seen[url] = {"id": item["id"], "url": url, "source": source, "first_seen": now}
        new_count += 1

    items.sort(key=lambda x: (x.get("published_at", ""), x.get("received_at", "")), reverse=True)
    pending = [
        {k: it.get(k, "") for k in ("id", "source", "published_at", "url", "title_en", "summary_en")}
        for it in items if it.get("status") == "pending_translation"
    ]
    state.setdefault("feeds", {})["mrrss"] = {
        "api": args.api, "status": status, "feeds": len(feeds),
        "articles_scanned": len(articles), "last_checked": now,
    }

    if args.dry_run:
        print(f"[dry-run] {len(feeds)} feeds, {len(articles)} articles scanned, {new_count} new")
        return 0

    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "items.json").write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (data_dir / "pending.json").write_text(json.dumps(pending, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (data_dir / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (data_dir / "items.js").write_text(
        "window.ITEMS = " + json.dumps(items, ensure_ascii=False, indent=2) + ";\n"
        "window.ITEMS_UPDATED_AT = " + json.dumps(now) + ";\n", encoding="utf-8",
    )
    print(f"[done] {new_count} new item(s), {len(items)} total, {len(pending)} pending translation(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
