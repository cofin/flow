"""Python AST and tokenizer code-health analyzer plus Ruff JSON adapter."""

import ast
import io
import re
import subprocess
import sys
import tokenize
from collections import defaultdict
from dataclasses import dataclass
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
    "IsinstanceProbe",
    "analyze_python",
    "build_isinstance_probes",
    "parse_ruff_json",
    "probe_eager_optional_imports",
)

_CONTRAVARIANT_DUNDERS = frozenset(
    {
        "__eq__",
        "__ne__",
        "__lt__",
        "__le__",
        "__gt__",
        "__ge__",
        "__contains__",
        "__exit__",
        "__aexit__",
        "__set__",
        "__delete__",
        "__set_name__",
        "__subclasshook__",
        "__instancecheck__",
        "__subclasscheck__",
    }
)
_BOUNDARY_FN_PREFIXES = ("from_dict", "from_json", "decode_", "parse_", "deserialize_", "enc_hook", "dec_hook")
_REFLECTION_BUILTINS = frozenset({"getattr", "hasattr", "setattr", "delattr"})
_ALLOWED_REFLECTION_ATTRS = frozenset({"__name__", "__qualname__", "__module__", "__doc__", "__annotations__"})
_CONTAINER_TYPES = frozenset(
    {
        "list",
        "dict",
        "set",
        "frozenset",
        "defaultdict",
        "deque",
        "object",
        "Any",
        "List",
        "Dict",
        "Set",
        "Mapping",
        "MutableMapping",
        "Sequence",
        "MutableSequence",
    }
)
_SLOT_EXEMPT_BASES = frozenset(
    {
        "Exception",
        "BaseException",
        "Enum",
        "IntEnum",
        "StrEnum",
        "Flag",
        "IntFlag",
        "Protocol",
        "TypedDict",
        "NamedTuple",
        "Struct",
        "ABC",
    }
)
_FILE_IGNORE_RE = re.compile(
    r"#\s*(?:mypy:\s*ignore-errors|pyright:\s*ignore|zuban:\s*ignore-errors|"
    r"pytype:\s*skip-file|type:\s*ignore\s*$)",
    re.IGNORECASE,
)
_DIRECTIVE_COMMENT_RE = re.compile(
    r"^#\s*(?:!|-\*-|coding[:=]|noqa\b|type:\s*ignore|mypy:|pyright:|zuban:|"
    r"pytype:|pragma:|fmt:|isort:|ruff:|pylint:|bandit:|flow:\s*ignore)",
    re.IGNORECASE,
)
_CEREMONY_RE = re.compile(
    r"\[ai-review-remediation:[A-Za-z0-9_.:-]+\]|\btest_task_\d+_\d+_[A-Za-z0-9_]*\b|"
    r"\b(?:ORA|OBS|SEC|AUD|REM)-\d{3,4}\b"
)
_RST_ROLE_RE = re.compile(r":(?:py:)?(?:class|func|meth|attr|mod|exc|data|const|obj|ref):`[^`]+`")
_REMEDIATION_TEST_RE = re.compile(r"(?:^|/)(?:test_.*(?:remediation|audit|task_\d+_\d+).*)\.py$", re.IGNORECASE)
_TESTING_IMPORT_RE = re.compile(
    r"(?:^|\.)(?:testing|test_utils|test_helpers|fixtures)(?:\.|$)|^(?:pytest|unittest\.mock|factory|polyfactory)(?:\.|$)"
)
_MOCK_CTORS = frozenset({"Mock", "MagicMock", "AsyncMock", "NonCallableMock", "NonCallableMagicMock"})
_BROAD_EXCEPTS = frozenset({"Exception", "BaseException"})
_ASSERT_METHOD_PREFIXES = ("assert", "fail")
_LOG_TRACEBACK_NAMES = frozenset({"exception"})
_LOG_WEAK_NAMES = frozenset({"print", "debug", "info", "warning", "warn", "error", "critical"})
_RUFF_DIM_MAP: dict[str, tuple[Dimension, float]] = {
    "F": (Dimension.CRUFT, 0.75),
    "B": (Dimension.CRUFT, 0.75),
    "E": (Dimension.STRUCTURE, 0.35),
    "W": (Dimension.STRUCTURE, 0.25),
    "I": (Dimension.STRUCTURE, 0.25),
    "UP": (Dimension.TYPING, 0.35),
    "ANN": (Dimension.TYPING, 0.5),
    "PT": (Dimension.TESTS, 0.5),
    "SIM": (Dimension.CRUFT, 0.5),
    "RET": (Dimension.CRUFT, 0.35),
    "C90": (Dimension.STRUCTURE, 0.75),
    "PL": (Dimension.STRUCTURE, 0.5),
    "TID": (Dimension.BOUNDARIES, 0.75),
}


@dataclass(frozen=True, slots=True)
class IsinstanceProbe:
    """Recorded ``isinstance(x, T)`` coordinates queued for Zuban hover narrowing."""

    file_path: str
    line: int
    symbol: str
    variable: str
    target_type: str
    pre_pos: tuple[int, int]
    true_pos: tuple[int, int] | None
    false_pos: tuple[int, int] | None
    origin_is_local_any: bool = False


def analyze_python(
    file_path: str,
    source: str,
    config: HealthConfig,
    *,
    is_test: bool = False,
) -> FileAnalysis:
    """Analyze a Python module using ``ast`` and ``tokenize``."""
    lines = source.splitlines()
    findings: list[Finding] = []
    rel_path = file_path.replace("\\", "/")
    is_integration = is_test and _in_any_dir(rel_path, config.integration_dirs)
    is_unit = is_test and _in_any_dir(rel_path, config.unit_dirs)
    is_serializer_self = _is_serializer_file(rel_path, config.serializer_module)

    sloc = _scan_tokens(rel_path, source, lines, config, findings)
    _scan_text_rules(rel_path, lines, config, is_test=is_test, findings=findings)

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return FileAnalysis(
            file_path=rel_path, language=Language.PYTHON, is_test=is_test, sloc=sloc, findings=tuple(findings)
        )

    type_checking_nodes = _collect_type_checking_nodes(tree)
    _scan_module_level(
        rel_path, tree, lines, config, is_test=is_test, type_checking_nodes=type_checking_nodes, findings=findings
    )
    _scan_imports(
        rel_path,
        tree,
        lines,
        config,
        is_test=is_test,
        is_integration=is_integration,
        is_unit=is_unit,
        type_checking_nodes=type_checking_nodes,
        findings=findings,
    )

    function_sloc: dict[str, tuple[int, int]] = {}
    coverage_counts = [0, 0, 0]
    _scan_classes_and_functions(
        rel_path,
        tree,
        lines,
        config,
        is_test=is_test,
        is_integration=is_integration,
        is_serializer_self=is_serializer_self,
        function_sloc=function_sloc,
        coverage_counts=coverage_counts,
        findings=findings,
    )

    return FileAnalysis(
        file_path=rel_path,
        language=Language.PYTHON,
        is_test=is_test,
        sloc=sloc,
        findings=tuple(findings),
        function_sloc=function_sloc,
        type_coverage=TypeCoverage(
            typed_slots=coverage_counts[0],
            any_slots=coverage_counts[1],
            untyped_slots=coverage_counts[2],
        ),
    )


def build_isinstance_probes(file_path: str, source: str) -> tuple[IsinstanceProbe, ...]:
    """Collect ``if isinstance(x, T):`` probe sites for optional Zuban hover checks."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return ()
    rel_path = file_path.replace("\\", "/")
    local_any_vars = _collect_local_any_vars(tree)
    probes: list[IsinstanceProbe] = []

    def _visit(node: ast.AST, owner: str) -> None:
        for child in ast.iter_child_nodes(node):
            next_owner = owner
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                next_owner = f"{owner}.{child.name}" if owner else child.name
            elif isinstance(child, ast.ClassDef):
                next_owner = f"{owner}.{child.name}" if owner else child.name
            if isinstance(child, ast.If) and isinstance(child.test, ast.Call):
                call = child.test
                if (
                    isinstance(call.func, ast.Name)
                    and call.func.id == "isinstance"
                    and len(call.args) == 2
                    and isinstance(call.args[0], ast.Name)
                ):
                    var_node = call.args[0]
                    true_ref = _first_name_in_stmts(child.body, var_node.id)
                    false_ref = _first_name_in_stmts(child.orelse, var_node.id)
                    probes.append(
                        IsinstanceProbe(
                            file_path=rel_path,
                            line=child.lineno,
                            symbol=owner,
                            variable=var_node.id,
                            target_type=ast.unparse(call.args[1]),
                            pre_pos=(var_node.lineno - 1, var_node.col_offset),
                            true_pos=(true_ref.lineno - 1, true_ref.col_offset) if true_ref else None,
                            false_pos=(false_ref.lineno - 1, false_ref.col_offset) if false_ref else None,
                            origin_is_local_any=(owner, var_node.id) in local_any_vars,
                        )
                    )
            _visit(child, next_owner)

    _visit(tree, "")
    return tuple(probes)


def probe_eager_optional_imports(
    workspace: Path,
    package_name: str,
    banned_modules: tuple[str, ...],
    config: HealthConfig,
    *,
    python_executable: str | None = None,
    timeout: float = 10.0,
) -> tuple[Finding, ...]:
    """Run an isolated ``python -I`` import probe to catch transitive optional imports."""
    if not package_name or not banned_modules:
        return ()
    level = _active_level("eager-optional-import", config, force_enable=True)
    if level is None:
        return ()
    script = (
        "import importlib, sys\n"
        f"sys.path.insert(0, {str(workspace.resolve())!r})\n"
        f"importlib.import_module({package_name!r})\n"
        f"banned = {list(banned_modules)!r}\n"
        "loaded = [m for m in banned if any(k == m or k.startswith(m + '.') for k in sys.modules)]\n"
        "print('\\n'.join(loaded))\n"
    )
    try:
        proc = subprocess.run(
            [python_executable or sys.executable, "-I", "-c", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    if proc.returncode != 0:
        return ()
    found: list[Finding] = []
    for mod in (line.strip() for line in proc.stdout.splitlines() if line.strip()):
        spec = RULES_BY_CODE["eager-optional-import"]
        found.append(
            Finding(
                code=spec.code,
                dimension=spec.dimension,
                level=level,
                weight=spec.weight,
                language=Language.PYTHON,
                file_path=f"{package_name.replace('.', '/')}/__init__.py",
                line=1,
                message=f"Importing `{package_name}` eagerly loaded optional dependency `{mod}`.",
                symbol=mod,
                fix_hint=spec.fix_hint,
                source="import-probe",
            )
        )
    return tuple(found)


def parse_ruff_json(raw_json: str, workspace: Path) -> tuple[Finding, ...]:
    """Translate ``ruff check --output-format json`` output into normalized ``Finding`` objects."""
    if not raw_json.strip():
        return ()
    try:
        payload = decode_json(raw_json)
    except ValueError:
        return ()
    if not isinstance(payload, list):
        return ()
    root = workspace.resolve()
    findings: list[Finding] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "RUFF")
        raw_file = str(item.get("filename") or "")
        rel = _relativize(raw_file, root)
        raw_loc = item.get("location")
        loc: dict[str, object] = raw_loc if isinstance(raw_loc, dict) else {}
        row_val = loc.get("row")
        col_val = loc.get("column")
        line = int(row_val) if isinstance(row_val, (int, float, str)) else 1
        col = int(col_val) if isinstance(col_val, (int, float, str)) else 1
        dim, weight = _map_ruff_code(code)
        findings.append(
            Finding(
                code=f"ruff:{code}",
                dimension=dim,
                level=RuleLevel.SCORED,
                weight=weight,
                language=Language.PYTHON,
                file_path=rel,
                line=line,
                column=col,
                message=str(item.get("message") or code),
                source="ruff",
            )
        )
    return tuple(findings)


def _scan_tokens(
    rel_path: str,
    source: str,
    lines: list[str],
    config: HealthConfig,
    findings: list[Finding],
) -> int:
    """Count executable SLOC and flag file-wide ignores and inline comments via ``tokenize``."""
    code_lines: set[int] = set()
    skip_types = {
        tokenize.NL,
        tokenize.NEWLINE,
        tokenize.INDENT,
        tokenize.DEDENT,
        tokenize.COMMENT,
        tokenize.ENDMARKER,
        tokenize.ENCODING,
    }
    inline_mode = config.inline_comments
    inline_enabled = inline_mode in ("required", "scored", "advisory") or "inline-comment" in config.enabled_rules
    inline_level = _active_level("inline-comment", config, force_enable=inline_enabled)
    if inline_mode in ("required", "scored", "advisory") and "inline-comment" not in config.disabled_rules:
        inline_level = RuleLevel(inline_mode)

    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError, IndentationError):
        return sum(1 for ln in lines if ln.strip() and not ln.strip().startswith("#"))

    for tok in tokens:
        if tok.type == tokenize.COMMENT:
            text = tok.string.strip()
            lineno = tok.start[0]
            if lineno <= 5 and _FILE_IGNORE_RE.search(text):
                if "# type: ignore" not in text.lower() or tok.start[1] == 0:
                    _emit(
                        findings,
                        "file-type-ignore",
                        config,
                        rel_path,
                        lineno,
                        f"File-wide type-ignore directive `{text}`.",
                        snippet=_snippet(lines, lineno),
                    )
            if inline_level is not None and not _DIRECTIVE_COMMENT_RE.match(text):
                spec = RULES_BY_CODE["inline-comment"]
                findings.append(
                    Finding(
                        code=spec.code,
                        dimension=spec.dimension,
                        level=inline_level,
                        weight=spec.weight if inline_level != RuleLevel.ADVISORY else 0.0,
                        language=Language.PYTHON,
                        file_path=rel_path,
                        line=lineno,
                        column=tok.start[1] + 1,
                        message="Non-directive inline `#` comment; move rationale to docstring.",
                        snippet=_snippet(lines, lineno),
                        fix_hint=spec.fix_hint,
                    )
                )
        elif tok.type not in skip_types and tok.string.strip():
            code_lines.add(tok.start[0])
    return len(code_lines)


def _scan_text_rules(
    rel_path: str,
    lines: list[str],
    config: HealthConfig,
    *,
    is_test: bool,
    findings: list[Finding],
) -> None:
    """Check filename, leaked ceremony, retired symbols, and rST roles."""
    if is_test and _REMEDIATION_TEST_RE.search(rel_path):
        _emit(
            findings,
            "standalone-remediation-test",
            config,
            rel_path,
            1,
            f"Standalone audit or remediation test file `{rel_path}`.",
        )

    retired_patterns = [(sym, re.compile(rf"\b{re.escape(sym)}\b")) for sym in config.retired_symbols if sym.strip()]
    rst_enabled = config.rst_in_markdown_docstrings or "rst-in-markdown-docstrings" in config.enabled_rules

    for idx, line in enumerate(lines, start=1):
        ceremony = _CEREMONY_RE.search(line)
        if ceremony:
            _emit(
                findings,
                "leaked-ceremony",
                config,
                rel_path,
                idx,
                f"Leaked review ceremony marker `{ceremony.group(0)}`.",
                snippet=line.strip(),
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
                    snippet=line.strip(),
                    force_enable=True,
                )
        if rst_enabled and _RST_ROLE_RE.search(line):
            _emit(
                findings,
                "rst-in-markdown-docstrings",
                config,
                rel_path,
                idx,
                "Sphinx rST role found in Markdown docstring context.",
                snippet=line.strip(),
                force_enable=True,
            )


def _scan_module_level(
    rel_path: str,
    tree: ast.Module,
    lines: list[str],
    config: HealthConfig,
    *,
    is_test: bool,
    type_checking_nodes: set[int],
    findings: list[Finding],
) -> None:
    """Check module docstrings, ``__all__``, layout order, compat shims, and private helpers."""
    if not is_test and tree.body:
        if (
            config.require_module_docstring or "missing-module-docstring" in config.enabled_rules
        ) and not ast.get_docstring(tree):
            _emit(
                findings,
                "missing-module-docstring",
                config,
                rel_path,
                1,
                "Module is missing a top-level docstring.",
                force_enable=True,
            )
        has_all = any(
            isinstance(stmt, (ast.Assign, ast.AnnAssign)) and _assigns_name(stmt, "__all__") for stmt in tree.body
        )
        if (config.require_dunder_all or "missing-dunder-all" in config.enabled_rules) and not has_all:
            if not rel_path.endswith("/__main__.py") and rel_path != "__main__.py":
                _emit(
                    findings,
                    "missing-dunder-all",
                    config,
                    rel_path,
                    1,
                    "Module is missing an explicit `__all__` tuple.",
                    force_enable=True,
                )

    check_order = config.require_layout_order or "module-layout-order" in config.enabled_rules
    seen_private_def = False
    defined_types_or_fns: set[str] = set()
    private_fns: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    is_pkg_init = rel_path.endswith("/__init__.py") or rel_path == "__init__.py"

    for stmt in tree.body:
        if id(stmt) in type_checking_nodes:
            continue
        if isinstance(stmt, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            defined_types_or_fns.add(stmt.name)
            is_priv = stmt.name.startswith("_") and not stmt.name.startswith("__")
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and is_priv:
                private_fns[stmt.name] = stmt
            if is_priv:
                seen_private_def = True
            elif seen_private_def and check_order and not is_test:
                _emit(
                    findings,
                    "module-layout-order",
                    config,
                    rel_path,
                    stmt.lineno,
                    f"Public symbol `{stmt.name}` defined after a private `_` helper.",
                    symbol=stmt.name,
                    snippet=_snippet(lines, stmt.lineno),
                    force_enable=True,
                )
        elif isinstance(stmt, ast.Assign) and not is_pkg_init and not is_test:
            if len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name) and isinstance(stmt.value, ast.Name):
                lhs = stmt.targets[0].id
                rhs = stmt.value.id
                if lhs != rhs and rhs in defined_types_or_fns and not lhs.startswith("_"):
                    _emit(
                        findings,
                        "compatibility-shim",
                        config,
                        rel_path,
                        stmt.lineno,
                        f"Top-level alias `{lhs} = {rhs}` duplicates an existing symbol.",
                        symbol=lhs,
                        snippet=_snippet(lines, stmt.lineno),
                    )

    if private_fns and not is_test:
        _scan_private_helper_usage(rel_path, tree, lines, private_fns, config, findings)


def _scan_private_helper_usage(
    rel_path: str,
    tree: ast.Module,
    lines: list[str],
    private_fns: dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
    config: HealthConfig,
    findings: list[Finding],
) -> None:
    """Flag dead private functions and private helpers called only by a single class."""
    ref_counts: dict[str, int] = defaultdict(int)
    callers_by_fn: dict[str, set[str]] = defaultdict(set)

    def _walk(node: ast.AST, scope: str, skip_fn: str | None) -> None:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id in private_fns and node.id != skip_fn:
                ref_counts[node.id] += 1
                callers_by_fn[node.id].add(scope)
        for child in ast.iter_child_nodes(node):
            child_scope = scope
            child_skip = skip_fn
            if isinstance(child, ast.ClassDef):
                child_scope = f"class:{child.name}"
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and scope == "module":
                child_scope = f"fn:{child.name}"
                if child.name in private_fns:
                    child_skip = child.name
            _walk(child, child_scope, child_skip)

    _walk(tree, "module", None)

    for fn_name, fn_node in private_fns.items():
        if ref_counts[fn_name] == 0:
            _emit(
                findings,
                "dead-private-symbol",
                config,
                rel_path,
                fn_node.lineno,
                f"Private helper `{fn_name}` has no references in this module.",
                symbol=fn_name,
                snippet=_snippet(lines, fn_node.lineno),
            )
            continue
        scopes = callers_by_fn[fn_name]
        if len(scopes) == 1:
            only_scope = next(iter(scopes))
            if only_scope.startswith("class:"):
                cls_name = only_scope.split(":", 1)[1]
                _emit(
                    findings,
                    "single-class-module-helper",
                    config,
                    rel_path,
                    fn_node.lineno,
                    f"Private helper `{fn_name}` is only used by class `{cls_name}`.",
                    symbol=fn_name,
                    snippet=_snippet(lines, fn_node.lineno),
                )


def _scan_imports(
    rel_path: str,
    tree: ast.Module,
    lines: list[str],
    config: HealthConfig,
    *,
    is_test: bool,
    is_integration: bool,
    is_unit: bool,
    type_checking_nodes: set[int],
    findings: list[Finding],
) -> None:
    """Inspect top-level and nested imports for boundary contracts."""
    future_match = any(_match_glob(rel_path, pat) for pat in config.no_future_annotations)
    future_force = future_match or "no-future-annotations" in config.enabled_rules
    eager_bans = set(config.eager_import_bans)
    nested_mode = config.nested_imports
    nested_allow = any(_match_glob(rel_path, pat) for pat in config.nested_import_allowlist)
    nested_enabled = nested_mode in ("required", "scored", "advisory") or "nested-import" in config.enabled_rules
    is_typing_facade = rel_path.endswith("/typing.py") or rel_path == "typing.py"
    private_typing_enabled = config.private_typing_guard or "private-typing-import" in config.enabled_rules

    def _visit(node: ast.AST, in_func: bool, in_tc: bool) -> None:
        is_tc_here = in_tc or id(node) in type_checking_nodes
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if in_func and nested_enabled and not nested_allow and not is_tc_here:
                level = _active_level("nested-import", config, force_enable=True)
                if nested_mode in ("required", "scored", "advisory") and "nested-import" not in config.disabled_rules:
                    level = RuleLevel(nested_mode)
                if level is not None:
                    spec = RULES_BY_CODE["nested-import"]
                    findings.append(
                        Finding(
                            code=spec.code,
                            dimension=spec.dimension,
                            level=level,
                            weight=spec.weight if level != RuleLevel.ADVISORY else 0.0,
                            language=Language.PYTHON,
                            file_path=rel_path,
                            line=node.lineno,
                            message="Function-scoped import; move to module top level or `if TYPE_CHECKING:`.",
                            snippet=_snippet(lines, node.lineno),
                            fix_hint=spec.fix_hint,
                        )
                    )

            mod_names = _imported_modules(node)
            if isinstance(node, ast.ImportFrom) and node.module == "__future__":
                if any(alias.name == "annotations" for alias in node.names):
                    if future_match or (
                        "no-future-annotations" in config.enabled_rules and not config.no_future_annotations
                    ):
                        _emit(
                            findings,
                            "no-future-annotations",
                            config,
                            rel_path,
                            node.lineno,
                            "`from __future__ import annotations` is disallowed in runtime-introspected modules.",
                            snippet=_snippet(lines, node.lineno),
                            force_enable=future_force,
                        )

            for mod in mod_names:
                if not is_test and not is_tc_here and _TESTING_IMPORT_RE.search(mod):
                    _emit(
                        findings,
                        "runtime-imports-testing",
                        config,
                        rel_path,
                        node.lineno,
                        f"Production module imports testing dependency `{mod}`.",
                        symbol=mod,
                        snippet=_snippet(lines, node.lineno),
                    )
                if not in_func and not is_tc_here and eager_bans:
                    top = mod.split(".", 1)[0]
                    if mod in eager_bans or top in eager_bans:
                        _emit(
                            findings,
                            "eager-optional-import",
                            config,
                            rel_path,
                            node.lineno,
                            f"Optional dependency `{mod}` imported eagerly at module top level.",
                            symbol=mod,
                            snippet=_snippet(lines, node.lineno),
                            force_enable=True,
                        )
                if private_typing_enabled and not is_typing_facade and not is_test:
                    if mod == "_typing" or mod.endswith("._typing") or "._typing." in mod:
                        _emit(
                            findings,
                            "private-typing-import",
                            config,
                            rel_path,
                            node.lineno,
                            f"Direct import from private `{mod}` outside sibling `typing.py`.",
                            symbol=mod,
                            snippet=_snippet(lines, node.lineno),
                            force_enable=True,
                        )
                if is_integration and (
                    config.ban_mock_in_integration or "mock-in-integration-test" in config.enabled_rules
                ):
                    if mod.startswith("unittest.mock") or mod in ("mock", "pytest_mock"):
                        _emit(
                            findings,
                            "mock-in-integration-test",
                            config,
                            rel_path,
                            node.lineno,
                            f"Mocking module `{mod}` imported in integration test.",
                            symbol=mod,
                            snippet=_snippet(lines, node.lineno),
                            force_enable=True,
                        )
                if (
                    is_unit
                    and config.ban_app_in_unit
                    and (mod.endswith(".app") or mod.endswith(".asgi") or ".server." in mod)
                ):
                    _emit(
                        findings,
                        "forbidden-import-edge",
                        config,
                        rel_path,
                        node.lineno,
                        f"Unit test imports full application entrypoint `{mod}`.",
                        symbol=mod,
                        snippet=_snippet(lines, node.lineno),
                        force_enable=True,
                    )
                for src_glob, banned_targets in config.forbidden_imports.items():
                    if _match_glob(rel_path, src_glob):
                        top = mod.split(".", 1)[0]
                        if any(mod == tgt or top == tgt or mod.startswith(f"{tgt}.") for tgt in banned_targets):
                            _emit(
                                findings,
                                "forbidden-import-edge",
                                config,
                                rel_path,
                                node.lineno,
                                f"Forbidden import `{mod}` for boundary `{src_glob}`.",
                                symbol=mod,
                                snippet=_snippet(lines, node.lineno),
                                force_enable=True,
                            )

        for child in ast.iter_child_nodes(node):
            child_in_func = in_func or isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            _visit(child, child_in_func, is_tc_here)

    _visit(tree, False, False)


def _scan_classes_and_functions(
    rel_path: str,
    tree: ast.Module,
    lines: list[str],
    config: HealthConfig,
    *,
    is_test: bool,
    is_integration: bool,
    is_serializer_self: bool,
    function_sloc: dict[str, tuple[int, int]],
    coverage_counts: list[int],
    findings: list[Finding],
) -> None:
    """Analyze classes, methods, and functions for typing, cruft, structure, and test rules."""
    check_class_order = config.require_layout_order or "class-member-order" in config.enabled_rules
    check_slots = config.require_slots or "missing-slot-declaration" in config.enabled_rules
    check_cfg_docs = config.require_config_field_docstrings or "missing-config-field-docstring" in config.enabled_rules
    awaitable_mode = config.per_call_awaitable
    awaitable_enabled = (
        awaitable_mode in ("required", "scored", "advisory") or "per-call-awaitable-branch" in config.enabled_rules
    )
    awaitable_exempt = any(_match_glob(rel_path, pat) for pat in config.per_call_awaitable_exemptions)
    serializer_enabled = bool(config.serializer_module) or "bypassed-serializer" in config.enabled_rules

    def _visit_class(cls_node: ast.ClassDef, prefix: str) -> None:
        qual = f"{prefix}.{cls_node.name}" if prefix else cls_node.name
        if not is_test:
            _check_struct_gc_false(rel_path, cls_node, lines, config, findings)
            if check_slots:
                _check_slots(rel_path, cls_node, lines, config, findings)
            if check_cfg_docs and cls_node.name.endswith("Config"):
                _check_config_field_docs(rel_path, cls_node, lines, config, findings)
            if check_class_order:
                _check_class_member_order(rel_path, cls_node, lines, config, findings)
        for member in cls_node.body:
            if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                _visit_function(member, qual, is_method=True)
            elif isinstance(member, ast.ClassDef):
                _visit_class(member, qual)

    def _visit_function(fn_node: ast.FunctionDef | ast.AsyncFunctionDef, prefix: str, *, is_method: bool) -> None:
        qual = f"{prefix}.{fn_node.name}" if prefix else fn_node.name
        end_line = fn_node.end_lineno or fn_node.lineno
        function_sloc[qual] = (fn_node.lineno, max(1, end_line - fn_node.lineno + 1))

        if not is_test:
            _check_fn_annotations(
                rel_path,
                fn_node,
                qual,
                lines,
                config,
                is_method=is_method,
                coverage_counts=coverage_counts,
                findings=findings,
            )
            _check_pass_through_wrapper(rel_path, fn_node, qual, lines, config, is_method=is_method, findings=findings)

        _check_fn_body(
            rel_path,
            fn_node,
            qual,
            lines,
            config,
            is_test=is_test,
            is_integration=is_integration,
            is_serializer_self=is_serializer_self,
            serializer_enabled=serializer_enabled,
            awaitable_enabled=awaitable_enabled and not awaitable_exempt and not is_test,
            awaitable_mode=awaitable_mode,
            findings=findings,
        )

        if is_test and fn_node.name.startswith("test_"):
            _check_test_function(rel_path, fn_node, qual, lines, config, findings)

    for stmt in tree.body:
        if isinstance(stmt, ast.ClassDef):
            _visit_class(stmt, "")
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _visit_function(stmt, "", is_method=False)


def _check_struct_gc_false(
    rel_path: str,
    cls_node: ast.ClassDef,
    lines: list[str],
    config: HealthConfig,
    findings: list[Finding],
) -> None:
    """Flag ``msgspec.Struct(..., gc=False)`` containing mutable or object containers."""
    has_struct_base = any(_base_name(base) == "Struct" for base in cls_node.bases)
    has_gc_false = any(
        kw.arg == "gc" and isinstance(kw.value, ast.Constant) and kw.value.value is False for kw in cls_node.keywords
    )
    if not (has_struct_base and has_gc_false):
        return
    for stmt in cls_node.body:
        if isinstance(stmt, ast.AnnAssign) and _annotation_has_container(stmt.annotation):
            field_name = stmt.target.id if isinstance(stmt.target, ast.Name) else "field"
            _emit(
                findings,
                "struct-gc-false-container",
                config,
                rel_path,
                stmt.lineno,
                f"`{cls_node.name}.{field_name}` uses container type on `gc=False` Struct.",
                symbol=f"{cls_node.name}.{field_name}",
                snippet=_snippet(lines, stmt.lineno),
            )


def _check_slots(
    rel_path: str,
    cls_node: ast.ClassDef,
    lines: list[str],
    config: HealthConfig,
    findings: list[Finding],
) -> None:
    """Flag non-exempt runtime classes missing ``__slots__`` or ``slots=True``."""
    if any(_base_name(base) in _SLOT_EXEMPT_BASES for base in cls_node.bases):
        return
    if any(
        isinstance(stmt, (ast.Assign, ast.AnnAssign)) and _assigns_name(stmt, "__slots__") for stmt in cls_node.body
    ):
        return
    for dec in cls_node.decorator_list:
        if isinstance(dec, ast.Call):
            for kw in dec.keywords:
                if kw.arg == "slots" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                    return
    _emit(
        findings,
        "missing-slot-declaration",
        config,
        rel_path,
        cls_node.lineno,
        f"Class `{cls_node.name}` does not declare `__slots__` or `slots=True`.",
        symbol=cls_node.name,
        snippet=_snippet(lines, cls_node.lineno),
        force_enable=True,
    )


def _check_config_field_docs(
    rel_path: str,
    cls_node: ast.ClassDef,
    lines: list[str],
    config: HealthConfig,
    findings: list[Finding],
) -> None:
    """Flag public annotated fields on ``*Config`` classes lacking PEP 257 docstrings."""
    body = cls_node.body
    for idx, stmt in enumerate(body):
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            fname = stmt.target.id
            if fname.startswith("_"):
                continue
            next_stmt = body[idx + 1] if idx + 1 < len(body) else None
            has_doc = (
                isinstance(next_stmt, ast.Expr)
                and isinstance(next_stmt.value, ast.Constant)
                and isinstance(next_stmt.value.value, str)
            )
            if not has_doc:
                _emit(
                    findings,
                    "missing-config-field-docstring",
                    config,
                    rel_path,
                    stmt.lineno,
                    f"Config field `{cls_node.name}.{fname}` is missing a field docstring.",
                    symbol=f"{cls_node.name}.{fname}",
                    snippet=_snippet(lines, stmt.lineno),
                    force_enable=True,
                )


def _check_class_member_order(
    rel_path: str,
    cls_node: ast.ClassDef,
    lines: list[str],
    config: HealthConfig,
    findings: list[Finding],
) -> None:
    """Flag public methods defined after a private ``_`` method."""
    seen_private = False
    for stmt in cls_node.body:
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        is_dunder = stmt.name.startswith("__") and stmt.name.endswith("__")
        is_priv = stmt.name.startswith("_") and not is_dunder
        if is_priv:
            seen_private = True
        elif seen_private and not is_dunder:
            _emit(
                findings,
                "class-member-order",
                config,
                rel_path,
                stmt.lineno,
                f"Public method `{cls_node.name}.{stmt.name}` defined after a private `_` method.",
                symbol=f"{cls_node.name}.{stmt.name}",
                snippet=_snippet(lines, stmt.lineno),
                force_enable=True,
            )


def _check_fn_annotations(
    rel_path: str,
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
    qual: str,
    lines: list[str],
    config: HealthConfig,
    *,
    is_method: bool,
    coverage_counts: list[int],
    findings: list[Finding],
) -> None:
    """Measure annotation coverage and flag unguarded internal ``Any`` annotations."""
    is_override = any(_decorator_name(dec) == "override" for dec in fn_node.decorator_list)
    is_exempt_fn = (
        is_override or fn_node.name in _CONTRAVARIANT_DUNDERS or fn_node.name.startswith(_BOUNDARY_FN_PREFIXES)
    )
    all_args = [*fn_node.args.posonlyargs, *fn_node.args.args, *fn_node.args.kwonlyargs]
    if fn_node.args.vararg is not None:
        all_args.append(fn_node.args.vararg)
    if fn_node.args.kwarg is not None:
        all_args.append(fn_node.args.kwarg)

    for idx, arg in enumerate(all_args):
        if is_method and idx == 0 and arg.arg in ("self", "cls"):
            continue
        if arg.annotation is None:
            coverage_counts[2] += 1
        elif _is_bare_any(arg.annotation):
            coverage_counts[1] += 1
            if not is_exempt_fn:
                opaque_hint = ""
                if _param_is_opaque_object_safe(fn_node, arg.arg):
                    opaque_hint = " (`object` fits because no attributes or indexes are accessed)"
                _emit(
                    findings,
                    "internal-any",
                    config,
                    rel_path,
                    arg.lineno,
                    f"Parameter `{arg.arg}` in `{qual}` uses `: Any`{opaque_hint}.",
                    symbol=qual,
                    snippet=_snippet(lines, arg.lineno),
                )
        else:
            coverage_counts[0] += 1

    if fn_node.returns is None:
        coverage_counts[2] += 1
    elif _is_bare_any(fn_node.returns):
        coverage_counts[1] += 1
        if not is_exempt_fn:
            _emit(
                findings,
                "internal-any",
                config,
                rel_path,
                fn_node.lineno,
                f"Return type of `{qual}` uses `-> Any`.",
                symbol=qual,
                snippet=_snippet(lines, fn_node.lineno),
            )
    else:
        coverage_counts[0] += 1


def _check_pass_through_wrapper(
    rel_path: str,
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
    qual: str,
    lines: list[str],
    config: HealthConfig,
    *,
    is_method: bool,
    findings: list[Finding],
) -> None:
    """Flag single-statement forwarding wrappers with identical arguments."""
    if fn_node.decorator_list or fn_node.name.startswith("__"):
        return
    stmts = fn_node.body
    if (
        stmts
        and isinstance(stmts[0], ast.Expr)
        and isinstance(stmts[0].value, ast.Constant)
        and isinstance(stmts[0].value.value, str)
    ):
        stmts = stmts[1:]
    if len(stmts) != 1 or not isinstance(stmts[0], ast.Return):
        return
    ret_val = stmts[0].value
    if isinstance(ret_val, ast.Await):
        ret_val = ret_val.value
    if not isinstance(ret_val, ast.Call):
        return
    if ret_val.keywords:
        return
    expected_args = [a.arg for a in (*fn_node.args.posonlyargs, *fn_node.args.args)]
    if is_method and expected_args and expected_args[0] in ("self", "cls"):
        expected_args = expected_args[1:]
    if not expected_args or fn_node.args.kwonlyargs or fn_node.args.vararg or fn_node.args.kwarg:
        return
    if len(ret_val.args) != len(expected_args):
        return
    if all(isinstance(arg, ast.Name) and arg.id == exp for arg, exp in zip(ret_val.args, expected_args, strict=True)):
        _emit(
            findings,
            "pass-through-wrapper",
            config,
            rel_path,
            fn_node.lineno,
            f"`{qual}` forwards identical arguments unchanged to `{ast.unparse(ret_val.func)}`.",
            symbol=qual,
            snippet=_snippet(lines, fn_node.lineno),
        )


def _check_fn_body(
    rel_path: str,
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
    qual: str,
    lines: list[str],
    config: HealthConfig,
    *,
    is_test: bool,
    is_integration: bool,
    is_serializer_self: bool,
    serializer_enabled: bool,
    awaitable_enabled: bool,
    awaitable_mode: str,
    findings: list[Finding],
) -> None:
    """Inspect statements and expressions inside one function body."""
    dict_get_keys: dict[str, set[str]] = defaultdict(set)
    dict_get_first_line: dict[str, int] = {}
    is_boundary = fn_node.name.startswith(_BOUNDARY_FN_PREFIXES)
    fake_targets = {entry.target: entry for entry in config.fakes if entry.language in ("python", "")}

    for node in ast.walk(fn_node):
        if isinstance(node, ast.ExceptHandler) and not is_test:
            _check_except_handler(rel_path, node, qual, lines, config, findings)
        elif isinstance(node, ast.Call):
            if not is_test:
                _check_literal_reflection(rel_path, node, qual, lines, config, findings)
                if serializer_enabled and not is_serializer_self:
                    _check_serializer_bypass(rel_path, node, qual, lines, config, findings)
                if awaitable_enabled and _is_call_named(node, "isawaitable"):
                    level = _active_level("per-call-awaitable-branch", config, force_enable=True)
                    if (
                        awaitable_mode in ("required", "scored", "advisory")
                        and "per-call-awaitable-branch" not in config.disabled_rules
                    ):
                        level = RuleLevel(awaitable_mode)
                    if level is not None:
                        spec = RULES_BY_CODE["per-call-awaitable-branch"]
                        findings.append(
                            Finding(
                                code=spec.code,
                                dimension=spec.dimension,
                                level=level,
                                weight=spec.weight if level != RuleLevel.ADVISORY else 0.0,
                                language=Language.PYTHON,
                                file_path=rel_path,
                                line=node.lineno,
                                message="Avoid per-call `inspect.isawaitable`; normalize sync ports once at startup.",
                                symbol=qual,
                                snippet=_snippet(lines, node.lineno),
                                fix_hint=spec.fix_hint,
                            )
                        )
                if _is_chained_dict_get(node):
                    _emit(
                        findings,
                        "chained-dict-get",
                        config,
                        rel_path,
                        node.lineno,
                        "Nested `.get(..., {}).get(...)` traversal on an untyped dictionary.",
                        symbol=qual,
                        snippet=_snippet(lines, node.lineno),
                    )
                if not is_boundary:
                    recv_key = _literal_dict_get(node)
                    if recv_key is not None:
                        recv, key_val = recv_key
                        if recv not in ("environ", "os.environ"):
                            dict_get_keys[recv].add(key_val)
                            dict_get_first_line.setdefault(recv, node.lineno)
            elif is_test:
                if is_integration and (
                    config.ban_mock_in_integration or "mock-in-integration-test" in config.enabled_rules
                ):
                    cname = _call_leaf_name(node)
                    if cname in _MOCK_CTORS:
                        _emit(
                            findings,
                            "mock-in-integration-test",
                            config,
                            rel_path,
                            node.lineno,
                            f"`{cname}` constructed inside integration test `{qual}`.",
                            symbol=qual,
                            snippet=_snippet(lines, node.lineno),
                            force_enable=True,
                        )
                if fake_targets and _call_leaf_name(node) in ("patch", "object"):
                    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                        patched = node.args[0].value
                        for tgt, entry in fake_targets.items():
                            if patched == tgt or patched.endswith(f".{tgt}") or tgt in patched:
                                _emit(
                                    findings,
                                    "official-fake-bypass",
                                    config,
                                    rel_path,
                                    node.lineno,
                                    f"Patches `{patched}`; prefer registered fake `{entry.fake}`.",
                                    symbol=qual,
                                    snippet=_snippet(lines, node.lineno),
                                    force_enable=True,
                                )
        elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or) and not is_test:
            if _is_key_alias_or_chain(node):
                _emit(
                    findings,
                    "key-alias-fallback",
                    config,
                    rel_path,
                    node.lineno,
                    "Chains `.get()` key synonyms via `or`; normalize payload keys once at ingress.",
                    symbol=qual,
                    snippet=_snippet(lines, node.lineno),
                )

    for recv, keys in dict_get_keys.items():
        if len(keys) >= 4:
            _emit(
                findings,
                "dict-shadow-struct",
                config,
                rel_path,
                dict_get_first_line[recv],
                f"`{recv}` accessed with {len(keys)} distinct literal `.get()` keys; model as a typed record.",
                symbol=qual,
                snippet=_snippet(lines, dict_get_first_line[recv]),
            )


def _check_except_handler(
    rel_path: str,
    handler: ast.ExceptHandler,
    qual: str,
    lines: list[str],
    config: HealthConfig,
    findings: list[Finding],
) -> None:
    """Classify broad exception handlers into silent, weak, or logged-fallback."""
    is_broad = handler.type is None or _exc_type_is_broad(handler.type)
    if not is_broad:
        return
    if any(isinstance(child, ast.Raise) for child in ast.walk(handler)):
        return
    has_traceback_log = False
    has_weak_log = False
    for child in ast.walk(handler):
        if isinstance(child, ast.Call):
            leaf = _call_leaf_name(child)
            if leaf in _LOG_TRACEBACK_NAMES:
                has_traceback_log = True
            elif leaf in _LOG_WEAK_NAMES:
                if any(
                    kw.arg == "exc_info" and not (isinstance(kw.value, ast.Constant) and kw.value.value is False)
                    for kw in child.keywords
                ):
                    has_traceback_log = True
                else:
                    has_weak_log = True
    if has_traceback_log:
        _emit(
            findings,
            "logged-fallback-except",
            config,
            rel_path,
            handler.lineno,
            f"Broad exception handler in `{qual}` logs traceback and returns a fallback.",
            symbol=qual,
            snippet=_snippet(lines, handler.lineno),
        )
    elif has_weak_log:
        _emit(
            findings,
            "weak-broad-except",
            config,
            rel_path,
            handler.lineno,
            f"Broad exception handler in `{qual}` logs without a traceback.",
            symbol=qual,
            snippet=_snippet(lines, handler.lineno),
        )
    else:
        _emit(
            findings,
            "silent-broad-except",
            config,
            rel_path,
            handler.lineno,
            f"Broad exception handler in `{qual}` swallows errors without logging or re-raising.",
            symbol=qual,
            snippet=_snippet(lines, handler.lineno),
        )


def _check_literal_reflection(
    rel_path: str,
    call: ast.Call,
    qual: str,
    lines: list[str],
    config: HealthConfig,
    findings: list[Finding],
) -> None:
    """Flag ``getattr``/``hasattr``/``setattr``/``delattr`` called with a literal attr string."""
    if not (isinstance(call.func, ast.Name) and call.func.id in _REFLECTION_BUILTINS):
        return
    if len(call.args) < 2:
        return
    attr_arg = call.args[1]
    if isinstance(attr_arg, ast.Constant) and isinstance(attr_arg.value, str):
        if attr_arg.value in _ALLOWED_REFLECTION_ATTRS:
            return
        _emit(
            findings,
            "literal-reflection",
            config,
            rel_path,
            call.lineno,
            f"`{call.func.id}(..., {attr_arg.value!r})` uses a literal attribute name.",
            symbol=qual,
            snippet=_snippet(lines, call.lineno),
        )


def _check_serializer_bypass(
    rel_path: str,
    call: ast.Call,
    qual: str,
    lines: list[str],
    config: HealthConfig,
    findings: list[Finding],
) -> None:
    """Flag direct ``json.dumps``/``json.loads``/``orjson`` calls outside serializer module."""
    if not isinstance(call.func, ast.Attribute):
        return
    if call.func.attr not in ("dumps", "loads", "encode", "decode"):
        return
    owner = ast.unparse(call.func.value)
    if owner in ("json", "orjson", "msgspec.json"):
        _emit(
            findings,
            "bypassed-serializer",
            config,
            rel_path,
            call.lineno,
            (
                f"Calls `{owner}.{call.func.attr}` directly instead of shared serializer "
                f"`{config.serializer_module or 'module'}`."
            ),
            symbol=qual,
            snippet=_snippet(lines, call.lineno),
            force_enable=True,
        )


def _check_test_function(
    rel_path: str,
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
    qual: str,
    lines: list[str],
    config: HealthConfig,
    findings: list[Finding],
) -> None:
    """Check test discipline rules on one ``test_*`` function."""
    has_assertion = False
    mock_count = 0

    for dec in fn_node.decorator_list:
        dname = _decorator_name(dec)
        if dname == "patch" or dname.endswith(".patch"):
            mock_count += 1

    for node in ast.walk(fn_node):
        if isinstance(node, ast.Assert):
            has_assertion = True
        elif isinstance(node, ast.For):
            if isinstance(node.iter, (ast.List, ast.Tuple)) and len(node.iter.elts) >= 2:
                _emit(
                    findings,
                    "loop-without-parametrize",
                    config,
                    rel_path,
                    node.lineno,
                    f"`{qual}` loops over a literal case list; use `@pytest.mark.parametrize`.",
                    symbol=qual,
                    snippet=_snippet(lines, node.lineno),
                )
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Attribute)
                    and target.attr.startswith("_")
                    and not target.attr.startswith("__")
                ):
                    _emit(
                        findings,
                        "private-api-test-coupling",
                        config,
                        rel_path,
                        node.lineno,
                        f"`{qual}` mutates private attribute `.{target.attr}` directly.",
                        symbol=qual,
                        snippet=_snippet(lines, node.lineno),
                    )
        elif isinstance(node, ast.Call):
            leaf = _call_leaf_name(node)
            if leaf.startswith(_ASSERT_METHOD_PREFIXES) or leaf in (
                "raises",
                "warns",
                "approx",
                "assert_called",
                "assert_called_once",
            ):
                has_assertion = True
            if leaf in _MOCK_CTORS:
                mock_count += 1
                kw_names = {kw.arg for kw in node.keywords if kw.arg}
                if not (kw_names & {"spec", "spec_set", "wraps"}):
                    _emit(
                        findings,
                        "unconstrained-mock",
                        config,
                        rel_path,
                        node.lineno,
                        f"`{leaf}()` in `{qual}` omits `spec` or `spec_set`.",
                        symbol=qual,
                        snippet=_snippet(lines, node.lineno),
                    )
            elif leaf == "patch" or (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "setattr"
                and _owner_name(node.func) == "monkeypatch"
            ):
                mock_count += 1
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    parts = node.args[0].value.split(".")
                    if any(part.startswith("_") and not part.startswith("__") for part in parts):
                        _emit(
                            findings,
                            "private-api-test-coupling",
                            config,
                            rel_path,
                            node.lineno,
                            f"`{qual}` patches private symbol `{node.args[0].value}`.",
                            symbol=qual,
                            snippet=_snippet(lines, node.lineno),
                        )
            elif isinstance(node.func, ast.Attribute) and node.func.attr == "__new__":
                _emit(
                    findings,
                    "private-api-test-coupling",
                    config,
                    rel_path,
                    node.lineno,
                    f"`{qual}` bypasses constructor via `__new__`.",
                    symbol=qual,
                    snippet=_snippet(lines, node.lineno),
                )
            elif leaf == "sleep" and isinstance(node.func, ast.Attribute):
                owner = _owner_name(node.func)
                if owner in ("time", "asyncio", "anyio", "trio"):
                    is_zero = (
                        len(node.args) == 1
                        and isinstance(node.args[0], ast.Constant)
                        and isinstance(node.args[0].value, (int, float))
                        and node.args[0].value == 0
                    )
                    if not is_zero:
                        _emit(
                            findings,
                            "real-sleep-in-test",
                            config,
                            rel_path,
                            node.lineno,
                            f"`{qual}` calls `{owner}.sleep(...)`; prefer a fake clock or event.",
                            symbol=qual,
                            snippet=_snippet(lines, node.lineno),
                        )

    if mock_count >= 4:
        _emit(
            findings,
            "stacked-mocks",
            config,
            rel_path,
            fn_node.lineno,
            f"`{qual}` stacks {mock_count} mocks or patches.",
            symbol=qual,
            snippet=_snippet(lines, fn_node.lineno),
        )
    if not has_assertion:
        _emit(
            findings,
            "missing-assertion",
            config,
            rel_path,
            fn_node.lineno,
            f"Test `{qual}` contains no assertions or `pytest.raises` checks.",
            symbol=qual,
            snippet=_snippet(lines, fn_node.lineno),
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
    """Append a ``Finding`` when ``code`` is active under ``config``."""
    level = _active_level(code, config, force_enable=force_enable)
    if level is None:
        return
    spec = RULES_BY_CODE[code]
    findings.append(
        Finding(
            code=spec.code,
            dimension=spec.dimension,
            level=level,
            weight=spec.weight if level != RuleLevel.ADVISORY else 0.0,
            language=Language.PYTHON,
            file_path=file_path,
            line=line,
            message=message,
            symbol=symbol,
            snippet=snippet,
            fix_hint=spec.fix_hint,
        )
    )


def _active_level(code: str, config: HealthConfig, *, force_enable: bool = False) -> RuleLevel | None:
    """Resolve effective ``RuleLevel`` honoring opt-in activation flags."""
    spec = RULES_BY_CODE[code]
    enabled = config.enabled_rules | {code} if force_enable else config.enabled_rules
    return effective_level(spec, overrides=config.level_overrides, disabled=config.disabled_rules, enabled=enabled)


def _collect_type_checking_nodes(tree: ast.Module) -> set[int]:
    """Return AST node ids inside ``if TYPE_CHECKING:`` blocks."""
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and _is_type_checking_test(node.test):
            for stmt in node.body:
                for child in ast.walk(stmt):
                    ids.add(id(child))
    return ids


def _is_type_checking_test(test: ast.expr) -> bool:
    """Return True if ``test`` is ``TYPE_CHECKING`` or ``typing.TYPE_CHECKING``."""
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _collect_local_any_vars(tree: ast.Module) -> set[tuple[str, str]]:
    """Return ``(scope, var_name)`` pairs explicitly annotated as ``Any``."""
    found: set[tuple[str, str]] = set()

    def _walk(node: ast.AST, owner: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = f"{owner}.{node.name}" if owner else node.name
            for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
                if arg.annotation is not None and _is_bare_any(arg.annotation):
                    found.add((scope, arg.arg))
            for child in ast.iter_child_nodes(node):
                if (
                    isinstance(child, ast.AnnAssign)
                    and isinstance(child.target, ast.Name)
                    and _is_bare_any(child.annotation)
                ):
                    found.add((scope, child.target.id))
            return
        next_owner = (
            f"{owner}.{node.name}"
            if isinstance(node, ast.ClassDef) and owner
            else (node.name if isinstance(node, ast.ClassDef) else owner)
        )
        for child in ast.iter_child_nodes(node):
            _walk(child, next_owner)

    _walk(tree, "")
    return found


def _first_name_in_stmts(stmts: list[ast.stmt], name: str) -> ast.Name | None:
    """Find the first ``ast.Name`` matching ``name`` inside ``stmts``."""
    for stmt in stmts:
        for child in ast.walk(stmt):
            if isinstance(child, ast.Name) and child.id == name:
                return child
    return None


def _imported_modules(node: ast.Import | ast.ImportFrom) -> list[str]:
    """Extract normalized module strings from an import statement."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    base = node.module or ""
    if base:
        return [base]
    return [alias.name for alias in node.names]


def _assigns_name(stmt: ast.Assign | ast.AnnAssign, name: str) -> bool:
    """Return True if ``stmt`` binds ``name``."""
    if isinstance(stmt, ast.AnnAssign):
        return isinstance(stmt.target, ast.Name) and stmt.target.id == name
    return any(isinstance(t, ast.Name) and t.id == name for t in stmt.targets)


def _base_name(expr: ast.expr) -> str:
    """Return the leaf identifier of a class base expression."""
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return expr.attr
    if isinstance(expr, ast.Subscript):
        return _base_name(expr.value)
    return ""


def _annotation_has_container(expr: ast.expr) -> bool:
    """Return True if a type annotation mentions a mutable or object container."""
    for child in ast.walk(expr):
        if isinstance(child, ast.Name) and child.id in _CONTAINER_TYPES:
            return True
        if isinstance(child, ast.Attribute) and child.attr in _CONTAINER_TYPES:
            return True
    return False


def _decorator_name(expr: ast.expr) -> str:
    """Return dotted or simple decorator name."""
    if isinstance(expr, ast.Call):
        return _decorator_name(expr.func)
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return f"{_owner_name(expr)}.{expr.attr}".lstrip(".")
    return ""


def _owner_name(attr: ast.Attribute) -> str:
    """Return the receiver name for a simple attribute expression."""
    if isinstance(attr.value, ast.Name):
        return attr.value.id
    if isinstance(attr.value, ast.Attribute):
        parent = _owner_name(attr.value)
        return f"{parent}.{attr.value.attr}" if parent else attr.value.attr
    return ""


def _is_bare_any(expr: ast.expr) -> bool:
    """Return True if ``expr`` is ``Any`` or ``typing.Any``."""
    if isinstance(expr, ast.Name) and expr.id == "Any":
        return True
    return isinstance(expr, ast.Attribute) and expr.attr == "Any"


def _param_is_opaque_object_safe(fn_node: ast.FunctionDef | ast.AsyncFunctionDef, param: str) -> bool:
    """Return True when ``param`` is never dereferenced, indexed, or called in ``fn_node``."""
    for child in ast.walk(fn_node):
        if isinstance(child, ast.Attribute) and isinstance(child.value, ast.Name) and child.value.id == param:
            return False
        if isinstance(child, ast.Subscript) and isinstance(child.value, ast.Name) and child.value.id == param:
            return False
        if isinstance(child, ast.Call) and isinstance(child.func, ast.Name) and child.func.id == param:
            return False
    return True


def _exc_type_is_broad(expr: ast.expr) -> bool:
    """Return True if an ``except`` type captures ``Exception`` or ``BaseException``."""
    if isinstance(expr, ast.Name):
        return expr.id in _BROAD_EXCEPTS
    if isinstance(expr, ast.Tuple):
        return any(_exc_type_is_broad(elt) for elt in expr.elts)
    return False


def _call_leaf_name(call: ast.Call) -> str:
    """Return the simple callee identifier of ``call``."""
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return ""


def _is_call_named(call: ast.Call, name: str) -> bool:
    """Return True if ``call`` invokes ``name`` or ``*.name``."""
    return _call_leaf_name(call) == name


def _literal_dict_get(call: ast.Call) -> tuple[str, str] | None:
    """Return ``(receiver, literal_key)`` for ``x.get('key', ...)`` calls."""
    if not (isinstance(call.func, ast.Attribute) and call.func.attr == "get"):
        return None
    if not call.args or not (isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str)):
        return None
    if isinstance(call.func.value, ast.Name):
        return call.func.value.id, call.args[0].value
    if isinstance(call.func.value, ast.Attribute):
        owner = _owner_name(call.func.value)
        if owner:
            return f"{owner}.{call.func.value.attr}", call.args[0].value
    return None


def _is_chained_dict_get(call: ast.Call) -> bool:
    """Return True for ``x.get('a', {}).get('b')`` chains."""
    if not (isinstance(call.func, ast.Attribute) and call.func.attr == "get"):
        return False
    inner = call.func.value
    if not (isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute) and inner.func.attr == "get"):
        return False
    if len(inner.args) >= 2 and isinstance(inner.args[1], ast.Dict) and not inner.args[1].keys:
        return True
    return any(kw.arg == "default" and isinstance(kw.value, ast.Dict) and not kw.value.keys for kw in inner.keywords)


def _is_key_alias_or_chain(node: ast.BoolOp) -> bool:
    """Return True for ``d.get('a') or d.get('b')`` synonym fallback chains."""
    seen: dict[str, set[str]] = defaultdict(set)
    for val in node.values:
        if isinstance(val, ast.Call):
            pair = _literal_dict_get(val)
            if pair is not None:
                recv, key = pair
                seen[recv].add(key)
                if len(seen[recv]) >= 2:
                    return True
    return False


def _is_serializer_file(rel_path: str, serializer_module: str) -> bool:
    """Return True when ``rel_path`` implements the configured serializer module."""
    if not serializer_module:
        return False
    as_path = serializer_module.replace(".", "/")
    return (
        rel_path.endswith(f"{as_path}.py") or rel_path.endswith(f"{as_path}/__init__.py") or rel_path == f"{as_path}.py"
    )


def _in_any_dir(rel_path: str, dirs: tuple[str, ...]) -> bool:
    """Return True if ``rel_path`` lives beneath any directory prefix in ``dirs``."""
    norm = rel_path.lstrip("./")
    for prefix in dirs:
        clean = prefix.strip("/").replace("\\", "/")
        if norm == clean or norm.startswith(f"{clean}/"):
            return True
    return False


def _match_glob(rel_path: str, pattern: str) -> bool:
    """Match a POSIX relative path against a simple glob supporting ``**``."""
    norm = rel_path.lstrip("./")
    pat = pattern.replace("\\", "/").lstrip("./")
    if fnmatch(norm, pat):
        return True
    if "**/" in pat:
        return fnmatch(norm, pat.replace("**/", ""))
    return False


def _snippet(lines: list[str], line: int) -> str:
    """Return trimmed source line for 1-based ``line``."""
    return lines[line - 1].strip()[:140] if 1 <= line <= len(lines) else ""


def _relativize(raw_file: str, root: Path) -> str:
    """Convert an absolute tool-reported file path into a workspace-relative POSIX path."""
    try:
        return Path(raw_file).resolve().relative_to(root).as_posix()
    except ValueError:
        return raw_file.replace("\\", "/")


def _map_ruff_code(code: str) -> tuple[Dimension, float]:
    """Map a Ruff rule prefix to a shared ``Dimension`` and weight."""
    for prefix in sorted(_RUFF_DIM_MAP, key=len, reverse=True):
        if code.startswith(prefix):
            return _RUFF_DIM_MAP[prefix]
    return Dimension.STRUCTURE, 0.35
