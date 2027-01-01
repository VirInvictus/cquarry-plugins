"""verify_formats: whole-library structural format verification and an
incremental SHA-256 bitrot baseline (#121, Option A).

Three read-only verbs over one plugin:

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
  (#132's reconciliation builds on this manifest). A BITROT, MISSING or
  unreadable file keeps its trusted digest.

* ``reconcile`` compares declared replica copies with that manifest and,
  for files the user names, writes a restoration request (#132).

Each verb records its progress in the plugin cache, and --resume continues
an interrupted pass from there.

Read-only against the library. The only writes are the manifest and progress
in the plugin cache, and the explicit --json and --restore-request files
outside the library. Stdlib only; zero network.

Exit codes: 0 clean, 1 when anomalies exist (scan: any defect;
baseline: any BITROT or MISSING -- CHANGED and NEW are recorded
evolution, not anomalies), 2 for usage and setup problems. A per-book
failure never stops the sweep.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import posixpath
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import unquote

from .checkpoint import Checkpoint
from .restore import build_items, parse_selections, write_request

MANIFEST_SCHEMA_VERSION = 1

# The structural vocabulary per format family. Formats outside these
# families get the existence/size checks only: their structure is
# unknown here, and unknown is never a defect.
_CONTAINER_LIMIT = 4 * 1024 * 1024

_ZIP_FORMATS = {"EPUB", "CBZ"}
_PDF_FORMATS = {"PDF"}
_PALM_FORMATS = {"MOBI", "AZW3", "AZW"}
_DJVU_FORMATS = {"DJVU", "DJV"}


@contextlib.contextmanager
def _checkpoint(context, verb: str, args, **options):
    """This pass's progress file: kept when the pass stops early."""
    progress = Checkpoint(context, verb, resume=args.resume, options=options)
    try:
        yield progress
    except BaseException as exc:
        progress.close(finished=False)
        if isinstance(exc, KeyboardInterrupt):
            print(
                "Stopped before the end. Add --resume to the same command to "
                "continue from here.",
                file=sys.stderr,
            )
        raise
    progress.close(finished=True)


def _scoped_books(context, ids=None, search=None):
    """The scoped book rows, or (None, reason) when the scope is bad."""
    from cquarry.search import ParseException

    books = {book["id"]: book for book in context.db.get_all_books()}
    if search is not None:
        if not search.strip():
            return None, "--search may not be blank"
        try:
            matched = set(context.db.search(search))
        except ParseException as exc:
            return None, f"invalid --search: {exc}"
        return [books[i] for i in sorted(matched & books.keys())], None
    if ids is not None:
        try:
            wanted = {int(x) for x in ",".join(ids).split(",") if x.strip()}
        except ValueError as exc:
            return None, f"invalid --ids: {exc}"
        if not wanted:
            return None, "--ids may not be blank"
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


def _check_zip(path: Path) -> list[tuple[str, str]]:
    """The archive CRC sweep plus, for an EPUB, the container/OPF check
    over the same single open (#224). Each defect keeps its report label:
    ZIP-CRC for the members, EPUB-CONTAINER for the container."""
    import zlib
    import zipfile
    import xml.etree.ElementTree as ET

    defects: list[tuple[str, str]] = []
    is_epub = path.suffix.upper() == ".EPUB" or path.name.lower().endswith(".epub")
    try:
        with zipfile.ZipFile(path) as archive:
            bad = archive.testzip()
            if bad is not None:
                defects.append(("ZIP-CRC", f"corrupt archive member: {bad}"))
            if not is_epub:
                return defects
            if "META-INF/container.xml" not in set(archive.namelist()):
                defects.append(("EPUB-CONTAINER", "no META-INF/container.xml"))
                return defects
            # The container names the OPF; a container without a resolvable
            # rootfile is a broken EPUB even when the CRC passes.
            info = archive.getinfo("META-INF/container.xml")
            if info.file_size > _CONTAINER_LIMIT:
                defects.append(
                    ("EPUB-CONTAINER", "the container declaration is implausibly large")
                )
                return defects
            container = ET.fromstring(archive.read(info))
            rootfile = container.find(".//{*}rootfile")
            if rootfile is None or not rootfile.get("full-path"):
                defects.append(("EPUB-CONTAINER", "container names no rootfile OPF"))
                return defects
            # Percent escapes and dot segments are valid in the declaration;
            # the archive lookup wants the member name (#218).
            opf_path = posixpath.normpath(unquote(rootfile.get("full-path")))
            if opf_path not in set(archive.namelist()):
                defects.append(
                    (
                        "EPUB-CONTAINER",
                        f"the container's OPF is missing from the archive: {opf_path}",
                    )
                )
                return defects
    except zipfile.BadZipFile, zlib.error:
        defects.append(("ZIP-CRC", "not a readable ZIP container"))
        return defects
    # zipfile raises RuntimeError for a password and NotImplementedError for
    # an unknown compression method.
    except (OSError, EOFError, RuntimeError, ET.ParseError, KeyError) as exc:
        check = "EPUB-CONTAINER" if is_epub else "ZIP-CRC"
        defects.append((check, f"unreadable ({type(exc).__name__})"))
        return defects
    return defects


def _check_magic(path: Path, fmt: str) -> str | None:
    try:
        with path.open("rb") as f:
            head = f.read(68)
            # A file smaller than the tail window still gets a real magic
            # verdict, not a seek error (#212).
            f.seek(max(0, os.fstat(f.fileno()).st_size - 32))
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
        # Both streams carry fragments; the last nonempty line from either
        # names the real rejection (#224).
        lines = [
            line
            for line in (
                *proc.stderr.strip().splitlines(),
                *proc.stdout.strip().splitlines(),
            )
            if line.strip()
        ]
        tail = lines
        return (
            f"{label} rejected the file: {tail[-1][:160] if tail else proc.returncode}",
            None,
        )
    return None, None


def _check_content(path: Path, fmt: str, args) -> dict:
    """Every check that reads the file, as one result a pass can remember."""
    defects: list[dict] = []
    skipped: list[str] = []

    def note(check, problem, skip=None):
        if problem:
            defects.append({"check": check, "detail": problem})
        elif skip:
            skipped.append(skip)

    fmt = fmt.upper()
    if fmt in _ZIP_FORMATS:
        for check, problem in _check_zip(path):
            note(check, problem)
        if fmt == "EPUB":
            if args.epubcheck:
                command = ["epubcheck", "-quiet"]
                note("EPUBCHECK", *_external_validator(command, "epubcheck", path))
    elif fmt in _PDF_FORMATS | _PALM_FORMATS | _DJVU_FORMATS:
        note("MAGIC", _check_magic(path, fmt))
        if args.deep and fmt in _PDF_FORMATS:
            note("PDFINFO", *_external_validator(["pdfinfo"], "pdfinfo", path))
    return {"defects": defects, "skipped": skipped}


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
    scope = ap.add_mutually_exclusive_group()
    scope.add_argument("--ids", "--id", action="append", default=None)
    scope.add_argument("--search", default=None, help="Calibre search expression")
    ap.add_argument("--formats", default=None)
    ap.add_argument("--deep", action="store_true")
    ap.add_argument("--epubcheck", action="store_true")
    ap.add_argument("--format", choices=("text", "json"), default="text")
    ap.add_argument("--json", default=None)
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument(
        "--resume", action="store_true", help="continue an interrupted pass"
    )
    args = ap.parse_args(argv)
    _check_report_path(context, args.json)
    books, reason = _scoped_books(context, args.ids, args.search)
    if books is None:
        raise ValueError(reason)
    options = {"deep": args.deep, "epubcheck": args.epubcheck}
    with _checkpoint(context, "scan", args, **options) as progress:
        return _scan_books(context, args, books, progress)


def _scan_books(context, args, books, progress) -> int:
    defects: list[dict] = []
    skipped: list[str] = []
    scanned = 0
    for book in books:
        book_id = book["id"]
        try:
            detail = context.db.get_formats(book_id)
        except ValueError as exc:
            # One damaged catalogue row never stops the sweep (#210).
            defects.append(
                {
                    "book_id": book_id,
                    "format": "",
                    "path": "",
                    "check": "CATALOGUE",
                    "detail": f"catalogue row unreadable ({type(exc).__name__})",
                }
            )
            continue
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
            try:
                size = path.stat().st_size
            except OSError:
                # A file unlinked between the two reads is missing, not a
                # whole-sweep crash (#224).
                defects.append(
                    row_base | {"check": "MISSING", "detail": "no file on disk"}
                )
                continue
            if size == 0:
                defects.append(
                    row_base | {"check": "EMPTY", "detail": "zero-byte file"}
                )
                continue
            stored = info.get("size_bytes")
            if stored is not None and stored != size:
                # A damaged row can hold text or a blob here (#241).
                detail = (
                    f"catalogued {stored} bytes, disk holds {size}"
                    if isinstance(stored, (int, float))
                    else f"catalogued size {stored!r} is not a number, "
                    f"disk holds {size} bytes"
                )
                defects.append(row_base | {"check": "SIZE-MISMATCH", "detail": detail})
            try:
                found = progress.get(path, lambda p, f=fmt: _check_content(p, f, args))
            except OSError:
                # The file vanished mid-read; that is this book's defect,
                # never a whole-sweep crash (#224).
                defects.append(
                    row_base | {"check": "MISSING", "detail": "no file on disk"}
                )
                continue
            defects += [row_base | defect for defect in found["defects"]]
            # A missing validator is reported once, not once per book (#224).
            skipped += [s for s in found["skipped"] if s not in skipped]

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
        "progress": progress.report(),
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
    """A missing manifest is the honest empty state; a damaged one is a
    refused state, never silently treated as empty (#212)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"the baseline manifest at {path} is corrupt ({exc}); delete it "
            "deliberately or repair it before any baseline is trusted again"
        ) from exc
    if not isinstance(data, dict):
        raise ValueError(f"the baseline manifest at {path} is not a JSON object")
    version = data.get("manifest_schema_version")
    if version != MANIFEST_SCHEMA_VERSION:
        raise ValueError(
            f"the baseline manifest at {path} declares schema version "
            f"{version!r}, not {MANIFEST_SCHEMA_VERSION}"
        )
    entries = data.get("entries")
    if not isinstance(entries, dict):
        raise ValueError(f"the baseline manifest at {path} has no entries mapping")
    for key, entry in entries.items():
        if not isinstance(entry, dict):
            raise ValueError(
                f"the baseline manifest at {path} holds a non-mapping entry for {key!r}"
            )
    return data


def _baseline(context, argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="cquarry plugin run verify_formats baseline",
        allow_abbrev=False,
        description="The per-library SHA-256 bitrot baseline.",
    )
    ap.add_argument("--update", action="store_true")
    ap.add_argument("--verify-hashes", action="store_true")
    scope = ap.add_mutually_exclusive_group()
    scope.add_argument("--ids", "--id", action="append", default=None)
    scope.add_argument("--search", default=None, help="Calibre search expression")
    ap.add_argument("--formats", default=None)
    ap.add_argument("--format", choices=("text", "json"), default="text")
    ap.add_argument("--json", default=None)
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument(
        "--resume", action="store_true", help="continue an interrupted pass"
    )
    args = ap.parse_args(argv)
    _check_report_path(context, args.json)
    books, reason = _scoped_books(context, args.ids, args.search)
    if books is None:
        raise ValueError(reason)
    with _checkpoint(context, "baseline", args) as progress:
        return _baseline_books(context, args, books, progress)


def _baseline_books(context, args, books, progress) -> int:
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
        "unreadable": 0,
    }
    now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())

    failed_books: set[str] = set()
    for book in books:
        book_id = book["id"]
        try:
            detail = context.db.get_formats(book_id)
        except ValueError as exc:
            # One damaged catalogue row never stops the sweep (#210), and
            # an --update keeps the entries it cannot re-read.
            failed_books.add(str(book_id))
            counts["unreadable"] += 1
            rows.append(
                {
                    "book_id": book_id,
                    "format": "",
                    "status": "UNREADABLE",
                    "detail": f"catalogue row unreadable ({type(exc).__name__})",
                }
            )
            continue
        for fmt, info in _scoped_formats(detail, args.formats).items():
            path = info.get("path")
            if not path:
                continue
            path = Path(path)
            key = f"{book_id}:{fmt.upper()}"
            if not path.is_file():
                if key in prior:
                    entries[key] = prior[key]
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
            try:
                digest = progress.sha256(path) if rehash else entry.get("sha256")
            except OSError as exc:
                # The trusted digest survives a file that cannot be read now.
                if entry is not None:
                    entries[key] = entry
                counts["unreadable"] += 1
                rows.append(
                    {
                        "book_id": book_id,
                        "format": fmt,
                        "status": "UNREADABLE",
                        "detail": f"could not be read ({type(exc).__name__})",
                    }
                )
                continue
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
                # Never bless damage: this is the only record of the good bytes.
                entries[key] = entry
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

    # A scoped pass says nothing about the rest of the baseline, so an update
    # must carry those trusted digests over. Entries of books whose catalogue
    # row could not be read survive either way (#210).
    kept = {}
    unreadable_kept = 0
    if args.ids is not None or args.search is not None or args.formats:
        book_ids = {str(book["id"]) for book in books}
        for key, entry in prior.items():
            book_id, _, fmt = key.partition(":")
            if (
                book_id not in book_ids
                or book_id in failed_books
                or not _scoped_formats({fmt: 0}, args.formats)
            ):
                kept[key] = entry
                if book_id in failed_books:
                    unreadable_kept += 1
    else:
        for key, entry in prior.items():
            if key.partition(":")[0] in failed_books:
                kept[key] = entry
                unreadable_kept += 1
    removed = sorted(prior.keys() - entries.keys() - kept.keys())
    counts["removed_from_scope"] = len(removed)
    # Entries kept because the book was unreadable were never out of scope;
    # the count names only the scope-survival carryover.
    counts["kept_out_of_scope"] = len(kept) - unreadable_kept

    anomalies = counts["bitrot"] + counts["missing"] + counts["unreadable"]
    if args.update:
        manifest = {
            "manifest_schema_version": MANIFEST_SCHEMA_VERSION,
            "library_key": context.library_key(),
            "created": manifest.get("created") or now,
            "updated": now,
            "entries": {**kept, **entries},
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
        "progress": progress.report(),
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
    report = json.dumps(payload, sort_keys=True, indent=1)
    if args.json:
        resolved = _validate_report_path(context, Path(args.json))
        resolved.parent.mkdir(parents=True, exist_ok=True)
        if resolved.exists() and not resolved.is_file():
            resolved.write_text(report + "\n", encoding="utf-8")  # /dev/null
            return _emit_stdout(payload, args, report, exit_code)
        # Replace the old report whole, so a reader never sees half of one.
        staged = resolved.with_name(f".{resolved.name}.{os.getpid()}.tmp")
        try:
            staged.write_text(report + "\n", encoding="utf-8")
            staged.replace(resolved)
        finally:
            staged.unlink(missing_ok=True)
    return _emit_stdout(payload, args, report, exit_code)


def _emit_stdout(payload: dict, args, report: str, exit_code: int) -> int:
    if args.format == "json":
        print(report)
    elif not args.quiet:
        _print_text(payload)
    return exit_code


def _print_text(payload: dict) -> None:
    verb = payload["verb"]
    if verb == "scan":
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
    if verb == "reconcile":
        counts = payload["counts"]
        print(
            f"reconcile: {counts['confirmed']} confirmed, "
            f"{counts['expected_change']} receipted-expected, "
            f"{counts['unexpected_change']} unexpected, "
            f"{counts['missing_on_replica']} missing, "
            f"{counts['missing_in_library']} missing in the library, "
            f"{counts['unknown']} unknown, {counts['unverified_new']} "
            f"unverified new across {payload['replica_count']} replica(s)"
        )
        for row in payload["rows"]:
            if row["status"] == "CONFIRMED-UNCHANGED":
                continue
            line = f"  [{row['replica']}] "
            if row.get("book_id") is not None:
                line += f"#{row['book_id']:<6} {row.get('format') or '':<5} "
            line += row["status"]
            if row.get("detail"):
                line += f" {row['detail']}"
            print(line)
        for flag in payload["flags"]:
            print(f"  FLAG {flag}")
        for line in payload["plan"]:
            print(f"  PLAN {line}")
        if (request := payload["restore_request"]) and request["written"]:
            print(
                f"Restoration request for {request['items']} file(s) written to "
                f"{request['path']}. Nothing was restored."
            )
        return
    counts = payload["counts"]
    print(
        f"baseline: {counts['bitrot']} bitrot, {counts['missing']} missing, "
        f"{counts['changed']} changed, {counts['new']} new, "
        f"{counts['unchanged']} unchanged ({counts['not_rehashed']} not rehashed)"
        + (f", {counts['unreadable']} unreadable" if counts["unreadable"] else "")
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
    # The spelled destination counts too: a symlink planted in the library
    # that points outside still puts the report in the library (#212).
    if (path.parent.resolve() / path.name).is_relative_to(library):
        raise ValueError(
            f"report destination would be created inside the library: {path}"
        )
    return resolved


def _check_report_path(context, target) -> None:
    """Refuse an unusable report destination before a long pass, not after."""
    if target is None:
        return
    _validate_report_path(context, Path(target))
    # The rest is the host's own usability check: directory targets, the
    # nearest existing ancestor, writability, /dev/null (#227).
    from cquarry_cli.output import validate_output_file

    validate_output_file(
        str(Path(target).expanduser()), context.db_path, create_parent=False
    )


def reconcile(context, argv: list[str]) -> int:
    try:
        return _reconcile(context, argv)
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


class _ReceiptLinks:
    """The #304 receipt graph one ledger names, queried for transition
    proofs: did a receipt record these new bytes (measured provenance)
    whose predecessor chain reaches the baseline's bytes? A receipt is
    evidence of an act someone recorded; the chain is what makes it a
    TRANSITION from the trusted bytes rather than a coincidence."""

    def __init__(self, coverage) -> None:
        # Only a completed receipt proves bytes were put in place; a failed
        # or held one records an act, never an installation (#210).
        receipts = [r for r in coverage.receipts if r.get("outcome") == "completed"]
        by_event = {r["event_id"]: r for r in receipts}
        # (record_uuid, format upper) -> digest -> [receipt payloads]
        self._by_format: dict[tuple[str, str], dict[str, list[dict]]] = {}
        for receipt in receipts:
            for obj in receipt.get("objects") or []:
                digest = obj.get("digest")
                object_id = obj.get("object_id") or ""
                provenance = obj.get("provenance") or ""
                if not digest or ":" not in object_id:
                    continue
                if provenance not in ("verified", "derived"):
                    # "planned" is a candidate, never installation;
                    # "legacy" is an unverified import. Neither proves
                    # the bytes were receipted in.
                    continue
                record, _, fmt = object_id.rpartition(":")
                key = (record.lower(), fmt.upper())
                self._by_format.setdefault(key, {}).setdefault(digest, []).append(
                    receipt
                )
        self._by_event = by_event

    def locate(
        self, uuid: str, fmt: str, baseline_digest: str, new_digest: str
    ) -> dict | None:
        """A receipted transition baseline -> new for one book format,
        or None. The chain walk is bounded by the ledger it read."""
        entries = self._by_format.get(((uuid or "").lower(), (fmt or "").upper()))
        if not entries:
            return None
        for receipt in entries.get(new_digest, []):
            if self._reaches(receipt, baseline_digest, seen=set()):
                return {
                    "event_id": receipt.get("event_id") or "",
                    "action": receipt.get("action") or "",
                    "provenance": self._provenance_of(receipt, new_digest),
                }
        return None

    def _reaches(self, receipt: dict, digest: str, seen: set) -> bool:
        for event_id in receipt.get("predecessors") or []:
            if event_id in seen:
                continue
            seen.add(event_id)
            prior = self._by_event.get(event_id)
            if prior is None:
                continue
            for obj in prior.get("objects") or []:
                if obj.get("digest") == digest:
                    return True
            if self._reaches(prior, digest, seen):
                return True
        return False

    @staticmethod
    def _provenance_of(receipt: dict, digest: str) -> str:
        for obj in receipt.get("objects") or []:
            if obj.get("digest") == digest:
                return obj.get("provenance") or ""
        return ""


def _load_receipt_links(context, args):
    """The --receipts ledger as a link graph, or None when the flag is
    absent. An explicit ledger that does not exist refuses: a caller
    naming a store is a claim about where the records live. Lines from
    other libraries never link this one's changes (#210)."""
    ledger = args.receipts
    if not ledger:
        return None, None
    from cquarry.preservation import PreservationStore

    path = Path(ledger).expanduser()
    if not path.is_file():
        raise ValueError(
            f"--receipts {path} is not a file (the ledger location is "
            "explicit configuration; create it with the cquarry write "
            "path or name the right store)"
        )
    coverage = PreservationStore(str(path)).read(
        library_uuid=context.db.get_library_uuid()
    )
    return _ReceiptLinks(coverage), coverage


def _reconcile(context, argv: list[str]) -> int:
    """Replica reconciliation over the baseline manifest (#132): every
    declared replica is verified BYTE BY BYTE against the trusted
    baseline digests, and the report is a read-only plan of known-good
    candidates -- never a recovery action."""
    ap = argparse.ArgumentParser(
        prog="cquarry plugin run verify_formats reconcile",
        allow_abbrev=False,
        description="Reconcile independent replica copies against the baseline.",
    )
    ap.add_argument(
        "--replica",
        action="append",
        default=None,
        metavar="LABEL=DIR",
        help="an independent copy mirroring the library layout "
        "(<replica>/<books.path>/<name>.<fmt>); repeatable",
    )
    ap.add_argument(
        "--domain",
        action="append",
        default=None,
        metavar="LABEL=DOMAIN",
        help="the user-declared failure domain of a replica (only the "
        "human can know independence; the tool never infers it)",
    )
    ap.add_argument(
        "--receipts",
        default=None,
        metavar="LEDGER",
        help="a #304 preservation ledger (JSONL) to reconcile against: "
        "a replica whose changed bytes a receipt records -- provenance "
        "verified or derived, its predecessor chain reaching the "
        "baseline digest -- classifies EXPECTED-CHANGE instead of a "
        "defect; opt-in because the ledger location is the caller's "
        "configuration choice",
    )
    ap.add_argument(
        "--restore",
        action="append",
        default=None,
        metavar="BOOKID:FORMAT[=LABEL]",
        help="a reviewed file to put in the restoration request; repeatable",
    )
    ap.add_argument(
        "--restore-request",
        default=None,
        metavar="FILE",
        help="write the request for the --restore files here; nothing is restored",
    )
    ap.add_argument("--ids", "--id", action="append", default=None)
    ap.add_argument("--formats", default=None)
    ap.add_argument("--format", choices=("text", "json"), default="text")
    ap.add_argument("--json", default=None)
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument(
        "--resume", action="store_true", help="continue an interrupted pass"
    )
    args = ap.parse_args(argv)
    _check_report_path(context, args.json)
    if not args.replica:
        raise ValueError(
            "reconcile needs at least one --replica LABEL=DIR (an explicit "
            "local or mounted copy; nothing is ever fetched)"
        )
    replicas: dict[str, Path] = {}
    for spec in args.replica:
        label, sep, dirpart = spec.partition("=")
        if not sep or not label.strip() or not dirpart.strip():
            raise ValueError(f"--replica wants LABEL=DIR, got {spec!r}")
        if label in replicas:
            raise ValueError(f"replica label {label!r} declared twice")
        root = Path(dirpart).expanduser()
        if not root.is_dir():
            raise ValueError(
                f"replica {label!r} is not an accessible directory: {root}"
            )
        if root.resolve() == context.library_dir.resolve():
            raise ValueError(f"replica {label!r} is the library itself")
        replicas[label] = root
    domains: dict[str, str] = {}
    for spec in args.domain or []:
        label, sep, domain = spec.partition("=")
        if not sep or not label.strip():
            raise ValueError(f"--domain wants LABEL=DOMAIN, got {spec!r}")
        domains[label] = domain.strip()

    manifest = _load_manifest(_manifest_path(context))
    prior = manifest.get("entries") or {}
    if not prior:
        raise ValueError(
            "no trustworthy baseline exists yet; matching corrupt replicas "
            "would be indistinguishable from good ones -- record a baseline "
            "first (verify_formats baseline --update)"
        )

    if bool(args.restore) != bool(args.restore_request):
        raise ValueError("--restore and --restore-request go together")
    selections = parse_selections(args.restore or [], prior, replicas)
    request_path = None
    if args.restore_request:
        spelled = Path(args.restore_request).expanduser()
        request_path = _validate_report_path(context, spelled)
        if any(request_path.is_relative_to(r.resolve()) for r in replicas.values()):
            raise ValueError("the restoration request may not be inside a replica")
        if (
            os.path.lexists(spelled)
            or os.path.lexists(request_path)
            or not request_path.parent.is_dir()
            or not os.access(request_path.parent, os.W_OK)
        ):
            raise ValueError(
                "--restore-request needs a new file in an existing directory: "
                f"{args.restore_request}"
            )
        if args.json and _validate_report_path(context, Path(args.json)) == (
            request_path
        ):
            raise ValueError("--json and --restore-request need different files")

    books, reason = _scoped_books(context, args.ids, None)
    if books is None:
        raise ValueError(reason)
    # The ledger is validated before the checkpoint opens, so a bad
    # --receipts never destroys a resumable pass (#212).
    receipt_links, receipt_coverage = _load_receipt_links(context, args)
    with _checkpoint(context, "reconcile", args) as progress:
        return _reconcile_books(
            context,
            args,
            books,
            progress,
            prior=prior,
            replicas=replicas,
            domains=domains,
            selections=selections,
            request_path=request_path,
            receipt_links=receipt_links,
            receipt_coverage=receipt_coverage,
        )


def _reconcile_books(
    context,
    args,
    books,
    progress,
    *,
    prior,
    replicas,
    domains,
    selections,
    request_path,
    receipt_links,
    receipt_coverage,
) -> int:
    # Receipts key on the record UUID; the scoped rows carry ids.
    uuid_by_id = {b["id"]: (b.get("uuid") or "") for b in books}

    library = context.library_dir
    rows: list[dict] = []
    counts = {
        "confirmed": 0,
        "unexpected_change": 0,
        "expected_change": 0,
        "missing_on_replica": 0,
        "unknown": 0,
        "unverified_new": 0,
        "baseline_drift": 0,
        "missing_in_library": 0,
    }
    flags: list[str] = []
    plan: list[str] = []
    # digest -> [(replica, key)] for the matching-corrupt-replicas flag
    disagreement: dict[str, dict[str, list[str]]] = {}

    scoped_keys = []
    for book in books:
        book_id = book["id"]
        try:
            detail = context.db.get_formats(book_id)
        except ValueError as exc:
            # One damaged catalogue row never stops the sweep (#210).
            counts["unknown"] += 1
            rows.append(
                {
                    "replica": "(library)",
                    "book_id": book_id,
                    "format": "",
                    "status": "UNKNOWN",
                    "detail": f"catalogue row unreadable ({type(exc).__name__})",
                }
            )
            continue
        for fmt, info in _scoped_formats(detail, args.formats).items():
            if not info.get("path"):
                continue
            live = Path(info["path"])
            try:
                # The catalogue path is unresolved; the library root may be
                # reached through a symlink, so anchor both (#210).
                relative = live.resolve().relative_to(library.resolve()).as_posix()
            except ValueError:
                relative = None
            scoped_keys.append(
                (f"{book_id}:{fmt.upper()}", book_id, fmt, live, relative)
            )
    tracked_relative = {
        relative
        for key, _, _, _, relative in scoped_keys
        if key in prior and relative is not None
    }

    good_replicas: dict[str, list[str]] = {}
    for key, book_id, fmt, live, relative in scoped_keys:
        entry = prior.get(key)
        if entry is None:
            continue  # not in the baseline: out of this verb's scope
        trusted = entry.get("sha256")
        in_library = {"replica": "(library)", "book_id": book_id, "format": fmt}
        if not live.is_file():
            counts["missing_in_library"] += 1
            detail = "the library has no file for this baseline entry"
            rows.append(in_library | {"status": "MISSING", "detail": detail})
        else:
            try:
                live_digest = progress.sha256(live)
            except OSError as exc:
                live_digest = None
                counts["unknown"] += 1
                detail = f"unreadable ({type(exc).__name__})"
                rows.append(in_library | {"status": "UNKNOWN", "detail": detail})
            if live_digest is not None and live_digest != trusted:
                counts["baseline_drift"] += 1
                rows.append(
                    {
                        "replica": "(library)",
                        "book_id": book_id,
                        "format": fmt,
                        "status": "BASELINE-DRIFT",
                        "detail": "the live bytes no longer match the trusted "
                        "baseline; reconcile against the baseline as recorded",
                        "sha256": live_digest,
                        "baseline_sha256": trusted,
                    }
                )
        by_replica: dict[str, str] = {}
        for label, root in replicas.items():
            if relative is None:
                counts["unknown"] += 1
                rows.append(
                    {
                        "replica": label,
                        "book_id": book_id,
                        "format": fmt,
                        "status": "UNKNOWN",
                        "detail": "the catalogue path escapes the library, "
                        "so no mirrored replica path can be derived",
                    }
                )
                continue
            replica_file = root / relative
            if not replica_file.is_file():
                counts["missing_on_replica"] += 1
                rows.append(
                    {
                        "replica": label,
                        "book_id": book_id,
                        "format": fmt,
                        "status": "MISSING",
                        "detail": "no copy at the mirrored layout path",
                    }
                )
                continue
            if live.is_file() and replica_file.samefile(live):
                counts["unknown"] += 1
                rows.append(
                    {
                        "replica": label,
                        "book_id": book_id,
                        "format": fmt,
                        "status": "UNKNOWN",
                        "detail": "this is the library's own file, not a copy",
                    }
                )
                continue
            try:
                digest = progress.sha256(replica_file)
            except OSError as exc:
                counts["unknown"] += 1
                rows.append(
                    {
                        "replica": label,
                        "book_id": book_id,
                        "format": fmt,
                        "status": "UNKNOWN",
                        "detail": f"unreadable ({type(exc).__name__})",
                    }
                )
                continue
            by_replica[label] = digest
            if digest == trusted:
                counts["confirmed"] += 1
                good_replicas.setdefault(key, []).append(label)
                rows.append(
                    {
                        "replica": label,
                        "book_id": book_id,
                        "format": fmt,
                        "status": "CONFIRMED-UNCHANGED",
                        "sha256": digest,
                        "domain": domains.get(label),
                    }
                )
            else:
                link = (
                    receipt_links.locate(
                        uuid_by_id.get(book_id, ""), fmt, trusted, digest
                    )
                    if receipt_links is not None
                    else None
                )
                if link is not None:
                    counts["expected_change"] += 1
                    rows.append(
                        {
                            "replica": label,
                            "book_id": book_id,
                            "format": fmt,
                            "status": "EXPECTED-CHANGE",
                            "detail": (
                                f"receipted change: {link['action']} "
                                f"({link['provenance']}) event "
                                f"{link['event_id'][:12]}"
                            ),
                            "sha256": digest,
                            "baseline_sha256": trusted,
                            "receipt": link,
                            "domain": domains.get(label),
                        }
                    )
                else:
                    # Only unreceipted wrong bytes can form a matching
                    # corrupt set (#210).
                    disagreement.setdefault(key, {}).setdefault(digest, []).append(
                        label
                    )
                    counts["unexpected_change"] += 1
                    rows.append(
                        {
                            "replica": label,
                            "book_id": book_id,
                            "format": fmt,
                            "status": "UNEXPECTED-CHANGE",
                            "detail": "bytes differ from the trusted "
                            "baseline and no receipt records them",
                            "sha256": digest,
                            "baseline_sha256": trusted,
                            "domain": domains.get(label),
                        }
                    )

    # replica payloads the baseline never saw: recorded, never blessed
    # A scoped pass looks only beside the selected books, because it cannot
    # say anything about the rest of the replica.
    folders = None
    if args.ids is not None or args.formats:
        folders = {
            Path(relative).parent
            for _, _, _, _, relative in scoped_keys
            if relative is not None
        }
    unverified = _unverified_replica_files(
        replicas, tracked_relative, folders, args.formats, progress
    )
    counts["unverified_new"] = len(unverified)
    for item in unverified:
        rows.append(
            {
                "replica": item["replica"],
                "status": "UNVERIFIED-NEW",
                "detail": f"{item['relative_path']} ("
                + (f"{item['size']} bytes" if item["sha256"] else "unreadable")
                + ", not in the baseline; recorded, never blessed)",
                "sha256": item["sha256"],
            }
        )

    for key, digests in disagreement.items():
        if len(digests) == 1:
            labels = sorted(next(iter(digests.values())))
            # One disagreeing copy is one defect, not a matching corrupt
            # set; it takes at least two replicas sharing the identical
            # wrong bytes to mean the set is corrupt together (#210).
            if len(labels) >= 2:
                flags.append(
                    f"match-corrupt: every disagreeing replica of {key} holds the "
                    f"IDENTICAL wrong bytes ({', '.join(labels)}) -- a matching "
                    "corrupt set, and the baseline is the only witness"
                )

    domain_counts: dict[str, int] = {}
    for label in replicas:
        domain = domains.get(label)
        if domain is None:
            flags.append(
                f"unknown-domain: replica {label!r} has no declared failure "
                "domain; independence is the human's call, not the tool's"
            )
            continue
        domain_counts[domain] = domain_counts.get(domain, 0) + 1
    if len(domain_counts) == 1 and replicas:
        domain = next(iter(domain_counts))
        flags.append(
            f"single-domain: every replica is declared in the {domain!r} "
            "domain -- one event there takes every copy at once"
        )

    for key in sorted(good_replicas):
        labels = sorted(good_replicas[key])
        domains_txt = ", ".join(
            sorted({domains.get(label, "unknown") for label in labels})
        )
        plan.append(
            f"{key}: known-good copies on {', '.join(labels)} "
            f"(declared domains: {domains_txt}); recovery stays a human decision"
        )
    for key, _book_id, _fmt, _live, _relative in scoped_keys:
        if key in good_replicas:
            continue
        if key in prior:
            plan.append(f"{key}: no known-good replica matches the trusted baseline")

    anomalies = (
        counts["unexpected_change"]
        + counts["missing_on_replica"]
        + counts["unknown"]
        + counts["baseline_drift"]
        + counts["missing_in_library"]
    )
    if receipt_coverage is not None:
        if receipt_coverage.torn_lines:
            flags.append(
                f"receipts: torn ledger line(s) "
                f"{list(receipt_coverage.torn_lines)[:5]} -- those receipts "
                "could not be read and never link a change"
            )
        if receipt_coverage.foreign_lines:
            flags.append(
                f"receipts: {len(receipt_coverage.foreign_lines)} foreign-"
                "library line(s) in the ledger -- other libraries share "
                "the file; they never link this library's changes"
            )
    request = None
    if request_path is not None:
        files = {
            key: {
                "book_id": book_id,
                "book_uuid": uuid_by_id.get(book_id, ""),
                "format": fmt.upper(),
                "live": live,
                "relative_path": relative,
                "trusted": prior[key].get("sha256"),
            }
            for key, book_id, fmt, live, relative in scoped_keys
            if key in prior and relative is not None
        }

        def is_receipted(found, digest) -> bool:
            return receipt_links is not None and bool(
                receipt_links.locate(
                    found["book_uuid"], found["format"], found["trusted"], digest
                )
            )

        items, refused = build_items(
            selections,
            {
                "files": files,
                "good_replicas": good_replicas,
                "replicas": replicas,
                "domains": domains,
                "is_receipted": is_receipted,
            },
        )
        if not refused:
            write_request(
                request_path,
                context.library_key(),
                items,
                receipts_checked=receipt_links is not None,
            )
        request = {
            "written": not refused,
            "path": str(request_path),
            "items": len(items),
            "refused": refused,
        }
        for problem in refused:
            print(f"Not requested: {problem}", file=sys.stderr)

    payload = {
        "tool": "cquarry-plugins",
        "plugin": "verify_formats",
        "verb": "reconcile",
        "replica_count": len(replicas),
        "domains": {label: domains.get(label) for label in replicas},
        "counts": counts,
        "rows": rows,
        "flags": flags,
        "plan": plan,
        "progress": progress.report(),
        "restore_request": request,
        "receipts": (
            None
            if receipt_coverage is None
            else {
                "path": receipt_coverage.path,
                "lines": receipt_coverage.lines,
                "torn_lines": list(receipt_coverage.torn_lines),
                "foreign_lines": len(receipt_coverage.foreign_lines),
                "receipts_read": len(receipt_coverage.receipts),
            }
        ),
        "notes": [
            "the plan is a read-only report of known-good candidates; no "
            "restore, transfer, or delete is ever automatic",
            "manifest-only claims are not counted as confirmed: every "
            "CONFIRMED-UNCHANGED row was byte-verified this pass",
            "EXPECTED-CHANGE is receipt-linked (#304, --receipts): a "
            "measured-provenance receipt records the replica's bytes and "
            "its predecessor chain reaches the baseline digest; without "
            "the flag every change is unexpected and defects",
        ],
    }
    exit_code = 1 if anomalies or (request and request["refused"]) else 0
    return _emit(context, payload, args, exit_code)


def _unverified_replica_files(
    replicas: dict[str, Path],
    tracked_relative: set[str],
    folders: set[Path] | None,
    formats: str | None,
    progress,
) -> list[dict]:
    """Replica files the baseline never saw, by mirrored relative path."""
    out = []
    for label, root in replicas.items():
        paths = (
            root.rglob("*")
            if folders is None
            else (path for folder in folders for path in (root / folder).rglob("*"))
        )
        for path in sorted(paths):
            if not path.is_file():
                continue
            if not _scoped_formats({path.suffix[1:]: 0}, formats):
                continue
            relative = path.relative_to(root).as_posix()
            if relative in tracked_relative:
                continue
            if relative.endswith("metadata.db"):
                continue
            try:
                size, digest = path.stat().st_size, progress.sha256(path)
            except OSError:
                size, digest = None, None
            out.append(
                {
                    "replica": label,
                    "relative_path": relative,
                    "size": size,
                    "sha256": digest,
                }
            )
    return out


def register(context):
    return {"scan": scan, "baseline": baseline, "reconcile": reconcile}
