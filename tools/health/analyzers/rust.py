"""Rust structural analyzer and ``cargo clippy`` JSON diagnostic adapter."""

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
)
from tools.health.serialization import decode_json

__all__ = ("analyze_rust", "parse_clippy_json")

_USE_RE = re.compile(r"^\s*(?:pub\s+)?use\s+([A-Za-z_][A-Za-z0-9_:]*)")
_UNWRAP_RE = re.compile(r"\.(?:unwrap|expect)\s*\(")
_TODO_RE = re.compile(r"\b(?:todo|unimplemented)!\s*\(")
_DBG_RE = re.compile(r"\bdbg!\s*\(")
_ALLOW_DEAD_RE = re.compile(r"#!?\[\s*allow\s*\([^)]*\bdead_code\b[^)]*\)\s*\]")
_BROAD_ALLOW_RE = re.compile(r"#!?\[\s*allow\s*\([^)]*\b(?:warnings|clippy::all)\b[^)]*\)\s*\]")
_UNSAFE_BLOCK_RE = re.compile(r"\bunsafe\s*\{")
_SAFETY_COMMENT_RE = re.compile(r"//\s*SAFETY\s*:", re.IGNORECASE)
_CFG_TEST_RE = re.compile(r"#\[\s*cfg\s*\(\s*test\s*\)\s*\]")
_TEST_ATTR_RE = re.compile(r"#\[\s*(?:tokio::|async_std::)?test\b")
_BARE_IGNORE_RE = re.compile(r"#\[\s*ignore\s*\]")
_ASSERT_RE = re.compile(r"\b(?:assert|assert_eq|assert_ne|debug_assert|panic)!\s*\(")
_SHOULD_PANIC_RE = re.compile(r"#\[\s*should_panic\b")
_SLEEP_RE = re.compile(r"\b(?:thread::sleep|tokio::time::sleep|sleep)\s*\(")
_FN_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+([A-Za-z_]\w*)")
_CEREMONY_RE = re.compile(
    r"\[ai-review-remediation:[A-Za-z0-9_.:-]+\]|\btest_task_\d+_\d+_[A-Za-z0-9_]*\b|"
    r"\b(?:ORA|OBS|SEC|AUD|REM)-\d{3,4}\b"
)
_REMEDIATION_TEST_RE = re.compile(r"(?:^|/).*(?:remediation|audit|task_\d+_\d+).*\.rs$", re.IGNORECASE)


def analyze_rust(
    file_path: str,
    source: str,
    config: HealthConfig,
    *,
    is_test: bool = False,
) -> FileAnalysis:
    """Analyze a Rust source file while respecting ``#[cfg(test)]`` blocks."""
    rel_path = file_path.replace("\\", "/")
    lines = source.splitlines()
    findings: list[Finding] = []
    retired_patterns = [(sym, re.compile(rf"\b{re.escape(sym)}\b")) for sym in config.retired_symbols if sym.strip()]

    if is_test and _REMEDIATION_TEST_RE.search(rel_path):
        _emit(
            findings, "standalone-remediation-test", config, rel_path, 1, f"Standalone remediation test `{rel_path}`."
        )

    sloc = 0
    in_cfg_test = False
    cfg_test_brace_depth = 0
    pending_cfg_test = False
    pending_test_attr = False
    pending_should_panic = False
    active_test: tuple[str, int, bool, int] | None = None
    brace_depth = 0
    function_sloc: dict[str, tuple[int, int]] = {}
    current_fn = ""

    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        ceremony = _CEREMONY_RE.search(line)
        if ceremony:
            _emit(
                findings,
                "leaked-ceremony",
                config,
                rel_path,
                idx,
                f"Leaked review ceremony marker `{ceremony.group(0)}`.",
                symbol=current_fn,
                snippet=stripped,
            )
        for sym, pattern in retired_patterns:
            if pattern.search(line):
                _emit(
                    findings,
                    "retired-symbol",
                    config,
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

        if _CFG_TEST_RE.search(stripped):
            pending_cfg_test = True
        if _TEST_ATTR_RE.search(stripped):
            pending_test_attr = True
        if _SHOULD_PANIC_RE.search(stripped):
            pending_should_panic = True

        code_part = _strip_line_comment(line)
        opens = code_part.count("{")
        closes = code_part.count("}")

        cfg_test_item = pending_cfg_test
        if pending_cfg_test and opens > 0:
            in_cfg_test = True
            cfg_test_brace_depth = brace_depth
            pending_cfg_test = False
        elif pending_cfg_test and code_part.rstrip().endswith(";"):
            pending_cfg_test = False

        in_test_ctx = is_test or in_cfg_test or cfg_test_item or pending_test_attr or active_test is not None

        if _BARE_IGNORE_RE.search(stripped):
            _emit(
                findings,
                "rust-ignore-without-reason",
                config,
                rel_path,
                idx,
                'Bare `#[ignore]` lacks a reason string (`#[ignore = "..."]`).',
                symbol=current_fn,
                snippet=stripped,
            )

        if _BROAD_ALLOW_RE.search(stripped):
            _emit(
                findings,
                "rust-broad-allow",
                config,
                rel_path,
                idx,
                "Blanket `allow(warnings)` or `allow(clippy::all)` suppresses diagnostics.",
                symbol=current_fn,
                snippet=stripped,
            )

        fn_match = _FN_RE.match(line)
        if fn_match:
            current_fn = fn_match.group(1)
            function_sloc[current_fn] = (idx, 10)
            if pending_test_attr:
                active_test = (current_fn, idx, pending_should_panic, brace_depth)
                pending_test_attr = False
                pending_should_panic = False

        use_match = _USE_RE.match(code_part)
        if use_match:
            crate_path = use_match.group(1)
            root_crate = crate_path.split("::", 1)[0]
            for src_glob, banned_targets in config.forbidden_imports.items():
                if _match_glob(rel_path, src_glob) and any(
                    crate_path == t or root_crate == t or crate_path.startswith(f"{t}::") for t in banned_targets
                ):
                    _emit(
                        findings,
                        "forbidden-import-edge",
                        config,
                        rel_path,
                        idx,
                        f"Forbidden import `{crate_path}` for boundary `{src_glob}`.",
                        symbol=crate_path,
                        snippet=stripped,
                        force_enable=True,
                    )

        if not in_test_ctx:
            if _UNWRAP_RE.search(code_part):
                _emit(
                    findings,
                    "rust-unwrap-in-prod",
                    config,
                    rel_path,
                    idx,
                    "Calls `.unwrap()` or `.expect()` in non-test Rust code.",
                    symbol=current_fn,
                    snippet=stripped,
                )
            if _TODO_RE.search(code_part):
                _emit(
                    findings,
                    "rust-todo-macro",
                    config,
                    rel_path,
                    idx,
                    "Unfinished `todo!()` or `unimplemented!()` macro in production code.",
                    symbol=current_fn,
                    snippet=stripped,
                )
            if _ALLOW_DEAD_RE.search(stripped):
                _emit(
                    findings,
                    "rust-allow-dead-code",
                    config,
                    rel_path,
                    idx,
                    "Suppresses unused code warning with `#[allow(dead_code)]`.",
                    symbol=current_fn,
                    snippet=stripped,
                )
            if _DBG_RE.search(code_part):
                _emit(
                    findings,
                    "rust-debug-macro",
                    config,
                    rel_path,
                    idx,
                    "Leftover `dbg!()` macro in production Rust code.",
                    symbol=current_fn,
                    snippet=stripped,
                )
        else:
            if _SLEEP_RE.search(code_part):
                _emit(
                    findings,
                    "real-sleep-in-test",
                    config,
                    rel_path,
                    idx,
                    "Calls real wall-clock `sleep` inside a Rust test.",
                    symbol=current_fn,
                    snippet=stripped,
                )

        if _UNSAFE_BLOCK_RE.search(code_part):
            if not _has_safety_comment_above(lines, idx):
                _emit(
                    findings,
                    "rust-unsafe-without-safety",
                    config,
                    rel_path,
                    idx,
                    "`unsafe` block lacks an adjacent `// SAFETY:` justification comment.",
                    symbol=current_fn,
                    snippet=stripped,
                )

        if active_test is not None:
            t_name, t_line, t_asserted, t_depth = active_test
            if _ASSERT_RE.search(code_part):
                t_asserted = True
                active_test = (t_name, t_line, t_asserted, t_depth)

        brace_depth = max(0, brace_depth + opens - closes)
        if active_test is not None and closes > 0 and brace_depth <= active_test[3]:
            t_name, t_line, t_asserted, _ = active_test
            if not t_asserted:
                _emit(
                    findings,
                    "missing-assertion",
                    config,
                    rel_path,
                    t_line,
                    f"Rust test `{t_name}` contains no `assert!` macro or `#[should_panic]`.",
                    symbol=t_name,
                    snippet=lines[t_line - 1].strip() if t_line <= len(lines) else "",
                )
            active_test = None
        if in_cfg_test and closes > 0 and brace_depth <= cfg_test_brace_depth:
            in_cfg_test = False

    return FileAnalysis(
        file_path=rel_path,
        language=Language.RUST,
        is_test=is_test,
        sloc=sloc,
        findings=tuple(findings),
        function_sloc=function_sloc,
    )


def parse_clippy_json(raw_jsonl: str, workspace: Path) -> tuple[Finding, ...]:
    """Ingest ``cargo clippy --message-format=json`` JSONL compiler messages."""
    root = workspace.resolve()
    findings: list[Finding] = []
    for raw_line in raw_jsonl.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = decode_json(line)
        except ValueError:
            continue
        if not isinstance(payload, dict) or payload.get("reason") != "compiler-message":
            continue
        msg = payload.get("message")
        if not isinstance(msg, dict):
            continue
        level_str = str(msg.get("level") or "").lower()
        if level_str not in ("warning", "error"):
            continue
        code_obj = msg.get("code")
        code = str(code_obj.get("code") if isinstance(code_obj, dict) else "") or "clippy"
        raw_spans = msg.get("spans")
        spans: list[object] = raw_spans if isinstance(raw_spans, list) else []
        primary = next((s for s in spans if isinstance(s, dict) and s.get("is_primary")), None)
        if primary is None:
            continue
        rel = _relativize(str(primary.get("file_name") or ""), root)
        findings.append(
            Finding(
                code=f"clippy:{code}",
                dimension=_map_clippy_dimension(code),
                level=RuleLevel.SCORED,
                weight=1.0 if level_str == "error" else 0.5,
                language=Language.RUST,
                file_path=rel,
                line=int(primary.get("line_start") or 1),
                column=int(primary.get("column_start") or 1),
                message=str(msg.get("message") or code),
                source="clippy",
            )
        )
    return tuple(findings)


def _has_safety_comment_above(lines: list[str], line_no: int) -> bool:
    """Return True if a ``// SAFETY:`` comment appears on or immediately above ``line_no``."""
    start = max(1, line_no - 3)
    for probe in range(line_no, start - 1, -1):
        text = lines[probe - 1]
        if _SAFETY_COMMENT_RE.search(text):
            return True
        if probe < line_no and text.strip() and not text.strip().startswith("//") and not text.strip().startswith("#["):
            return False
    return False


def _strip_line_comment(line: str) -> str:
    """Strip a trailing ``//`` comment outside double quotes."""
    in_str = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if not in_str and ch == "/" and idx + 1 < len(line) and line[idx + 1] == "/":
            return line[:idx]
    return line


def _map_clippy_dimension(code: str) -> Dimension:
    """Map a Rust/Clippy lint code to a shared ``Dimension``."""
    lower = code.lower()
    if any(tok in lower for tok in ("unsafe", "transmute", "cast", "ptr")):
        return Dimension.TYPING
    if any(tok in lower for tok in ("dead_code", "unused", "unwrap", "expect", "redundant", "todo")):
        return Dimension.CRUFT
    if "import" in lower:
        return Dimension.BOUNDARIES
    return Dimension.STRUCTURE


def _emit(
    findings: list[Finding],
    code: str,
    config: HealthConfig,
    file_path: str,
    line: int,
    message: str,
    *,
    symbol: str = "",
    snippet: str = "",
    force_enable: bool = False,
) -> None:
    """Append a normalized Rust finding when active."""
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
            language=Language.RUST,
            file_path=file_path,
            line=line,
            message=message,
            symbol=symbol,
            snippet=snippet[:140],
            fix_hint=spec.fix_hint,
        )
    )


def _match_glob(rel_path: str, pattern: str) -> bool:
    """Match relative path against a simple glob with optional ``**``."""
    norm = rel_path.lstrip("./")
    pat = pattern.replace("\\", "/").lstrip("./")
    return fnmatch(norm, pat) or ("**/" in pat and fnmatch(norm, pat.replace("**/", "")))


def _relativize(raw_file: str, root: Path) -> str:
    """Normalize a Clippy file path relative to ``root``."""
    try:
        return Path(raw_file).resolve().relative_to(root).as_posix()
    except ValueError:
        return raw_file.replace("\\", "/")
