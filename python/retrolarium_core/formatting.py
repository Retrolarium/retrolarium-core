"""The code formatters shared by Retrolarium's repositories and the game
repositories.

`run` formats (or with check, only checks) the files Git tracks, each language
with its usual formatter:

| Files | Formatter | Default settings |
| --- | --- | --- |
| `*.md` | mdformat with mdformat-gfm | wrap 80, numbered lists |
| `*.py` | ruff format | `format_defaults/ruff.toml` |
| `*.c`, `*.cpp`, `*.h`, `*.hpp` | clang-format | `format_defaults/clang-format.yaml` |
| `*.lua` | StyLua | `format_defaults/stylua.toml` |
| `*.ps1`, `*.psm1`, `*.psd1` | PSScriptAnalyzer's Invoke-Formatter | `format_defaults/PSScriptAnalyzerSettings.psd1` |
| `*.json` | Prettier | `format_defaults/prettier.json` |
| `*.toml`, `*.rlj` | Taplo | `format_defaults/taplo.toml` |
| `*.java` | google-java-format | AOSP style (four spaces) |
| `*.sh` | shfmt | four spaces |

A repository's own configuration (`.mdformat.toml`, `ruff.toml` or
`pyproject.toml`, `.clang-format`, `stylua.toml`, `PSScriptAnalyzerSettings.psd1`,
`.prettierrc.json`, `.taplo.toml`) replaces the default. Trees named
`third_party` and the paths listed in a `.formatignore` at the repository root
(one Git pathspec glob or folder a line, `#` comments) are left alone.

A formatter that is not installed is reported in capitals and skipped, so a
missing tool never blocks a commit; `missing_tools` names them. A file the
formatter refuses (a syntax error) or that is not UTF-8 is reported with its
name as an error, and the other files and languages are still formatted. The tools come
from pip (mdformat, mdformat-gfm, ruff, clang-format, shfmt-py), npm
(prettier, @taplo/cli, @johnnymorganz/stylua-bin), the PowerShell Gallery
(PSScriptAnalyzer) and google-java-format's release jar, found through
RETROLARIUM_JAVA_FORMAT or in %LOCALAPPDATA%/Retrolarium/formatters.

    python -m retrolarium_core.formatting [REPO] [--check]
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import fnmatch
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Callable

DEFAULTS = Path(__file__).resolve().parent / "format_defaults"
# Command lines stay below Windows' 32 767-character limit.
BATCH = 100


@dataclass(frozen=True)
class Language:
    name: str
    patterns: tuple[str, ...]
    configs: tuple[str, ...]
    # (repo, files, check, own config) -> (changed files, errors)
    run: Callable[[Path, list[str], bool, bool], tuple[list[str], list[str]]]
    missing: Callable[[], str | None]


def _git_files(repo: Path) -> list[str]:
    """List tracked files or report why Git could not enumerate them."""
    listed = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"], capture_output=True)
    if listed.returncode:
        raise OSError(listed.stderr.decode("utf-8", "replace").strip() or "git ls-files failed")
    return [os.fsdecode(raw) for raw in listed.stdout.split(b"\0") if raw]


def _ignored(repo: Path) -> list[str]:
    patterns = ["third_party/*", "*/third_party/*"]
    ignore = repo / ".formatignore"
    if ignore.is_file():
        for line in ignore.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if any(c in line for c in "*?["):
                patterns.append(line)
            else:
                # A plain path names a file, or a folder and everything in it.
                patterns += [line.rstrip("/"), line.rstrip("/") + "/*"]
    return patterns


def files_for(repo: Path, patterns: tuple[str, ...], tracked: list[str] | None = None) -> list[str]:
    """The tracked files matching one of the patterns, minus the ignored ones."""
    ignored = _ignored(repo)
    chosen = []
    for name in _git_files(repo) if tracked is None else tracked:
        base = name.rsplit("/", 1)[-1]
        if not any(fnmatch.fnmatch(base, pattern) for pattern in patterns):
            continue
        if any(fnmatch.fnmatch(name, pattern) for pattern in ignored):
            continue
        if not (repo / name).is_symlink() and (repo / name).is_file():
            chosen.append(name)
    return chosen


def _has(repo: Path, names: tuple[str, ...]) -> bool:
    return any((repo / name).is_file() for name in names)


def _batches(files: list[str]):
    for start in range(0, len(files), BATCH):
        yield files[start : start + BATCH]


def _operands(files: list[str]) -> list[str]:
    """File names for a formatter's command line, each as ./name: a file
    named -x.json is then a file, never an option, whatever the tool's own
    option parser makes of `--`."""
    return [f"./{name}" for name in files]


def _listed(output: str) -> list[str]:
    """The repository names in a formatter's file list, ./ removed."""
    names = (line.strip().replace(os.sep, "/") for line in output.splitlines())
    return [name.removeprefix("./") for name in names if name]


def _call(command: list[str], repo: Path) -> subprocess.CompletedProcess:
    return subprocess.run(command, cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")


def _failure(error: subprocess.CalledProcessError) -> str:
    """What a formatter said when it refused a file."""
    output = error.stderr or error.stdout or b""
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")
    return output.strip() or f"the formatter exited with code {error.returncode}"


def _changed_by_compare(
    repo: Path, files: list[str], format_text: Callable[[str, str], str], check: bool
) -> tuple[list[str], list[str]]:
    """Format each file through a text function; write it, or only list it.
    A formatter whose second pass still changes its own output (StyLua does
    on some calls) runs until the text is stable, up to three passes. A file
    that cannot be formatted is an error of its own; the rest go on."""
    changed = []
    errors = []
    for name in files:
        path = repo / name
        try:
            original = path.read_bytes().decode("utf-8")
            formatted = format_text(name, original)
            for _ in range(2):
                again = format_text(name, formatted)
                if again == formatted:
                    break
                formatted = again
        except UnicodeDecodeError as error:
            errors.append(f"{name}: not UTF-8 ({error.reason} at byte {error.start})")
            continue
        except ValueError as error:
            errors.append(f"{name}: {error}")
            continue
        except subprocess.CalledProcessError as error:
            errors.append(f"{name}: {_failure(error)}")
            continue
        if formatted != original:
            changed.append(name)
            if not check:
                path.write_bytes(formatted.encode("utf-8"))
    return changed, errors


# --- the tools ---------------------------------------------------------------


def _markdown_missing() -> str | None:
    try:
        from mdformat.plugins import PARSER_EXTENSIONS

        if {"gfm", "tables"}.issubset(PARSER_EXTENSIONS):
            return None
    except ImportError:
        pass
    return "pip install mdformat mdformat-gfm mdformat-tables"


def _program_missing(program: str, install: str) -> Callable[[], str | None]:
    return lambda: None if shutil.which(program) else install


def _markdown(repo: Path, files: list[str], check: bool, own: bool) -> tuple[list[str], list[str]]:
    import mdformat
    import tomllib

    options = {"wrap": 80, "number": True}
    if own:
        try:
            options = tomllib.loads((repo / ".mdformat.toml").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return [], [f".mdformat.toml: {exc}"]

    def render(name: str, text: str) -> str:
        try:
            formatted = mdformat.text(text, options=options, extensions={"gfm", "tables"})
            ending = options.get("end_of_line", "lf")
            if ending == "crlf" or (ending == "keep" and "\r\n" in text):
                formatted = formatted.replace("\n", "\r\n")
            return formatted
        except Exception as exc:
            # Third-party extensions do not share an exception hierarchy.
            raise ValueError(f"mdformat: {exc}") from exc

    return _changed_by_compare(repo, files, render, check)


def _python(repo: Path, files: list[str], check: bool, own: bool) -> tuple[list[str], list[str]]:
    options = [] if own else ["--config", str(DEFAULTS / "ruff.toml")]
    ruff = shutil.which("ruff")

    def format_text(name: str, text: str) -> str:
        result = subprocess.run(
            [ruff, "format", *options, "--stdin-filename", name, "-"],
            input=text.encode("utf-8"),
            capture_output=True,
            cwd=repo,
            check=True,
        )
        return result.stdout.decode("utf-8")

    return _changed_by_compare(repo, files, format_text, check)


def _clang(repo: Path, files: list[str], check: bool, own: bool) -> tuple[list[str], list[str]]:
    style = "file" if own else f"file:{DEFAULTS / 'clang-format.yaml'}"
    program = shutil.which("clang-format")

    def format_text(name: str, text: str) -> str:
        result = subprocess.run(
            [program, f"--style={style}", f"--assume-filename={name}"],
            input=text.encode("utf-8"),
            capture_output=True,
            cwd=repo,
            check=True,
        )
        return result.stdout.decode("utf-8")

    return _changed_by_compare(repo, files, format_text, check)


def _lua(repo: Path, files: list[str], check: bool, own: bool) -> tuple[list[str], list[str]]:
    options = [] if own else ["--config-path", str(DEFAULTS / "stylua.toml")]
    stylua = shutil.which("stylua")

    def format_text(name: str, text: str) -> str:
        result = subprocess.run(
            [stylua, *options, "--stdin-filepath", name, "-"],
            input=text.encode("utf-8"),
            capture_output=True,
            cwd=repo,
            check=True,
        )
        return result.stdout.decode("utf-8")

    return _changed_by_compare(repo, files, format_text, check)


def _powershell_executable() -> str | None:
    return shutil.which("powershell") or shutil.which("pwsh")


def _powershell(repo: Path, files: list[str], check: bool, own: bool) -> tuple[list[str], list[str]]:
    settings = repo / "PSScriptAnalyzerSettings.psd1" if own else DEFAULTS / "PSScriptAnalyzerSettings.psd1"
    script = (
        "param([string]$Settings, [string]$Folder)\n"
        "$ErrorActionPreference = 'Stop'\n"
        "Import-Module PSScriptAnalyzer\n"
        "$issues = $null\n"
        "$null = [Management.Automation.Language.Parser]::ParseFile($Settings, [ref]$null, [ref]$issues)\n"
        "if ($issues) { throw $issues[0].Message }\n"
        "Get-ChildItem -LiteralPath $Folder -File -Filter '*.ps1' | ForEach-Object {\n"
        "  $path = $_.FullName\n"
        "  try {\n"
        "    $text = [IO.File]::ReadAllText($path)\n"
        "    $out = $text\n"
        "    if ($text.Length) {\n"
        "      $out = Invoke-Formatter -ScriptDefinition $text -Settings $Settings\n"
        "      if ([string]::IsNullOrWhiteSpace($out) -and $text.Trim().Length) { throw 'Empty formatter output' }\n"
        "    }\n"
        "    [IO.File]::WriteAllText($path + '.out', $out, (New-Object Text.UTF8Encoding $false))\n"
        "  } catch {\n"
        "    [IO.File]::WriteAllText($path + '.err', $_.Exception.Message)\n"
        "  }\n"
        "}\n"
    )
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        (folder / "format.ps1").write_text(script, encoding="utf-8")
        work = folder / "files"
        work.mkdir()
        for index, name in enumerate(files):
            (work / f"{index}.ps1").write_bytes((repo / name).read_bytes())
        result = _call(
            [
                _powershell_executable(),
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(folder / "format.ps1"),
                "-Settings",
                str(settings),
                "-Folder",
                str(work),
            ],
            repo,
        )
        if result.returncode:
            return [], [result.stderr.strip() or result.stdout.strip()]
        formatted = {}
        errors = []
        for index, name in enumerate(files):
            output = work / f"{index}.ps1.out"
            error = work / f"{index}.ps1.err"
            if error.is_file() or not output.is_file():
                detail = error.read_text(encoding="utf-8") if error.is_file() else "missing PowerShell formatter output"
                errors.append(f"{name}: {detail}")
                continue
            # Invoke-Formatter emits host line endings without a BOM. Keep
            # the input convention, including the marker Windows PowerShell
            # needs to recognise UTF-8 scripts on legacy code pages.
            source = (work / f"{index}.ps1").read_bytes()
            text = output.read_bytes().decode("utf-8-sig").replace("\r\n", "\n")
            if b"\r\n" in source:
                text = text.replace("\n", "\r\n")
            formatted[name] = ("\ufeff" if source.startswith(b"\xef\xbb\xbf") else "") + text
    changed, failures = _changed_by_compare(repo, list(formatted), lambda name, text: formatted[name], check)
    return changed, errors + failures


def _format_batches(
    repo: Path, files: list[str], check: bool, probe: list[str], write: list[str], *, allowed=(0,), passes: int = 1
) -> tuple[list[str], list[str]]:
    """Split rejected batches so a syntax error cannot hide other files."""
    changed: list[str] = []
    errors: list[str] = []

    def failed(result: subprocess.CompletedProcess) -> bool:
        # Prettier also exits with 1 on startup failure, without listing files.
        return result.returncode not in allowed or (result.returncode != 0 and not _listed(result.stdout))

    def visit(batch: list[str]) -> None:
        result = _call([*probe, *_operands(batch)], repo)
        if failed(result):
            if len(batch) > 1:
                mid = len(batch) // 2
                visit(batch[:mid])
                visit(batch[mid:])
            else:
                errors.append(f"{batch[0]}: {result.stderr.strip() or 'formatter failed'}")
            return
        stale = _listed(result.stdout)
        if check:
            changed.extend(stale)
            return
        for _ in range(passes):
            if not stale:
                return
            result = _call([*write, *_operands(stale)], repo)
            if result.returncode:
                errors.append(result.stderr.strip() or f"failed to format {stale[0]}")
                return
            result = _call([*probe, *_operands(stale)], repo)
            if failed(result):
                errors.append(result.stderr.strip() or f"failed to verify {stale[0]}")
                return
            remaining = _listed(result.stdout)
            changed.extend(name for name in stale if name not in remaining)
            stale = remaining
        if stale:
            errors.append(f"formatter did not converge: {', '.join(stale)}")

    for batch in _batches(files):
        visit(batch)
    return changed, errors


def _json(repo: Path, files: list[str], check: bool, own: bool) -> tuple[list[str], list[str]]:
    options = [] if own else ["--config", str(DEFAULTS / "prettier.json")]
    command = [shutil.which("prettier"), "--no-editorconfig", *options]
    return _format_batches(repo, files, check, [*command, "--list-different"], [*command, "--write"], allowed=(0, 1))


def _toml(repo: Path, files: list[str], check: bool, own: bool) -> tuple[list[str], list[str]]:
    options = [] if own else ["--config", str(DEFAULTS / "taplo.toml")]
    taplo = shutil.which("taplo")

    def format_text(name: str, text: str) -> str:
        result = subprocess.run(
            [taplo, "fmt", *options, "-"], input=text.encode("utf-8"), capture_output=True, cwd=repo, check=True
        )
        return result.stdout.decode("utf-8")

    return _changed_by_compare(repo, files, format_text, check)


def java_format_jar() -> Path | None:
    named = os.environ.get("RETROLARIUM_JAVA_FORMAT")
    if named:
        return Path(named) if Path(named).is_file() else None
    folder = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share")) / "Retrolarium" / "formatters"

    def version(path: Path) -> tuple[int, ...]:
        return tuple(map(int, re.findall(r"[0-9]+", path.name)))

    return max(folder.glob("google-java-format-*-all-deps.jar"), key=version, default=None)


def _java(repo: Path, files: list[str], check: bool, own: bool) -> tuple[list[str], list[str]]:
    command = ["java", "-jar", str(java_format_jar()), "--aosp"]
    return _format_batches(repo, files, check, [*command, "--dry-run"], [*command, "--replace"], passes=3)


def _shell(repo: Path, files: list[str], check: bool, own: bool) -> tuple[list[str], list[str]]:
    command = ["shfmt", "-i", "4"]
    return _format_batches(repo, files, check, [*command, "-l"], [*command, "-w"])


def _powershell_missing() -> str | None:
    if not _powershell_executable():
        return "PowerShell"
    found = subprocess.run(
        [
            _powershell_executable(),
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "if (Get-Module -ListAvailable PSScriptAnalyzer) { 'yes' }",
        ],
        capture_output=True,
        text=True,
    )
    return None if "yes" in found.stdout else "Install-Module PSScriptAnalyzer -Scope CurrentUser"


LANGUAGES = (
    Language(
        "Markdown",
        ("*.md",),
        (".mdformat.toml",),
        _markdown,
        _markdown_missing,
    ),
    Language("Python", ("*.py",), ("ruff.toml", ".ruff.toml"), _python, _program_missing("ruff", "pip install ruff")),
    Language(
        "C and C++",
        ("*.c", "*.cc", "*.cpp", "*.h", "*.hpp"),
        (".clang-format",),
        _clang,
        _program_missing("clang-format", "pip install clang-format"),
    ),
    Language(
        "Lua",
        ("*.lua",),
        ("stylua.toml", ".stylua.toml"),
        _lua,
        _program_missing("stylua", "npm install -g @johnnymorganz/stylua-bin"),
    ),
    Language(
        "PowerShell",
        ("*.ps1", "*.psm1", "*.psd1"),
        ("PSScriptAnalyzerSettings.psd1",),
        _powershell,
        _powershell_missing,
    ),
    Language(
        "JSON",
        ("*.json",),
        (".prettierrc", ".prettierrc.json"),
        _json,
        _program_missing("prettier", "npm install -g prettier"),
    ),
    Language(
        "TOML",
        ("*.toml", "*.rlj"),
        (".taplo.toml", "taplo.toml"),
        _toml,
        _program_missing("taplo", "npm install -g @taplo/cli"),
    ),
    Language(
        "Java",
        ("*.java",),
        (),
        _java,
        lambda: (
            None
            if shutil.which("java") and java_format_jar()
            else "java and google-java-format's all-deps jar (RETROLARIUM_JAVA_FORMAT)"
        ),
    ),
    Language("shell", ("*.sh",), (), _shell, _program_missing("shfmt", "pip install shfmt-py")),
)


def _own_config(repo: Path, language: Language) -> bool:
    if _has(repo, language.configs):
        return True
    if language.name == "Python" and (repo / "pyproject.toml").is_file():
        return "[tool.ruff" in (repo / "pyproject.toml").read_text(encoding="utf-8")
    return False


@dataclass(frozen=True)
class Result:
    language: str
    files: int
    changed: tuple[str, ...] = ()
    missing: str | None = None
    error: str | None = None


def results(
    repo: Path, check: bool = False, *, exclude: tuple[str, ...] = (), candidates: list[str] | None = None
) -> list[Result]:
    """Format tracked files or a caller's explicit list of project-relative names.

    An empty list selects no files. Only an omitted list asks Git for the index.
    Both paths apply the language filters and the project's .formatignore.
    """
    repo = repo.resolve()
    if candidates is None:
        try:
            top = subprocess.run(["git", "-C", str(repo), "rev-parse", "--show-toplevel"], capture_output=True)
            if top.returncode:
                raise OSError(top.stderr.decode("utf-8", "replace").strip() or "cannot find repository root")
            repo = Path(os.fsdecode(top.stdout).strip())
            candidates = _git_files(repo)
        except OSError as exc:
            return [Result("Git", 0, error=str(exc))]
    elif any(Path(name).anchor or ".." in Path(name).parts for name in candidates):
        raise ValueError("formatter candidates must be project-relative paths")
    found = []
    for language in LANGUAGES:
        if language.name in exclude:
            continue
        files = files_for(repo, language.patterns, candidates)
        if not files:
            continue
        missing = language.missing()
        if missing:
            found.append(Result(language.name, len(files), missing=missing))
            continue
        changed, errors = language.run(repo, files, check, _own_config(repo, language))
        found.append(Result(language.name, len(files), tuple(changed), error="; ".join(errors) if errors else None))
    return found


def run(
    repo: Path,
    check: bool = False,
    out=sys.stderr,
    *,
    exclude: tuple[str, ...] = (),
    candidates: list[str] | None = None,
) -> int:
    """Format the repository (with check, only list what would change);
    nonzero when check finds a file to change or a formatter fails."""
    failed = False
    for result in results(repo, check, exclude=exclude, candidates=candidates):
        if result.missing:
            print(f"{result.language.upper()} FORMAT NOT CHECKED: install {result.missing}", file=out)
            continue
        if result.error:
            print(f"[ERROR] {result.language}: {result.error}", file=out)
            failed = True
        if result.changed:
            verb = "would change" if check else "formatted"
            print(
                f"[{'FAIL' if check else 'PARTIAL' if result.error else 'OK'}] {result.language}: {verb} {len(result.changed)} of "
                f"{result.files} file(s)",
                file=out,
            )
            for name in result.changed[:20]:
                print(f"    {name}", file=out)
            failed |= check
        elif not result.error:
            print(f"[OK] {result.language}: {result.files} file(s) formatted", file=out)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="formatting", description=__doc__.split("\n", 1)[0])
    parser.add_argument("repo", nargs="?", type=Path, default=Path("."))
    parser.add_argument("--check", action="store_true", help="report, change nothing")
    args = parser.parse_args(argv)
    return run(args.repo, args.check)


if __name__ == "__main__":
    raise SystemExit(main())
