# library_codes

Look up Library of Congress classifications and optionally store LCC or DDC.

Use `--ids` (also accepted as `--id`) or `--search EXPR` for book selection. `--format json` reports lookups and planned writes on stdout. `--quiet` leaves the totals and suppresses the banner, progress, per-book results, review holds, and the hit rate by tag branch.

Ctrl+C during lookup exits 130 before any identifier writes. The JSON report
sets `interrupted` and `aborted` to true and `applied` to false. Responses
already collected remain available for retry when caching is enabled.

This original GPL-3.0-only plugin was adapted from
[CalibreQuarry 3.102.0's fetch_library_codes.py](https://github.com/VirInvictus/CalibreQuarry/blob/v3.102.0/scripts/fetch_library_codes.py).
The source is MIT-licensed. See [LICENSE.source](LICENSE.source).

```text
cquarry plugin run --library METADATA_DB library_codes scan --id 42 --all-codes
cquarry plugin run --library METADATA_DB --apply --backup-dir BACKUPS library_codes scan --id 42 --all-codes
```

The default is a dry run. Queries use the host's logged network capability.
Select books by repeatable `--id`, `--search`, or hierarchical `--tag`. The default requests
LCC. Use `--all-codes` (legacy alias `--write-ddc`) to include Dewey.
`--sru-fallback` tries a title fragment after a clean ISBN miss and labels a
result as work-level when the full title and author evidence agree. The
cache uses the full title and author to keep related volumes separate.
`--refresh` bypasses cached lookups
and permits updating existing codes. Otherwise the plugin fills missing codes
and preserves those already stored.

Use `--sample N` to sample the selection and `--seed N` for repeatability.
`--limit N` caps the number of selected books processed. `--delay SECONDS`
(default 2) paces requests and `--timeout SECONDS` (default 25) limits each
request. `--json FILE` saves a separate machine report.
`--cache FILE` selects the response cache and `--no-cache` disables it.
`--misses-file FILE` selects the worklist for unresolved books. The defaults
use plugin storage with a separate worklist per library.
Use distinct file paths outside the library. Explicit paths are checked
even for an empty selection. Defaults are validated when a lookup needs them.

The JSON classification report includes the SRU query, response digest and
time, live or cached origin, record identifiers and links, observed titles,
contributors, identifiers, dates and formats, and the records behind each
selected code. Work matches are reported separately from exact ISBN matches.
Conflicting codes and unresolved matches are held for review. Use
`--id BOOK --record-id RECORD` to choose a reviewed candidate from the
response. A record with contradictory title, contributor, or edition
evidence remains held. Older cache entries without provenance stay readable.
Use `--refresh` to obtain verifiable records before applying those codes.
