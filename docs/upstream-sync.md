# Upstream sync: kiwidude68/calibre_plugins

Dated windows. The reference clone lives at `~/.gitrepos/calibre_plugins`
(read-only by policy); each entry records the commit the ports track and
what the upstream window carried. Format follows the house's upstream-triage
idiom (see Viaduct's sync notes).

## 2026-12-28: Import List window (a627543)

- Added Import List **1.9.11** without its web page tab. Its matching steps
  and order are kept, and transliteration is replaced by accent removal.

## 2026-12-28: Resize Cover window (a627543)

- Added Resize Cover **1.3.0**. Its scaling runs in a Calibre worker and
  matches upstream's output byte for byte on a 96 DPI screen.
- The six earlier ports are unchanged upstream since `9bb4e541`.

## 2026-12-23: Jacket placement window (9bb4e541)

- Ported Modify EPUB **1.8.15** jacket placement. Existing jackets keep
  their spine position. New jackets recognize the EPUB 2 guide, the EPUB 3
  cover landmark, or Calibre's title-page property.
- Reviewed Quality Check **1.15.1–1.15.3**. The changes address GUI
  translations, a tooltip, and Calibre 9.21's EXTH return shape. The
  stdlib Quality Check port keeps its **1.15.0** function baseline.

## 2026-12-03

- Added Count Pages **1.15.3** from the same pinned upstream window. The
  Calibre worker carries the upstream calculation code and NLTK source
  notices. The English tokenizer model is supplied separately.

- Added Modify EPUB **1.8.14** from the same window. The upstream worker
  transforms scratch copies and the host owns format replacement.

- Added Manage Series **1.5.5**. The CLI uses the upstream numbering rules
  and Calibre's ICU title sorting.

## 2026-11-23: initial window (clone at e14a679, "FictionDb - fix for threadsafe log")

- Clone created for Phase 21 (the CalibreQuarry plugin system lane).
- Ports pinned: extract_isbn **1.6.7** (CHANGELOG 2026-10-31; minimum
  calibre 2.0.0), find_duplicates **1.10.11** (CHANGELOG 2026-10-17;
  minimum calibre 2.0.0; config schema 1.7), quality_check **1.15.0**
  (CHANGELOG 2026-10-22; minimum calibre 3.48.0; config schema 1.9).
- Provenance note: chaley's `cbhaley/my_calibre_plugins` holds a returned
  "(old)" Quality Check fork (sat at 1.12.0) slated for deletion upstream;
  it is not a source of truth.
- `common/` imports across all three plugins are GUI-only (icons, menus,
  dialogs, widgets); no `common/` logic needs porting. Verified by the
  enumeration wave; per-plugin detail in `docs/crosswalk.md`.
