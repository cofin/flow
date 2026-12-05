"""Markdown prose and fenced-example analyzer reusing ``tools.prose.ProseLinter``."""

import re

from tools.health.catalog import RULES_BY_CODE, effective_level
from tools.health.models import (
    FileAnalysis,
    Finding,
    HealthConfig,
    Language,
    RuleLevel,
)
from tools.prose import ProseLinter

__all__ = ("analyze_markdown",)

_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})\s*([A-Za-z0-9_+-]*)")
_HEADING_COUNT_RE = re.compile(
    r"^#{1,6}\s+(?:\d+-(?:Layer|Point|Term|Stage|Tier|Way|Pillar|Boundary|Step|Phase|Axis)\b|\d+\s+(?:Pillars|Tiers|Stages|Layers)\b)",
    re.IGNORECASE,
)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_RST_ROLE_RE = re.compile(r":(?:py:)?(?:class|func|meth|attr|mod|exc|data|const|obj|ref):`[^`]+`")
_CEREMONY_RE = re.compile(
    r"\[ai-review-remediation:[A-Za-z0-9_.:-]+\]|\btest_task_\d+_\d+_[A-Za-z0-9_]*\b|"
    r"\b(?:ORA|OBS|SEC|AUD|REM)-\d{3,4}\b"
)
_PRAGMA_SKIP_FENCE_RE = re.compile(r"(?:#|//)\s*pragma:\s*(?:prerelease|legacy)-example\b", re.IGNORECASE)
_AI_SLOP_RE = re.compile(
    r"\b(?:seamless(?:ly)?|unlock(?:s|ing)?\s+the\s+power|game[- ]chang(?:er|ing)|"
    r"delve\s+into|engineering\s+lawbooks?|memory-keeper|zombie\s+tables?|"
    r"anti-sycophancy|canonical\s+invariants?)\b",
    re.IGNORECASE,
)
_PY_FUTURE_RE = re.compile(r"^\s*from\s+__future__\s+import\s+annotations\b")
_TS_ANY_RE = re.compile(r":\s*any\b(?:\s*\[\s*\])?")
_EMPTY_CATCH_RE = re.compile(r"\bcatch\s*(?:\([^)]*\))?\s*\{\s*\}")
_PY_BROAD_PASS_RE = re.compile(r"except\s+Exception(?:\s+as\s+\w+)?\s*:\s*\n\s*pass\b")


def analyze_markdown(
    file_path: str,
    source: str,
    config: HealthConfig,
    *,
    is_test: bool = False,
) -> FileAnalysis:
    """Analyze Markdown prose and fenced code snippets for plain wording and hygiene."""
    rel_path = file_path.replace("\\", "/")
    lines = source.splitlines()
    findings: list[Finding] = []
    retired_patterns = [(sym, re.compile(rf"\b{re.escape(sym)}\b")) for sym in config.retired_symbols if sym.strip()]
    rst_enabled = config.rst_in_markdown_docstrings or "rst-in-markdown-docstrings" in config.enabled_rules

    sloc = 0
    in_frontmatter = len(lines) > 0 and lines[0].strip() == "---"
    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_lang = ""
    fence_start = 0
    fence_buf: list[str] = []

    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if in_frontmatter:
            if idx > 1 and stripped == "---":
                in_frontmatter = False
            continue

        fence_match = _FENCE_RE.match(line)
        if not in_fence and fence_match:
            in_fence = True
            fence_char = fence_match.group(1)[0]
            fence_len = len(fence_match.group(1))
            fence_lang = fence_match.group(2).lower()
            fence_start = idx + 1
            fence_buf = []
            continue

        if in_fence:
            if stripped.startswith(fence_char * fence_len) and stripped.strip(fence_char) == "":
                _scan_fenced_snippet(rel_path, fence_lang, fence_start, fence_buf, config, findings)
                in_fence = False
                fence_buf = []
            else:
                fence_buf.append(line)
            continue

        if not stripped or stripped.startswith("<!--"):
            continue
        sloc += 1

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

        if rst_enabled and _RST_ROLE_RE.search(line):
            _emit(
                findings,
                "rst-in-markdown-docstrings",
                config,
                rel_path,
                idx,
                "Sphinx rST role found in Markdown document.",
                snippet=stripped,
                force_enable=True,
            )

        if _HEADING_COUNT_RE.match(stripped):
            _emit(
                findings,
                "prose-retired-term",
                config,
                rel_path,
                idx,
                "Avoid count-prefixed buzzword headings; use a plain semantic title.",
                snippet=stripped,
            )

        prose_only = _INLINE_CODE_RE.sub("", line)
        slop = _AI_SLOP_RE.search(prose_only)
        if slop:
            _emit(
                findings,
                "prose-retired-term",
                config,
                rel_path,
                idx,
                f"Avoid filler phrasing `{slop.group(0)}`; state the concrete behavior.",
                snippet=stripped,
            )

        for term_label, pattern, replacement in ProseLinter.RETIRED_TERMS:
            if pattern.search(prose_only):
                _emit(
                    findings,
                    "prose-retired-term",
                    config,
                    rel_path,
                    idx,
                    f"Retired term `{term_label}` in prose. {replacement}",
                    snippet=stripped,
                )
                break

    return FileAnalysis(
        file_path=rel_path,
        language=Language.MARKDOWN,
        is_test=is_test,
        sloc=sloc,
        findings=tuple(findings),
    )


def _scan_fenced_snippet(
    rel_path: str,
    lang: str,
    start_line: int,
    buf: list[str],
    config: HealthConfig,
    findings: list[Finding],
) -> None:
    """Apply lightweight hygiene checks to fenced Python and TS/JS code blocks."""
    if not buf:
        return
    text = "\n".join(buf)
    if _PRAGMA_SKIP_FENCE_RE.search(buf[0]):
        return

    for sym in config.retired_symbols:
        clean = sym.strip()
        if not clean:
            continue
        pat = re.compile(rf"\b{re.escape(clean)}\b")
        for offset, line in enumerate(buf):
            if pat.search(line):
                _emit(
                    findings,
                    "retired-symbol",
                    config,
                    rel_path,
                    start_line + offset,
                    f"Fenced `{lang or 'code'}` snippet references retired symbol `{clean}`.",
                    symbol=clean,
                    snippet=line.strip(),
                    force_enable=True,
                )

    if lang in ("py", "python"):
        for match in _PY_BROAD_PASS_RE.finditer(text):
            offset = text.count("\n", 0, match.start())
            _emit(
                findings,
                "silent-broad-except",
                config,
                rel_path,
                start_line + offset,
                "Fenced Python snippet swallows `Exception` with `pass`.",
                snippet=buf[offset].strip(),
            )
        if "no-future-annotations" in config.enabled_rules:
            for offset, line in enumerate(buf):
                if _PY_FUTURE_RE.match(line):
                    _emit(
                        findings,
                        "no-future-annotations",
                        config,
                        rel_path,
                        start_line + offset,
                        "Fenced Python snippet includes `from __future__ import annotations`.",
                        snippet=line.strip(),
                        force_enable=True,
                    )
    elif lang in ("ts", "tsx", "typescript", "js", "jsx", "javascript"):
        for offset, line in enumerate(buf):
            if _EMPTY_CATCH_RE.search(line):
                _emit(
                    findings,
                    "silent-broad-except",
                    config,
                    rel_path,
                    start_line + offset,
                    "Fenced JS/TS snippet uses an empty `catch {}` block.",
                    snippet=line.strip(),
                )
            if lang in ("ts", "tsx", "typescript") and _TS_ANY_RE.search(line):
                _emit(
                    findings,
                    "internal-any",
                    config,
                    rel_path,
                    start_line + offset,
                    "Fenced TypeScript snippet uses `: any`.",
                    snippet=line.strip(),
                )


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
    """Append a normalized Markdown finding when active."""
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
            language=Language.MARKDOWN,
            file_path=file_path,
            line=line,
            message=message,
            symbol=symbol,
            snippet=snippet[:140],
            fix_hint=spec.fix_hint,
        )
    )
