# compress_pdf

Compress and verify PDF formats with Ghostscript.

Pass `--format json` to `inspect` for file statistics and to `compress` for the result, including the original size and any candidate size or export path.

This original GPL-3.0-only plugin was adapted from
[CalibreQuarry 3.102.0's compress_pdf.py](https://github.com/VirInvictus/CalibreQuarry/blob/v3.102.0/scripts/compress_pdf.py).
The source is MIT-licensed. See [LICENSE.source](LICENSE.source).

Requires CalibreQuarry 3.103.0 and cquarry 2.1.5 or newer.

```text
cquarry plugin run --library METADATA_DB compress_pdf inspect --min-size-mb 50
cquarry plugin run --library METADATA_DB compress_pdf inspect BOOK.pdf
cquarry plugin run --library METADATA_DB compress_pdf compress BOOK.pdf --preset ebook
cquarry plugin run --library METADATA_DB --apply --backup-dir BACKUPS compress_pdf compress BOOK.pdf
```

`inspect [PATH]` accepts a PDF file or a directory. It defaults to the
library directory and applies `--min-size-mb` only to directory scans.
Choose a separate JSON report path, including when a PDF falls below the
inspection threshold.

Compression defaults to a dry run. Ghostscript writes a temporary file, and Poppler's
`pdfinfo`, when present, verifies that the page count is unchanged. A conversion
that cannot be verified or uses more space is refused. Applying to a library
format preserves the first `ORIGINAL_PDF` and updates its registered size. Use
`--out-dir` to preview or export a standalone PDF. The export directory must
be a directory or a new path. The exported PDF always needs a new filename
outside the library, including on filesystems without hard links.
