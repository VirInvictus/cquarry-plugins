# audit_truncation

Compare recorded page counts with the actual PDFs.

```text
cquarry plugin run --library METADATA_DB audit_truncation scan [--search EXPR | --ids IDS] [--tolerance FRACTION] [--quiet] [--format text|json]
```

Requires Poppler’s `pdfinfo` for PDF measurement. Missing or unreadable PDFs are reported as skips. Exit 1 indicates page-count or stale-data findings.

This original GPL-3.0-only plugin was adapted from
[CalibreQuarry 3.102.0's audit_truncation.py](https://github.com/VirInvictus/CalibreQuarry/blob/v3.102.0/scripts/audit_truncation.py).
The source is MIT-licensed. See [LICENSE.source](LICENSE.source).
