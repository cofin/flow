"""Mojo structural code-health analyzer."""

import re
from fnmatch import fnmatch

from tools.health.catalog import RULES_BY_CODE, effective_level
from tools.health.models import (
    FileAnalysis,
    Finding,
    HealthConfig,
    Language,
    RuleLevel,
    TypeCoverage,
)

__all__ = ("analyze_mojo",)

_PYTHON_INTEROP_RE = re.compile(r"^\s*(?:from\s+python\s+import\b|import\s+python\b)|\bPythonObject\b")
_IMPORT_RE = re.compile(r"^\s*(?:from\s+([A-Za-z_][\w.]*)\s+import\b|import\s+([A-Za-z_][\w.]*))")
_FN_DEF_RE = re.compile(r"^(\s*)(fn|def)\s+([A-Za-z_]\w*)\s*\(([^)]*)\)\s*(?:raises\s*)?(->\s*[^:]+)?\s*:")
_EXCEPT_RE = re.compile(r"^(\s*)except(?:\s+([A-Za-z_]\w*))?(?:\s+as\s+[A-Za-z_]\w*)?\s*:")
_LOOP_LIT_RE = re.compile(r"^\s*for\s+.+\bin\s*(?:\[|\()\s*[^\]\)]+,")
_ASSERT_RE = re.compile(r"\b(?:assert_equal|assert_true|assert_false|assert_raises|assert_almost_equal|assert)\b")
_SLEEP_RE = re.compile(r"\bsleep\s*\(\s*[1-9]\d*(?:\.\d+)?\s*\)|\bsleep\s*\(\s*0\.\d*[1-9]\d*\s*\)")
_CEREMONY_RE = re.compile(
    r"\[ai-review-remediation:[A-Za-z0-9_.:-]+\]|\btest_task_\d+_\d+_[A-Za-z0-9_]*\b|"
    r"\b(?:ORA|OBS|SEC|AUD|REM)-\d{3,4}\b"
)
_REMEDIATION_TEST_RE = re.compile(r"(?:^|/).*test_.*(?:remediation|audit|task_\d+_\d+).*\.(?:mojo|🔥)$", re.IGNORECASE)
_BINDING_PATH_RE = re.compile(r"(?:^|/)(?:bindings?|interop|py_bridge|python_bridge)(?:/|_|\.)", re.IGNORECASE)


def analyze_mojo(
    file_path: str,
    source: str,
    config: HealthConfig,
    *,
    is_test: bool = False,
) -> FileAnalysis:
    """Analyze a Mojo (``.mojo`` / ``.🔥``) source file."""
    rel_path = file_path.replace("\\", "/")
    lines = source.splitlines()
    findings: list[Finding] = []
    is_binding_module = bool(_BINDING_PATH_RE.search(rel_path))
    retired_patterns = [(sym, re.compile(rf"\b{re.escape(sym)}\b")) for sym in config.retired_symbols if sym.strip()]

    if is_test and _REMEDIATION_TEST_RE.search(rel_path):
        _emit(
            findings, "standalone-remediation-test", config, rel_path, 1, f"Standalone remediation test `{rel_path}`."
        )

    sloc = 0
    typed_slots = 0
    untyped_slots = 0
    private_fns: dict[str, int] = {}
    function_sloc: dict[str, tuple[int, int]] = {}
    test_blocks: list[tuple[str, int, int]] = []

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

        if not stripped or stripped.startswith("#"):
            continue
        sloc += 1

        imp = _IMPORT_RE.match(line)
        if imp:
            mod = imp.group(1) or imp.group(2) or ""
            top = mod.split(".", 1)[0]
            for src_glob, banned_targets in config.forbidden_imports.items():
                if _match_glob(rel_path, src_glob) and any(mod == t or top == t for t in banned_targets):
                    _emit(
                        findings,
                        "forbidden-import-edge",
                        config,
                        rel_path,
                        idx,
                        f"Forbidden import `{mod}` for boundary `{src_glob}`.",
                        symbol=mod,
                        snippet=stripped,
                        force_enable=True,
                    )

        if not is_test and not is_binding_module and _PYTHON_INTEROP_RE.search(line):
            _emit(
                findings,
                "mojo-python-interop-leak",
                config,
                rel_path,
                idx,
                "Uses Python interop (`python` / `PythonObject`) inside a compute module.",
                snippet=stripped,
            )

        fn_match = _FN_DEF_RE.match(line)
        if fn_match:
            indent_len = len(fn_match.group(1))
            kw = fn_match.group(2)
            fn_name = fn_match.group(3)
            raw_params = fn_match.group(4)
            ret_annot = fn_match.group(5)
            body_end = _block_end_line(lines, idx, indent_len)
            function_sloc[fn_name] = (idx, max(1, body_end - idx + 1))

            if indent_len == 0 and fn_name.startswith("_") and not fn_name.startswith("__") and not is_test:
                private_fns[fn_name] = idx

            if not is_test:
                params = [p.strip() for p in raw_params.split(",") if p.strip()]
                missing_param_type = False
                for p_idx, param in enumerate(params):
                    clean = param.split("=", 1)[0].strip()
                    if p_idx == 0 and clean in (
                        "self",
                        "borrowed self",
                        "inout self",
                        "mut self",
                        "read self",
                        "owned self",
                    ):
                        continue
                    if ":" in clean:
                        typed_slots += 1
                    else:
                        untyped_slots += 1
                        missing_param_type = True
                if ret_annot:
                    typed_slots += 1
                elif kw == "def":
                    untyped_slots += 1
                if kw == "def" and (missing_param_type or not ret_annot):
                    _emit(
                        findings,
                        "mojo-untyped-def",
                        config,
                        rel_path,
                        idx,
                        f"Untyped `def {fn_name}` omits parameter or return annotations; prefer `fn`.",
                        symbol=fn_name,
                        snippet=stripped,
                    )
            elif fn_name.startswith("test_"):
                test_blocks.append((fn_name, idx, body_end))

        if not is_test:
            exc_match = _EXCEPT_RE.match(line)
            if exc_match:
                exc_name = exc_match.group(2) or ""
                if exc_name in ("", "Error", "Exception"):
                    exc_indent = len(exc_match.group(1))
                    exc_end = _block_end_line(lines, idx, exc_indent)
                    exc_body = "\n".join(lines[idx:exc_end])
                    if "raise" not in exc_body:
                        if "print(" in exc_body:
                            _emit(
                                findings,
                                "weak-broad-except",
                                config,
                                rel_path,
                                idx,
                                "Broad exception handler logs only via `print` without re-raising.",
                                snippet=stripped,
                            )
                        else:
                            _emit(
                                findings,
                                "silent-broad-except",
                                config,
                                rel_path,
                                idx,
                                "Broad exception handler swallows error without logging or re-raising.",
                                snippet=stripped,
                            )
        else:
            if _LOOP_LIT_RE.match(line):
                _emit(
                    findings,
                    "loop-without-parametrize",
                    config,
                    rel_path,
                    idx,
                    "Test loops over a literal case collection.",
                    snippet=stripped,
                )
            if _SLEEP_RE.search(line):
                _emit(
                    findings,
                    "real-sleep-in-test",
                    config,
                    rel_path,
                    idx,
                    "Calls real wall-clock `sleep` inside a test.",
                    snippet=stripped,
                )

    for fn_name, def_line in private_fns.items():
        token_re = re.compile(rf"\b{re.escape(fn_name)}\b")
        hits = sum(len(token_re.findall(ln)) for i, ln in enumerate(lines, start=1) if i != def_line)
        if hits == 0:
            _emit(
                findings,
                "dead-private-symbol",
                config,
                rel_path,
                def_line,
                f"Private helper `{fn_name}` has no references in this file.",
                symbol=fn_name,
                snippet=lines[def_line - 1].strip(),
            )

    for t_name, t_start, t_end in test_blocks:
        body_text = "\n".join(lines[t_start:t_end])
        if not _ASSERT_RE.search(body_text):
            _emit(
                findings,
                "missing-assertion",
                config,
                rel_path,
                t_start,
                f"Mojo test `{t_name}` contains no assertion calls.",
                symbol=t_name,
                snippet=lines[t_start - 1].strip(),
            )

    return FileAnalysis(
        file_path=rel_path,
        language=Language.MOJO,
        is_test=is_test,
        sloc=sloc,
        findings=tuple(findings),
        function_sloc=function_sloc,
        type_coverage=TypeCoverage(typed_slots=typed_slots, untyped_slots=untyped_slots),
    )


def _block_end_line(lines: list[str], start_line: int, base_indent: int) -> int:
    """Return 1-based inclusive end line for an indentation-delimited Mojo block."""
    end = start_line
    for idx in range(start_line + 1, len(lines) + 1):
        raw = lines[idx - 1]
        if not raw.strip() or raw.strip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent <= base_indent:
            break
        end = idx
    return end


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
    """Append a normalized Mojo finding when active."""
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
            language=Language.MOJO,
            file_path=file_path,
            line=line,
            message=message,
            symbol=symbol,
            snippet=snippet[:140],
            fix_hint=spec.fix_hint,
        )
    )


def _match_glob(rel_path: str, pattern: str) -> bool:
    """Match a relative path against a simple glob with optional ``**``."""
    norm = rel_path.lstrip("./")
    pat = pattern.replace("\\", "/").lstrip("./")
    return fnmatch(norm, pat) or ("**/" in pat and fnmatch(norm, pat.replace("**/", "")))
