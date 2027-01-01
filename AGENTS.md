# AGENTS.md (cquarry-plugins)

Per-project guidance. Overrides the global file where they conflict.

## What this is

The GPL-3 plugins monorepo for the CalibreQuarry plugin system. It ports
kiwidude68's Quality Check, Extract ISBN, Find Duplicates, Count Pages, Modify
EPUB, Manage Series, Resize Cover, and Import List, and includes original curation plugins
adapted from the host's MIT scripts, plus `tag_mapper` and `verify_formats`,
which were written here.
The MIT host lives in `~/.gitrepos/CalibreQuarry`.
Its roadmap and this repository's `spec.md` record the licensing and lane rules. **The import boundary is one-way: this repo's code may import the
host's public APIs at runtime through the host; the MIT repositories never
import from here. No GPL bytes enter the MIT repos.**

## Upstream

- Reference clone: `~/.gitrepos/calibre_plugins` (kiwidude68/calibre_plugins,
  HEAD a627543 as of 2026-12-28). READ-ONLY by policy; never edit it, never
  run anything in it. Sync windows: `docs/upstream-sync.md`.
- Pinned ports: extract_isbn 1.6.7, find_duplicates 1.10.11, quality_check
  1.15.0, count_pages 1.15.3, modify_epub 1.8.15, manage_series 1.5.5,
  resize_cover 1.3.0, and import_list 1.9.11.
- chaley's `cbhaley/my_calibre_plugins` is NOT a source of truth: it holds
  only a returned "(old)" Quality Check fork slated for deletion upstream.

## Lane rules

- **1:1 parity** is the directive: every crosswalk row ports; GUI idioms map
  to named CLI twins (prompt-to-apply becomes dry-run/apply, failure dialogs
  become reports, marked-highlighting becomes the report, background jobs
  become foreground verbs); a GUI capability with no CLI twin is recorded in
  `docs/crosswalk.md` as the recorded deviation, never silently dropped.
- The host enforces the trust boundary (approval harness, capability gates,
  write rails, version floors). These plugins declare honestly and never try
  to route around the host's seams.
- Floors (`requires.cquarry`, `requires.calibrequarry`) are re-pinned in the
  same commit that starts using the newer surface. The lint suite validates
  structure and that every host floor is at least 5.13.2. CI's
  `minimum-engine` job runs host 5.34.0, the Find Duplicates floor, so check
  the 5.13.2 floor, Import List's 5.26.0, Count Pages' 5.31.1, and Quality
  Check's 5.33.0 by hand when a plugin adopts a newer host surface.
- Plugins use the Python standard library in the host and load without pip.
  Count Pages and Modify EPUB use the installed Calibre CLI for upstream
  calculations and transforms. Manage Series uses it for ICU title sorting,
  and Resize Cover for scaling, with ImageMagick as its fallback.

## Tooling

- Python >= 3.14, stdlib only. Format and lint with ruff (pinned `0.15.20`,
  the CI version; local runs gate with `uvx ruff@0.15.20`).
- Tests: `python3 -m unittest discover -s tests` from the repo root. The
  manifest suite loads TOML by path (tomllib) and, wherever the host stack
  is importable, also verifies every verb parser and the host `verify()`
  against the loaded plugins.
- Version carriers move together: `VERSION` == pyproject `project.version` ==
  the newest `## vX.Y.Z` heading in patchnotes.md (`tests/test_version.py`).
- Each plugin's manifest version is that plugin's own lineage; the repo
  VERSION is tooling only.

## Conventions

- Prose: no em-dashes anywhere a human reads.
- Manifest changes are spec changes: spec.md's manifest table and the lint
  suite move in the same commit.
- `docs/crosswalk.md` is the parity ledger: a check lands in code only after
  it has a row there.
