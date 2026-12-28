"""Inspect or compress PDF formats with Ghostscript."""

import argparse
import contextlib
import errno
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from vir_tui import core as ui

# Ghostscript pdfwrite quality presets:
#   screen   72 dpi  smallest, low quality (web preview)
#   ebook    150 dpi sweet spot for screen reading
#   printer  300 dpi laser printer quality
#   prepress 300 dpi commercial print quality
PRESETS = ("screen", "ebook", "printer", "prepress")

# Seconds a structural probe (pdfinfo / pdfdetach / pdfimages) gets before it is
# treated as unreadable. Ghostscript itself is deliberately NOT bounded: a
# legitimate 1 GB sourcebook takes many minutes, and killing that mid-convert is
# the wrong answer. Only the cheap inspection reads are capped, so one damaged
# file cannot wedge a whole --inspect sweep.
PROBE_TIMEOUT = 120


def fmt_size(n: int) -> str:
    if n >= 1 << 30:
        return f"{n / (1 << 30):.2f} GB"
    if n >= 1 << 20:
        return f"{n / (1 << 20):.1f} MB"
    return f"{n / 1024:.1f} KB"


def _probe_pdf(tool, path, *options):
    if not (executable := shutil.which(tool)):
        return None
    try:
        return subprocess.run(
            [executable, *options, str(path)],
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
            timeout=PROBE_TIMEOUT,
            env={**os.environ, "LC_ALL": "C"},
        )
    except OSError, subprocess.SubprocessError:
        return None


def _page_texts(path: Path) -> list[str] | None:
    """Ordered per-page text via pdftotext (form-feed separated); None
    when the tool is missing or fails. Never raises."""
    probe = _probe_pdf("pdftotext", path, "-enc", "UTF-8")
    if probe is None or probe.returncode:
        return None
    pages = probe.stdout.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    return pages


def _lost_text_pages(original: list[str], candidate: list[str]) -> list[int]:
    """Pages where the candidate lost substantial text the original had
    (#131): normalized length halved, or text gone entirely. Positional,
    so reordered pages surface as loss on the pages that moved."""
    lost = []
    for index, (before, after) in enumerate(zip(original, candidate), 1):
        before_norm = " ".join(before.split())
        after_norm = " ".join(after.split())
        if before_norm and (not after_norm or len(after_norm) * 2 < len(before_norm)):
            lost.append(index)
    return lost


def _reading_copy_preflight(path):
    info = _probe_pdf("pdfinfo", path)
    if info is None or info.returncode or info.stderr.strip():
        return None, "pdfinfo could not establish the input PDF profile"
    fields = {}
    for line in info.stdout.splitlines():
        name, separator, value = line.partition(":")
        if separator:
            fields[name] = value.strip()
    for name, value in (
        ("Encrypted", "no"),
        ("Form", "none"),
        ("JavaScript", "no"),
        ("Tagged", "no"),
    ):
        if fields.get(name) != value:
            return None, f"input PDF has an unsupported or unknown {name} profile"
    pages = fields.get("Pages", "")
    if not re.fullmatch(r"[1-9][0-9]*", pages):
        return None, "pdfinfo could not establish the input page count"

    signatures = _probe_pdf("pdfsig", path, "-nocert", "-no-ocsp")
    if (
        signatures is None
        or signatures.returncode not in (0, 2)
        or signatures.stderr.strip()
        or not signatures.stdout.strip().endswith(" does not contain any signatures")
    ):
        return None, "the input PDF is signed or its signature status is unknown"

    attachments = _probe_pdf("pdfdetach", path, "-list")
    if (
        attachments is None
        or attachments.returncode
        or attachments.stderr.strip()
        or attachments.stdout.strip() != "0 embedded files"
    ):
        return None, "the input PDF has attachments or attachment status is unknown"
    return int(pages), None


def _hold(report, reason):
    report.update(status="held", reason=reason)
    print(f"Held: {reason}", file=sys.stderr)
    return 1


def _pdfinfo_fields(path: Path) -> list[tuple[str, str]]:
    executable = shutil.which("pdfinfo")
    if not executable:
        return []
    try:
        out = subprocess.check_output(
            [executable, str(path)],
            stderr=subprocess.DEVNULL,
            text=True,
            errors="replace",
            timeout=PROBE_TIMEOUT,
            env={**os.environ, "LC_ALL": "C"},
        )
    except OSError, subprocess.SubprocessError:
        return []
    fields = []
    for line in out.splitlines():
        name, separator, value = line.partition(":")
        if separator:
            fields.append((name, value.strip()))
    return fields


def page_count(path: Path) -> int | None:
    """Return PDF page count via pdfinfo if available; else None (skip the check)."""
    for name, value in _pdfinfo_fields(path):
        if name == "Pages":
            try:
                return int(value)
            except ValueError:
                return None
    return None


def pdf_features(path: Path) -> dict:
    """Inspect a PDF's structural features via pdfinfo / pdfimages / pdfdetach.
    Returns a dict; values are None when the underlying tool isn't available or
    the field is absent. Never raises."""
    f: dict = {
        "size": None,
        "pages": None,
        "optimized": None,
        "form": None,  # 'AcroForm', 'XFA', or 'none'
        "javascript": None,  # True / False
        "attachments": None,
        "avg_dpi": None,
        "image_count": None,
        "tagged": None,
    }
    try:
        f["size"] = path.stat().st_size
    except OSError:
        return f

    try:
        for name, value in _pdfinfo_fields(path):
            key = name.strip()
            if key == "Pages":
                if value.isdecimal():
                    f["pages"] = int(value)
            elif key == "Optimized":
                f["optimized"] = value.lower() == "yes"
            elif key == "Form":
                f["form"] = value
            elif key == "JavaScript":
                f["javascript"] = value.lower() == "yes"
            elif key == "Tagged":
                f["tagged"] = value.lower() == "yes"
    except ValueError:
        pass

    pdfdetach = shutil.which("pdfdetach")
    if pdfdetach:
        try:
            out = subprocess.check_output(
                [pdfdetach, "-list", str(path)],
                stderr=subprocess.DEVNULL,
                text=True,
                errors="replace",
                timeout=PROBE_TIMEOUT,
                env={**os.environ, "LC_ALL": "C"},
            )
            # Count entries; pdfdetach prefixes "0 embedded files" or a numbered list
            for line in out.splitlines():
                s = line.strip()
                if not s:
                    continue
                if s.split()[0].isdigit() and "embedded files" in s:
                    f["attachments"] = int(s.split()[0])
                    break
        except OSError, ValueError, subprocess.SubprocessError:
            pass

    pdfimages = shutil.which("pdfimages")
    if pdfimages:
        try:
            out = subprocess.check_output(
                [pdfimages, "-list", str(path)],
                stderr=subprocess.DEVNULL,
                text=True,
                errors="replace",
                timeout=PROBE_TIMEOUT,
                env={**os.environ, "LC_ALL": "C"},
            )
            dpis: list[int] = []
            for line in out.splitlines()[2:]:  # skip 2 header lines
                cols = line.split()
                if len(cols) < 14:
                    continue
                # x-ppi at column 12 (0-indexed) in poppler-utils
                try:
                    x_ppi = int(cols[12])
                    if x_ppi > 0:
                        dpis.append(x_ppi)
                except ValueError, IndexError:
                    continue
            f["image_count"] = len(dpis)
            if dpis:
                f["avg_dpi"] = sum(dpis) // len(dpis)
        except OSError, ValueError, subprocess.SubprocessError:
            pass

    return f


def recommend(features: dict) -> tuple[str, str]:
    """Return (verdict, rationale) based on the feature report.
    verdict in: 'ebook', 'printer', 'skip-small', 'skip-optimized',
                'skip-already-low-dpi', 'manual'."""
    if features["size"] is None:
        return "manual", "file size unavailable"
    size_mb = features["size"] / (1 << 20)
    if size_mb < 50:
        return "skip-small", f"only {size_mb:.0f} MB, not worth the round-trip"

    form = (features["form"] or "").lower()
    has_form = form not in ("", "none")
    has_js = bool(features["javascript"])
    has_attachments = (features["attachments"] or 0) > 0
    optimized = features["optimized"]
    dpi = features["avg_dpi"]

    risks: list[str] = []
    if has_form:
        risks.append(f"form fields ({features['form']}) flatten on compression")
    if has_js:
        risks.append("JavaScript actions drop on compression")
    if has_attachments:
        risks.append(f"{features['attachments']} embedded file(s) may drop")

    if dpi is None:
        return (
            "manual",
            "no raster images detected; inspect manually before compressing",
        )

    if optimized is True and size_mb < 200 and dpi <= 200:
        return "skip-optimized", "already optimized at moderate DPI; little to gain"

    if dpi < 150:
        return (
            "skip-already-low-dpi",
            f"avg image DPI is {dpi}; already at /ebook level",
        )

    if risks:
        # Form/JS/attachments make /printer safer (still big savings, less aggressive)
        rationale = "; ".join(risks) + "; use /printer to keep more headroom"
        return "printer", rationale

    if dpi >= 250:
        est = int(100 * (1 - (150 / dpi) ** 2))
        return "ebook", f"avg image DPI {dpi}; /ebook should shrink raster ~{est}%"
    return "printer", f"avg image DPI {dpi}; modest savings with /printer is safer"


def inspect_one(path: Path, brief: bool = False) -> dict:
    f = pdf_features(path)
    verdict, why = recommend(f)
    f["verdict"] = verdict
    f["rationale"] = why
    if not brief:
        ui.tqdm.write(f"{ui.BOLD}{path}{ui.RESET}")
        size = fmt_size(f["size"]) if f["size"] is not None else "unavailable"
        ui.tqdm.write(f"  size:           {size}")
        ui.tqdm.write(f"  pages:          {f['pages']}")
        ui.tqdm.write(f"  optimized:      {f['optimized']}")
        ui.tqdm.write(f"  form:           {f['form']}")
        ui.tqdm.write(f"  javascript:     {f['javascript']}")
        ui.tqdm.write(f"  attachments:    {f['attachments']}")
        ui.tqdm.write(
            f"  images:         {f['image_count']}  (avg {f['avg_dpi']} DPI)"
            if f["avg_dpi"]
            else f"  images:         {f['image_count']}"
        )
        ui.tqdm.write(f"  verdict:        {verdict}")
        ui.tqdm.write(f"  rationale:      {why}")
        ui.tqdm.write("")
    return f


def inspect_path(
    target: Path,
    min_size_mb: int,
    *,
    machine: bool = False,
    report_path: Path | None = None,
):
    """Inspect a single PDF or every PDF in a directory tree above the size threshold."""
    if target.is_file():
        features = inspect_one(target, brief=machine)
        return [{"path": str(target), **features}]
    min_bytes = min_size_mb * (1 << 20)
    pdfs: list[tuple[int, Path]] = []
    report_stat = report_path.stat() if report_path and report_path.is_file() else None
    candidates = list(target.rglob("*.pdf", case_sensitive=False))
    if not machine:
        candidates = ui.tqdm(candidates, desc=ui.info("Finding PDFs"))
    for p in candidates:
        if not p.is_file():
            continue
        try:
            input_stat = p.stat()
        except OSError:
            continue
        if report_stat is not None and os.path.samestat(input_stat, report_stat):
            raise ValueError("the JSON report path names an input PDF")
        sz = input_stat.st_size
        if sz >= min_bytes:
            pdfs.append((sz, p))
    pdfs.sort(reverse=True)
    if machine:
        return [
            {"path": str(path), **inspect_one(path, brief=True)} for _, path in pdfs
        ]

    ui.tqdm.write(
        f"{ui.BOLD}Inspecting {len(pdfs)} PDF(s) over {min_size_mb} MB under {target}{ui.RESET}\n"
    )
    summary: dict[str, list[tuple[Path, dict]]] = {}
    files = []
    for _, p in ui.tqdm(pdfs, desc=ui.info("Inspecting PDFs")):
        f = inspect_one(p, brief=False)
        summary.setdefault(f["verdict"], []).append((p, f))
        files.append({"path": str(p), **f})

    ui.tqdm.write(f"{ui.BOLD}=== Summary by verdict ==={ui.RESET}")
    total_save_ebook = 0
    total_save_printer = 0
    for v in (
        "ebook",
        "printer",
        "skip-already-low-dpi",
        "skip-optimized",
        "skip-small",
        "manual",
    ):
        if v not in summary:
            continue
        ui.tqdm.write(f"\n[{v}] ({len(summary[v])} file(s))")
        for p, f in summary[v]:
            est_pct = 0
            if v == "ebook" and f["avg_dpi"]:
                est_pct = int(100 * (1 - (150 / f["avg_dpi"]) ** 2))
                est_save = int(f["size"] * est_pct / 100 * 0.85)  # 85% raster heuristic
                total_save_ebook += est_save
            if v == "printer" and f["avg_dpi"]:
                if f["avg_dpi"] > 300:
                    est_pct = int(100 * (1 - (300 / f["avg_dpi"]) ** 2))
                else:
                    est_pct = 30
                est_save = int(f["size"] * est_pct / 100 * 0.75)
                total_save_printer += est_save
            label = f"~{est_pct}% est" if est_pct else "..."
            size = fmt_size(f["size"]) if f["size"] is not None else "unavailable"
            ui.tqdm.write(f"  {size:>10}  {label:>10}  {p}")
    if total_save_ebook or total_save_printer:
        ui.tqdm.write("")
        if total_save_ebook:
            ui.tqdm.write(
                f"Estimated savings if /ebook on the 'ebook' bucket: ~{fmt_size(total_save_ebook)}"
            )
        if total_save_printer:
            ui.tqdm.write(
                f"Estimated savings if /printer on the 'printer' bucket: ~{fmt_size(total_save_printer)}"
            )

    return files


def _check_json_path(context, report, *protected):
    if report is None:
        return
    path = report.expanduser()
    # The usability checks run BEFORE any inspection (#159's contract,
    # mirrored here): a directory or an unwritable destination must fail
    # before the report is emitted, never after the whole tree ran.
    if path.is_dir():
        raise ValueError("--json needs a report file path, not a directory")
    if not path.parent.exists() or not path.parent.is_dir():
        raise ValueError("--json's parent directory is missing or not a directory")
    if not os.access(path.parent, os.W_OK):
        raise ValueError("--json's directory is not writable")
    library = context.library_dir.resolve()
    targets = (path.resolve(), path.parent.resolve() / path.name)
    if any(target.is_relative_to(library) for target in targets):
        raise ValueError("report destination is inside the library")
    if targets[0] in protected:
        raise ValueError("the report and the PDF input and export need different paths")


def inspect(context, argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="cquarry plugin run compress_pdf inspect", allow_abbrev=False
    )
    parser.add_argument("path", type=Path, nargs="?", default=context.library_dir)
    parser.add_argument("--min-size-mb", type=int, default=50)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument(
        "--json", type=Path, metavar="FILE", help="also write the JSON report"
    )
    parser.add_argument("--quiet", action="store_true", help="suppress detailed output")
    args = parser.parse_args(argv)
    target = args.path.expanduser().resolve()
    if not target.exists() or args.min_size_mb < 0:
        parser.error(
            "inspection needs an existing path and a nonnegative size threshold"
        )
    try:
        _check_json_path(context, args.json, target)
        files = inspect_path(
            target,
            args.min_size_mb,
            machine=args.quiet or args.format == "json",
            report_path=args.json.expanduser().resolve() if args.json else None,
        )
        report = json.dumps({"files": files}, indent=2)
        if args.json:
            with context.open_output(args.json) as (stream, _):
                print(report, file=stream)
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if args.format == "json":
        print(report)
    elif args.quiet:
        print(f"{len(files)} PDF(s) inspected")
    return 0


def _export_file(candidate: Path, destination: Path) -> None:
    if destination.parent.resolve() != destination.parent:
        raise ValueError("the export directory changed after planning")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent) as stage:
        with candidate.open("rb") as source:
            shutil.copyfileobj(source, stage)
        stage.flush()
        os.fsync(stage.fileno())
        try:
            os.link(stage.name, destination)
        except OSError as exc:
            if exc.errno not in (errno.EOPNOTSUPP, errno.EPERM, errno.EXDEV):
                raise
            fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "wb") as output, open(stage.name, "rb") as source:
                    shutil.copyfileobj(source, output)
                    output.flush()
                    os.fsync(output.fileno())
            except BaseException:
                destination.unlink(missing_ok=True)
                raise


def _plan_export(context, args, original):
    path = args.out_dir.expanduser().absolute()
    ancestor = next(
        entry for entry in (path, *path.parents) if entry.exists(follow_symlinks=False)
    )
    if not ancestor.is_dir():
        raise ValueError(f"export directory has a non-directory path: {ancestor}")
    export = path.resolve() / original.name
    if export.is_relative_to(context.library_dir.resolve()) or export.exists(
        follow_symlinks=False
    ):
        print(
            f"DEBUG plan_export: export={export} exists={export.exists()} "
            f"dirlisting={sorted(p_.name for p_ in export.parent.iterdir())} "
            f"library={context.library_dir.resolve()}",
            file=sys.stderr,
        )
        raise ValueError(
            f"export requires an unused path outside the library: {export}"
        )
    return export


def compress(context, argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="cquarry plugin run compress_pdf compress", allow_abbrev=False
    )
    parser.add_argument("path", type=Path)
    parser.add_argument("--preset", choices=PRESETS, default="ebook")
    parser.add_argument(
        "--out-dir", type=Path, help="export a derived reading copy outside the library"
    )
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument(
        "--json", type=Path, metavar="FILE", help="also write the JSON report"
    )
    parser.add_argument("--quiet", action="store_true", help="suppress detailed output")
    args = parser.parse_args(argv)
    original = args.path.expanduser().resolve()
    result = {"path": str(original), "status": "error"}
    machine = args.format == "json"
    try:
        export = _plan_export(context, args, original) if args.out_dir else None
        _check_json_path(context, args.json, original, export)
        refusal = _compress_setup_refusal(context, args, original, export)
        if refusal:
            # A setup refusal (missing input, uncatalogued without
            # --out-dir, missing gs) is a usage error: exit 2 with no
            # report file and no stdout payload (#156).
            print(f"ERROR: {refusal}", file=sys.stderr)
            return 2
        report_output = (
            context.open_output(args.json)
            if args.json
            else contextlib.nullcontext((None, None))
        )
        with report_output as (stream, _):
            output = (
                contextlib.redirect_stdout(sys.stderr)
                if machine
                else contextlib.nullcontext()
            )
            with output:
                try:
                    code = _compress(context, args, result, original, export)
                except OSError as exc:
                    print(f"ERROR: {exc}", file=sys.stderr)
                    result["error"] = str(exc)
                    code = 1
            report = json.dumps(result, indent=2)
            if stream is not None:
                print(report, file=stream)
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if machine:
        print(report)
    return code


def _compress_setup_refusal(context, args, original, export) -> str | None:
    """The setup refusals _compress turns into exit 2 (#156), surfaced
    before the report output opens so a refused run writes nothing."""
    if not original.is_file() or original.suffix.lower() != ".pdf":
        return f"expected a readable PDF: {original}"
    if export is None:
        book_id = context.db.find_book_by_path(str(original))
        try:
            catalogued = (
                context.format_paths(book_id).get("PDF")
                if book_id is not None
                else None
            )
        except ValueError:
            # A malformed row reads as uncatalogued (#160): both refusal
            # messages below already cover that state.
            catalogued = None
        if (
            catalogued is None
            or catalogued.parent.resolve() / catalogued.name != original
        ):
            return "use --out-dir for an uncatalogued PDF."
    if not shutil.which("gs"):
        return "Ghostscript (gs) is required on PATH."
    return None


def _compress(context, args, report, original, export) -> int:
    if not original.is_file() or original.suffix.lower() != ".pdf":
        print(f"ERROR: expected a readable PDF: {original}", file=sys.stderr)
        return 2
    if export is None:
        book_id = context.db.find_book_by_path(str(original))
        try:
            catalogued = (
                context.format_paths(book_id).get("PDF")
                if book_id is not None
                else None
            )
        except ValueError:
            # A malformed row reads as uncatalogued (#160): both refusal
            # messages below already cover that state.
            catalogued = None
        if (
            catalogued is None
            or catalogued.parent.resolve() / catalogued.name != original
        ):
            print("ERROR: use --out-dir for an uncatalogued PDF.", file=sys.stderr)
            return 2
        return _hold(
            report,
            "catalogued replacement requires independent preservation verification; "
            "use --out-dir for a derived reading copy",
        )

    gs = shutil.which("gs")
    if not gs:
        print("ERROR: Ghostscript (gs) is required on PATH.", file=sys.stderr)
        return 2

    with TemporaryDirectory(prefix="cquarry-compress-") as tmp:
        staged = Path(tmp) / "source.pdf"
        shutil.copyfile(original, staged)
        original_size = staged.stat().st_size
        report["original_size"] = original_size
        original_pages, reason = _reading_copy_preflight(staged)
        if reason:
            return _hold(report, reason)
        updated = Path(tmp) / "compressed.pdf"
        result = subprocess.run(
            [
                gs,
                "-sDEVICE=pdfwrite",
                "-dCompatibilityLevel=1.4",
                f"-dPDFSETTINGS=/{args.preset}",
                "-dSAFER",
                "-dNOPAUSE",
                "-dQUIET",
                "-dBATCH",
                f"-sOutputFile={updated}",
                str(staged),
            ],
            check=False,
            stdout=subprocess.PIPE if args.quiet or args.format == "json" else None,
        )
        if result.returncode or not updated.is_file():
            print("ERROR: Ghostscript failed to produce a PDF.", file=sys.stderr)
            return 1
        with updated.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                print(
                    "ERROR: Ghostscript output did not have a PDF header.",
                    file=sys.stderr,
                )
                return 1
        size = updated.stat().st_size
        report["compressed_size"] = size
        if page_count(updated) != original_pages:
            return _hold(report, "the candidate page count is missing or differs")

        # Independent per-page text verification (#131): Ghostscript
        # pdfwrite preserves text, so a candidate that loses substantial
        # page text is held, never installed or exported as verified.
        with updated.open("rb") as stream:
            report["candidate_sha256"] = hashlib.file_digest(
                stream, "sha256"
            ).hexdigest()
        original_texts = _page_texts(staged)
        candidate_texts = _page_texts(updated)
        if original_texts is None or candidate_texts is None:
            report["verification"] = "unavailable (pdftotext missing or failed)"
        elif len(candidate_texts) != len(original_texts):
            return _hold(
                report,
                "the candidate page texts do not match the original page count",
            )
        else:
            lost = _lost_text_pages(original_texts, candidate_texts)
            if lost:
                return _hold(report, f"the candidate lost text on page(s) {lost}")
            texty = sum(1 for page in original_texts if page.strip())
            report["verification"] = (
                "page_text_preserved"
                if texty * 2 >= len(original_texts)
                else "unavailable (image-only pages carry no text evidence)"
            )

        if size >= original_size:
            report["status"] = "no_reduction"
            print("No size reduction. Original preserved.")
            return 1

        report.update(
            output=str(export),
            kind="derived_reading_copy",
            page_count=original_pages,
        )
        if not args.quiet:
            print(f"{original.name}: {fmt_size(original_size)} → {fmt_size(size)}")
        if context.dry_run:
            report["status"] = "preview"
            print("Dry run. Use host --apply to export the derived reading copy.")
            return 0
        with updated.open("rb") as stream:
            current_digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if current_digest != report.get("candidate_sha256"):
            print(
                "ERROR: the candidate changed after its verification.",
                file=sys.stderr,
            )
            return 1
        _export_file(updated, export)
        report["status"] = "exported"
        print(f"Exported derived reading copy to {export}")
        return 0


def register(context):
    return {"compress": compress, "inspect": inspect}
