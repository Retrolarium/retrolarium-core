"""Stable host names for bundled binaries."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "python"))

from retrolarium_core.host import normalize_host


class HostTests(unittest.TestCase):
    def test_python_names_map_to_stable_identifiers(self) -> None:
        cases = {
            ("Windows", "AMD64"): "windows-x86_64",
            ("Linux", "x86_64"): "linux-x86_64",
            ("Linux", "aarch64"): "linux-aarch64",
            ("Darwin", "arm64"): "macos-aarch64",
            ("Windows", "x86"): "windows-x86",
            ("Linux", "i686"): "linux-x86",
            ("FreeBSD", "amd64"): "freebsd-x86_64",
        }
        for (system, machine), expected in cases.items():
            self.assertEqual(expected, normalize_host(system, machine), (system, machine))

    def test_default_windows_host_matches_interpreter_bitness(self) -> None:
        with (
            mock.patch("retrolarium_core.host.platform.system", return_value="Windows"),
            mock.patch("retrolarium_core.host.platform.machine", return_value="AMD64"),
        ):
            with mock.patch("retrolarium_core.host.struct.calcsize", return_value=4):
                self.assertEqual(normalize_host(), "windows-x86")
                self.assertEqual(normalize_host("Windows", "AMD64"), "windows-x86_64")
            with mock.patch("retrolarium_core.host.struct.calcsize", return_value=8):
                self.assertEqual(normalize_host(), "windows-x86_64")

    def test_unknown_names_pass_through_in_lower_case(self) -> None:
        self.assertEqual("haiku-riscv64", normalize_host("Haiku", "RISCV64"))

    def test_the_running_host_has_a_name(self) -> None:
        self.assertRegex(normalize_host(), r"^[a-z0-9_]+-[a-z0-9_]+$")


if __name__ == "__main__":
    unittest.main()
