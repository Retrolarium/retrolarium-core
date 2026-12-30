"""Selection and subprocess checks use generated tests and temporary data only."""

import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest import mock

from retrolarium_core import testing
from retrolarium_core.test_selection import IntegrationGroup, load_integrations, validate_patterns


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / "tests").mkdir()
        (self.root / "tests/test_probe.py").write_text(
            "import unittest\nclass Probe(unittest.TestCase):\n"
            "    def test_unit(self): pass\n"
            "    @unittest.skip('missing local game')\n"
            "    def test_external(self): pass\n",
            encoding="utf-8",
        )
        (self.root / "tests/integrations.json").write_text(
            json.dumps(
                {
                    "schema": "retrolarium.test-integrations",
                    "schema_version": 1,
                    "groups": {"games": {"description": "local input", "tests": ["test_probe.Probe.test_external"]}},
                }
            ),
            encoding="utf-8",
        )

    def run_worker(self, integration=False, groups=()):
        command = [
            sys.executable,
            "-I",
            "-B",
            str(Path(testing.__file__)),
            "--worker",
            str(self.root),
            "tests",
            "test*.py",
            "",
            json.dumps({"integration": integration, "groups": groups}),
        ]
        return subprocess.run(command, capture_output=True, text=True, timeout=30)

    def test_default_and_explicit_runs_are_disjoint_and_missing_input_fails(self):
        unit = self.run_worker()
        self.assertEqual(unit.returncode, 0, unit.stdout + unit.stderr)
        self.assertIn("1 selected, 1 cases", unit.stdout)
        self.assertNotIn("skipped", unit.stderr)
        integration = self.run_worker(True, ("games",))
        self.assertEqual(integration.returncode, 1, integration.stdout + integration.stderr)
        self.assertIn("missing local game", integration.stderr)
        self.assertIn("INCOMPLETE integration", integration.stderr)

    def test_whole_external_module_is_not_imported_by_default(self):
        (self.root / "tests/test_external.py").write_text("raise RuntimeError('external import')\n", encoding="utf-8")
        path = self.root / "tests/integrations.json"
        data = json.loads(path.read_text())
        data["groups"]["games"]["tests"].append("test_external.External.test_data")
        # An import-time exception is not allowed to masquerade as an external
        # fixture: declared identifiers are validated statically first.
        path.write_text(json.dumps(data))
        result = self.run_worker()
        self.assertEqual(result.returncode, 1)
        self.assertIn("stale test pattern", result.stderr)
        (self.root / "tests/test_external.py").write_text(
            "raise RuntimeError('external import')\nclass External:\n    def test_data(self): pass\n", encoding="utf-8"
        )
        data["groups"]["games"]["tests"][-1] = "test_external.*"
        path.write_text(json.dumps(data))
        self.assertEqual(self.run_worker().returncode, 0)
        self.assertEqual(self.run_worker(True).returncode, 1)

    def test_an_explicit_group_does_not_import_another_groups_module(self):
        module = self.root / "tests/test_unrelated.py"
        module.write_text(
            "raise RuntimeError('unrelated external module')\nclass External:\n    def test_data(self): pass\n",
            encoding="utf-8",
        )
        path = self.root / "tests/integrations.json"
        data = json.loads(path.read_text())
        data["groups"]["other"] = {"description": "another input", "tests": ["test_unrelated.*"]}
        path.write_text(json.dumps(data))
        probe = self.root / "tests/test_probe.py"
        probe.write_text(probe.read_text().replace("    @unittest.skip('missing local game')\n", ""))
        result = self.run_worker(True, ("games",))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("unrelated external module", result.stderr)
        self.assertEqual(self.run_worker(True, ("other",)).returncode, 1)

    def test_unknown_and_empty_selections_fail(self):
        result = self.run_worker(True, ("unknown",))
        self.assertEqual(result.returncode, 1)
        self.assertIn("unknown integration groups", result.stderr)
        (self.root / "tests/integrations.json").unlink()
        result = self.run_worker(True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("no Python tests discovered", result.stderr)

    def test_patterns_are_validated_without_loading_tests(self):
        groups = load_integrations(self.root)
        validate_patterns(self.root, "tests", groups)
        groups["stale"] = IntegrationGroup("stale", ("not_a_test.*",))
        with self.assertRaisesRegex(ValueError, "stale test pattern"):
            validate_patterns(self.root, "tests", groups)

    def test_native_games_are_opt_in_and_explicit_missing_inputs_fail(self):
        manifest = self.root / "tests.json"
        manifest.write_text(
            json.dumps([{"name": "external", "program": sys.executable, "arguments": ["games:missing.rlj"]}])
        )
        with mock.patch.object(testing, "_command", side_effect=AssertionError("unexpected execution")):
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(testing.native_tests(self.root, self.root, manifest, self.root, {}, 1), 1)
                self.assertEqual(
                    testing.native_tests(self.root, self.root, manifest, self.root, {}, 1, external_games=True), 1
                )

        manifest.write_text(json.dumps([{"name": "ordinary", "program": sys.executable, "arguments": []}]))
        with (
            mock.patch.object(testing, "_command", return_value=0),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(testing.native_tests(self.root, self.root, manifest, self.root, {}, 1), 0)
            self.assertEqual(
                testing.native_tests(self.root, self.root, manifest, self.root, {}, 1, external_games=True), 1
            )

    def test_ambient_sibling_game_checkout_is_not_discovered(self):
        (self.root / "retrolariumlab").mkdir()
        child = self.root / "checkout"
        child.mkdir()
        self.assertEqual(testing.game_sources(child, None, {}), child / "game-repositories-not-found")
