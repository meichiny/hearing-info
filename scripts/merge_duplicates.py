#!/usr/bin/env python3
"""Merge same-event syndicated items into one card with multiple source links.

Plan format (--plan /path/plan.json):
    [{"primary": "<id>", "duplicates": ["<id>", ...]}, ...]

The primary keeps its title_en/summary_en/zh fields, source, url and published_at.
Duplicates are removed from items.json and their outlets/URLs are appended to:
  * additional_sources: [{"source": ..., "url": ..., "published_at": ...}]
  * sources: [primary.source, ...all outlet names, deduplicated]
Frontend uses `sources` for source filtering and `additional_sources` for the
collapsible "另见 N 个同源报道" links.

Usage:
    python3 scripts/merge_duplicates.py --plan /tmp/groups.json --dry-run
    python3 scripts/merge_duplicates.py --plan /tmp/groups.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path


def atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def main() -> int:
    parser = argparse.ArgumentParser(description="Merge same-event items with multi-source links")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    data_dir = args.root / "data"
    items = json.loads((data_dir / "items.json").read_text(encoding="utf-8"))
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    if not isinstance(items, list) or not isinstance(plan, list):
        print("[error] items.json and plan must both be JSON arrays")
        return 1

    by_id = {str(it.get("id", "")): it for it in items}
    to_remove: set[str] = set()
    errors: list[str] = []
    merges: list[tuple[dict, list[dict]]] = []

    for idx, group in enumerate(plan):
        pid = str(group.get("primary", "")).strip()
        dids = [str(x).strip() for x in group.get("duplicates", [])]
        if pid not in by_id:
            errors.append(f"group #{idx}: primary id not found: {pid}")
            continue
        if pid in to_remove:
            errors.append(f"group #{idx}: primary already used as duplicate: {pid}")
            continue
        dups = []
        for did in dids:
            if did not in by_id:
                errors.append(f"group #{idx}: duplicate id not found: {did}")
            elif did == pid or did in to_remove:
                errors.append(f"group #{idx}: duplicate id conflicts: {did}")
            else:
                dups.append(by_id[did])
                to_remove.add(did)
        merges.append((by_id[pid], dups))

    if errors:
        for err in errors:
            print(f"[error] {err}")
        print("[abort] no files written")
        return 1

    for primary, dups in merges:
        existing = list(primary.get("additional_sources", []))
        seen_urls = {primary.get("url", "")} | {e.get("url", "") for e in existing}
        for d in dups:
            url = d.get("url", "")
            if url and url not in seen_urls:
                existing.append({
                    "source": d.get("source", ""),
                    "url": url,
                    "published_at": d.get("published_at", ""),
                })
                seen_urls.add(url)
        primary["additional_sources"] = existing
        outlet_names = [primary.get("source", "")] + [e["source"] for e in existing]
        primary["sources"] = list(dict.fromkeys(n for n in outlet_names if n))

    merged_ids = {p.get("id") for p, _ in merges}
    result = [
        it for it in items
        if str(it.get("id", "")) not in to_remove or str(it.get("id", "")) in merged_ids
    ]
    result.sort(key=lambda x: (x.get("published_at", ""), x.get("received_at", "")), reverse=True)

    pending = [
        {k: it.get(k, "") for k in ("id", "source", "published_at", "url", "title_en", "summary_en")}
        for it in result if it.get("status") == "pending_translation"
    ]
    updated_at = max((it.get("received_at", "") for it in result), default="")
    items_js = (
        "window.ITEMS = " + json.dumps(result, ensure_ascii=False, indent=2) + ";\n"
        "window.ITEMS_UPDATED_AT = " + json.dumps(updated_at) + ";\n"
    )

    print(f"[merge] groups={len(merges)} removed={len(to_remove)} "
          f"items={len(items)} -> {len(result)} pending={len(pending)}")
    for primary, dups in merges:
        print(f"  {primary['id']} ({primary.get('source')}) <- "
              + ", ".join(f"{d['id']} ({d.get('source')})" for d in dups))
    if args.dry_run:
        print("[dry-run] no files written")
        return 0

    atomic_write(data_dir / "items.json", json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    atomic_write(data_dir / "pending.json", json.dumps(pending, ensure_ascii=False, indent=2) + "\n")
    atomic_write(data_dir / "items.js", items_js)
    print("[merge] wrote data/items.json, data/pending.json, data/items.js")
    return 0


if __name__ == "__main__":
    sys.exit(main())
