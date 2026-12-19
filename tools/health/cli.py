"""Unified command-line interface for ``flow health`` and ``flow inspect``."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from tools.health.catalog import write_markdown_reference
from tools.health.config import (
    DEFAULT_BASELINE_FILENAME,
    BaselinePathError,
    load_health_config,
    resolve_baseline_path,
    save_baseline,
)
from tools.health.inspect_ops import (
    DEFAULT_MAX_BYTES,
    inspect_api,
    inspect_batch,
    inspect_fakes,
    inspect_position,
    open_oracle,
)
from tools.health.lsp import daemon_status, run_daemon_server, run_zuban_cli_check, stop_daemon
from tools.health.reporting import format_report, merge_json_reports
from tools.health.runner import run_scan, run_self_test
from tools.health.serialization import encode_json
from tools.health.tools_runner import resolve_tool, run_doctor

__all__ = ("build_parser", "main")

_DEFAULT_RULES_MD = Path("skills") / "flow" / "guides" / "debloat" / "health-rules.md"


def build_parser() -> argparse.ArgumentParser:
    """Build the ``--kebab-case`` argument parser covering health and inspect commands."""
    parser = argparse.ArgumentParser(
        prog="flow-health",
        description="Multi-language code-health scoring and Zuban type inspection for Flow.",
    )
    parser.add_argument("--workspace", default=".", help="Workspace root directory (default: current directory).")
    parser.add_argument("--offline", action="store_true", help="Disable ephemeral uvx/npx/bunx downloads.")
    parser.add_argument("--no-ephemeral", action="store_true", help="Do not invoke uvx/npx/bunx fallbacks.")
    parser.add_argument("--zuban-bin", default=None, help="Explicit path to zuban executable.")
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="Scan files and compute uniform multi-language health scores.")
    scan.add_argument("paths", nargs="*", help="Files or directories relative to workspace.")
    scan.add_argument("--format", default="text", choices=("text", "markdown", "md", "json", "sarif", "html"))
    scan.add_argument("--output", default=None, help="Write report output to a file path.")
    scan.add_argument("--from-json", action="append", default=[], help="Render from saved JSON report file(s).")
    scan.add_argument("--pack", action="append", default=[], help="Extra declarative TOML rule pack path or slug.")
    scan.add_argument("--no-plugin-packs", action="store_true", help="Disable scanning installed plugin packs/.")
    scan.add_argument(
        "--lang", action="append", default=[], help="Limit scan to language(s) (py,js,ts,rs,mojo,sql,md)."
    )
    scan.add_argument("--changed-only", action="store_true", help="Check only lines added or modified in git diff.")
    scan.add_argument("--diff-base", default="HEAD", help="Git ref used with --changed-only (default: HEAD).")
    scan.add_argument("--no-types", action="store_true", help="Skip Zuban LSP narrowing probes.")
    scan.add_argument(
        "--with-native", action="store_true", help="Also run configured ruff/oxlint/biome/clippy linters."
    )
    scan.add_argument("--import-probe", action="store_true", help="Run isolated python -I optional-import probe.")
    scan.add_argument("--min-score", type=int, default=None, help="Fail if composite score is below this threshold.")
    scan.add_argument("--fail-on-required", action="store_true", default=None, help="Exit 1 on required failures.")
    scan.add_argument("--no-fail-on-required", action="store_true", help="Do not exit 1 on required failures.")
    scan.add_argument(
        "--baseline",
        default=None,
        help="Ratchet baseline JSON file. Relative paths must stay inside the workspace; an absolute path outside "
        "the workspace is allowed, but a path inside it must not resolve outside through a symlink.",
    )
    scan.add_argument(
        "--write-baseline",
        nargs="?",
        const=DEFAULT_BASELINE_FILENAME,
        default=None,
        help="Save current findings to a baseline JSON file (same path rules as --baseline).",
    )
    scan.add_argument("--show-findings", action="store_true", help="Print detailed findings list.")
    scan.add_argument("--show-advisory", action="store_true", help="Include zero-penalty advisory findings.")
    scan.add_argument("--show-suppressed", action="store_true", help="List inline pragma-suppressed findings.")
    scan.add_argument("--explain", action="store_true", help="Include fix hints under each finding.")
    scan.add_argument("--limit", type=int, default=50, help="Maximum findings displayed in text/markdown output.")
    scan.add_argument("--top-hotspots", type=int, default=10, help="Number of ranked hotspots to include.")

    doc = sub.add_parser("doctor", help="Check installed native tools and show copy-paste install commands.")
    doc.add_argument("--format", default="text", choices=("text", "json"))
    doc.add_argument("--probe-zuban", action="store_true", help="Run zuban --version when locally resolved.")

    sub.add_parser("self-test", help="Verify every rule catalog proof fixture passes.")

    rr = sub.add_parser("render-rules", help="Regenerate skills/flow/guides/debloat/health-rules.md from catalog.")
    rr.add_argument("--output", default=str(_DEFAULT_RULES_MD), help="Target Markdown file path.")

    api = sub.add_parser("api", help="Print compact public Python API outline for a file or package.")
    api.add_argument("target", help="Python file or directory to inspect.")
    api.add_argument("--symbol", default=None, help="Show a single named top-level symbol.")
    api.add_argument("--filter", dest="name_filter", default=None, help="Case-insensitive substring filter.")
    api.add_argument("--detail", default="auto", choices=("auto", "brief", "full"))
    api.add_argument("--source", action="store_true", help="Show full source when --symbol is provided.")
    api.add_argument("--no-doc", action="store_true", help="Omit docstrings.")
    api.add_argument("--no-bases", action="store_true", help="Omit base classes.")
    api.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)

    for op_name, help_text in (
        ("type", "Query Zuban hover type at file line col."),
        ("members", "List Zuban completion members at file line col."),
        ("fn", "Show hover type and signature help at file line col."),
        ("def", "Jump to definition via Zuban LSP."),
        ("typedef", "Jump to type definition via Zuban LSP."),
        ("decl", "Jump to declaration via Zuban LSP."),
        ("sig", "Show signature help at file line col."),
        ("narrow", "Classify if isinstance(x, T) narrowing at file line."),
    ):
        pos = sub.add_parser(op_name, help=help_text)
        pos.add_argument("file", help="Python file path.")
        pos.add_argument("line", type=int, help="1-based line number.")
        pos.add_argument("col", type=int, nargs="?", default=1, help="1-based byte column offset.")
        pos.add_argument("--mode", default="auto", choices=("auto", "default", "mypy"))

    syms = sub.add_parser("symbols", help="List Zuban document symbols for a Python file.")
    syms.add_argument("file", help="Python file path.")
    syms.add_argument("--mode", default="auto", choices=("auto", "default", "mypy"))

    chk = sub.add_parser("check", help="Run zuban check or zuban mypy on files or an inline snippet.")
    chk.add_argument("targets", nargs="*", help="Files or directories to type-check.")
    chk.add_argument("--snippet", default=None, help="Inline Python snippet (for example with reveal_type).")
    chk.add_argument("--mode", default="auto", choices=("auto", "default", "mypy"))

    batch = sub.add_parser("batch", help="Execute JSONL inspect commands from stdin.")
    batch.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    batch.add_argument("--no-types", action="store_true", help="Skip starting Zuban LSP for AST/fakes queries.")

    fakes = sub.add_parser("fakes", help="Query registered official test fakes from active rule packs.")
    fakes.add_argument("query", nargs="?", default=None, help="Optional substring filter.")
    fakes.add_argument("--pack", action="append", default=[], help="Extra rule pack path or slug.")
    fakes.add_argument("--format", default="text", choices=("text", "json"))

    dmn = sub.add_parser("daemon", help="Manage warm background Zuban AF_UNIX daemon.")
    dmn.add_argument("action", choices=("status", "stop", "serve"))
    dmn.add_argument("--mode", default="auto", choices=("auto", "default", "mypy"))
    dmn.add_argument("--idle-ttl", type=float, default=180.0)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning POSIX exit code."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    workspace = Path(args.workspace).resolve()
    allow_ephemeral = not args.no_ephemeral

    if args.command == "scan":
        return _cmd_scan(args, workspace, allow_ephemeral=allow_ephemeral)
    if args.command == "doctor":
        return _cmd_doctor(args, workspace, allow_ephemeral=allow_ephemeral)
    if args.command == "self-test":
        ok, messages = run_self_test()
        sys.stdout.write("\n".join(messages) + "\n")
        return 0 if ok else 1
    if args.command == "render-rules":
        target = Path(args.output)
        if not target.is_absolute():
            target = workspace / target
        written = write_markdown_reference(target)
        sys.stdout.write(f"Wrote {written.as_posix()}\n")
        return 0
    if args.command == "api":
        target = Path(args.target)
        if not target.is_absolute():
            target = workspace / target
        out = inspect_api(
            target,
            symbol=args.symbol,
            name_filter=args.name_filter,
            detail=args.detail,
            include_source=args.source,
            include_doc=not args.no_doc,
            include_bases=not args.no_bases,
            max_bytes=args.max_bytes,
        )
        sys.stdout.write(out + "\n")
        return 0
    if args.command in ("type", "members", "fn", "def", "typedef", "decl", "sig", "narrow", "symbols"):
        return _cmd_oracle_query(args, workspace, allow_ephemeral=allow_ephemeral)
    if args.command == "check":
        _, code, out = run_zuban_cli_check(
            workspace,
            args.targets,
            snippet=args.snippet,
            mode=args.mode,
            explicit_bin=args.zuban_bin,
            allow_ephemeral=allow_ephemeral,
            offline=args.offline,
        )
        if out:
            sys.stdout.write(out + "\n")
        return code
    if args.command == "batch":
        cfg = load_health_config(workspace, allow_ephemeral=allow_ephemeral)
        oracle = None
        if not args.no_types:
            oracle, _ = open_oracle(
                workspace,
                mode=cfg.mode,
                explicit_bin=args.zuban_bin,
                allow_ephemeral=allow_ephemeral,
                offline=args.offline,
            )
        try:
            payload = inspect_batch(workspace, sys.stdin.read(), config=cfg, oracle=oracle, max_bytes=args.max_bytes)
        finally:
            if oracle is not None:
                oracle.close()
        sys.stdout.write(f"{encode_json(payload, indent=2)}\n")
        return 0
    if args.command == "fakes":
        cfg = load_health_config(workspace, explicit_packs=args.pack, allow_ephemeral=allow_ephemeral)
        rows = inspect_fakes(cfg, query=args.query)
        if args.format == "json":
            sys.stdout.write(f"{encode_json(rows, indent=2)}\n")
            return 0
        if not rows:
            sys.stdout.write("No official fakes registered for the active workspace or packs.\n")
            return 0
        for row in rows:
            note = f" -- {row['note']}" if row["note"] else ""
            sys.stdout.write(f"{row['target']} -> {row['fake']} ({row['language']}){note}\n")
        return 0
    if args.command == "daemon":
        if args.action == "status":
            sys.stdout.write(f"{encode_json(daemon_status(workspace, mode=args.mode), indent=2)}\n")
            return 0
        if args.action == "stop":
            sys.stdout.write(f"{encode_json(stop_daemon(workspace, mode=args.mode), indent=2)}\n")
            return 0
        st = resolve_tool(
            "zuban",
            workspace,
            explicit_bin=args.zuban_bin,
            allow_ephemeral=allow_ephemeral,
            offline=args.offline,
        )
        if not st.command:
            sys.stderr.write(f"zuban unavailable ({st.detail}). Install: {st.install_hint}\n")
            return 2
        return run_daemon_server(workspace, st.command, mode=args.mode, idle_ttl=args.idle_ttl)
    return 2


def _cmd_scan(args: argparse.Namespace, workspace: Path, *, allow_ephemeral: bool) -> int:
    """Run ``scan`` or merge saved JSON reports and write output."""
    try:
        return _scan_and_render(args, workspace, allow_ephemeral=allow_ephemeral)
    except BaselinePathError as exc:
        sys.stderr.write(f"flow health: {exc}\n")
        return 2


def _scan_and_render(args: argparse.Namespace, workspace: Path, *, allow_ephemeral: bool) -> int:
    """Scan or merge reports, update the baseline when requested, and write the rendered report."""
    given_ws = Path(args.workspace)
    baseline = resolve_baseline_path(given_ws, args.baseline, explicit=True) if args.baseline else None
    out_base = resolve_baseline_path(given_ws, args.write_baseline, explicit=True) if args.write_baseline else None
    if args.from_json:
        json_paths = [Path(p) if Path(p).is_absolute() else workspace / p for p in args.from_json]
        report = merge_json_reports(json_paths)
    else:
        fail_req: bool | None = None
        if args.no_fail_on_required:
            fail_req = False
        elif args.fail_on_required:
            fail_req = True
        report = run_scan(
            workspace,
            args.paths,
            explicit_packs=args.pack,
            include_plugin_packs=not args.no_plugin_packs,
            with_types=not args.no_types,
            with_native=args.with_native,
            changed_only=args.changed_only,
            diff_base=args.diff_base,
            languages=args.lang,
            baseline_path=baseline,
            min_score=args.min_score,
            fail_on_required=fail_req,
            explicit_zuban_bin=args.zuban_bin,
            allow_ephemeral=allow_ephemeral,
            offline=args.offline,
            top_hotspots=args.top_hotspots,
            run_import_probe=args.import_probe,
        )

    if out_base is not None:
        count = save_baseline(out_base, report.findings)
        sys.stderr.write(f"Wrote {count} baseline fingerprint(s) to {out_base.as_posix()}\n")

    rendered = format_report(
        report,
        args.format,
        show_findings=args.show_findings,
        show_advisory=args.show_advisory,
        show_suppressed=args.show_suppressed,
        explain=args.explain,
        limit=args.limit,
    )
    if args.output:
        out_path = Path(args.output)
        if not out_path.is_absolute():
            out_path = workspace / out_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(rendered)
    return 0 if report.passed else 1


def _cmd_doctor(args: argparse.Namespace, workspace: Path, *, allow_ephemeral: bool) -> int:
    """Print detected languages, resolved tool paths, and install guidance."""
    info = run_doctor(
        workspace,
        allow_ephemeral=allow_ephemeral,
        offline=args.offline,
        probe_zuban=args.probe_zuban,
    )
    if args.format == "json":
        sys.stdout.write(f"{encode_json(info, indent=2)}\n")
        return 0
    langs = info["languages"]
    lang_str = ", ".join(langs) if isinstance(langs, list) and langs else "none"
    lines = [
        f"Workspace: {info['workspace']}",
        f"Detected languages: {lang_str}",
        "",
        "Tools:",
    ]
    tools = info["tools"]
    if isinstance(tools, list):
        for st in tools:
            cmd_txt = " ".join(st.command) if st.command else "-"
            detail_txt = f" ({st.detail})" if st.detail else ""
            lines.append(f"  {st.name:<11} {st.status:<15} {st.language:<22} {cmd_txt}{detail_txt}")
    lines.append("")
    lines.append(str(info["install_guide"]))
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


def _cmd_oracle_query(args: argparse.Namespace, workspace: Path, *, allow_ephemeral: bool) -> int:
    """Open a Zuban LSP client and print one position or document-symbol query as JSON."""
    client, err = open_oracle(
        workspace,
        mode=args.mode,
        explicit_bin=args.zuban_bin,
        allow_ephemeral=allow_ephemeral,
        offline=args.offline,
    )
    if client is None:
        sys.stderr.write(f"{err}\n")
        return 2
    fpath = Path(args.file)
    if not fpath.is_absolute():
        fpath = workspace / fpath
    try:
        line_no = getattr(args, "line", 1)
        col_no = getattr(args, "col", 1)
        result = inspect_position(client, args.command, fpath, line_no, col_no)
    finally:
        client.close()
    sys.stdout.write(f"{encode_json(result, indent=2)}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
