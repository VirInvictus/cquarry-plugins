"""Apply a declarative TOML rule file to tags, publishers, series, and authors."""

import argparse
import contextlib
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from .rules import (
    FIELDS,
    SEPARATORS,
    SINGLE_VALUE_FIELDS,
    RuleError,
    by_field,
    distinct,
    load,
    settled,
)


@dataclass
class _Field:
    name: str
    multiple: bool
    separator: str | None
    custom: bool = False

    def read(self, context, book):
        if self.custom:
            value = context.db.field(book["id"], self.name)
        else:
            value = book["publisher" if self.name == "publishers" else self.name]
        if not value:
            return []
        if self.name == "authors":
            # Calibre stores a comma inside an author's name as a pipe.
            return [name.replace("|", ",") for name in value]
        return [value] if isinstance(value, str) else list(value)

    def write(self, context, book_id, values):
        plan = context.plan
        if self.custom:
            if not values:
                return plan.plan_clear_column(book_id, self.name, quiet=True)
            return plan.plan_set_column(
                book_id, self.name, values if self.multiple else values[0], quiet=True
            )
        if self.name == "tags":
            return plan.plan_set_tags(book_id, values, quiet=True)
        if self.name == "authors":
            return plan.plan_set_authors(book_id, values, quiet=True)
        # A single value only gets here when a rule dropped it.
        if self.name == "series":
            return plan.plan_clear_series(book_id, quiet=True)
        return plan.plan_clear_publisher(book_id, quiet=True)


def _field(context, name, rules):
    if name in FIELDS:
        return _Field(name, name not in SINGLE_VALUE_FIELDS, SEPARATORS.get(name))
    from cquarry_cli.writeops import is_forbidden_column

    if is_forbidden_column(name):
        raise RuleError(f"{name} is a host-forbidden column; no rule may touch it")
    column = context.db.find_custom_column(name)
    if (
        column is None
        or column["datatype"] != "text"
        or not column["editable"]
        or not column["normalized"]
    ):
        raise RuleError(f"{name} is not an editable text column in this library")
    multiple = bool(column["is_multiple"])
    if not multiple:
        for rule in rules:
            if rule.action in ("split", "add"):
                raise RuleError(
                    f"rule {rule.number}: {rule.action} needs a field that holds "
                    f"several values, not {name}"
                )
    names = (column.get("display") or {}).get("is_names")
    separator = ("&" if names else ",") if multiple else None
    return _Field(name, multiple, separator, custom=True)


class _FieldPlan:
    """Every change one field's rules make to the selected books."""

    def __init__(self, context, field, rules, books, selected):
        self.field = field
        self.rules = rules
        self.changes = []
        self.notes = []
        self.renames = {}
        self._cache = {}
        self._values = {book["id"]: field.read(context, book) for book in books}
        self._holders = {}
        for book_id, values in self._values.items():
            for value in values:
                self._holders.setdefault(value, set()).add(book_id)
        self._spellings = {}
        for value in sorted(self._holders):
            # The writer dedups values case-insensitively over Unicode,
            # so planning folds the same way (#211).
            self._spellings.setdefault(value.lower(), value)
        self._selected = {book["id"] for book in selected}
        self._targets = {}
        for book in selected:
            self._plan_book(book)

    def _spell(self, original, new):
        """The spelling the library will store for a rule's result."""
        if new == original or new in self._holders:
            return new
        if new.lower() == original.lower():
            if others := self._holders[original] - self._selected:
                note = (
                    f"{self.field.name}: kept {original!r} instead of {new!r}, because "
                    f"{len(others)} book(s) outside the selection share it"
                )
                if note not in self.notes:
                    self.notes.append(note)
                return original
            return new
        existing = self._spellings.get(new.lower())
        if existing is None:
            return new
        result, _ = self._map(existing)
        if result == [existing] or not self._holders[existing] & self._selected:
            return existing
        if result == [new]:
            return self._spell(existing, new)
        raise RuleError(
            f"{self.field.name}: {original!r} becomes {new!r}, but the rules also "
            f"change the existing {existing!r}"
        )

    def _map(self, value):
        if value not in self._cache:
            self._cache[value] = settled(self.rules, value, self.field.separator)
        return self._cache[value]

    def _plan_book(self, book):
        before = self._values[book["id"]]
        present = {value.lower() for value in before}
        results, added, numbers, steps = [], [], [], []
        renamed_only = True
        for value in before:
            mapped, used = self._map(value)
            spelled = [self._spell(value, new) for new in mapped]
            if value in spelled:
                # An added value goes last, and only when the book lacks it.
                extra = [new for new in spelled if new.lower() not in present]
                results.append(value)
                added.extend(extra)
                spelled = [value, *extra]
            else:
                results.extend(spelled)
            if spelled == [value]:
                continue
            numbers.extend(used)
            steps.append({"from": value, "to": spelled})
            for new in spelled:
                other = self._targets.setdefault(new.lower(), new)
                if other != new:
                    raise RuleError(
                        f"{self.field.name}: the rules spell one value two ways, "
                        f"{other!r} and {new!r}"
                    )
            if len(spelled) == 1:
                self.renames.setdefault((value, spelled[0]), []).append(book["id"])
            else:
                renamed_only = False
        after = distinct(results + added)
        if not steps:
            return
        if self.field.name == "authors" and not after:
            raise RuleError(
                f"the rules would leave book {book['id']} without an author"
            )
        self.changes.append(
            {
                "id": book["id"],
                "title": book["title"],
                "field": self.field.name,
                "before": before,
                "after": after,
                "steps": steps,
                "rules": sorted(set(numbers)),
                # Renames alone give this result, in this order.
                "renamed_only": renamed_only and len(after) == len(before),
            }
        )

    def actions(self, context, whole_library, series_indices):
        # Capitals first, so later renames merge into the corrected spelling.
        ordered = sorted(
            self.renames.items(),
            key=lambda item: (
                item[0][0].lower() != item[0][1].lower(),
                item[0],
            ),
        )
        for (old, new), book_ids in ordered:
            yield context.plan.plan_rename_entity(
                self.field.name,
                old,
                new,
                restrict_to_book_ids=None if whole_library else book_ids,
                quiet=True,
            )
        for change in self.changes:
            if not change["renamed_only"]:
                yield self.field.write(context, change["id"], change["after"])
            elif self.field.name == "series":
                # Joining an existing series renumbers the book. Keep its number.
                index = series_indices.get(change["id"])
                if index is not None:
                    yield context.plan.plan_set_series_index(
                        change["id"], index, quiet=True
                    )


def _load_rules(context, path, fields=None):
    rules, problems = load(path.expanduser())
    groups = by_field(rules)
    if not problems and fields is not None:
        if missing := [name for name in fields if name not in groups]:
            raise RuleError(f"no rule is for {', '.join(missing)}")
        groups = {name: group for name, group in groups.items() if name in fields}
    checked = []
    if not problems:
        for name, group in groups.items():
            try:
                checked.append((_field(context, name, group), group))
            except RuleError as exc:
                problems.append(str(exc))
    if problems:
        raise RuleError("\n".join(problems))
    return checked


def _selection(context, args):
    """The selected books, or None for the whole library."""
    if args.search is not None:
        from cquarry.search import ParseException

        if not args.search.strip():
            raise ValueError("--search must not be blank")
        try:
            return set(context.db.search(args.search))
        except ParseException as exc:
            raise ValueError(f"invalid --search: {exc}") from exc
    if args.ids is None:
        return None
    try:
        wanted = {
            int(part) for value in args.ids for part in value.split(",") if part.strip()
        }
    except ValueError as exc:
        raise ValueError("--ids needs comma-separated book IDs") from exc
    if not wanted:
        raise ValueError("--ids needs comma-separated book IDs")
    known = {book["id"] for book in context.db.get_all_books()}
    if unknown := sorted(wanted - known):
        raise ValueError(f"unknown book ID: {', '.join(map(str, unknown))}")
    return wanted


def _check_report_path(context, path, rules):
    library = context.library_dir.resolve()
    path = path.expanduser()
    if any(
        target.is_relative_to(library)
        for target in (path.resolve(), path.parent.resolve() / path.name)
    ):
        raise ValueError("report destination is inside the library")
    if path.resolve() == rules.expanduser().resolve():
        raise ValueError("--json and --rules need different paths")
    if path.resolve().is_dir():
        raise ValueError(f"report destination is a directory: {path.resolve()}")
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


def _error(exc):
    for line in str(exc).splitlines():
        print(f"ERROR: {line}", file=sys.stderr)
    return 2


def _describe(change):
    steps = "; ".join(
        f"{step['from']!r} -> {', '.join(map(repr, step['to'])) or 'dropped'}"
        for step in change["steps"]
    )
    numbers = ", ".join(map(str, change["rules"]))
    label = "rule" if len(change["rules"]) == 1 else "rules"
    return (
        f"#{change['id']} {change['title']}: {change['field']}: {steps} "
        f"({label} {numbers})"
    )


def _apply_parser():
    parser = argparse.ArgumentParser(
        prog="cquarry plugin run tag_mapper apply",
        allow_abbrev=False,
        description="Preview or write the changes a rule file makes.",
    )
    parser.add_argument("--rules", type=Path, required=True, metavar="FILE")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--ids", "--id", action="append", help="comma-separated book IDs (repeatable)"
    )
    scope.add_argument("--search", help="a Calibre search expression")
    parser.add_argument(
        "--field",
        action="append",
        metavar="FIELD[,FIELD...]",
        help="use only the rules for these fields",
    )
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument(
        "--json", type=Path, metavar="FILE", help="also write the JSON report"
    )
    parser.add_argument("--quiet", action="store_true", help="print only the totals")
    return parser


def apply(context, argv):
    args = _apply_parser().parse_args(argv)
    try:
        if args.json:
            _check_report_path(context, args.json, args.rules)
        fields = None
        if args.field is not None:
            fields = [
                part.strip().lower()
                for value in args.field
                for part in value.split(",")
                if part.strip()
            ]
            if not fields:
                raise ValueError("--field needs a field name")
        chosen = _selection(context, args)
        books = sorted(context.db.get_all_books(), key=lambda book: book["id"])
        selected = [book for book in books if chosen is None or book["id"] in chosen]
        plans = [
            _FieldPlan(context, field, rules, books, selected)
            for field, rules in _load_rules(context, args.rules, fields)
        ]
        indices = {book["id"]: book["series_index"] for book in selected}
        actions = [
            action
            for plan in plans
            for action in plan.actions(context, chosen is None, indices)
        ]
    except (OSError, ValueError) as exc:
        return _error(exc)

    changes = [change for plan in plans for change in plan.changes]
    notes = [note for plan in plans for note in plan.notes]
    applied = False
    if actions and not context.dry_run:
        output = (
            contextlib.redirect_stdout(sys.stderr)
            if args.format == "json"
            else contextlib.nullcontext()
        )
        try:
            with output:
                code = context.write.apply(
                    context.db_path,
                    actions,
                    backup_dir=context.backup_dir,
                    quiet=args.quiet or args.format == "json",
                )
        except (OSError, ValueError) as exc:
            return _error(exc)
        if code:
            print(
                f"ERROR: the catalog write failed (exit {code}); nothing was reported",
                file=sys.stderr,
            )
            return code
        applied = True

    touched = len({change["id"] for change in changes})
    payload = {
        "applied": applied,
        "counts": {
            "selected": len(selected),
            "books": touched,
            "changes": len(changes),
        },
        "changes": [
            {key: value for key, value in change.items() if key != "renamed_only"}
            for change in changes
        ],
        "notes": notes,
    }
    if args.json:
        try:
            with context.open_output(args.json) as (stream, _):
                json.dump(payload, stream, ensure_ascii=False)
                stream.write("\n")
        except (OSError, ValueError) as exc:
            return _error(exc)
    if args.format == "json":
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    if not args.quiet:
        for change in changes:
            print(_describe(change))
    for note in notes:
        print(f"NOTE: {note}")
    print(
        f"{len(changes)} change(s) in {touched} of {len(selected)} book(s) "
        f"{'written' if applied else 'planned'}"
    )
    return 0


def validate(context, argv):
    parser = argparse.ArgumentParser(
        prog="cquarry plugin run tag_mapper validate",
        allow_abbrev=False,
        description="Check a rule file against this library's columns.",
    )
    parser.add_argument("--rules", type=Path, required=True, metavar="FILE")
    args = parser.parse_args(argv)
    try:
        checked = _load_rules(context, args.rules)
    except (OSError, ValueError) as exc:
        return _error(exc)
    count = sum(len(rules) for _, rules in checked)
    names = ", ".join(field.name for field, _ in checked)
    print(f"{count} valid rule(s) for {names}")
    return 0


def example(context, argv):
    argparse.ArgumentParser(
        prog="cquarry plugin run tag_mapper example",
        allow_abbrev=False,
        description="Print a commented rule file to start from.",
    ).parse_args(argv)
    path = Path(__file__).with_name("example-rules.toml")
    print(path.read_text(encoding="utf-8"), end="")
    return 0


def register(context):
    return {"apply": apply, "validate": validate, "example": example}
