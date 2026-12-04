# Manage Series

A GPL-3 port of kiwidude68's [Manage Series 1.5.5](https://github.com/kiwidude68/calibre_plugins/tree/e14a679/manage_series).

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
