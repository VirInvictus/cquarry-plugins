"""Title, author and entity variation matching."""

from __future__ import annotations

import re
import unicodedata

DEFAULT_TITLE_SOUNDEX = 6
DEFAULT_AUTHOR_SOUNDEX = 8
DEFAULT_TAGS_SOUNDEX = 4


MATCHERS = ("identical", "similar", "soundex", "fuzzy", "ignore")


def _decode_ascii(text: str) -> str:
    """The get_udc() substitution: an NFKD strip to plain ASCII."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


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
    title = _decode_ascii(title)
    for token in title.split():
        token = token.strip()
        if token and token.lower() not in ("a", "the"):
            yield token.lower()


def identical_title_match(title, lang=None):
    return (lang or "") + title.lower()


def similar_title_match(title, lang=None):
    result = _fuzzy_it(_decode_ascii(title))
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
    au = _decode_ascii(au)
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


def _variation_hash(name, item, match):
    if match == "similar":
        fns = {
            "authors": similar_authors_match,
            "series": lambda s: (_fuzzy_it(s), None),
            "publishers": lambda s: (_fuzzy_it(s), None),
            "tags": lambda s: (_fuzzy_it(s), None),
        }
        if item == "authors":
            return similar_authors_match(name)[0]
        return fns[item](name)[0]
    if match == "soundex":
        if item == "authors":
            length = DEFAULT_AUTHOR_SOUNDEX
        elif item == "tags":
            length = DEFAULT_TAGS_SOUNDEX
        else:
            length = DEFAULT_TITLE_SOUNDEX
        source = name
        if item == "authors":
            tokens = list(_get_author_tokens(name))
            source = (tokens[-1] + "".join(tokens[:-1])) if tokens else ""
        return _soundex(_fuzzy_it(source), length)
    # fuzzy
    if item == "authors":
        return fuzzy_authors_match(name)[0]
    tokens = list(_get_title_tokens(name))
    return tokens[0] if tokens else ""
