# compress_pdf

Inspect PDFs and export derived reading copies with Ghostscript.

Both verbs accept `--format text|json`, `--json FILE`, and `--quiet`.
The compression result includes source and candidate sizes when available.
Choose `--preset screen|ebook|printer|prepress` (default `ebook`).

This original GPL-3.0-only plugin was adapted from
[CalibreQuarry 3.102.0's compress_pdf.py](https://github.com/VirInvictus/CalibreQuarry/blob/v3.102.0/scripts/compress_pdf.py).
The source is MIT-licensed. See [LICENSE.source](LICENSE.source).

See the [plugin table](../README.md#plugins) for minimum host and engine versions.

```text
cquarry plugin run --library METADATA_DB compress_pdf inspect --min-size-mb 50
cquarry plugin run --library METADATA_DB compress_pdf inspect BOOK.pdf
cquarry plugin run --library METADATA_DB compress_pdf compress BOOK.pdf --preset ebook --out-dir EXPORTS
cquarry plugin run --library METADATA_DB --apply --backup-dir BACKUPS compress_pdf compress BOOK.pdf --out-dir EXPORTS
```

`inspect [PATH]` accepts a PDF file or a directory. It defaults to the
library directory and applies `--min-size-mb` only to directory scans.
Choose a separate JSON report path, including when a PDF falls below the
inspection threshold.

Compression defaults to a dry run. Use `--out-dir` to preview or export
a derived reading copy. Before running Ghostscript, the plugin uses Poppler's
`pdfinfo`, `pdfsig`, and `pdfdetach` to hold signed, encrypted, tagged, or
interactive documents, documents with attachments, and unknown profiles.
The candidate must be smaller and keep the same page count. Exports carry
an explicit `verification` label: `page_text_preserved` when ordered
per-page text from `pdftotext` confirms the candidate, or an unavailable
label for image-only pages or a missing tool. Exports remain derived
reading copies, since image quality is not verified. Catalogued
replacement is held pending independent preservation verification.
Exports use a new path outside the library, including on filesystems
without hard links.
