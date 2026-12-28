# verify_formats

Whole-library structural format verification and an incremental
SHA-256 bitrot baseline (#121, Option A). Derived from
https://github.com/VirInvictus/CalibreQuarry (`scripts/verify_formats.py`).

Two read-only verbs:

- `scan` — missing/zero-byte files, catalogued-size mismatches, ZIP
  member CRC (EPUB/CBZ), EPUB container/OPF resolution, PDF/PalmDB/
  DjVu magic bytes, optional external validators (`--deep` for
  pdfinfo, `--epubcheck` for epubcheck) when they are on PATH. An
  unavailable validator is recorded as skipped, never a defect.
- `baseline` — a per-library SHA-256 manifest in the plugin cache,
  keyed by library identity (never inside the library). Compare
  without `--update`; `--verify-hashes` is the bitrot sweep (same
  size, same mtime, different bytes); `--update` rehashes everything,
  reports the diff, and rewrites the manifest — never silently.
  `#132`'s replica reconciliation consumes this manifest.

Read-only against `metadata.db`; the only writes are the plugin-cache
manifest and an explicit `--json` report outside the library. Stdlib
only, zero network.

Exit codes: 0 clean, 1 when anomalies exist (scan: any defect;
baseline: any BITROT or MISSING), 2 usage/setup. Formats outside the
ZIP/PDF/PalmDB/DjVu families get existence and size checks only —
their structure is unknown here, and unknown is never a defect.

Licensed GPL-3.0-only as part of this repository.
