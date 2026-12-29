"""Match list rows to library books by identifier, then by title and author."""

import re
import unicodedata
from collections import defaultdict

# Upstream's order, strictest first.
_WITH_AUTHOR = (
    ("identical", "identical"),
    ("similar", "identical"),
    ("identical", "similar"),
    ("similar", "similar"),
    ("fuzzy", "similar"),
)
_TITLE_ONLY = (("identical", None), ("similar", None))
_LETTERS = str.maketrans(
    {"ß": "ss", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "ø": "o", "Ø": "O"}
    | {"đ": "d", "Đ": "D", "ł": "l", "Ł": "L", "ð": "d", "Ð": "D", "þ": "th", "Þ": "Th"}
)
_LETTERS |= str.maketrans("‘’ʼ“”„«»‐‑‒–—−", '\'\'\'"""""------')
_SUFFIXES = set("von van jr sr i ii iii second third md phd".split())


def _plain(text):
    """Remove accents and typographic punctuation.

    Other alphabets stay, so different titles stay different.
    """
    decomposed = unicodedata.normalize("NFKD", text.translate(_LETTERS))
    kept = (char for char in decomposed if not unicodedata.combining(char))
    return unicodedata.normalize("NFC", "".join(kept))


def _similar_title(title):
    text = _plain(title).strip().lower()
    for pattern, new in (
        (r"\[.*\]", ""),
        (r"\(.*\)", ""),
        (r"&", " and "),
        (r"[{}<>'\";,:#?]", ""),
        (r"^(a|the|an)\s+", ""),
        (r"[-._]", " "),
        (r"\s+", " "),
    ):
        text = re.sub(pattern, new, text)
    return text.strip()


def _fuzzy_title(title):
    main = re.sub(r"[\[{].*?[\]}]|[/:\\].*$", "", title)
    if len(main) > 1:
        title = main
    for pattern, new in (
        (r"\(.*\)", ""),
        (r"(\d+),(\d+)", r"\1\2"),
        (r"\s-", " "),
        (r"'(?!s)", ""),
        (r"[:,;+!@#$%^&*(){}.`~\"\s\[\]/]", " "),
    ):
        title = re.sub(pattern, new, title)
    return "".join(word for word in _plain(title).lower().split() if word != "the")


def _similar_authors(author):
    """The name without initials, as given and with its first part moved last."""
    text = _plain(re.sub(r"[-+.:;]", " ", author))
    parts = text.split()
    if "," in text:
        parts = parts[1:] + parts[:1]
    words = [re.sub(r"[,!@#$%^&*(){}`~\"\s\[\]/]", "", part).lower() for part in parts]
    words = [word for word in words if len(word) > 1 and word not in _SUFFIXES]
    return {" ".join(words), " ".join(words[1:] + words[:1])}


_TITLES = {
    "identical": str.lower,
    "similar": _similar_title,
    "fuzzy": _fuzzy_title,
}
_AUTHORS = {"identical": lambda name: {name.lower()}, "similar": _similar_authors}


def _keys(tier, title, authors):
    title_rule, author_rule = tier
    key = _TITLES[title_rule](title)
    if not key:
        return set()
    if author_rule is None:
        return {(key, "")}
    names = {name for author in authors for name in _AUTHORS[author_rule](author)}
    return {(key, name) for name in names if name}


def same_book_key(row):
    """What makes two missing rows the same book."""
    names = sorted(min(_similar_authors(name)) for name in row.authors)
    return _similar_title(row.title) or row.title.lower(), tuple(names)


def isbn13(text):
    from cquarry.helpers import isbn_check_digit_is_valid, to_isbn13

    return to_isbn13(text) if text and isbn_check_digit_is_valid(text) else None


class Matcher:
    def __init__(self, books, mode, id_type="isbn"):
        self.mode = mode
        self.id_type = id_type
        self._identifiers = defaultdict(set)
        self._maps = {tier: defaultdict(set) for tier in _WITH_AUTHOR + _TITLE_ONLY}
        for book in books:
            identifiers = book["identifiers"] or {}
            value = identifiers.get(id_type)
            if id_type == "uuid" and value is None:
                value = book["uuid"]
            if key := self._identifier(value):
                self._identifiers[key].add(book["id"])
            authors = [name.replace("|", ",") for name in book["authors"]]
            for tier, found in self._maps.items():
                for key in _keys(tier, book["title"], authors):
                    found[key].add(book["id"])

    def _identifier(self, value):
        value = (value or "").strip()
        return isbn13(value) if self.id_type == "isbn" else value

    def match(self, row):
        """(book IDs, how they were found); one ID is a match, more are ambiguous."""
        if self.mode != "titleauthor":
            wanted = self._identifier(row.values.get(f"identifier:{self.id_type}"))
            if wanted and (found := self._identifiers.get(wanted)):
                return sorted(found), self.id_type
            if self.mode != "isbn-then-title":
                return [], None
        for tier in _WITH_AUTHOR if row.authors else _TITLE_ONLY:
            found = set()
            for key in _keys(tier, row.title, row.authors):
                found |= self._maps[tier].get(key, set())
            if found:
                title, author = tier
                basis = f"{title} title" + (f", {author} author" if author else "")
                return sorted(found), basis
        return [], None
