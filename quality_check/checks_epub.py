# Ported from kiwidude68/calibre_plugins quality_check (GPL-3), copyright
# kiwidude/Grant Drake, for the CalibreQuarry plugin host. The ePub
# structure/style battery carries verbatim per the parity crosswalk
# (docs/crosswalk.md): the manifest-worthy filter, the DRM skip, the file
# class lists, and every check's trigger logic. The css_margins
# comparison reads no calibre page-setup prefs (the recorded
# substitution: the core margin patterns flag; the prefs comparison is
# the deferred tail). Provenance: README.md and spec.md.

"""The ePub structure/style battery: stdlib zip/XML parsing, one
evaluate(epub_path) -> bool | None per check (None = skipped, e.g. DRM)."""

from __future__ import annotations

import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote

ARCHIVE_READ_ERRORS = (zipfile.BadZipFile, EOFError, RuntimeError, OSError, zlib.error)
MEMBER_READ_ERRORS = (KeyError, *ARCHIVE_READ_ERRORS)
HTML_OVER_BYTES = 260 * 1024
#: Far above any real chapter, stylesheet, or package document.
MAX_TEXT_MEMBER_BYTES = 32 * 1024 * 1024
_STREAM_CHUNK = 64 * 1024
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".bmp"}
FONT_EXTS = {".otf", ".ttf"}
ITUNES_FILES = ("iTunesMetadata.plist", "iTunesArtwork")
TOLERATED_ARTIFACTS = (
    "itunesmetadata.plist",
    "itunesartwork",
    "calibre_bookmarks.txt",
    ".ds_store",
    "thumbs.db",
)
DRM_ALGORITHM_OK = "http://ns.adobe.com/pdf/enc#RC"
RE_HTML_BODY = re.compile(r"<body[^>]*>(.*)</body>", re.IGNORECASE | re.DOTALL)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


class OversizedMember(Exception):
    """A text member too large to load. Deliberately outside the read-error
    tuples: a check that skipped it silently could report a wrong result."""


def read_text_member(archive: zipfile.ZipFile, name: str) -> bytes:
    """Read one whole text or XML member, refusing an oversized one.

    zipfile never returns more than the declared size, so checking that
    bounds the read."""
    size = archive.getinfo(name).file_size
    if size > MAX_TEXT_MEMBER_BYTES:
        raise OversizedMember(
            f"{name} expands to {size:,} bytes (limit {MAX_TEXT_MEMBER_BYTES:,})"
        )
    return archive.read(name)


def _is_drm_encrypted(archive) -> bool | None:
    try:
        data = read_text_member(archive, "META-INF/encryption.xml")
    except KeyError:
        return False
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return True  # unparseable encryption.xml reads as DRM
    for el in root.iter():
        if _local(el.tag) == "EncryptionMethod":
            algo = el.get("Algorithm", "")
            if algo != DRM_ALGORITHM_OK:
                return True
    return False


class EpubBook:
    """One parsed ePub: names, OPF data, and cached member bytes/text."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.archive = zipfile.ZipFile(path)
        self.names = set(self.archive.namelist())
        self.norm_names = {posixpath.normpath(n) for n in self.names}
        self._bytes_cache: dict[str, bytes] = {}
        self._text_cache: dict[str, str] = {}
        self.manifest_hrefs: dict[str, str] = {}
        self.manifest_items: dict[str, dict[str, str]] = {}
        self.cover_meta_content: str | None = None
        self.opf_root: ET.Element | None = None
        self.spine: list[str] = []
        self.guide: list[tuple[str, str]] = []
        try:
            self.opf_name = self._opf_name()
            self.opf_text = (
                self.read_text(self.opf_name)
                if self.opf_name and self.opf_name in self.names
                else ""
            )
            self._parse_opf()
            self.drm = _is_drm_encrypted(self.archive)
        except BaseException:
            self.close()
            raise

    def read_bytes(self, name: str) -> bytes:
        cached = self._bytes_cache.get(name)
        if cached is not None:
            return cached
        data = read_text_member(self.archive, name)
        self._bytes_cache[name] = data
        return data

    def verify_member(self, name: str) -> None:
        """Decompress one member to check its CRC, keeping none of it."""
        if name in self._bytes_cache:
            return
        with self.archive.open(name) as stream:
            while stream.read(_STREAM_CHUNK):
                pass

    def read_text(self, name: str) -> str:
        cached = self._text_cache.get(name)
        if cached is not None:
            return cached
        text = self.read_bytes(name).decode("utf-8", "replace")
        self._text_cache[name] = text
        return text

    def _opf_name(self) -> str | None:
        try:
            container = ET.fromstring(self.read_bytes("META-INF/container.xml"))
        except KeyError, ET.ParseError:
            return None
        for el in container.iter():
            if _local(el.tag) == "rootfile" and el.get("full-path"):
                # Percent escapes and dot segments are valid in the
                # declaration; the archive lookup wants the member name
                # (the extract_isbn hardening's shape, #218).
                return posixpath.normpath(unquote(el.get("full-path")))
        return None

    def _parse_opf(self) -> None:
        if not self.opf_name or self.opf_name not in self.names:
            return
        try:
            opf = ET.fromstring(self.read_bytes(self.opf_name))
        except ET.ParseError:
            return
        self.opf_root = opf
        for el in opf.iter():
            local = _local(el.tag)
            if local == "meta":
                if (
                    self.cover_meta_content is None
                    and el.get("name") == "cover"
                    and el.get("content")
                ):
                    self.cover_meta_content = el.get("content")
            elif local == "item" and el.get("id") and el.get("href"):
                raw_href = el.get("href", "")
                resolved = _resolve(self.opf_name, raw_href)
                item_id = el.get("id", "")
                self.manifest_hrefs[item_id] = resolved
                self.manifest_items[item_id] = {
                    "id": item_id,
                    "href": resolved,
                    "raw_href": raw_href,
                    "media_type": el.get("media-type", ""),
                    "properties": el.get("properties", ""),
                }
            elif local == "itemref" and el.get("idref"):
                self.spine.append(el.get("idref", ""))
            elif local == "reference":
                self.guide.append((el.get("type", ""), el.get("href", "")))

    def close(self) -> None:
        self.archive.close()

    def __enter__(self) -> "EpubBook":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def spine_names(self) -> list[str]:
        out = []
        for idref in self.spine:
            href = self.manifest_hrefs.get(idref)
            if href:
                out.append(href)
        return out


def _manifest_worthy(name: str) -> bool:
    if name == "mimetype" or name.endswith("/"):
        return False
    base = name.rsplit("/", 1)[-1].lower()
    if base in ("content.opf",) or base.endswith(".opf"):
        return False
    if name.startswith("META-INF/"):
        return False
    if base == "pagemap.xml" or base == "display-options.xml":
        return False
    return True


# Each check: evaluate(book: EpubBook) -> bool (True = flagged).


def check_no_container(book: EpubBook) -> bool:
    return book.opf_name is None


def check_namespaces(book: EpubBook) -> bool:
    if "META-INF/container.xml" not in book.names:
        return True
    container = book.read_text("META-INF/container.xml")
    if "urn:oasis:names:tc:opendocument:xmlns:container" not in container:
        return True
    return "http://www.idpf.org/2007/opf" not in book.opf_text


def check_non_dc_metadata(book: EpubBook) -> bool:
    if book.opf_root is None:
        return False
    for el in book.opf_root.iter():
        if _local(el.tag) == "metadata":
            for child in el:
                if not isinstance(child.tag, str):
                    continue
                if child.tag.startswith("{http://purl.org/dc/"):
                    continue
                if child.get("property") == "dcterms:modified":
                    continue
                return True
    return False


def check_opf_files_missing(book: EpubBook) -> bool:
    return any(h not in book.norm_names for h in book.manifest_hrefs.values())


def check_unmanifested_files(book: EpubBook) -> bool:
    worthy = [n for n in book.names if _manifest_worthy(n)]
    referenced = set(book.manifest_hrefs.values())
    for name in worthy:
        base = name.rsplit("/", 1)[-1].lower()
        if base in TOLERATED_ARTIFACTS or any(
            name.endswith(a) for a in TOLERATED_ARTIFACTS
        ):
            continue
        if name not in referenced:
            return True
    return False


def _all_html(book: EpubBook) -> list[str]:
    return [
        n
        for n in book.names
        if n.lower().endswith((".htm", ".html", ".xhtml")) and _manifest_worthy(n)
    ]


def _all_css(book: EpubBook) -> list[str]:
    return [n for n in book.names if n.lower().endswith((".css", ".xpgt"))]


def _is_current_jacket(html: str) -> bool:
    return (
        '<meta content="jacket" name="calibre-content"' in html
        or '<meta name="calibre-content" content="jacket"' in html
    )


def _is_legacy_jacket(html: str) -> bool:
    return '<h1 class="calibrerescale' in html or '<h2 class="calibrerescale' in html


def _jacket_stats(book: EpubBook) -> tuple[int, int]:
    """Return ``(total_jacket_files, legacy_jacket_files)``."""
    total = 0
    legacy = 0
    for name in book.names:
        if not _manifest_worthy(name):
            continue
        if "jacket" not in name or not name.endswith(".xhtml"):
            continue
        try:
            html = book.read_text(name)
        except MEMBER_READ_ERRORS:
            continue
        is_legacy = _is_legacy_jacket(html)
        is_current = _is_current_jacket(html)
        if is_current or is_legacy:
            total += 1
        if is_legacy:
            legacy += 1
    return total, legacy


def check_epub_jacket(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    total, _legacy = _jacket_stats(book)
    return total > 0


def check_epub_no_jacket(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    total, _legacy = _jacket_stats(book)
    return total == 0


def check_epub_legacy_jacket(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    _total, legacy = _jacket_stats(book)
    return legacy > 0


def check_epub_multiple_jackets(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    total, _legacy = _jacket_stats(book)
    return total > 1


def check_unused_css(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    html_text = ""
    for name in _all_html(book):
        try:
            html_text += book.read_text(name)
        except MEMBER_READ_ERRORS:
            continue
    for name in book.names:
        if not name.lower().endswith(".css") or not _manifest_worthy(name):
            continue
        base = name.rsplit("/", 1)[-1]
        if base not in html_text and _re_quote(base) not in html_text:
            return True
    return False


def _re_quote(base: str) -> str:
    return quote(base)


def check_unused_images(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    html_text = ""
    for name in _all_html(book) + _all_css(book):
        try:
            html_text += book.read_text(name)
        except MEMBER_READ_ERRORS:
            continue
    cover_id = book.cover_meta_content
    cover_href = None
    if cover_id:
        if cover_id in book.manifest_hrefs:
            cover_href = book.manifest_hrefs[cover_id]
        else:
            for item in book.manifest_items.values():
                if item["raw_href"] == cover_id or item["href"] == cover_id:
                    cover_href = item["href"]
                    break
    images = [
        h for h in book.manifest_hrefs.values() if Path(h).suffix.lower() in IMAGE_EXTS
    ]
    for img in images:
        base = img.rsplit("/", 1)[-1]
        if base in html_text or _re_quote(base) in html_text:
            continue
        if cover_href and cover_href == img:
            continue
        return True
    return False


class _ImageLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.targets = []

    def handle_starttag(self, tag, attrs):
        if tag.rsplit(":", 1)[-1] not in ("img", "image"):
            return
        for attr, value in attrs:
            if value and attr.rsplit(":", 1)[-1] in ("src", "href"):
                self.targets.append(value.strip())
                return


def check_broken_image_links(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    archive_images_lower = {
        posixpath.normpath(n).lower()
        for n in book.names
        if Path(n).suffix.lower() in IMAGE_EXTS
    }
    for name in _all_html(book):
        try:
            text = book.read_text(name)
        except MEMBER_READ_ERRORS:
            continue
        links = _ImageLinks()
        links.feed(text)
        links.close()
        for raw_target in links.targets:
            low_target = raw_target.lower()
            if (
                not raw_target
                or low_target.startswith("data:")
                or low_target.startswith("http://")
                or low_target.startswith("https://")
            ):
                continue
            target = raw_target.split("#", 1)[0].split("?", 1)[0]
            if not target:
                continue
            resolved = _resolve(name, target)
            if resolved.lower() not in archive_images_lower:
                return True
    return False


def check_itunes_files(book: EpubBook) -> bool:
    return any(n in book.names for n in ITUNES_FILES)


def check_bookmark_file(book: EpubBook) -> bool:
    return "META-INF/calibre_bookmarks.txt" in book.names


def check_os_artifacts(book: EpubBook) -> bool:
    return any(
        n.rsplit("/", 1)[-1].lower() in (".ds_store", "thumbs.db") for n in book.names
    )


def check_inside_epub(book: EpubBook) -> bool:
    return any(n.lower().endswith(".epub") for n in book.names)


def check_corrupt_zip_entry(book: EpubBook) -> bool:
    for name in book.names:
        if not _manifest_worthy(name):
            continue
        try:
            book.verify_member(name)
        except ARCHIVE_READ_ERRORS:
            return True
    return False


def check_toc_hierarchical(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    ncx = _ncx_name(book)
    if not ncx:
        return None
    try:
        ncx_root = ET.fromstring(book.read_bytes(ncx))
    except (*MEMBER_READ_ERRORS, ET.ParseError):
        return None
    for el in ncx_root.iter():
        if _local(el.tag) == "navPoint":
            for child in el:
                if _local(child.tag) == "navPoint":
                    return True
    return False


def check_toc_size(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    ncx = _ncx_name(book)
    if not ncx:
        return True
    try:
        text = book.read_text(ncx)
    except MEMBER_READ_ERRORS:
        return True
    return text.count("<navLabel>") < 3


def check_toc_broken_links(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    ncx = _ncx_name(book)
    if not ncx:
        return None
    try:
        ncx_root = ET.fromstring(book.read_bytes(ncx))
    except (*MEMBER_READ_ERRORS, ET.ParseError):
        return None
    for el in ncx_root.iter():
        if _local(el.tag) != "content":
            continue
        src = el.get("src", "")
        if not src:
            continue
        full = _resolve(ncx, src)
        if full not in book.norm_names:
            return True
    return False


def check_guide_broken_links(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    if not book.opf_name:
        return False
    manifest_set = set(book.manifest_hrefs.values())
    for _type, href in book.guide:
        # The query string dies first (#159): a query-only reference
        # ("?q=1") must stay empty and be skipped, not fall through to
        # the package's own name.
        raw = href.split("?", 1)[0].split("#", 1)[0]
        if not raw:
            continue
        target = _resolve(book.opf_name, raw)
        if target not in manifest_set:
            return True
    return False


def check_replaceable_cover(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    cover_id = book.cover_meta_content
    if not cover_id:
        return None
    item = book.manifest_items.get(cover_id)
    href: str | None = None
    if item and "xml" not in item["media_type"]:
        href = item["href"]
    else:
        for cand in book.manifest_items.values():
            if cand["raw_href"] == cover_id and cand["media_type"].startswith("image/"):
                href = cand["href"]
                break
    if not href:
        return False
    return Path(href).suffix.lower() in (".png", ".jpg", ".jpeg")


def check_no_replaceable_cover(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    return not bool(check_replaceable_cover(book))


def check_calibre_svg_cover(book: EpubBook) -> bool | None:
    if book.drm or not book.opf_name:
        return None
    for gtype, href in book.guide:
        if gtype != "cover":
            continue
        base = href.split("#", 1)[0]
        full = _resolve(book.opf_name, base)
        if full not in book.names:
            continue
        try:
            text = book.read_text(full)
        except MEMBER_READ_ERRORS:
            continue
        return 'name="calibre:cover"' in text and "<svg" in text.lower()
    return False


def check_no_calibre_svg_cover(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    return not bool(check_calibre_svg_cover(book))


def check_conversion(book: EpubBook) -> bool:
    return 'name="calibre:timestamp"' in book.opf_text or (
        'opf:role="bkp"' in book.opf_text and ">calibre " in book.opf_text
    )


def check_not_converted(book: EpubBook) -> bool:
    return not check_conversion(book)


def check_html_size(book: EpubBook) -> bool:
    for name in book.names:
        if name.lower().endswith((".htm", ".html", ".xhtml")):
            info = book.archive.getinfo(name)
            if info.file_size > HTML_OVER_BYTES:
                return True
    return False


def check_drm(book: EpubBook) -> bool:
    return bool(book.drm)


def check_drm_meta(book: EpubBook) -> bool:
    for name in _all_html(book):
        try:
            text = book.read_text(name)
        except MEMBER_READ_ERRORS:
            continue
        if re.search(
            r'<meta[^>]*?name="adept\.(?:expctd\.)*?resource"', text, re.IGNORECASE
        ):
            return True
    return False


def check_address_tags(book: EpubBook) -> bool:
    for name in _all_html(book):
        try:
            if b"</address>" in book.read_bytes(name):
                return True
        except MEMBER_READ_ERRORS:
            continue
    return False


def check_embedded_fonts(book: EpubBook) -> bool:
    return any(Path(n).suffix.lower() in FONT_EXTS for n in book.names)


def check_font_faces(book: EpubBook) -> bool:
    for name in _all_html(book) + _all_css(book):
        try:
            if "@font-face" in book.read_text(name):
                return True
        except MEMBER_READ_ERRORS:
            continue
    return False


def check_xpgt_margins(book: EpubBook) -> bool:
    for name in book.names:
        if name.lower().endswith(".xpgt"):
            try:
                if "margin" in book.read_text(name).lower():
                    return True
            except MEMBER_READ_ERRORS:
                continue
    return False


def check_inline_xpgt_links(book: EpubBook) -> bool:
    for name in _all_html(book) + _all_css(book):
        try:
            text = book.read_text(name)
        except MEMBER_READ_ERRORS:
            continue
        if (
            re.search(r"<link[^>]*\.xpgt", text)
            or "@import" in text
            and ".xpgt" in text
        ):
            return True
    return False


def check_css_justify(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    for name in _all_css(book):
        if not name.lower().endswith(".css"):
            continue
        try:
            if re.search(r"text-align\s*:\s*justify", book.read_text(name)):
                return False
        except MEMBER_READ_ERRORS:
            continue
    return True


_CSS_MARGIN_RULE = re.compile(r"(body|@page)\s*\{[^}]*margin")


def check_css_margins(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    for name in _all_css(book):
        if not name.lower().endswith(".css"):
            continue
        try:
            text = book.read_text(name)
        except MEMBER_READ_ERRORS:
            continue
        if _CSS_MARGIN_RULE.search(text):
            return True
    return False


def check_css_no_margins(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    has_margins = False
    for name in _all_css(book):
        if not name.lower().endswith(".css"):
            continue
        try:
            text = book.read_text(name)
        except MEMBER_READ_ERRORS:
            continue
        if _CSS_MARGIN_RULE.search(text):
            has_margins = True
    if has_margins:
        return False
    for name in _all_html(book):
        try:
            head = book.read_text(name)[:1000]
        except MEMBER_READ_ERRORS:
            continue
        if _CSS_MARGIN_RULE.search(head):
            return False
    return True


def check_inline_margins(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    for name in _all_html(book):
        if "title" in name.lower() or "cover" in name.lower():
            continue
        try:
            head = book.read_text(name)[:1000]
        except MEMBER_READ_ERRORS:
            continue
        if _CSS_MARGIN_RULE.search(head):
            return True
    return False


def check_javascript(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    if any(n.lower().endswith(".js") for n in book.names):
        return True
    for name in _all_html(book):
        try:
            if re.search(
                r"<script[^>]*text/javascript",
                book.read_text(name),
                re.IGNORECASE,
            ):
                return True
        except MEMBER_READ_ERRORS:
            continue
    return False


def check_smarten_punctuation(book: EpubBook) -> bool | None:
    if book.drm:
        return None
    for name in book.spine_names():
        try:
            text = book.read_text(name)
        except MEMBER_READ_ERRORS:
            continue
        body_match = RE_HTML_BODY.search(text)
        if not body_match:
            continue
        body = re.sub(r"<[^>]+>", "", body_match.group(1))
        if "'" in body or '"' in body:
            return True
    return False


# -- helpers the battery shares


def _ncx_name(book: EpubBook) -> str | None:
    for item in book.manifest_items.values():
        if item["media_type"] == "application/x-dtbncx+xml":
            return item["href"]
    for name in sorted(book.names):
        if name.lower().endswith(".ncx") and _manifest_worthy(name):
            return name
    return None


def _resolve(base_file: str, href: str) -> str:
    target = unquote(href.split("#", 1)[0].split("?", 1)[0])
    if not target:
        return posixpath.normpath(base_file)
    base_dir = base_file.rsplit("/", 1)[0] if "/" in base_file else ""
    joined = f"{base_dir}/{target}" if base_dir else target
    return posixpath.normpath(joined)
