#!/usr/bin/env python3
"""Cross-reference consistency checker for the FDE-9B-493560B design repository.

Scans every .md / .yaml / .yml / .json file (plus the mapping .xlsx if openpyxl is
installed) outside `_reference/` and reports IDs that are referenced but not defined
in their owning (canonical) document.

An ID counts as *defined* when, inside one of its owning documents, it appears
  * in one of the first two cells of a Markdown table row, or
  * in a Markdown heading.

It also checks that every `D8_Deployment_Runbook_v1.md#rb-NN` anchor used anywhere
(runbook_url annotations, links) exists as an explicit `<a id="rb-NN"></a>` in D8.

Usage:  python tools/check_consistency.py [--verbose]
Exit code 0 = no undefined references, 1 = problems found.
"""
from __future__ import annotations

import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXCLUDE_DIRS = {"_reference", ".git", "node_modules", "__pycache__", ".pytest_cache", "venv", ".venv"}
TEXT_SUFFIXES = {".md", ".yaml", ".yml", ".json"}

# prefix -> (regex, owning documents as glob patterns relative to ROOT)
RULES: dict[str, tuple[str, list[str]]] = {
    "ERR": (r"ERR-(?:EXT|MAP|LOAD|RECON|SYS)-\d{3}", ["docs/D4_Error_Handling_Retry_Framework_v1.md"]),
    "CLS": (r"CLS-(?:TRN|PRM|DQ|SYS)-\d{2}", ["docs/D4_Error_Handling_Retry_Framework_v1.md"]),
    "DQ": (r"DQ-\d{3}", ["docs/D5_Reconciliation_and_Data_Quality_v1.md"]),
    "ALR": (r"ALR-\d{3}", ["docs/D6_Monitoring_Alerting_Specification_v1.md"]),
    "MON": (r"MON-\d{3}", ["docs/D6_Monitoring_Alerting_Specification_v1.md"]),
    "RB": (r"RB-\d{2}", ["runbooks/D8_Deployment_Runbook_v1.md"]),
    "TST": (r"TST-[A-Z]{3}-\d{3}", ["docs/D7_Integration_Testing_Plan_v1.md", "tests/*.md"]),
    "FR": (r"(?<![A-Z])FR-\d{2}", ["docs/D0_Requirements_v1.md"]),
    "NFR": (r"NFR-\d{2}", ["docs/D0_Requirements_v1.md"]),
    "RSK": (r"RSK-\d{2}", ["docs/D1a_Risk_Register_v1.md"]),
    "MAP": (r"MAP-(?:GL|AP|AR|CC|PC|ML|PO|SO|FA|BNK|BUD|INV)-\d{3}", ["mappings/MAP_All_Domains_v1.md"]),
    "SRC": (r"SRC-\d{3}", ["docs/D2_API_Specification_v1.md"]),
    "DST": (r"DST-\d{3}", ["docs/D2_API_Specification_v1.md"]),
}

# IDs that are intentionally not part of a registry.
ALLOWLIST = {
    "ALR-000",  # synthetic alert fired by the D8 deployment smoke test (amtool), never a real rule
}

ANCHOR_RE = re.compile(r"(?:([\w./-]*)/)?D8_Deployment_Runbook_v1\.md#(rb-\d{2})\b")
D8_REL = "runbooks/D8_Deployment_Runbook_v1.md"
EXPLICIT_ANCHOR_RE = re.compile(r'<a\s+id="(rb-\d{2})"\s*>\s*</a>')


def iter_files():
    for p in sorted(ROOT.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(ROOT)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        if p.suffix.lower() in TEXT_SUFFIXES or p.suffix.lower() == ".xlsx":
            yield p


def read_text(p: Path) -> str:
    if p.suffix.lower() == ".xlsx":
        try:
            import openpyxl  # type: ignore
        except ImportError:
            return ""
        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        lines = []
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                lines.append(" | ".join("" if v is None else str(v) for v in row))
        return "\n".join(lines)
    return p.read_text(encoding="utf-8", errors="replace")


def definitions(text: str, regex: re.Pattern) -> set[str]:
    found: set[str] = set()
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            found.update(regex.findall(s))
        elif s.startswith("|"):
            cells = [c for c in s.strip("|").split("|")][:2]
            for c in cells:
                found.update(regex.findall(c))
    return found


def main() -> int:
    verbose = "--verbose" in sys.argv
    files = list(iter_files())
    texts = {p: read_text(p) for p in files}

    problems = 0
    summary = []
    for prefix, (pattern, owners) in RULES.items():
        regex = re.compile(r"\b" + pattern + r"\b") if not pattern.startswith("(?<!") else re.compile(pattern + r"\b")
        owner_files = [q for g in owners for q in ROOT.glob(g)]
        defined: set[str] = set()
        for q in owner_files:
            defined |= definitions(q.read_text(encoding="utf-8"), regex)
        refs: dict[str, set[str]] = defaultdict(set)
        for p, t in texts.items():
            for m in regex.findall(t):
                refs[m].add(str(p.relative_to(ROOT)).replace("\\", "/"))
        undefined = sorted(i for i in refs if i not in defined and i not in ALLOWLIST)
        summary.append(f"{prefix:4} defined={len(defined):3} referenced={len(refs):3} undefined={len(undefined)}")
        for i in undefined:
            problems += 1
            print(f"UNDEFINED {i}  (owner: {', '.join(owners)})  referenced in: {', '.join(sorted(refs[i]))}")

    # Runbook anchors
    d8 = ROOT / D8_REL
    explicit = set(EXPLICIT_ANCHOR_RE.findall(d8.read_text(encoding="utf-8"))) if d8.exists() else set()
    anchor_refs: dict[str, set[str]] = defaultdict(set)
    wrong_path: dict[str, set[str]] = defaultdict(set)
    for p, t in texts.items():
        rel = str(p.relative_to(ROOT)).replace("\\", "/")
        for folder, a in ANCHOR_RE.findall(t):
            anchor_refs[a].add(rel)
            # the link must point at runbooks/D8_... (absolute repo URL or relative ../runbooks/)
            if folder and not folder.endswith("runbooks"):
                wrong_path[f"{folder}/D8_Deployment_Runbook_v1.md"].add(rel)
    missing = sorted(a for a in anchor_refs if a not in explicit)
    summary.append(f"ANCHOR rb-NN referenced={len(anchor_refs)} missing={len(missing)} wrong_path={len(wrong_path)}")
    for a in missing:
        problems += 1
        print(f"MISSING ANCHOR #{a} in {D8_REL}  referenced in: {', '.join(sorted(anchor_refs[a]))}")
    for w, where in sorted(wrong_path.items()):
        problems += 1
        print(f"WRONG RUNBOOK PATH {w} (file is {D8_REL})  referenced in: {', '.join(sorted(where))}")

    if verbose or problems == 0:
        print("\n".join(summary))
    print(f"\n{problems} problem(s) found." if problems else "\nOK: 0 undefined references.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
