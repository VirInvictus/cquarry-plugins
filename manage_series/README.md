# Manage Series

Plan and apply ordered standard and custom series renumbering.

## Upstream provenance (attribution)

- Upstream repository: [kiwidude68/calibre_plugins](https://github.com/kiwidude68/calibre_plugins)
- Upstream plugin folder: [`manage_series`](https://github.com/kiwidude68/calibre_plugins/tree/e14a679/manage_series), version tracked: **1.5.5**
- Upstream license: GPL-3.0 (see the manifest's `[upstream]` section)
- Derivation class: `port`

See the [plugin table](../README.md#plugins) for minimum host and engine versions.

```text
cquarry plugin run --library METADATA_DB manage_series renumber --ids 4,7,2 --series "The Cycle"
cquarry plugin run --library METADATA_DB manage_series renumber --plan order.json --series "The Cycle" --column cycle
```

An ordered plan is a JSON array of rows. A row with an `id` refers to an
existing book. A row without an ID creates an empty book with its `title`
and optional `authors` on apply. Rows accept `indent` (0, 1, or 2),
`lock` (a numeric index, `"original"`, or null), and an ISO `pubdate` or null.
A title on an existing row changes that book's title. Omitting a book
leaves it outside the plan.

Use `--order` to sort by title, publication date, original series, or
original index. Title order uses Calibre's ICU collation through
`calibre-debug`. Preview flags non-increasing indices. An intentional
conflict requires `--allow-conflicts`. To write, use the host's
`--apply` and `--backup-dir` before the plugin name.

Without `--start`, the first book keeps its original index, including
zero or a fraction, unless the plan changes its indentation or locks it
to another value. Outdenting advances to the next whole number or tenth.

Select via `--id` or `--ids`, `--search EXPR`, or `--plan FILE`. The
`--order` choices are `input` (default), `title`, `pubdate`, `series`,
and `index`. `--lock-original` preserves existing indices, and
`--start NUMBER` sets the first unlocked index. Use `--format text|json`,
`--json FILE`, or `--quiet` for reporting.
