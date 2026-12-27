#!/usr/bin/env python3
"""Finalize bilingual data and publish the digest repository.

Run after translation/comment fields are filled in data/items.json:
  1. Rebuild data/items.js (consumed by index.html) and data/pending.json
  2. git add/commit/push data/ so GitHub Pages deploys via deploy-pages.yml

Usage:
    python3 scripts/publish_digest.py --no-push
    python3 scripts/publish_digest.py --message "chore: add 5 bilingual items"
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


def run_git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Rebuild items.js and push the digest repo")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--message", default="")
    parser.add_argument("--no-push", action="store_true")
    args = parser.parse_args()

    data_dir = args.root / "data"
    items_path = data_dir / "items.json"
    items = json.loads(items_path.read_text(encoding="utf-8"))
    if not isinstance(items, list):
        print("[error] data/items.json must be a JSON array")
        return 1

    required = ("id", "source", "published_at", "url", "title_en", "summary_en")
    for idx, it in enumerate(items):
        missing = [k for k in required if not it.get(k)]
        if missing:
            print(f"[error] item #{idx} missing fields: {', '.join(missing)}")
            return 1

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    pending = [
        {k: it.get(k, "") for k in ("id", "source", "published_at", "url", "title_en", "summary_en")}
        for it in items if it.get("status") == "pending_translation"
    ]
    ready = sum(1 for it in items if it.get("title_zh") and it.get("comment_zh"))

    (data_dir / "pending.json").write_text(
        json.dumps(pending, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    updated_at = max((it.get("received_at", "") for it in items), default=now)
    (data_dir / "items.js").write_text(
        "window.ITEMS = " + json.dumps(items, ensure_ascii=False, indent=2) + ";\n"
        "window.ITEMS_UPDATED_AT = " + json.dumps(updated_at) + ";\n",
        encoding="utf-8",
    )
    print(f"[data] {len(items)} items total, {ready} bilingual with comment, {len(pending)} pending")

    paths = ["data/items.json", "data/items.js", "data/pending.json", "data/state.json"]
    add = run_git(args.root, "add", *paths)
    if add.returncode != 0:
        print("[error] git add failed:", add.stderr.strip())
        return 1
    diff = run_git(args.root, "diff", "--cached", "--quiet")
    if diff.returncode == 0:
        print("[git] nothing to commit")
        return 0

    message = args.message or f"chore: update digest data ({now[:10]})"
    commit = run_git(args.root, "commit", "-m", message)
    if commit.returncode != 0:
        print("[error] git commit failed:", commit.stderr.strip())
        return 1
    print("[git] committed:", message)

    if args.no_push:
        print("[git] --no-push set; skipping push")
        return 0

    push = run_git(args.root, "push")
    if push.returncode != 0:
        print("[error] git push failed:", push.stderr.strip())
        print("       Check repo authorization / proxy settings, then run: git push")
        return 1
    print("[git] pushed to remote; GitHub Pages deploy workflow will run")
    return 0


if __name__ == "__main__":
    sys.exit(main())
