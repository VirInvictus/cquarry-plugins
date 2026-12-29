"""audit_duplicates_content: find books whose TEXT duplicates another book's.

Title+author grouping (and screen_duplicate.py) only see metadata; this
audit fingerprints what is inside the files, so a re-download filed under
the wrong title, an edition swap, or an omnibus that contains a standalone
book shows up even though every metadata field differs.

Method: a 64-bit simhash over the 3-word shingles of each book's spine
text (one text per book id: the largest text-bearing format) finds
near-duplicate candidates by Hamming distance; a bottom-32 sketch (the
32 shingle hashes with the smallest values) finds containment
candidates, because a subset document shares its whole sketch with the
superset (an omnibus's simhash is NOT close to the standalone's, so
the Hamming gate alone would never see it). Candidates are then
classified exactly, by shingle-set containment:
    near_duplicate     same text under different metadata (re-download)
    omnibus_overlap    the larger book contains the smaller's text
                       (anthologies, "complete works" vs the standalone)

Candidate recall is deliberately wide (>= 2 of 32 shared sketch
elements); the exact containment test decides. Advisory tool, not a
guarantee.

False-positive note, on purpose: legitimate public-domain reissues
(different title/author rows, genuinely the same text) are reported by
charter; that IS the finding for this library's curation. Short documents
(under MIN_SHINGLES shingles, i.e. front-matter-only files) are excluded,
because a simhash over a handful of shingles is noise. Only EPUB/TXT/MD
texts are read (PDF via pdftotext when installed); formats without a text
extractor here are skipped silently rather than guessed at.

Read-only: metadata.db opens mode=ro through cquarry, files are read
in place, nothing is written. Runtime note: fingerprinting is ~1s per
book (full spine texts, per-shingle hashing); a whole-library run is
a hours-scale pass -- scope with --search/--ids for interactive use.
Exit codes:
    0 = no clusters (or none after filtering)
    1 = clusters found (report printed; --quiet lists id pairs only)
    2 = setup error

Usage:
    cquarry plugin run --library METADATA_DB content_duplicates scan
        [--search EXPR | --ids ID[,ID...]] [--threshold N] [--quiet]
        [--format {text,json}]
"""

import argparse
import hashlib
import html
import json
import os
import posixpath
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections import defaultdict
from pathlib import Path
from urllib.parse import unquote

MIN_SHINGLES = 200
DEFAULT_THRESHOLD = 6
_OMNIBUS_CONTAINMENT = 0.80
_NEAR_JACCARD = 0.90

_TAG_RE = re.compile(r"<[^>]+>")
_NON_PROSE_RE = re.compile(
    r"<!--.*?-->|<(script|style)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL
)
_WORD_RE = re.compile(r"[a-z0-9']+")
_READABLE = {"EPUB", "KEPUB", "PDF", "TXT", "TEXT", "MD", "MARKDOWN"}


def _h64(data: bytes) -> int:
    return int.from_bytes(hashlib.md5(data).digest()[:8], "big")


def simhash(text: str) -> tuple[int | None, dict[str, int]]:
    """64-bit simhash over 3-word shingles, plus the per-shingle hashes.

    Returns (None, {}) when the document is too short to fingerprint.
    """
    words = _WORD_RE.findall(text.lower())
    shingles = {" ".join(words[i : i + 3]) for i in range(max(0, len(words) - 2))}
    if len(shingles) < MIN_SHINGLES:
        return None, {}
    v = [0] * 64
    hashes = {sh: _h64(sh.encode("utf-8")) for sh in shingles}
    for sh, h in hashes.items():
        for bit in range(64):
            if h >> bit & 1:
                v[bit] += 1
            else:
                v[bit] -= 1
    fingerprint = 0
    for bit, weight in enumerate(v):
        if weight > 0:
            fingerprint |= 1 << bit
    return fingerprint, hashes


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


_SKETCH_K = 32
_SKETCH_MIN_SHARED = 2


def hamming_candidates(fingerprints, threshold):
    ids = sorted(fingerprints)
    if threshold > 15:
        return {
            (first, second)
            for i, first in enumerate(ids)
            for second in ids[i + 1 :]
            if hamming(fingerprints[first], fingerprints[second]) <= threshold
        }

    # Two fingerprints within the threshold share at least one of these bands.
    # Check exact distance once for each pair that the bands nominate.
    width, extra = divmod(64, threshold + 1)
    bands = []
    offset = 0
    for index in range(threshold + 1):
        bits = width + (index < extra)
        bands.append((offset, (1 << bits) - 1, defaultdict(list)))
        offset += bits

    candidates = set()
    for second in ids:
        fingerprint = fingerprints[second]
        possible = set()
        for shift, mask, buckets in bands:
            bucket = buckets[(fingerprint >> shift) & mask]
            possible.update(bucket)
            bucket.append(second)
        candidates.update(
            (first, second)
            for first in possible
            if hamming(fingerprints[first], fingerprint) <= threshold
        )
    return candidates


def bottom_sketch(shingle_hashes: dict[str, int]) -> frozenset[int]:
    """The _SKETCH_K smallest shingle hashes: a subset document shares
    its whole sketch with any superset."""
    return frozenset(sorted(shingle_hashes.values())[:_SKETCH_K])


def containment_candidates(sketches: dict[int, frozenset[int]]) -> set[tuple[int, int]]:
    """Pairs sharing at least _SKETCH_MIN_SHARED sketch elements."""
    buckets: dict[int, list[int]] = {}
    for bid in sorted(sketches):
        for h in sketches[bid]:
            buckets.setdefault(h, []).append(bid)
    counts: dict[tuple[int, int], int] = {}
    for members in buckets.values():
        if len(members) < 2 or len(members) > 50:
            continue  # a sketch element shared by dozens of books is noise
        members = sorted(members)
        for i, a in enumerate(members):
            for b in members[i + 1 :]:
                counts[(a, b)] = counts.get((a, b), 0) + 1
    return {p for p, n in counts.items() if n >= _SKETCH_MIN_SHARED}


def _epub_members(archive, *, max_package_bytes=None):
    def read_package(name):
        if max_package_bytes is None:
            return ET.fromstring(archive.read(name))
        with archive.open(name) as member:
            raw = member.read(max_package_bytes + 1)
        if len(raw) > max_package_bytes:
            raise ValueError("EPUB package metadata exceeds the comparison limit")
        return ET.fromstring(raw)

    names = set(archive.namelist())
    docs = []
    expected = 0
    try:
        container = read_package("META-INF/container.xml")
        opf_name = next(
            (
                posixpath.normpath(unquote(element.get("full-path")))
                for element in container.iterfind(".//{*}rootfile")
                if element.get("full-path")
            ),
            None,
        )
        if opf_name:
            opf = read_package(opf_name)
            manifest = {
                element.get("id"): element.get("href")
                for element in opf.iterfind(".//{*}item")
                if element.get("id") and element.get("href")
            }
            base = posixpath.dirname(opf_name)
            for element in opf.iterfind(".//{*}itemref"):
                expected += 1
                href = manifest.get(element.get("idref"))
                if href:
                    full = posixpath.normpath(
                        posixpath.join(base, unquote(href.split("#", 1)[0]))
                    )
                    if full in names:
                        docs.append(full)
    except KeyError, ET.ParseError:
        docs = []
    if docs:
        return docs, len(docs) == expected
    # Include XML content documents while excluding packaging files.
    return sorted(
        name
        for name in names
        if name.lower().endswith((".xhtml", ".html", ".htm"))
        or (name.lower().endswith(".xml") and not name.lower().startswith("meta-inf/"))
    ), False


def epub_text(path: Path) -> str:
    """Spine-ordered text from an EPUB; all html entries as a fallback."""
    with zipfile.ZipFile(path) as archive:
        docs, _ = _epub_members(archive)
        parts = []
        for name in docs:
            try:
                raw = archive.read(name).decode("utf-8", "replace")
            except KeyError:
                continue
            parts.append(html.unescape(_TAG_RE.sub(" ", _NON_PROSE_RE.sub(" ", raw))))
    return " ".join(parts)


def pdf_text(path: Path) -> str | None:
    """Text via poppler's pdftotext; None when it is not installed."""
    try:
        out = subprocess.run(
            ["pdftotext", "-q", str(path), "-"],
            capture_output=True,
            timeout=120,
            check=True,
        )
    except OSError, subprocess.SubprocessError:
        return None
    return out.stdout.decode("utf-8", "replace")


def book_text(path: Path, fmt: str) -> str | None:
    if fmt in ("EPUB", "KEPUB"):
        try:
            return epub_text(path)
        except zipfile.BadZipFile, OSError, EOFError, RuntimeError, zlib.error:
            return None
    if fmt == "PDF":
        return pdf_text(path)
    if fmt in ("TXT", "TEXT", "MD", "MARKDOWN"):
        try:
            return path.read_text("utf-8", errors="replace")
        except OSError:
            return None
    return None


def collect_books(db, id_filter: set[int] | None = None):
    """Choose the largest supported file per book using one bulk format lookup."""
    titles = {
        book["id"]: book["title"] or ""
        for book in db.get_all_books()
        if id_filter is None or book["id"] in id_filter
    }
    best: dict[int, tuple[int, Path, str]] = {}
    for raw_path, book_id in sorted(db.format_path_index().items()):
        if book_id not in titles:
            continue
        path = Path(raw_path)
        fmt = path.suffix[1:].upper()
        if fmt not in _READABLE:
            continue
        try:
            size = path.stat().st_size
        except OSError:
            size = -1
        if book_id not in best or size > best[book_id][0]:
            best[book_id] = size, path, fmt
    return {
        book_id: (titles[book_id], path, fmt)
        for book_id, (_size, path, fmt) in best.items()
    }


def scan(context, argv: list[str]) -> int:
    from cquarry.search import ParseException

    parser = argparse.ArgumentParser(
        prog="cquarry plugin run content_duplicates scan",
        allow_abbrev=False,
        description="Find books whose content duplicates another book's.",
    )
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--search",
        default=None,
        metavar="EXPR",
        help="fingerprint only the books matching a Calibre search expression",
    )
    scope.add_argument(
        "--ids",
        "--id",
        action="append",
        default=None,
        metavar="ID[,ID...]",
        help="fingerprint only these ids",
    )
    parser.add_argument(
        "--threshold",
        type=int,
        default=DEFAULT_THRESHOLD,
        help=f"max simhash Hamming distance for a candidate pair "
        f"(default: {DEFAULT_THRESHOLD})",
    )
    parser.add_argument("--quiet", action="store_true", help="print only the id pairs")
    parser.add_argument(
        "--format", choices=("text", "json"), default="text", dest="fmt"
    )
    parser.add_argument(
        "--json", type=Path, metavar="FILE", help="also write the JSON report"
    )
    args = parser.parse_args(argv)
    if not 0 <= args.threshold <= 64:
        print("ERROR: --threshold must be between 0 and 64", file=sys.stderr)
        return 2
    if args.json:
        try:
            path = args.json.expanduser()
            resolved = path.resolve()
            library = context.library_dir.resolve()
            if any(
                target.is_relative_to(library)
                for target in (resolved, path.parent.resolve() / path.name)
            ):
                raise ValueError("report destination is inside the library")
            if resolved.is_dir():
                raise ValueError(f"report destination is a directory: {resolved}")
            if resolved.exists() and not resolved.is_file():
                pass  # a device is written through directly
            else:
                ancestor = resolved.parent
                while not ancestor.exists():
                    ancestor = ancestor.parent
                if not ancestor.is_dir():
                    raise ValueError(
                        f"the report destination sits under a non-directory: {ancestor}"
                    )
                if not os.access(ancestor, os.W_OK):
                    raise ValueError(
                        f"the report destination's directory is not writable: {ancestor}"
                    )

        except (OSError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2

    id_filter: set[int] | None = None
    try:
        if args.ids is not None:
            id_filter = {
                int(part)
                for token in args.ids
                for part in token.split(",")
                if part.strip()
            }
            if not id_filter:
                raise ValueError("name at least one book ID")
        elif args.search is not None:
            if not args.search.strip():
                raise ValueError("search may not be blank")
            id_filter = set(context.db.search(args.search))
    except (ValueError, ParseException) as exc:
        flag = "--search" if args.search is not None else "--ids"
        print(f"ERROR: invalid {flag}: {exc}", file=sys.stderr)
        return 2

    books = collect_books(context.db, id_filter)
    # The scan pass holds only the compact per-book state (#94): the
    # full shingle dict for every book at once was O(total library
    # words) of RAM -- tens of gigabytes on a large library, for state
    # only the candidate pairs ever read. Candidates re-extract their
    # own texts for the exact verification.
    fingerprints: dict[int, int] = {}
    sketches: dict[int, frozenset[int]] = {}
    skipped = 0
    for bid, (_title, fpath, fmt) in sorted(books.items()):
        if not fpath.exists():
            skipped += 1
            continue
        text = book_text(fpath, fmt)
        if text is None:
            skipped += 1
            continue
        fingerprint, shingles = simhash(text)
        del text
        if fingerprint is None:
            skipped += 1
            continue
        sketches[bid] = bottom_sketch(shingles)
        del shingles
        fingerprints[bid] = fingerprint

    candidates = containment_candidates(sketches)
    candidates.update(hamming_candidates(fingerprints, args.threshold))
    clusters: list[dict] = []
    # Exact verification re-extracts ONLY the candidate books' shingle
    # sets (#94), identical clusters and scores to the old shape.
    shingle_sets: dict[int, set[str]] = {}
    for bid in sorted({x for pair in candidates for x in pair}):
        entry = books.get(bid)
        if entry is None:
            continue
        fpath, fmt = entry[1], entry[2]
        if not fpath.exists():
            continue
        text = book_text(fpath, fmt)
        if text is None:
            continue
        _fp, shingles = simhash(text)
        shingle_sets[bid] = set(shingles)
    for a, b in sorted(candidates):
        sa = shingle_sets.get(a)
        sb = shingle_sets.get(b)
        if not sa or not sb:
            continue
        distance = hamming(fingerprints[a], fingerprints[b])
        inter = len(sa & sb)
        union = len(sa | sb)
        jaccard = inter / union if union else 0.0
        containment = inter / min(len(sa), len(sb)) if sa and sb else 0.0
        if jaccard >= _NEAR_JACCARD:
            cls = "near_duplicate"
        elif containment >= _OMNIBUS_CONTAINMENT:
            cls = "omnibus_overlap"
        else:
            continue
        clusters.append(
            {
                "a": a,
                "b": b,
                "class": cls,
                "hamming": distance,
                "jaccard": round(jaccard, 3),
                "containment": round(containment, 3),
            }
        )

    if args.fmt == "json" or args.json:
        report = json.dumps(
            {
                "clusters": clusters,
                "scanned": len(fingerprints),
                "skipped": skipped,
            },
            indent=2,
        )
        if args.json:
            try:
                with context.open_output(args.json) as (stream, _):
                    print(report, file=stream)
            except (OSError, ValueError) as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return 2
        if args.fmt == "json":
            print(report)
            return 1 if clusters else 0

    if args.quiet:
        for cluster in clusters:
            print(f"{cluster['a']},{cluster['b']}")
        return int(bool(clusters))

    if not clusters:
        print(
            f"No content duplicates among {len(fingerprints)} fingerprinted "
            f"books ({skipped} skipped: missing files, unreadable or too "
            "short to fingerprint)."
        )
        return 0

    titles = {bid: books[bid][0] for bid in books}
    print(
        f"{len(clusters)} content-duplicate cluster(s) among "
        f"{len(fingerprints)} fingerprinted books ({skipped} skipped):\n"
    )
    for c in clusters:
        a, b = c["a"], c["b"]
        print(
            f"  #{a} {titles.get(a, '?')}  <->  #{b} {titles.get(b, '?')}  "
            f"[{c['class']} d={c['hamming']} j={c['jaccard']} "
            f"contain={c['containment']}]"
        )
        if c["class"] == "omnibus_overlap":
            print(
                "    containment: the larger book carries the smaller's "
                "text (omnibus/anthology vs standalone, or a partial "
                "re-download)."
            )
        else:
            print(
                "    same text under different metadata (a re-download "
                "or a public-domain reissue; for this library the "
                "reissue IS the finding)."
            )
    return 1


def register(context):
    from .compare import compare

    return {"scan": scan, "compare": compare}
