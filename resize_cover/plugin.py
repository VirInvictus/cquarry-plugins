"""Resize catalogued covers in bulk through Calibre's Qt or ImageMagick."""

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory


def _positive(text):
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be a positive whole number")
    return value


def _quality(text):
    value = int(text)
    if not 1 <= value <= 100:
        raise argparse.ArgumentTypeError("must be between 1 and 100")
    return value


def _target(original, args):
    """The resized dimensions, using Qt's integer arithmetic (QSize.scaled)."""
    if not args.keep_aspect_ratio:
        return args.width, args.height
    width, height = original
    fitted = args.height * width // height
    if fitted <= args.width:
        return max(fitted, 1), args.height
    return args.width, max(args.width * height // width, 1)


def _skip_reason(original, args):
    width, height = original
    if args.only_shrink and not (args.width < width or args.height < height):
        return "already within the target size"
    # Upstream resizes when any one of the enabled conditions holds.
    conditions = [
        test
        for limit, test in (
            (args.if_width_below, width < (args.if_width_below or 0)),
            (args.if_height_below, height < (args.if_height_below or 0)),
            (args.if_width_above, width > (args.if_width_above or 0)),
            (args.if_height_above, height > (args.if_height_above or 0)),
        )
        if limit is not None
    ]
    if conditions and not any(conditions):
        return "no size condition met"
    if _target(original, args) == original:
        # A repeat run would only lose quality to another JPEG pass.
        return "already the target size"
    return None


def _backend(choice):
    for name, executables in (
        ("calibre", ("calibre-debug",)),
        ("imagemagick", ("magick", "convert")),
    ):
        if choice in ("auto", name):
            for executable in executables:
                if path := shutil.which(executable):
                    return name, path
    wanted = {
        "auto": "calibre-debug or ImageMagick",
        "calibre": "calibre-debug",
        "imagemagick": "ImageMagick",
    }[choice]
    raise ValueError(f"{wanted} is required to resize covers")


def _resize_with_calibre(executable, jobs, quality, temp):
    request, response = temp / "request.json", temp / "response.json"
    request.write_text(json.dumps({"quality": quality, "jobs": jobs}), encoding="utf-8")
    worker = Path(__file__).with_name("cover_worker.py")
    result = subprocess.run(
        [executable, "-e", str(worker), "--", str(request), str(response)],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=120 + 10 * len(jobs),
        check=False,
        env={
            **os.environ,
            "CALIBRE_CONFIG_DIRECTORY": str(temp / "config"),
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    )
    if result.returncode or not response.is_file():
        # The response JSON and stdout carry the real error; Qt and font
        # noise on stderr must not mask it (the count_pages #106 shape).
        lines = (result.stdout or result.stderr or "").strip().splitlines()
        raise ValueError(lines[-1] if lines else "the Calibre worker failed")
    return json.loads(response.read_text(encoding="utf-8"))


def _resize_with_imagemagick(executable, jobs, quality, _temp):
    results = []
    for job in jobs:
        data = Path(job["source"]).read_bytes()
        # The reader is named and fed by pipe, so neither the path nor the
        # file's content can select another ImageMagick coder.
        coder = "png" if data.startswith(b"\x89PNG") else "jpeg"
        result = subprocess.run(
            [
                executable,
                # A decoder warning (a truncated JPEG) is a failed resize,
                # not a silently degraded cover (#215).
                "-regard-warnings",
                f"{coder}:-",
                *("-background", "black", "-alpha", "remove", "-alpha", "off"),
                *("-resize", f"{job['width']}x{job['height']}!"),
                *("+profile", "!icc,*"),
                *("-quality", str(quality)),
                "jpeg:-",
            ],
            input=data,
            capture_output=True,
            timeout=120,
            check=False,
        )
        if result.returncode:
            lines = result.stderr.decode("utf-8", "replace").strip().splitlines()
            results.append({"error": lines[-1] if lines else "ImageMagick failed"})
            continue
        Path(job["output"]).write_bytes(result.stdout)
        results.append({})
    return results


def _selection(context, args):
    books = {book["id"]: book for book in context.db.get_all_books()}
    if args.search is not None:
        from cquarry.search import ParseException

        if not args.search.strip():
            raise ValueError("--search must not be blank")
        try:
            wanted = sorted(context.db.search(args.search))
        except ParseException as exc:
            raise ValueError(f"invalid --search: {exc}") from exc
    else:
        try:
            wanted = list(
                dict.fromkeys(
                    int(part)
                    for value in args.ids
                    for part in value.split(",")
                    if part.strip()
                )
            )
        except ValueError as exc:
            raise ValueError("--ids needs comma-separated book IDs") from exc
        if not wanted:
            raise ValueError("--ids needs comma-separated book IDs")
        if unknown := [book_id for book_id in wanted if book_id not in books]:
            raise ValueError(f"unknown book ID: {', '.join(map(str, unknown))}")
    return [books[book_id] for book_id in wanted if book_id in books]


def _check_report_path(context, path):
    library = context.library_dir.resolve()
    path = path.expanduser()
    if any(
        target.is_relative_to(library)
        for target in (path.resolve(), path.parent.resolve() / path.name)
    ):
        raise ValueError("report destination is inside the library")
    resolved = path.resolve()
    if resolved.is_dir():
        raise ValueError(f"report destination is a directory: {resolved}")
    if resolved.exists() and not resolved.is_file():
        return  # a device is written through directly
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


def _measure(context, books, args):
    """One row per book; rows to resize have a target and no reason."""
    from cquarry.helpers import get_image_size

    rows = []
    for book in books:
        row = {"id": book["id"], "title": book["title"], "status": "skipped"}
        rows.append(row)
        try:
            cover = context.db.get_cover_path(book["id"])
        except ValueError as exc:
            row.update(status="error", reason=str(exc))
            continue
        if cover is None:
            row["reason"] = "no cover file"
            continue
        original = get_image_size(cover)
        if original is None or min(original) < 1:
            row.update(status="error", reason="the cover is not a readable JPEG or PNG")
            continue
        row["original"] = {
            "width": original[0],
            "height": original[1],
            "bytes": os.path.getsize(cover),
        }
        if reason := _skip_reason(original, args):
            row["reason"] = reason
            continue
        width, height = _target(original, args)
        row["status"] = "planned"
        row["resized"] = {"width": width, "height": height}
    return rows


def _save_originals(context, rows):
    """Copy the covers about to be replaced. The host backs up only metadata.db."""
    from cquarry_cli.backups import validate_backup_dir

    if context.backup_dir is None:
        raise ValueError("resizing covers requires --backup-dir")
    root = validate_backup_dir(context.db_path, str(context.backup_dir))
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("covers-%Y%m%d-%H%M%S")
    for attempt in range(100):
        folder = root / (f"{stamp}-{attempt}" if attempt else stamp)
        with contextlib.suppress(FileExistsError):
            folder.mkdir()
            break
    else:
        raise ValueError(f"could not create a cover backup folder in {root}")
    try:
        for row in rows:
            source = context.db.get_cover_path(row["id"])
            if source is None:
                raise ValueError(
                    f"the cover for book {row['id']} disappeared during the run"
                )
            shutil.copyfile(Path(source), folder / f"{row['id']}.jpg")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return folder


def _run_backend(backend, rows, sources, args, temp):
    from cquarry.helpers import get_image_size, sniff_image_format

    name, executable = backend
    jobs = [
        {
            "source": str(sources[row["id"]]),
            "output": str(temp / f"{row['id']}.jpg"),
            "width": row["resized"]["width"],
            "height": row["resized"]["height"],
        }
        for row in rows
    ]
    run = _resize_with_calibre if name == "calibre" else _resize_with_imagemagick
    results = run(executable, jobs, args.quality, temp)
    if len(results) != len(jobs):
        raise ValueError("the resize backend returned an incomplete result")
    for row, job, result in zip(rows, jobs, results, strict=True):
        output = Path(job["output"])
        problem = result.get("error")
        if not problem:
            data = output.read_bytes() if output.is_file() else b""
            if sniff_image_format(data) != "jpg" or get_image_size(str(output)) != (
                job["width"],
                job["height"],
            ):
                problem = "the resized cover does not have the planned size"
        if problem:
            row.update(status="error", reason=problem)
            del row["resized"]
        else:
            row["resized"]["bytes"] = len(data)


def _changed_since_copied(context, rows, originals):
    changed = []
    for row in rows:
        live = context.db.get_cover_path(row["id"])
        if (
            live is None
            or Path(live).read_bytes() != (originals / f"{row['id']}.jpg").read_bytes()
        ):
            changed.append(str(row["id"]))
    return changed


def _apply(context, args, rows, temp):
    actions = [
        context.plan.plan_set_cover_image(
            row["id"], temp / f"{row['id']}.jpg", quiet=True
        )
        for row in rows
    ]
    output = (
        contextlib.redirect_stdout(sys.stderr)
        if args.format == "json"
        else contextlib.nullcontext()
    )
    with output:
        return context.write.apply(
            context.db_path,
            actions,
            backup_dir=context.backup_dir,
            quiet=args.quiet or args.format == "json",
        )


def _describe(row):
    line = f"#{row['id']} {row['title']}: "
    if original := row.get("original"):
        line += f"{original['width']}x{original['height']}"
    if resized := row.get("resized"):
        line += f" -> {resized['width']}x{resized['height']}"
        if "bytes" in resized:
            line += f", {original['bytes']:,} -> {resized['bytes']:,} bytes"
        return line
    return f"{line}{', ' if original else ''}{row['status']}: {row['reason']}"


def _parser():
    parser = argparse.ArgumentParser(
        prog="cquarry plugin run resize_cover resize",
        allow_abbrev=False,
        description="Resize catalogued covers. Preview by default.",
    )
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument(
        "--ids", "--id", action="append", help="comma-separated book IDs (repeatable)"
    )
    scope.add_argument("--search", help="a Calibre search expression")
    parser.add_argument("--width", type=_positive, required=True, metavar="PX")
    parser.add_argument("--height", type=_positive, required=True, metavar="PX")
    parser.add_argument(
        "--keep-aspect-ratio",
        action="store_true",
        help="fit inside the target size instead of stretching to it",
    )
    parser.add_argument(
        "--only-shrink",
        action="store_true",
        help="skip covers that already fit inside the target size",
    )
    for side in ("width", "height"):
        for relation, words in (("below", "smaller"), ("above", "larger")):
            parser.add_argument(
                f"--if-{side}-{relation}",
                type=_positive,
                metavar="PX",
                help=f"resize when the {side} is {words} than this "
                "(any one matching --if condition is enough)",
            )
    parser.add_argument(
        "--quality", type=_quality, default=90, help="JPEG quality (default: 90)"
    )
    parser.add_argument(
        "--backend",
        choices=("auto", "calibre", "imagemagick"),
        default="auto",
        help="auto uses Calibre, or ImageMagick when Calibre is missing",
    )
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument(
        "--json", type=Path, metavar="FILE", help="also write the JSON report"
    )
    parser.add_argument("--quiet", action="store_true", help="print only the totals")
    return parser


def resize(context, argv):
    args = _parser().parse_args(argv)
    originals = None
    backend = (None, None)
    apply_code = 0
    try:
        if args.json:
            _check_report_path(context, args.json)
        rows = _measure(context, _selection(context, args), args)
        planned = [row for row in rows if row["status"] == "planned"]
        if planned:
            backend = _backend(args.backend)
        blocked = any(row["status"] == "error" for row in rows)
        # A cancelled apply has nothing to resize; a preview still shows the rest.
        if planned and (context.dry_run or not blocked):
            with TemporaryDirectory(prefix="cquarry-covers-") as folder:
                temp = Path(folder)
                if context.dry_run:
                    sources = {
                        row["id"]: context.db.get_cover_path(row["id"])
                        for row in planned
                    }
                else:
                    originals = _save_originals(context, planned)
                    sources = {
                        row["id"]: originals / f"{row['id']}.jpg" for row in planned
                    }
                written = False
                try:
                    _run_backend(backend, planned, sources, args, temp)
                    blocked = any(row["status"] == "error" for row in rows)
                    if not context.dry_run and not blocked:
                        if changed := _changed_since_copied(
                            context, planned, originals
                        ):
                            raise ValueError(
                                "the cover changed during the run for book "
                                + ", ".join(changed)
                            )
                        written = True
                        apply_code = _apply(context, args, planned, temp)
                finally:
                    if originals is not None and not written:
                        # Nothing was replaced, so the copies protect nothing.
                        shutil.rmtree(originals, ignore_errors=True)
                        originals = None
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        if originals is not None:
            print(f"The original covers are in {originals}", file=sys.stderr)
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if apply_code:
        print(
            f"ERROR: the catalog write failed (exit {apply_code}); "
            f"the original covers are in {originals}",
            file=sys.stderr,
        )
        return apply_code

    if originals is not None:
        for row in planned:
            row["status"] = "resized"
    counts = {
        status: sum(row["status"] == status for row in rows)
        for status in ("planned", "resized", "skipped", "error")
    }
    payload = {
        "applied": originals is not None,
        "backend": backend[0],
        "originals": str(originals) if originals is not None else None,
        "counts": counts,
        "covers": rows,
    }
    if args.json:
        try:
            with context.open_output(args.json) as (stream, _):
                json.dump(payload, stream, ensure_ascii=False)
                stream.write("\n")
        except (OSError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
    if args.format == "json":
        print(json.dumps(payload, ensure_ascii=False))
        return 1 if blocked else 0
    for row in rows:
        if row["status"] == "error" or not args.quiet:
            print(_describe(row))
    verb = "resized" if originals is not None else "to resize"
    done = counts["resized"] or counts["planned"]
    print(
        f"{done} cover(s) {verb}, {counts['skipped']} skipped, {counts['error']} error(s)"
    )
    if originals is not None:
        print(f"The original covers are in {originals}")
    if blocked and not context.dry_run:
        print("Batch cancelled because one or more covers failed.")
    return 1 if blocked else 0


def register(context):
    return {"resize": resize}
