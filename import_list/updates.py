"""Turn list values into planned changes for matched and missing books."""

import math
import re
from datetime import date

from .matching import isbn13


class ValueProblem(ValueError):
    """A list value that does not fit its field."""


def _number(text, name):
    try:
        value = float(text.strip().lstrip("#"))
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise ValueProblem(f"{name} {text!r} is not a number")
    return value


def _stars(text, name):
    value = _number(text, name)
    if not 0 <= value <= 5:
        raise ValueProblem(f"{name} {text!r} is not between 0 and 5")
    # Calibre keeps half stars; StoryGraph exports quarters.
    return math.floor(value * 2 + 0.5) / 2


def _date(text, name):
    """An ISO date, or None for a year before 1, which Calibre cannot store."""
    if re.fullmatch(r"-\d{1,4}|0+", text.strip()):
        return None
    match = re.fullmatch(
        r"(\d{1,4})(?:[-/](\d{1,2})(?:[-/](\d{1,2}))?)?(?:[T ].*)?", text.strip()
    )
    if match:
        try:
            parts = [int(part or 1) for part in match.groups()]
            return date(*parts).isoformat()
        except ValueError:
            pass
    raise ValueProblem(f"{name} {text!r} is not a date like 1965-08-01 or 1965")


def _split(text, separator=","):
    parts = (part.strip() for part in text.split(separator))
    return list({part.lower(): part for part in parts if part}.values())


def _boolean(text, name="bool"):
    # Every cell must state itself: an unrecognized token is a list error,
    # never a silently false value (#213).
    lowered = text.strip().lower()
    if lowered in ("n/a", "undefined"):
        return None
    if lowered in ("true", "yes", "y", "1"):
        return True
    if lowered in ("false", "no", "n", "0"):
        return False
    raise ValueProblem(f"{name} {text!r} is not a true/false value")


def _same_words(left, right):
    return sorted(word.lower() for word in left) == sorted(
        word.lower() for word in right
    )


class Updater:
    def __init__(self, context, fields, *, replace_tags, add_tags, series_column):
        self.context = context
        self.fields = fields
        self.replace_tags = replace_tags
        self.add_tags = add_tags
        self.series_column = None
        self._columns = {}
        self._spellings = {}
        for name in fields:
            if name.startswith("#"):
                self._columns[name] = self._column(name)
        if series_column is not None:
            name = "#" + series_column.strip().lstrip("#").lower()
            column = self._column(name)
            if column["datatype"] != "series":
                raise ValueError(f"{name} is not a series column")
            self.series_column = "#" + column["label"]

    def _column(self, name):
        column = self.context.db.find_custom_column(name)
        if (
            column is None
            or not column["editable"]
            or column["datatype"] == "composite"
        ):
            raise ValueError(f"{name} is not an editable column in this library")
        return column

    def _spell(self, name, value):
        """The library's own capitals for a shared value.

        Writing another spelling would change it on every book that has it.
        """
        if name not in self._spellings:
            known = self._spellings[name] = {}
            for book in self.context.db.get_all_books():
                if name.startswith("#"):
                    held = self.context.db.field(book["id"], name)
                else:
                    held = book[name]
                for text in [held] if isinstance(held, str) else held or ():
                    if name == "authors":
                        text = text.replace("|", ",")
                    known.setdefault(text.lower(), text)
        return self._spellings[name].setdefault(value.lower(), value)

    def _series(self, book, name, index_text, target):
        """Series changes keep the current number when the list gives none."""
        name = self._spell(target or "series", name)
        index = _number(index_text, "series index") if index_text else None
        db, plan = self.context.db, self.context.plan
        if target is None:
            current = book["series"]
            position = book["series_index"] if current else None
        else:
            current = db.field(book["id"], target)
            position = db.field(book["id"], f"{target}_index") if current else None
        if current == name and (index is None or index == position):
            return None
        if index is None:
            index = position if current == name and position is not None else 1.0
        if current:
            before = (
                f"{current} [{position:g}]" if position is not None else str(current)
            )
        else:
            before = None
        if target is None:
            action = plan.plan_set_series(book["id"], name, index, quiet=True)
        else:
            action = plan.plan_set_custom_series(
                book["id"], target, name, index, quiet=True
            )
        return target or "series", before, f"{name} [{index:g}]", action

    def _tags(self, book, listed):
        current = book["tags"]
        wanted = [] if self.replace_tags and listed else list(current)
        known = {tag.lower() for tag in wanted}
        for tag in [*listed, *self.add_tags]:
            if tag.lower() not in known:
                known.add(tag.lower())
                wanted.append(self._spell("tags", tag))
        if _same_words(wanted, current):
            return None
        action = self.context.plan.plan_set_tags(book["id"], wanted, quiet=True)
        return "tags", list(current), wanted, action

    def _custom(self, book, name, text):
        column, plan, db = self._columns[name], self.context.plan, self.context.db
        kind = column["datatype"]
        current = db.field(book["id"], name)
        if kind == "text" and column["is_multiple"]:
            names = (column.get("display") or {}).get("is_names")
            value = [
                self._spell(name, part) for part in _split(text, "&" if names else ",")
            ]
            if not value and current:
                # A cell of nothing but separators says nothing; it never
                # clears what the book holds (#213).
                return None
            same = _same_words(value, current or [])
        elif kind == "bool":
            value = _boolean(text, name)
            same = value == (None if current is None else bool(current))
        elif kind == "int":
            value = _number(text, name)
            if value != int(value):
                raise ValueProblem(f"{name} {text!r} is not a whole number")
            value = int(value)
            same = value == current
        elif kind == "float":
            value = _number(text, name)
            same = value == current
        elif kind == "rating":
            value = _stars(text, name)
            # Unlike the built-in rating, a custom one already reads as stars.
            # Exports write 0 for a book you have not rated.
            same = not value or value == current
        elif kind == "datetime":
            value = _date(text, name)
            same = value is None or str(current or "")[:10] == value
        else:
            value = self._spell(name, text) if kind == "text" else text
            same = value == current
            allowed = (column.get("display") or {}).get("enum_values")
            if kind == "enumeration" and (not allowed or value not in allowed):
                # An enumeration with no values allows nothing; the writer
                # refuses the write, so dry-run refuses with it (#213).
                raise ValueProblem(f"{name} does not allow {text!r}")
        if same:
            return None
        if value is None:
            action = plan.plan_clear_column(book["id"], name, quiet=True)
        else:
            action = plan.plan_set_column(book["id"], name, value, quiet=True)
        return name, current, value, action

    def _builtin(self, book, row, name, text):
        plan, book_id = self.context.plan, book["id"]
        if name == "title":
            current, value = book["title"], text
            action = plan.plan_set_title
        elif name == "authors":
            current = [author.replace("|", ",") for author in book["authors"]]
            # Case-duplicate names spell to one string; the writer refuses
            # duplicates, so the plan dedups the same way (#213). A cell
            # that parses to nothing never clears the authors (#213).
            value = list(
                dict.fromkeys(self._spell(name, author) for author in row.authors)
            )
            if not value and current:
                return None
            action = plan.plan_set_authors
        elif name == "publisher":
            current, value = book["publisher"], self._spell(name, text)
            action = plan.plan_set_publisher
        elif name == "pubdate":
            current, value = str(book["pubdate"] or "")[:10], _date(text, name)
            if current.startswith("0101-"):
                # Calibre's mark for a date that was never set.
                current = None
            if value is None:
                return None
            action = plan.plan_set_pubdate
        elif name == "rating":
            value = _stars(text, name)
            current = book["rating"] / 2 if book["rating"] else None
            # Exports write 0 for a book you have not rated.
            if not value:
                return None
            action = plan.plan_set_rating
        elif name == "comments":
            # One cached whole-table read per run, not a per-book query
            # (#226); the engine's field() caches it.
            current = self.context.db.field(book_id, "comments")
            value, action = text, plan.plan_set_comments
        elif name == "languages":
            from cquarry.search import canonical_language

            current = book["languages"]
            value = list(
                dict.fromkeys(canonical_language(part) for part in _split(text))
            )
            if any(not re.fullmatch("[a-z]{3}", code) for code in value):
                raise ValueProblem(f"unknown language in {text!r}")
            if not value and current:
                # A cell of nothing but separators says nothing; it never
                # clears what the book holds (#213, spec: an empty cell
                # never clears one).
                return None
            if _same_words(value, current):
                return None
            action = plan.plan_set_languages
        else:
            kind = name.removeprefix("identifier:")
            current = (book["identifiers"] or {}).get(kind)
            value = text
            if kind == "isbn":
                if (value := isbn13(text)) is None:
                    raise ValueProblem(f"{text!r} is not a valid ISBN")
                if isbn13(current) == value:
                    return None
            if value == current:
                return None
            return (
                name,
                current,
                value,
                plan.plan_identifier(book_id, kind, value, quiet=True),
            )
        if value == current:
            return None
        return name, current, value, action(book_id, value, quiet=True)

    def update(self, book, row):
        """The (field, before, after, action) changes for one matched book."""
        changes = []
        listed = []
        for name in self.fields:
            text = row.values.get(name, "")
            if not text:
                # A blank cell means the list does not know, not "clear it".
                continue
            custom = self._columns.get(name)
            if name == "tags":
                listed = _split(text)
            elif name == "series":
                changes.append(
                    self._series(
                        book,
                        text,
                        row.values.get("series_index"),
                        self.series_column,
                    )
                )
            elif custom and custom["datatype"] == "series":
                changes.append(
                    self._series(book, text, row.values.get(f"{name}_index"), name)
                )
            elif custom:
                changes.append(self._custom(book, name, text))
            else:
                changes.append(self._builtin(book, row, name, text))
        if listed or self.add_tags:
            changes.append(self._tags(book, listed))
        return [change for change in changes if change is not None]

    def create(self, row):
        """The plan for one placeholder book. A list with a series creates
        into that series; a series-less list creates a plain book (#229)."""
        pubdate = row.values.get("pubdate")
        if pubdate:
            pubdate = _date(pubdate, "pubdate")
        after = {
            "title": row.title,
            "authors": list(
                dict.fromkeys(
                    self._spell("authors", author)
                    for author in row.authors or ["Unknown"]
                )
            ),
        }
        if pubdate:
            after["pubdate"] = pubdate
        series = row.values.get("series")
        if series:
            index_text = row.values.get("series_index")
            index = _number(index_text, "series index") if index_text else 0.0
            target = self.series_column or "series"
            series = self._spell(target, series)
            after[target] = f"{series} [{index:g}]"
            action = self.context.plan.plan_create_series_book(
                row.title,
                after["authors"],
                series,
                index,
                label=self.series_column and self.series_column.lstrip("#"),
                pubdate=pubdate or None,
                quiet=True,
            )
            return after, action
        identifiers = {
            name.removeprefix("identifier:"): value
            for name, value in row.values.items()
            if name.startswith("identifier:") and value
        }
        if "isbn" in identifiers and isbn13(identifiers["isbn"]) is None:
            raise ValueProblem(f"{identifiers['isbn']!r} is not a valid ISBN")
        identifiers = {
            name: isbn13(value) if name == "isbn" else value
            for name, value in identifiers.items()
        }
        if identifiers:
            after.update(identifiers)
        action = self.context.plan.plan_create_book(
            row.title,
            after["authors"],
            pubdate=pubdate or None,
            identifiers=identifiers or None,
            quiet=True,
        )
        return after, action
