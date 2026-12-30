# verify_formats

Check that stored book files are intact, track a SHA-256 baseline, and compare
replica copies with it. All three verbs are read-only against the library.

```text
cquarry plugin run --library METADATA_DB verify_formats scan [--ids IDS | --search EXPR] [--formats FMT,...] [--deep] [--epubcheck]
cquarry plugin run --library METADATA_DB verify_formats baseline [--ids IDS | --search EXPR] [--formats FMT,...] [--verify-hashes] [--update]
cquarry plugin run --library METADATA_DB verify_formats reconcile --replica LABEL=DIR [--domain LABEL=DOMAIN] [--receipts LEDGER] [--ids IDS] [--formats FMT,...]
cquarry plugin run --library METADATA_DB verify_formats reconcile --replica LABEL=DIR --restore BOOKID:FORMAT[=LABEL] --restore-request FILE
```

`--id` and `--ids` are interchangeable and repeatable. An ID that is not in the
library is an error. Every verb accepts `--format text|json`, `--json FILE`, `--quiet`, and
`--resume`. The only writes are the baseline and progress in the plugin cache,
and the `--json` and `--restore-request` files outside the library. The plugin uses no network.

## Resuming a long pass

Each verb records the files it has checked. If a pass is stopped, repeat the
command with `--resume` to continue. A file that changed since is read again.
Without `--resume`, a pass starts over. The report's `progress` section says
when the pass began and how many results were reused.

## scan

Reports missing and empty files, catalogued-size mismatches, ZIP member CRC
errors (EPUB and CBZ), an EPUB container or package that does not resolve, and
wrong PDF, PalmDB, or DjVu signatures. `--deep` adds `pdfinfo` and
`--epubcheck` adds EPUBCheck when they are on PATH. A missing validator is
recorded as skipped, never as a defect. Other formats get existence and size
checks only. A book whose catalogue row cannot be read is reported as a
`CATALOGUE` defect, and the sweep continues with the rest of the library.

## baseline

Records one SHA-256 per file in the plugin cache, keyed by library identity.
Without `--update` it compares and changes nothing. `--verify-hashes` rereads
files whose size and time are unchanged, which is how silent corruption shows
up. `--update` rehashes the selected files, reports the differences, and
rewrites their entries. Entries outside the selection are kept, and so are the
entries of a book whose catalogue row cannot be read. A corrupt manifest, or
one with an unexpected schema version, is refused instead of silently
treated as empty.

A file that is damaged, missing, or unreadable keeps its old hash, because that
is the only record of the good bytes. It is reported on every pass until you
repair it. If different bytes with an unchanged size and time are really
intended, `touch` the file and update again.

## reconcile

Compares each replica byte by byte with the baseline. `--replica LABEL=DIR`
names a local or mounted copy that mirrors the library layout, and can be
repeated. `--domain LABEL=DOMAIN` declares what a replica would fail together
with. The tool never infers that two copies are independent.

| State | Meaning |
|---|---|
| `CONFIRMED-UNCHANGED` | The replica's bytes match the baseline. |
| `EXPECTED-CHANGE` | The bytes differ, and a completed receipt from this library in the `--receipts` ledger links them back to the baseline. |
| `UNEXPECTED-CHANGE` | The bytes differ and no receipt explains it. |
| `MISSING` | The replica, or the library itself, has no such file. |
| `UNKNOWN` | The file cannot be read, is the library's own file and not a copy, or has no mirrored path to compare. |
| `UNVERIFIED-NEW` | The replica holds a file the baseline never saw. |
| `BASELINE-DRIFT` | The library's own file no longer matches the baseline. |

The report also flags two or more replicas that hold the identical unexpected
damage, replicas with no declared domain, files covered by a single domain, and
receipt lines that are torn or belong to another library. It lists known-good
candidates. It never restores, transfers, or deletes a file. With `--ids` or
`--formats` it looks only beside the selected books.

### Restoration requests

After reviewing a report, name the files to repair:

```text
cquarry plugin run --library METADATA_DB verify_formats reconcile --replica nas=/mnt/nas/library --restore 42:EPUB --restore-request request.json
```

Add `=LABEL` to choose between several good copies. Both files are read again,
and the request is refused as a whole, with exit code 1, if a copy no longer
matches the baseline, if the library file already does, or if a `--receipts`
ledger records the library's change.

The request is a proposal. No tool applies it yet
([CalibreQuarry #387](https://github.com/VirInvictus/CalibreQuarry/issues/387)
tracks the receiving side). It is JSON with `request_type`
`verify_formats.restoration-request`, `schema_version` 1, the library key, and
one item per file:

| Field | Meaning |
|---|---|
| `book_id`, `book_uuid`, `format` | The catalogue entry |
| `relative_path` | Where the file belongs, in the library and in the replica |
| `library_state`, `library_sha256` | `missing` or `changed`, and the current hash |
| `restore_sha256`, `restore_size` | The bytes that would be restored |
| `replica`, `domain` | The copy they come from |
| `verified_at` | When the copy was last read |

It contains no absolute paths. A tool that applies it must check both hashes
again first.

## Exit codes

- 0: nothing wrong
- 1: a scan defect, or a baseline or replica anomaly
- 2: a usage or setup error

## Provenance

- Source repository: [VirInvictus/cquarry-plugins](https://github.com/VirInvictus/cquarry-plugins)
- License: GPL-3.0-only
- Derivation class: `original`. The idea of one whole-library integrity pass
  comes from the [beets](https://github.com/beetbox/beets) `badfiles` plugin
  and [ebook-tools](https://github.com/na--/ebook-tools).
