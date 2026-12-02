# Ported from kiwidude68/calibre_plugins quality_check's mobi6.py EXTH
# reading (GPL-3, upstream author kiwidude/Grant Drake; the record walk is
# upstream's, minus calibre's MetadataUpdater dependency), for the
# CalibreQuarry plugin host per docs/crosswalk.md.

"""A bounded streaming MOBI EXTH header reader (stdlib): reads only the
PalmDB header and record 0 (never loads the entire ebook into memory) to
extract the EXTH records (113 asin, 401 clipping, 501 cdetype, 504
asin2). Rejects Topaz (TPZ) files and malformed bounds with NotMobiError."""

from __future__ import annotations

import struct
from pathlib import Path

_MAX_REC0_BYTES = 16 * 1024 * 1024


class NotMobiError(ValueError):
    """The file is not a MOBI/AZW the reader can parse."""


def read_exth(path: Path) -> dict[int, bytes]:
    """Read EXTH records as {type: first value} using bounded header seeks."""
    with Path(path).open("rb") as fh:
        header = fh.read(90)
        if header.startswith(b"TPZ"):
            raise NotMobiError("Topaz MOBI is not supported")
        if len(header) < 82:
            raise NotMobiError("file too short for PalmDB header")
        palm_type = header[60:64]
        if palm_type not in (b"BOOK", b"TEXt"):
            raise NotMobiError(f"bad PalmDB type: {palm_type!r}")
        num_records = struct.unpack(">H", header[76:78])[0]
        if num_records == 0:
            raise NotMobiError("no records")
        record0_offset = struct.unpack(">I", header[78:82])[0]
        if num_records > 1 and len(header) >= 90:
            record1_offset = struct.unpack(">I", header[86:90])[0]
            if record1_offset > record0_offset:
                rec0_limit = min(record1_offset - record0_offset, _MAX_REC0_BYTES)
            else:
                rec0_limit = _MAX_REC0_BYTES
        else:
            rec0_limit = _MAX_REC0_BYTES
        fh.seek(record0_offset)
        rec0 = fh.read(rec0_limit)

    if len(rec0) < 132:
        raise NotMobiError("record 0 truncated before MOBI/EXTH flags")
    if rec0[16:20] != b"MOBI":
        raise NotMobiError("no MOBI header")
    header_length = struct.unpack(">I", rec0[20:24])[0]
    exth_flags = struct.unpack(">I", rec0[128:132])[0]
    if not (exth_flags & 0x40):
        return {}
    exth_start = 16 + header_length
    if exth_start + 12 > len(rec0) or rec0[exth_start : exth_start + 4] != b"EXTH":
        return {}
    exth_len, count = struct.unpack(">II", rec0[exth_start + 4 : exth_start + 12])
    if exth_len < 12 or exth_start + exth_len > len(rec0):
        raise NotMobiError("truncated EXTH block")
    exth_end = exth_start + exth_len
    pos = exth_start + 12
    out: dict[int, bytes] = {}
    for _ in range(count):
        if pos + 8 > exth_end:
            raise NotMobiError("truncated EXTH record header")
        rec_type, rec_len = struct.unpack(">II", rec0[pos : pos + 8])
        if rec_len < 8 or pos + rec_len > exth_end:
            raise NotMobiError(f"invalid EXTH record length: {rec_len}")
        value = rec0[pos + 8 : pos + rec_len]
        if rec_type not in out:
            out[rec_type] = value
        pos += rec_len
    return out


def get_exth_field(path: Path, rec_type: int) -> str | None:
    records = read_exth(path)
    value = records.get(rec_type)
    return value.decode("utf-8", "replace") if value else None
