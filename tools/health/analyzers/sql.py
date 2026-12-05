"""SQL structural analyzer using optional ``sqlglot`` with stdlib fallback."""

import importlib
import re
from typing import Any

from tools.health.catalog import RULES_BY_CODE, effective_level
from tools.health.models import (
    FileAnalysis,
    Finding,
    HealthConfig,
    Language,
    RuleLevel,
)

__all__ = ("analyze_sql",)

try:
    _SQLGLOT: Any = importlib.import_module("sqlglot")
    _SQLGLOT_EXP: Any = importlib.import_module("sqlglot.expressions")
    _SQLGLOT_ERRORS: Any = importlib.import_module("sqlglot.errors")
    _SQLGLOT_ERR_TYPE: type[BaseException] = _SQLGLOT_ERRORS.SqlglotError
except (ImportError, AttributeError):
    _SQLGLOT = None
    _SQLGLOT_EXP = None
    _SQLGLOT_ERR_TYPE = ValueError

_CTE_HEAD_RE = re.compile(r"(?:\bWITH(?:\s+RECURSIVE)?\s+|,\s*)([A-Za-z_][\w$]*)\s+AS\s*\(", re.IGNORECASE)
_JSON_COL_RE = re.compile(r"\b([A-Za-z_][\w]*_json)\s+(?:JSONB|JSON)\b", re.IGNORECASE)
_SELECT_KW_RE = re.compile(r"\bSELECT\b", re.IGNORECASE)
_FROM_KW_RE = re.compile(r"\bFROM\b", re.IGNORECASE)
_LINE_COMMENT_RE = re.compile(r"--[^\n]*")
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)


def analyze_sql(
    file_path: str,
    source: str,
    config: HealthConfig,
    *,
    is_test: bool = False,
) -> FileAnalysis:
    """Analyze SQL queries and DDL for empty CTEs, correlated scalar subqueries, and naming."""
    rel_path = file_path.replace("\\", "/")
    lines = source.splitlines()
    findings: list[Finding] = []
    sloc = sum(1 for ln in lines if ln.strip() and not ln.strip().startswith("--"))

    for sym in config.retired_symbols:
        clean = sym.strip()
        if not clean:
            continue
        pat = re.compile(rf"\b{re.escape(clean)}\b")
        for idx, ln in enumerate(lines, start=1):
            if pat.search(ln):
                _emit(
                    findings,
                    "retired-symbol",
                    config,
                    rel_path,
                    idx,
                    f"References retired symbol `{clean}`.",
                    symbol=clean,
                    snippet=ln.strip(),
                    force_enable=True,
                )

    for match in _CTE_HEAD_RE.finditer(source):
        open_idx = match.end() - 1
        close_idx = _matching_paren(source, open_idx)
        if close_idx is None:
            continue
        body = source[open_idx + 1 : close_idx]
        stripped_body = _strip_comments(body).strip()
        if not stripped_body:
            line_no = source.count("\n", 0, match.start()) + 1
            _emit(
                findings,
                "sql-comment-only-cte",
                config,
                rel_path,
                line_no,
                f"CTE `{match.group(1)}` contains only comments or whitespace.",
                symbol=match.group(1),
                snippet=lines[line_no - 1].strip() if line_no <= len(lines) else "",
            )

    if config.ban_correlated_scalar_subquery:
        subquery_lines = _find_scalar_select_subqueries(source)
        for line_no in subquery_lines:
            _emit(
                findings,
                "sql-correlated-scalar-subquery",
                config,
                rel_path,
                line_no,
                "Scalar subquery inside `SELECT` projection list; rewrite as a `LEFT JOIN` or derived join.",
                snippet=lines[line_no - 1].strip() if line_no <= len(lines) else "",
            )

    if config.ban_json_column_suffix or "sql-json-column-suffix" in config.enabled_rules:
        for match in _JSON_COL_RE.finditer(_mask_comments(source)):
            line_no = source.count("\n", 0, match.start()) + 1
            col_name = match.group(1)
            _emit(
                findings,
                "sql-json-column-suffix",
                config,
                rel_path,
                line_no,
                f"JSON column `{col_name}` has redundant `_json` suffix.",
                symbol=col_name,
                snippet=lines[line_no - 1].strip() if line_no <= len(lines) else "",
                force_enable=True,
            )

    return FileAnalysis(
        file_path=rel_path,
        language=Language.SQL,
        is_test=is_test,
        sloc=sloc,
        findings=tuple(findings),
    )


def _find_scalar_select_subqueries(source: str) -> list[int]:
    """Return 1-based line numbers of scalar subqueries inside ``SELECT`` lists."""
    if _SQLGLOT is not None and _SQLGLOT_EXP is not None:
        ast_lines = _find_scalar_via_sqlglot(source)
        if ast_lines is not None:
            return ast_lines
    return _find_scalar_via_scanner(source)


def _find_scalar_via_sqlglot(source: str) -> list[int] | None:
    """Use ``sqlglot`` AST inspection when installed, returning ``None`` on parse failure."""
    try:
        statements = _SQLGLOT.parse(source)
    except (_SQLGLOT_ERR_TYPE, ValueError, TypeError, AttributeError):
        return None
    hits: list[int] = []
    masked = _mask_comments(source)
    for stmt in statements:
        if stmt is None:
            continue
        for select_node in stmt.find_all(_SQLGLOT_EXP.Select):
            for proj in select_node.expressions:
                if proj.find(_SQLGLOT_EXP.Subquery) is not None or proj.find(_SQLGLOT_EXP.Select) is not None:
                    hits.extend(_find_scalar_via_scanner(masked))
                    return sorted(set(hits))
    return []


def _find_scalar_via_scanner(source: str) -> list[int]:
    """Scan masked SQL for ``(SELECT ...)`` appearing between ``SELECT`` and ``FROM``."""
    masked = _mask_comments(source)
    hits: set[int] = set()
    for sel in _SELECT_KW_RE.finditer(masked):
        idx = sel.end()
        depth = 0
        in_quote = False
        while idx < len(masked):
            ch = masked[idx]
            if ch == "'":
                in_quote = not in_quote
                idx += 1
                continue
            if in_quote:
                idx += 1
                continue
            if ch == "(":
                if depth == 0:
                    after = masked[idx + 1 :].lstrip()
                    if _SELECT_KW_RE.match(after):
                        hits.add(masked.count("\n", 0, idx) + 1)
                depth += 1
                idx += 1
                continue
            if ch == ")":
                if depth == 0:
                    break
                depth -= 1
                idx += 1
                continue
            if ch == ";" and depth == 0:
                break
            if depth == 0 and _FROM_KW_RE.match(masked, idx):
                break
            idx += 1
    return sorted(hits)


def _matching_paren(text: str, open_idx: int) -> int | None:
    """Return index of the matching ``)`` for ``text[open_idx] == '('``."""
    depth = 0
    in_quote = False
    for idx in range(open_idx, len(text)):
        ch = text[idx]
        if ch == "'":
            in_quote = not in_quote
            continue
        if in_quote:
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return idx
    return None


def _strip_comments(text: str) -> str:
    """Remove ``--`` and ``/* ... */`` SQL comments."""
    no_block = _BLOCK_COMMENT_RE.sub("", text)
    return _LINE_COMMENT_RE.sub("", no_block)


def _mask_comments(text: str) -> str:
    """Replace SQL comments with spaces while preserving newline offsets."""

    def _keep_newlines(match: re.Match[str]) -> str:
        return "".join("\n" if ch == "\n" else " " for ch in match.group(0))

    no_block = _BLOCK_COMMENT_RE.sub(_keep_newlines, text)
    return _LINE_COMMENT_RE.sub(_keep_newlines, no_block)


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
    """Append a normalized SQL finding when active."""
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
            language=Language.SQL,
            file_path=file_path,
            line=line,
            message=message,
            symbol=symbol,
            snippet=snippet[:140],
            fix_hint=spec.fix_hint,
        )
    )
