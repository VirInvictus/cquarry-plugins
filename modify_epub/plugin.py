"""Modify EPUB CLI with upstream transforms on scratch copies and guarded apply."""

import argparse
import contextlib
import errno
import hashlib
import json
import math
import os
import posixpath
import shutil
import stat
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections import Counter
from pathlib import Path, PurePosixPath
import tempfile
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

from .preservation import IMAGE_OPERATIONS, compare_structure, read_member

#: Loss rows a report lists; the totals always count every loss.
_MAX_LOSS_ROWS = 50

OPERATIONS = (
    "remove_missing_files",
    "add_unmanifested_files",
    "remove_unmanifested_files",
    "flatten_toc",
    "remove_broken_ncx_links",
    "zero_xpgt_margins",
    "remove_xpgt_files",
    "remove_page_map",
    "remove_gp_page_map",
    "remove_drm_meta_tags",
    "remove_legacy_jackets",
    "remove_all_jackets",
    "add_replace_jacket",
    "jacket_end_book",
    "remove_broken_covers",
    "remove_cover",
    "insert_replace_cover",
    "remove_non_dc_elements",
    "update_metadata",
    "encode_html_utf8",
    "remove_embedded_fonts",
    "rewrite_css_margins",
    "append_extra_css",
    "remove_javascript",
    "smarten_punctuation",
    "strip_kobo",
    "remove_itunes_files",
    "remove_calibre_bookmarks",
    "remove_os_artifacts",
    "remove_unused_images",
    "strip_spans",
    "unpretty",
)
METADATA_FIELDS = (
    "title",
    "authors",
    "author_sort",
    "title_sort",
    "comments",
    "tags",
    "publisher",
    "languages",
    "series",
    "series_index",
    "identifiers",
    "pubdate",
    "timestamp",
    "rating",
    "uuid",
)


_FONT_OBFUSCATION = {
    "http://ns.adobe.com/pdf/enc#RC",
    "http://www.idpf.org/2008/embedding",
}
_FONT_MEDIA_TYPES = {
    "application/font-sfnt",
    "application/font-woff",
    "application/vnd.ms-opentype",
    "application/x-font-opentype",
    "application/x-font-otf",
    "application/x-font-truetype",
    "application/x-font-ttf",
    "font/otf",
    "font/ttf",
    "font/woff",
    "font/woff2",
}
_EPUB_ERRORS = (
    OSError,
    ValueError,
    subprocess.SubprocessError,
    zipfile.BadZipFile,
    EOFError,
    RuntimeError,
    zlib.error,
)


def _resource_path(uri, base=""):
    parts = urlsplit(uri)
    location = unquote(parts.path)
    if (
        parts.scheme
        or parts.netloc
        or parts.query
        or parts.fragment
        or not location
        or location.startswith("/")
        or "\\" in location
    ):
        raise ValueError("unsupported EPUB protection resource URI")
    return posixpath.normpath(posixpath.join(base, location))


def _font_protection(archive, member, files):
    try:
        root = ET.fromstring(read_member(archive, member))
    except ET.ParseError as exc:
        raise ValueError("the EPUB encryption descriptor is malformed") from exc
    methods = list(root.iterfind(".//{*}EncryptionMethod"))
    if any(method.get("Algorithm") not in _FONT_OBFUSCATION for method in methods):
        raise ValueError("the EPUB is DRM encrypted")
    records = root.findall("./{*}EncryptedData")
    if (
        root.tag.rsplit("}", 1)[-1] != "encryption"
        or len(records) != len(root)
        or len(methods) != len(records)
    ):
        raise ValueError("the EPUB encryption descriptor is ambiguous")

    if not records:
        return {}

    try:
        container = ET.fromstring(read_member(archive, "META-INF/container.xml"))
        packages = container.findall("./{*}rootfiles/{*}rootfile")
        if not packages:
            raise ValueError("the EPUB protection profile has no package")
        declarations = {}
        for package in packages:
            opf_path = _resource_path(package.get("full-path", ""))
            opf = ET.fromstring(read_member(archive, opf_path))
            identifier = opf.get("unique-identifier")
            values = [
                (node.text or "").strip()
                for node in opf.findall(
                    "./{*}metadata/{http://purl.org/dc/elements/1.1/}identifier"
                )
                if identifier and node.get("id") == identifier
            ]
            publication_id = values[0] if len(values) == 1 else ""
            for item in opf.findall("./{*}manifest/{*}item"):
                href = item.get("href", "")
                if not href:
                    continue
                try:
                    target = _resource_path(href, posixpath.dirname(opf_path))
                except ValueError:
                    continue
                declarations.setdefault(target, set()).add(
                    (opf_path, item.get("media-type"), publication_id)
                )
    except (KeyError, ET.ParseError) as exc:
        raise ValueError(
            "the EPUB protection profile has an unreadable package"
        ) from exc

    protection = {}
    for record in records:
        method = record.findall("./{*}EncryptionMethod")
        cipher = record.findall("./{*}CipherData")
        if len(record) != 2 or len(method) != 1 or len(cipher) != 1 or len(method[0]):
            raise ValueError("the EPUB encryption descriptor is ambiguous")
        refs = cipher[0].findall("./{*}CipherReference")
        if len(cipher[0]) != 1 or len(refs) != 1 or len(refs[0]):
            raise ValueError("the EPUB encryption descriptor is ambiguous")
        target = _resource_path(refs[0].get("URI", ""))
        bindings = declarations.get(target, set())
        if (
            target in protection
            or not bindings
            or any(
                media not in _FONT_MEDIA_TYPES or not uid for _, media, uid in bindings
            )
            or PurePosixPath(target).suffix.lower()
            not in {".ttf", ".otf", ".woff", ".woff2"}
            or target not in files
            or not files[target].file_size
        ):
            raise ValueError(
                f"EPUB encryption does not name an embedded font: {target}"
            )
        with archive.open(files[target]) as stream:
            prefix = stream.read(64)
            if prefix.lstrip().startswith(b"<"):
                raise ValueError(
                    f"EPUB font declaration conflicts with its resource: {target}"
                )
            digest = hashlib.sha256(prefix)
            while chunk := stream.read(1 << 16):
                digest.update(chunk)
        protection[target] = (method[0].get("Algorithm"), digest.hexdigest(), bindings)
    return protection


def _safe_zip(path):
    with zipfile.ZipFile(path) as archive:
        files = {}
        encryption = []
        for entry in archive.infolist():
            name = PurePosixPath(entry.filename)
            if (
                not name.parts
                or name.is_absolute()
                or ".." in name.parts
                or "\\" in entry.filename
                or str(name) in files
                or entry.external_attr >> 28 == 10
            ):
                raise ValueError(f"unsafe EPUB archive member: {entry.filename!r}")
            if entry.flag_bits & 1:
                raise ValueError("EPUB archive contains encrypted members")
            files[str(name)] = entry
            normalized = str(name).lower()
            if normalized == "meta-inf/signatures.xml":
                raise ValueError("signed EPUBs are held for review")
            if normalized in {"meta-inf/rights.xml", "meta-inf/sinf.xml"}:
                raise ValueError("the EPUB declares protected rights")
            if normalized == "meta-inf/encryption.xml":
                encryption.append(entry)
        if "META-INF/container.xml" not in archive.namelist():
            raise ValueError("the EPUB has no META-INF/container.xml")
        if len(encryption) > 1:
            raise ValueError("the EPUB has multiple encryption descriptors")
        if encryption:
            return _font_protection(archive, encryption[0], files)
        return {}


def _prepare(executable, temp, original, book, cover, options, conversion):
    from cquarry.helpers import unpipe_author

    if options["insert_replace_cover"] and (cover is None or not cover.is_file()):
        raise ValueError("no cover image is available for this book")
    temp.mkdir()
    candidate = temp / "book.epub"
    with original.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    shutil.copyfile(original, candidate)
    with candidate.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("the EPUB changed while being staged")
    protection = _safe_zip(candidate)
    cover_copy = None
    if cover:
        cover_copy = temp / "cover.jpg"
        shutil.copyfile(cover, cover_copy)
    request = temp / "request.json"
    response = temp / "response.json"
    request.write_text(
        json.dumps(
            {
                "book": (
                    {
                        **{field: book.get(field) for field in METADATA_FIELDS},
                        # Calibre stores "Last| First" internally; the
                        # EPUB metadata and jackets must carry the display
                        # comma form (#161).
                        "authors": [
                            unpipe_author(author) for author in book["authors"]
                        ],
                    }
                    if book
                    else None
                ),
                "custom": book["custom"] if book else {},
                "epub": str(candidate),
                "cover": str(cover_copy) if cover_copy else None,
                "options": options,
                "conversion": conversion,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    worker = Path(__file__).with_name("calibre_worker.py")
    outcome = subprocess.run(
        [executable, "-e", str(worker), "--", str(request), str(response)],
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
        timeout=600,
        env={
            **os.environ,
            "CALIBRE_CONFIG_DIRECTORY": str(temp / "config"),
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    )
    if outcome.returncode or not response.is_file():
        details = [
            lines[-1]
            for stream in (outcome.stderr, outcome.stdout)
            if (lines := (stream or "").strip().splitlines())
        ]
        raise ValueError("\n".join(details) or "Calibre returned no transform result")
    try:
        changed = json.loads(response.read_text(encoding="utf-8"))["changed"]
    except (KeyError, TypeError, ValueError) as exc:
        # A malformed response.json is that book's failure (#161): the
        # decode and the missing key both surface through _EPUB_ERRORS.
        raise ValueError(f"malformed Calibre worker response: {exc}") from exc
    if changed:
        if _safe_zip(candidate) != protection:
            raise ValueError("the transformation changed protected EPUB resources")
        with zipfile.ZipFile(candidate) as archive:
            if member := archive.testzip():
                raise ValueError(
                    f"transformed EPUB member failed CRC verification: {member}"
                )
    return candidate, digest, changed


def _custom_metadata(db, book_id):
    custom = {}
    for column in db.get_custom_columns().values():
        datatype = column["datatype"]
        if datatype == "composite":
            continue
        label = f"#{column['label']}"
        # A names column's UI separator is &, the writer's own rule.
        separator = "&" if (column.get("display") or {}).get("is_names") else ","
        result = {
            "name": column["name"],
            "datatype": datatype,
            "display": column["display"],
            "is_multiple": (
                {
                    "cache_to_list": "|",
                    "ui_to_list": separator,
                    "list_to_ui": f"{separator} ",
                }
                if column["is_multiple"]
                else {}
            ),
            "#value#": db.field(book_id, label),
        }
        if datatype == "series":
            result["#extra#"] = db.field(book_id, f"{label}_index")
        custom[label] = result
    return custom


def _ids(context, args):
    if args.ids is not None:
        try:
            ids = {
                int(part)
                for token in args.ids
                for part in token.split(",")
                if part.strip()
            }
            if not ids:
                raise ValueError("empty selection")
            return sorted(ids)
        except ValueError as exc:
            raise ValueError("--ids needs comma-separated integers") from exc
    if args.search is None or not args.search.strip():
        raise ValueError("select books with --ids or a nonblank --search")
    from cquarry.search import ParseException

    try:
        return sorted(context.db.search(args.search))
    except ParseException as exc:
        raise ValueError(f"invalid --search: {exc}") from exc


def _same_path(first: Path, second: Path) -> bool:
    if first == second:
        return True
    try:
        return first.samefile(second)
    except FileNotFoundError:
        return False


# The reviewed-exception vocabulary (#130 remainder 1): operations whose
# whole point is to remove or rewrite text. A net-shrink hold is
# attributable to one of these when exactly one of them is enabled, and
# --allow-reviewed-loss turns that hold into an explicit, labeled
# approval instead of a gate comment. The flag never auto-approves: no
# flag, no install -- exactly as before.
REVIEWED_LOSS_OPERATIONS = {
    "remove_legacy_jackets": "legacy jacket removal deletes jacket pages by design",
    "remove_all_jackets": "jacket removal deletes jacket pages by design",
    "smarten_punctuation": "punctuation smartening rewrites quote glyphs by design",
    "remove_page_map": "page-number layer removal deletes page-number text by design",
    "remove_calibre_bookmarks": "Calibre bookmark removal deletes bookmark markup by design",
}


def _reviewed_loss_operation(options: dict) -> str | None:
    """The one reviewed-loss operation enabled on this run, or None
    (none enabled, or several: attribution must be unambiguous)."""
    enabled = [name for name in REVIEWED_LOSS_OPERATIONS if options.get(name)]
    return enabled[0] if len(enabled) == 1 else None


def _stale_candidate(payload: dict, candidate: Path) -> str | None:
    """The verified digest vs the bytes about to install (issue #130).

    The verify bridge records the candidate's sha256 at verification
    time; a candidate that changed afterwards (a shared scratch file
    rewritten mid-plan) would install bytes nobody verified. A
    verification that never ran (unavailable) carries no digest and
    degrades to its label as always -- the binding applies only when
    there is something to bind."""
    verified = (
        (payload.get("verification") or {}).get("candidate_sha256")
        if isinstance(payload.get("verification"), dict)
        else None
    )
    if not verified:
        return None
    with candidate.open("rb") as stream:
        current = hashlib.file_digest(stream, "sha256").hexdigest()
    if current != verified:
        return (
            "stale candidate: the bytes changed after bindery verified "
            "them; nothing verified is about to install"
        )
    return None


def _bindery_report(original: Path, candidate: Path) -> dict | str:
    """`bindery verify`'s report for the pair, or why there is none. The
    public verb is consumed as a command, never as code (issue #130)."""
    executable = shutil.which("bindery")
    if executable is None:
        return "unavailable (bindery not on PATH)"
    handle, raw = tempfile.mkstemp(prefix="cquarry-verify-", suffix=".json")
    os.close(handle)
    out_path = Path(raw)
    try:
        try:
            proc = subprocess.run(
                [
                    executable,
                    "verify",
                    str(original),
                    str(candidate),
                    "--max-rows",
                    "400",
                    "--json",
                    str(out_path),
                ],
                capture_output=True,
                text=True,
                timeout=600,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"unavailable (bindery verify failed: {exc})"
        if proc.returncode != 0 or not out_path.is_file():
            lines = proc.stderr.strip().splitlines()
            return f"unavailable ({lines[-1] if lines else f'exit {proc.returncode}'})"
        try:
            report = json.loads(out_path.read_text(encoding="utf-8"))["report"]
        except OSError, ValueError, KeyError:
            report = None
        if not isinstance(report, dict):
            return "unavailable (unreadable verify report)"
        return report
    finally:
        out_path.unlink(missing_ok=True)


def _content_holds(
    report: dict, structure: dict, options: dict, allow_reviewed_loss: bool
) -> tuple[dict, list[str]]:
    """Judge a verify report: the payload and every unexplained loss.

    Bindery's own link and contents-list rows are not used. It matches
    documents by their text, so an entry for an image-only page always reads
    as lost; :func:`compare_structure` compares those by name instead."""
    text = report.get("text") or {}
    assets = report.get("assets") or {}
    markup = report.get("markup") or {}
    metadata = report.get("metadata") or {}
    lost, added = text.get("lost") or [], text.get("added") or []
    lost_total = text.get("lost_total") or 0
    truncated = lost_total > len(lost)
    jackets = structure["jackets"]
    # Replacing a jacket rewrites its text by design. Neither side counts, so
    # a long new jacket cannot hide a loss elsewhere either.
    if options.get("add_replace_jacket"):
        lost = [row for row in lost if row.get("doc") not in jackets]
        added = [row for row in added if row.get("doc") not in jackets]
    added_total = text.get("added_total") or 0
    # Edits legitimately replace text (a jacket, smart quotes), so only a
    # net shrink holds. Truncated rows cannot be weighed by length.
    shrunk = sum(len(row.get("text", "")) for row in lost) > sum(
        len(row.get("text", "")) for row in added
    ) or (truncated and lost_total > added_total)
    missing_images = assets.get("missing_total") or 0

    rows = markup.get("losses") or []
    markup_lost = [row for row in rows if row.get("doc") not in jackets]
    unseen_markup = max(0, (markup.get("losses_total") or 0) - len(rows))
    before, after = metadata.get("source") or {}, metadata.get("candidate") or {}
    changed_fields = sorted(
        field
        for field in before.keys() | after.keys()
        if before.get(field) != after.get(field)
    )

    payload = {
        "verification": {
            "tool": "bindery verify",
            "verdict": report.get("verdict"),
            "lost_units": text.get("lost_total"),
            "added_units": text.get("added_total"),
            "restructured": text.get("restructured"),
            "reordered": text.get("reordered"),
            "missing_images": missing_images,
            "net_shrink": shrunk,
            "markup_compared": "markup" in report,
            "markup_losses": len(markup_lost) + unseen_markup,
            "metadata_changed": changed_fields,
            "candidate_sha256": (report.get("candidate") or {}).get("sha256"),
        }
    }
    holds = []
    if report.get("verdict") == "loss" and shrunk:
        operation = _reviewed_loss_operation(options)
        if allow_reviewed_loss and operation:
            payload["loss_review"] = {
                "operation": operation,
                "reason": REVIEWED_LOSS_OPERATIONS[operation],
            }
        else:
            holds.append("bindery verify reported content loss")
    if missing_images and not any(options.get(name) for name in IMAGE_OPERATIONS):
        holds.append(f"{missing_images} image(s) were removed")
    if markup_lost or unseen_markup:
        kinds = sorted({kind for row in markup_lost for kind in row.get("kinds", ())})
        holds.append(
            f"formatting was lost in {len(markup_lost) + unseen_markup} passage(s)"
            + (f" ({', '.join(kinds)})" if kinds else "")
        )
    if changed_fields and not options.get("update_metadata"):
        holds.append(f"package metadata changed ({', '.join(changed_fields)})")
    return payload, holds


def _epubcheck_errors(executable: str, path: Path) -> Counter:
    with TemporaryDirectory(prefix="cquarry-epubcheck-") as tmp:
        output = Path(tmp) / "report.json"
        subprocess.run(
            [executable, "--json", str(output), str(path)],
            capture_output=True,
            timeout=600,
            check=False,
        )
        messages = json.loads(output.read_text(encoding="utf-8"))["messages"]
    return Counter(
        (message["severity"], message["ID"])
        for message in messages
        if message["severity"] in ("ERROR", "FATAL")
    )


def _epubcheck_delta(original: Path, candidate: Path) -> tuple[dict, list[str]]:
    """Validator findings the edit introduced (issue #130)."""
    executable = shutil.which("epubcheck")
    if executable is None:
        return {"status": "unavailable (epubcheck not on PATH)"}, []
    try:
        before = _epubcheck_errors(executable, original)
        after = _epubcheck_errors(executable, candidate)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as e:
        return {"status": f"unavailable (epubcheck failed: {type(e).__name__})"}, []

    def codes(counts):
        return {code: count for (_, code), count in sorted(counts.items())}

    new = after - before
    report = {"status": "compared", "new": codes(new), "fixed": codes(before - after)}
    # A fatal error stops validation, so the original's other findings are
    # unknown and a "new" error may only have been hidden before.
    if any(severity == "FATAL" for severity, _ in before) and not any(
        severity == "FATAL" for severity, _ in new
    ):
        report["status"] = "inconclusive (the original has a fatal error)"
        return report, []
    if new:
        found = ", ".join(f"{code} x{count}" for code, count in codes(new).items())
        return report, [f"epubcheck found new errors ({found})"]
    return report, []


def _verify_candidate(original, candidate, args, options) -> tuple[dict, str | None]:
    """Everything known about a changed candidate, and why it is held."""
    structure = compare_structure(original, candidate, options)
    unexplained = [row for row in structure["losses"] if row["expected"] is None]
    payload = {
        "structure": {
            "documents": structure["documents"],
            "links": structure["links"],
            "lost": unexplained[:_MAX_LOSS_ROWS],
            "lost_total": len(unexplained),
            "expected": [row for row in structure["losses"] if row["expected"]][
                :_MAX_LOSS_ROWS
            ],
            "expected_total": len(structure["losses"]) - len(unexplained),
        }
    }
    holds = []
    if unexplained:
        first = unexplained[0]
        where = f"{first['source']} -> {first['target']}".removesuffix(" -> None")
        kinds = Counter(row["kind"] for row in unexplained)
        holds.append(
            "the edit removed "
            + ", ".join(f"{count} {kind}(s)" for kind, count in sorted(kinds.items()))
            + f" (first: {where})"
        )
    report = _bindery_report(original, candidate)
    if isinstance(report, str):
        payload["verification"] = report
    else:
        content, content_holds = _content_holds(
            report, structure, options, args.allow_reviewed_loss
        )
        payload.update(content)
        holds = content_holds + holds
        if stale := _stale_candidate(payload, candidate):
            holds.append(stale)
    if args.epubcheck:
        payload["epubcheck"], new_errors = _epubcheck_delta(original, candidate)
        holds += new_errors
    if holds:
        payload.pop("loss_review", None)
    return payload, "; ".join(holds) or None


def _verification_label(payload: dict) -> str:
    verification = payload.get("verification")
    if isinstance(verification, dict):
        return f"bindery {verification['verdict']}"
    return str(verification)


@contextlib.contextmanager
def _json_report(context, args):
    output = (
        context.open_output(args.json)
        if args.json
        else contextlib.nullcontext((None, None))
    )
    with output as (stream, _):

        def encode(payload):
            text = json.dumps(payload, ensure_ascii=False)
            if stream is not None:
                print(text, file=stream)
                stream.flush()
            return text

        yield encode


def _validate_standalone_paths(context, original, destination):
    if any(
        path.is_relative_to(context.library_dir)
        or any((parent / "metadata.db").is_file() for parent in path.parents)
        for path in (original, destination)
    ):
        raise ValueError("use --ids for EPUBs inside a Calibre library")
    if original.suffix.lower() != ".epub" or destination.suffix.lower() != ".epub":
        raise ValueError("standalone input and output must be EPUB paths")


def _validate_standalone_options(options, cover):
    if options["update_metadata"] or options["add_replace_jacket"]:
        raise ValueError(
            "--update-metadata and --add-replace-jacket need library metadata"
        )
    if options["insert_replace_cover"] and cover is None:
        raise ValueError(
            "--insert-replace-cover requires --cover with a standalone EPUB"
        )
    if cover is not None and not cover.expanduser().is_file():
        raise ValueError("--cover needs a readable image file")


def _plan_standalone(context, args):
    original = args.file[0].expanduser().resolve()
    destination = original
    if args.output is not None:
        path = args.output.expanduser()
        destination = _export_directory(path.parent) / path.name
        if destination == original or destination.exists(follow_symlinks=False):
            raise ValueError("the standalone output must be a new file")
    _validate_standalone_paths(context, original, destination)
    if not original.is_file():
        raise ValueError("input is not a regular EPUB file")
    return original, destination


def _install_standalone(candidate, digest, original, destination):
    if destination.parent.resolve() != destination.parent:
        raise ValueError("the export directory changed after planning")
    with original.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("the EPUB changed after planning")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".cquarry-epub-", dir=destination.parent) as stage:
        staged = Path(stage) / "replacement.epub"
        shutil.copyfile(candidate, staged)
        shutil.copymode(original, staged)
        with staged.open("rb") as stream:
            os.fsync(stream.fileno())
        if destination != original:
            # Publish atomically without replacing a file created after planning.
            try:
                os.link(staged, destination)
            except OSError as exc:
                if exc.errno not in (errno.EOPNOTSUPP, errno.EPERM, errno.EXDEV):
                    raise
                mode = stat.S_IMODE(staged.stat().st_mode)
                fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    with os.fdopen(fd, "wb") as output, staged.open("rb") as source:
                        shutil.copyfileobj(source, output)
                        output.flush()
                        os.fchmod(output.fileno(), mode)
                        os.fsync(output.fileno())
                except BaseException:
                    destination.unlink(missing_ok=True)
                    raise
        else:
            os.replace(staged, original)


def _standalone(context, args, paths, executable, options, conversion):
    original, destination = paths
    error_code = 1
    try:
        with TemporaryDirectory(prefix="cquarry-modify-epub-") as tmp:
            candidate, digest, changed = _prepare(
                executable,
                Path(tmp) / "epub",
                original,
                None,
                args.cover.expanduser().resolve() if args.cover else None,
                options,
                conversion,
            )
            payload = {
                "path": str(original),
                "output": str(destination),
                "changed": changed,
            }
            error_code = 2
            held = None
            with _json_report(context, args) as encode:
                if changed:
                    verification, held = _verify_candidate(
                        original, candidate, args, options
                    )
                    payload.update(verification)
                    if held:
                        payload["held"] = held
                report_text = encode(payload)
                if not context.dry_run and changed and held is None:
                    error_code = 1
                    _install_standalone(candidate, digest, original, destination)
                    error_code = 2
    except _EPUB_ERRORS as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return error_code
    if args.format == "json":
        print(report_text)
    elif held is not None:
        print(
            f"{original}: HELD ({held}; verification: {_verification_label(payload)})"
        )
    elif changed:
        print(f"{original}: changed (verification: {_verification_label(payload)})")
    else:
        print(f"{original}: unchanged")
    return 1 if held is not None else 0


def _export_directory(directory):
    directory = directory.expanduser().absolute()
    ancestor = next(
        (
            path
            for path in (directory, *directory.parents)
            if path.exists(follow_symlinks=False)
        ),
        None,
    )
    if ancestor is None or not ancestor.is_dir():
        raise ValueError(f"export directory has a non-directory path: {directory}")
    return directory.resolve()


def _plan_exports(context, args):
    if not args.file or args.output is not None:
        raise ValueError(
            "--export-dir requires --file and cannot be used with --output"
        )
    directory = _export_directory(args.export_dir)

    inputs = [(path.name, path.expanduser().resolve()) for path in args.file]
    originals = {original for _, original in inputs}
    exports = []
    destinations = set()
    for basename, original in inputs:
        destination = directory / basename
        _validate_standalone_paths(context, original, destination)
        if destination in destinations:
            raise ValueError(f"duplicate export destination: {destination}")
        if destination in originals or destination.exists(follow_symlinks=False):
            raise ValueError(
                f"export destination already exists or names an input: {destination}"
            )
        destinations.add(destination)
        exports.append((original, destination))

    for path in (args.json, args.save_preset):
        if path is None:
            continue
        target = path.expanduser().resolve()
        if any(
            dest.is_relative_to(target) or target.is_relative_to(dest)
            for dest in destinations
        ):
            raise ValueError(f"report or preset path overlaps an EPUB export: {target}")
    return exports


def _batch_export(context, args, exports, executable, options, conversion):
    results = []
    try:
        cover = args.cover.expanduser().resolve() if args.cover else None
        with _json_report(context, args) as encode:
            for original, destination in exports:
                row = {"path": str(original), "output": str(destination)}
                results.append(row)
                try:
                    if not original.is_file():
                        raise ValueError("input is not a regular EPUB file")
                    with TemporaryDirectory(prefix="cquarry-modify-epub-") as tmp:
                        candidate, digest, changed = _prepare(
                            executable,
                            Path(tmp) / "epub",
                            original,
                            None,
                            cover,
                            options,
                            conversion,
                        )
                        held = None
                        if changed:
                            verification, held = _verify_candidate(
                                original, candidate, args, options
                            )
                            row.update(verification)
                        if not changed:
                            row["status"] = "skipped"
                        elif held:
                            row.update(status="held", held=held)
                        elif context.dry_run:
                            row["status"] = "planned"
                        else:
                            _install_standalone(
                                candidate, digest, original, destination
                            )
                            row["status"] = "completed"
                except _EPUB_ERRORS as exc:
                    row.update(status="failed", error=str(exc) or type(exc).__name__)

            report_text = encode({"dry_run": context.dry_run, "files": results})
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    failures = sum(row["status"] in ("failed", "held") for row in results)
    if args.format == "json":
        print(report_text)
    else:
        for row in results:
            problem = row.get("error") or row.get("held")
            if context.dry_run or not args.quiet or problem:
                detail = f" ({problem})" if problem else ""
                print(f"{row['path']} -> {row['output']}: {row['status']}{detail}")
        if args.quiet and not context.dry_run:
            print(f"exports: {len(results)} file(s), {failures} failed or held")
    return int(failures > 0)


def _modify_parser():
    parser = argparse.ArgumentParser(
        prog="cquarry plugin run modify_epub modify", allow_abbrev=False
    )
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument(
        "--ids", "--id", action="append", help="comma-separated book IDs (repeatable)"
    )
    selection.add_argument("--search")
    selection.add_argument(
        "--file",
        type=Path,
        action="append",
        default=[],
        help="standalone EPUB outside the library (repeatable with --export-dir)",
    )
    parser.add_argument(
        "--output", type=Path, help="new EPUB path for single-file apply"
    )
    parser.add_argument(
        "--export-dir", type=Path, help="directory for new standalone batch exports"
    )
    parser.add_argument("--cover", type=Path, help="cover image for standalone apply")
    parser.add_argument("--preset", type=Path, help="JSON file with saved options")
    parser.add_argument(
        "--save-preset", type=Path, help="write the selected options to a JSON file"
    )
    parser.add_argument(
        "--extra-css", type=Path, help="stylesheet for --append-extra-css"
    )
    parser.add_argument("--margin-top", type=float)
    parser.add_argument("--margin-right", type=float)
    parser.add_argument("--margin-bottom", type=float)
    parser.add_argument("--margin-left", type=float)
    parser.add_argument("--output-profile")
    parser.add_argument(
        "--save-original", action=argparse.BooleanOptionalAction, default=None
    )
    parser.add_argument(
        "--allow-reviewed-loss",
        action="store_true",
        help="let a net-shrink hold become an explicit reviewed-loss install "
        "when exactly one loss-by-design operation is enabled (remove-"
        "legacy-jackets, remove-all-jackets, smarten-punctuation, remove-"
        "page-map, remove-calibre-bookmarks); without this flag the hold "
        "stands exactly as before",
    )
    parser.add_argument(
        "--epubcheck",
        action="store_true",
        help="validate the original and the edited copy with epubcheck, and "
        "hold an edit that introduces errors",
    )
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument(
        "--json", type=Path, metavar="FILE", help="also write the JSON report"
    )
    parser.add_argument("--quiet", action="store_true", help="suppress detailed output")
    for operation in OPERATIONS:
        parser.add_argument(
            "--" + operation.replace("_", "-"),
            action=argparse.BooleanOptionalAction,
            default=None,
        )
    return parser


def _load_options(args):
    preset = (
        json.loads(args.preset.expanduser().read_text(encoding="utf-8"))
        if args.preset
        else {}
    )
    if not isinstance(preset, dict) or any(
        key not in OPERATIONS or not isinstance(value, bool)
        for key, value in preset.items()
    ):
        raise ValueError("the preset must map known operation names to booleans")
    options = {
        name: getattr(args, name)
        if getattr(args, name) is not None
        else preset.get(name, False)
        for name in OPERATIONS
    }
    conversion = {
        "page_setup": {
            field: value
            for field in (
                "margin_left",
                "margin_right",
                "margin_top",
                "margin_bottom",
                "output_profile",
            )
            if (value := getattr(args, field)) is not None
        },
    }
    if args.extra_css:
        conversion["look_and_feel"] = {
            "extra_css": args.extra_css.expanduser().read_text(encoding="utf-8")
        }
    return options, conversion


def modify(context, argv):
    parser = _modify_parser()
    args = parser.parse_args(argv)
    for margin in ("margin_top", "margin_right", "margin_bottom", "margin_left"):
        value = getattr(args, margin)
        if value is not None and not math.isfinite(value):
            print(
                f"ERROR: --{margin.replace('_', '-')} must be finite", file=sys.stderr
            )
            return 2
    try:
        exports = _plan_exports(context, args) if args.export_dir is not None else []
        if not exports and len(args.file) > 1:
            raise ValueError("repeating --file requires --export-dir")
        standalone = (
            _plan_standalone(context, args) if args.file and not exports else None
        )
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    epub_paths = (
        [path for pair in exports for path in pair] if exports else standalone or ()
    )

    try:
        if args.json:
            path = args.json.expanduser()
            resolved = path.resolve()
            library = context.library_dir.resolve()
            if resolved.is_relative_to(library) or (
                path.parent.resolve() / path.name
            ).is_relative_to(library):
                raise ValueError("report destination is inside the library")
            protected = (
                *epub_paths,
                args.cover,
                args.preset,
                args.save_preset,
                args.extra_css,
            )
            if any(
                _same_path(resolved, item.expanduser().resolve())
                for item in protected
                if item is not None
            ):
                raise ValueError(
                    "the JSON report needs a separate path from inputs and other outputs"
                )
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
    try:
        if not args.file and (args.output or args.cover):
            parser.error("--output and --cover require a standalone --file")
        try:
            selected = [] if args.file else _ids(context, args)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        options, conversion = _load_options(args)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if not any(options.values()):
        parser.error("select at least one EPUB operation")
    if options["append_extra_css"] and not args.extra_css:
        parser.error("--append-extra-css requires --extra-css FILE")
    if args.file:
        try:
            _validate_standalone_options(options, args.cover)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
    target = None
    if args.save_preset:
        try:
            path = args.save_preset.expanduser()
            target = path.resolve()
            library = context.library_dir.resolve()
            if target.is_relative_to(library) or (
                path.parent.resolve() / path.name
            ).is_relative_to(library):
                raise ValueError("the preset output must be outside the library")
            if any(
                _same_path(target, item.expanduser().resolve())
                for item in (*epub_paths, args.cover, args.extra_css)
                if item is not None
            ):
                raise ValueError(
                    "the preset output needs a separate path from the EPUB, cover and stylesheet"
                )
        except (OSError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
    executable = shutil.which("calibre-debug")
    if executable is None and (args.file or selected):
        print("ERROR: calibre-debug is required for Modify EPUB.", file=sys.stderr)
        return 2
    if target is not None:
        try:
            with context.open_output(target) as (stream, _):
                json.dump(options, stream, indent=2)
                stream.write("\n")
        except (OSError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2

    if args.file:
        if args.save_original is not None:
            print(
                "WARNING: --save-original and --no-save-original apply only to catalogued books",
                file=sys.stderr,
            )
        if exports:
            return _batch_export(
                context, args, exports, executable, options, conversion
            )
        return _standalone(context, args, standalone, executable, options, conversion)

    return _modify_catalogued(context, args, selected, executable, options, conversion)


def _modify_catalogued(context, args, selected, executable, options, conversion):
    actions = []
    results = []
    needs_cover = any(
        options[name] for name in ("update_metadata", "insert_replace_cover")
    )
    needs_custom = options["update_metadata"] or options["add_replace_jacket"]
    with TemporaryDirectory(prefix="cquarry-modify-epub-") as tmp:
        for book_id in selected:
            book = context.db.get_book(book_id, include_comments=True)
            outcome = {"id": book_id}
            results.append(outcome)
            original = None
            if book is not None:
                try:
                    original = context.format_paths(book_id).get("EPUB")
                except ValueError as exc:
                    # A malformed or symlinked format row is that book's
                    # error, not a whole-batch crash (#160).
                    outcome["error"] = f"invalid catalogued format path ({exc})"
                    continue
            if original is None or not original.is_file():
                outcome["error"] = "no catalogued EPUB"
                continue
            staged = Path(tmp) / str(book_id)
            retain_stage = False
            try:
                cover_path = context.db.get_cover_path(book_id) if needs_cover else None
                cover = Path(cover_path) if cover_path else None
                book["custom"] = (
                    _custom_metadata(context.db, book_id) if needs_custom else {}
                )
                candidate, digest, changed = _prepare(
                    executable,
                    staged,
                    original,
                    book,
                    cover,
                    options,
                    conversion,
                )
                outcome["changed"] = changed
                if changed:
                    # #130: a held copy is a failed book, and the abort gate
                    # below cancels the whole plan.
                    verification, held = _verify_candidate(
                        original, candidate, args, options
                    )
                    outcome.update(verification)
                    if held:
                        outcome["error"] = f"held: {held}"
                        continue
                    actions.append(
                        context.plan.plan_replace_format(
                            book_id,
                            "EPUB",
                            candidate,
                            expected_digest=digest,
                            preserve_original=args.save_original is not False,
                        )
                    )
                    retain_stage = True
            except _EPUB_ERRORS as exc:
                outcome["error"] = str(exc)
            finally:
                if not retain_stage:
                    shutil.rmtree(staged, ignore_errors=True)
        aborted = any("error" in row for row in results)
        if aborted:
            # Nothing to apply: the cancellation report goes out as-is.
            payload = {"books": results, "planned_actions": 0, "aborted": True}
            try:
                with _json_report(context, args) as encode:
                    report_text = encode(payload)
            except (OSError, ValueError) as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return 2
            if args.format == "json":
                print(report_text)
            else:
                for row in results:
                    if "error" in row or not args.quiet:
                        print(f"#{row['id']}: {row.get('error') or 'unchanged'}")
                print("Batch cancelled because one or more EPUBs failed.")
            return 1
        # The WriteGate apply runs BEFORE the report is emitted (#161):
        # a failed apply must be reflected in the saved --json file and
        # the stdout payload, never reported as a success after the fact.
        apply_code = 0
        if actions and not context.dry_run:
            output = (
                contextlib.redirect_stdout(sys.stderr)
                if args.format == "json"
                else contextlib.nullcontext()
            )
            with output:
                apply_code = context.write.apply(
                    context.db_path,
                    actions,
                    backup_dir=context.backup_dir,
                    quiet=args.quiet or args.format == "json",
                )
        payload = {
            "books": results,
            "planned_actions": len(actions),
            "applied": apply_code == 0 and not context.dry_run,
            "exit_code": apply_code,
        }
        try:
            with _json_report(context, args) as encode:
                report_text = encode(payload)
        except (OSError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        if args.format == "json":
            print(report_text)
            return apply_code
        for row in results:
            if "error" in row or not args.quiet:
                detail = row.get("error") or (
                    "changed" if row["changed"] else "unchanged"
                )
                print(f"#{row['id']}: {detail}")
        if apply_code == 0:
            if context.dry_run:
                print(f"{len(actions)} planned replacement(s)")
            else:
                print(f"applied {len(actions)} replacement(s)")
        else:
            print(
                f"ERROR: the catalog write failed (exit {apply_code}); "
                "the report reflects the failure",
                file=sys.stderr,
            )
        return apply_code


def register(context):
    return {"modify": modify}
