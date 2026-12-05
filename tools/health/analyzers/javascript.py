"""JavaScript/TypeScript structural analyzer plus Oxlint and Biome JSON adapters."""

import re
from fnmatch import fnmatch
from pathlib import Path

from tools.health.catalog import RULES_BY_CODE, effective_level
from tools.health.models import (
    Dimension,
    FileAnalysis,
    Finding,
    HealthConfig,
    Language,
    RuleLevel,
    TypeCoverage,
)
from tools.health.serialization import decode_json

__all__ = (
    "analyze_javascript",
    "parse_biome_json",
    "parse_oxlint_json",
)

_NODE_BUILTINS = frozenset(
    {
        "assert",
        "async_hooks",
        "buffer",
        "child_process",
        "cluster",
        "console",
        "constants",
        "crypto",
        "dgram",
        "diagnostics_channel",
        "dns",
        "domain",
        "events",
        "fs",
        "fs/promises",
        "http",
        "http2",
        "https",
        "inspector",
        "module",
        "net",
        "os",
        "path",
        "path/posix",
        "path/win32",
        "perf_hooks",
        "process",
        "punycode",
        "querystring",
        "readline",
        "readline/promises",
        "repl",
        "stream",
        "stream/promises",
        "stream/web",
        "string_decoder",
        "timers",
        "timers/promises",
        "tls",
        "tty",
        "url",
        "util",
        "v8",
        "vm",
        "worker_threads",
        "zlib",
    }
)
_IMPORT_RE = re.compile(
    r"""(?:import\s+(?:type\s+)?(?:[^'"]*?\s+from\s+)?|require\s*\(\s*|export\s+[^'"]*?\s+from\s+)['"]([^'"]+)['"]"""
)
_TESTING_MOD_RE = re.compile(
    r"^(?:vitest|jest|@testing-library/|node:test)$|(?:^|/)(?:testing|test-utils|testUtils|__mocks__)(?:/|$)"
)
_TS_IGNORE_RE = re.compile(r"//\s*@ts-(?:nocheck|ignore)\b")
_TS_ANY_RE = re.compile(r":\s*any\b(?:\s*\[\s*\])?")
_TS_UNSAFE_ASSERT_RE = re.compile(r"\bas\s+unknown\s+as\b|\bas\s+any\b")
_EMPTY_CATCH_RE = re.compile(r"\bcatch\s*(?:\([^)]*\))?\s*\{\s*\}")
_KEY_ALIAS_RE = re.compile(r"\b([A-Za-z_]\w*)(?:\?\.)?\.([A-Za-z_]\w*)\s*(?:\?\?|\|\|)\s*\1(?:\?\.)?\.([A-Za-z_]\w*)\b")
_COMPAT_ALIAS_RE = re.compile(r"^\s*(?:export\s+)?const\s+([A-Z][A-Za-z0-9_]*)\s*=\s*([A-Z][A-Za-z0-9_]*)\s*;?\s*$")
_PASS_THROUGH_RE = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_]\w*)\s*\(([^)]+)\)\s*(?::[^{]+)?\{\s*return\s+(?:await\s+)?([A-Za-z_][\w.]*)\s*\(([^)]+)\)\s*;?\s*\}\s*$"
)
_JSX_INDEX_KEY_RE = re.compile(r"\.map\s*\(\s*\([^,)]+,\s*([A-Za-z_]\w*)\s*\)\s*=>[^\n]*\bkey\s*=\s*\{\s*\1\s*\}")
_CONSOLE_LOG_RE = re.compile(r"\bconsole\.log\s*\(")
_JSON_DIRECT_RE = re.compile(r"\bJSON\.(?:stringify|parse)\s*\(")
_CEREMONY_RE = re.compile(
    r"\[ai-review-remediation:[A-Za-z0-9_.:-]+\]|\btest_task_\d+_\d+_[A-Za-z0-9_]*\b|"
    r"\b(?:ORA|OBS|SEC|AUD|REM)-\d{3,4}\b"
)
_REMEDIATION_TEST_RE = re.compile(
    r"(?:^|/).*(?:remediation|audit|task_\d+_\d+).*\.(?:test|spec)\.[cm]?[jt]sx?$",
    re.IGNORECASE,
)
_FN_DEF_RE = re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_]\w*)\s*\(([^)]*)\)")
_TEST_BLOCK_RE = re.compile(r"\b(?:it|test)\s*\(\s*['\"`]([^'\"`]+)['\"`]")
_ASSERT_RE = re.compile(r"\b(?:expect|assert)\s*[.(]|\btoThrow\b|\brejects\b")
_MOCK_CALL_RE = re.compile(r"\b(?:vi|jest)\.(?:fn|spyOn|mock)\s*\(")
_SLEEP_RE = re.compile(r"\bnew\s+Promise\s*\([^)]*setTimeout\s*\([^,]+,\s*[1-9]\d*")
_LOOP_LIT_RE = re.compile(r"\bfor\s*\(\s*(?:const|let)\s+[^)]+\bof\s*\[")


def analyze_javascript(
    file_path: str,
    source: str,
    config: HealthConfig,
    *,
    language: Language = Language.JAVASCRIPT,
    is_test: bool = False,
) -> FileAnalysis:
    """Analyze a JavaScript, TypeScript, JSX, or TSX module."""
    rel_path = file_path.replace("\\", "/")
    lines = source.splitlines()
    findings: list[Finding] = []
    is_ts = language == Language.TYPESCRIPT
    is_cli = rel_path.startswith("bin/") or "/bin/" in rel_path or rel_path.startswith("scripts/")
    is_integration = is_test and _in_any_dir(rel_path, config.integration_dirs)
    serializer_enabled = bool(config.serializer_module) or "bypassed-serializer" in config.enabled_rules
    is_serializer_self = bool(config.serializer_module) and config.serializer_module.replace(".", "/") in rel_path

    if is_test and _REMEDIATION_TEST_RE.search(rel_path):
        _emit(
            findings,
            "standalone-remediation-test",
            config,
            language,
            rel_path,
            1,
            f"Standalone remediation test `{rel_path}`.",
        )

    retired_patterns = [(sym, re.compile(rf"\b{re.escape(sym)}\b")) for sym in config.retired_symbols if sym.strip()]

    sloc = 0
    typed_slots = 0
    any_slots = 0
    untyped_slots = 0
    declared_types: set[str] = set()
    function_sloc: dict[str, tuple[int, int]] = {}
    in_block_comment = False

    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if in_block_comment:
            if "*/" in stripped:
                in_block_comment = False
            continue
        if stripped.startswith("/*"):
            if "*/" not in stripped[2:]:
                in_block_comment = True
            continue

        if _TS_IGNORE_RE.search(line):
            _emit(
                findings,
                "file-type-ignore",
                config,
                language,
                rel_path,
                idx,
                "TypeScript suppression comment (`@ts-nocheck` or `@ts-ignore`).",
                snippet=stripped,
            )

        ceremony = _CEREMONY_RE.search(line)
        if ceremony:
            _emit(
                findings,
                "leaked-ceremony",
                config,
                language,
                rel_path,
                idx,
                f"Leaked review ceremony marker `{ceremony.group(0)}`.",
                snippet=stripped,
            )

        for sym, pattern in retired_patterns:
            if pattern.search(line):
                _emit(
                    findings,
                    "retired-symbol",
                    config,
                    language,
                    rel_path,
                    idx,
                    f"References retired symbol `{sym}`.",
                    symbol=sym,
                    snippet=stripped,
                    force_enable=True,
                )

        if not stripped or stripped.startswith("//"):
            continue
        sloc += 1

        cls_match = re.match(r"^\s*(?:export\s+)?(?:class|function|interface|type)\s+([A-Z][A-Za-z0-9_]*)\b", line)
        if cls_match:
            declared_types.add(cls_match.group(1))

        fn_match = _FN_DEF_RE.match(line)
        if fn_match:
            fn_name = fn_match.group(1)
            function_sloc[fn_name] = (idx, 10)
            if is_ts and not is_test:
                params = [p.strip() for p in fn_match.group(2).split(",") if p.strip()]
                for param in params:
                    if ":" not in param:
                        untyped_slots += 1
                    elif _TS_ANY_RE.search(param):
                        any_slots += 1
                    else:
                        typed_slots += 1

        for imp_match in _IMPORT_RE.finditer(line):
            mod = imp_match.group(1)
            if mod in _NODE_BUILTINS:
                _emit(
                    findings,
                    "js-missing-node-protocol",
                    config,
                    language,
                    rel_path,
                    idx,
                    f"Bare Node builtin `{mod}`; import `node:{mod}` instead.",
                    symbol=mod,
                    snippet=stripped,
                )
            if not is_test and _TESTING_MOD_RE.search(mod):
                _emit(
                    findings,
                    "runtime-imports-testing",
                    config,
                    language,
                    rel_path,
                    idx,
                    f"Production module imports testing package `{mod}`.",
                    symbol=mod,
                    snippet=stripped,
                )
            for src_glob, banned_targets in config.forbidden_imports.items():
                if _match_glob(rel_path, src_glob) and any(mod == t or mod.startswith(f"{t}/") for t in banned_targets):
                    _emit(
                        findings,
                        "forbidden-import-edge",
                        config,
                        language,
                        rel_path,
                        idx,
                        f"Forbidden import `{mod}` for boundary `{src_glob}`.",
                        symbol=mod,
                        snippet=stripped,
                        force_enable=True,
                    )

        if not is_test:
            if serializer_enabled and not is_serializer_self and _JSON_DIRECT_RE.search(line):
                _emit(
                    findings,
                    "bypassed-serializer",
                    config,
                    language,
                    rel_path,
                    idx,
                    "Calls `JSON.parse`/`JSON.stringify` directly instead of shared serializer.",
                    snippet=stripped,
                    force_enable=True,
                )
            if _EMPTY_CATCH_RE.search(line):
                _emit(
                    findings,
                    "silent-broad-except",
                    config,
                    language,
                    rel_path,
                    idx,
                    "Empty `catch {}` block swallows failure silently.",
                    snippet=stripped,
                )
            alias_match = _COMPAT_ALIAS_RE.match(line)
            if alias_match and alias_match.group(1) != alias_match.group(2) and alias_match.group(2) in declared_types:
                _emit(
                    findings,
                    "compatibility-shim",
                    config,
                    language,
                    rel_path,
                    idx,
                    f"Alias `{alias_match.group(1)} = {alias_match.group(2)}` duplicates an existing symbol.",
                    symbol=alias_match.group(1),
                    snippet=stripped,
                )
            wrap_match = _PASS_THROUGH_RE.match(line)
            if wrap_match:
                p_names = [p.split(":", 1)[0].strip() for p in wrap_match.group(2).split(",") if p.strip()]
                c_names = [c.strip() for c in wrap_match.group(4).split(",") if c.strip()]
                if p_names and p_names == c_names:
                    _emit(
                        findings,
                        "pass-through-wrapper",
                        config,
                        language,
                        rel_path,
                        idx,
                        f"`{wrap_match.group(1)}` forwards identical arguments to `{wrap_match.group(3)}`.",
                        symbol=wrap_match.group(1),
                        snippet=stripped,
                    )
            key_match = _KEY_ALIAS_RE.search(line)
            if key_match and key_match.group(2) != key_match.group(3):
                _emit(
                    findings,
                    "key-alias-fallback",
                    config,
                    language,
                    rel_path,
                    idx,
                    f"Fallback alias `.{key_match.group(2)}` / `.{key_match.group(3)}` on `{key_match.group(1)}`.",
                    snippet=stripped,
                )
            if is_ts:
                if _TS_ANY_RE.search(line):
                    _emit(
                        findings,
                        "internal-any",
                        config,
                        language,
                        rel_path,
                        idx,
                        "TypeScript `: any` annotation disables type checking; prefer `unknown` or a concrete type.",
                        snippet=stripped,
                    )
                if _TS_UNSAFE_ASSERT_RE.search(line):
                    _emit(
                        findings,
                        "unsafe-ts-assertion",
                        config,
                        language,
                        rel_path,
                        idx,
                        "Unsafe type assertion (`as unknown as` or `as any`).",
                        snippet=stripped,
                    )
            if _JSX_INDEX_KEY_RE.search(line):
                _emit(
                    findings,
                    "jsx-array-index-key",
                    config,
                    language,
                    rel_path,
                    idx,
                    "JSX list `key` uses the `.map()` iteration index.",
                    snippet=stripped,
                )
            if not is_cli and _CONSOLE_LOG_RE.search(line):
                _emit(
                    findings,
                    "js-console-in-library",
                    config,
                    language,
                    rel_path,
                    idx,
                    "`console.log` called in a non-CLI module.",
                    snippet=stripped,
                )
        else:
            if is_integration and (
                config.ban_mock_in_integration or "mock-in-integration-test" in config.enabled_rules
            ):
                if _MOCK_CALL_RE.search(line):
                    _emit(
                        findings,
                        "mock-in-integration-test",
                        config,
                        language,
                        rel_path,
                        idx,
                        "Mocking helper used inside integration test.",
                        snippet=stripped,
                        force_enable=True,
                    )
            if _LOOP_LIT_RE.search(line):
                _emit(
                    findings,
                    "loop-without-parametrize",
                    config,
                    language,
                    rel_path,
                    idx,
                    "Test loops over a literal array; use `it.each` / `test.each`.",
                    snippet=stripped,
                )
            if _SLEEP_RE.search(line):
                _emit(
                    findings,
                    "real-sleep-in-test",
                    config,
                    language,
                    rel_path,
                    idx,
                    "Test sleeps using real `setTimeout`; prefer fake timers.",
                    snippet=stripped,
                )

    if not is_test:
        for match in re.finditer(r"\bcatch\s*(?:\([^)]*\))?\s*\{\s*\n\s*\}", source):
            line_no = source.count("\n", 0, match.start()) + 1
            _emit(
                findings,
                "silent-broad-except",
                config,
                language,
                rel_path,
                line_no,
                "Empty multiline `catch {}` block swallows failure silently.",
                snippet=lines[line_no - 1].strip() if line_no <= len(lines) else "",
            )
    else:
        _scan_js_test_blocks(rel_path, source, lines, config, language, findings)

    return FileAnalysis(
        file_path=rel_path,
        language=language,
        is_test=is_test,
        sloc=sloc,
        findings=tuple(findings),
        function_sloc=function_sloc,
        type_coverage=TypeCoverage(typed_slots=typed_slots, any_slots=any_slots, untyped_slots=untyped_slots),
    )


def parse_oxlint_json(raw_json: str, workspace: Path) -> tuple[Finding, ...]:
    """Ingest ``oxlint --format json`` diagnostics into shared ``Finding`` objects."""
    if not raw_json.strip():
        return ()
    try:
        payload = decode_json(raw_json)
    except ValueError:
        return ()
    items = payload.get("diagnostics") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return ()
    root = workspace.resolve()
    findings: list[Finding] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "oxlint")
        raw_file = str(item.get("filename") or "")
        rel = _relativize(raw_file, root)
        labels = item.get("labels") if isinstance(item.get("labels"), list) else []
        line = 1
        col = 1
        if labels and isinstance(labels[0], dict):
            span = labels[0].get("span")
            if isinstance(span, dict):
                line = int(span.get("line") or 1)
                col = int(span.get("column") or 1)
        lang = _js_lang_for_path(rel)
        sev = str(item.get("severity") or "warning").lower()
        weight = 1.0 if sev == "error" else 0.5
        findings.append(
            Finding(
                code=f"oxlint:{code}",
                dimension=_map_js_rule_dimension(code),
                level=RuleLevel.SCORED,
                weight=weight,
                language=lang,
                file_path=rel,
                line=line,
                column=col,
                message=str(item.get("message") or code),
                source="oxlint",
            )
        )
    return tuple(findings)


def parse_biome_json(raw_json: str, workspace: Path) -> tuple[Finding, ...]:
    """Ingest ``biome check --reporter=json`` diagnostics into shared ``Finding`` objects."""
    if not raw_json.strip():
        return ()
    try:
        payload = decode_json(raw_json)
    except ValueError:
        return ()
    items = payload.get("diagnostics") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return ()
    root = workspace.resolve()
    findings: list[Finding] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        category = str(item.get("category") or "biome")
        raw_loc = item.get("location")
        loc: dict[str, object] = raw_loc if isinstance(raw_loc, dict) else {}
        raw_path = loc.get("path")
        path_obj: dict[str, object] = raw_path if isinstance(raw_path, dict) else {}
        raw_file = str(path_obj.get("file") or "")
        if not raw_file:
            continue
        rel = _relativize(raw_file, root)
        lang = _js_lang_for_path(rel)
        line = _biome_line(loc)
        sev = str(item.get("severity") or "warning").lower()
        weight = 1.0 if sev in ("error", "fatal") else 0.5
        findings.append(
            Finding(
                code=f"biome:{category}",
                dimension=_map_js_rule_dimension(category),
                level=RuleLevel.SCORED,
                weight=weight,
                language=lang,
                file_path=rel,
                line=line,
                message=str(item.get("description") or category),
                source="biome",
            )
        )
    return tuple(findings)


def _scan_js_test_blocks(
    rel_path: str,
    source: str,
    lines: list[str],
    config: HealthConfig,
    language: Language,
    findings: list[Finding],
) -> None:
    """Detect test blocks with zero assertions or 4+ stacked mocks."""
    matches = list(_TEST_BLOCK_RE.finditer(source))
    for i, match in enumerate(matches):
        start = match.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(source)
        block = source[start:end]
        line_no = source.count("\n", 0, start) + 1
        title = match.group(1)
        snippet = lines[line_no - 1].strip() if line_no <= len(lines) else ""
        if not _ASSERT_RE.search(block):
            _emit(
                findings,
                "missing-assertion",
                config,
                language,
                rel_path,
                line_no,
                f"Test `{title}` contains no `expect` or `assert` calls.",
                symbol=title,
                snippet=snippet,
            )
        mock_hits = len(_MOCK_CALL_RE.findall(block))
        if mock_hits >= 4:
            _emit(
                findings,
                "stacked-mocks",
                config,
                language,
                rel_path,
                line_no,
                f"Test `{title}` stacks {mock_hits} mocks or spies.",
                symbol=title,
                snippet=snippet,
            )


def _emit(
    findings: list[Finding],
    code: str,
    config: HealthConfig,
    language: Language,
    file_path: str,
    line: int,
    message: str,
    *,
    symbol: str = "",
    snippet: str = "",
    force_enable: bool = False,
) -> None:
    """Append a normalized JS/TS finding when enabled."""
    spec = RULES_BY_CODE[code]
    enabled = config.enabled_rules | {code} if force_enable else config.enabled_rules
    level = effective_level(spec, overrides=config.level_overrides, disabled=config.disabled_rules, enabled=enabled)
    if level is None:
        return
    findings.append(
        Finding(
            code=spec.code,
            dimension=spec.dimension,
            level=level,
            weight=spec.weight if level != RuleLevel.ADVISORY else 0.0,
            language=language,
            file_path=file_path,
            line=line,
            message=message,
            symbol=symbol,
            snippet=snippet[:140],
            fix_hint=spec.fix_hint,
        )
    )


def _biome_line(loc: dict[str, object]) -> int:
    """Compute 1-based line number from Biome source span when available."""
    source_code = loc.get("sourceCode")
    span = loc.get("span")
    if isinstance(source_code, str) and isinstance(span, list) and span and isinstance(span[0], int):
        return source_code.count("\n", 0, min(span[0], len(source_code))) + 1
    return 1


def _map_js_rule_dimension(code: str) -> Dimension:
    """Map an Oxlint or Biome rule category to a shared ``Dimension``."""
    lower = code.lower()
    if any(tok in lower for tok in ("explicitany", "no-explicit-any", "typescript", "type")):
        return Dimension.TYPING
    if any(tok in lower for tok in ("import", "node", "restricted")):
        return Dimension.BOUNDARIES
    if any(tok in lower for tok in ("jest", "vitest", "test")):
        return Dimension.TESTS
    if any(tok in lower for tok in ("unused", "dead", "empty", "suspicious", "correctness")):
        return Dimension.CRUFT
    return Dimension.STRUCTURE


def _js_lang_for_path(path_str: str) -> Language:
    """Infer JavaScript vs TypeScript enum value from file extension."""
    suffix = Path(path_str).suffix.lower()
    return Language.TYPESCRIPT if suffix in (".ts", ".tsx", ".mts", ".cts") else Language.JAVASCRIPT


def _in_any_dir(rel_path: str, dirs: tuple[str, ...]) -> bool:
    """Return True if ``rel_path`` sits under one of ``dirs``."""
    norm = rel_path.lstrip("./")
    for prefix in dirs:
        clean = prefix.strip("/").replace("\\", "/")
        if norm == clean or norm.startswith(f"{clean}/"):
            return True
    return False


def _match_glob(rel_path: str, pattern: str) -> bool:
    """Match a relative path against a simple glob with optional ``**``."""
    norm = rel_path.lstrip("./")
    pat = pattern.replace("\\", "/").lstrip("./")
    return fnmatch(norm, pat) or ("**/" in pat and fnmatch(norm, pat.replace("**/", "")))


def _relativize(raw_file: str, root: Path) -> str:
    """Convert an absolute path string to workspace-relative POSIX form."""
    try:
        return Path(raw_file).resolve().relative_to(root).as_posix()
    except ValueError:
        return raw_file.replace("\\", "/")
