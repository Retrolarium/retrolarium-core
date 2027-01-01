# Changelog

## Unreleased

- Match emitted Z80 resource fragments to the analysis edges for current Mega
  Drive recipes, retaining legacy source-only compatibility.

- Require a canonical PRG bank when an NES manifest declares projections.

- Identify malformed NES bank and projection entries by field and index.

- Select external-data and tool integrations explicitly, reject incomplete
  requested runs, and keep regular tests independent of neighbouring checkouts.

- Use short sibling temporary names for codec output and support extended
  Windows paths without growing the destination basename.

- Resolve the repository root before formatting from a subdirectory.

- Match allowed Unicode phrases across byte encodings, check whole history
  trees, and replace hook links without changing their targets.

- Check complete canonical NES bank coverage.

- Preserve allowed Unicode phrases and full paths in history checks. Leave
  symlink targets untouched during formatting and honor Markdown line endings.

- Check NES instruction, symbol and pointer reports against the project input
  when the reports declare a source hash.

- Handle overlapping allowed phrases, verbose messages and detached history.
  Report configuration failures and find the latest Java formatter and
  PowerShell 7.

- Require integer FDS file IDs and document the order of Enigma base tile and
  flip flag operations.

- Keep analysis files out of build destinations and verify NES document roles,
  Z80 fragment order and SNES copier headers.

- Check published ref names and all tracked paths, retain decodable text and
  report incomplete pre-push checks.

- Reject unknown Nemesis code prefixes and recognize a correctly stored zero
  cartridge checksum.

- Check build and Z80 prebuild paths against project inputs, enforce schema
  constraints and match extracted assets to image regions.

- Allow callers to supply project-relative files to the shared formatters when
  checking an unpacked project. Keep Git listing errors visible for normal
  checkouts.

- Preflight hook installation, respect Git message cleanup and object ID widths,
  report failed file listings and reset the native sanitizer option on
  reconfiguration.

- Check declared build inputs and analysis artifacts, and match sound CPU
  programs to their cartridge slices and load addresses.

- Keep PowerShell encodings and line endings, isolate formatter errors and check
  Markdown extensions. Honour Git comment prefixes and preserve ref bytes and
  Unicode diagnostics across hooks.

- Read Japanese cartridge titles, correct invalid work RAM ranges, and use the
  required fields in the packaged project schemas. Support multi-config test
  builds and optional compact Enigma compression.

- Keep the existing name list on empty updates. Read Git refs in UTF-8, ignore
  verbose patches in commit messages and report formatter failures without
  skipping good files in a rejected batch.

## 0.6.0 — 2026-12-09

- Refuse Enigma maps beyond the decoder's 64 KiB limit and validate redundant
  Nemesis code tables without quadratic work in the number of duplicates.
- Preserve Unicode Git-hook paths with explicit UTF-8 transport. Exercise real
  codec commands with non-ASCII paths, spaces and codec-error exit codes.
- Harden codec bounds, container contracts and atomic CLI writes. Keep Mega
  Drive compression in the shared C++ implementation.
- Run Python/native tests through one portable runner, checking CTest command
  arguments and expected exit codes. Share formatters and repository guards.
- Select x86 native payloads for a 32-bit Windows Python, including when the
  operating system itself is 64-bit.

## 0.5.0

Tagged baseline:
[v0.5.0](https://github.com/Retrolarium/retrolarium-core/tree/v0.5.0).
