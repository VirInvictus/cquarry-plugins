# Resize Cover

Resize catalogued covers in bulk, with a preview, size conditions, and saved
originals.

## Upstream provenance (attribution)

- Upstream repository: [kiwidude68/calibre_plugins](https://github.com/kiwidude68/calibre_plugins)
- Upstream plugin folder: [`resize_cover`](https://github.com/kiwidude68/calibre_plugins/tree/a627543/resize_cover), version tracked: **1.3.0**
- Upstream license: GPL-3.0 (see the manifest's `[upstream]` section)
- Derivation class: `port`

See the [plugin table](../README.md#plugins) for minimum host and engine versions.

```text
cquarry plugin run --library METADATA_DB resize_cover resize --search "tags:Comics" --width 1200 --height 1800 --keep-aspect-ratio --only-shrink
cquarry plugin run --library METADATA_DB resize_cover resize --ids 4,7 --width 450 --height 680 --if-width-above 500
```

The preview makes each resized cover in a temporary folder and reports the
exact size and byte count before and after. To write, use the host's `--apply`
and `--backup-dir` before the plugin name.

## Choosing covers

Select books with `--id` or `--ids`, or with `--search EXPR`.

- `--width` and `--height` set the target size. Covers are stretched to it
  unless you pass `--keep-aspect-ratio`, which fits them inside it.
- `--only-shrink` skips a cover that already fits inside the target size. A
  cover that is larger on one side only is still resized, so combine it with
  `--keep-aspect-ratio` to rule out enlarging the other side.
- `--if-width-below`, `--if-height-below`, `--if-width-above`, and
  `--if-height-above` resize a cover only when its current size meets the
  condition. When you give several, any one of them is enough.

A cover that is already the target size is skipped, so repeating a run does
not lower its quality again.

## Originals

Resizing cannot be undone, and the host backs up only `metadata.db`. Before an
apply changes anything, the plugin copies every cover it is about to replace
to `covers-DATE-TIME/BOOKID.jpg` in the backup folder. To put one back:

```text
cquarry run cover --ids 4 --cover BACKUP_DIR/covers-DATE-TIME/4.jpg --apply --backup-dir BACKUP_DIR
```

If any selected cover cannot be read or resized, the whole batch is cancelled
and nothing is written. A cover that changes during the run is never
overwritten.

## Backend and output

`--backend auto` uses Calibre through `calibre-debug`, which gives the same
result as the upstream plugin. It uses ImageMagick when Calibre is missing.
`--backend calibre` and `--backend imagemagick` choose one. Both give the same
dimensions but slightly different pixels.

Covers are saved as JPEG at `--quality` 90, as upstream does, and transparent
areas become black. All resized covers are held in memory during the write, so
split a very large library with `--search`.

Use `--format text|json`, `--json FILE`, or `--quiet` for reporting. The exit
code is 1 when a cover fails and 2 for a usage or setup error.
