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
The candidate must be smaller and keep the same page count. Catalogued
replacement is held pending independent preservation verification.

The candidate is then compared with the original, in preview and apply:

| Check | Tool | Holds the copy when |
|---|---|---|
| Text | `pdftotext` | a page's text is mostly missing or different |
| Page shape | `pdfinfo` | a page changes size or rotation |
| Appearance | `pdftoppm` | a page looks more than `--max-page-difference` percent different (default 10), or matches another page better than its own |
| Image resolution | `pdfimages` | images were reduced below `--min-image-ppi` (off by default) |
| Structure | `pdfinfo`, `pdftohtml` | bookmarks, web links, annotations, or layers are lost |

`--allow-reviewed-loss` exports a copy that lost structure and lists what was
lost. It never overrides the other checks. Ghostscript always drops layers, so
a PDF with layers needs this option.

Appearance is compared on small page images. It catches missing or moved
content, not reduced sharpness, so set `--min-image-ppi` when fine detail
matters.

A missing or failing preflight tool holds the copy, and the report carries
the reason. The `verification` field covers text, `render` covers appearance
and resolution, and `structure` lists what was lost and what was not
checked; when those evidence tools are unavailable, their fields carry
labels instead of holds, and image-only pages have no text evidence, so
their `verification` label stays unavailable. Exports remain derived reading
copies.
Exports use a new path outside the library, including on filesystems
without hard links.
