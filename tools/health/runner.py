"""Scan orchestration, file discovery, pragma suppression, and self-test runner."""

import os
import re
import subprocess
from collections.abc import Sequence
from dataclasses import replace
from fnmatch import fnmatch
from pathlib import Path

from tools.health.analyzers import (
    analyze_javascript,
    analyze_markdown,
    analyze_mojo,
    analyze_python,
    analyze_rust,
    analyze_sql,
    build_isinstance_probes,
    parse_biome_json,
    parse_clippy_json,
    parse_oxlint_json,
    parse_ruff_json,
    probe_eager_optional_imports,
)
from tools.health.catalog import RULES, RULES_BY_CODE, effective_level
from tools.health.config import DEFAULT_BASELINE_FILENAME, load_baseline, load_health_config, resolve_baseline_path
from tools.health.inspect_ops import classify_narrowing, open_oracle
from tools.health.lsp import byte_col_to_utf16
from tools.health.models import (
    FileAnalysis,
    Finding,
    HealthConfig,
    Language,
    RuleLevel,
    ScanReport,
    SuppressedFinding,
    ToolStatus,
)
from tools.health.scoring import build_report
from tools.health.tools_runner import find_cargo_manifest, resolve_tool

__all__ = (
    "analyze_file",
    "analyze_source",
    "collect_changed_lines",
    "detect_language",
    "is_test_path",
    "parse_ignore_pragmas",
    "run_scan",
    "run_self_test",
)

_EXT_TO_LANGUAGE: dict[str, Language] = {
    ".py": Language.PYTHON,
    ".pyi": Language.PYTHON,
    ".js": Language.JAVASCRIPT,
    ".mjs": Language.JAVASCRIPT,
    ".cjs": Language.JAVASCRIPT,
    ".jsx": Language.JAVASCRIPT,
    ".ts": Language.TYPESCRIPT,
    ".mts": Language.TYPESCRIPT,
    ".cts": Language.TYPESCRIPT,
    ".tsx": Language.TYPESCRIPT,
    ".rs": Language.RUST,
    ".mojo": Language.MOJO,
    ".🔥": Language.MOJO,
    ".sql": Language.SQL,
    ".md": Language.MARKDOWN,
}
_PRAGMA_RE = re.compile(
    r"(?:#|//|--)\s*flow:\s*ignore\[([A-Za-z0-9_*, -]+)\]\s*--\s*(.+?)\s*$",
    re.IGNORECASE,
)
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_SKIP_DIR_NAMES = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "dist",
        "build",
        "target",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".agents",
        "_agents",
    }
)


def detect_language(path: Path | str) -> Language | None:
    """Map a file path to its supported ``Language`` enum value."""
    return _EXT_TO_LANGUAGE.get(Path(path).suffix.lower())


def is_test_path(rel_path: str) -> bool:
    """Return True when ``rel_path`` represents a test file."""
    norm = rel_path.replace("\\", "/").lstrip("./")
    parts = norm.split("/")
    name = parts[-1].lower()
    if any(part in ("tests", "test", "__tests__", "spec") for part in parts[:-1]):
        return True
    if name.startswith("test_") or name == "conftest.py":
        return True
    return any(
        name.endswith(suffix)
        for suffix in (
            "_test.py",
            ".test.js",
            ".spec.js",
            ".test.mjs",
            ".test.ts",
            ".spec.ts",
            ".test.tsx",
            ".spec.tsx",
            ".test.jsx",
            ".spec.jsx",
            "_test.rs",
            "_test.mojo",
        )
    )


def parse_ignore_pragmas(source: str) -> dict[int, list[tuple[str, str]]]:
    """Parse ``flow: ignore[<rule-or-dim>] -- <reason>`` pragmas keyed by 1-based line."""
    pragmas: dict[int, list[tuple[str, str]]] = {}
    for idx, line in enumerate(source.splitlines(), start=1):
        match = _PRAGMA_RE.search(line)
        if not match:
            continue
        reason = match.group(2).strip()
        if len(reason) < 4:
            continue
        raw_targets = [tok.strip().lower() for tok in match.group(1).split(",") if tok.strip()]
        valid = [(tgt, reason) for tgt in raw_targets if tgt not in ("all", "*")]
        if valid:
            pragmas[idx] = valid
    return pragmas


def analyze_source(
    file_path: str,
    source: str,
    config: HealthConfig | None = None,
    *,
    language: Language | None = None,
    is_test: bool | None = None,
) -> FileAnalysis:
    """Analyze an in-memory source string and apply inline pragma suppressions."""
    cfg = config or HealthConfig()
    rel = file_path.replace("\\", "/")
    lang = language or detect_language(rel)
    if lang is None:
        return FileAnalysis(file_path=rel, language=Language.PYTHON, is_test=bool(is_test), sloc=0)
    test_flag = is_test_path(rel) if is_test is None else is_test

    if lang == Language.PYTHON:
        raw = analyze_python(rel, source, cfg, is_test=test_flag)
    elif lang in (Language.JAVASCRIPT, Language.TYPESCRIPT):
        raw = analyze_javascript(rel, source, cfg, language=lang, is_test=test_flag)
    elif lang == Language.RUST:
        raw = analyze_rust(rel, source, cfg, is_test=test_flag)
    elif lang == Language.MOJO:
        raw = analyze_mojo(rel, source, cfg, is_test=test_flag)
    elif lang == Language.SQL:
        raw = analyze_sql(rel, source, cfg, is_test=test_flag)
    else:
        raw = analyze_markdown(rel, source, cfg, is_test=test_flag)

    return _apply_pragmas(raw, parse_ignore_pragmas(source))


def analyze_file(
    path: Path,
    workspace: Path,
    config: HealthConfig,
) -> FileAnalysis | None:
    """Read and analyze one file beneath ``workspace``."""
    lang = detect_language(path)
    if lang is None:
        return None
    try:
        rel = path.resolve().relative_to(workspace.resolve()).as_posix()
    except ValueError:
        rel = path.as_posix()
    try:
        source = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return analyze_source(rel, source, config, language=lang)


def collect_changed_lines(workspace: Path, *, diff_base: str = "HEAD") -> dict[str, set[int]]:
    """Return workspace-relative file paths mapped to added or modified 1-based line numbers."""
    try:
        proc = subprocess.run(
            ["git", "diff", "--unified=0", "--no-color", diff_base],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0:
        return {}

    changed: dict[str, set[int]] = {}
    current_file: str | None = None
    for line in proc.stdout.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:].strip()
            changed.setdefault(current_file, set())
        elif line.startswith("@@ ") and current_file is not None:
            hunk = _HUNK_RE.match(line)
            if hunk:
                start = int(hunk.group(1))
                count = int(hunk.group(2) or "1")
                if count > 0:
                    changed[current_file].update(range(start, start + count))
    return changed


def run_scan(
    workspace: Path,
    paths: Sequence[str] = (),
    *,
    config: HealthConfig | None = None,
    explicit_packs: Sequence[str] = (),
    include_plugin_packs: bool = True,
    with_types: bool = True,
    with_native: bool = False,
    changed_only: bool = False,
    diff_base: str = "HEAD",
    languages: Sequence[str] = (),
    baseline_path: Path | None = None,
    min_score: int | None = None,
    fail_on_required: bool | None = None,
    explicit_zuban_bin: str | None = None,
    allow_ephemeral: bool | None = None,
    offline: bool = False,
    top_hotspots: int = 10,
    run_import_probe: bool = False,
) -> ScanReport:
    """Discover files, run analyzers plus optional Zuban/native tools, and score."""
    root = workspace.resolve()
    cfg = config or load_health_config(
        root,
        explicit_packs=explicit_packs,
        include_plugin_packs=include_plugin_packs,
        allow_ephemeral=allow_ephemeral,
    )
    if min_score is not None:
        cfg = replace(cfg, min_score=min_score)
    if fail_on_required is not None:
        cfg = replace(cfg, fail_on_required=fail_on_required)
    if allow_ephemeral is not None:
        cfg = replace(cfg, allow_ephemeral=allow_ephemeral)

    lang_filter = _normalize_lang_filter(languages)
    changed_map = collect_changed_lines(root, diff_base=diff_base) if changed_only else {}
    target_files = _discover_files(root, paths, cfg, lang_filter=lang_filter)
    if changed_only:
        target_files = [p for p in target_files if _workspace_rel(p, root) in changed_map]

    analyses: list[FileAnalysis] = []
    python_sources: list[tuple[Path, str, str]] = []
    for fpath in target_files:
        lang = detect_language(fpath)
        if lang is None:
            continue
        rel = _workspace_rel(fpath, root)
        try:
            source = fpath.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        analysis = analyze_source(rel, source, cfg, language=lang)
        if changed_only:
            allowed_lines = changed_map.get(rel, set())
            if allowed_lines:
                filtered = tuple(f for f in analysis.findings if f.line in allowed_lines)
                analysis = FileAnalysis(
                    file_path=analysis.file_path,
                    language=analysis.language,
                    is_test=analysis.is_test,
                    sloc=analysis.sloc,
                    findings=filtered,
                    suppressed=analysis.suppressed,
                    function_sloc=analysis.function_sloc,
                    type_coverage=analysis.type_coverage,
                )
        analyses.append(analysis)
        if lang == Language.PYTHON and not analysis.is_test:
            python_sources.append((fpath, rel, source))

    extra_findings: list[Finding] = []
    tool_statuses: list[ToolStatus] = []

    extra_findings.extend(_check_conftest_sprawl(root, target_files, cfg))

    if run_import_probe and cfg.eager_import_package and cfg.eager_import_bans:
        extra_findings.extend(probe_eager_optional_imports(root, cfg.eager_import_package, cfg.eager_import_bans, cfg))

    if with_types and python_sources:
        z_status, z_findings = _run_zuban_narrowing_pass(
            root,
            python_sources,
            cfg,
            explicit_zuban_bin=explicit_zuban_bin,
            offline=offline,
        )
        tool_statuses.append(z_status)
        if changed_only:
            z_findings = [f for f in z_findings if f.line in changed_map.get(f.file_path, set())]
        extra_findings.extend(z_findings)
    elif python_sources:
        tool_statuses.append(
            ToolStatus(name="zuban", language="python", status="skipped", detail="disabled via --no-types")
        )

    if with_native:
        native_statuses, native_findings = _run_native_tools(root, cfg, analyses, offline=offline)
        tool_statuses.extend(native_statuses)
        if changed_only:
            native_findings = [f for f in native_findings if f.line in changed_map.get(f.file_path, set())]
        extra_findings.extend(native_findings)

    resolved_baseline: Path | None = None
    if baseline_path is not None:
        resolved_baseline = resolve_baseline_path(workspace, baseline_path, explicit=True)
    elif cfg.baseline_path:
        resolved_baseline = resolve_baseline_path(workspace, cfg.baseline_path)
    elif (root / DEFAULT_BASELINE_FILENAME).is_file():
        resolved_baseline = resolve_baseline_path(workspace, DEFAULT_BASELINE_FILENAME)
    baseline_fps = load_baseline(resolved_baseline) if resolved_baseline is not None else set()

    return build_report(
        root=root.as_posix(),
        analyses=analyses,
        extra_findings=extra_findings,
        tools=tool_statuses,
        config=cfg,
        baseline_fingerprints=baseline_fps,
        changed_only=changed_only,
        top_hotspots=top_hotspots,
    )


def run_self_test() -> tuple[bool, list[str]]:
    """Verify every rule with ``sample_bad`` fires and its ``sample_good`` stays clean."""
    failures: list[str] = []
    checked = 0
    for spec in RULES:
        if not spec.sample_bad or not spec.sample_filename:
            continue
        checked += 1
        cfg = HealthConfig(
            enabled_rules=frozenset({spec.code}),
            no_future_annotations=("src/app/**",),
            forbidden_imports={"src/worker/**": ("click",)},
            eager_import_bans=("pyarrow",),
            serializer_module="myapp.serialization",
            retired_symbols=("LegacyFlagName",),
            inline_comments="scored" if spec.code == "inline-comment" else "off",
            nested_imports="scored" if spec.code == "nested-import" else "off",
            require_module_docstring=spec.code == "missing-module-docstring",
            require_dunder_all=spec.code == "missing-dunder-all",
            require_layout_order=spec.code in ("module-layout-order", "class-member-order"),
            require_slots=spec.code == "missing-slot-declaration",
            require_config_field_docstrings=spec.code == "missing-config-field-docstring",
            per_call_awaitable="required" if spec.code == "per-call-awaitable-branch" else "off",
            private_typing_guard=spec.code == "private-typing-import",
            ban_mock_in_integration=spec.code == "mock-in-integration-test",
            ban_json_column_suffix=spec.code == "sql-json-column-suffix",
            rst_in_markdown_docstrings=spec.code == "rst-in-markdown-docstrings",
        )
        bad_res = analyze_source(spec.sample_filename, spec.sample_bad, cfg)
        bad_codes = {f.code for f in bad_res.findings}
        if spec.code not in bad_codes:
            failures.append(f"FAIL {spec.code}: sample_bad did not trigger (got {sorted(bad_codes)})")
        if spec.sample_good:
            good_res = analyze_source(spec.sample_filename, spec.sample_good, cfg)
            good_codes = {f.code for f in good_res.findings}
            if spec.code in good_codes:
                failures.append(f"FAIL {spec.code}: sample_good triggered false positive")
    if not failures:
        return True, [f"PASS: verified {checked} rule proof fixtures."]
    return False, failures


def _apply_pragmas(analysis: FileAnalysis, pragmas: dict[int, list[tuple[str, str]]]) -> FileAnalysis:
    """Filter findings silenced by same-line or immediately-preceding-line pragmas."""
    if not pragmas or not analysis.findings:
        return analysis
    kept: list[Finding] = []
    suppressed: list[SuppressedFinding] = list(analysis.suppressed)
    for finding in analysis.findings:
        candidates = [
            *pragmas.get(finding.line, ()),
            *pragmas.get(finding.line - 1, ()),
        ]
        matched: tuple[str, str] | None = None
        for target, reason in candidates:
            if target in (finding.code.lower(), finding.dimension.value.lower()):
                matched = (target, reason)
                break
        if matched is not None:
            suppressed.append(
                SuppressedFinding(
                    code=finding.code,
                    file_path=finding.file_path,
                    line=finding.line,
                    reason=matched[1],
                    pragma_target=matched[0],
                )
            )
        else:
            kept.append(finding)
    return FileAnalysis(
        file_path=analysis.file_path,
        language=analysis.language,
        is_test=analysis.is_test,
        sloc=analysis.sloc,
        findings=tuple(kept),
        suppressed=tuple(suppressed),
        function_sloc=analysis.function_sloc,
        type_coverage=analysis.type_coverage,
    )


def _workspace_rel(path: Path, root: Path) -> str:
    """Return ``path`` relative to the resolved ``root``, or its absolute POSIX form when outside."""
    resolved = path.resolve()
    return resolved.relative_to(root).as_posix() if resolved.is_relative_to(root) else resolved.as_posix()


def _discover_files(
    root: Path,
    paths: Sequence[str],
    config: HealthConfig,
    *,
    lang_filter: set[Language],
) -> list[Path]:
    """Walk requested paths under ``root``, skipping excluded directories and globs."""
    roots = [root / p if not Path(p).is_absolute() else Path(p) for p in paths] if paths else [root]
    found: list[Path] = []
    seen: set[Path] = set()
    for base in roots:
        if base.is_file():
            resolved = base.resolve()
            lang = detect_language(resolved)
            if lang is not None and (not lang_filter or lang in lang_filter) and resolved not in seen:
                seen.add(resolved)
                found.append(resolved)
            continue
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIR_NAMES)
            for fname in sorted(filenames):
                full = Path(dirpath) / fname
                lang = detect_language(full)
                if lang is None or (lang_filter and lang not in lang_filter):
                    continue
                resolved = full.resolve()
                rel = _workspace_rel(resolved, root)
                if any(_match_glob(rel, pat) for pat in config.exclude):
                    continue
                if resolved not in seen:
                    seen.add(resolved)
                    found.append(resolved)
    return sorted(found)


def _check_conftest_sprawl(root: Path, files: Sequence[Path], config: HealthConfig) -> list[Finding]:
    """Enforce ``conftest-sprawl-ratchet`` when configured."""
    if config.max_conftest_files is None and not config.allowed_conftest:
        return []
    spec = RULES_BY_CODE["conftest-sprawl-ratchet"]
    level = effective_level(
        spec,
        overrides=config.level_overrides,
        disabled=config.disabled_rules,
        enabled=config.enabled_rules | {spec.code},
    )
    if level is None:
        return []
    conftests = sorted(_workspace_rel(p, root) for p in files if p.name == "conftest.py")
    findings: list[Finding] = []
    if config.allowed_conftest:
        allowed = {item.replace("\\", "/").lstrip("./") for item in config.allowed_conftest}
        for rel in conftests:
            if rel not in allowed:
                findings.append(
                    Finding(
                        code=spec.code,
                        dimension=spec.dimension,
                        level=level,
                        weight=spec.weight if level != RuleLevel.ADVISORY else 0.0,
                        language=Language.PYTHON,
                        file_path=rel,
                        line=1,
                        message=f"`{rel}` is not in `allowed_conftest`.",
                        fix_hint=spec.fix_hint,
                    )
                )
    if config.max_conftest_files is not None and len(conftests) > config.max_conftest_files:
        for rel in conftests[config.max_conftest_files :]:
            findings.append(
                Finding(
                    code=spec.code,
                    dimension=spec.dimension,
                    level=level,
                    weight=spec.weight if level != RuleLevel.ADVISORY else 0.0,
                    language=Language.PYTHON,
                    file_path=rel,
                    line=1,
                    message=f"Found {len(conftests)} `conftest.py` files (ratchet max: {config.max_conftest_files}).",
                    fix_hint=spec.fix_hint,
                )
            )
    return findings


def _run_zuban_narrowing_pass(
    root: Path,
    python_sources: list[tuple[Path, str, str]],
    config: HealthConfig,
    *,
    explicit_zuban_bin: str | None,
    offline: bool,
) -> tuple[ToolStatus, list[Finding]]:
    """Run batch Zuban hover checks for ``isinstance`` narrowing rules."""
    resolved_status = resolve_tool(
        "zuban",
        root,
        explicit_bin=explicit_zuban_bin,
        allow_ephemeral=config.allow_ephemeral,
        offline=offline,
    )
    if not resolved_status.command:
        return resolved_status, []
    client, err = open_oracle(
        root,
        mode=config.mode,
        explicit_bin=explicit_zuban_bin,
        allow_ephemeral=config.allow_ephemeral,
        offline=offline,
    )
    if client is None:
        return (
            ToolStatus(
                name="zuban",
                language="python",
                status="unavailable",
                command=resolved_status.command,
                install_hint=resolved_status.install_hint,
                detail=err,
            ),
            [],
        )
    findings: list[Finding] = []
    try:
        for fpath, rel, source in python_sources:
            probes = build_isinstance_probes(rel, source)
            if not probes:
                continue
            lines = source.splitlines()
            pragmas = parse_ignore_pragmas(source)
            uri = client.open_document(fpath, source, mask_ignores=True)
            for probe in probes:
                pre_info = client.hover(
                    uri, probe.pre_pos[0], byte_col_to_utf16(lines[probe.pre_pos[0]], probe.pre_pos[1])
                )
                true_info = (
                    client.hover(uri, probe.true_pos[0], byte_col_to_utf16(lines[probe.true_pos[0]], probe.true_pos[1]))
                    if probe.true_pos is not None
                    else None
                )
                false_info = (
                    client.hover(
                        uri, probe.false_pos[0], byte_col_to_utf16(lines[probe.false_pos[0]], probe.false_pos[1])
                    )
                    if probe.false_pos is not None
                    else None
                )
                if pre_info is None:
                    continue
                verdict, reason = classify_narrowing(
                    pre_info.type_text,
                    true_info.type_text if true_info else "",
                    false_info.type_text if false_info else "",
                    target_type=probe.target_type,
                    origin_is_local_any=probe.origin_is_local_any,
                )
                if verdict == "clean" or verdict not in RULES_BY_CODE:
                    continue
                if any(
                    tgt in (verdict, "typing")
                    for tgt, _ in (*pragmas.get(probe.line, ()), *pragmas.get(probe.line - 1, ()))
                ):
                    continue
                spec = RULES_BY_CODE[verdict]
                level = effective_level(
                    spec,
                    overrides=config.level_overrides,
                    disabled=config.disabled_rules,
                    enabled=config.enabled_rules,
                )
                if level is None:
                    continue
                findings.append(
                    Finding(
                        code=spec.code,
                        dimension=spec.dimension,
                        level=level,
                        weight=spec.weight if level != RuleLevel.ADVISORY else 0.0,
                        language=Language.PYTHON,
                        file_path=rel,
                        line=probe.line,
                        message=f"`isinstance({probe.variable}, {probe.target_type})`: {reason}.",
                        symbol=probe.symbol,
                        snippet=lines[probe.line - 1].strip()[:140],
                        fix_hint=spec.fix_hint,
                        source="zuban",
                    )
                )
            client.close_document(uri)
    except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
        return (
            ToolStatus(
                name="zuban",
                language="python",
                status="error",
                command=resolved_status.command,
                install_hint=resolved_status.install_hint,
                detail=str(exc),
            ),
            findings,
        )
    finally:
        client.close()
    return resolved_status, findings


def _run_native_tools(
    root: Path,
    config: HealthConfig,
    analyses: Sequence[FileAnalysis],
    *,
    offline: bool,
) -> tuple[list[ToolStatus], list[Finding]]:
    """Optionally invoke Ruff, Oxlint, Biome, and Clippy when configured in ``root``."""
    statuses: list[ToolStatus] = []
    findings: list[Finding] = []
    langs = {a.language for a in analyses}
    allowed = set(config.delegate_tools)

    if Language.PYTHON in langs and "ruff" in allowed:
        st = resolve_tool("ruff", root, allow_ephemeral=config.allow_ephemeral, offline=offline)
        statuses.append(st)
        if st.command:
            out = _run_cmd([*st.command, "check", "--output-format", "json", "."], root)
            if out:
                findings.extend(parse_ruff_json(out, root))

    if (Language.JAVASCRIPT in langs or Language.TYPESCRIPT in langs) and "oxlint" in allowed:
        has_ox = (root / ".oxlintrc.json").is_file() or (root / "oxlint.json").is_file()
        if has_ox:
            st = resolve_tool("oxlint", root, allow_ephemeral=config.allow_ephemeral, offline=offline)
            statuses.append(st)
            if st.command:
                out = _run_cmd([*st.command, "--format", "json", "."], root)
                if out:
                    findings.extend(parse_oxlint_json(out, root))

    if (Language.JAVASCRIPT in langs or Language.TYPESCRIPT in langs) and "biome" in allowed:
        has_biome = (root / "biome.json").is_file() or (root / "biome.jsonc").is_file()
        if has_biome:
            st = resolve_tool("biome", root, allow_ephemeral=config.allow_ephemeral, offline=offline)
            statuses.append(st)
            if st.command:
                out = _run_cmd([*st.command, "check", "--reporter=json", "."], root)
                if out:
                    findings.extend(parse_biome_json(out, root))

    if Language.RUST in langs and "clippy" in allowed:
        manifest = find_cargo_manifest(root)
        if manifest is not None:
            st = resolve_tool("clippy", root, allow_ephemeral=config.allow_ephemeral, offline=offline)
            statuses.append(st)
            if st.command:
                out = _run_cmd(
                    [*st.command, "--manifest-path", str(manifest), "--message-format=json", "--quiet"],
                    root,
                    timeout=60.0,
                )
                if out:
                    findings.extend(parse_clippy_json(out, root))

    return statuses, findings


def _run_cmd(cmd: list[str], cwd: Path, *, timeout: float = 30.0) -> str:
    """Execute a native linter and return stdout without failing on non-zero lint exit codes."""
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout or ""


def _normalize_lang_filter(raw: Sequence[str]) -> set[Language]:
    """Parse ``--lang`` flag aliases into ``Language`` values."""
    aliases = {
        "py": Language.PYTHON,
        "python": Language.PYTHON,
        "js": Language.JAVASCRIPT,
        "javascript": Language.JAVASCRIPT,
        "ts": Language.TYPESCRIPT,
        "typescript": Language.TYPESCRIPT,
        "rs": Language.RUST,
        "rust": Language.RUST,
        "mojo": Language.MOJO,
        "sql": Language.SQL,
        "md": Language.MARKDOWN,
        "markdown": Language.MARKDOWN,
    }
    selected: set[Language] = set()
    for item in raw:
        for part in str(item).split(","):
            key = part.strip().lower()
            if key in aliases:
                selected.add(aliases[key])
    return selected


def _match_glob(rel_path: str, pattern: str) -> bool:
    """Match a POSIX relative path against a simple glob with ``**``."""
    norm = rel_path.lstrip("./")
    pat = pattern.replace("\\", "/").lstrip("./")
    if fnmatch(norm, pat):
        return True
    if "**/" in pat and fnmatch(norm, pat.replace("**/", "")):
        return True
    if pat.endswith("/**"):
        prefix = pat[:-3]
        return norm == prefix or norm.startswith(f"{prefix}/")
    return False
