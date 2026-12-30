import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "python"))

from retrolarium_core import formatting  # noqa: E402

_REAL_RUN = subprocess.run


def _repository(files: dict[str, bytes]) -> Path:
    directory = tempfile.mkdtemp()
    repo = Path(directory)
    for name, data in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_bytes(data)
    _REAL_RUN(["git", "init", "-q", str(repo)], check=True)
    _REAL_RUN(["git", "-C", str(repo), "add", "-A"], check=True)
    return repo


def _fake_ruff(command, *args, **kwargs):
    """ruff format on stdin: refuses a syntax error, spaces an assignment."""
    if command[0] != "ruff":
        return _REAL_RUN(command, *args, **kwargs)
    text = kwargs["input"].decode("utf-8")
    if "def (" in text:
        raise subprocess.CalledProcessError(2, command, output=b"", stderr=b"error: Failed to parse at 1:5")
    return subprocess.CompletedProcess(command, 0, stdout=text.replace("x=1", "x = 1").encode("utf-8"), stderr=b"")


class MarkdownEndingsTests(unittest.TestCase):
    def test_explicit_and_preserved_crlf(self):
        for ending in ("keep", "crlf", "lf"):
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                (root / ".mdformat.toml").write_text(f'end_of_line = "{ending}"')
                path = root / "README.md"
                path.write_bytes(b"# Sample\r\n")
                renderer = SimpleNamespace(text=lambda text, **kwargs: text.replace("\r\n", "\n"))
                with mock.patch.dict(sys.modules, {"mdformat": renderer}):
                    changed, errors = formatting._markdown(root, ["README.md"], False, True)
                self.assertEqual(errors, [])
                self.assertEqual(path.read_bytes(), b"# Sample\n" if ending == "lf" else b"# Sample\r\n")


class FilesForTests(unittest.TestCase):
    def test_subdirectory_uses_root_configuration_and_ignores(self):
        with tempfile.TemporaryDirectory() as work:
            repo = Path(work)
            (repo / "src").mkdir()
            (repo / "src/main.py").write_bytes(b"x=1\n")
            (repo / "ignored.py").write_bytes(b"x=1\n")
            (repo / ".formatignore").write_bytes(b"ignored.py\n")
            (repo / "ruff.toml").write_bytes(b"line-length = 100\n")
            _REAL_RUN(["git", "init", "-q", str(repo)], check=True)
            _REAL_RUN(["git", "-C", str(repo), "add", "-A"], check=True)
            with (
                mock.patch.object(formatting.shutil, "which", return_value="ruff"),
                mock.patch.object(formatting.subprocess, "run", side_effect=_fake_ruff),
            ):
                found = formatting.results(repo / "src", check=True)
            self.assertIn(formatting.Result("Python", 1, ("src/main.py",)), found)
            self.assertEqual(next(r for r in found if r.language == "Python").files, 1)

    def test_explicit_project_files_need_no_index_and_respect_ignores(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / ".formatignore").write_bytes(b"old.py\n")
            names = ["main.py", "old.py", "third_party/tool.py"]
            (root / "third_party").mkdir()
            for name in [*names, "other.py"]:
                (root / name).write_bytes(b"x=1\n")
            with (
                mock.patch.object(formatting, "_git_files", side_effect=AssertionError("unexpected Git lookup")),
                mock.patch.object(formatting.shutil, "which", return_value="ruff"),
                mock.patch.object(formatting.subprocess, "run", side_effect=_fake_ruff),
            ):
                self.assertEqual(formatting.results(root, candidates=[]), [])
                found = formatting.results(root, check=True, candidates=names)
                self.assertEqual(found, [formatting.Result("Python", 1, ("main.py",))])
                self.assertEqual((root / "main.py").read_bytes(), b"x=1\n")
                self.assertEqual(formatting.run(root, out=io.StringIO(), candidates=names), 0)
            self.assertEqual((root / "main.py").read_bytes(), b"x = 1\n")
            for name in [*names[1:], "other.py"]:
                self.assertEqual((root / name).read_bytes(), b"x=1\n")

    def test_third_party_trees_and_formatignore_paths_are_left_alone(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            for name in (
                "a.py",
                "third_party/b.py",
                "tools/third_party/c.py",
                "archive/d.py",
                "games/e.md",
                "games/f.py",
                "config/records.json",
                "config/kept.json",
            ):
                (repo / name).parent.mkdir(parents=True, exist_ok=True)
                (repo / name).write_text("x = 1\n", encoding="utf-8")
            (repo / ".formatignore").write_text(
                "# frozen\narchive/\ngames/*.py\nconfig/records.json\n", encoding="utf-8"
            )
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)

            self.assertEqual(["a.py"], formatting.files_for(repo, ("*.py",)))
            self.assertEqual(["games/e.md"], formatting.files_for(repo, ("*.md",)))
            self.assertEqual(["config/kept.json"], formatting.files_for(repo, ("*.json",)))


class FormatterFailureTests(unittest.TestCase):
    def test_git_failure_is_reported(self):
        with tempfile.TemporaryDirectory() as work:
            self.assertNotEqual(formatting.run(Path(work) / "missing", check=True), 0)

    def test_prettier_requires_a_list_for_exit_one(self) -> None:
        failed = subprocess.CompletedProcess([], 1, "", "Node failed")
        with mock.patch.object(formatting, "_call", return_value=failed):
            self.assertEqual(([], ["a.json: Node failed"]), formatting._json(Path("."), ["a.json"], False, True))

    def test_numeric_java_versions_and_pwsh(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / "Retrolarium" / "formatters"
            folder.mkdir(parents=True)
            for version in ("1.9", "1.28.0"):
                (folder / f"google-java-format-{version}-all-deps.jar").touch()
            with mock.patch.dict(formatting.os.environ, {"LOCALAPPDATA": directory, "RETROLARIUM_JAVA_FORMAT": ""}):
                self.assertEqual(formatting.java_format_jar().name, "google-java-format-1.28.0-all-deps.jar")
        with mock.patch.object(shutil, "which", side_effect=lambda name: "/bin/pwsh" if name == "pwsh" else None):
            self.assertEqual(formatting._powershell_executable(), "/bin/pwsh")

    def test_powershell_keeps_the_input_encoding_and_line_endings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            line = 'Write-Output "Готово"'
            for bom, newline in (("", "\n"), ("\ufeff", "\r\n")):
                script = root / "example.ps1"
                original = (bom + line + newline).encode()
                script.write_bytes(original)

                def call(command, repo):
                    (Path(command[-1]) / "0.ps1.out").write_bytes((line + "\r\n").encode())
                    return subprocess.CompletedProcess(command, 0)

                with mock.patch.object(formatting, "_call", call):
                    self.assertEqual(([], []), formatting._powershell(root, [script.name], False, False))
                    self.assertEqual(script.read_bytes(), original)
                    script.write_bytes(original.replace(b"Output ", b"Output   "))
                    self.assertEqual(([script.name], []), formatting._powershell(root, [script.name], False, False))
                    self.assertEqual(script.read_bytes(), original)

    def test_one_powershell_error_keeps_other_results(self) -> None:
        def call(command, repo):
            folder = Path(command[-1])
            (folder / "0.ps1.err").write_text("syntax error", encoding="utf-8")
            (folder / "1.ps1.out").write_bytes(b"Write-Output 1\n")
            return subprocess.CompletedProcess(command, 0)

        with tempfile.TemporaryDirectory() as directory, mock.patch.object(formatting, "_call", call):
            root = Path(directory)
            (root / "bad.ps1").write_bytes(b"(")
            (root / "good.ps1").write_bytes(b"Write-Output    1\n")
            changed, errors = formatting._powershell(root, ["bad.ps1", "good.ps1"], False, False)
            self.assertEqual(changed, ["good.ps1"])
            self.assertEqual(errors, ["bad.ps1: syntax error"])
            self.assertEqual((root / "bad.ps1").read_bytes(), b"(")

    def test_incomplete_powershell_batch_does_not_replace_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "a.ps1"
            path.write_bytes(b"Write-Output 1")
            with mock.patch.object(formatting, "_call", return_value=subprocess.CompletedProcess([], 0)):
                changed, errors = formatting._powershell(root, [path.name], False, False)
            self.assertFalse(changed)
            self.assertTrue(errors)
            self.assertEqual(b"Write-Output 1", path.read_bytes())

    def test_bad_input_does_not_hide_the_other_file(self) -> None:
        written = []

        def call(command, repo):
            if "./bad" in command:
                return subprocess.CompletedProcess(command, 2, "", "syntax error")
            if "-w" in command:
                written.append(command[-1])
            return subprocess.CompletedProcess(command, 0, "" if written else "./good", "")

        with mock.patch.object(formatting, "_call", call):
            changed, errors = formatting._shell(Path("."), ["bad", "good"], False, True)
        self.assertEqual(changed, ["good"])
        self.assertEqual(written, ["./good"])
        self.assertEqual(errors, ["bad: syntax error"])

    def test_a_refused_or_undecodable_file_is_an_error_of_its_own(self) -> None:
        repo = _repository(
            {
                "good.py": b"x=1\n",
                "bad.py": b"def (:\n",
                "latin.py": b"x = '\xff'\n",
                "settings.toml": b"a = 1\n",
            }
        )
        self.addCleanup(shutil.rmtree, repo, True)
        which = lambda program: program if program == "ruff" else None  # noqa: E731
        with mock.patch.object(formatting.shutil, "which", which), mock.patch.object(subprocess, "run", _fake_ruff):
            found = {result.language: result for result in formatting.results(repo, check=True)}
        python = found["Python"]
        self.assertEqual(("good.py",), python.changed)
        self.assertIn("bad.py: error: Failed to parse", python.error)
        self.assertIn("latin.py: not UTF-8", python.error)
        # The languages after the failing one still ran.
        self.assertEqual("npm install -g @taplo/cli", found["TOML"].missing)


class ExcludedFormatterTests(unittest.TestCase):
    def test_excluded_powershell_never_probes_or_starts_the_interpreter(self) -> None:
        repo = _repository({"script.ps1": b"Write-Output test\n"})
        self.addCleanup(shutil.rmtree, repo, True)

        def which(program):
            if program.lower() in ("powershell", "pwsh"):
                self.fail("excluded PowerShell formatter probed the interpreter")
            return None

        with mock.patch.object(formatting.shutil, "which", which):
            self.assertEqual([], formatting.results(repo, check=True, exclude=("PowerShell",)))


class OperandTests(unittest.TestCase):
    def test_a_file_named_like_an_option_is_passed_as_a_file(self) -> None:
        calls = []

        def call(command, repo):
            calls.append(command)
            listed = "./-x.json\n" if "--list-different" in command else ""
            return subprocess.CompletedProcess(command, 1 if listed else 0, stdout=listed, stderr="")

        with mock.patch.object(formatting, "_call", call), mock.patch.object(formatting.shutil, "which", str):
            changed, errors = formatting._json(Path("."), ["-x.json", "a.json"], True, True)
            self.assertEqual((["-x.json"], []), (changed, errors))
            self.assertEqual(["./-x.json", "./a.json"], calls[0][-2:])
            calls.clear()
            formatting._shell(Path("."), ["-y.sh"], True, True)
            self.assertEqual("./-y.sh", calls[0][-1])


if __name__ == "__main__":
    unittest.main()
