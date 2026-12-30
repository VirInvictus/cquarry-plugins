# Tag Mapper

Keep your cleanup rules in a TOML file and apply them to tags, publishers,
series, authors, and text columns. Preview first, then write everything in one
transaction.

## Provenance

- Source repository: [VirInvictus/cquarry-plugins](https://github.com/VirInvictus/cquarry-plugins)
- License: GPL-3.0-only
- Derivation class: `original`. The idea of declarative rewrite rules comes
  from the [beets](https://github.com/beetbox/beets) `rewrite` and
  `substitute` plugins. No code is taken from them.

See the [plugin table](../README.md#plugins) for minimum host and engine versions.

```text
cquarry plugin run --library METADATA_DB tag_mapper example > rules.toml
cquarry plugin run --library METADATA_DB tag_mapper validate --rules rules.toml
cquarry plugin run --library METADATA_DB tag_mapper apply --rules rules.toml
```

`example` prints a commented file to start from. `validate` checks a file
without looking at any book. `apply` previews the changes. To write them, use
the host's `--apply` and `--backup-dir` before the plugin name.

## Rules

```toml
[[rule]]
field = "tags"
match = "exact"
pattern = "Science Fiction"
action = "replace"
value = "Fiction.SciFi"
```

| Key | Values |
|---|---|
| `field` | `tags`, `publishers`, `series`, `authors`, or an editable text column such as `#genre` |
| `match` | `exact` (the default), `prefix`, or `regex`, which matches anywhere in the value |
| `pattern` | The text or regular expression to find |
| `action` | `replace`, `split`, `drop`, or `add` |
| `value` | The new text for `replace` and `add`, or the separator for `split`; `drop` takes none |

- Matching ignores case. In a regular expression, `(?-i:...)` makes a part
  case-sensitive.
- `replace` changes the whole value for `exact`, only the prefix for `prefix`,
  and each match for `regex`, where `\\1` in a quoted string refers to a group.
- `split` and `add` need a field that holds several values.
- The host never writes `#status`, `#reading_status`, or `#date_read`, so a rule
  for one of them is refused.
- Rules run from top to bottom, and each one sees the result of those above it.

A file is refused when running it twice would give a different result from
running it once, such as when two rules undo each other or a rule matches its
own output. `validate` finds this for `exact` and `prefix` patterns. `apply`
also checks every value in the selected books before writing.

## What a run does

Without a selection, `apply` covers the whole library. `--id` or `--ids`,
`--search EXPR`, and `--field FIELD` limit it.

- A name replaced across the whole library keeps its library entry. For an
  author that includes the link and the old sort name, so after correcting a
  misspelled author, correct the sort name in Calibre too. When a name joins an
  existing one, the existing entry's details are used.
- Books that join an existing series keep their series numbers.
- If the library already has the new name with different capitals, its
  spelling is kept. To change the capitals, write a rule for that name.
- Capitals belong to every book that shares a value. When books outside the
  selection share it, a rule that only changes capitals is skipped with a
  note.
- A run that would leave a book without an author is refused.

Use `--format text|json`, `--json FILE`, or `--quiet` for reporting. The JSON
report lists each book's values before and after, and the rules involved. The
exit code is 2 when a rule file or selection is refused.
