# Ported from kiwidude68/calibre_plugins quality_check's mobi6.py EXTH
# reader/updater (GPL-3, upstream author kiwidude/Grant Drake) and calibre's
# ebooks/metadata/mobi.py MetadataUpdater (GPL-3, Kovid Goyal), for the
# CalibreQuarry plugin host per docs/crosswalk.md.

"""A bounded streaming MOBI EXTH header reader and atomic EXTH updater
(stdlib): ``read_exth`` reads only the PalmDB header and record 0 (never
loads the entire ebook into memory) to extract EXTH records (113 asin,
401 clipping, 501 cdetype, 504 asin2); ``update_exth_asin`` rewrites
records 113/504/501 on BOOKMOBI files, shifting PalmDB record offsets
and replacing the file atomically. Rejects Topaz (TPZ) files and
malformed bounds with NotMobiError."""

from __future__ import annotations

import os
import struct
from pathlib import Path

_MAX_REC0_BYTES = 16 * 1024 * 1024
_DRM_KEY_SIZE = 48


class NotMobiError(ValueError):
    """The file is not a MOBI/AZW the reader/updater can process."""


def _parse_exth_records(
    rec0: bytes, exth_start: int, *, required: bool = False
) -> list[tuple[int, bytes]]:
    """Parse EXTH records from ``rec0`` starting at ``exth_start``."""
    if exth_start + 12 > len(rec0) or rec0[exth_start : exth_start + 4] != b"EXTH":
        if required:
            raise NotMobiError("missing EXTH block despite EXTH flag")
        return []
    exth_len, count = struct.unpack(">II", rec0[exth_start + 4 : exth_start + 12])
    if exth_len < 12 or exth_start + exth_len > len(rec0):
        raise NotMobiError("truncated EXTH block")
    exth_end = exth_start + exth_len
    pos = exth_start + 12
    records: list[tuple[int, bytes]] = []
    for _ in range(count):
        if pos + 8 > exth_end:
            raise NotMobiError("truncated EXTH record header")
        rec_type, rec_len = struct.unpack(">II", rec0[pos : pos + 8])
        if rec_len < 8 or pos + rec_len > exth_end:
            raise NotMobiError(f"invalid EXTH record length: {rec_len}")
        records.append((rec_type, rec0[pos + 8 : pos + rec_len]))
        pos += rec_len
    return records


def _validate_update_header(
    rec0: bytes, header_length: int, exth_flags: int
) -> tuple[int, int] | None:
    """Check the writable header and return any opaque protection block bounds."""
    if header_length < 0x74 or 16 + header_length > len(rec0):
        raise NotMobiError("invalid or truncated MOBI header length")
    if struct.unpack_from(">H", rec0, 12)[0] == 0:
        return None
    if not exth_flags & 0x40:
        raise NotMobiError("Unable to set ASIN on DRM file without EXTH header")
    if 16 + header_length < 0xB4:
        raise NotMobiError("DRM header truncated")
    drm_offset, drm_count = struct.unpack_from(">II", rec0, 0xA8)
    drm_size = drm_count * _DRM_KEY_SIZE
    if drm_offset + drm_size > len(rec0):
        raise NotMobiError("DRM key block out of bounds")
    return drm_offset, drm_size


def _validate_record_table(
    raw: bytes, nrecs: int, *, file_size: int | None = None
) -> list[int]:
    """The PalmDB record-table bounds every updating read enforces (#158).

    Shared by ``read_exth(for_update=True)`` (staging) and
    ``update_exth_asin`` (apply) so a malformed table refuses once, at
    dry run, with the same NotMobiError either path would raise.
    ``file_size`` is the FULL file's size: ``raw`` may be only the record
    table's bytes (the read_exth staging probe reads no further), and the
    offset bounds are file bounds, not slice bounds.
    """
    size = len(raw) if file_size is None else file_size
    if nrecs == 0 or 78 + nrecs * 8 > len(raw):
        raise NotMobiError("invalid PalmDB record table")
    offsets = [
        struct.unpack(">I", raw[78 + i * 8 : 82 + i * 8])[0] for i in range(nrecs)
    ]
    rec0_start = offsets[0]
    rec0_end = offsets[1] if nrecs > 1 else size
    if rec0_start < 78 + nrecs * 8 or rec0_end <= rec0_start or rec0_end > size:
        raise NotMobiError("invalid PalmDB record 0 bounds")
    for i in range(1, nrecs):
        if offsets[i] < offsets[i - 1] or offsets[i] > size:
            raise NotMobiError("invalid PalmDB record offsets")
    return offsets


def read_exth(path: Path, *, for_update: bool = False) -> dict[int, bytes]:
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
        if for_update and header[60:68] != b"BOOKMOBI":
            raise NotMobiError("not a BOOKMOBI file")
        num_records = struct.unpack(">H", header[76:78])[0]
        if num_records == 0:
            raise NotMobiError("no records")
        if for_update:
            # The whole record table must be sane before anything stages
            # (#158): update_exth_asin would refuse it at apply, after the
            # dry run had already promised actions.
            fh.seek(0)
            _validate_record_table(
                fh.read(78 + num_records * 8 + 1),
                num_records,
                file_size=os.fstat(fh.fileno()).st_size,
            )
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
    if for_update:
        _validate_update_header(rec0, header_length, exth_flags)
    if not (exth_flags & 0x40):
        return {}
    out: dict[int, bytes] = {}
    for rec_type, value in _parse_exth_records(
        rec0, 16 + header_length, required=for_update
    ):
        if rec_type not in out:
            out[rec_type] = value
    return out


def update_exth_asin(path: Path, asin: str, cdetype: bytes = b"EBOK") -> int:
    """Update EXTH records 113 (ASIN), 504 (ASIN2), and 501 (cdetype) on a
    BOOKMOBI file atomically and return the new on-disk byte size."""
    target = Path(path)
    raw = target.read_bytes()
    if raw.startswith(b"TPZ"):
        raise NotMobiError("Topaz MOBI is not supported")
    if len(raw) < 82:
        raise NotMobiError("file too short for PalmDB header")
    palm_ident = raw[60:68]
    if palm_ident != b"BOOKMOBI":
        raise NotMobiError(
            f"Setting ASIN is only supported for BOOKMOBI files (got {palm_ident!r})"
        )
    nrecs = struct.unpack(">H", raw[76:78])[0]
    offsets = _validate_record_table(raw, nrecs)
    rec0_start = offsets[0]
    rec0_end = offsets[1] if nrecs > 1 else len(raw)

    rec0 = raw[rec0_start:rec0_end]
    if len(rec0) < 132 or rec0[16:20] != b"MOBI":
        raise NotMobiError("no MOBI header in record 0")
    mobi_header_length = struct.unpack(">I", rec0[20:24])[0]
    codepage = struct.unpack(">I", rec0[28:32])[0]
    codec = "utf-8" if codepage == 65001 else "cp1252"
    exth_flags = struct.unpack(">I", rec0[128:132])[0]
    have_exth = bool(exth_flags & 0x40)

    drm_bounds = _validate_update_header(rec0, mobi_header_length, exth_flags)
    drm_block = b""
    if drm_bounds is not None:
        drm_offset, drm_size = drm_bounds
        drm_block = rec0[drm_offset : drm_offset + drm_size]

    title_bytes = b""
    if len(rec0) >= 0x5C:
        title_offset, title_length = struct.unpack(">II", rec0[0x54:0x5C])
        if title_length > 0 and title_offset + title_length <= len(rec0):
            title_bytes = rec0[title_offset : title_offset + title_length]

    existing: list[tuple[int, bytes]] = []
    if have_exth:
        existing = _parse_exth_records(rec0, 16 + mobi_header_length, required=True)

    asin_bytes = asin.encode(codec, "replace")
    kept = [(code, val) for code, val in existing if code not in (113, 504, 501)]
    kept.extend([(113, asin_bytes), (501, cdetype), (504, asin_bytes)])
    kept.sort(key=lambda item: item[0])

    exth_body = b"".join(
        struct.pack(">II", code, len(val) + 8) + val for code, val in kept
    )
    pad = b"\x00" * (4 - (len(exth_body) % 4))
    exth_bytes = (
        b"EXTH" + struct.pack(">II", len(exth_body) + 12, len(kept)) + exth_body + pad
    )

    new_hdr = bytearray(rec0[: 16 + mobi_header_length])
    if mobi_header_length == 0xE4:
        mobi_header_length = 0xE8
        struct.pack_into(">I", new_hdr, 20, 0xE8)
        new_hdr.extend(struct.pack(">I", 0xFFFFFFFF))
    struct.pack_into(">I", new_hdr, 0x80, exth_flags | 0x40)

    after_exth = 16 + mobi_header_length + len(exth_bytes)
    if drm_bounds is not None:
        struct.pack_into(">I", new_hdr, 0xA8, after_exth)
        struct.pack_into(">I", new_hdr, 0xB0, len(drm_block))
        new_title_offset = after_exth + len(drm_block)
    else:
        new_title_offset = after_exth
    if len(new_hdr) >= 0x5C:
        struct.pack_into(">I", new_hdr, 0x54, new_title_offset)
        struct.pack_into(">I", new_hdr, 0x58, len(title_bytes))

    rec0_body = bytes(new_hdr) + exth_bytes + drm_block + title_bytes
    rec0_pad = b"\x00" * (4 - (len(rec0_body) % 4))
    new_rec0 = rec0_body + rec0_pad

    delta = len(new_rec0) - len(rec0)
    out_hdr = bytearray(raw[:rec0_start])
    for i in range(1, nrecs):
        struct.pack_into(">I", out_hdr, 78 + i * 8, offsets[i] + delta)
    new_data = bytes(out_hdr) + new_rec0 + raw[rec0_end:]

    tmp = target.with_name(f".{target.name}.cquarry-tmp")
    try:
        with tmp.open("wb") as fout:
            fout.write(new_data)
            fout.flush()
            os.fsync(fout.fileno())
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return len(new_data)
