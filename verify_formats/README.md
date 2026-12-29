# verify_formats

Check that stored book files are intact, track a SHA-256 baseline, and compare
replica copies with it. All three verbs are read-only against the library.

```text
cquarry plugin run --library METADATA_DB verify_formats scan [--ids IDS | --search EXPR] [--formats FMT,...] [--deep] [--epubcheck]
cquarry plugin run --library METADATA_DB verify_formats baseline [--ids IDS | --search EXPR] [--formats FMT,...] [--verify-hashes] [--update]
cquarry plugin run --library METADATA_DB verify_formats reconcile --replica LABEL=DIR [--domain LABEL=DOMAIN] [--receipts LEDGER] [--ids IDS] [--formats FMT,...]
```

`--id` and `--ids` are interchangeable and repeatable. An ID that is not in the
library is an error. Every verb accepts `--format text|json`, `--json FILE`, and `--quiet`. The only
writes are the baseline in the plugin cache and a `--json` report outside the
library. The plugin uses no network.

## scan

Reports missing and empty files, catalogued-size mismatches, ZIP member CRC
errors (EPUB and CBZ), an EPUB container or package that does not resolve, and
wrong PDF, PalmDB, or DjVu signatures. `--deep` adds `pdfinfo` and
`--epubcheck` adds EPUBCheck when they are on PATH. A missing validator is
recorded as skipped, never as a defect. Other formats get existence and size
checks only.

## baseline

Records one SHA-256 per file in the plugin cache, keyed by library identity.
Without `--update` it compares and changes nothing. `--verify-hashes` rereads
files whose size and time are unchanged, which is how silent corruption shows
up. `--update` rehashes the selected files, reports the differences, and
rewrites their entries. Entries outside the selection are kept.

## reconcile

Compares each replica byte by byte with the baseline. `--replica LABEL=DIR`
names a local or mounted copy that mirrors the library layout, and can be
repeated. `--domain LABEL=DOMAIN` declares what a replica would fail together
with. The tool never infers that two copies are independent.

| State | Meaning |
|---|---|
| `CONFIRMED-UNCHANGED` | The replica's bytes match the baseline. |
| `EXPECTED-CHANGE` | The bytes differ, and a receipt in the `--receipts` ledger links them back to the baseline. |
| `UNEXPECTED-CHANGE` | The bytes differ and no receipt explains it. |
| `MISSING` | The replica has no such file. |
| `UNKNOWN` | The replica's file cannot be read. |
| `UNVERIFIED-NEW` | The replica holds a file the baseline never saw. |
| `BASELINE-DRIFT` | The library's own file no longer matches the baseline. |

The report also flags replicas that share the same damage, replicas with no
declared domain, files covered by a single domain, and receipt lines that are
torn or belong to another library. It lists known-good candidates. It never
restores, transfers, or deletes a file.

## Exit codes

- 0: nothing wrong
- 1: a scan defect, or a baseline or replica anomaly
- 2: a usage or setup error

This GPL-3.0-only plugin was adapted from
[CalibreQuarry 3.102.0's verify_formats.py](https://github.com/VirInvictus/CalibreQuarry/blob/v3.102.0/scripts/verify_formats.py).
The source is MIT-licensed. See [LICENSE.source](LICENSE.source).
