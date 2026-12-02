# Ported from calibre's utils/titlecase.py (original Perl by John Gruber,
# Python by Stuart Colville, non-ASCII updates by Kovid Goyal; MIT/GPL-3),
# for the CalibreQuarry plugin host per docs/crosswalk.md.

"""calibre's titlecase: the title-case algorithm upstream's
check_title_case and the quality_check plugin compare against."""

from __future__ import annotations

import re

_SMALL = r"a|an|and|as|at|but|by|en|for|if|in|of|on|or|the|to|v\.?|via|vs\.?"
_PUNCT = r"""!"#$%&'‘’()*+,\-‒–—―./:;?@[\\\]_`{|}~"""

_SMALL_WORDS = re.compile(rf"^({_SMALL})$", re.IGNORECASE)
_INLINE_PERIOD = re.compile(r"[a-z]\.[a-z]", re.IGNORECASE)
_UC_ELSEWHERE = re.compile(rf"[{_PUNCT}]*?[a-zA-Z]+[A-Z]+?")
_CAPFIRST = re.compile(rf"^[{_PUNCT}]*?(\w)", re.UNICODE)
_SMALL_FIRST = re.compile(rf"^([{_PUNCT}]*)({_SMALL})\b", re.IGNORECASE | re.UNICODE)
_SMALL_LAST = re.compile(rf"\b({_SMALL})[{_PUNCT}]?$", re.IGNORECASE | re.UNICODE)
_SMALL_AFTER_NUM = re.compile(r"(\d+\s+)(a|an|the)\b", re.IGNORECASE | re.UNICODE)
_SUBPHRASE = re.compile(rf"([:.;?!][ ])({_SMALL})\b", re.IGNORECASE)
_APOS_SECOND = re.compile(r"^[dol]['‘][a-z]+$", re.IGNORECASE)
_UC_INITIALS = re.compile(r"^(?:[A-Z]\.|[A-Z]\.[A-Z])+$")
_SPLIT_WS = re.compile(r"(\s+)")


def _capitalize(word: str) -> str:
    if not word:
        return word
    return word[0].upper() + word[1:].lower()


def titlecase(text: str) -> str:
    """Title-case text matching calibre's utils/titlecase.py semantics."""
    if not text:
        return text

    all_caps = text.upper() == text
    line: list[str] = []
    for word in _SPLIT_WS.split(text):
        if not word:
            continue
        if _SPLIT_WS.match(word) is not None:
            line.append(word)
            continue
        if all_caps:
            if _UC_INITIALS.match(word):
                line.append(word)
                continue
            word = word.lower()

        if _APOS_SECOND.match(word):
            word = word[0].upper() + word[1] + word[2].upper() + word[3:]
            line.append(word)
            continue
        if _INLINE_PERIOD.search(word) or _UC_ELSEWHERE.match(word):
            line.append(word)
            continue
        if _SMALL_WORDS.match(word):
            line.append(word.lower())
            continue

        hyphenated = [
            _CAPFIRST.sub(lambda m: m.group(0).upper(), item)
            for item in word.split("-")
        ]
        line.append("-".join(hyphenated))

    result = "".join(line)
    result = _SMALL_FIRST.sub(
        lambda m: f"{m.group(1)}{_capitalize(m.group(2))}", result
    )
    result = _SMALL_AFTER_NUM.sub(
        lambda m: f"{m.group(1)}{_capitalize(m.group(2))}", result
    )
    result = _SMALL_LAST.sub(lambda m: _capitalize(m.group(0)), result)
    result = _SUBPHRASE.sub(lambda m: f"{m.group(1)}{_capitalize(m.group(2))}", result)
    return result
