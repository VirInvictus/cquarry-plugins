# audit_truncation

Compare recorded page counts with the actual PDFs.

```text
cquarry plugin run --library METADATA_DB audit_truncation scan [--search EXPR | --ids IDS] [--tolerance FRACTION] [--quiet] [--format text|json] [--json FILE]
```

Requires Poppler's `pdfinfo` for PDF measurement. See the [plugin table](../README.md#plugins) for minimum host and engine versions. Missing or unreadable PDFs are reported as skips. Exit 1 indicates page-count or stale-data findings.

Quiet text output contains distinct book IDs. PDFs count as checked after a successful page probe. Tolerance must be finite and nonnegative.
The mismatch check compares a stored zero with the actual count. A missing
count has no page-count mismatch.

This original GPL-3.0-only plugin was adapted from
[CalibreQuarry 3.102.0's audit_truncation.py](https://github.com/VirInvictus/CalibreQuarry/blob/v3.102.0/scripts/audit_truncation.py).
The source is MIT-licensed. See [LICENSE.source](LICENSE.source).

Use `--id` as an alias for `--ids`, and `--json FILE` to save a machine report. `--tolerance FRACTION` sets the allowed fractional difference from the measured page count (default 0.20).
