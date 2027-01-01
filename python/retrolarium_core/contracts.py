"""Validation for versioned Retrolarium integration artifacts."""

from __future__ import annotations

import hashlib
from collections import Counter
import json
from functools import partial
from pathlib import Path
from typing import Any


class ContractError(ValueError):
    """A generated manifest is unsafe or contradicts its artifacts."""


def _integer(value: object) -> bool:
    """An int that is not a bool (True would pass isinstance(value, int))."""
    return isinstance(value, int) and not isinstance(value, bool)


def _mapping(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContractError(f"{name} must be an object")
    return value


def artifact_path(root: Path, value: object) -> Path:
    if not isinstance(value, str) or not value:
        raise ContractError("artifact path must be a non-empty string")
    relative = Path(value)
    if relative.is_absolute():
        raise ContractError(f"artifact path must be relative: {value}")
    root = root.resolve()
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ContractError(f"artifact path escapes project root: {value}") from exc
    return candidate


def _validate_build_runner(
    root: Path,
    manifest: dict[str, Any],
    build: dict[str, Any],
    *,
    checked: set[Path],
    suite: str,
    recipe: str,
) -> None:
    runner = build.get("runner")
    if runner not in (None, "docker", "retrolarium-kit"):
        raise ContractError(f"unsupported build runner: {runner!r}")
    argv = build.get("argv")
    if argv is not None and (
        not isinstance(argv, list) or not argv or any(not isinstance(value, str) or not value for value in argv)
    ):
        raise ContractError("build argv must be a non-empty string array")
    output = artifact_path(root, build.get("output"))
    source = manifest["source"]
    inputs = {artifact_path(root, unit) for unit in source["units"]}
    inputs.update(checked)
    if "header_unit" in source:
        inputs.add(artifact_path(root, source["header_unit"]))
    assets = _mapping(manifest.get("assets"), "assets").get("items")
    if isinstance(assets, list):
        inputs.update(artifact_path(root, _mapping(item, "asset").get("path")) for item in assets)
    if output in inputs:
        raise ContractError("build output overlaps a project input")
    if runner != "retrolarium-kit":
        return
    if build.get("toolchain_suite") != suite or build.get("recipe") != recipe:
        raise ContractError("bundled build suite or recipe does not match the platform")
    project_directory = artifact_path(root, build.get("project_directory"))
    fields = ("source", "linker_config", "object", "map") if recipe == "ca65-ld65-v1" else ("source", "object")
    paths = {field: artifact_path(project_directory, build.get(field)).resolve() for field in fields}
    for field in ("source", "linker_config"):
        if field in paths and not paths[field].is_file():
            raise ContractError(f"build {field} does not exist")
    try:
        output.relative_to(project_directory)
    except ValueError as exc:
        raise ContractError("build output must be inside project_directory") from exc
    # The kit deletes the outputs before it builds: none may be an input.
    paths["output"] = output
    if build.get("debug") is not None:
        paths["debug"] = artifact_path(project_directory, build["debug"])
    if recipe == "asl-p2bin-v1":
        paths["wrapper"] = paths["object"].with_name("retrolarium-main.68k")
        paths["listing"] = paths["wrapper"].with_suffix(".lst")
        steps = build.get("z80_prebuild", [])
        if not isinstance(steps, list):
            raise ContractError("Z80 prebuild must be an array")
        for index, step in enumerate(steps):
            prefix = f"z80_prebuild[{index}]"
            step = _mapping(step, prefix)
            asm = artifact_path(project_directory, step.get("source"))
            if not asm.is_file() or asm.suffix.lower() != ".asm":
                raise ContractError(f"{prefix} requires an existing .asm source")
            inputs.add(asm)
            obj = artifact_path(project_directory, step.get("object"))
            paths[prefix + ".object"] = obj
            paths[prefix + ".listing"] = obj.with_suffix(".lst")
            paths[prefix + ".output"] = artifact_path(project_directory, step.get("output"))
    for field, path in paths.items():
        if field in ("source", "linker_config"):
            continue
        for other, value in paths.items():
            if field != other and value == path:
                raise ContractError(f"build {field} must not be the same file as its {other}")
        if path in inputs:
            raise ContractError(f"build {field} overlaps a project input")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _validate_hashed_file(root: Path, record: dict[str, Any], name: str, *, checked: set[Path] | None = None) -> Path:
    path = artifact_path(root, record.get("path"))
    if checked is not None:
        checked.add(path)
    if not path.is_file():
        raise ContractError(f"{name} artifact does not exist: {path}")
    expected = record.get("sha256")
    actual = _sha256(path)
    if expected != actual:
        raise ContractError(f"{name} artifact SHA-256 is {actual}, expected {expected}")
    return path


def _required_fields(manifest: dict, platform: str) -> None:
    """Use the packaged v1 schema for mandatory sections and fields."""
    from importlib.resources import files

    path = files(__package__).joinpath("schemas").joinpath(f"{platform}-disassembly-v1.schema.json")
    schema = json.loads(path.read_text(encoding="utf-8"))

    def visit(value: object, rule: dict, name: str) -> None:
        if "$ref" in rule:
            rule = schema["$defs"][rule["$ref"].split("/")[-1]]
        if ("const" in rule and value != rule["const"]) or ("enum" in rule and value not in rule["enum"]):
            raise ContractError(f"unsupported {name}: {value!r}")
        kind = rule.get("type")
        if kind == "integer" and (not _integer(value) or value < rule.get("minimum", value)):
            if platform == "snes" and name.startswith("manifest.input."):
                raise ContractError(f"inconsistent SNES input: {name}")
            raise ContractError(f"invalid integer for {name}")
        if kind == "string" and (not isinstance(value, str) or len(value) < rule.get("minLength", 0)):
            raise ContractError(f"invalid string for {name}")
        if kind == "array":
            if not isinstance(value, list) or len(value) < rule.get("minItems", 0):
                raise ContractError(f"invalid array for {name}")
            if "items" in rule:
                for index, item in enumerate(value):
                    visit(item, rule["items"], f"{name}[{index}]")
        if kind == "object" or "required" in rule:
            obj = _mapping(value, name)
            properties = rule.get("properties", {})
            if rule.get("additionalProperties") is False and obj.keys() - properties.keys():
                raise ContractError(f"unknown properties in {name}: {sorted(obj.keys() - properties.keys())}")
            for key in rule.get("required", []):
                if key not in obj:
                    raise ContractError(f"{name}.{key} is required")
            if "schema_version" in obj and not _integer(obj["schema_version"]):
                raise ContractError(f"{name}.schema_version must be an integer")
            for key in properties:
                if key in obj:
                    visit(obj[key], properties[key], f"{name}.{key}")

    visit(manifest, schema, "manifest")


def validate_nes_disassembly_manifest(manifest: dict[str, Any], root: Path, *, verify_rebuilt: bool = True) -> None:
    checked: set[Path] = set()
    check_file = partial(_validate_hashed_file, checked=checked)
    _required_fields(manifest, "nes")
    if manifest.get("schema") != "retrolarium.nes.disassembly":
        raise ContractError("unsupported disassembly manifest schema")
    if manifest.get("schema_version") != 1:
        raise ContractError("unsupported disassembly manifest version")
    if manifest.get("task") != "nes.disassemble":
        raise ContractError("manifest is not a NES disassembly project")

    input_record = _mapping(manifest.get("input"), "input")
    input_sha256 = _require_sha256(input_record.get("sha256"), "input.sha256")
    input_size = input_record.get("size")
    if not _integer(input_size) or input_size <= 0:
        raise ContractError("input.size must be a positive integer")

    backend = _mapping(manifest.get("backend"), "backend")
    analysis_root = artifact_path(root, backend.get("analysis_root"))
    banks = backend.get("banks")
    if not isinstance(banks, list) or not banks:
        raise ContractError("backend.banks must be a non-empty list")
    projections = input_record.get("projections", [])
    if not isinstance(projections, list):
        raise ContractError("input.projections must be a list")

    def coordinates(record: dict[str, Any], name: str) -> tuple[int, ...]:
        fields = ("bank", "physical_start", "physical_end", "cpu_start")
        for field in fields:
            if not _integer(record.get(field)):
                raise ContractError(f"{name}.{field} must be an integer")
        return tuple(record[field] for field in fields)

    expected = []
    for index, value in enumerate(projections):
        name = f"input.projections[{index}]"
        projection = _mapping(value, name)
        if projection.get("region") == "prg" and projection.get("canonical"):
            expected.append(coordinates(projection, name))
    banks = [_mapping(value, f"backend.banks[{index}]") for index, value in enumerate(banks)]
    # Legacy reports have no projections. A declared map must include a
    # canonical PRG view, even when it also describes mirrored banks.
    if projections and not expected:
        raise ContractError("input.projections has no canonical PRG projection")
    if expected:
        actual = [coordinates(bank, f"backend.banks[{index}]") for index, bank in enumerate(banks)]
        if sorted(expected) != sorted(actual):
            raise ContractError("backend.banks does not cover canonical PRG projections")
    for index, bank in enumerate(banks):
        check_file(
            analysis_root,
            {
                "path": bank.get("analysis_input"),
                "sha256": bank.get("analysis_input_sha256"),
            },
            f"bank {index} analysis input",
        )
        check_file(
            analysis_root,
            {
                "path": bank.get("facts"),
                "sha256": bank.get("facts_sha256"),
            },
            f"bank {index} facts",
        )

    facts = _mapping(manifest.get("facts"), "facts")
    symbols = _mapping(manifest.get("symbols"), "symbols")
    pointers = _mapping(manifest.get("pointers"), "pointers")
    for role, record, suffix in (
        ("facts", facts, "instructions"),
        ("symbols", symbols, "symbols"),
        ("pointers", pointers, "pointers"),
    ):
        path = check_file(root, record, role)
        doc = _read_json_artifact(path, role)
        if doc.get("schema") != "retrolarium.nes." + suffix or doc.get("schema_version") != 1:
            raise ContractError(f"Incorrect NES {role} schema")
        # Early schema-v1 reports carry no input identity. When present it
        # refers to the source cartridge, not the per-bank analysis image.
        if "input_sha256" in doc and doc["input_sha256"] != input_sha256:
            raise ContractError(f"NES {role} input_sha256 does not match manifest input")

    source = _mapping(manifest.get("source"), "source")
    units = source.get("units")
    if not isinstance(units, list) or not units:
        raise ContractError("source.units must be a non-empty list")
    for unit in units:
        path = artifact_path(root, unit)
        if not path.is_file():
            raise ContractError(f"source unit does not exist: {path}")

    operations = _mapping(manifest.get("operations"), "operations")
    build = _mapping(operations.get("build"), "operations.build")
    verify = _mapping(operations.get("verify"), "operations.verify")
    launch = _mapping(operations.get("launch"), "operations.launch")
    expected_ids = {
        "build": (build, "retrolarium.project.build"),
        "verify": (verify, "retrolarium.project.verify"),
        "launch": (launch, "retrolarium.project.launch"),
    }
    for name, (record, expected_id) in expected_ids.items():
        if record.get("id") != expected_id:
            raise ContractError(f"unsupported {name} operation")
    project_directory = artifact_path(root, build.get("project_directory"))
    if not project_directory.is_dir():
        raise ContractError("build project directory does not exist")
    _validate_build_runner(root, manifest, build, checked=checked, suite="nes", recipe="ca65-ld65-v1")
    operation_artifact = build.get("output")
    if not (operation_artifact == verify.get("artifact") == launch.get("artifact")):
        raise ContractError("build, verify and launch artifacts differ")
    artifact_path(root, operation_artifact)
    if verify.get("expected_sha256") != input_sha256:
        raise ContractError("verify operation SHA-256 differs from input")
    if verify.get("expected_size") != input_size:
        raise ContractError("verify operation size differs from input")
    if launch.get("platform") != "nes" or launch.get("default_machine") != "nes":
        raise ContractError("unsupported NES launch operation")
    if launch.get("supported_machines") != ["famicom", "nes", "nespal"]:
        raise ContractError("unsupported NES launch machine set")
    if launch.get("supported_modes") != ["interactive-plan", "smoke"]:
        raise ContractError("unsupported NES launch mode set")

    assets = _mapping(manifest.get("assets"), "assets")
    items = assets.get("items")
    if not isinstance(items, list):
        raise ContractError("assets.items must be a list")
    identifiers: set[str] = set()
    for index, value in enumerate(items):
        item = _mapping(value, f"assets.items[{index}]")
        identifier = item.get("id")
        if not isinstance(identifier, str) or not identifier:
            raise ContractError(f"assets.items[{index}] has no id")
        if identifier in identifiers:
            raise ContractError(f"duplicate asset id: {identifier}")
        identifiers.add(identifier)
        path = artifact_path(root, item.get("path"))
        if not path.is_file():
            raise ContractError(f"asset does not exist: {path}")
        offset = item.get("asset_file_offset")
        size = item.get("size")
        if (
            not isinstance(offset, int)
            or not isinstance(size, int)
            or isinstance(offset, bool)
            or isinstance(size, bool)
            or offset < 0
            or size < 0
        ):
            raise ContractError(f"asset {identifier} has invalid slice coordinates")
        payload = path.read_bytes()[offset : offset + size]
        actual = hashlib.sha256(payload).hexdigest()
        if len(payload) != size or actual != item.get("sha256"):
            raise ContractError(f"asset {identifier} slice does not match manifest")
        region_name = {"container_header": "header", "trainer": "trainer", "chr_bank": "chr"}.get(item.get("kind"))
        if region_name:
            regions = input_record.get("regions")
            region = (
                next((r for r in regions if isinstance(r, dict) and r.get("name") == region_name), None)
                if isinstance(regions, list)
                else None
            )
            if (
                not region
                or not _integer(region.get("file_offset"))
                or not _integer(region.get("size"))
                or region["file_offset"] < 0
                or region["file_offset"] + region["size"] > input_size
                or item.get("rom_file_offset") != region["file_offset"] + offset
                or region["size"] != path.stat().st_size
                or region.get("sha256") != _sha256(path)
            ):
                raise ContractError(f"asset {identifier} differs from its input region")
            if region_name == "chr" and not any(
                isinstance(proj, dict)
                and proj.get("region") == "chr"
                and proj.get("physical_start") == offset
                and proj.get("physical_end") == offset + size - 1
                and proj.get("bank") == _mapping(item.get("address"), "asset.address").get("bank")
                for proj in input_record["projections"]
            ):
                raise ContractError(f"asset {identifier} differs from its CHR projection")

    verification = _mapping(manifest.get("verification"), "verification")
    if verify_rebuilt and verification.get("status") == "exact":
        rebuilt = artifact_path(root, verify.get("artifact"))
        if not rebuilt.is_file():
            raise ContractError("exact verification names a missing rebuilt ROM")
        rebuilt_sha256 = _sha256(rebuilt)
        if rebuilt_sha256 != verification.get("rebuilt_sha256"):
            raise ContractError("rebuilt ROM no longer matches exact verification")
        if not (verification.get("original_sha256") == verification.get("rebuilt_sha256") == input_sha256):
            raise ContractError("exact verification does not match manifest input")
        if rebuilt.stat().st_size != input_size:
            raise ContractError("rebuilt ROM size does not match manifest input")


def _require_sha256(value: object, name: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ContractError(f"{name} must be a lowercase SHA-256 string")
    return value


def _read_json_artifact(path: Path, name: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ContractError(f"cannot read {name}: {exc}") from exc
    return _mapping(value, name)


def _validate_megadrive_assets(manifest: dict[str, Any], root: Path, input_size: int, rom: bytes | None = None) -> None:
    assets = _mapping(manifest.get("assets"), "assets")
    if assets.get("schema") != "retrolarium.assets" or assets.get("schema_version") != 1:
        raise ContractError("unsupported Mega Drive asset manifest")
    items = assets.get("items")
    if not isinstance(items, list) or not items:
        raise ContractError("assets.items must be a non-empty list")
    identifiers: set[str] = set()
    occupied: list[tuple[int, int]] = []
    emitted_files = []
    shared_sources = []
    for index, value in enumerate(items):
        item = _mapping(value, f"assets.items[{index}]")
        identifier = item.get("id")
        if not isinstance(identifier, str) or not identifier:
            raise ContractError(f"assets.items[{index}] has no id")
        if identifier in identifiers:
            raise ContractError(f"duplicate asset id: {identifier}")
        identifiers.add(identifier)
        path = _validate_hashed_file(root, item, f"asset {identifier}")
        offset = item.get("rom_file_offset")
        size = item.get("size")
        if not _integer(offset) or not _integer(size) or offset < 0 or size <= 0 or offset + size > input_size:
            raise ContractError(f"asset {identifier} has invalid ROM coordinates")
        if path.stat().st_size != size:
            raise ContractError(f"asset {identifier} size differs from its file")
        if rom is not None and rom[offset : offset + size] != path.read_bytes():
            raise ContractError(f"asset {identifier} differs from the original ROM at its offset")
        emission = item.get("rom_emission")
        if emission is None:
            occupied.append((offset, offset + size))
            emitted_files.append((offset, offset + size, path, 0))
        else:
            if item.get("kind") != "z80_program" or not isinstance(emission, list):
                raise ContractError(f"asset {identifier} has invalid ROM emission spans")
            shared_sources.append((offset, size, path))
            for span in emission:
                span = _mapping(span, f"asset {identifier} emission span")
                at, source, length = (span.get(key) for key in ("rom_file_offset", "file_offset", "size"))
                if (
                    not all(isinstance(value, int) and not isinstance(value, bool) for value in (at, source, length))
                    or source < 0
                    or length <= 0
                    or source + length > size
                    or at != offset + source
                ):
                    raise ContractError(f"asset {identifier} has invalid ROM emission coordinates")
                occupied.append((at, at + length))
                emitted_files.append((at, at + length, path, source))
    occupied.sort()
    if any(left[1] > right[0] for left, right in zip(occupied, occupied[1:])):
        raise ContractError("Mega Drive asset ROM ranges overlap")
    # Omitted shared bytes must have another owner with identical bytes. An
    # empty emission list cannot silently discard a complete Z80 program.
    for offset, size, path in shared_sources:
        payload = path.read_bytes()
        covered = bytearray(size)
        for start, end, owner, source in emitted_files:
            left, right = max(offset, start), min(offset + size, end)
            if left >= right:
                continue
            owner_bytes = owner.read_bytes()[source + left - start : source + right - start]
            if payload[left - offset : right - offset] != owner_bytes:
                raise ContractError("shared Z80 source bytes disagree with ROM emission owner")
            covered[left - offset : right - offset] = b"\x01" * (right - left)
        if not all(covered):
            raise ContractError("shared Z80 source bytes have no ROM emission owner")


def validate_megadrive_disassembly_manifest(
    manifest: dict[str, Any], root: Path, *, verify_rebuilt: bool = True
) -> None:
    """Validate the public v1 dual-CPU Mega Drive project contract."""
    checked: set[Path] = set()
    check_file = partial(_validate_hashed_file, checked=checked)
    _required_fields(manifest, "megadrive")
    if manifest.get("schema") != "retrolarium.megadrive.disassembly":
        raise ContractError("unsupported Mega Drive disassembly manifest schema")
    if manifest.get("schema_version") != 1:
        raise ContractError("unsupported Mega Drive disassembly manifest version")
    if manifest.get("task") != "megadrive.disassemble":
        raise ContractError("manifest is not a Mega Drive disassembly project")
    if manifest.get("mode") != "blind":
        raise ContractError("unsupported Mega Drive project mode")

    input_record = _mapping(manifest.get("input"), "input")
    if input_record.get("schema") != "retrolarium.megadrive.image" or input_record.get("schema_version") != 1:
        raise ContractError("unsupported Mega Drive input image contract")
    input_sha256 = _require_sha256(input_record.get("sha256"), "input.sha256")
    input_size = input_record.get("size")
    if not _integer(input_size) or input_size < 0x200:
        raise ContractError("input.size must contain a Mega Drive header")
    if input_record.get("byte_order") != "big" or input_record.get("cpu") != "m68000":
        raise ContractError("unsupported Mega Drive input architecture")

    records: dict[str, tuple[Path, dict[str, Any]]] = {}
    for name in ("analysis", "pointers", "symbols", "cross_cpu_evidence"):
        record = _mapping(manifest.get(name), name)
        path = check_file(root, record, name)
        records[name] = (path, _read_json_artifact(path, name))

    analysis_path, analysis = records["analysis"]
    if (
        analysis.get("schema") != "retrolarium.megadrive.analysis"
        or analysis.get("schema_version") != 1
        or analysis.get("task") != "megadrive.analyze"
    ):
        raise ContractError("unsupported Mega Drive analysis artifact")
    analysis_input = _mapping(analysis.get("input"), "analysis.input")
    if analysis_input.get("sha256") != input_sha256 or analysis_input.get("size") != input_size:
        raise ContractError("analysis input differs from project input")
    programs = analysis.get("programs")
    if not isinstance(programs, list) or not programs:
        raise ContractError("analysis.programs must be a non-empty list")
    if manifest["analysis"].get("program_count") != len(programs):
        raise ContractError("analysis program count differs from artifact")
    analysis_root = analysis_path.parent
    cpu_ids: set[str] = set()
    derived_edges: set[str] = set()
    edge_owners: dict[str, str] = {}
    spaces: set[str] = set()
    for index, value in enumerate(programs):
        program = _mapping(value, f"analysis.programs[{index}]")
        cpu_id = program.get("cpu_id")
        space = program.get("address_space")
        if not isinstance(cpu_id, str) or not cpu_id or cpu_id in cpu_ids:
            raise ContractError(f"analysis.programs[{index}] has invalid cpu_id")
        if space not in {"m68k", "z80"}:
            raise ContractError(f"analysis.programs[{index}] has invalid address space")
        cpu_ids.add(cpu_id)
        spaces.add(space)
        expected_language = "68000:BE:32:default" if space == "m68k" else "z80:LE:16:default"
        expected_order = "big" if space == "m68k" else "little"
        if program.get("language") != expected_language or program.get("byte_order") != expected_order:
            raise ContractError(f"analysis program {cpu_id} has inconsistent architecture")
        for field, hash_field in (
            ("analysis_input", "analysis_input_sha256"),
            ("instructions", "instructions_sha256"),
            ("raw_facts", "raw_facts_sha256"),
            ("report", "report_sha256"),
        ):
            check_file(
                analysis_root,
                {"path": program.get(field), "sha256": program.get(hash_field)},
                f"analysis program {cpu_id} {field}",
            )
        for key in (
            "abstract_analysis",
            "dispatch_tables",
            "unused_code",
            "unused_probe_facts",
            "abstract_decoder_seeds",
        ):
            if key in program or key + "_sha256" in program:
                check_file(
                    analysis_root,
                    {"path": program.get(key), "sha256": program.get(key + "_sha256")},
                    f"analysis program {cpu_id} {key}",
                )
        if space == "m68k":
            if program.get("analysis_input_sha256") != input_sha256:
                raise ContractError("m68k analysis input differs from cartridge image")
        else:
            derivation = program.get("derived_from")
            edges_for_program = [derivation] if isinstance(derivation, str) else derivation
            if (
                not isinstance(edges_for_program, list)
                or not edges_for_program
                or any(not isinstance(edge, str) or not edge for edge in edges_for_program)
                or len(edges_for_program) != len(set(edges_for_program))
            ):
                raise ContractError(f"Z80 analysis program {cpu_id} has no derivation")
            if derived_edges.intersection(edges_for_program):
                raise ContractError("Z80 copy edge belongs to multiple programs")
            derived_edges.update(edges_for_program)
            edge_owners.update((edge, cpu_id) for edge in edges_for_program)
    if "m68k" not in spaces:
        raise ContractError("Mega Drive analysis has no m68k program")

    pointers = records["pointers"][1]
    symbols = records["symbols"][1]
    for value, schema, name in (
        (pointers, "retrolarium.megadrive.pointers", "pointers"),
        (symbols, "retrolarium.symbols", "symbols"),
    ):
        if value.get("schema") != schema or value.get("schema_version") != 1:
            raise ContractError(f"unsupported Mega Drive {name} artifact")
        if value.get("input_sha256") != input_sha256:
            raise ContractError(f"{name} input differs from project input")

    evidence = records["cross_cpu_evidence"][1]
    if (
        evidence.get("schema") != "retrolarium.cross-cpu-evidence"
        or evidence.get("schema_version") != 1
        or evidence.get("platform") != "megadrive"
        or evidence.get("input_sha256") != input_sha256
    ):
        raise ContractError("unsupported Mega Drive cross-CPU evidence artifact")
    edges = evidence.get("edges")
    if not isinstance(edges, list):
        raise ContractError("cross-CPU edges must be an array")
    edge_ids: set[str] = set()
    m68k_program = next(
        _mapping(value, "m68k analysis program")
        for value in programs
        if isinstance(value, dict) and value.get("address_space") == "m68k"
    )
    cartridge = artifact_path(analysis_root, m68k_program.get("analysis_input")).read_bytes()
    origin = _mapping(input_record.get("header", {}), "input.header").get("rom_start", 0)
    if not _integer(origin) or origin < 0 or len(cartridge) != input_size:
        raise ContractError("invalid cartridge range")
    fragments: dict[str, tuple[int, bytes]] = {}
    for index, value in enumerate(edges):
        edge = _mapping(value, f"cross_cpu_evidence.edges[{index}]")
        edge_id = edge.get("id")
        source = _mapping(edge.get("source"), f"edge {index} source")
        target = _mapping(edge.get("target"), f"edge {index} target")
        size = edge.get("size")
        start = source.get("start")
        end = source.get("end")
        target_start = target.get("start")
        target_end = target.get("end")
        if (
            not isinstance(edge_id, str)
            or not edge_id
            or edge_id in edge_ids
            or edge.get("kind") != "memory_copy"
            or edge.get("confidence") != "proven-static-copy"
            or source.get("address_space") != "m68k"
            or target.get("address_space") != "z80"
            or not _integer(size)
            or size <= 0
            or not _integer(start)
            or not _integer(end)
            or end - start + 1 != size
            or not _integer(target_start)
            or not _integer(target_end)
            or target_end - target_start + 1 != size
        ):
            raise ContractError(f"invalid cross-CPU edge at index {index}")
        edge_ids.add(edge_id)
        if target.get("cpu_id") != edge_owners.get(edge_id):
            raise ContractError(f"cross-CPU edge {edge_id} names the wrong Z80 program")
        payload = check_file(
            analysis_root,
            {"path": edge.get("payload"), "sha256": edge.get("payload_sha256")},
            f"cross-CPU edge {edge_id} payload",
        ).read_bytes()
        start -= origin
        end -= origin
        fragments[edge_id] = (target_start, payload)
        if start < 0 or end >= len(cartridge) or payload != cartridge[start : end + 1]:
            raise ContractError(f"cross-CPU edge {edge_id} payload is not its ROM slice")
    if derived_edges != edge_ids:
        raise ContractError("Z80 programs and cross-CPU evidence do not correspond")
    for program in programs:
        if program["address_space"] != "z80":
            continue
        ids = program["derived_from"]
        parts = [fragments[key] for key in ([ids] if isinstance(ids, str) else ids)]
        cursor = program.get("load_address", parts[0][0])
        digest = hashlib.sha256()
        for address, block in parts:
            if not _integer(cursor) or address != cursor or address < 0 or address + len(block) > 0x10000:
                raise ContractError("invalid Z80 fragment layout")
            digest.update(block)
            cursor += len(block)
        if digest.hexdigest() != program["analysis_input_sha256"]:
            raise ContractError("Z80 input differs from its copy fragments")

    main = next(program for program in programs if program["address_space"] == "m68k")
    rom = artifact_path(analysis_root, main["analysis_input"])
    if main["analysis_input_sha256"] != input_sha256:
        raise ContractError("68000 analysis input differs from project input")
    _validate_megadrive_assets(manifest, root, input_size, rom.read_bytes())
    # Current bundled recipes emit one resource per copy fragment. Older
    # hand-written projects may keep the bytes in their source modules.
    operation = _mapping(_mapping(manifest.get("operations"), "operations").get("build"), "operations.build")
    if operation.get("recipe") == "asl-p2bin-v1":
        expected_fragments = Counter(
            (edge["source"]["start"] - origin, edge["size"], edge["target"]["start"], edge["payload_sha256"])
            for edge in edges
        )
        emitted_fragments = Counter()
        for item in manifest["assets"]["items"]:
            if item.get("kind") != "z80_program":
                continue
            address = _mapping(item.get("address"), "Z80 asset address")
            if address.get("space") != "z80" or not _integer(address.get("start")):
                raise ContractError("invalid emitted Z80 address")
            emitted_fragments[(item["rom_file_offset"], item["size"], address["start"], item["sha256"])] += 1
        if emitted_fragments != expected_fragments:
            raise ContractError("emitted Z80 resources differ from the analysis copy fragments")
    source = _mapping(manifest.get("source"), "source")
    if source.get("dialect") not in {"asm68k-exact-first", "asl-exact-first"}:
        raise ContractError("unsupported Mega Drive source dialect")
    units = source.get("units")
    if not isinstance(units, list) or not units:
        raise ContractError("source.units must be a non-empty list")
    for unit in units:
        path = artifact_path(root, unit)
        if not path.is_file():
            raise ContractError(f"source unit does not exist: {path}")
    coverage = _mapping(source.get("coverage"), "source.coverage")
    categories = (
        "vector_bytes",
        "instruction_bytes",
        "pointer_bytes",
        "asset_bytes",
        "raw_bytes",
    )
    padding_bytes = coverage.get("padding_bytes", 0)
    if (
        coverage.get("rom_bytes") != input_size
        or any(not _integer(coverage.get(name)) or coverage[name] < 0 for name in categories)
        or not _integer(padding_bytes)
        or padding_bytes < 0
        or (sum(coverage[name] for name in categories) + padding_bytes != input_size)
    ):
        raise ContractError("source coverage does not partition the complete ROM")
    symbolic_bytes = coverage.get("symbolic_instruction_bytes", 0)
    if not _integer(symbolic_bytes) or symbolic_bytes < 0 or symbolic_bytes > coverage["instruction_bytes"]:
        raise ContractError("symbolic instruction bytes exceed analyzed instruction bytes")

    operations = _mapping(manifest.get("operations"), "operations")
    build = _mapping(operations.get("build"), "operations.build")
    verify = _mapping(operations.get("verify"), "operations.verify")
    launch = _mapping(operations.get("launch"), "operations.launch")
    if build.get("id") != "retrolarium.project.build" or build.get("runner") not in {"docker", "retrolarium-kit"}:
        raise ContractError("unsupported Mega Drive build operation")
    argv = build.get("argv")
    if build.get("runner") == "docker" and (
        not isinstance(argv, list) or not argv or any(not isinstance(value, str) or not value for value in argv)
    ):
        raise ContractError("build argv must be a non-empty string array")
    project_directory = artifact_path(root, build.get("project_directory"))
    if not project_directory.is_dir():
        raise ContractError("build project directory does not exist")
    _validate_build_runner(root, manifest, build, checked=checked, suite="megadrive", recipe="asl-p2bin-v1")
    if not (build.get("output") == verify.get("artifact") == launch.get("artifact")):
        raise ContractError("build, verify and launch artifacts differ")
    artifact_path(root, build.get("output"))
    if (
        verify.get("id") != "retrolarium.project.verify"
        or verify.get("expected_sha256") != input_sha256
        or verify.get("expected_size") != input_size
    ):
        raise ContractError("invalid Mega Drive verification operation")
    if (
        launch.get("id") != "retrolarium.project.launch"
        or launch.get("platform") != "megadrive"
        or launch.get("default_machine") != "genesis"
        or launch.get("supported_machines") != ["genesis", "megadriv"]
        or launch.get("supported_modes") != ["interactive-plan", "smoke"]
    ):
        raise ContractError("invalid Mega Drive launch operation")

    verification = _mapping(manifest.get("verification"), "verification")
    if verify_rebuilt and verification.get("status") == "exact":
        rebuilt = artifact_path(root, verify.get("artifact"))
        if not rebuilt.is_file():
            raise ContractError("exact verification names a missing rebuilt ROM")
        if (
            rebuilt.stat().st_size != input_size
            or _sha256(rebuilt) != input_sha256
            or verification.get("original_sha256") != input_sha256
            or verification.get("rebuilt_sha256") != input_sha256
        ):
            raise ContractError("rebuilt Mega Drive ROM no longer matches exact verification")


def validate_snes_disassembly_manifest(manifest: dict[str, Any], root: Path, *, verify_rebuilt: bool = True) -> None:
    """Validate the public v1 multi-program plain LoROM/HiROM contract."""
    checked: set[Path] = set()
    check_file = partial(_validate_hashed_file, checked=checked)
    _required_fields(manifest, "snes")
    if manifest.get("schema") != "retrolarium.snes.disassembly":
        raise ContractError("unsupported SNES disassembly manifest schema")
    if manifest.get("schema_version") != 1 or manifest.get("task") != "snes.disassemble":
        raise ContractError("unsupported SNES disassembly manifest version or task")
    if manifest.get("mode") != "blind":
        raise ContractError("unsupported SNES project mode")

    image = _mapping(manifest.get("input"), "input")
    if image.get("schema") != "retrolarium.snes.image" or image.get("schema_version") != 1:
        raise ContractError("unsupported SNES input image contract")
    container_sha = _require_sha256(image.get("container_sha256"), "input.container_sha256")
    rom_sha = _require_sha256(image.get("rom_sha256"), "input.rom_sha256")
    container_size = image.get("container_size")
    rom_size = image.get("rom_size")
    copier_size = image.get("copier_header_size")
    if (
        image.get("cpu") != "w65c816"
        or image.get("byte_order") != "little"
        or image.get("mapping") not in {"lorom", "hirom"}
        or not _integer(container_size)
        or not _integer(rom_size)
        or not _integer(copier_size)
        or container_size != rom_size + copier_size
        or copier_size not in {0, 512}
    ):
        raise ContractError("inconsistent SNES input architecture or sizes")

    records: dict[str, tuple[Path, dict[str, Any]]] = {}
    for name in ("analysis", "pointers", "symbols", "cross_cpu_evidence"):
        record = _mapping(manifest.get(name), name)
        path = check_file(root, record, name)
        records[name] = (path, _read_json_artifact(path, name))
    analysis_path, analysis = records["analysis"]
    if (
        analysis.get("schema") != "retrolarium.snes.analysis"
        or analysis.get("schema_version") != 1
        or analysis.get("task") != "snes.analyze"
    ):
        raise ContractError("unsupported SNES analysis artifact")
    analyzed_input = _mapping(analysis.get("input"), "analysis.input")
    if (
        analyzed_input.get("sha256") != container_sha
        or analyzed_input.get("rom_sha256") != rom_sha
        or analyzed_input.get("size") != container_size
        or analyzed_input.get("rom_size") != rom_size
        or analyzed_input.get("mapping") != image.get("mapping")
    ):
        raise ContractError("SNES analysis input differs from project input")
    programs = analysis.get("programs")
    if not isinstance(programs, list) or not programs or manifest["analysis"].get("program_count") != len(programs):
        raise ContractError("SNES analysis program count is invalid")
    analysis_root = analysis_path.parent
    cpu_ids: set[str] = set()
    derived_edges: set[str] = set()
    main_payload: bytes | None = None
    sound_inputs: dict[str, tuple[int, str]] = {}
    for index, value in enumerate(programs):
        program = _mapping(value, f"analysis.programs[{index}]")
        cpu_id = program.get("cpu_id")
        space = program.get("address_space")
        if not isinstance(cpu_id, str) or not cpu_id or cpu_id in cpu_ids:
            raise ContractError(f"analysis.programs[{index}] has invalid cpu_id")
        cpu_ids.add(cpu_id)
        expected = {
            "snes-rom": ("65816:LE:24:snes", "little"),
            "spc700-ram": ("SPC700:LE:16:default", "little"),
        }.get(space)
        if expected is None or (program.get("language"), program.get("byte_order")) != expected:
            raise ContractError(f"analysis program {cpu_id} has inconsistent architecture")
        analysis_input = check_file(
            analysis_root,
            {
                "path": program.get("analysis_input"),
                "sha256": program.get("analysis_input_sha256"),
            },
            f"analysis program {cpu_id} input",
        )
        if space == "snes-rom":
            if cpu_id != "w65c816" or program.get("status") != "independent-state-analysis":
                raise ContractError("SNES main program identity is invalid")
            if analysis_input.stat().st_size != rom_size or _sha256(analysis_input) != rom_sha:
                raise ContractError("SNES main analysis input differs from cartridge ROM")
            main_payload = analysis_input.read_bytes()
            state_path = check_file(
                analysis_root,
                {
                    "path": program.get("instructions"),
                    "sha256": program.get("instructions_sha256"),
                },
                "W65C816 state instructions",
            )
            state = _read_json_artifact(state_path, "W65C816 state instructions")
            if (
                state.get("schema") != "retrolarium.snes.state-analysis"
                or state.get("input_sha256") != rom_sha
                or not isinstance(state.get("instructions", []), list)
                or len(state.get("instructions", [])) != program.get("instruction_count")
            ):
                raise ContractError("invalid W65C816 state instruction artifact")
        else:
            edge = program.get("derived_from")
            if not isinstance(edge, str) or not edge:
                raise ContractError(f"SPC700 program {cpu_id} has no derivation")
            address = program.get("load_address")
            if edge in sound_inputs or not _integer(address):
                raise ContractError("invalid SPC700 derivation or load address")
            sound_inputs[edge] = (address, program["analysis_input_sha256"])
            derived_edges.add(edge)
            if program.get("status") not in {"extracted", "analyzed"}:
                raise ContractError(f"SPC700 program {cpu_id} has invalid status")
            if program.get("status") == "analyzed":
                for field, hash_field in (
                    ("instructions", "instructions_sha256"),
                    ("raw_facts", "raw_facts_sha256"),
                    ("report", "report_sha256"),
                ):
                    check_file(
                        analysis_root,
                        {"path": program.get(field), "sha256": program.get(hash_field)},
                        f"SPC700 program {cpu_id} {field}",
                    )
    if main_payload is None:
        raise ContractError("SNES analysis has no W65C816 program")
    header = b""
    if copier_size:
        project = artifact_path(
            root,
            _mapping(_mapping(manifest.get("operations"), "operations").get("build"), "build").get("project_directory"),
        )
        path = artifact_path(project, "assets/copier-header.bin")
        checked.add(path)
        if not path.is_file() or path.stat().st_size != copier_size:
            raise ContractError("Missing or incomplete SNES copier header")
        header = path.read_bytes()
    if hashlib.sha256(header + main_payload).hexdigest() != container_sha:
        raise ContractError("SNES input does not match the container hash")

    pointers = records["pointers"][1]
    symbols = records["symbols"][1]
    for value, schema, name in (
        (pointers, "retrolarium.snes.pointers", "pointers"),
        (symbols, "retrolarium.symbols", "symbols"),
    ):
        if value.get("schema") != schema or value.get("schema_version") != 1:
            raise ContractError(f"unsupported SNES {name} artifact")
        if value.get("input_sha256") != rom_sha:
            raise ContractError(f"SNES {name} input differs from project input")

    evidence = records["cross_cpu_evidence"][1]
    if (
        evidence.get("schema") != "retrolarium.cross-cpu-evidence"
        or evidence.get("schema_version") != 1
        or evidence.get("platform") != "snes"
        or evidence.get("input_sha256") != container_sha
    ):
        raise ContractError("unsupported SNES cross-CPU evidence artifact")
    edges = evidence.get("edges")
    if not isinstance(edges, list) or manifest["cross_cpu_evidence"].get("edge_count") != len(edges):
        raise ContractError("SNES cross-CPU edge count is invalid")
    edge_ids: set[str] = set()
    for index, value in enumerate(edges):
        edge = _mapping(value, f"cross_cpu_evidence.edges[{index}]")
        source = _mapping(edge.get("source"), f"edge {index} source")
        target = _mapping(edge.get("target"), f"edge {index} target")
        edge_id = edge.get("id")
        size = edge.get("size")
        physical_start = source.get("physical_start")
        physical_end = source.get("physical_end")
        target_start = target.get("start")
        target_end = target.get("end")
        if (
            not isinstance(edge_id, str)
            or not edge_id
            or edge_id in edge_ids
            or edge.get("kind") != "memory_copy"
            or edge.get("confidence") != "proven-static-copy"
            or source.get("cpu_id") != "w65c816"
            or source.get("address_space") != "snes-rom"
            or target.get("cpu_id") != "spc700"
            or target.get("address_space") != "spc700-ram"
            or not _integer(size)
            or size <= 0
            or not _integer(physical_start)
            or not _integer(physical_end)
            or physical_end - physical_start + 1 != size
            or physical_start < 0
            or physical_end >= len(main_payload)
            or not _integer(target_start)
            or not _integer(target_end)
            or target_end - target_start + 1 != size
        ):
            raise ContractError(f"invalid SNES cross-CPU edge at index {index}")
        payload = check_file(
            analysis_root,
            {"path": edge.get("payload"), "sha256": edge.get("payload_sha256")},
            f"SNES cross-CPU edge {edge_id} payload",
        ).read_bytes()
        if (
            target_start < 0
            or target_end >= 0x10000
            or sound_inputs.get(edge_id) != (target_start, edge["payload_sha256"])
        ):
            raise ContractError("SPC700 input differs from its copy edge")
        if payload != main_payload[physical_start : physical_end + 1]:
            raise ContractError(f"SNES cross-CPU edge {edge_id} payload is not its ROM slice")
        edge_ids.add(edge_id)
    if derived_edges != edge_ids:
        raise ContractError("SPC700 programs and cross-CPU evidence do not correspond")

    assets = _mapping(manifest.get("assets"), "assets")
    if assets.get("schema") != "retrolarium.assets" or assets.get("schema_version") != 1:
        raise ContractError("unsupported SNES assets manifest")
    items = assets.get("items")
    if not isinstance(items, list):
        raise ContractError("SNES assets.items must be an array")
    asset_derivations: set[str] = set()
    for index, value in enumerate(items):
        item = _mapping(value, f"assets.items[{index}]")
        path = check_file(root, item, f"SNES asset {index}")
        if path.stat().st_size != item.get("size") or item.get("kind") != "spc700-program":
            raise ContractError(f"invalid SNES asset at index {index}")
        edge = item.get("derived_from")
        if not isinstance(edge, str):
            raise ContractError(f"SNES asset {index} has no derivation")
        if edge in asset_derivations or edge not in sound_inputs or sound_inputs[edge][1] != item["sha256"]:
            raise ContractError("SPC700 asset differs from the program")
        asset_derivations.add(edge)
    if asset_derivations != edge_ids:
        raise ContractError("SNES assets and cross-CPU evidence do not correspond")

    source = _mapping(manifest.get("source"), "source")
    if source.get("dialect") != "ca65" or source.get("whole_rom_fallback") is not False:
        raise ContractError("unsupported SNES source policy")
    if not artifact_path(root, source.get("header_unit")).is_file():
        raise ContractError("SNES header unit does not exist")
    units = source.get("units")
    if not isinstance(units, list) or not units:
        raise ContractError("SNES source.units must be a non-empty list")
    for unit in units:
        if not artifact_path(root, unit).is_file():
            raise ContractError("SNES source unit does not exist")
    check_file(root, _mapping(source.get("emission"), "source.emission"), "emission")
    coverage = _mapping(source.get("coverage"), "source.coverage")
    categories = (
        "instruction_bytes",
        "instruction_fallback_bytes",
        "pointer_bytes",
        "header_bytes",
        "raw_bytes",
    )
    if (
        coverage.get("rom_bytes") != rom_size
        or coverage.get("copier_header_bytes") != copier_size
        or any(not _integer(coverage.get(name)) or coverage[name] < 0 for name in categories)
        or sum(coverage[name] for name in categories) != rom_size
    ):
        raise ContractError("SNES source coverage does not partition the ROM")

    operations = _mapping(manifest.get("operations"), "operations")
    build = _mapping(operations.get("build"), "operations.build")
    verify = _mapping(operations.get("verify"), "operations.verify")
    launch = _mapping(operations.get("launch"), "operations.launch")
    if (
        build.get("id") != "retrolarium.project.build"
        or build.get("runner") not in {"docker", "retrolarium-kit"}
        or build.get("argv") not in (["make", "all"], ["make", "-B", "all"])
        or not artifact_path(root, build.get("project_directory")).is_dir()
        or build.get("output") != verify.get("artifact")
        or build.get("output") != launch.get("artifact")
        or verify.get("id") != "retrolarium.project.verify"
        or verify.get("expected_sha256") != container_sha
        or verify.get("expected_size") != container_size
        or launch.get("id") != "retrolarium.project.launch"
        or launch.get("platform") != "snes"
        or launch.get("default_machine") != "snes"
        or launch.get("supported_machines") != ["snes", "snespal"]
        or launch.get("supported_modes") != ["interactive-plan", "smoke"]
    ):
        raise ContractError("invalid SNES project operation contract")
    _validate_build_runner(root, manifest, build, checked=checked, suite="nes", recipe="ca65-ld65-v1")

    verification = _mapping(manifest.get("verification"), "verification")
    if verify_rebuilt and verification.get("status") == "exact":
        rebuilt = artifact_path(root, verify.get("artifact"))
        if (
            not rebuilt.is_file()
            or rebuilt.stat().st_size != container_size
            or _sha256(rebuilt) != container_sha
            or verification.get("original_sha256") != container_sha
            or verification.get("rebuilt_sha256") != container_sha
        ):
            raise ContractError("rebuilt SNES ROM no longer matches exact verification")


def validate_disassembly_manifest(manifest: dict[str, Any], root: Path, *, verify_rebuilt: bool = True) -> None:
    schema = manifest.get("schema")
    if schema == "retrolarium.nes.disassembly":
        validate_nes_disassembly_manifest(manifest, root, verify_rebuilt=verify_rebuilt)
    elif schema == "retrolarium.megadrive.disassembly":
        validate_megadrive_disassembly_manifest(manifest, root, verify_rebuilt=verify_rebuilt)
    elif schema == "retrolarium.snes.disassembly":
        validate_snes_disassembly_manifest(manifest, root, verify_rebuilt=verify_rebuilt)
    else:
        raise ContractError("unsupported disassembly manifest schema")


def load_disassembly_manifest(path: Path, *, verify_rebuilt: bool = True) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ContractError(f"cannot read disassembly manifest: {exc}") from exc
    manifest = _mapping(value, "manifest")
    validate_disassembly_manifest(manifest, path.resolve().parent, verify_rebuilt=verify_rebuilt)
    return manifest
