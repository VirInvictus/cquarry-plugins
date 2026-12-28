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
                self.assertGreaterEqual(tuple(map(int, floor.split("."))), (3, 101, 0))

    def test_upstream_provenance(self) -> None:
        for plugin_dir in PLUGIN_DIRS:
            manifest = _load_manifest(plugin_dir)
            with self.subTest(plugin=plugin_dir):
                upstream = manifest["upstream"]
                self.assertRegex(upstream["version"], VERSION_RE)
                self.assertIn(upstream["derivation"], DERIVATIONS)
                if upstream["derivation"] == "original":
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


if __name__ == "__main__":
    unittest.main()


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
