"""Explicit selection of tests requiring data or programs outside a checkout."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from fnmatch import fnmatchcase
import json
from pathlib import Path
import unittest


@dataclass(frozen=True)
class IntegrationGroup:
    description: str
    tests: tuple[str, ...]
    platform_skips: tuple[str, ...] = ()

    def matches(self, name: str) -> bool:
        return any(fnmatchcase(name, pattern) for pattern in self.tests)


def load_integrations(root: Path) -> dict[str, IntegrationGroup]:
    path = root / "tests/integrations.json"
    if not path.is_file():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"integration manifest must be an object: {path}")
    if value.get("schema") != "retrolarium.test-integrations" or value.get("schema_version") != 1:
        raise ValueError(f"unsupported integration manifest: {path}")
    groups = value.get("groups")
    if not isinstance(groups, dict):
        raise ValueError("integration groups must be an object")
    result = {}
    for name, group in groups.items():
        if not isinstance(name, str) or not name or not isinstance(group, dict):
            raise ValueError("integration groups need names and definitions")
        description = group.get("description")
        tests = group.get("tests")
        skips = group.get("platform_skips", [])
        if not isinstance(description, str) or not description.strip():
            raise ValueError(f"integration group {name} has no description")
        if not isinstance(tests, list) or not tests or any(not isinstance(item, str) or not item for item in tests):
            raise ValueError(f"integration group {name} needs nonempty test patterns")
        if not isinstance(skips, list) or any(not isinstance(item, str) for item in skips):
            raise ValueError(f"integration group {name} has invalid platform skip reasons")
        result[name] = IntegrationGroup(description, tuple(tests), tuple(skips))
    return result


def flatten(suite: unittest.TestSuite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from flatten(test)
        else:
            yield test


class SelectionLoader(unittest.TestLoader):
    """Avoid importing modules declared entirely external in a regular run."""

    def __init__(self, groups: dict[str, IntegrationGroup], integration: bool, names: tuple[str, ...] = ()):
        super().__init__()
        self.groups = groups
        self.integration = integration
        self.selected = [groups[name] for name in names] if names else list(groups.values())
        self.external_modules = 0

    def _find_test_path(self, full_path, pattern):
        if full_path.endswith(".py"):
            name = self._get_name_from_path(full_path)
            if self.integration:
                wanted = any(
                    group.matches(identifier)
                    for identifier in test_identifiers(Path(full_path), name)
                    for group in self.selected
                )
            else:
                wanted = not any(name + ".*" in group.tests for group in self.groups.values())
            if not wanted:
                self.external_modules += 1
                return None, False
        return super()._find_test_path(full_path, pattern)


def select_tests(suite, groups: dict[str, IntegrationGroup], integration: bool, names: tuple[str, ...] = ()):
    unknown = set(names) - groups.keys()
    if unknown:
        raise ValueError("unknown integration groups: " + ", ".join(sorted(unknown)))
    selected_groups = [groups[name] for name in names] if names else list(groups.values())
    selected = []
    deselected = 0
    for test in flatten(suite):
        external = any(group.matches(test.id()) for group in groups.values())
        wanted = any(group.matches(test.id()) for group in selected_groups) if integration else not external
        # A broken import remains a failure, even when it cannot supply a test ID.
        if isinstance(test, unittest.loader._FailedTest) or wanted:
            selected.append(test)
        else:
            deselected += 1
    return unittest.TestSuite(selected), deselected


def incomplete_integrations(result, groups: dict[str, IntegrationGroup], names: tuple[str, ...] = ()) -> list[str]:
    selected = [groups[name] for name in names] if names else list(groups.values())
    allowed = {reason for group in selected for reason in group.platform_skips}
    return [f"{test.id()}: {reason}" for test, reason in result.skipped if reason not in allowed]


def test_identifiers(path: Path, module: str) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    return [
        module + "." + node.name + "." + item.name
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        for item in node.body
        if isinstance(item, ast.FunctionDef) and item.name.startswith("test")
    ]


def validate_patterns(root: Path, start: str, groups: dict[str, IntegrationGroup]) -> None:
    """Detect stale declarations without importing any test module or private input."""
    if not groups:
        return
    folder = root / start
    identifiers = []
    for path in folder.rglob("test*.py"):
        module = ".".join(path.relative_to(folder).with_suffix("").parts)
        identifiers.extend(test_identifiers(path, module))
    for name, group in groups.items():
        for pattern in group.tests:
            if not any(fnmatchcase(test, pattern) for test in identifiers):
                raise ValueError(f"integration group {name} has a stale test pattern: {pattern}")
