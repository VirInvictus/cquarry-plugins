# spot_check

Sample catalogued books for metadata and file-integrity defects.

```text
cquarry plugin run --library METADATA_DB spot_check scan [--n N] [--seed N] [--report PATH] [--bundle PATH] [--review] [--batch N] [--review-prefix PATH] [--ledger PATH] [--include-reviewed]
```

Output files must be outside the library. Use `scan --worklist` for existing BAD verdicts and `scan --record FILE --against IDS --ledger PATH` to record a complete review. A scan returns the hard-failure count, capped at 99. Report and review paths are checked before output begins.

This original GPL-3.0-only plugin was adapted from
[CalibreQuarry 3.102.0's spot_check.py](https://github.com/VirInvictus/CalibreQuarry/blob/v3.102.0/scripts/spot_check.py).
The source is MIT-licensed. See [LICENSE.source](LICENSE.source).

Spot Check verifies that catalogued MOBI and AZW3 files exist. It checks
archive or file contents for EPUB, PDF, and DjVu.
