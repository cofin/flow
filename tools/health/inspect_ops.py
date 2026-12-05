"""Type-inspection and public API exploration operations backed by AST and Zuban."""

import ast
import re
from pathlib import Path
from typing import Any

from tools.health.lsp import TypeOracle, ZubanLspClient, byte_col_to_utf16, run_zuban_cli_check
from tools.health.models import HealthConfig, HoverInfo
from tools.health.serialization import decode_json, encode_json
from tools.health.tools_runner import resolve_tool

__all__ = (
    "DEFAULT_MAX_BYTES",
    "classify_narrowing",
    "inspect_api",
    "inspect_batch",
    "inspect_fakes",
    "inspect_position",
    "open_oracle",
)

DEFAULT_MAX_BYTES = 9000
_UNION_SPLIT_RE = re.compile(r"\s*\|\s*")
_ANY_TOKENS = frozenset({"Any", "typing.Any", "Unknown", "Any | Unknown"})
_NEVER_TOKENS = frozenset({"Never", "NoReturn", "typing.Never", "typing.NoReturn"})


def open_oracle(
    workspace: Path,
    *,
    mode: str = "auto",
    explicit_bin: str | None = None,
    allow_ephemeral: bool = True,
    offline: bool = False,
) -> tuple[ZubanLspClient | None, str]:
    """Resolve and start a ``ZubanLspClient``, returning ``(None, reason)`` if unavailable."""
    status = resolve_tool(
        "zuban",
        workspace,
        explicit_bin=explicit_bin,
        allow_ephemeral=allow_ephemeral,
        offline=offline,
    )
    if not status.command:
        return None, f"zuban unavailable ({status.detail}). Install: {status.install_hint}"
    try:
        client = ZubanLspClient(workspace, status.command, mode=mode)
    except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
        return None, f"failed to start zuban server: {exc}"
    return client, ""


def inspect_api(
    target: Path,
    *,
    symbol: str | None = None,
    name_filter: str | None = None,
    detail: str = "auto",
    include_source: bool = False,
    include_doc: bool = True,
    include_bases: bool = True,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> str:
    """Render a compact public API outline for a Python file or package directory."""
    if target.is_dir():
        files = sorted(p for p in target.rglob("*.py") if "__pycache__" not in p.parts)
    elif target.is_file():
        files = [target]
    else:
        return f"Target not found: {target}"

    chosen_detail = detail if detail in ("auto", "brief", "full") else "auto"
    rendered = _render_api_files(
        files,
        symbol=symbol,
        name_filter=name_filter,
        brief=chosen_detail == "brief",
        include_source=include_source,
        include_doc=include_doc,
        include_bases=include_bases,
    )
    if chosen_detail == "auto" and len(rendered.encode("utf-8")) > max_bytes:
        rendered = _render_api_files(
            files,
            symbol=symbol,
            name_filter=name_filter,
            brief=True,
            include_source=False,
            include_doc=False,
            include_bases=include_bases,
        )
        rendered = f"[auto-condensed to brief; exceeded {max_bytes} bytes]\n{rendered}"
    return _truncate_bytes(rendered, max_bytes)


def classify_narrowing(
    pre_type: str,
    true_type: str,
    false_type: str,
    *,
    target_type: str = "",
    origin_is_local_any: bool = False,
) -> tuple[str, str]:
    """Classify an ``isinstance(x, T)`` site from Zuban ``(pre, true, false)`` hover types."""
    pre = _norm_type(pre_type)
    yes = _norm_type(true_type)
    no = _norm_type(false_type)

    if origin_is_local_any or pre in _ANY_TOKENS:
        if origin_is_local_any:
            return "local-any-narrowing", f"narrows locally erased Any (`{pre}` -> `{yes}`)"
        return "clean", f"dynamic input (`{pre}` -> `{yes}`)"

    if yes in _NEVER_TOKENS:
        return "impossible-isinstance", f"true branch is `{yes}` for static type `{pre}`"

    if no in _NEVER_TOKENS:
        return "redundant-isinstance", f"false branch is `{no}`; `{pre}` already satisfies `{target_type or yes}`"

    pre_parts = _split_union(pre)
    if "None" in pre_parts and len(pre_parts) == 2 and no == "None":
        other = next((part for part in pre_parts if part != "None"), "")
        if other and (yes == other or (target_type and _norm_type(target_type) == other)):
            return "isinstance-for-none", f"checks `{pre}` solely to exclude `None`; use `is not None`"

    return "clean", f"`{pre}` splits into `{yes}` / `{no}`"


def inspect_position(
    oracle: TypeOracle,
    op: str,
    file_path: Path,
    line: int,
    col: int,
) -> dict[str, Any]:
    """Run a single 1-based position query against ``oracle``."""
    source = file_path.read_text(encoding="utf-8", errors="replace")
    lines = source.splitlines()
    line_idx = max(0, line - 1)
    line_text = lines[line_idx] if line_idx < len(lines) else ""
    utf16_col = byte_col_to_utf16(line_text, max(0, col - 1))
    uri = oracle.open_document(file_path, source)

    if op == "type":
        info = oracle.hover(uri, line_idx, utf16_col)
        return _format_hover_payload(file_path, line, col, info)
    if op == "members":
        items = oracle.completion(uri, line_idx, utf16_col)
        labels = [
            {"label": item.get("label", ""), "detail": item.get("detail", ""), "kind": item.get("kind")}
            for item in items
            if not str(item.get("label", "")).startswith("__")
        ]
        return {"file": file_path.as_posix(), "line": line, "col": col, "members": labels}
    if op == "fn":
        info = oracle.hover(uri, line_idx, utf16_col)
        sig = oracle.signature_help(uri, line_idx, utf16_col)
        return {
            "file": file_path.as_posix(),
            "line": line,
            "col": col,
            "hover": info,
            "signature": sig,
        }
    if op == "def":
        return {"file": file_path.as_posix(), "locations": oracle.definition(uri, line_idx, utf16_col)}
    if op == "typedef":
        return {"file": file_path.as_posix(), "locations": oracle.type_definition(uri, line_idx, utf16_col)}
    if op == "decl":
        return {"file": file_path.as_posix(), "locations": oracle.declaration(uri, line_idx, utf16_col)}
    if op == "sig":
        return {"file": file_path.as_posix(), "signature": oracle.signature_help(uri, line_idx, utf16_col)}
    if op == "symbols":
        return {"file": file_path.as_posix(), "symbols": oracle.document_symbols(uri)}
    if op == "narrow":
        return _inspect_narrow_at_line(oracle, uri, file_path, source, line)
    return {"error": f"unsupported inspect operation: {op}"}


def inspect_batch(
    workspace: Path,
    jsonl_input: str,
    *,
    config: HealthConfig,
    oracle: TypeOracle | None = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> list[dict[str, Any]]:
    """Execute newline-delimited JSON inspect requests, truncating output to ``max_bytes``."""
    results: list[dict[str, Any]] = []
    consumed = 0
    for raw_line in jsonl_input.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            req = decode_json(stripped)
        except ValueError as exc:
            results.append({"error": f"invalid JSON: {exc}"})
            continue
        if not isinstance(req, dict):
            results.append({"error": "request must be a JSON object"})
            continue
        op = str(req.get("op") or req.get("cmd") or "").strip().lower()
        if op == "api":
            target = workspace / str(req.get("target") or req.get("file") or ".")
            item: dict[str, Any] = {
                "op": "api",
                "output": inspect_api(
                    target,
                    symbol=req.get("symbol"),
                    name_filter=req.get("filter"),
                    detail=str(req.get("detail") or "auto"),
                    max_bytes=max_bytes,
                ),
            }
        elif op == "fakes":
            item = {"op": "fakes", "fakes": inspect_fakes(config, query=req.get("query"))}
        elif op == "check":
            _, code, out = run_zuban_cli_check(
                workspace,
                [str(t) for t in (req.get("targets") or [])],
                snippet=req.get("snippet"),
                mode=config.mode,
                allow_ephemeral=config.allow_ephemeral,
            )
            item = {"op": "check", "exit_code": code, "output": out}
        elif oracle is not None:
            fpath = workspace / str(req.get("file") or "")
            item = inspect_position(oracle, op, fpath, int(req.get("line", 1)), int(req.get("col", 1)))
        else:
            item = {"op": op, "error": "zuban LSP oracle unavailable"}

        encoded_size = len(encode_json(item).encode("utf-8"))
        if results and consumed + encoded_size > max_bytes:
            results.append({"truncated": True, "max_bytes": max_bytes})
            break
        results.append(item)
        consumed += encoded_size
    return results


def inspect_fakes(config: HealthConfig, *, query: str | None = None) -> list[dict[str, str]]:
    """Query registered official test fakes from active packs and workspace config."""
    needle = (query or "").strip().lower()
    rows: list[dict[str, str]] = []
    for entry in config.fakes:
        haystack = f"{entry.target} {entry.fake} {entry.note} {entry.language}".lower()
        if needle and needle not in haystack:
            continue
        rows.append(
            {
                "target": entry.target,
                "fake": entry.fake,
                "language": entry.language,
                "note": entry.note,
            }
        )
    return rows


def _inspect_narrow_at_line(
    oracle: TypeOracle,
    uri: str,
    file_path: Path,
    source: str,
    line: int,
) -> dict[str, Any]:
    """Find ``isinstance(x, T)`` at ``line`` and classify via Zuban hover triples."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return {"file": file_path.as_posix(), "line": line, "error": f"syntax error: {exc}"}
    lines = source.splitlines()
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and node.lineno == line:
            call = node.test
            if (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Name)
                and call.func.id == "isinstance"
                and len(call.args) == 2
                and isinstance(call.args[0], ast.Name)
            ):
                var_node = call.args[0]
                target_src = ast.unparse(call.args[1])
                pre_info = oracle.hover(
                    uri, var_node.lineno - 1, byte_col_to_utf16(lines[var_node.lineno - 1], var_node.col_offset)
                )
                true_ref = _first_name_ref(node.body, var_node.id)
                false_ref = _first_name_ref(node.orelse, var_node.id)
                true_info = (
                    oracle.hover(
                        uri, true_ref.lineno - 1, byte_col_to_utf16(lines[true_ref.lineno - 1], true_ref.col_offset)
                    )
                    if true_ref is not None
                    else None
                )
                false_info = (
                    oracle.hover(
                        uri, false_ref.lineno - 1, byte_col_to_utf16(lines[false_ref.lineno - 1], false_ref.col_offset)
                    )
                    if false_ref is not None
                    else None
                )
                pre_t = pre_info.type_text if pre_info else ""
                true_t = true_info.type_text if true_info else ""
                false_t = false_info.type_text if false_info else ""
                verdict, reason = classify_narrowing(pre_t, true_t, false_t, target_type=target_src)
                return {
                    "file": file_path.as_posix(),
                    "line": line,
                    "variable": var_node.id,
                    "target_type": target_src,
                    "pre_type": pre_t,
                    "true_type": true_t,
                    "false_type": false_t,
                    "verdict": verdict,
                    "reason": reason,
                }
    return {"file": file_path.as_posix(), "line": line, "verdict": "none", "reason": "no if isinstance(...) at line"}


def _first_name_ref(stmts: list[ast.stmt], name: str) -> ast.Name | None:
    """Return the first ``ast.Name`` referencing ``name`` inside ``stmts``."""
    for stmt in stmts:
        for child in ast.walk(stmt):
            if isinstance(child, ast.Name) and child.id == name:
                return child
    return None


def _format_hover_payload(file_path: Path, line: int, col: int, info: HoverInfo | None) -> dict[str, Any]:
    """Convert an optional ``HoverInfo`` into a stable response mapping."""
    if info is None:
        return {"file": file_path.as_posix(), "line": line, "col": col, "type": None, "header": "", "doc": ""}
    return {
        "file": file_path.as_posix(),
        "line": line,
        "col": col,
        "type": info.type_text,
        "header": info.header,
        "doc": info.doc,
    }


def _render_api_files(
    files: list[Path],
    *,
    symbol: str | None,
    name_filter: str | None,
    brief: bool,
    include_source: bool,
    include_doc: bool,
    include_bases: bool,
) -> str:
    """Render AST-extracted public outlines across ``files``."""
    chunks: list[str] = []
    needle = (name_filter or "").strip().lower()
    for path in files:
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(source)
        except (OSError, SyntaxError):
            continue
        exported = _extract_dunder_all(tree)
        file_lines: list[str] = []
        mod_doc = ast.get_docstring(tree)
        if include_doc and mod_doc and not brief and not symbol:
            file_lines.append(f"  {mod_doc.splitlines()[0]}")
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                if not _matches_selection(node.name, exported, symbol, needle):
                    continue
                if include_source and symbol:
                    segment = ast.get_source_segment(source, node)
                    if segment:
                        file_lines.append(segment)
                        continue
                bases = ""
                if include_bases and node.bases:
                    bases = f"({', '.join(ast.unparse(b) for b in node.bases)})"
                file_lines.append(f"class {node.name}{bases}:  [L{node.lineno}]")
                cls_doc = ast.get_docstring(node)
                if include_doc and cls_doc and not brief:
                    file_lines.append(f"  {cls_doc.splitlines()[0]}")
                for member in node.body:
                    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if member.name.startswith("_") and not member.name.startswith("__"):
                            continue
                        file_lines.append(f"  {_format_fn_sig(member, brief=brief)}")
                    elif isinstance(member, ast.AnnAssign) and isinstance(member.target, ast.Name):
                        if not member.target.id.startswith("_"):
                            file_lines.append(f"  {member.target.id}: {ast.unparse(member.annotation)}")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if not _matches_selection(node.name, exported, symbol, needle):
                    continue
                if include_source and symbol:
                    segment = ast.get_source_segment(source, node)
                    if segment:
                        file_lines.append(segment)
                        continue
                file_lines.append(f"{_format_fn_sig(node, brief=brief)}  [L{node.lineno}]")
                fn_doc = ast.get_docstring(node)
                if include_doc and fn_doc and not brief:
                    file_lines.append(f"  {fn_doc.splitlines()[0]}")
        if file_lines:
            chunks.append(f"# {path.as_posix()}\n" + "\n".join(file_lines))
    return "\n\n".join(chunks) if chunks else "No matching public symbols found."


def _matches_selection(
    name: str,
    exported: set[str] | None,
    symbol: str | None,
    needle: str,
) -> bool:
    """Return whether top-level ``name`` should appear in the outline."""
    if symbol:
        return name == symbol
    if exported is not None and name not in exported:
        return False
    if exported is None and name.startswith("_"):
        return False
    if needle and needle not in name.lower():
        return False
    return True


def _extract_dunder_all(tree: ast.Module) -> set[str] | None:
    """Return static ``__all__`` string members when declared."""
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    if isinstance(node.value, (ast.Tuple, ast.List)):
                        return {
                            elt.value
                            for elt in node.value.elts
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                        }
    return None


def _format_fn_sig(node: ast.FunctionDef | ast.AsyncFunctionDef, *, brief: bool) -> str:
    """Format a compact function signature string."""
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    if brief:
        arg_names = [a.arg for a in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)]
        if node.args.vararg:
            arg_names.append(f"*{node.args.vararg.arg}")
        if node.args.kwarg:
            arg_names.append(f"**{node.args.kwarg.arg}")
        return f"{prefix} {node.name}({', '.join(arg_names)})"
    args_str = ast.unparse(node.args)
    ret = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    return f"{prefix} {node.name}({args_str}){ret}"


def _norm_type(text: str) -> str:
    """Normalize whitespace and optional wrappers on a hover type string."""
    clean = " ".join(text.strip().split())
    if clean.startswith("Optional[") and clean.endswith("]"):
        inner = clean[len("Optional[") : -1].strip()
        return f"{inner} | None"
    return clean


def _split_union(text: str) -> list[str]:
    """Split a top-level union string into member types."""
    if text.startswith("Union[") and text.endswith("]"):
        inner = text[len("Union[") : -1]
        return [part.strip() for part in inner.split(",") if part.strip()]
    return [part.strip() for part in _UNION_SPLIT_RE.split(text) if part.strip()]


def _truncate_bytes(text: str, max_bytes: int) -> str:
    """Truncate UTF-8 output cleanly to ``max_bytes`` with a marker line."""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    marker = f"\n... [truncated to {max_bytes} bytes]"
    budget = max(0, max_bytes - len(marker.encode("utf-8")))
    return raw[:budget].decode("utf-8", errors="ignore") + marker
