"""Argument and report helpers shared by the duplicate verbs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _parse_args(context, parser: argparse.ArgumentParser, argv: list[str]):
    """Parse shared report options and reject invalid destinations up front."""
    parser.add_argument(
        "--json", type=Path, metavar="FILE", help="also write the JSON report"
    )
    parser.add_argument(
        "--quiet", action="store_true", help="suppress progress and detailed output"
    )
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = int(exc.code) if isinstance(exc.code, int) else 2
        return None, code
    if getattr(args, "dry_run", False):
        # The legacy --dry-run shadow is deprecated (#228); the host's own
        # dry-run rail (no --apply) is the supported spelling.
        print(
            "WARNING: --dry-run is deprecated; omit --apply for a dry run",
            file=sys.stderr,
        )
    if getattr(args, "ids", None) is not None:
        args.ids = ",".join(args.ids)
    if args.json:
        try:
            path = args.json.expanduser()
            resolved = path.resolve()
            library = context.library_dir.resolve()
            if resolved.is_relative_to(library) or (
                path.parent.resolve() / path.name
            ).is_relative_to(library):
                raise ValueError("report destination is inside the library")
            # The host's usability check: directory targets, the nearest
            # existing ancestor, writability, /dev/null (#227).
            from cquarry_cli.output import validate_output_file

            validate_output_file(str(path), context.db_path, create_parent=False)
            output = getattr(args, "output", None)
            if output and Path(output).expanduser().resolve() == resolved:
                raise ValueError("--json and --output need different paths")
            against = getattr(args, "against", None)
            if against:
                second_library = Path(against).expanduser().resolve().parent
                if resolved.is_relative_to(second_library) or (
                    path.parent.resolve() / path.name
                ).is_relative_to(second_library):
                    raise ValueError(
                        "report destination is inside the comparison library"
                    )
        except (ValueError, OSError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return None, 2
    return args, None


def _write_json_file(context, args, report: str) -> int:
    if not args.json:
        return 0
    try:
        with context.open_output(args.json) as (stream, _):
            print(report, file=stream)
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


def _emit_json(context, args, payload, *, sort_keys=True) -> int:
    stdout = getattr(args, "output_format", args.format) == "json"
    if not args.json and not stdout:
        return 0
    report = json.dumps(payload, indent=1, sort_keys=sort_keys)
    code = _write_json_file(context, args, report)
    if not code and stdout:
        print(report)
    return code


def _emit_search_report(context, args, report: str) -> int:
    if args.page:
        context.page("find_duplicates search", report)
        return 0
    try:
        with context.open_output(args.output) as (stream, _path):
            print(report, file=stream)
    except (ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


def _parse_ids(raw: str) -> list[int]:
    return [int(p.strip()) for p in raw.split(",") if p.strip()]


def _targets(context, args, db):
    if args.ids is not None:
        # args.ids is the shared parser's comma-joined string; a blank or
        # whitespace-only selector from a wrapper's empty variable refuses
        # (#217), and omitting the flag still means the whole library.
        # (A strip-based check misses " , ": stripping it leaves a comma.)
        wanted = set(_parse_ids(args.ids))
        if not wanted:
            raise ValueError("--ids must not be blank")
        return wanted
    if args.search is not None:
        if not args.search.strip():
            raise ValueError("--search must not be blank")
        return set(db.search(args.search))
    return set(db.all_ids())
