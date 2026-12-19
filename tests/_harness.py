"""Shared test harness for cquarry-plugins: CQUARRY_PLUGIN_HOME and backup_dir
isolation, context-managed SQLite helpers, plugin package loading, and syntax
warning verification."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import shutil
import socket
import sqlite3
import struct
import sys
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
ENGINE_AVAILABLE = importlib.util.find_spec("cquarry") is not None

try:
    from cquarry_cli.plugins.gates import PluginContext
    from cquarry_cli.plugins.harness import verify
    from cquarry_cli.plugins.manifest import load_manifest
    from cquarry_cli.plugins.scratch import build_scratch
    from cquarry_cli.plugins.verbs import run_plugin_verb

    HOST_AVAILABLE = True
except ImportError:  # pragma: no cover - CI installs the host before the suite
    PluginContext = None  # type: ignore[assignment]
    verify = None  # type: ignore[assignment]
    load_manifest = None  # type: ignore[assignment]
    build_scratch = None  # type: ignore[assignment]
    run_plugin_verb = None  # type: ignore[assignment]
    HOST_AVAILABLE = False


@contextlib.contextmanager
def offline_network():
    """Fail before a fixture can make a DNS lookup or open a connection."""
    error = AssertionError("unexpected network use in an offline fixture")
    with (
        mock.patch.object(socket, "getaddrinfo", side_effect=error),
        mock.patch.object(socket, "gethostbyname", side_effect=error),
        mock.patch.object(socket, "gethostbyname_ex", side_effect=error),
        mock.patch.object(socket.socket, "connect", side_effect=error),
        mock.patch.object(socket.socket, "connect_ex", side_effect=error),
    ):
        yield


def write_epub_fixture(path: Path, text: str, *, damaged: bool = False) -> None:
    """Write an EPUB with a relative, encoded spine path and optional bad DEFLATE."""
    suffix = ".xhtml" if damaged else ""
    member = f"Text/front matter{suffix}"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            "<rootfiles><rootfile full-path='OPS/book.opf'/></rootfiles></container>",
        )
        archive.writestr(
            "OPS/book.opf",
            '<package xmlns="http://www.idpf.org/2007/opf"><manifest>'
            f"<item id='chapter' href='../Text/front%20matter{suffix}#front' "
            "media-type='application/xhtml+xml'/></manifest>"
            "<spine><itemref idref='chapter'/></spine></package>",
        )
        archive.writestr(member, f"<p>{text}</p>", compress_type=zipfile.ZIP_DEFLATED)
        offset = archive.getinfo(member).header_offset
    if damaged:
        raw = bytearray(path.read_bytes())
        name_len, extra_len = struct.unpack_from("<HH", raw, offset + 26)
        raw[offset + 30 + name_len + extra_len] = 0x07
        path.write_bytes(raw)


def load_plugin(plugin_name: str, alias: str | None = None):
    """Load one plugin package by path, registering in sys.modules before exec
    so multi-file relative imports resolve identically to the host loader."""
    plugin_dir = REPO / plugin_name
    mod_name = alias or f"cquarry_plugin_{plugin_name}_test"
    spec = importlib.util.spec_from_file_location(
        mod_name,
        plugin_dir / "plugin.py",
        submodule_search_locations=[str(plugin_dir)],
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@contextlib.contextmanager
def db_connect(db_path: Path):
    """Context-managed SQLite connection that commits on clean exit and always closes.

    Registers the UDFs Calibre's v28 schema triggers invoke (title_sort,
    uuid4), so raw fixture writes through a plain sqlite3 connection can
    touch ``books`` without tripping "no such function" errors."""
    conn = sqlite3.connect(db_path)
    try:
        from cquarry._write_tx import register_udfs

        register_udfs(conn)
    except ImportError:
        pass
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_custom_column_schema(db_path: Path) -> None:
    """Fill in columns omitted by older host scratch builders."""
    with db_connect(db_path) as conn:
        existing = {row[1] for row in conn.execute("PRAGMA table_info(custom_columns)")}
        for column, declaration in (
            ("editable", "BOOL DEFAULT 1"),
            ("display", "TEXT DEFAULT '{}'"),
            ("normalized", "BOOL DEFAULT 0"),
        ):
            if column not in existing:
                conn.execute(
                    f"ALTER TABLE custom_columns ADD COLUMN {column} {declaration}"
                )


def clear_scratch(db_path: Path) -> None:
    """Empty the standard Calibre seed tables in a scratch metadata.db."""
    with db_connect(db_path) as conn:
        for table in (
            "books_authors_link",
            "books_tags_link",
            "books_publishers_link",
            "books_series_link",
            "books_ratings_link",
            "books_languages_link",
            "comments",
            "identifiers",
            "data",
            "books",
            "authors",
            "tags",
            "publishers",
            "series",
        ):
            with contextlib.suppress(sqlite3.OperationalError):
                conn.execute(f"DELETE FROM {table}")


def find_syntax_warnings(root: Path = REPO) -> list[tuple[Path, str]]:
    """Compile every Python source under the plugin and test directories and
    return any SyntaxWarning messages encountered."""
    found: list[tuple[Path, str]] = []
    bases = [manifest.parent for manifest in root.glob("*/cquarry-plugin.toml")]
    for base in (*sorted(bases), root / "tests"):
        for py_file in sorted(base.rglob("*.py")):
            source = py_file.read_text(encoding="utf-8")
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always", SyntaxWarning)
                compile(source, str(py_file), "exec")
            for item in caught:
                found.append((py_file, str(item.message)))
    return found


def build_authentic_scratch(root: Path) -> Path:
    """Seed an authentic v28 ``create_library()`` with the suite's scratch
    shape: Scratch One (id 1, Scratch, Author, isbn 9780140445688) and
    Scratch Two (id 2), written through the engine's own writer so the
    WriteGate/PlanGate battery runs on real Calibre triggers, NOT NULL
    constraints, and annotations_fts."""
    from cquarry.write import WritableCalibreDB, create_library

    root = Path(root)
    if root.exists():
        # A scratch is disposable: rebuild over any prior run.
        shutil.rmtree(root, ignore_errors=True)
    db_path = Path(create_library(root))
    with WritableCalibreDB(db_path) as db, db.batch():
        db.add_book(
            "Scratch One",
            ["Scratch, Author"],
            identifiers={"isbn": "9780140445688"},
            timestamp="2026-01-01 00:00:00+00:00",
            pubdate="2026-01-01 00:00:00+00:00",
        )
        db.add_book(
            "Scratch Two",
            ["Unknown"],
            timestamp="2026-01-02 00:00:00+00:00",
            pubdate="2026-01-02 00:00:00+00:00",
        )
    return db_path


def connect_udfs(db_path: Path) -> sqlite3.Connection:
    """A plain connection with Calibre's trigger UDFs registered, for the
    manual commit/close fixture style (v28 triggers invoke title_sort and
    uuid4 on books writes)."""
    conn = sqlite3.connect(db_path)
    try:
        from cquarry._write_tx import register_udfs

        register_udfs(conn)
    except ImportError:
        pass
    return conn


class PluginTestCase(unittest.TestCase):
    """Base test case providing an isolated CQUARRY_PLUGIN_HOME, out-of-tree
    backup_dir, and scratch Calibre library."""

    PLUGIN_NAME: str = ""
    CLEAR_SCRATCH: bool = False

    def setUp(self) -> None:
        if not HOST_AVAILABLE:
            self.skipTest("the calibrequarry host is not installed")
        self.tmp = Path(tempfile.mkdtemp(prefix=f"cq-{self.PLUGIN_NAME or 'test'}-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.backup_dir = self.tmp / "backups"
        self.backup_dir.mkdir()
        patcher = mock.patch.dict(
            os.environ, {"CQUARRY_PLUGIN_HOME": str(self.tmp / "plugin-home")}
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        # Fixture writes do not depend on the workstation's Calibre process.
        self.enterContext(
            mock.patch("cquarry_cli.guards.calibre_running", return_value=False)
        )
        self.scratch = build_authentic_scratch(self.tmp / "lib")
        if self.CLEAR_SCRATCH:
            clear_scratch(self.scratch)

    def plugin_dir(self, plugin_name: str | None = None) -> Path:
        return REPO / (plugin_name or self.PLUGIN_NAME)

    def manifest(self, plugin_name: str | None = None):
        return load_manifest(self.plugin_dir(plugin_name) / "cquarry-plugin.toml")

    def make_context(
        self,
        *,
        apply: bool = False,
        capabilities: tuple[str, ...] = ("read", "write"),
        plugin_name: str | None = None,
    ):
        ctx = PluginContext(
            plugin_name=plugin_name or self.PLUGIN_NAME,
            capabilities=capabilities,
            db_path=str(self.scratch),
            dry_run=not apply,
            backup_dir=str(self.backup_dir) if apply else None,
        )
        self.addCleanup(ctx.close)
        return ctx

    def run_verb(
        self,
        argv: list[str],
        *,
        apply: bool = False,
        capabilities: tuple[str, ...] = ("read", "write"),
        plugin_name: str | None = None,
    ) -> tuple[int, str, str]:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with (
            PluginContext(
                plugin_name=plugin_name or self.PLUGIN_NAME,
                capabilities=capabilities,
                db_path=str(self.scratch),
                dry_run=not apply,
                backup_dir=str(self.backup_dir) if apply else None,
            ) as ctx,
            contextlib.redirect_stdout(out_buf),
            contextlib.redirect_stderr(err_buf),
        ):
            code = run_plugin_verb(self.manifest(plugin_name), ctx, argv)
        return code, out_buf.getvalue(), err_buf.getvalue()
