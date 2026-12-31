"""Check structured briefs (briefs/YYYY-MM-DD-*.md) before they merge.

Usage: python3 scripts/check_briefs.py [file ...]  (default: all briefs)
Exit 1 with a list of problems if any brief is invalid.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = re.compile(r"^\d{4}-\d{2}-\d{2}-[a-z0-9]+(?:-[a-z0-9]+)*\.md$")
FIELDS = ["id", "title", "version", "status", "author", "builds_on", "modules"]
SECTIONS = [
    "Product intent", "Users & roles", "Modules", "Requirements", "Tenancy & data",
    "Security", "Non-functional requirements", "Stack", "Acceptance criteria",
    "Out of scope", "Assumptions", "Open questions",
]
AC = re.compile(r"^- \*\*AC-(\d+)\*\*: \S")


def front_matter(text: str) -> tuple[dict[str, str], str] | None:
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        return None
    fields = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            fields[k.strip()] = v.split("#")[0].strip()
    return fields, m.group(2)


def sections(body: str) -> dict[str, str]:
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    parts = re.split(r"^## (.+)$", body, flags=re.M)
    return {parts[i].strip(): parts[i + 1].strip() for i in range(1, len(parts), 2)}


def check(path: Path) -> list[str]:
    problems: list[str] = []
    if not NAME.match(path.name):
        return [f"file name must be YYYY-MM-DD-short-name.md (lowercase, dashes): {path.name}"]
    text = path.read_text()
    if "{{" in text:
        problems.append("unfilled template placeholder {{...}}")
    parsed = front_matter(text)
    if parsed is None:
        return problems + ["missing front matter (--- ... ---) at the top"]
    fields, body = parsed
    for f in FIELDS:
        if not fields.get(f):
            problems.append(f"front matter field '{f}' is missing or empty")
    if fields.get("id") and fields["id"] != path.stem:
        problems.append(f"id '{fields['id']}' must equal the file name '{path.stem}'")
    if fields.get("version") and not re.fullmatch(r"[1-9]\d*", fields["version"]):
        problems.append("version must be a whole number >= 1")
    if fields.get("status") and fields["status"] != "ready":
        problems.append(f"status is '{fields['status']}'; only 'ready' briefs may merge")
    found = sections(body)
    for s in SECTIONS:
        if s not in found:
            problems.append(f"missing section '## {s}'")
        elif not found[s]:
            problems.append(f"section '## {s}' is empty (write 'No change: ...' if unaffected)")
    criteria = [m.group(1) for line in found.get("Acceptance criteria", "").splitlines() if (m := AC.match(line.strip()))]
    if "Acceptance criteria" in found and not criteria:
        problems.append("no acceptance criteria in the form '- **AC-1**: ...'")
    if len(criteria) != len(set(criteria)):
        problems.append("acceptance criteria IDs must be unique")
    oq = found.get("Open questions", "")
    if oq and oq.rstrip(".").lower() != "none":
        problems.append("open questions must be resolved ('None.') before the brief merges")
    return problems


def main(argv: list[str]) -> int:
    paths = [Path(a) for a in argv] or sorted((ROOT / "briefs").glob("*.md"))
    paths = [p for p in paths if p.name != "TEMPLATE.md"]
    failed = 0
    for p in paths:
        problems = check(p)
        if problems:
            failed += 1
            print(f"FAIL {p.name}")
            for x in problems:
                print(f"  - {x}")
        else:
            print(f"ok   {p.name}")
    if not paths:
        print("no briefs to check")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
