"""A reviewed restoration request: which replica copy would repair which file.

The request is a proposal for another tool or a person. Nothing here copies,
replaces or deletes a book file."""

import json
import time
from pathlib import Path

from .checkpoint import sha256_file

REQUEST_TYPE = "verify_formats.restoration-request"
REQUEST_SCHEMA_VERSION = 1


def parse_selections(specs, prior: dict, replicas: dict) -> dict[str, str | None]:
    """BOOKID:FORMAT[=LABEL] choices, checked before any file is read."""
    selections: dict[str, str | None] = {}
    for spec in specs:
        name, separator, label = spec.partition("=")
        book, _, fmt = name.partition(":")
        key = f"{book.strip()}:{fmt.strip().upper()}"
        if not book.strip().isdigit() or not fmt.strip():
            raise ValueError(f"--restore wants BOOKID:FORMAT[=LABEL], got {spec!r}")
        if separator and label not in replicas:
            raise ValueError(f"--restore names an undeclared replica: {label!r}")
        if key not in prior:
            raise ValueError(f"--restore {key} is not in the baseline")
        if key in selections:
            raise ValueError(f"--restore names {key} twice")
        selections[key] = label if separator else None
    return selections


def _measure(path: Path) -> tuple[str, int] | None:
    return (sha256_file(path), path.stat().st_size) if path.is_file() else None


def build_items(selections, state: dict) -> tuple[list[dict], list[str]]:
    """The request's items, and the reason for each selection refused. Both
    files are read again here, so an old or resumed result is never trusted."""
    items, refused = [], []
    for key, label in selections.items():
        found = state["files"].get(key)
        if found is None:
            refused.append(f"{key}: outside this pass's selection")
            continue
        good = state["good_replicas"].get(key, [])
        if label is None and len(good) > 1:
            refused.append(f"{key}: name one replica, {' or '.join(sorted(good))}")
            continue
        label = label or (good[0] if good else None)
        if label not in good:
            where = f"replica {label!r}" if label else "any replica"
            refused.append(f"{key}: no copy on {where} matches the baseline")
            continue
        trusted, live = found["trusted"], found["live"]
        source = state["replicas"][label] / found["relative_path"]
        try:
            current, copy = _measure(live), _measure(source)
        except OSError as exc:
            refused.append(f"{key}: could not be read again ({type(exc).__name__})")
            continue
        if copy is None or copy[0] != trusted:
            refused.append(f"{key}: the copy on {label!r} changed during the pass")
            continue
        if current and current[0] == trusted:
            refused.append(f"{key}: the library file already matches the baseline")
            continue
        if current and state["is_receipted"](found, current[0]):
            refused.append(f"{key}: a receipt records the library's change")
            continue
        items.append(
            {
                "book_id": found["book_id"],
                "book_uuid": found["book_uuid"],
                "format": found["format"],
                "relative_path": found["relative_path"],
                "library_state": "changed" if current else "missing",
                "library_sha256": current[0] if current else None,
                "restore_sha256": trusted,
                "restore_size": copy[1],
                "replica": label,
                "domain": state["domains"].get(label),
                "verified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
        )
    return items, refused


def write_request(path: Path, library_key: str, items, *, receipts_checked) -> None:
    request = {
        "request_type": REQUEST_TYPE,
        "schema_version": REQUEST_SCHEMA_VERSION,
        "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "library_key": library_key,
        "receipts_checked": receipts_checked,
        "items": items,
    }
    text = json.dumps(request, indent=1, sort_keys=True) + "\n"
    with path.open("x", encoding="utf-8") as stream:
        try:
            stream.write(text)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
