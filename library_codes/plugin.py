"""Look up Library of Congress classifications using the host's network gate."""

import argparse
import contextlib
import hashlib
import json
import math
import os
import random
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from cquarry.helpers import isbn_check_digit_is_valid, to_isbn13, unpipe_author
from vir_tui import core as ui

SRU_BASE = "http://lx2.loc.gov:210/LCDB"
MODS_NS = {"mods": "http://www.loc.gov/mods/v3"}
SRW_NS = "{http://www.loc.gov/zing/srw/}"


# Consecutive network failures after which we stop rather than keep hammering
# a service that has clearly stopped answering us.
ABORT_AFTER_CONSECUTIVE_FAILURES = 8

# ElementTree does not resolve external entities (so no XXE), but expat will
# happily expand nested internal entities: a hostile or MITM'd response could
# billion-laughs us. defusedxml is the usual answer and is not available here
# (stdlib-only project), so we cap the bytes we are willing to parse instead.
# A five-record MODS response is a few tens of KB; 8 MB is far above any real
# answer and far below anything that hurts.
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


# --------------------------------------------------------------------------
# classification guards (issue #10)
# --------------------------------------------------------------------------
# LoC's LCDB answers mix real classifications with placeholder 050s: the
# ebook-preview program's records carry MLCM/MLCS control numbers, CPB box
# numbers, and "ACQUISITION IN PROCESS" placeholders, and children's records
# put "[Fic]" where a Dewey number belongs. Stored verbatim (80 such values
# found in the live library, 2026-10-11), each poisons the composite column
# and rides reconcile into every embed. Both guards treat junk as a miss: the
# work genuinely has no classification yet, so it lands in the misses
# worklist like any other gap.
_LCC_SHAPE = re.compile(r"^[A-Z]{1,3} ?\d{1,4}(?:\.\d+)?")
_LCC_PLACEHOLDER_PREFIXES = ("MLCM", "MLCS", "CPB")
_DDC_SHAPE = re.compile(r"^\d{1,3}(?:\.\d+)?")


def valid_lcc(value: str) -> bool:
    """Does this 050 look like a classification and not a control number or
    acquisition placeholder? The shape gate is the issue's suggested one; the
    prefix/keyword gate names the families that can still wear a
    classification shape ("MLC 2024/..." would pass the regex)."""
    v = (value or "").strip()
    if not v:
        return False
    head = v.upper()
    if head.startswith(_LCC_PLACEHOLDER_PREFIXES) or "IN PROCESS" in head:
        return False
    return bool(_LCC_SHAPE.match(v))


def valid_ddc(value: str) -> bool:
    """Dewey is numeric; bracketed shelf marks ([Fic]) and word values are
    not Dewey numbers, whatever the record's authority tag claims."""
    v = (value or "").strip()
    return bool(v) and bool(_DDC_SHAPE.match(v))


_CODE_GUARDS = {"lcc": valid_lcc, "ddc": valid_ddc}


def sanitize_codes(codes: dict[str, str]) -> dict[str, str]:
    """Drop junk classifications from a codes dict. Applied in parse_mods and
    again wherever codes are read back, because the on-disk cache carries
    entries written before the guard existed."""
    out = (
        {key: val for key, val in codes.items() if isinstance(val, str)}
        if isinstance(codes, dict)
        else {}
    )
    for key, guard in _CODE_GUARDS.items():
        if key in out and not guard(out[key]):
            del out[key]
    return out


# --------------------------------------------------------------------------
# cache
# --------------------------------------------------------------------------
def load_cache(path: str) -> dict[str, dict]:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError:
        return {}


def save_cache(context, path: Path, cache: dict[str, dict]) -> None:
    with context.open_output(path) as (fh, _):
        json.dump(cache, fh, indent=1, sort_keys=True)


# --------------------------------------------------------------------------
# LoC SRU
# --------------------------------------------------------------------------
def sru_url(cql: str, max_records: int = 5) -> str:
    query = urllib.parse.quote(cql, safe="")
    return (
        f"{SRU_BASE}?version=1.1&operation=searchRetrieve&recordSchema=mods"
        f"&maximumRecords={max_records}&query={query}"
    )


def isbn_query(isbn: str) -> str:
    cleaned = isbn.replace('"', "").replace("\\", "\\\\")
    return f'bath.isbn="{cleaned}"'


def title_fragment(title: str, cap: int = 45) -> str:
    """The distinctive-fragment query shape the library CLAUDE.md coverage
    rule documents (issue #36): LoC's title index matches the whole indexed
    string, so the DB's full title-with-subtitle returns nothing. Cut at the
    first colon, then cap on a word boundary. A title that leaves nothing
    (a leading colon) comes back empty; the caller falls back to the full
    title, no worse than the old query."""
    frag = (title or "").split(":", 1)[0].strip()
    if len(frag) > cap:
        frag = frag[:cap].rsplit(" ", 1)[0]
    return frag


def author_surname(name: str) -> str:
    """The surname a work-level lookup needs before it can run: the
    pre-comma heading of a 'Last, First' stored form, else the last token of
    a plain display name. Empty when unusable (no name, or the Calibre
    'Unknown' placeholder): the caller skips the fallback then, because the
    client-side filter could never certify a record for it."""
    s = " ".join(unpipe_author(name).split())
    if not s or s.lower() == "unknown":
        return ""
    if "," in s:
        return s.split(",", 1)[0].strip().lower()
    return s.rsplit(" ", 1)[-1].lower()


def work_query(fragment: str) -> str:
    """The work-level CQL, one title-fragment clause. The September 2026
    hand pass paired the title with `bath.author=`; issue #36 retired both
    halves of that shape: the full DB title dies on its subtitle in the
    title index, and lx2 intermittently answers `bath.author`/`bath.name`
    clauses with the unsupported-attribute diagnostic (1/16, Bib-1 114)
    while accepting the same forms at other times, so the author filters
    client-side. Strip double quotes and escape backslashes as in the ISBN
    query so the fragment remains a single quoted value."""
    cleaned = (fragment or "").replace('"', "").replace("\\", "\\\\")
    return f'bath.title="{cleaned}"'


def work_cache_key(title: str, author: str) -> str:
    """Key stricter work lookups by full title and author."""

    def norm(s: str) -> str:
        return " ".join(unicodedata.normalize("NFC", s or "").split()).casefold()

    evidence = json.dumps(
        (norm(title), norm(unpipe_author(author))), ensure_ascii=False
    )
    return f"work:v2:{evidence}"


class SRUDiagnostic(Exception):
    """The SRU server answered with a diagnostic instead of records."""


class SRUResponseError(SRUDiagnostic):
    """The response body is not an SRU records answer at all: unparseable
    XML, a wrong root element, an oversize body. This is the issue-#36
    throttle gate: a rate-limit or proxy page must never fall through the
    parser as {}, because the caller caches a miss. Retried like a network
    error and never strict-fatal: the query form cannot produce a non-SRU
    body, so the first-query abort does not apply."""


def _parse_srw(raw: bytes) -> ET.Element:
    """The shared SRU answer gate: parse, prove the body IS a
    searchRetrieveResponse, and surface a server diagnostic. A genuine
    zero-hit answer is always well-formed SRU carrying no records, so an
    unparseable body reads as a failed request (SRUResponseError), never as
    a cacheable miss."""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        raise SRUResponseError(
            "response is not well-formed XML (a throttle or proxy page?)"
        )
    if root.tag != f"{SRW_NS}searchRetrieveResponse":
        raise SRUResponseError(
            f"response is not an SRU answer (root element {root.tag})"
        )
    diag = root.find(f".//{SRW_NS}diagnostics")
    if diag is not None:
        msg = root.find(".//{http://www.loc.gov/zing/srw/diagnostic/}message")
        raise SRUDiagnostic(msg.text if msg is not None else "unknown diagnostic")
    return root


def _record_codes(mods: ET.Element) -> dict[str, str]:
    """The validated {'lcc': ..., 'ddc': ...} one MODS record carries; junk
    values (issue #10) are absent, never stored."""
    out: dict[str, str] = {}
    for authority, guard in _CODE_GUARDS.items():
        for el in mods.findall(
            f"./mods:classification[@authority='{authority}']", MODS_NS
        ):
            value = (el.text or "").strip()
            if guard(value):
                out[authority] = value
                break
    return out


def _record_authors(mods: ET.Element) -> list[str]:
    """Collect each MODS name heading without treating its parts as authors."""
    headings = []
    for name in mods.findall("./mods:name", MODS_NS):
        family = name.findtext("./mods:namePart[@type='family']", "", MODS_NS).strip()
        if family:
            given = " ".join(
                (part.text or "").strip()
                for part in name.findall("./mods:namePart[@type='given']", MODS_NS)
            )
            headings.append(f"{family}, {given}")
        else:
            headings.extend(
                part.text.strip()
                for part in name.findall("./mods:namePart", MODS_NS)
                if part.text and part.text.strip() and part.get("type") is None
            )
    return headings


def _words(value: str) -> list[str]:
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFC", value).casefold())


def _name_parts(name: str) -> tuple[list[str], list[str]]:
    head, comma, tail = name.partition(",")
    if comma:
        return _words(head), _words(tail.split(",", 1)[0])
    words = _words(head)
    return words[-1:], words[:-1]


def author_matches(name_parts: list[str], author: str) -> bool:
    """Require a matching surname and compatible given names when supplied."""
    author = unpipe_author(author)
    if not author_surname(author):
        return False
    family, given = _name_parts(author)
    stored_words = _words(author)
    for heading in name_parts:
        record_family, record_given = _name_parts(heading)
        if not record_family:
            continue
        candidate_family, candidate_given = family, given
        if "," not in author and stored_words[-len(record_family) :] == record_family:
            candidate_family = record_family
            candidate_given = stored_words[: -len(record_family)]
        if candidate_family == record_family and all(
            left == right or (min(len(left), len(right)) == 1 and left[0] == right[0])
            for left, right in zip(candidate_given, record_given)
        ):
            return True
    return False


def _title_matches(mods: ET.Element, title: str) -> bool:
    expected = _words(title)
    if not expected:
        return False
    for info in mods.findall("./mods:titleInfo", MODS_NS):
        main = info.findtext("./mods:title", "", MODS_NS)
        subtitle = info.findtext("./mods:subTitle", "", MODS_NS)
        article = info.findtext("./mods:nonSort", "", MODS_NS)
        full_title = f"{main} {subtitle}"
        if expected in (_words(full_title), _words(f"{article} {full_title}")):
            return True
    return False


def _mod_records(raw):
    return _parse_srw(raw).iterfind(f".//{SRW_NS}recordData/mods:mods", MODS_NS)


def _first_codes(records):
    out = {}
    for mods in records:
        for authority, value in _record_codes(mods).items():
            out.setdefault(authority, value)
    return out


def parse_mods(raw: bytes) -> dict[str, str]:
    """Return the first valid classification for each authority."""
    return _first_codes(_mod_records(raw))


def parse_mods_for_author(raw: bytes, author: str, title: str) -> dict[str, str]:
    """Accept classifications from records matching the full work title and author."""
    return _first_codes(
        mods
        for mods in _mod_records(raw)
        if _title_matches(mods, title) and author_matches(_record_authors(mods), author)
    )


def _text_values(element, path):
    return [
        (node.text or "").strip()[:500]
        for node in element.findall(path, MODS_NS)
        if (node.text or "").strip()
    ]


def _record_evidence(raw, query, source):
    records = []
    for index, record in enumerate(_parse_srw(raw).iterfind(f".//{SRW_NS}record"), 1):
        for mods in record.findall(f"./{SRW_NS}recordData/mods:mods", MODS_NS):
            lccn = next(iter(_text_values(mods, "./mods:identifier[@type='lccn']")), "")
            lccn = "".join(lccn.split()).lower()
            uri = (
                f"https://lccn.loc.gov/{lccn}"
                if re.fullmatch(r"[a-z]{0,3}[0-9]{8,10}", lccn)
                else None
            )
            record_id = (
                record.findtext(f"./{SRW_NS}recordIdentifier") or lccn or ""
            ).strip()[:256] or None
            titles = []
            for title in mods.findall("./mods:titleInfo", MODS_NS):
                parts = [
                    title.findtext(f"./mods:{name}", "", MODS_NS)
                    for name in ("nonSort", "title", "subTitle")
                ]
                value = " ".join(part.strip() for part in parts if part.strip())
                if value:
                    titles.append(value[:500])
            codes = []
            for field in mods.findall("./mods:classification", MODS_NS):
                scheme = (field.get("authority") or "").lower()
                value = (field.text or "").strip()[:150]
                if scheme in _CODE_GUARDS and _CODE_GUARDS[scheme](value):
                    codes.append(
                        {
                            "scheme": scheme,
                            "authority": field.get("authority"),
                            "value": value,
                        }
                    )
            records.append(
                {
                    "position": index,
                    "record_id": record_id,
                    "record_url": uri,
                    "titles": titles,
                    "authors": _record_authors(mods)[:20],
                    "contributor_roles": [
                        {
                            "name_parts": _text_values(name, "./mods:namePart"),
                            "roles": _text_values(name, "./mods:role/mods:roleTerm"),
                        }
                        for name in mods.findall("./mods:name", MODS_NS)[:20]
                    ],
                    "identifiers": [
                        {
                            "type": node.get("type"),
                            "value": (node.text or "").strip()[:256],
                        }
                        for node in mods.findall("./mods:identifier", MODS_NS)[:30]
                        if (node.text or "").strip()
                    ],
                    "dates": _text_values(mods, "./mods:originInfo/mods:dateIssued"),
                    "editions": _text_values(mods, "./mods:originInfo/mods:edition"),
                    "formats": _text_values(
                        mods, "./mods:physicalDescription/mods:form"
                    ),
                    "classifications": codes,
                }
            )
    return {
        "_catalog": {
            "query": query,
            "query_url": source,
            "retrieved_at": datetime.now(UTC).isoformat(),
            "response_sha256": hashlib.sha256(raw).hexdigest(),
            "records": records,
        }
    }


def _match_record(record, target, via):
    wanted_title = _words(target["title"])
    titles = record["titles"]
    match_title = any(
        wanted_title
        in (_words(title), _words(re.sub(r"^(?:the|a|an)\s+", "", title, flags=re.I)))
        for title in titles
    )
    names = record["authors"]
    author = next(iter(target.get("authors") or ()), "")
    if author and not author_surname(author):
        # Calibre's "Unknown" placeholder (any author whose surname is
        # empty) carries no contributor evidence (#154): treat it as
        # absent, so an exact ISBN + title match classifies as "edition"
        # instead of a false conflict. compatible_author stays False, so
        # a work-level fallback still requires a real surname.
        author = ""
    compatible_author = author_matches(names, author) if author else False
    full_name = bool(
        author
        and _name_parts(unpipe_author(author))[1]
        and any(
            _name_parts(name)[1] and author_matches([name], author) for name in names
        )
    )
    isbn = to_isbn13(target["isbn"])
    observed = {
        normalized
        for item in record["identifiers"]
        if item["type"] == "isbn"
        and (raw := re.split(r"\s*\(", item["value"], maxsplit=1)[0])
        and isbn_check_digit_is_valid(raw)
        and (normalized := to_isbn13(raw))
    }
    if titles and not match_title:
        return "conflict", "catalogue title differs"
    if names and author and not compatible_author:
        return "conflict", "catalogue contributor differs"
    if via == "isbn" and isbn is not None and isbn in observed:
        if len(observed) > 1:
            return "ambiguous", "catalogue record lists several distinct ISBNs"
        return "edition", None
    if via == "isbn" and observed:
        return "conflict", "catalogue ISBN differs"
    if match_title and compatible_author:
        if full_name and via == "work":
            return "work", None
        return (
            "ambiguous",
            "exact edition ISBN or full contributor evidence is unavailable",
        )
    return "ambiguous", "record lacks corroborating work or edition evidence"


def _worth_review(records, target):
    """Is any record with a code plausibly this book? A title search also
    returns unrelated books that share a word, and those are not a review."""
    author = next(iter(target.get("authors") or ()), "")
    return any(
        record.get("classifications")
        and (record["match"] != "conflict" or author_matches(record["authors"], author))
        for record in records
    )


def _select_classifications(response, target, via, record_id, cached):
    catalog = response.get("_catalog") if isinstance(response, dict) else None
    if not isinstance(catalog, dict) or not isinstance(catalog.get("records"), list):
        legacy = sanitize_codes(response)
        return {}, {
            "status": "review_required" if legacy else "miss",
            "source": "legacy_cache" if cached else "unavailable",
            "via": via,
            "legacy_codes": legacy,
            "records": [],
            "selected": {},
            "conflicts": {},
        }

    records = []
    choices = {scheme: {} for scheme in _CODE_GUARDS}
    for record in catalog["records"]:
        if not isinstance(record, dict):
            continue
        try:
            kind, reason = _match_record(record, target, via)
            codes = record["classifications"]
        except KeyError, TypeError, AttributeError, IndexError:
            continue
        records.append({**record, "match": kind, "reason": reason})
        if record_id is None:
            eligible = kind in ("edition", "work")
        else:
            eligible = kind != "conflict" and record.get("record_id") == record_id
        if not eligible:
            continue
        for code in codes:
            scheme, value = code.get("scheme"), code.get("value")
            if (
                scheme in choices
                and isinstance(value, str)
                and _CODE_GUARDS[scheme](value)
            ):
                choices[scheme].setdefault(value, []).append(
                    {
                        "record_id": record.get("record_id"),
                        "record_url": record.get("record_url"),
                        "position": record.get("position"),
                    }
                )
    selected = {}
    conflicts = {}
    for scheme, values in choices.items():
        if len(values) == 1:
            value, owners = next(iter(values.items()))
            selected[scheme] = {"value": value, "records": owners}
        elif values:
            conflicts[scheme] = values
    status = (
        "review_required"
        if conflicts
        or (any(row.get("classifications") for row in records) and not selected)
        else "matched"
        if selected
        else "miss"
    )
    if record_id and not selected:
        status = "review_required"
    decision = {
        **catalog,
        "source": "cache" if cached else "live",
        "via": via,
        "status": status,
        "records": records,
        "selected": selected,
        "conflicts": conflicts,
        "reviewed_record_id": record_id,
    }
    return {scheme: item["value"] for scheme, item in selected.items()}, decision


def fetch_codes(
    network,
    cql: str,
    timeout: int,
    retries: int = 3,
    *,
    strict: bool = False,
    max_records: int = 5,
    author: str | None = None,
    title: str = "",
    evidence: bool = False,
) -> dict | None:
    """Query LoC with one CQL string. Returns a dict (possibly empty) or None
    on failure.

    SRU diagnostics are retried like network errors rather than treated as fatal.
    LoC intermittently answers a perfectly good query with "Query feature
    unsupported" when it is under load: an ISBN that failed that way mid-run
    returned a record on the very next try. Aborting the whole pass on one of
    those throws away hours of work for a server hiccup.

    A body that is not an SRU answer at all (SRUResponseError: the throttle
    page, a proxy body, truncated XML) retries the same way and comes back
    None, so nothing is ever cached from it (issue #36's cache poisoning:
    hundreds of throttled requests once landed as {} permanent misses). A
    genuine zero-hit parses to {} and stays cacheable.

    `strict` is set for the very first query of a run. There a diagnostic is far
    more likely to mean the query form itself is wrong (the plugin's dead
    `dc.identifier` index answers this way every single time), which is worth
    failing loudly and immediately instead of retrying 2,900 times. Later
    queries are never strict, even if nothing has succeeded yet; the
    consecutive-failure abort catches a systemically broken run instead.

    `author` and `title` switch the parse to the evidence-gated form
    (parse_mods_for_author); the title and author lookup is its only caller,
    with `max_records` raised to 20 for the same reason.
    """
    delay = 5.0
    for attempt in range(retries):
        try:
            try:
                raw = network.fetch_bytes(
                    sru_url(cql, max_records),
                    timeout=timeout,
                    max_bytes=MAX_RESPONSE_BYTES,
                )
            except ValueError as exc:
                raise SRUResponseError(str(exc)) from exc
            if evidence:
                result = _record_evidence(raw, cql, sru_url(cql, max_records))
                # Expose flat cache values for older readers. The current
                # writer always makes its decision from the recorded candidates.
                result.update(
                    parse_mods(raw)
                    if author is None
                    else parse_mods_for_author(raw, author, title)
                )
                return result
            if author is None:
                return parse_mods(raw)
            return parse_mods_for_author(raw, author, title)
        except SRUResponseError:
            if attempt < retries - 1:
                time.sleep(delay)
                delay *= 2
        except SRUDiagnostic:
            if strict:
                raise
            if attempt < retries - 1:
                time.sleep(delay)
                delay *= 2
        except urllib.error.URLError, OSError, TimeoutError:
            if attempt < retries - 1:
                time.sleep(delay)
                delay *= 2
    return None


# --------------------------------------------------------------------------
# database
# --------------------------------------------------------------------------
def ids_from_flags(tokens: list[str] | None) -> set[int] | None:
    """The --id flags' ids: repeated flags accumulate (issue #75 -- the
    single-string argparse default silently dropped every flag but the
    last), and the old comma-separated spelling keeps working. Omitting
    the flag means no filter; an explicitly blank selector (`--id ""`
    from a wrapper's empty variable) refuses instead of silently
    widening to the whole library (#217)."""
    if tokens is None:
        return None
    wanted = {int(x) for tok in tokens for x in tok.split(",") if x.strip()}
    if not wanted:
        raise ValueError("--id may not be blank")
    return wanted


def load_targets(
    db,
    ids: set[int] | None,
    prefixes: list[str] | None,
    *,
    title_author: bool = False,
) -> list[dict]:
    """The books in scope. Those without an ISBN join only for --title-author,
    with an ``isbn`` of None."""
    out = []
    for book in sorted(db.get_all_books(), key=lambda row: row["id"]):
        if ids is not None and book["id"] not in ids:
            continue
        identifiers = book["identifiers"]
        isbn = identifiers.get("isbn") or None
        if isbn is None and not title_author:
            continue
        tags = sorted(book["tags"])
        if prefixes and not tag_matches(tags, prefixes):
            continue
        out.append(
            {
                "id": book["id"],
                "title": book["title"],
                "isbn": isbn,
                "authors": book["authors"],
                "tag": display_tag(tags, prefixes),
                "tags": tags,
                "has_lcc": "lcc" in identifiers,
                "has_ddc": "ddc" in identifiers,
            }
        )
    return out


def tag_matches(tags: list[str], prefixes: list[str]) -> bool:
    """Anchored-hierarchical match over ALL of a book's tags, the same rule
    cquarry's `tags:` search uses: 'NonFic' matches 'NonFic' and anything under
    'NonFic.', but never 'NonFiction'.

    Matching every tag is the point. This used to read a single tag pulled by a
    `LIMIT 1` subquery with no ORDER BY, so a book carrying two tags was scoped
    (and reported under a branch) by whichever one SQLite happened to return.
    """
    return any(t == p or t.startswith(p + ".") for t in tags for p in prefixes)


def display_tag(tags: list[str], prefixes: list[str] | None) -> str:
    """The tag a book is reported under. Under a --tag filter, prefer one the
    filter actually selected on, so the per-branch hit rate agrees with the
    scoping."""
    if prefixes:
        for t in tags:
            if tag_matches([t], prefixes):
                return t
    return tags[0] if tags else ""


def _needs_query(t: dict, want_ddc: bool) -> bool:
    """A book needs querying when the pass wants a code it does not have."""
    if want_ddc:
        return not (t["has_lcc"] and t["has_ddc"])
    return not t["has_lcc"]


# Run sections the worklist file keeps. The file is append-per-run now
# (issue #36): the old truncate-on-write destroyed the accumulated worklist
# whenever any later run fired, however small, which is how the October 2026
# residue grew invisible. The cap keeps a full-library run from stacking
# hundreds-of-line sections forever; the newest sections are the live list.
MISSES_RUN_SECTIONS_KEPT = 8
_MISSES_RUN_MARKER = "# --- run "


def write_misses_worklist(
    context, results: list[dict], path: Path, mode: str, *, refresh: bool
) -> int:
    """Append this run's manual-research worklist as a timestamped section:
    books still missing an LCC, or unmatched refresh candidates, one per line as
    `id<TAB>isbn<TAB>ddc<TAB>title`, under a `# --- run <UTC stamp>
    (<mode>): N miss(es) of M queried` header with the id list beside it.
    Append, never truncate (issue #36: any later run, however small, used
    to clobber the accumulated list); the file keeps the most recent
    MISSES_RUN_SECTIONS_KEPT sections, with pre-marker (single-run-era)
    content counting as one legacy section until pruned. A report artifact,
    not a database write: it is produced in dry runs too."""
    misses = [
        row for row in results if not row.get("lcc") and (refresh or not row["has_lcc"])
    ]
    if not misses:
        return 0

    ids = [str(r["id"]) for r in misses]
    section = [
        f"{_MISSES_RUN_MARKER}"
        f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} ({mode}): "
        f"{len(misses)} miss(es) of {len(results)} queried\n",
    ]
    for i in range(0, len(ids), 16):
        section.append("# ids: " + " ".join(ids[i : i + 16]) + "\n")
    section.append("# Manual research pass: find the code, then\n")
    section.append("#   use the host identifier edit command to record the result\n")
    section.append("# id\tisbn\tddc\ttitle\n")
    for r in misses:
        section.append(
            f"{r['id']}\t{r.get('isbn') or ''}\t{r.get('ddc') or ''}\t{r['title']}\n"
        )

    sections: list[list[str]] = []
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith(_MISSES_RUN_MARKER) or not sections:
                    sections.append([line])
                else:
                    sections[-1].append(line)
    sections.append(section)
    with context.open_output(path) as (fh, _):
        for kept in sections[-MISSES_RUN_SECTIONS_KEPT:]:
            # A hand-edited file may end without a newline; gluing the next
            # run's marker onto its last line would fuse the sections
            # permanently (the marker would never start a line again).
            if kept and not kept[-1].endswith("\n"):
                kept[-1] += "\n"
            fh.writelines(kept)
    return len(misses)


# --------------------------------------------------------------------------
# reporting
# --------------------------------------------------------------------------
def branch_of(tag: str) -> str:
    """Collapse a tag to its two-level branch, e.g. Fic.Fantasy.Epic -> Fic.Fantasy."""
    if not tag:
        return "(untagged)"
    parts = tag.split(".")
    return ".".join(parts[:2]) if len(parts) >= 2 else parts[0]


def report(results: list[dict], quiet: bool, want_ddc: bool = False) -> None:
    hits = Counter()
    total = Counter()
    for r in results:
        b = branch_of(r["tag"])
        total[b] += 1
        if r.get("lcc"):
            hits[b] += 1

    n = sum(total.values())
    got = sum(hits.values())
    print()
    print(
        f"queried {n} book(s); LCC found for {got} ({got / n:.0%})"
        if n
        else "nothing queried"
    )
    work_hits = sum(1 for r in results if r.get("lcc") and r.get("via") == "work")
    if work_hits:
        print(
            f"  of the {got} LCC hit(s), {work_hits} came from a title and author "
            "lookup (work-level: the matched work's class; verify against "
            "this edition)"
        )
    held = sum(
        1
        for r in results
        if (r.get("classification") or {}).get("status") == "review_required"
    )
    if held:
        print(f"  {held} book(s) held for review; see the JSON report")
    if want_ddc and n:
        ddc_got = sum(1 for r in results if r.get("ddc"))
        print(f"DDC found for {ddc_got} ({ddc_got / n:.0%})")
    if quiet or not n:
        return

    print("\nhit rate by tag branch:")
    for branch in sorted(total, key=lambda b: (-total[b], b)):
        bar = "#" * round(20 * hits[branch] / total[branch])
        print(f"  {branch:<30} {hits[branch]:>4}/{total[branch]:<4} {bar}")


# --------------------------------------------------------------------------
def scan(context, argv: list[str]) -> int:
    try:
        return _scan(context, argv)
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


def _external_destination(
    path: Path, library: Path, label: str, *, db_path: str | None = None
) -> Path:
    path = path.expanduser()
    target = path.resolve()
    if target.is_relative_to(library) or (
        path.parent.resolve() / path.name
    ).is_relative_to(library):
        raise ValueError(f"{label} destination is inside the library")
    if target.is_dir() or any(p.exists() and not p.is_dir() for p in target.parents):
        raise ValueError(f"{label} needs a file path")
    # The host's usability check rides the same probe (#227).
    from cquarry_cli.output import validate_output_file

    validate_output_file(str(target), db_path, create_parent=False)
    return target


def _scan(context, argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="cquarry plugin run library_codes scan",
        allow_abbrev=False,
        description="Derive LCC/DDC codes from the Library of Congress SRU catalogue.",
        epilog="Default is a dry run; nothing is written to the database without --apply. (The misses worklist file is a report artifact and is written in dry runs too; runs append timestamped sections and the file keeps the most recent ones.)",
    )
    ap.add_argument(
        "--all-codes",
        "--write-ddc",
        dest="all_codes",
        action="store_true",
        help="one pass storing both lcc and ddc (they arrive in the same "
        "SRU query; selects every book missing either code)",
    )
    ap.add_argument(
        "--misses-file",
        type=Path,
        help="worklist file (default: library-specific file in the plugin cache)",
    )
    ap.add_argument("--sample", type=int, metavar="N", help="random sample of N books")
    ap.add_argument(
        "--seed", type=int, default=None, help="seed for --sample (reproducible)"
    )
    scope = ap.add_mutually_exclusive_group()
    scope.add_argument(
        "--id",
        "--ids",
        action="append",
        help="comma-separated book ids to restrict to (repeatable)",
    )
    scope.add_argument("--search", help="Calibre search expression")
    ap.add_argument("--format", choices=("text", "json"), default="text")
    ap.add_argument(
        "--tag",
        metavar="PREFIX",
        help="comma-separated tag prefixes, anchored-hierarchical "
        "(e.g. 'NonFic' covers NonFic and every NonFic.* leaf)",
    )
    ap.add_argument("--limit", type=int, help="stop after N queries")
    ap.add_argument(
        "--refresh",
        action="store_true",
        help="re-query books that already have lcc, bypassing the response "
        "cache (stored answers, misses included, are fetched again and "
        "replaced: the escape from a poisoned cache; writes still land, so "
        "the rest of the cache file survives)",
    )
    ap.add_argument(
        "--sru-fallback",
        dest="sru_fallback",
        action="store_true",
        help="after a clean ISBN miss, try one title-fragment SRU query "
        "(20 records, filtered client-side by the full title and author evidence; "
        "work-level: the matched work's classification, not necessarily "
        "this edition's; hit lines and the report say so)",
    )
    ap.add_argument(
        "--title-author",
        action="store_true",
        help="also look up books that have no ISBN, by title and first author "
        "(the same strict check and work-level result as --sru-fallback)",
    )
    ap.add_argument(
        "--delay",
        type=float,
        default=2.0,
        help="seconds between requests (default 2.0)",
    )
    ap.add_argument(
        "--timeout", type=int, default=25, help="per-request timeout (default 25)"
    )
    ap.add_argument("--cache", type=Path, help="response cache file")
    ap.add_argument(
        "--no-cache", action="store_true", help="ignore and do not update the cache"
    )
    ap.add_argument(
        "--record-id",
        help="use one reviewed SRU record for an explicitly selected book",
    )
    ap.add_argument("--quiet", action="store_true", help="suppress per-book lines")
    ap.add_argument(
        "--json", type=Path, metavar="FILE", help="also write the JSON report"
    )
    args = ap.parse_args(argv)
    if args.timeout < 1 or not math.isfinite(args.delay) or args.delay < 0:
        ap.error(
            "--timeout must be positive and --delay must be finite and nonnegative"
        )
    if any(n is not None and n < 1 for n in (args.sample, args.limit)):
        ap.error("--sample and --limit must be positive")
    from cquarry.search import ParseException

    library = context.library_dir.resolve()
    cache_path = (
        _external_destination(args.cache, library, "cache", db_path=context.db_path)
        if args.cache
        else None
    )
    misses_path = (
        _external_destination(
            args.misses_file, library, "misses output", db_path=context.db_path
        )
        if args.misses_file
        else None
    )
    if not args.no_cache and cache_path is not None and cache_path == misses_path:
        raise ValueError("cache and misses output need separate destinations")
    if args.json:
        report_path = _external_destination(
            args.json, library, "report", db_path=context.db_path
        )
        protected = {
            misses_path
            or (context.cache_dir() / f"misses-{context.library_key()}.txt").resolve()
        }
        if not args.no_cache:
            protected.add(
                cache_path or (context.cache_dir() / "responses.json").resolve()
            )
        if report_path in protected:
            raise ValueError(
                "the JSON report, cache and misses file need different destinations"
            )

    applying = not context.dry_run
    machine = args.format == "json"
    quiet = args.quiet or machine
    results: list[dict] = []
    writes: list[tuple[int, str, str]] = []
    failed_ids: list[int] = []
    aborted = False
    interrupted = False
    misses = 0

    def finish(code, *, applied=False, report_stream=None):
        if machine or args.json:
            payload = json.dumps(
                {
                    "books": results,
                    "writes": [
                        {"book": bid, "type": kind, "value": value}
                        for bid, kind, value in writes
                    ],
                    "failed_ids": failed_ids,
                    "misses_written": misses,
                    "dry_run": not applying,
                    "aborted": aborted,
                    "interrupted": interrupted,
                    "applied": applied,
                },
                indent=2,
                ensure_ascii=False,
            )
            if report_stream is not None:
                print(payload, file=report_stream)
            elif args.json:
                with context.open_output(args.json) as (stream, _):
                    print(payload, file=stream)
            if machine:
                print(payload)
        return code

    def say(message=""):
        if not machine:
            print(message)

    # Usage validation precedes the banner (#154): an exit-2 run emits
    # nothing to stdout, and --record-id is stripped once here so its
    # match in _select_classifications sees the same spelling.
    if args.record_id is not None:
        args.record_id = args.record_id.strip()
    if args.record_id is not None and (not args.record_id or not args.id):
        raise ValueError("--record-id requires one explicit book ID")
    try:
        if args.search is not None and not args.search.strip():
            raise ValueError("--search may not be blank")
        ids = (
            context.db.search(args.search)
            if args.search is not None
            else ids_from_flags(args.id)
        )
    except (ValueError, ParseException) as exc:
        selector = "--search" if args.search is not None else "--id"
        print(f"ERROR: invalid {selector}: {exc}", file=sys.stderr)
        return 2
    if args.record_id is not None and len(ids or ()) != 1:
        raise ValueError("--record-id requires one explicit book ID")

    if not quiet:
        ui.print_header("Library Codes")

    if args.delay < 1.0:
        print(
            "warning: a delay below 1.0s gets you rate-limited by LoC", file=sys.stderr
        )

    prefixes = (
        [p.strip() for p in args.tag.split(",") if p.strip()] if args.tag else None
    )
    want_ddc = args.all_codes
    targets = load_targets(context.db, ids, prefixes, title_author=args.title_author)
    if not quiet and not args.title_author:
        unasked = sum(
            t["isbn"] is None and _needs_query(t, want_ddc)
            for t in load_targets(context.db, ids, prefixes, title_author=True)
        )
        if unasked:
            say(
                f"{unasked} book(s) without an ISBN skipped; "
                "--title-author looks them up"
            )
    if not targets:
        kind = "book" if args.title_author else "book with an ISBN"
        say(f"nothing to do: no {kind} matched the selection")
        return finish(0)
    selected = len(targets)
    replacing = args.refresh or args.record_id is not None
    if not replacing:
        targets = [t for t in targets if _needs_query(t, want_ddc)]
    if args.sample and args.sample < len(targets):
        targets = random.Random(args.seed).sample(targets, args.sample)
        targets.sort(key=lambda t: t["id"])
    if args.limit:
        targets = targets[: args.limit]

    if not targets:
        say(
            f"nothing to do: all {selected} selected book(s) already have the "
            f"requested code(s) ({'lcc+ddc' if want_ddc else 'lcc'})"
        )
        return finish(0)

    # The host's empty-selection probe needs no default files. Validate
    # implicit destinations only when there is work that can write them.
    if not args.no_cache and cache_path is None:
        cache_path = _external_destination(
            context.cache_dir() / "responses.json",
            library,
            "cache",
            db_path=context.db_path,
        )
    if misses_path is None:
        misses_path = _external_destination(
            context.cache_dir() / f"misses-{context.library_key()}.txt",
            library,
            "misses output",
            db_path=context.db_path,
        )
    if not args.no_cache and cache_path == misses_path:
        raise ValueError("cache and misses output need separate destinations")
    cache = {} if args.no_cache else load_cache(cache_path)
    network = context.network
    # --refresh reads past the response cache (issue #36): its contract is
    # "re-query", and a stored {} read back as a miss would defeat it. Cache
    # WRITES still land on `cache` (and overwrite), so the accumulated cache
    # file survives a refresh run intact instead of being rewritten to just
    # this run's entries.
    read_cache = {} if args.refresh else cache
    mode = "APPLY" if applying else "DRY RUN"
    if not quiet:
        say(
            f"{mode}: {len(targets)} book(s) selected for {'LCC/DDC' if want_ddc else 'LCC'} lookup"
        )
        if args.refresh:
            say(
                f"pacing {args.delay}s between requests; response cache bypassed (--refresh)"
            )
        else:
            say(f"pacing {args.delay}s between requests; cached results reused")
        if not applying:
            say("(nothing will be written; re-run with --apply to store)")
        say()

    consecutive_failures = 0
    queried = 0

    def lookup(cql, **options):
        if queried:
            time.sleep(args.delay)
        return fetch_codes(network, cql, args.timeout, evidence=True, **options)

    def record_lookup(key, codes):
        nonlocal queried
        queried += 1
        if args.no_cache:
            return
        if codes is not None:
            cache[key] = codes
        if queried % 25 == 0:
            save_cache(context, cache_path, cache)

    def reached_failure_limit(*, cache_hint=False):
        if consecutive_failures < ABORT_AFTER_CONSECUTIVE_FAILURES:
            return False
        ending = (
            " (lookups are cached, so a re-run replays them instantly)."
            if cache_hint
            else "."
        )
        ui.tqdm.write(
            ui.error(
                f"\nSTOPPING: {consecutive_failures} consecutive failures. "
                "LoC is refusing us; writing what we have, resume later" + ending
            ),
            file=sys.stderr,
        )
        return True

    def lookup_work(t):
        """One title and author lookup, filtered client-side: LoC's title index
        dies on a full title with its subtitle, and the bath.author clause
        intermittently draws the unsupported-attribute diagnostic (issue #36).
        Returns (codes, evidence, source). The source is None when nothing
        usable came back, and the evidence then is None or a failure."""
        nonlocal consecutive_failures
        author = next(iter(t.get("authors") or ()), "")
        key = work_cache_key(t["title"], author)
        response = read_cache.get(key)
        cached = response is not None
        if not cached:
            # Without a usable surname the filter could never certify a record.
            if not author_surname(author):
                return {}, None, None
            cql = work_query(title_fragment(t["title"]) or t["title"])
            response = lookup(cql, max_records=20, author=author, title=t["title"])
            record_lookup(key, response)
            if response is None:
                consecutive_failures += 1
                failure = {"status": "failed", "query": cql, "via": "work"}
                return {}, failure | {"records": []}, None
            consecutive_failures = 0
        if not response:
            return {}, None, None
        codes, evidence = _select_classifications(
            response, t, "work", args.record_id, cached
        )
        return codes, evidence, "cache-work" if cached else "loc-work"

    def record_failure(i, t, via, evidence):
        failed_ids.append(t["id"])
        results.append(
            {**t, "lcc": None, "ddc": None, "via": via, "classification": evidence}
        )
        if not quiet:
            ui.tqdm.write(
                ui.error(f"  [{i}/{len(targets)}] ERR  #{t['id']} {t['title'][:44]}")
            )

    try:
        rows = targets if quiet else ui.tqdm(targets, desc=ui.info("Fetching codes"))
        for i, t in enumerate(rows, 1):
            isbn = t["isbn"]
            if isbn is None:
                codes, candidate_evidence, src = lookup_work(t)
                if candidate_evidence and candidate_evidence["status"] == "failed":
                    record_failure(i, t, "work", candidate_evidence)
                    if reached_failure_limit(cache_hint=True):
                        aborted = True
                        break
                    continue
                if candidate_evidence is None:
                    _, candidate_evidence = _select_classifications(
                        {}, t, "work", args.record_id, False
                    )
                elif (
                    args.record_id is None
                    and candidate_evidence["status"] == "review_required"
                    and not _worth_review(candidate_evidence["records"], t)
                ):
                    candidate_evidence["status"] = "miss"
                src = src or "loc-work"
            else:
                cached = read_cache.get(isbn)
                if cached is not None:
                    response = cached
                    src = "cache"
                else:
                    try:
                        response = lookup(isbn_query(isbn), strict=(queried == 0))
                    except SRUDiagnostic as e:
                        ui.tqdm.write(
                            ui.error(
                                f"  ABORT: the very first query was refused: {e}\n"
                                "  This means the query form is wrong, not that the book is missing."
                            ),
                            file=sys.stderr,
                        )
                        failed_ids.append(t["id"])
                        aborted = True
                        return finish(1)
                    record_lookup(isbn, response)
                    if response is None:
                        consecutive_failures += 1
                        record_failure(
                            i,
                            t,
                            "isbn",
                            {
                                "status": "failed",
                                "query": isbn_query(isbn),
                                "records": [],
                            },
                        )
                        if reached_failure_limit(cache_hint=True):
                            # Finish with the codes found before LoC stopped answering.
                            aborted = True
                            break
                        continue
                    consecutive_failures = 0
                    src = "loc"
                codes, candidate_evidence = _select_classifications(
                    response, t, "isbn", args.record_id, src == "cache"
                )
            if (
                isbn is not None
                and not codes
                and args.sru_fallback
                and t.get("authors")
                and (
                    candidate_evidence["status"] == "miss"
                    or (
                        args.record_id is not None and not candidate_evidence["records"]
                    )
                    or (
                        # A reviewed work-level record id that none of
                        # the ISBN response's stub records carried must
                        # stay reachable (#152): the stubs cannot block
                        # the fallback that was reviewed for.
                        args.record_id is not None
                        and not any(
                            row.get("record_id") == args.record_id
                            for row in candidate_evidence["records"]
                        )
                    )
                )
            ):
                # A clean ISBN miss, fresh OR cached-out (a resume re-run
                # must get the work-level retry too). A fallback failure
                # counts toward the abort counter, but the book itself stays
                # a miss, never an ERR.
                work_codes, work_evidence, work_src = lookup_work(t)
                if work_src:
                    codes, candidate_evidence, src = work_codes, work_evidence, work_src
                elif work_evidence:
                    candidate_evidence = work_evidence
                    if reached_failure_limit():
                        # The triggering book lands in the report like the
                        # primary ISBN failure path's row (#154): the abort
                        # must not swallow it.
                        results.append(
                            {
                                **t,
                                "lcc": None,
                                "ddc": None,
                                "via": "work",
                                "classification": dict(candidate_evidence),
                            }
                        )
                        aborted = True
                        break

            # The catch-all guard (issue #10): whatever path produced codes
            # (fresh parse, old cache entry, a future seam), nothing junk
            # reaches the writes, the report, or the worklist from here.
            codes = sanitize_codes(codes)
            lcc, ddc = codes.get("lcc"), codes.get("ddc")
            via = "work" if src in ("loc-work", "cache-work") else "isbn"
            results.append(
                {
                    **t,
                    "lcc": lcc,
                    "ddc": ddc,
                    "via": via,
                    "classification": candidate_evidence,
                }
            )
            if not quiet and candidate_evidence["status"] == "review_required":
                ui.tqdm.write(
                    f"  #{t['id']}: classification held for review; see the JSON report"
                )

            if lcc and (replacing or not t["has_lcc"]):
                writes.append((t["id"], "lcc", lcc))
            if want_ddc and ddc and (replacing or not t["has_ddc"]):
                # DDC rides the same SRU response; store it whenever it was
                # asked for and found, even for a book the catalogue has no
                # LCC for (the old nesting silently dropped exactly those).
                writes.append((t["id"], "ddc", ddc))

            shown = lcc or (ddc if want_ddc else None)
            if shown:
                if not quiet:
                    marker = " (work-level)" if via == "work" else ""
                    ui.tqdm.write(
                        ui.success(
                            f"  [{i}/{len(targets)}] HIT  {shown:<24}{marker} "
                            f"#{t['id']} {t['title'][:40]}"
                        )
                    )
            elif not quiet:
                ui.tqdm.write(
                    ui.info(
                        f"  [{i}/{len(targets)}] --   {'':<24} #{t['id']} {t['title'][:40]}"
                    )
                )

    except KeyboardInterrupt:
        aborted = interrupted = True
    finally:
        if not args.no_cache:
            save_cache(context, cache_path, cache)

    if not machine:
        report(results, quiet, want_ddc=want_ddc)
    if interrupted:
        message = "interrupted; canceled identifier writes"
        if not args.no_cache:
            message += "; responses cached for retry"
        print(ui.warn(message), file=sys.stderr)
        return finish(130)
    misses = write_misses_worklist(
        context, results, misses_path, mode, refresh=args.refresh
    )
    if misses:
        say(f"appended {misses} miss(es) to {misses_path} for the manual pass")

    if not writes:
        say("\nno codes found; nothing to write")
        return finish(int(aborted))
    plan = [
        context.plan.plan_identifier(book_id, kind, value, quiet=True)
        for book_id, kind, value in writes
    ]
    if not applying:
        say(
            f"dry run: {len(plan)} identifier(s) would be written. Re-run with host --apply."
        )
        return finish(int(aborted))

    output = (
        contextlib.redirect_stdout(sys.stderr) if machine else contextlib.nullcontext()
    )
    report_output = (
        context.open_output(args.json)
        if args.json
        else contextlib.nullcontext((None, None))
    )
    with report_output as (report_stream, _):
        with output:
            rc = context.write.apply(
                context.db_path,
                plan,
                backup_dir=context.backup_dir,
                quiet=args.quiet,
            )
        if rc:
            return finish(rc, report_stream=report_stream)
        say(f"applied the plan for {len(plan)} identifier(s).")
        if aborted:
            say("The pass stopped early. Re-run to cover the remaining books.")
        return finish(int(aborted), applied=True, report_stream=report_stream)


def register(context):
    return {"scan": scan}
