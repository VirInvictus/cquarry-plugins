"""Explicit, bounded comparison of ebook representations."""

import argparse
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
import zipfile
import zlib
from collections import defaultdict
from itertools import combinations
from pathlib import Path
from threading import Thread

from .plugin import _NON_PROSE_RE, _TAG_RE, _epub_members

_MAX_INPUTS = 8
_MAX_FILE_BYTES = 128 * 1024 * 1024
_MAX_TEXT_BYTES = 2 * 1024 * 1024
_MAX_SEGMENTS = 128
_MIN_SHARED = 16
_SEGMENT_COVERAGE = 0.8
_WORDS = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")
_FORMATS = frozenset(("EPUB", "KEPUB", "PDF", "TXT", "TEXT", "MD", "MARKDOWN"))
_SOURCE_ERRORS = (
    OSError,
    ValueError,
    EOFError,
    RuntimeError,
    subprocess.SubprocessError,
    zipfile.BadZipFile,
    zlib.error,
)


def _resolve_inputs(context, args):
    library = context.library_dir.resolve()
    inputs = []
    for file in args.file:
        path = file.expanduser().resolve(strict=True)
        fmt = path.suffix.lstrip(".").upper()
        if path.is_relative_to(library) or any(
            (parent / "metadata.db").is_file() for parent in path.parents
        ):
            raise ValueError("use --held ID:FORMAT for a catalogued file")
        inputs.append((path, fmt, {"kind": "loose", "path": str(path)}))

    held = []
    for value in args.held:
        book, sep, fmt = value.partition(":")
        fmt = fmt.strip().upper()
        if (
            not sep
            or not book.isascii()
            or not book.isdecimal()
            or int(book) < 1
            or fmt not in _FORMATS
        ):
            raise ValueError(
                "--held requires a positive book ID and a supported format, such as 42:EPUB"
            )
        held.append((int(book), fmt))

    formats = {
        book: context.db.get_formats(book)
        for book in sorted({book for book, _ in held})
    }
    for book, fmt in held:
        detail = formats.get(book, {}).get(fmt, {})
        if not detail.get("path"):
            raise ValueError(f"book #{book} has no catalogued {fmt} path")
        path = Path(detail["path"]).resolve(strict=True)
        if not path.is_relative_to(library):
            raise ValueError(
                f"catalogued {fmt} for book #{book} resolves outside the library"
            )
        inputs.append((path, fmt, {"kind": "held", "book_id": book}))

    seen = set()
    for path, fmt, _ in inputs:
        if fmt not in _FORMATS or not path.is_file():
            raise ValueError(
                f"input must be an EPUB, PDF, TXT, or Markdown file: {path.name}"
            )
        details = path.stat()
        identity = details.st_dev, details.st_ino
        if identity in seen:
            raise ValueError("each input file may be selected only once")
        seen.add(identity)
        if details.st_size > _MAX_FILE_BYTES:
            raise ValueError(
                f"input exceeds the {_MAX_FILE_BYTES // (1024 * 1024)} MiB limit: {path.name}"
            )
    return inputs


def _read_epub(path):
    parts = []
    budget = _MAX_TEXT_BYTES
    with zipfile.ZipFile(path) as archive:
        members, spine_complete = _epub_members(archive, max_package_bytes=1 << 20)
        for name in members[:_MAX_SEGMENTS]:
            if not budget:
                break
            with archive.open(name) as stream:
                raw = stream.read(budget + 1)
            clipped = len(raw) > budget
            source = raw[:budget].decode("utf-8", "replace")
            text = html.unescape(_TAG_RE.sub(" ", _NON_PROSE_RE.sub(" ", source)))
            parts.append(({"member": name}, text, clipped))
            budget = max(0, budget - len(raw))
    complete = (
        spine_complete
        and len(parts) == len(members)
        and not any(part[2] for part in parts)
    )
    return parts, complete


def _read_pdf(path):
    data = []
    deadline = time.monotonic() + 90
    with subprocess.Popen(
        ["pdftotext", "-f", "1", "-l", str(_MAX_SEGMENTS), str(path), "-"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as process:

        def read():
            try:
                data.append(process.stdout.read(_MAX_TEXT_BYTES + 1))
            except OSError:
                return

        try:
            reader = Thread(target=read, daemon=True)
            reader.start()
            reader.join(max(0, deadline - time.monotonic()))
            if reader.is_alive():
                process.kill()
                reader.join()
                raise ValueError("PDF text extraction timed out")
            if not data:
                raise ValueError("PDF text extraction produced no readable output")
            raw = data[0]
            clipped = len(raw) > _MAX_TEXT_BYTES
            if clipped:
                if process.poll() is None:
                    process.kill()
            else:
                try:
                    if process.wait(timeout=max(0, deadline - time.monotonic())):
                        raise ValueError("PDF text extraction failed")
                except subprocess.TimeoutExpired:
                    process.kill()
                    raise
        finally:
            if process.poll() is None:
                process.kill()
    text = raw[:_MAX_TEXT_BYTES].decode("utf-8", "replace")
    pages = text.split("\f")
    if pages[-1] == "":
        pages.pop()
    parts = [
        ({"page": i}, page, clipped and i == len(pages))
        for i, page in enumerate(pages, 1)
    ]
    complete = not clipped and text.endswith("\f") and len(parts) < _MAX_SEGMENTS
    return parts, complete


def _read_text(path):
    with path.open("rb") as stream:
        raw = stream.read(_MAX_TEXT_BYTES + 1)
    clipped = len(raw) > _MAX_TEXT_BYTES
    return [
        ({"document": 1}, raw[:_MAX_TEXT_BYTES].decode("utf-8", "replace"), clipped)
    ], not clipped


def _shingles(text):
    tokens = _WORDS.findall(unicodedata.normalize("NFKC", text).casefold())
    normalized = " ".join(tokens).encode()
    shingles = {
        hashlib.blake2b(f"{a} {b} {c}".encode(), digest_size=8).digest()
        for a, b, c in zip(tokens, tokens[1:], tokens[2:])
    }
    return hashlib.sha256(normalized).hexdigest(), shingles


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _source(path, fmt, source):
    report = {
        **source,
        "format": fmt,
        "sha256": None,
        "coverage": "unknown",
        "segments": [],
    }
    try:
        digest = _digest(path)
        report["sha256"] = digest
        if fmt in ("EPUB", "KEPUB"):
            parts, complete = _read_epub(path)
        elif fmt == "PDF":
            parts, complete = _read_pdf(path)
        else:
            parts, complete = _read_text(path)
        if _digest(path) != digest:
            report["sha256"] = None
            raise ValueError("input bytes changed during comparison")
    except _SOURCE_ERRORS as exc:
        report["reason"] = (str(exc) or type(exc).__name__).replace(
            str(path), path.name
        )
        return report, []

    stores = []
    all_readable = bool(parts)
    for i, (locator, text, clipped) in enumerate(parts, 1):
        text_digest, shingles = _shingles(text)
        comparable = len(shingles) >= _MIN_SHARED
        # A cover, half-title or divider carries fewer than three words
        # and so yields no shingles; that is not unreadability (#155).
        # Only replacement characters (extraction damage) downgrade the
        # segment. Short-but-clean documents keep coverage complete so
        # missing_from_right / extra_in_right still classify.
        all_readable &= "\ufffd" not in text and (
            bool(shingles) or len(text.split()) < 3
        )
        stores.append(shingles)
        report["segments"].append(
            {
                "index": i,
                **locator,
                "text_sha256": text_digest if shingles else None,
                "distinct_shingles": len(shingles),
                "comparable": comparable,
                "truncated": clipped,
            }
        )
    if any(len(shingles) >= _MIN_SHARED for shingles in stores):
        report["coverage"] = "complete" if complete and all_readable else "partial"
    else:
        report["reason"] = "no sufficiently long readable segments"
    return report, stores


def _metrics(left, right):
    shared = len(left & right)
    return {
        "shared_shingles": shared,
        "left_in_right": round(shared / len(left), 4) if left else None,
        "right_in_left": round(shared / len(right), 4) if right else None,
        "jaccard": round(shared / (len(left) + len(right) - shared), 4)
        if left or right
        else None,
    }


def _pair(left, right, left_data, right_data):
    left_all = set().union(*left_data)
    right_all = set().union(*right_data)
    useful = min(len(left_all), len(right_all)) >= _MIN_SHARED
    summary = _metrics(left_all, right_all) if useful else _metrics(set(), set())
    right_index = defaultdict(list)
    for n, shingles in enumerate(right_data):
        if len(shingles) >= _MIN_SHARED:
            for item in shingles:
                right_index[item].append(n)

    matches = []
    matched_left = defaultdict(set)
    matched_right = defaultdict(set)
    for i, shingles in enumerate(left_data):
        if len(shingles) < _MIN_SHARED:
            continue
        candidates = set()
        for item in shingles:
            candidates.update(right_index.get(item, ()))
        for j in sorted(candidates):
            scores = _metrics(shingles, right_data[j])
            if scores["shared_shingles"] < _MIN_SHARED:
                continue
            if (
                max(scores["left_in_right"], scores["right_in_left"])
                < _SEGMENT_COVERAGE
            ):
                continue
            a, b = i + 1, j + 1
            matched_left[a].add(b)
            matched_right[b].add(a)
            matches.append(
                {
                    "left": a,
                    "right": b,
                    "exact_normalized_text": (
                        left["segments"][i]["text_sha256"]
                        == right["segments"][j]["text_sha256"]
                        and not left["segments"][i]["truncated"]
                        and not right["segments"][j]["truncated"]
                    ),
                    **scores,
                }
            )

    reordered = []
    high = 0
    for a, targets in matched_left.items():
        if len(targets) != 1:
            continue
        (b,) = targets
        if len(matched_right[b]) != 1:
            continue
        if b < high:
            reordered.append({"left": a, "right": b})
        high = max(high, b)

    def unmatched(source, other, found):
        absent, unknown = [], []
        for segment in source["segments"]:
            index = segment["index"]
            if index not in found:
                if (
                    useful
                    and other["coverage"] == "complete"
                    and segment["comparable"]
                    and not segment["truncated"]
                ):
                    absent.append(index)
                else:
                    unknown.append(index)
        return absent, unknown

    missing, left_unknown = unmatched(left, right, matched_left)
    extra, right_unknown = unmatched(right, left, matched_right)
    same = left["sha256"] is not None and left["sha256"] == right["sha256"]
    return {
        "left": left["input"],
        "right": right["input"],
        "exact_bytes": same,
        "coverage": "unknown"
        if not useful
        else (
            "complete"
            if left["coverage"] == right["coverage"] == "complete"
            else "partial"
        ),
        "overlap": summary,
        "segments": matches,
        "missing_from_right": missing,
        "extra_in_right": extra,
        "left_unverified": left_unknown,
        "right_unverified": right_unknown,
        "reordered": reordered,
        "ambiguous_left": [
            key for key, values in matched_left.items() if len(values) > 1
        ],
        "ambiguous_right": [
            key for key, values in matched_right.items() if len(values) > 1
        ],
    }


def compare(context, argv):
    parser = argparse.ArgumentParser(
        prog="cquarry plugin run content_duplicates compare", allow_abbrev=False
    )
    parser.add_argument(
        "--file",
        action="append",
        type=Path,
        default=[],
        help="explicit loose file (repeatable)",
    )
    parser.add_argument(
        "--held",
        action="append",
        default=[],
        metavar="ID:FORMAT",
        help="explicit catalogued format (repeatable)",
    )
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument(
        "--json", type=Path, metavar="FILE", help="also write the JSON report"
    )
    parser.add_argument(
        "--quiet", action="store_true", help="print only pair summaries"
    )
    args = parser.parse_args(argv)
    try:
        if not 2 <= len(args.file) + len(args.held) <= _MAX_INPUTS:
            raise ValueError(
                f"select two through {_MAX_INPUTS} explicit files and held formats"
            )
        inputs = _resolve_inputs(context, args)
        if args.json:
            report_path = args.json.expanduser()
            library = context.library_dir.resolve()
            if any(
                path.is_relative_to(library)
                for path in (
                    report_path.resolve(),
                    report_path.parent.resolve() / report_path.name,
                )
            ):
                raise ValueError("report destination is inside the library")
            if any(
                report_path.resolve() == path
                or (report_path.exists() and report_path.samefile(path))
                for path, _, _ in inputs
            ):
                raise ValueError("report path must be separate from all inputs")
            resolved = report_path.resolve()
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

        sources, texts = [], []
        for index, entry in enumerate(inputs, 1):
            source, data = _source(*entry)
            source["input"] = index
            sources.append(source)
            texts.append(data)
        pairs = [
            _pair(sources[left], sources[right], texts[left], texts[right])
            for left, right in combinations(range(len(sources)), 2)
        ]
        payload = {"inputs": sources, "comparisons": pairs}
        encoded = json.dumps(payload, indent=2, ensure_ascii=False)
        if args.json:
            with context.open_output(args.json) as (stream, _):
                print(encoded, file=stream)
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.format == "json":
        print(encoded)
    else:
        if not args.quiet:
            for source in sources:
                label = source.get("path") or f"book #{source['book_id']}"
                reason = source.get("reason")
                suffix = f"; {reason}" if reason else ""
                print(
                    f"{source['input']}: {label} ({source['format']}, "
                    f"{source['coverage']}){suffix}"
                )
        for pair in pairs:
            print(
                f"{pair['left']} vs {pair['right']}: {pair['coverage']}, "
                f"byte-identical: {pair['exact_bytes']}, "
                f"left in right: {pair['overlap']['left_in_right']}, "
                f"right in left: {pair['overlap']['right_in_left']}, "
                f"{len(pair['reordered'])} reordered"
            )
    return 0
