# content_duplicates

Find duplicate and substantially overlapping book contents.

```text
cquarry plugin run --library METADATA_DB content_duplicates scan [--search EXPR | --ids IDS] [--threshold DISTANCE] [--quiet] [--format text|json] [--json FILE]
```

Uses the largest available supported format on disk per book. Poppler’s `pdftotext` is optional for PDFs. Exit 1 indicates duplicate or overlap findings. Quiet text output contains only ID pairs.
EPUB fingerprints use text with script and style bodies removed and HTML
entities decoded. Supply a nonblank selector or omit it to scan the library.
The distance threshold accepts integers from 0 to 64.

This original GPL-3.0-only plugin was adapted from
[CalibreQuarry 3.102.0's audit_duplicates_content.py](https://github.com/VirInvictus/CalibreQuarry/blob/v3.102.0/scripts/audit_duplicates_content.py).
The source is MIT-licensed. See [LICENSE.source](LICENSE.source).

Use `--id` as an alias for `--ids`, and `--json FILE` to save a machine report. `--threshold DISTANCE` accepts 0–64 and defaults to 6.
