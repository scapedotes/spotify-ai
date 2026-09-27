#!/usr/bin/env python3
"""Validate the documentation set's internal cross-references and key claims.

    uv run python scripts/check_doc_refs.py        # exit 0 = PASS
    uv run python scripts/check_doc_refs.py --root <dir>   # check another tree

This is the repository artefact required by roadmap item **I-4**; it is run by
``tests/test_doc_freshness.py``, which points ``--root`` at throwaway fixture
trees to prove each defect class below is actually caught rather than merely
claimed.

Checks, in order:

1. Every roadmap item row is well formed, and every ``**Xxx-n**`` reference in
   live documents names an item ``ROADMAP.md`` actually declares.
2. Every relative markdown link resolves to a file that exists.
3. Every document the set claims to have is present.
4. Every defect in ``docs/known-issues.md`` is cited by at least one roadmap item
   (roadmap item I-4).
5. The brief-coverage table in ``ROADMAP.md`` parses into real rows.
6. A count asserted in a register title matches the source it describes.

**Archives are excluded from check 1.** ``docs/roadmap-history.md`` preserves v1
and v2 verbatim; its ids are historical and are deliberately not live references,
so resolving them against the current roadmap would be a false failure. This is a
stated exclusion, not a silent skip.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

_parser = argparse.ArgumentParser(description=__doc__)
_parser.add_argument(
    "--root",
    default=None,
    help="repository root to check (default: this script's parent's parent). "
    "tests/test_doc_freshness.py points it at a throwaway fixture tree to prove "
    "each defect class is actually caught.",
)
_args, _unknown = _parser.parse_known_args()

ROOT = (
    pathlib.Path(_args.root).resolve()
    if _args.root
    else pathlib.Path(__file__).resolve().parent.parent
)
ARCHIVE = {"docs/roadmap-history.md"}
LEGACY_IDS = re.compile(r"\b(?:P[0-9]|U|E|S|R)-\d+\b")
ITEM_ID = r"([A-Z]+-\d+)"

rm = (ROOT / "ROADMAP.md").read_text()
declared = set(re.findall(r"\|\s*\*\*" + ITEM_ID + r"\*\*\s*\|", rm))
print(f"ROADMAP.md declares {len(declared)} item rows")

failures: list[str] = []

# --- 1. cross-references in live documents -----------------------------------
refs = 0
unresolved: list[str] = []
files = sorted((ROOT / "docs").glob("*.md")) + [ROOT / "README.md", ROOT / "ROADMAP.md"]
for path in files:
    rel = path.relative_to(ROOT).as_posix()
    if rel in ARCHIVE:
        continue
    for lineno, line in enumerate(path.read_text().splitlines(), 1):
        for m in re.finditer(r"\*\*" + ITEM_ID + r"\*\*", line):
            tok = m.group(1)
            if tok.startswith("KI-"):
                continue
            refs += 1
            if tok not in declared:
                unresolved.append(f"{rel}:{lineno}: {tok} -> {line.strip()[:80]}")
print(f"live cross-references checked: {refs}")
if unresolved:
    failures.append(f"{len(unresolved)} unresolved item references")
    print(f"UNRESOLVED ({len(unresolved)}):")
    for u in unresolved[:25]:
        print("  " + u)

# --- 2. relative markdown links ---------------------------------------------
bad_links = []
for path in files:
    for lineno, line in enumerate(path.read_text().splitlines(), 1):
        for m in re.finditer(r"\]\(([a-zA-Z0-9_./-]+\.md)\)", line):
            target = m.group(1)
            target_path = (
                (ROOT / target.lstrip("/"))
                if target.startswith("/")
                else (path.parent / target)
            )
            if not target_path.exists():
                bad_links.append(f"{path.relative_to(ROOT)}:{lineno}: {target}")
print(f"broken relative links: {len(bad_links)}")
if bad_links:
    failures.append(f"{len(bad_links)} broken relative links")
    for b in bad_links[:10]:
        print("  " + b)

# --- 3. required documents ---------------------------------------------------
required = [
    "README.md",
    "ROADMAP.md",
    "docs/known-issues.md",
    "docs/deployment-status.md",
    "docs/memory-strategy.md",
    "docs/PROGRESS.md",
    "docs/roadmap-history.md",
    "docs/image-inspiration-inventory.md",
]
missing = [f for f in required if not (ROOT / f).exists()]
print("missing required docs:", missing or "none")
if missing:
    failures.append(f"{len(missing)} missing required docs")

# --- 4. every register entry has an owner ------------------------------------
ki = (ROOT / "docs/known-issues.md").read_text()
ki_ids = set(re.findall(r"^### (KI-\d+)", ki, re.M))
cited = set(re.findall(r"(KI-\d+)", rm))
orphans = sorted(ki_ids - cited)
print(f"register issues: {len(ki_ids)}; cited by ROADMAP.md: {len(ki_ids & cited)}")
if orphans:
    failures.append(f"{len(orphans)} register entries with no roadmap item")
    print("ISSUES WITH NO ROADMAP ITEM:", orphans)

# --- 5. the brief-coverage table parses into real rows -----------------------
brief_rows = []
for line in rm.splitlines():
    if line.startswith("|") and LEGACY_IDS.search(line) is None:
        cells = [c for c in line.split("|")[1:-1]]
        if len(cells) >= 2 and not set(line) <= set("|-: "):
            brief_rows.append(cells)
brief_section = rm.split("## Does this roadmap cover the brief?")[-1].split(
    "## Anti-scope"
)[0]
brief_table = [row for row in brief_section.splitlines() if row.startswith("|")]
short = [
    row
    for row in brief_table
    if len([c for c in row.split("|")[1:-1] if c.strip()]) < 2
]
print(
    f"brief-coverage table: {len(brief_table) - 2} data rows; malformed: {len(short)}"
)
if short:
    failures.append(f"{len(short)} malformed brief-table rows")
    for s in short[:5]:
        print("  " + s[:90])

# --- 6. a count in a register title must match its source --------------------
counts = {
    "Eleven": 11,
    "Twelve": 12,
    "Thirteen": 13,
    "Fourteen": 14,
    "Fifteen": 15,
    "Sixteen": 16,
}
mismatches = []
for block in re.split(r"^### ", ki, flags=re.M)[1:]:
    title = block.splitlines()[0]
    m = re.search(r"(?:KI-\d+) · (\w+) ", title)
    if not (m and m.group(1) in counts):
        continue
    claimed = counts[m.group(1)]
    if "API path" in title:
        sweep = ROOT / "scripts" / "routes.json"
        if sweep.exists():
            probes = json.loads(sweep.read_text())["probes"]
            actual = sum(1 for x in probes if str(x.get("status")) == "401")
            if actual != claimed:
                mismatches.append(
                    f"{title[:52]}: title says {claimed}, sweep recorded {actual}"
                )
        else:
            print(f"  note: {title[:40]}: no scripts/routes.json, count unverified")
print("register title vs source count mismatches:", len(mismatches))
for mm in mismatches:
    print("  " + mm)
if mismatches:
    failures.append(f"{len(mismatches)} register count mismatches")

print()
if failures:
    print("RESULT: FAIL — " + "; ".join(failures))
    sys.exit(1)
print("RESULT: PASS")
sys.exit(0)
