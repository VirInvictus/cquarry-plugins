# audit_isbns

Compare stored ISBNs with the ISBNs printed in the books.

```text
cquarry plugin run --library METADATA_DB audit_isbns scan [--ids IDS | --search EXPR] [--tag PREFIXES] [--sample N] [--seed N] [--limit N] [--max-printed N] [--evidence] [--format text|tsv|json] [--json PATH] [--quiet]
```

Poppler and DjVuLibre tools are optional for PDF and DjVu. Exit 1 indicates a finding or unreadable book. `--id` and `--ids` are repeatable aliases. Use `--search` to scope the audit by Calibre expression. The optional JSON report must be outside the library.

For EPUBs, use the package named in `META-INF/container.xml` to identify
extensionless HTML chapters. Without a usable declaration, the scan falls
back to the first OPF in the archive and still recognizes ordinary HTML
chapter extensions.

A valid selection with no matches exits 0 and returns an empty JSON array
in machine output. A book that prints more than `--max-printed` distinct ISBNs
(default 6) is treated as citing other works. Counts supplied to `--sample`, `--limit`, and
`--max-printed` must be positive. Unresolved book paths are skipped. TSV
keeps malformed stored ISBNs as text and removes field-breaking whitespace.

The scan accepts bounded spaces and dashes between ISBN digits on one
line. Copyright-year advisories use the first scan window and ignore
statutory Act years. A full-book rescan can add ISBN evidence.

This original GPL-3.0-only plugin was adapted from
[CalibreQuarry 3.102.0's audit_isbns.py](https://github.com/VirInvictus/CalibreQuarry/blob/v3.102.0/scripts/audit_isbns.py).
The source is MIT-licensed. See [LICENSE.source](LICENSE.source).

Use `--id` as an alias for `--ids`, and `--json FILE` to save a machine report. `--quiet` prints finding blocks without routine headers or summaries.

Use `--evidence` to include bounded ISBN and date evidence in text or JSON.
Text evidence lines are printed even with `--quiet`.
Each candidate records its printed spelling, normalized ISBN-13, checksum
result, binding clue, and a locator tied to the SHA-256 of the scanned format.
EPUB locators carry the member and its spine position when known. PDF and
DjVu locators use physical page numbers when the extractor supplies enough
information. Copyright and publication date candidates stay separate.
Coverage, missing text, and report limits are explicit. Bibliography entries,
print bindings, and stored metadata are evidence for review.
