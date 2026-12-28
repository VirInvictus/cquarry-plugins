"""verify_formats: whole-library structural format verification and an
incremental SHA-256 bitrot baseline (#121, Option A).

Two read-only verbs over one plugin:

* ``scan`` walks every scoped catalogued file and reports what pattern
  sweeps miss: missing and zero-byte files, catalogued-size mismatches,
  corrupt ZIP members (EPUB/CBZ deflate CRC), missing EPUB
  container/OPF, wrong magic bytes (PDF, MOBI/AZW3, DJVU), and --
  behind --deep/--epubcheck -- the external validators (pdfinfo,
  epubcheck) when they happen to be on PATH. An unavailable validator
  is recorded as skipped-with-reason, never as a defect.
* ``baseline`` maintains a per-library SHA-256 manifest in the plugin
  cache (``context.cache_dir()``, keyed by ``context.library_key()`` --
  never inside the library, never metadata.db). Without --update it
  compares: a file whose size AND mtime still match the baseline is
  UNCHANGED (not rehashed unless --verify-hashes, which is the bitrot
  sweep: same size, same mtime, different bytes is the smoking gun); a
  size/mtime drift is CHANGED; a file the baseline never saw is NEW; a
  baseline entry whose file is gone is MISSING. With --update it
  rehashes every scoped file, reports the diff (added/removed/changed
  counts), and rewrites the manifest -- the diff is the report, never
  silent, because a baseline that updates blindly blesses corruption
  (#132's reconciliation builds on this manifest).

Read-only against metadata.db; the only write is the manifest (and an
explicit --json report outside the library through the host's guarded
output). Stdlib only; zero network.

Exit codes: 0 clean, 1 when anomalies exist (scan: any defect;
baseline: any BITROT or MISSING -- CHANGED and NEW are recorded
evolution, not anomalies), 2 for usage and setup problems. A per-book
failure never stops the sweep.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

MANIFEST_SCHEMA_VERSION = 1
_CHUNK = 1 << 20

# The structural vocabulary per format family. Formats outside these
# families get the existence/size checks only: their structure is
# unknown here, and unknown is never a defect.
_ZIP_FORMATS = {"EPUB", "CBZ"}
_PDF_FORMATS = {"PDF"}
_PALM_FORMATS = {"MOBI", "AZW3", "AZW"}
_DJVU_FORMATS = {"DJVU", "DJV"}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _scoped_books(context, ids=None, search=None):
    """The scoped book rows, or (None, reason) when the scope is bad."""
    del search  # the search seam lands with the reconcile slice (#132)
    books = {book["id"]: book for book in context.db.get_all_books()}
    if ids:
        wanted = {int(x) for x in str(ids).split(",") if x.strip().isdigit()}
        missing = wanted - set(books)
        if missing:
            return None, f"book id(s) not in this library: {sorted(missing)}"
        return [books[i] for i in sorted(wanted)], None
    return sorted(books.values(), key=lambda b: b["id"]), None


def _scoped_formats(detail: dict, fmt_filter: str | None) -> dict:
    formats = {}
    wanted = (
        {x.strip().upper() for x in str(fmt_filter).split(",") if x.strip()}
        if fmt_filter
        else None
    )
    for fmt, info in detail.items():
        if wanted is not None and fmt.upper() not in wanted:
            continue
        formats[fmt] = info
    return formats


def _check_zip(path: Path) -> str | None:
    """The archive CRC sweep plus EPUB's container/OPF requirement."""
    import zlib
    import zipfile

    try:
        with zipfile.ZipFile(path) as archive:
            bad = archive.testzip()
            if bad is not None:
                return f"corrupt archive member: {bad}"
            if path.suffix.upper() == ".EPUB" or path.name.lower().endswith(".epub"):
                names = set(archive.namelist())
                if "META-INF/container.xml" not in names:
                    return "no META-INF/container.xml"
    except zipfile.BadZipFile, zlib.error:
        return "not a readable ZIP container"
    except OSError as exc:
        return f"unreadable ({type(exc).__name__})"
    return None


def _check_epub_structure(path: Path) -> str | None:
    """The container names the OPF; a container without a resolvable
    rootfile is a broken EPUB even when the CRC passes."""
    import zipfile
    import xml.etree.ElementTree as ET

    try:
        with zipfile.ZipFile(path) as archive:
            container = ET.fromstring(archive.read("META-INF/container.xml"))
            rootfile = container.find(".//{*}rootfile")
            opf_path = rootfile.get("full-path") if rootfile is not None else None
            if not opf_path:
                return "container names no rootfile OPF"
            names = set(archive.namelist())
            if opf_path not in names:
                return f"the container's OPF is missing from the archive: {opf_path}"
    except (zipfile.BadZipFile, KeyError, ET.ParseError) as exc:
        return f"container unreadable ({type(exc).__name__})"
    return None


def _check_magic(path: Path, fmt: str) -> str | None:
    try:
        with path.open("rb") as f:
            head = f.read(68)
            f.seek(-32, 2)
            tail = f.read(32)
    except OSError as exc:
        return f"unreadable ({type(exc).__name__})"
    if fmt in _PDF_FORMATS:
        if not head.startswith(b"%PDF-"):
            return "no %PDF- magic"
        if b"%%EOF" not in tail:
            return "no %%EOF trailer"
    elif fmt in _PALM_FORMATS:
        if head[60:68] != b"BOOKMOBI":
            return "no PalmDB BOOKMOBI header"
    elif fmt in _DJVU_FORMATS:
        if head[:8] != b"AT&TFORM":
            return "no AT&TFORM magic"
    return None


def _external_validator(command: list[str], label: str, path: Path):
    """Run one external validator; (defect|None, skipped|None)."""
    binary = shutil.which(command[0])
    if binary is None:
        return None, f"{label} not on PATH"
    try:
        proc = subprocess.run(
            [binary, *command[1:], str(path)],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"{label} failed to run ({type(exc).__name__})"
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        return (
            f"{label} rejected the file: {tail[-1][:160] if tail else proc.returncode}",
            None,
        )
    return None, None


def scan(context, argv: list[str]) -> int:
    try:
        return _scan(context, argv)
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


def _scan(context, argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="cquarry plugin run verify_formats scan",
        allow_abbrev=False,
        description="Structural verification of catalogued formats.",
    )
    ap.add_argument("--ids", default=None)
    ap.add_argument("--search", default=None)
    ap.add_argument("--formats", default=None)
    ap.add_argument("--deep", action="store_true")
    ap.add_argument("--epubcheck", action="store_true")
    ap.add_argument("--format", choices=("text", "json"), default=None)
    ap.add_argument("--json", default=None)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    if args.search:
        raise ValueError(
            "--search scoping lands with the reconcile slice; use --ids for now"
        )

    books, reason = _scoped_books(context, args.ids, args.search)
    if books is None:
        raise ValueError(reason)

    defects: list[dict] = []
    skipped: list[str] = []
    scanned = 0
    for book in books:
        book_id = book["id"]
        detail = context.db.get_formats(book_id)
        for fmt, info in _scoped_formats(detail, args.formats).items():
            path = info.get("path")
            if not path:
                continue
            path = Path(path)
            scanned += 1
            row_base = {"book_id": book_id, "format": fmt, "path": str(path)}
            if not path.is_file():
                defects.append(
                    row_base | {"check": "MISSING", "detail": "no file on disk"}
                )
                continue
            size = path.stat().st_size
            if size == 0:
                defects.append(
                    row_base | {"check": "EMPTY", "detail": "zero-byte file"}
                )
                continue
            stored = info.get("size_bytes")
            if stored is not None and int(stored) != size:
                defects.append(
                    row_base
                    | {
                        "check": "SIZE-MISMATCH",
                        "detail": f"catalogued {stored} bytes, disk holds {size}",
                    }
                )
            fmt_upper = fmt.upper()
            if fmt_upper in _ZIP_FORMATS:
                problem = _check_zip(path)
                if problem:
                    defects.append(row_base | {"check": "ZIP-CRC", "detail": problem})
                if fmt_upper == "EPUB":
                    problem = _check_epub_structure(path)
                    if problem:
                        defects.append(
                            row_base | {"check": "EPUB-CONTAINER", "detail": problem}
                        )
                    if args.epubcheck:
                        problem, skip = _external_validator(
                            ["epubcheck", "-quiet"], "epubcheck", path
                        )
                        if problem:
                            defects.append(
                                row_base | {"check": "EPUBCHECK", "detail": problem}
                            )
                        elif skip:
                            skipped.append(skip)
            elif fmt_upper in _PDF_FORMATS | _PALM_FORMATS | _DJVU_FORMATS:
                problem = _check_magic(path, fmt_upper)
                if problem:
                    defects.append(row_base | {"check": "MAGIC", "detail": problem})
                if args.deep and fmt_upper in _PDF_FORMATS:
                    problem, skip = _external_validator(["pdfinfo"], "pdfinfo", path)
                    if problem:
                        defects.append(
                            row_base | {"check": "PDFINFO", "detail": problem}
                        )
                    elif skip:
                        skipped.append(skip)

    defect_books = {d["book_id"] for d in defects}
    # #121's contract: exit 1 when any defect exists, never a count
    exit_code = 1 if defect_books else 0
    payload = {
        "tool": "cquarry-plugins",
        "plugin": "verify_formats",
        "verb": "scan",
        "books_scoped": len(books),
        "files_scanned": scanned,
        "defect_count": len(defects),
        "defect_books": len(defect_books),
        "defects": defects,
        "validators_skipped": skipped,
        "notes": [
            "an unavailable external validator is recorded as skipped, never a defect",
            "structural checks cover ZIP/PDF/PalmDB/DjVu families; other formats "
            "get existence and size checks only",
        ],
    }
    return _emit(context, payload, args, exit_code)


def baseline(context, argv: list[str]) -> int:
    try:
        return _baseline(context, argv)
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


def _manifest_path(context) -> Path:
    return context.cache_dir() / f"integrity-{context.library_key()}.json"


def _load_manifest(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError, OSError:
        return {}
    if not isinstance(data, dict) or (
        data.get("manifest_schema_version") != MANIFEST_SCHEMA_VERSION
    ):
        return {}
    return data


def _baseline(context, argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="cquarry plugin run verify_formats baseline",
        allow_abbrev=False,
        description="The per-library SHA-256 bitrot baseline.",
    )
    ap.add_argument("--update", action="store_true")
    ap.add_argument("--verify-hashes", action="store_true")
    ap.add_argument("--ids", default=None)
    ap.add_argument("--search", default=None)
    ap.add_argument("--formats", default=None)
    ap.add_argument("--format", choices=("text", "json"), default=None)
    ap.add_argument("--json", default=None)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    if args.search:
        raise ValueError(
            "--search scoping lands with the reconcile slice; use --ids for now"
        )

    books, reason = _scoped_books(context, args.ids, args.search)
    if books is None:
        raise ValueError(reason)

    manifest_path = _manifest_path(context)
    manifest = _load_manifest(manifest_path)
    prior = manifest.get("entries") or {}

    entries: dict[str, dict] = {}
    rows: list[dict] = []
    counts = {
        "unchanged": 0,
        "not_rehashed": 0,
        "bitrot": 0,
        "changed": 0,
        "new": 0,
        "missing": 0,
    }
    now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())

    for book in books:
        book_id = book["id"]
        detail = context.db.get_formats(book_id)
        for fmt, info in _scoped_formats(detail, args.formats).items():
            path = info.get("path")
            if not path:
                continue
            path = Path(path)
            key = f"{book_id}:{fmt.upper()}"
            if not path.is_file():
                counts["missing"] += 1
                rows.append(
                    {
                        "book_id": book_id,
                        "format": fmt,
                        "status": "MISSING",
                        "detail": "no file on disk",
                    }
                )
                continue
            size = path.stat().st_size
            mtime_ns = path.stat().st_mtime_ns
            entry = prior.get(key)
            matches_stat = (
                entry is not None
                and entry.get("size") == size
                and entry.get("mtime_ns") == mtime_ns
            )
            rehash = (
                args.update or args.verify_hashes or entry is None or not matches_stat
            )
            if rehash:
                digest = _sha256_file(path)
            else:
                digest = entry.get("sha256")
            entries[key] = {
                "size": size,
                "mtime_ns": mtime_ns,
                "sha256": digest,
                "recorded": now,
            }

            if entry is None:
                counts["new"] += 1
                rows.append(
                    {
                        "book_id": book_id,
                        "format": fmt,
                        "status": "NEW",
                        "sha256": digest,
                    }
                )
            elif matches_stat and digest != entry.get("sha256"):
                counts["bitrot"] += 1
                rows.append(
                    {
                        "book_id": book_id,
                        "format": fmt,
                        "status": "BITROT",
                        "detail": "size and mtime match the baseline but the bytes differ",
                        "baseline_sha256": entry.get("sha256"),
                        "sha256": digest,
                    }
                )
            elif matches_stat and not (args.verify_hashes or args.update):
                counts["not_rehashed"] += 1
                rows.append({"book_id": book_id, "format": fmt, "status": "UNCHANGED"})
            elif matches_stat:
                counts["unchanged"] += 1
                rows.append(
                    {
                        "book_id": book_id,
                        "format": fmt,
                        "status": "UNCHANGED",
                        "sha256": digest,
                    }
                )
            else:
                counts["changed"] += 1
                rows.append(
                    {
                        "book_id": book_id,
                        "format": fmt,
                        "status": "CHANGED",
                        "detail": "size or mtime drifted from the baseline",
                        "baseline_sha256": entry.get("sha256"),
                        "sha256": digest,
                    }
                )

    removed = sorted(set(prior) - set(entries))
    counts["removed_from_scope"] = len(removed)

    anomalies = counts["bitrot"] + counts["missing"]
    if args.update:
        manifest = {
            "manifest_schema_version": MANIFEST_SCHEMA_VERSION,
            "library_key": context.library_key(),
            "created": manifest.get("created") or now,
            "updated": now,
            "entries": entries,
        }
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = manifest_path.with_name(manifest_path.name + f".tmp-{time.time_ns()}")
        tmp.write_text(json.dumps(manifest, sort_keys=True, indent=1), encoding="utf-8")
        tmp.replace(manifest_path)

    payload = {
        "tool": "cquarry-plugins",
        "plugin": "verify_formats",
        "verb": "baseline",
        "manifest_path": str(manifest_path),
        "manifest_exists_before": bool(prior),
        "counts": counts,
        "removed_from_scope": removed,
        "rows": rows,
        "updated_manifest": bool(args.update),
        "notes": [
            "BITROT: same size, same mtime, different bytes -- the silent "
            "corruption signature; MISSING: the baseline's file is gone",
            "CHANGED and NEW are recorded evolution, not anomalies; an update "
            "reports the diff it wrote and never blesses silently",
            "UNCHANGED rows without --verify-hashes were not rehashed (recorded "
            "coverage, not a clean bill)",
        ],
    }
    exit_code = 1 if anomalies else 0
    return _emit(context, payload, args, exit_code)


def _emit(context, payload: dict, args, exit_code: int) -> int:
    text_mode = (args.format or "text") == "text" and not args.json
    if args.json:
        target = Path(args.json).expanduser()
        resolved = _validate_report_path(context, target)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        resolved.write_text(
            json.dumps(payload, sort_keys=True, indent=1), encoding="utf-8"
        )
    if text_mode and not args.quiet:
        _print_text(payload)
    elif not args.quiet:
        counts = payload.get("counts")
        if counts is not None:
            print(
                f"baseline: {counts['bitrot']} bitrot, {counts['missing']} missing, "
                f"{counts['changed']} changed, {counts['new']} new, "
                f"{counts['unchanged']} unchanged "
                f"({counts['not_rehashed']} not rehashed)"
            )
        else:
            print(
                f"scan: {payload['defect_count']} defect(s) across "
                f"{payload['defect_books']} book(s) "
                f"({payload['files_scanned']} file(s) scanned)"
            )
    return exit_code


def _print_text(payload: dict) -> None:
    if payload["verb"] == "scan":
        print(
            f"scan: {payload['defect_count']} defect(s) across "
            f"{payload['defect_books']} book(s) "
            f"({payload['files_scanned']} file(s) scanned)"
        )
        for defect in payload["defects"]:
            print(
                f"  #{defect['book_id']:<6} {defect['format']:<5} "
                f"{defect['check']:<14} {defect['detail']}"
            )
        for skip in payload["validators_skipped"]:
            print(f"  skipped: {skip}")
        return
    counts = payload["counts"]
    print(
        f"baseline: {counts['bitrot']} bitrot, {counts['missing']} missing, "
        f"{counts['changed']} changed, {counts['new']} new, "
        f"{counts['unchanged']} unchanged ({counts['not_rehashed']} not rehashed)"
    )
    for row in payload["rows"]:
        if row["status"] in ("UNCHANGED",):
            continue
        line = f"  #{row['book_id']:<6} {row['format']:<5} {row['status']}"
        if row.get("detail"):
            line += f" {row['detail']}"
        print(line)


def _validate_report_path(context, path: Path) -> Path:
    path = path.expanduser()
    resolved = path.resolve()
    library = context.library_dir.resolve()
    if resolved.is_relative_to(library):
        raise ValueError(f"report destination is inside the library: {path}")
    return resolved


def register(context):
    return {"scan": scan, "baseline": baseline}
