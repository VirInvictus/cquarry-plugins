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

`reconcile` (#132) verifies explicit independent replica copies byte
by byte against the trusted baseline: `--replica LABEL=DIR` (a local
or mounted copy mirroring the library layout, repeatable) with
user-declared `--domain LABEL=DOMAIN` annotations (independence is
the human's call; the tool never infers it). States: CONFIRMED-
UNCHANGED (byte-verified this pass), EXPECTED-CHANGE (opt-in
`--receipts LEDGER`: a #304 preservation receipt records the
replica's bytes with measured provenance and its predecessor chain
reaches the baseline digest — a receipted act, not a defect),
UNEXPECTED-CHANGE (bytes differ from the trusted baseline and no
receipt records them), MISSING, UNKNOWN (unreadable), UNVERIFIED-NEW
(replica payloads the baseline never saw, recorded and never
blessed), BASELINE-DRIFT (the live library bytes moved off the
baseline). Flags: matching-corrupt replica sets, unknown domains,
single-domain exposure, torn or foreign receipt lines. The report is
a read-only plan of known-good candidates — no restore, transfer, or
delete is ever automatic.

Read-only against `metadata.db`; the only writes are the plugin-cache
manifest and an explicit `--json` report outside the library. Stdlib
only, zero network.

Exit codes: 0 clean, 1 when anomalies exist (scan: any defect;
baseline: any BITROT or MISSING), 2 usage/setup. Formats outside the
ZIP/PDF/PalmDB/DjVu families get existence and size checks only —
their structure is unknown here, and unknown is never a defect.

Licensed GPL-3.0-only as part of this repository.
