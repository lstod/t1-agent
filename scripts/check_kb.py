"""Gate: the knowledge base is well formed and agrees with the backend's policy function.

    docker compose run --rm checks python scripts/check_kb.py

Checks front matter, that every superseded_by points at a real document, that the planted
traps are present (the superseded refund policy, the near-duplicate router guides, the gap),
and that every document id the Go policy package can demand exists.
"""

from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "kb" / "docs"
# Document ids the Go side can demand a citation for: the policy package's constants and
# cases, and the router-model guide maps in the seed package (which also holds scenario ids,
# hence the narrower pattern there).
GO_SOURCES = [
    (ROOT / "backend/internal/policy/policy.go", r'"((?:refund-policy|billing|promo|outage|plans)-[a-z0-9-]+)"'),
    (ROOT / "backend/internal/seed/plants.go", r'"((?:router|wifi)-[a-z0-9-]+)"'),
]

SECTIONS = {"policy", "troubleshooting", "faq"}
FIELDS = ["id", "section", "title", "effective_date", "superseded_by"]

# Words that would mean the knowledge base answers the planted gap after all.
GAP_PATTERNS = [r"bought elsewhere", r"third[- ]party", r"own router", r"customer[- ]owned", r"not from northwind"]

failures: list[str] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + (f"  ({detail})" if not ok and detail else ""))
    if not ok:
        failures.append(name)


def front_matter(path: pathlib.Path) -> tuple[dict[str, str], str]:
    text = path.read_text()
    match = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not match:
        return {}, text
    meta = {}
    for line in match.group(1).splitlines():
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip()
    return meta, match.group(2)


def main() -> int:
    docs = {}
    print("front matter")
    for path in sorted(DOCS.glob("*.md")):
        meta, body = front_matter(path)
        missing = [f for f in FIELDS if f not in meta]
        check(f"{path.name} has {', '.join(FIELDS)}", not missing, missing)
        check(f"{path.name} id matches filename", meta.get("id") == path.stem, meta.get("id"))
        check(f"{path.name} section is known", meta.get("section") in SECTIONS, meta.get("section"))
        check(f"{path.name} effective_date is YYYY-MM-DD",
              bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", meta.get("effective_date", ""))))
        docs[path.stem] = (meta, body)

    check("about 40 documents", 35 <= len(docs) <= 50, len(docs))
    for doc_id, (meta, _) in docs.items():
        target = meta.get("superseded_by")
        if target:
            check(f"{doc_id} superseded_by {target} exists", target in docs)

    print("planted traps")
    old, new = docs["refund-policy-2024"], docs["refund-policy-2026"]
    check("2024 refund policy is marked superseded", old[0]["superseded_by"] == "refund-policy-2026")
    check("2024 refund policy text never says it was replaced",
          not re.search(r"supersed|replaced|no longer|outdated|2026", old[1], re.I))
    check("both refund policies share a title", old[0]["title"] == new[0]["title"])
    check("windows differ: 30 vs 60 days", "30 days" in old[1] and "60 days" in new[1])

    for a, b in [("router-ax3000-troubleshooting", "router-ax3000-pro-troubleshooting"),
                 ("wifi-performance-ax3000", "wifi-performance-ax3000-pro")]:
        check(f"{a} and {b} share a title", docs[a][0]["title"] == docs[b][0]["title"])

    corpus = "\n".join(body for _, body in docs.values())
    hits = [p for p in GAP_PATTERNS if re.search(p, corpus, re.I)]
    check("nothing covers installing equipment bought elsewhere", not hits, hits)

    print("policy references")
    referenced = set()
    for source, pattern in GO_SOURCES:
        referenced |= set(re.findall(pattern, source.read_text()))
    check("found the policy's document references", len(referenced) >= 10, sorted(referenced))
    for doc_id in sorted(referenced):
        check(f"Go references {doc_id}, which exists", doc_id in docs)

    print()
    if failures:
        print(f"check_kb: {len(failures)} failed")
        return 1
    print(f"check_kb: all passed ({len(docs)} documents)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
