#!/usr/bin/env python3
"""Check bilingual items against style.json (glossary, company names, comment style).

Warnings only: never blocks publishing, but gives a concrete checklist for the
translation/comment step so terminology, company names and factual numbers do
not drift.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

WORD_DIGITS = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
    "ten": "10", "eleven": "11", "twelve": "12", "thirteen": "13",
    "fourteen": "14", "fifteen": "15", "sixteen": "16", "seventeen": "17",
    "eighteen": "18", "nineteen": "19", "twenty": "20",
}
MONTH_DIGITS = {
    "jan": "1", "feb": "2", "mar": "3", "apr": "4", "may": "5", "jun": "6",
    "jul": "7", "aug": "8", "sep": "9", "oct": "10", "nov": "11", "dec": "12",
    "january": "1", "february": "2", "march": "3", "april": "4", "june": "6",
    "july": "7", "august": "8", "september": "9", "october": "10",
    "november": "11", "december": "12",
}
EXT_SUFFIXES = ("科技", "集团", "公司", "控股", "医疗", "电子", "实验室")
# Chinese suffix allowed only when the English source has the matching descriptor
# immediately after the company name (e.g. "Oticon Medical" -> "奥迪康医疗").
SUFFIX_EN = {
    "科技": "technology", "集团": "group", "公司": "company", "控股": "holding",
    "医疗": "medical", "电子": "electronics", "实验室": "lab",
}


def number_set_en(text: str) -> set[str]:
    """Collect numeric tokens from English text, expanding spelled-out numbers/months."""
    t = text.lower()
    for word, digit in WORD_DIGITS.items():
        t = re.sub(rf"\b{word}\b", digit, t)
    for month, digit in MONTH_DIGITS.items():
        t = re.sub(rf"\b{month}\b", digit, t)
    values: set[str] = set()
    for m in re.finditer(r"\d+(?:[.,]\d+)?", t):
        raw = m.group(0).replace(",", "")
        values.add(raw)
        # 250,000 may legitimately be written as 25万 in Chinese
        if "." not in raw and len(raw) >= 5 and raw.endswith("0000"):
            values.add(str(int(raw) // 10000))
    return values


def number_set_zh(text: str) -> set[str]:
    """Collect numeric tokens from Chinese text, expanding X万 to X*10000."""
    values: set[str] = set()
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*万", text):
        values.add(m.group(1))
        values.add(str(int(float(m.group(1)) * 10000)))
    for m in re.finditer(r"\d+(?:\.\d+)?", text):
        values.add(m.group(0))
    return values


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate bilingual items against style.json")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    args = parser.parse_args()

    style = json.loads((args.root / "style.json").read_text(encoding="utf-8"))
    items = json.loads((args.root / "data" / "items.json").read_text(encoding="utf-8"))
    glossary = style.get("glossary", {})
    check_terms = style.get("check_terms", [])
    companies = style.get("companies", {})
    company_exclusions = style.get("company_context_exclusions", {})
    comment_rules = style.get("comment_rules", {})
    lo, hi = comment_rules.get("length_chars", [20, 45])
    banned = comment_rules.get("banned_in_comment", [])
    ready_status = style.get("status_when_ready", "ready")

    issues = 0
    pending = 0
    for it in items:
        if it.get("status") != ready_status:
            if it.get("status") == "pending_translation":
                pending += 1
            continue
        en = (it.get("title_en", "") + " " + it.get("summary_en", "")).lower()
        zh = " ".join(str(it.get(k, "")) for k in ("title_zh", "summary_zh", "comment_zh"))
        zh_low = zh.lower()
        tag = f"[{it.get('id')}] {it.get('title_en', '')[:60]}"

        if not (it.get("summary_en") or "").strip():
            print(f"[warn] {tag}: ready item has empty summary_en; keep pending_translation")
            issues += 1

        if not all(it.get(k) for k in ("title_zh", "summary_zh", "comment_zh")):
            print(f"[warn] {tag}: missing Chinese fields")
            issues += 1
            continue

        comment = it.get("comment_zh", "")
        length = len(re.sub(r"\s+", "", comment))
        if not (lo <= length <= hi):
            print(f"[warn] {tag}: comment length {length} outside {lo}-{hi}")
            issues += 1

        for phrase in banned:
            if phrase in comment:
                print(f"[warn] {tag}: comment contains discouraged phrase '{phrase}'")
                issues += 1

        if "!" in comment or "！" in comment:
            print(f"[warn] {tag}: comment contains exclamation mark")
            issues += 1

        en_for_companies = en
        for company_key, phrases in company_exclusions.items():
            for phrase in phrases:
                en_for_companies = re.sub(re.escape(phrase.lower()), " ", en_for_companies)

        for en_name, zh_name in companies.items():
            if en_name.lower() not in en_for_companies:
                continue
            variants = [v.strip().lower() for v in re.split(r"[/|]", zh_name) if v.strip()]
            if not variants:
                continue
            matched = False
            en_pos = en_for_companies.find(en_name.lower())
            en_after = en_for_companies[en_pos + len(en_name.lower()): en_pos + len(en_name.lower()) + 24] if en_pos >= 0 else ""
            for v in variants:
                pos = zh_low.find(v)
                if pos < 0:
                    continue
                matched = True
                after = zh_low[pos + len(v): pos + len(v) + 4]
                for suffix in EXT_SUFFIXES:
                    if not after.startswith(suffix):
                        continue
                    if any(cand.startswith(v + suffix) for cand in variants):
                        continue
                    en_desc = SUFFIX_EN.get(suffix, "")
                    if en_desc and re.match(rf"^[\s,\-]*{en_desc}", en_after):
                        continue
                    print(
                        f"[warn] {tag}: company '{en_name}' extended to '{v + suffix}', "
                        f"expected '{zh_name}'"
                    )
                    issues += 1
                    break
                break
            if not matched:
                print(f"[warn] {tag}: company '{en_name}' must be rendered as '{zh_name}'")
                issues += 1

        for term in check_terms:
            if term.lower() in en:
                expected = glossary.get(term, "")
                # accept either the full form or the core word before any parenthetical
                core = expected.split("（")[0]
                if expected and core.lower() not in zh_low and expected.lower() not in zh_low:
                    print(f"[warn] {tag}: term '{term}' expected '{expected}'")
                    issues += 1

        en_nums = number_set_en(en)
        zh_nums = number_set_zh(zh)
        extra = sorted(zh_nums - en_nums)
        if extra:
            print(f"[warn] {tag}: number(s) in Chinese absent from English source: {', '.join(extra)}")
            issues += 1

    print(f"[validate] {len(items)} items checked, {pending} pending, {issues} warning(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
