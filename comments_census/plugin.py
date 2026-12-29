"""
comments_census.py: the description mechanical sweep, as a standing tool.

Phase 3 rewrites every downloaded description into the house voice; before
any human reading happens, this sweep runs the field's MECHANICAL defects
across the batch, using the same checks the phase-3 skill used to re-derive as
an inline three-liner every run (and which caught between 90 and 227
records per wing on the description-rewrite project, including a third of
everything a reader would have passed):

  double_hyphen      a literal `--` (renders as a double hyphen in Carrel)
  spaced_hyphen_dash a spaced hyphen used as a dash (`a - b`, `a -b`, `a- b`)
  markdown_bold      stray `**` from a markdown-sourced description
  tag_debris         `<br>` or `<div>` debris inside the field
  body_shape         the field is not wrapped in a paragraph
  soft_hyphen        U+00AD soft hyphens from bad copy sources
  zero_width         zero-width spaces/joiners and BOM characters
  mojibake           high-confidence UTF-8-read-as-Latin1 telltales
  lost_ligature      a bare `?` inside a word (fi/fl and friends, lost)
  duplicate_body     exact-duplicate bodies across the scanned set

Read-only: opens metadata.db strictly mode=ro. It never writes; the fix is
phase 3's curated rewrite (or `--set-comments`).

Exit codes: 0 clean, 1 findings, 2 setup error. `--json FILE` emits the
machine report for scripting.
"""

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

# The classic UTF-8-read-as-Latin1/CP1252 double-encode fragments. Only the
# high-confidence lead-ins are flagged (an accented character alone is
# legitimate text, including the Ã in JOÃO).
_MOJIBAKE = re.compile(r"[ÃÂ][\x80-\xbf]|â€.|�")

_SPACED_HYPHEN_DASH = re.compile(r"\w - \w|\w -\w|\w- \w")
_LOST_LIGATURE = re.compile(r"\w\?\w|\s\?\w")
_HTML_TAG = re.compile(
    r"""</?[a-z][\w:-]*(?=[\s/>])(?:[^"'<>]|"[^"]*"|'[^']*')*>""", re.IGNORECASE
)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_PARAGRAPH_START = re.compile(r"<p(?=[\s>])", re.IGNORECASE)
_ZERO_WIDTH = re.compile("[\u200b\u200c\u200d\ufeff]")
_SOFT_HYPHEN = re.compile("\u00ad")
_TAG_DEBRIS = re.compile(r"<br\b[^>]*>|<div\b[^>]*>", re.IGNORECASE)
_DOUBLE_HYPHEN = re.compile(r"--")


def _samples(text: str, pattern: re.Pattern, limit: int = 2) -> list[str]:
    hits = []
    for m in pattern.finditer(text):
        start = max(0, m.start() - 20)
        hits.append(text[start : m.end() + 20].replace("\n", " "))
        if len(hits) >= limit:
            break
    return hits


def sweep_text(text: str) -> list[dict]:
    """The per-book census: one finding dict per defect kind present."""
    findings: list[dict] = []

    def add(kind: str, count: int, samples: list[str] | None = None):
        findings.append({"kind": kind, "count": count, "samples": samples or []})

    # A tag directly abutting a hyphen collapses to nothing rather than
    # a space (#166): "<b>multi</b>-word" must not become "multi -word"
    # and read as a spaced hyphen. Tags in normal prose still become
    # spaces; the re-check below only runs when the spliced form looks
    # flagged AND the original carried inline markup.
    stripped = _HTML_COMMENT.sub(" ", text)
    prose = _HTML_TAG.sub(" ", stripped)
    if _SPACED_HYPHEN_DASH.search(prose) and _HTML_TAG.search(stripped):
        # Re-check with tags removed entirely when the space-spliced form
        # looks flagged and the original carried inline markup, so a tag
        # abutting its hyphen cannot fabricate the finding.
        prose_no_tags = _HTML_TAG.sub("", stripped)
        if not _SPACED_HYPHEN_DASH.search(prose_no_tags):
            prose = prose_no_tags
    if "--" in prose:
        add("double_hyphen", prose.count("--"), _samples(prose, _DOUBLE_HYPHEN))
    spaced = _SPACED_HYPHEN_DASH.findall(prose)
    if spaced:
        add("spaced_hyphen_dash", len(spaced), spaced[:2])
    stars = prose.count("**")
    if stars:
        add("markdown_bold", stars)
    debris = _TAG_DEBRIS.findall(text)
    if debris:
        add("tag_debris", len(debris), debris[:2])
    stripped = text.strip()
    if stripped and not (
        _PARAGRAPH_START.match(stripped) and stripped.lower().endswith("</p>")
    ):
        add("body_shape", 1, [stripped[:60]])
    for kind, pattern in (
        ("soft_hyphen", _SOFT_HYPHEN),
        ("zero_width", _ZERO_WIDTH),
        ("mojibake", _MOJIBAKE),
    ):
        hits = pattern.findall(text)
        if hits:
            add(kind, len(hits), _samples(text, pattern))
    lost_ligatures = _LOST_LIGATURE.findall(prose)
    if lost_ligatures:
        add("lost_ligature", len(lost_ligatures), _samples(prose, _LOST_LIGATURE))
    return findings


def find_duplicates(bodies: dict[int, str]) -> list[list[int]]:
    """Group book ids whose comment bodies are byte-exact identical.

    Singletons are dropped: only real duplicate groups come back, ids in
    scan order within each group.
    """
    by_body: dict[str, list[int]] = defaultdict(list)
    for book_id, text in bodies.items():
        by_body[text].append(book_id)
    return sorted(
        (ids for ids in by_body.values() if len(ids) > 1),
        key=lambda group: group[0],
    )


def scan(context, argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="cquarry plugin run comments_census scan",
        allow_abbrev=False,
        description="Mechanical defect census over Calibre description "
        "(comments) fields: the phase-3 sweep as a standing tool. Read-only.",
    )
    from cquarry.search import ParseException

    scope = ap.add_mutually_exclusive_group()
    scope.add_argument(
        "--id", "--ids", action="append", help="comma-separated book IDs"
    )
    scope.add_argument("--search", help="Calibre search expression")
    ap.add_argument("--format", choices=("text", "json"), default="text")
    ap.add_argument("--json", metavar="FILE", help="also write the machine report")
    ap.add_argument(
        "--quiet", action="store_true", help="summary only, no per-book lines"
    )
    args = ap.parse_args(argv)
    if args.json:
        try:
            path = Path(args.json).expanduser()
            library = context.library_dir.resolve()
            if path.resolve().is_relative_to(library) or (
                path.parent.resolve() / path.name
            ).is_relative_to(library):
                raise ValueError("report destination is inside the library")

            # The host's usability check rides the same probe (#227).
            from cquarry_cli.output import validate_output_file

            validate_output_file(str(path), context.db_path, create_parent=False)
        except (OSError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2

    try:
        if args.search is not None:
            if not args.search.strip():
                raise ValueError("--search must not be blank")
            wanted = context.db.search(args.search)
        elif args.id is not None:
            wanted = {
                int(x) for token in args.id for x in token.split(",") if x.strip()
            }
            if not wanted:
                # An explicitly blank selector refuses (#217); omitting the
                # flag still means the whole library.
                raise ValueError("--id must not be blank")
        else:
            wanted = None
    except (ValueError, ParseException) as exc:
        selector = "--search" if args.search is not None else "--id"
        print(f"ERROR: invalid {selector}: {exc}", file=sys.stderr)
        return 2
    bodies = {
        book_id: body
        for book_id, body in sorted(context.db.get_comments().items())
        if body and (wanted is None or book_id in wanted)
    }

    report = {"scanned": len(bodies), "books": [], "duplicate_groups": []}
    for book_id in sorted(bodies):
        findings = sweep_text(bodies[book_id])
        if findings:
            report["books"].append({"id": book_id, "findings": findings})
    groups = find_duplicates(bodies)
    report["duplicate_groups"] = groups
    report["books_with_findings"] = len(report["books"])
    machine_report = (
        json.dumps(report, indent=2, ensure_ascii=False)
        if args.json or args.format == "json"
        else None
    )
    if args.json:
        try:
            with context.open_output(args.json) as (stream, _):
                print(machine_report, file=stream)
        except (OSError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
    if args.format == "json":
        print(machine_report)
    else:
        if not args.quiet:
            for book in report["books"]:
                for finding in book["findings"]:
                    detail = ""
                    if finding["samples"]:
                        shown = " | ".join(repr(s)[:60] for s in finding["samples"])
                        detail = f" ({shown})"
                    print(
                        f"#{book['id']}: {finding['kind']} x{finding['count']}{detail}"
                    )
            for group in groups:
                ids_str = ", ".join(f"#{i}" for i in group)
                print(f"duplicate_body: identical description on {ids_str}")
        print(
            f"{len(bodies)} description(s) scanned: "
            f"{report['books_with_findings']} with mechanical defects, "
            f"{len(groups)} exact-duplicate group(s)."
        )

    return 1 if (report["books"] or groups) else 0


def register(context):
    return {"scan": scan}
