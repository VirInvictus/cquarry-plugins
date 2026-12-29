"""Title, author and entity variation matching."""

from __future__ import annotations

import re
import unicodedata

DEFAULT_TITLE_SOUNDEX = 6
DEFAULT_AUTHOR_SOUNDEX = 8
DEFAULT_TAGS_SOUNDEX = 4


MATCHERS = ("identical", "similar", "soundex", "fuzzy", "ignore")


_LETTERS = str.maketrans(
    {"ß": "ss", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "ø": "o", "Ø": "O"}
    | {"đ": "d", "Đ": "D", "ł": "l", "Ł": "L", "ð": "d", "Ð": "D", "þ": "th", "Þ": "Th"}
)
_LETTERS |= str.maketrans("‘’ʼ“”„«»‐‑‒–—−", '\'\'\'"""""------')


def _plain(text: str) -> str:
    """The get_udc() substitution: accents and typographic punctuation removed.

    Letters of other alphabets stay. Dropping them left every such name empty,
    and unrelated books shared that empty key (#205).
    """
    decomposed = unicodedata.normalize("NFKD", text.translate(_LETTERS))
    kept = (
        char
        for char in decomposed
        if char.isascii()
        or char.isalnum()
        or (unicodedata.category(char)[0] == "M" and not unicodedata.combining(char))
    )
    return unicodedata.normalize("NFC", "".join(kept))


# ------------------------------------------------------- matcher ladder

IGNORE_AUTHOR_WORDS = frozenset(
    ["von", "van", "jr", "sr", "i", "ii", "iii", "second", "third", "md", "phd"]
)


def _fuzzy_it(text: str) -> str:
    """The automerge strip: punctuation, leading article, separators."""
    text = text.strip().lower()
    text = re.sub(r"[\[\](){}<>'\";,:#]", "", text)
    text = re.sub(r"^(a|the|an)\s+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"[-._]", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _soundex(name: str, length: int = 4) -> str:
    """Knuth-conforming soundex (Gregory Jorgensen's public-domain port,
    carried verbatim from upstream)."""
    digits = "01230120022455012623010202"
    sndx = ""
    fc = ""
    orda = ord("A")
    ordz = ord("Z")
    for c in name.upper():
        ordc = ord(c)
        if orda <= ordc <= ordz:
            if not fc:
                fc = c
            d = digits[ordc - orda]
            if not sndx or (d != sndx[-1]):
                sndx += d
    if not fc:
        # A string with no ASCII letters ("1984", pure non-Latin) has no
        # soundex (#157): an empty hash, never a "0000" that would
        # collapse unrelated entities into one cluster.
        return ""
    sndx = fc + sndx[1:]
    sndx = sndx.replace("0", "")
    return (sndx + (length * "0"))[:length]


_TITLE_SUBTITLE = re.compile(r"([\(\[\{].*?[\)\]\}]|[/:\\].*$)")
_TITLE_PATTERNS = [
    (
        r"(?i)[({\[](\d{4}|omnibus|anthology|hardcover|paperback|mass\s*market|edition|ed\.)[\])}]",
        "",
    ),
    (r"(?i)[({\[].*?(edition|ed.).*?[\]})]", ""),
    (r"(\d+),(\d+)", r"\1\2"),
    (r"(\s-)", " "),
    (r"'(?!s)", ""),
    (r'[:,;+!@#$%^&*(){}.`~"\s\[\]/]', " "),
]
_TITLE_SUBSTITUTIONS = tuple(
    (re.compile(pattern, re.IGNORECASE), replacement)
    for pattern, replacement in _TITLE_PATTERNS
)
_AUTHOR_PUNCTUATION = re.compile(r'[,!@#$%^&*(){}`~"\s\[\]/]')


def _get_title_tokens(title: str):
    """Fuzzy-title tokens: subtitle dropped, edition parens dropped,
    a/the dropped, lowercase (upstream's patterns verbatim)."""
    if not title:
        return
    trimmed = _TITLE_SUBTITLE.sub("", title)
    if len(trimmed) > 1:
        title = trimmed
    for pat, repl in _TITLE_SUBSTITUTIONS:
        title = pat.sub(repl, title)
    title = _plain(title)
    for token in title.split():
        token = token.strip()
        if token and token.lower() not in ("a", "the"):
            yield token.lower()


def identical_title_match(title, lang=None):
    return (lang or "") + title.lower()


def similar_title_match(title, lang=None):
    result = _fuzzy_it(_plain(title))
    return (lang or "") + result


def soundex_title_match(title, lang=None, length=DEFAULT_TITLE_SOUNDEX):
    result = _soundex(similar_title_match(title), length)
    return (lang or "") + result


def fuzzy_title_match(title, lang=None):
    tokens = list(_get_title_tokens(title))
    for i, tok in enumerate(tokens):
        if tok in ("&", "and", "or", "aka") and i > 0:
            tokens = tokens[:i]
            break
    result = "".join(tokens)
    return (lang or "") + result


def _get_author_tokens(author: str, strip_initials: bool = False):
    """Author tokens in first..last order (comma rotation), ignore words
    dropped, apostrophes kept for Irish names (upstream verbatim)."""
    if not author:
        return
    if "|" in author:
        from cquarry.helpers import unpipe_author

        author = unpipe_author(author)
    author = re.sub(r",([^\s])", ", \\1", author)
    au = re.sub(r"[-+.:;]", " ", author)
    au = _plain(au)
    parts = au.split()
    if "," in au:
        # ln, fn form: rotate the surname from the front to the end
        parts = parts[1:] + parts[:1]
    min_length = 1 if strip_initials else 0
    for tok in parts:
        tok = _AUTHOR_PUNCTUATION.sub("", tok).strip()
        if len(tok) > min_length and tok.lower() not in IGNORE_AUTHOR_WORDS:
            yield tok.lower()


def identical_authors_match(author):
    return author.lower(), None


def similar_authors_match(author):
    tokens = list(_get_author_tokens(author, strip_initials=True))
    ahash = " ".join(tokens)
    rev_ahash = None
    if len(tokens) > 1:
        tokens = tokens[1:] + tokens[:1]
        rev_ahash = " ".join(tokens)
    return ahash, rev_ahash


def soundex_authors_match(author, length=DEFAULT_AUTHOR_SOUNDEX):
    tokens = list(_get_author_tokens(author))
    if len(tokens) <= 1:
        return _soundex("".join(tokens), length), None
    # Surname fronted so the soundex focuses on it (upstream's rule).
    new_tokens = [tokens[-1]]
    new_tokens.extend(tokens[:-1])
    ahash = _soundex("".join(new_tokens), length)
    rev_ahash = None
    if len(tokens) > 1:
        rev_ahash = _soundex("".join(tokens), length)
    return ahash, rev_ahash


def fuzzy_authors_match(author):
    tokens = list(_get_author_tokens(author))
    if not tokens:
        return "", None
    if len(tokens) == 1:
        return tokens[0], None
    # Initial plus surname, no reversed permutation: A. Bronte is
    # "ABronte", never "BA" (upstream's comment, behavior is the point).
    return "".join([tokens[0][0], tokens[-1]]), None


TITLE_FNS = {
    "identical": identical_title_match,
    "similar": similar_title_match,
    "soundex": soundex_title_match,
    "fuzzy": fuzzy_title_match,
}
AUTHOR_FNS = {
    "identical": identical_authors_match,
    "similar": similar_authors_match,
    "soundex": soundex_authors_match,
    "fuzzy": fuzzy_authors_match,
}


_ENTITY_DROP_WORDS = {
    "series": frozenset(("the", "a", "and")),
    "tags": frozenset(("the", "a", "and")),
    "publishers": frozenset(
        ("the", "inc", "ltd", "limited", "llc", "co", "pty", "usa", "uk")
    ),
}
_ENTITY_PUNCTUATION = re.compile(r"""[,!@#$%^&*(){}`~'"\s\[\]/]""")
_ENTITY_SEPARATORS = re.compile(r"[-+.:;]")


def _variation_keys(name, item, match):
    if item == "authors":
        forward, reverse = AUTHOR_FNS[match](name)
        return (forward, reverse) if reverse and reverse != forward else (forward,)

    name = _plain(_ENTITY_SEPARATORS.sub(" ", name)).lower()
    drop = _ENTITY_DROP_WORDS[item]
    tokens = [
        token
        for part in name.split()
        if (token := _ENTITY_PUNCTUATION.sub("", part)) and token not in drop
    ]
    if match == "similar":
        return (" ".join(tokens),)
    if match == "soundex":
        length = (
            DEFAULT_TAGS_SOUNDEX
            if item == "tags" or len(tokens) < 2
            else DEFAULT_TITLE_SOUNDEX
        )
        return (_soundex("".join(tokens), length),)
    size = 2 if item == "publishers" and tokens and len(tokens[0]) == 1 else 1
    return (" ".join(tokens[:size]),)
