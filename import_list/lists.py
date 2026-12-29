"""Read a book list from CSV, TSV, JSON, or text into rows of named fields."""

import csv
import io
import json
import re
from dataclasses import dataclass, field

from .matching import isbn13

FORMATS = {".csv": "csv", ".tsv": "tsv", ".tab": "tsv", ".json": "json", ".txt": "text"}
FIELDS = (
    "title",
    "authors",
    "series",
    "series_index",
    "publisher",
    "pubdate",
    "rating",
    "tags",
    "languages",
    "comments",
)
# Header names that need no --map, best first. They cover Calibre, Goodreads,
# StoryGraph, and LibraryThing exports.
_ALIASES = {
    "title": ("title",),
    "authors": ("authors", "author", "primary author"),
    "series": ("series",),
    "series_index": ("series_index", "series index"),
    "publisher": ("publisher",),
    "pubdate": ("pubdate", "original publication year", "year published"),
    "rating": ("rating", "my rating", "star rating"),
    "tags": ("tags",),
    "languages": ("languages", "language"),
    "comments": ("comments",),
    "identifier:isbn": ("identifier:isbn", "isbn13", "isbn", "isbn/uid"),
}
LAYOUTS = {
    "title": None,
    "title-dash-author": r"(?P<title>.*?) \- (?P<authors>.*)",
    "title-by-author": r"(?P<title>.*?) by (?P<authors>.*)",
    "title-slash-author": r"(?P<title>.*?) / (?P<authors>.*)",
    "title-paren-author": r"(?P<title>.*?) \((?P<authors>.*)\)",
    "title-tab-author": r"(?P<title>.*?)\t(?P<authors>.*)",
}


class ListError(ValueError):
    """The list or its options cannot be used."""


@dataclass
class Row:
    number: int
    values: dict = field(default_factory=dict)

    @property
    def title(self):
        return self.values.get("title", "")

    @property
    def authors(self):
        return split_authors(self.values.get("authors", ""))


def split_authors(text):
    """Calibre's string_to_authors with its default separators."""
    text = re.sub(r"(?i),?\s+(and|with)\s+", "&", text.replace("&&", "\uffff"))
    names = (name.strip().replace("\uffff", "&") for name in text.split("&"))
    return [name for name in names if name]


def tidy_title(text):
    text = re.sub(r'[*"“”]', "", re.sub(r"\s+", " ", text).strip())
    if text.endswith(" by"):
        text = text[:-3].strip()
    # A leading "3." is a position in the list, but "1.5" is part of the title.
    return re.sub(r"^\d+\.(?!\d)", "", text).strip().strip(",.").strip()


def tidy_authors(text):
    text = re.sub(r"\s+", " ", text).strip().removeprefix(",").strip()
    if text.lower().startswith("by "):
        text = text[3:].strip()
    text = re.sub(r"^\d+\.", "", text)
    if ";" in text:
        text = " & ".join(name.strip() for name in text.split(";"))
    return " & ".join(name.replace("&", "&&") for name in split_authors(text))


def _tidy(values):
    # Goodreads writes "Dune (Dune Chronicles, #1)".
    match = re.fullmatch(
        r"(.*\S)\s+\(([^()#]+?),?\s+#(\d+(?:\.\d+)?)\)", values.get("title", "").strip()
    )
    if match and not values.get("series"):
        values["title"], values["series"], values["series_index"] = match.groups()
    for name, clean in (("title", tidy_title), ("authors", tidy_authors)):
        if values.get(name):
            values[name] = clean(values[name])
    if values.get("pubdate"):
        values["pubdate"] = values["pubdate"].replace("(", "").replace(")", "").strip()
    return values


def _unwrap(name, text):
    """Undo ="9780441013593" and [9780441013593], which exports use for ISBNs."""
    text = text.strip()
    if name.startswith("identifier:"):
        text = re.sub(r'^="(.*)"$', r"\1", text)
        text = re.sub(r"^\[(.*)\]$", r"\1", text).strip()
    return text


def valid_field(name):
    return (
        name in FIELDS
        or re.fullmatch(r"identifier:[^\s:,]+", name) is not None
        or re.fullmatch(r"#\w+", name) is not None
    )


def parse_map(entries):
    """`field=Column` pairs from repeated or comma-separated --map values."""
    mapping = {}
    for entry in entries or ():
        for pair in re.split(r",(?=\s*[#\w:]+=)", entry):
            name, _, column = pair.partition("=")
            name, column = name.strip().lower(), column.strip()
            name = {"author": "authors", "isbn": "identifier:isbn"}.get(name, name)
            if not column or not valid_field(name):
                raise ListError(f"--map needs FIELD=COLUMN, not {pair.strip()!r}")
            mapping[name] = column
    return mapping


def _columns(headers, mapping, width):
    """Field name to the column positions that can supply it, best first."""
    positions = {}
    for number, header in enumerate(headers):
        positions.setdefault(header.strip().lower(), number)
    found = {}
    if headers:
        for name, aliases in _ALIASES.items():
            if hits := [positions[alias] for alias in aliases if alias in positions]:
                found[name] = hits
        for header, number in positions.items():
            if valid_field(header) and header not in found:
                found[header] = [number]
    for name, column in mapping.items():
        if column.lower() in positions:
            found[name] = [positions[column.lower()]]
        elif column.isdigit() and 1 <= int(column) <= width:
            found[name] = [int(column) - 1]
        else:
            known = ", ".join(header for header in headers if header.strip())
            raise ListError(
                f"the list has no column {column!r}"
                + (f"; it has {known}" if known else f"; it has {width} columns")
            )
    return found


def _restyle(values, names, mapping):
    """Undo how a recognized export writes a field, unless --map chose the column."""
    authors = values.get("authors")
    if authors and "authors" not in mapping:
        if "isbn/uid" in names:
            # StoryGraph: "Terry Pratchett, Neil Gaiman".
            values["authors"] = " & ".join(authors.split(","))
        elif "primary author" in names:
            # LibraryThing: "Doctorow, Cory".
            last_first = authors.split(",", 1)
            values["authors"] = " ".join(map(str.strip, reversed(last_first)))
    if "isbn/uid" in names and "identifier:isbn" not in mapping:
        # StoryGraph puts its own ID here when a book has no ISBN.
        if not isbn13(values["identifier:isbn"]):
            values["identifier:isbn"] = ""
    return values


def _table(text, options):
    delimiter = options.delimiter or ("\t" if options.kind == "tsv" else ",")
    previous = csv.field_size_limit(16 * 1024 * 1024)
    try:
        records = list(
            csv.reader(
                io.StringIO(text, newline=""),
                delimiter=delimiter,
                quoting=csv.QUOTE_NONE if options.no_quotes else csv.QUOTE_MINIMAL,
            )
        )
    except csv.Error as exc:
        raise ListError(f"the list is not readable as a table: {exc}") from exc
    finally:
        csv.field_size_limit(previous)
    headers = []
    first = 1
    if not options.no_header:
        while records and not any(cell.strip() for cell in records[0]):
            records, first = records[1:], first + 1
        if records:
            headers, records, first = records[0], records[1:], first + 1
    width = max(map(len, [headers, *records]), default=0)
    mapping = options.mapping
    names = {header.strip().lower() for header in headers}
    if {"primary author", "date"} <= names:
        # LibraryThing's Date is the publication year.
        mapping = {"pubdate": "date"} | mapping
    columns = _columns(headers, mapping, width)
    for number, record in enumerate(records, first):
        values = {
            name: next(
                (
                    text
                    for position in positions
                    if position < len(record)
                    and (text := _unwrap(name, record[position]))
                ),
                "",
            )
            for name, positions in columns.items()
        }
        yield number, _restyle(values, names, mapping)


def _json_text(name, value):
    if value is None or isinstance(value, dict):
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        parts = [str(part).strip() for part in value if part is not None]
        if name == "authors":
            return " & ".join(part.replace("&", "&&") for part in parts)
        return ", ".join(parts)
    return str(value)


def _objects(text, options):
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ListError(f"the list is not valid JSON: {exc}") from exc
    if isinstance(data, dict):
        data = data.get("books")
    if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
        raise ListError('a JSON list needs an array of objects, or {"books": [...]}')
    headers = []
    spellings = {}
    for row in data:
        for key in row:
            folded = str(key).casefold()
            if folded not in spellings:
                spellings[folded] = str(key)
                headers.append(str(key))
    columns = _columns(headers, options.mapping, 0)
    for number, row in enumerate(data, 1):
        # JSON keys vary in case across rows ("ISBN" vs "isbn"); the
        # column resolves against each row's own spelling (#213).
        lookup = {str(key).casefold(): key for key in row}
        yield (
            number,
            {
                name: next(
                    (
                        text
                        for position in positions
                        if (
                            text := _unwrap(
                                name,
                                _json_text(
                                    name,
                                    row.get(lookup.get(headers[position].casefold())),
                                ),
                            )
                        )
                    ),
                    "",
                )
                for name, positions in columns.items()
            },
        )


def _lines(text, options):
    pattern = options.text_pattern or LAYOUTS[options.text_layout]
    names = {}
    if pattern:

        def group(match):
            # Python group names allow no colon, so identifier:isbn gets a stand-in.
            name = {"author": "authors", "isbn": "identifier:isbn"}.get(
                match[1].lower(), match[1].lower()
            )
            if not valid_field(name):
                raise ListError(f"unknown field {match[1]!r} in the text pattern")
            names[f"field{len(names)}"] = name
            return f"(?P<field{len(names) - 1}>"

        try:
            pattern = re.compile(re.sub(r"\(\?P<([^>]+)>", group, pattern))
        except re.error as exc:
            raise ListError(f"invalid text pattern: {exc}") from exc
    for number, line in enumerate(text.split("\n"), 1):
        values = {"title": line}
        if pattern and (match := pattern.match(line)):
            values = {"title": ""} | {
                names[key]: _unwrap(names[key], found or "")
                for key, found in match.groupdict().items()
            }
        yield number, values


def read(path, options):
    """Every row that holds anything, in list order."""
    try:
        text = path.read_text(encoding=options.encoding)
    except (UnicodeError, LookupError) as exc:
        raise ListError(f"{path}: {exc}; choose another --encoding") from exc
    reader = {"json": _objects, "text": _lines}.get(options.kind, _table)
    rows = []
    for number, values in reader(text.removeprefix("\ufeff"), options):
        values = {name: value.strip() for name, value in values.items()}
        if any(values.values()):
            rows.append(Row(number, values if options.no_tidy else _tidy(values)))
    if not rows:
        raise ListError("the list has no rows")
    return rows[::-1] if options.reverse else rows
