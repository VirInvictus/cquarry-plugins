"""Check manifest structure and minimum versions needed by guarded writes."""

import re
import tomllib
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PORTS = (
    "extract_isbn",
    "find_duplicates",
    "quality_check",
    "count_pages",
    "modify_epub",
    "manage_series",
    "resize_cover",
    "import_list",
)
CURATION_PLUGINS = (
    "audit_cover_aspect",
    "audit_isbns",
    "audit_truncation",
    "comments_census",
    "content_duplicates",
    "conversion_overrides",
    "spot_check",
    "library_codes",
    "compress_pdf",
    "verify_formats",
    "tag_mapper",
)
PLUGIN_DIRS = sorted(
    {
        *PORTS,
        *CURATION_PLUGINS,
        *(path.parent.name for path in REPO.glob("*/cquarry-plugin.toml")),
        *(path.parent.name for path in REPO.glob("*/plugin.py")),
    }
)
CAPABILITIES = {"read", "write", "network"}
DERIVATIONS = {"port", "clean-room", "original"}
VERSION_RE = re.compile(r"^(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}$")
FLOOR_RE = re.compile(r"^>=\d+(\.\d+){0,2}$")
ENTRY_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*$"
)
UPSTREAM_SOURCE = "https://github.com/kiwidude68/calibre_plugins"
HOST_SOURCE = "https://github.com/VirInvictus/CalibreQuarry"
OWN_SOURCE = "https://github.com/VirInvictus/cquarry-plugins"


def _load_manifest(plugin_dir: str) -> dict:
    path = REPO / plugin_dir / "cquarry-plugin.toml"
    with path.open("rb") as fh:
        return tomllib.load(fh)


class TestManifestContract(unittest.TestCase):
    def test_every_plugin_dir_has_a_manifest(self) -> None:
        for plugin_dir in PLUGIN_DIRS:
            path = REPO / plugin_dir / "cquarry-plugin.toml"
            self.assertTrue(path.is_file(), f"missing manifest: {path}")

    def test_names_are_unique_and_match_their_dirs(self) -> None:
        names = []
        for plugin_dir in PLUGIN_DIRS:
            manifest = _load_manifest(plugin_dir)
            self.assertEqual(
                manifest["name"],
                plugin_dir,
                f"name must equal its directory: {plugin_dir}",
            )
            names.append(manifest["name"])
        self.assertEqual(len(names), len(set(names)), "plugin names must be unique")

    def test_core_fields(self) -> None:
        for plugin_dir in PLUGIN_DIRS:
            manifest = _load_manifest(plugin_dir)
            with self.subTest(plugin=plugin_dir):
                self.assertEqual(manifest["schema"], 1)
                self.assertIsInstance(manifest["api_version"], int)
                self.assertGreaterEqual(manifest["api_version"], 1)
                self.assertIsInstance(manifest["version"], str)
                self.assertRegex(manifest["version"], VERSION_RE)
                self.assertEqual(manifest["license"], "GPL-3.0-only")
                self.assertRegex(manifest["entry"], ENTRY_RE)
                module = manifest["entry"].split(":", 1)[0]
                self.assertTrue((REPO / plugin_dir / f"{module}.py").is_file())
                self.assertIsInstance(manifest["description"], str)
                self.assertTrue(manifest["description"].strip())
                self.assertEqual(len(manifest["description"].splitlines()), 1)

    def test_capabilities_are_known_and_nonempty(self) -> None:
        for plugin_dir in PLUGIN_DIRS:
            manifest = _load_manifest(plugin_dir)
            with self.subTest(plugin=plugin_dir):
                caps = manifest["capabilities"]
                self.assertIsInstance(caps, list)
                self.assertIn("read", caps, "read is the capability floor")
                self.assertTrue(
                    set(caps).issubset(CAPABILITIES), f"unknown capability: {caps}"
                )

    def test_catalogue_and_format_plugins_require_engine_fixes(self) -> None:
        for plugin_dir in (
            "audit_cover_aspect",
            "compress_pdf",
            "find_duplicates",
            "manage_series",
            "modify_epub",
            "quality_check",
        ):
            with self.subTest(plugin=plugin_dir):
                floor = _load_manifest(plugin_dir)["requires"]["cquarry"]
                self.assertGreaterEqual(
                    tuple(map(int, floor.removeprefix(">=").split("."))), (2, 1, 5)
                )

    def test_quality_check_requires_scoped_rename_support(self) -> None:
        floor = _load_manifest("quality_check")["requires"]["calibrequarry"]
        self.assertGreaterEqual(
            tuple(map(int, floor.removeprefix(">=").split("."))), (4, 21, 0)
        )

    def test_count_pages_requires_working_https_downloads(self) -> None:
        floor = _load_manifest("count_pages")["requires"]["calibrequarry"]
        self.assertGreaterEqual(
            tuple(map(int, floor.removeprefix(">=").split("."))), (5, 31, 1)
        )

    def test_clean_tag_search_consumers_declare_the_engine_floor(self):
        for name in (
            "manage_series",
            "modify_epub",
            "conversion_overrides",
            "count_pages",
            "audit_truncation",
            "library_codes",
            "audit_isbns",
            "audit_cover_aspect",
            "quality_check",
            "resize_cover",
            "tag_mapper",
            "comments_census",
            "content_duplicates",
            "extract_isbn",
            "find_duplicates",
            "verify_formats",
        ):
            with self.subTest(plugin=name):
                floor = _load_manifest(name)["requires"]["cquarry"]
                self.assertGreaterEqual(
                    tuple(map(int, floor.removeprefix(">=").split("."))), (2, 19, 2)
                )

    def test_readme_table_matches_manifest_versions_and_floors(self):
        rows = dict(
            (name, (version, engine, host))
            for name, link, version, engine, host in re.findall(
                r"^\| \[`([^`]+)`\]\(([^)]+)/\) \| (\S+) \| (\S+) \| (\S+) \|",
                (REPO / "README.md").read_text(encoding="utf-8"),
                re.M,
            )
            if name == link
        )
        self.assertEqual(set(rows), set(PLUGIN_DIRS))
        for name in PLUGIN_DIRS:
            manifest = _load_manifest(name)
            requires = manifest["requires"]
            with self.subTest(plugin=name):
                self.assertEqual(
                    rows[name],
                    (
                        manifest["version"],
                        requires["cquarry"],
                        requires["calibrequarry"],
                    ),
                )

    def test_version_floors_are_declared(self) -> None:
        for plugin_dir in PLUGIN_DIRS:
            manifest = _load_manifest(plugin_dir)
            with self.subTest(plugin=plugin_dir):
                requires = manifest["requires"]
                self.assertRegex(requires["cquarry"], FLOOR_RE)
                self.assertRegex(requires["calibrequarry"], FLOOR_RE)

    def test_ports_target_api_v4_with_compatible_host_floor(self) -> None:
        for plugin_dir in PLUGIN_DIRS:
            manifest = _load_manifest(plugin_dir)
            with self.subTest(plugin=plugin_dir):
                self.assertEqual(manifest["api_version"], 4)
                floor = manifest["requires"]["calibrequarry"].removeprefix(">=")
                # The shared report preflight needs 5.13.2 (#227).
                self.assertGreaterEqual(tuple(map(int, floor.split("."))), (5, 13, 2))

    def test_upstream_provenance(self) -> None:
        for plugin_dir in PLUGIN_DIRS:
            manifest = _load_manifest(plugin_dir)
            with self.subTest(plugin=plugin_dir):
                upstream = manifest["upstream"]
                self.assertRegex(upstream["version"], VERSION_RE)
                self.assertIn(upstream["derivation"], DERIVATIONS)
                if upstream["source"] == OWN_SOURCE:
                    # Written here, with no script or port behind it.
                    self.assertEqual(upstream["derivation"], "original")
                    self.assertEqual(upstream["plugin"], plugin_dir)
                    self.assertEqual(upstream["license"], "GPL-3.0-only")
                elif upstream["derivation"] == "original":
                    self.assertEqual(upstream["source"], HOST_SOURCE)
                    self.assertRegex(upstream["plugin"], r"^scripts/\w+\.py$")
                    self.assertEqual(upstream["license"], "MIT")
                    self.assertTrue((REPO / plugin_dir / "LICENSE.source").is_file())
                else:
                    self.assertEqual(upstream["source"], UPSTREAM_SOURCE)
                    self.assertEqual(upstream["plugin"], plugin_dir)
                    self.assertEqual(upstream["license"], "GPL-3.0")

    def test_every_plugin_has_a_provenance_readme(self) -> None:
        for plugin_dir in PLUGIN_DIRS:
            readme = (REPO / plugin_dir / "README.md").read_text(encoding="utf-8")
            with self.subTest(plugin=plugin_dir):
                self.assertIn(_load_manifest(plugin_dir)["upstream"]["source"], readme)
                self.assertIn("GPL-3", readme)

    def test_readmes_leave_version_floors_to_the_plugin_table(self) -> None:
        # The table is checked against the manifests; restated floors drifted.
        for plugin_dir in PLUGIN_DIRS:
            readme = (REPO / plugin_dir / "README.md").read_text(encoding="utf-8")
            with self.subTest(plugin=plugin_dir):
                self.assertNotRegex(
                    readme, r"[Rr]equires\s+(?:CalibreQuarry|cquarry)\s+\d"
                )

    def test_docs_use_no_em_dashes(self) -> None:
        for path in REPO.glob("**/*.md"):
            with self.subTest(path=path.relative_to(REPO)):
                text = path.read_text(encoding="utf-8")
                self.assertNotIn("\u2014", text)
                # The ASCII spaced double hyphen is an em-dash substitute;
                # fenced code blocks are exempt (flag spells live there).
                prose = re.sub(r"```.*?```", "", text, flags=re.S)
                self.assertNotIn(" -- ", prose)

    def test_all_python_sources_free_of_syntax_warnings(self) -> None:
        from tests._harness import find_syntax_warnings

        self.assertEqual(find_syntax_warnings(REPO), [])

    def test_modify_epub_declares_a_dry_run_probe(self) -> None:
        self.assertEqual(
            _load_manifest("modify_epub")["verify"]["probes"],
            ["modify --search id:0 --remove-calibre-bookmarks --format json"],
        )

    def test_patchnotes_has_single_top_heading(self) -> None:
        lines = (REPO / "patchnotes.md").read_text(encoding="utf-8").splitlines()
        h1_lines = [line for line in lines if line.strip() == "# Patchnotes"]
        self.assertEqual(len(h1_lines), 1)


class TestVerbDeclarations(unittest.TestCase):
    """#174: every verb a plugin registers is declared in its manifest."""

    def test_every_plugin_declares_nonempty_verbs(self) -> None:
        for plugin_dir in PLUGIN_DIRS:
            manifest = _load_manifest(plugin_dir)
            with self.subTest(plugin=plugin_dir):
                verbs = manifest.get("verbs")
                self.assertIsInstance(verbs, dict, "declare [verbs] tables (#174)")
                self.assertTrue(verbs, "an empty [verbs] table declares nothing")
                for name, table in verbs.items():
                    self.assertEqual(
                        set(table)
                        <= {
                            "version",
                            "summary",
                            "effects",
                            "scope",
                            "input",
                            "output",
                        },
                        True,
                        f"{plugin_dir} verbs.{name} has unknown keys",
                    )
                    self.assertEqual(
                        set(table["effects"])
                        <= {
                            "library_read",
                            "library_write",
                            "network",
                            "file_write",
                            "config_write",
                        },
                        True,
                        f"{plugin_dir} verbs.{name} has unknown effects",
                    )
                    self.assertIn(table["scope"], ("none", "optional", "required"))

    def test_host_verify_passes_for_every_plugin(self) -> None:
        import importlib.util
        import tempfile

        if importlib.util.find_spec("cquarry_cli") is None:
            self.skipTest("the host stack is not importable")
        from tests._harness import verify

        for plugin_dir in PLUGIN_DIRS:
            with tempfile.TemporaryDirectory() as td:
                report, _manifest, _digest = verify(
                    REPO / plugin_dir, scratch_root=Path(td) / "scratch"
                )
            with self.subTest(plugin=plugin_dir):
                self.assertTrue(report.ok, "\n".join(report.lines))

    def test_every_parser_flag_is_declared(self) -> None:
        import argparse
        import contextlib
        import io
        import os
        import tempfile
        from unittest import mock

        from tests._harness import (
            HOST_AVAILABLE,
            PluginContext,
            build_authentic_scratch,
            load_plugin,
        )

        if not HOST_AVAILABLE:
            self.skipTest("the host stack is not importable")

        class Captured(Exception):
            pass

        def capture(parser, *_args, **_kwargs):
            raise Captured(parser)

        with (
            tempfile.TemporaryDirectory() as td,
            mock.patch.dict(os.environ, {"CQUARRY_PLUGIN_HOME": f"{td}/home"}),
        ):
            library = build_authentic_scratch(Path(td) / "lib")
            for plugin_dir in PLUGIN_DIRS:
                manifest = _load_manifest(plugin_dir)
                with PluginContext(
                    plugin_name=plugin_dir,
                    capabilities=tuple(manifest["capabilities"]),
                    db_path=str(library),
                    dry_run=True,
                    backup_dir=None,
                ) as context:
                    handlers = load_plugin(plugin_dir).register(context)
                    self.assertEqual(set(handlers), set(manifest["verbs"]), plugin_dir)
                    for verb, handler in handlers.items():
                        with (
                            self.subTest(plugin=plugin_dir, verb=verb),
                            mock.patch.object(
                                argparse.ArgumentParser, "parse_args", capture
                            ),
                            contextlib.redirect_stderr(io.StringIO()),
                        ):
                            with self.assertRaises(Captured) as caught:
                                handler(context, [])
                            flags = [
                                {
                                    option.removeprefix("--")
                                    for option in action.option_strings
                                    if option.startswith("--")
                                }
                                or {action.dest}
                                for action in caught.exception.args[0]._actions
                                if action.help != argparse.SUPPRESS
                                and action.dest != "help"
                            ]
                            declared = set(
                                manifest["verbs"][verb]
                                .get("input", {})
                                .get("properties", {})
                            )
                            self.assertEqual(
                                [
                                    sorted(names)
                                    for names in flags
                                    if not names & declared
                                ],
                                [],
                                "parser flags missing from the manifest",
                            )
                            self.assertEqual(
                                declared - set().union(*flags),
                                set(),
                                "manifest flags the parser does not take",
                            )
                            # The schema must also agree with the parser's
                            # own types, choices, and defaults (#208): a
                            # manifest default the parser rejects, or an
                            # action="append" flag declared as a plain
                            # string, sends typed callers wrong.
                            by_flag = {}
                            for action in caught.exception.args[0]._actions:
                                for option in action.option_strings:
                                    if option.startswith("--"):
                                        by_flag[option.removeprefix("--")] = action
                            for name, schema in (
                                manifest["verbs"][verb]
                                .get("input", {})
                                .get("properties", {})
                                .items()
                            ):
                                action = by_flag.get(name)
                                if action is None:
                                    continue
                                with self.subTest(
                                    plugin=plugin_dir,
                                    verb=verb,
                                    flag=name,
                                    check="append-is-array",
                                ):
                                    if (
                                        isinstance(action, argparse._AppendAction)
                                        and schema.get("type") != "array"
                                    ):
                                        self.fail(
                                            "the parser repeats this flag but "
                                            "the manifest declares a plain "
                                            f"{schema.get('type')!r}"
                                        )
                                choices = getattr(action, "choices", None)
                                enums = [schema.get("enum")]
                                items = schema.get("items")
                                if isinstance(items, dict):
                                    enums.append(items.get("enum"))
                                for enum in enums:
                                    if not choices or not enum:
                                        continue
                                    with self.subTest(
                                        plugin=plugin_dir,
                                        verb=verb,
                                        flag=name,
                                        check="enum-matches-choices",
                                    ):
                                        self.assertEqual(sorted(enum), sorted(choices))
                                default = schema.get("default")
                                if choices is not None and default is not None:
                                    with self.subTest(
                                        plugin=plugin_dir,
                                        verb=verb,
                                        flag=name,
                                        check="default-accepted",
                                    ):
                                        # An array default repeats the flag, so
                                        # its elements must each be a choice.
                                        values = (
                                            default
                                            if isinstance(default, list)
                                            else [default]
                                        )
                                        for value in values:
                                            self.assertIn(value, choices)


if __name__ == "__main__":
    unittest.main()
