"""Parameterized unit and contract tests for Flow multi-language code-health and Zuban tooling."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tools.health.analyzers import (
    build_isinstance_probes,
    parse_biome_json,
    parse_clippy_json,
    parse_oxlint_json,
    parse_ruff_json,
)
from tools.health.catalog import RULES, render_markdown_reference
from tools.health.config import (
    BaselinePathError,
    load_baseline,
    load_health_config,
    resolve_baseline_path,
    save_baseline,
)
from tools.health.inspect_ops import classify_narrowing, inspect_api, inspect_batch, inspect_fakes
from tools.health.lsp import byte_col_to_utf16, mask_file_type_ignores, parse_hover_markdown
from tools.health.models import (
    Dimension,
    FakeEntry,
    FileAnalysis,
    Finding,
    HealthConfig,
    Language,
    RuleLevel,
)
from tools.health.packs import detect_workspace_dependencies, load_pack_file, load_packs
from tools.health.reporting import format_report, merge_json_reports
from tools.health.runner import analyze_source, parse_ignore_pragmas, run_scan, run_self_test
from tools.health.scoring import build_report, compute_composite, compute_dimension_score, health_band
from tools.health.serialization import decode_json
from tools.health.tools_runner import resolve_tool, run_doctor
from tools.validate import REPO_ROOT

NODE_BIN = shutil.which("node")


def test_self_test_proof_fixtures_pass() -> None:
    """Every rule catalog proof fixture fires on sample_bad and passes on sample_good."""
    ok, messages = run_self_test()
    assert ok, "\n".join(messages)


def test_health_rules_reference_matches_catalog_byte_for_byte() -> None:
    """Shipped skills/flow/guides/debloat/health-rules.md matches render_markdown_reference()."""
    ref_path = REPO_ROOT / "skills" / "flow" / "guides" / "debloat" / "health-rules.md"
    assert ref_path.is_file()
    assert ref_path.read_text(encoding="utf-8") == render_markdown_reference()


def test_dogfood_scan_on_tools_health_has_zero_required_failures() -> None:
    """Dogfood scanning tools/health passes with zero required contract violations."""
    report = run_scan(REPO_ROOT, ["tools/health"], with_types=False, fail_on_required=True)
    assert report.required_count == 0, [
        f"{f.file_path}:{f.line} {f.code}" for f in report.findings if f.level == RuleLevel.REQUIRED
    ]
    assert report.passed is True
    assert report.composite_score >= 85


@pytest.mark.parametrize(
    ("sloc", "expected_passed"),
    [
        (50, False),
        (50000, False),
    ],
)
def test_required_check_never_diluted_by_repository_sloc(sloc: int, expected_passed: bool) -> None:
    """One required finding fails the scan regardless of total repository SLOC."""
    finding = Finding(
        code="silent-broad-except",
        dimension=Dimension.CRUFT,
        level=RuleLevel.REQUIRED,
        weight=3.0,
        language=Language.PYTHON,
        file_path="src/bad.py",
        line=4,
        message="swallowed",
    )
    analysis = FileAnalysis(
        file_path="src/bad.py",
        language=Language.PYTHON,
        is_test=False,
        sloc=sloc,
        findings=(finding,),
    )
    report = build_report("/repo", [analysis], config=HealthConfig(fail_on_required=True))
    assert report.passed is expected_passed
    assert report.required_count == 1


def test_p95_hotspot_penalizes_concentrated_file_more_than_spread_findings() -> None:
    """Concentrating findings in one file lowers the dimension score via p95 file density."""
    file_sloc = {f"src/m{i}.py": 40 for i in range(10)}
    spread = [
        Finding("internal-any", Dimension.TYPING, RuleLevel.SCORED, 1.0, Language.PYTHON, f"src/m{i}.py", 1, "any")
        for i in range(10)
    ]
    clustered = [
        Finding("internal-any", Dimension.TYPING, RuleLevel.SCORED, 1.0, Language.PYTHON, "src/m0.py", i + 1, "any")
        for i in range(10)
    ]
    spread_score = compute_dimension_score(Dimension.TYPING, sum(file_sloc.values()), spread, file_sloc)
    clustered_score = compute_dimension_score(Dimension.TYPING, sum(file_sloc.values()), clustered, file_sloc)
    assert clustered_score.p95_file_density > spread_score.p95_file_density
    assert clustered_score.score < spread_score.score


def test_advisory_findings_incur_zero_penalty() -> None:
    """Advisory findings never lower a dimension score below 100."""
    adv = Finding(
        "pass-through-wrapper", Dimension.CRUFT, RuleLevel.ADVISORY, 0.0, Language.PYTHON, "src/w.py", 1, "wrap"
    )
    ds = compute_dimension_score(Dimension.CRUFT, 20, [adv], {"src/w.py": 20})
    assert ds.score == 100
    assert ds.advisory_count == 1


def test_composite_score_is_minimum_sensitive() -> None:
    """Composite uses 0.70 * mean + 0.30 * min so one weak dimension pulls it down."""
    dims = [
        compute_dimension_score(Dimension.BOUNDARIES, 100, [], {"a.py": 100}),
        compute_dimension_score(Dimension.CRUFT, 100, [], {"a.py": 100}),
        compute_dimension_score(
            Dimension.TYPING,
            40,
            [
                Finding("internal-any", Dimension.TYPING, RuleLevel.SCORED, 2.0, Language.PYTHON, "a.py", i, "x")
                for i in range(8)
            ],
            {"a.py": 40},
        ),
    ]
    raw_mean = round(sum(d.score for d in dims) / len(dims))
    assert compute_composite(dims) < raw_mean


@pytest.mark.parametrize(
    ("score", "expected"),
    [(99, "clean"), (95, "clean"), (90, "healthy"), (75, "watch"), (55, "degraded"), (20, "action-needed")],
)
def test_health_band_thresholds(score: int, expected: str) -> None:
    """Health band maps numeric scores cleanly to plain-English labels."""
    assert health_band(score) == expected


def test_baseline_ratchet_filters_known_fingerprints(tmp_path: Path) -> None:
    """Saved baseline suppresses previously recorded findings while surfacing new ones."""
    f_old = Finding(
        "internal-any", Dimension.TYPING, RuleLevel.SCORED, 0.5, Language.PYTHON, "src/a.py", 2, "old", symbol="fn_a"
    )
    f_new = Finding(
        "internal-any", Dimension.TYPING, RuleLevel.SCORED, 0.5, Language.PYTHON, "src/a.py", 8, "new", symbol="fn_b"
    )
    base_file = tmp_path / ".flow-health-baseline.json"
    assert save_baseline(base_file, [f_old]) == 1
    fps = load_baseline(base_file)
    analysis = FileAnalysis("src/a.py", Language.PYTHON, False, 30, findings=(f_old, f_new))
    report = build_report(str(tmp_path), [analysis], baseline_fingerprints=fps)
    assert report.baseline_filtered_count == 1
    assert [f.symbol for f in report.findings] == ["fn_b"]


@pytest.mark.parametrize(
    ("filename", "source", "expected_code"),
    [
        (
            "src/a.py",
            "def f() -> None:\n    try:\n        work()\n    except Exception:\n        pass\n",
            "silent-broad-except",
        ),
        (
            "src/a.py",
            "import msgspec\nclass Frame(msgspec.Struct, gc=False):\n    rows: list[int]\n",
            "struct-gc-false-container",
        ),
        ("src/a.py", "def read(x: object) -> object:\n    return getattr(x, 'foo')\n", "literal-reflection"),
        ("src/a.py", "def city(p: dict) -> object:\n    return p.get('a', {}).get('b')\n", "chained-dict-get"),
        (
            "src/a.py",
            "def uid(d: dict) -> object:\n    return d.get('user_id') or d.get('userId')\n",
            "key-alias-fallback",
        ),
        ("src/io.mjs", 'import fs from "fs";\nexport const x = fs;\n', "js-missing-node-protocol"),
        ("src/c.ts", "export function f(x: any): number { return x; }\n", "internal-any"),
        ("src/c.ts", "export const v = (raw as unknown as string);\n", "unsafe-ts-assertion"),
        (
            "src/c.tsx",
            "export const L = (xs: string[]) => xs.map((x, i) => <li key={i}>{x}</li>);\n",
            "jsx-array-index-key",
        ),
        ("src/c.js", "export function f() { try { go(); } catch {} }\n", "silent-broad-except"),
        ("src/lib.rs", "pub fn f(s: &str) -> i32 { s.parse().unwrap() }\n", "rust-unwrap-in-prod"),
        ("src/lib.rs", "pub fn f() -> i32 { todo!() }\n", "rust-todo-macro"),
        ("src/lib.rs", "pub fn f(p: *const i32) -> i32 { unsafe { *p } }\n", "rust-unsafe-without-safety"),
        ("src/lib.rs", "#![allow(warnings)]\npub fn f() -> i32 { 1 }\n", "rust-broad-allow"),
        ("tests/it.rs", "#[test]\n#[ignore]\nfn t() { assert_eq!(1, 1); }\n", "rust-ignore-without-reason"),
        (
            "src/mo/k.mojo",
            "from python import PythonObject\nfn f(x: PythonObject) -> PythonObject:\n    return x\n",
            "mojo-python-interop-leak",
        ),
        ("src/mo/k.mojo", "def f(x, y):\n    return x + y\n", "mojo-untyped-def"),
        ("q/a.sql", "WITH empty AS (\n  -- note\n)\nSELECT 1;\n", "sql-comment-only-cte"),
        (
            "q/a.sql",
            "SELECT u.id, (SELECT count(*) FROM o WHERE o.uid = u.id) FROM u;\n",
            "sql-correlated-scalar-subquery",
        ),
        ("docs/g.md", "# 5-Tier Guide\n\nRun a cold-read review.\n", "prose-retired-term"),
        ("tests/test_audit_fix.py", "def test_ok() -> None:\n    assert True\n", "standalone-remediation-test"),
        (
            "tests/test_math.py",
            "def test_m() -> None:\n    for x in [1, 2, 3]:\n        assert x > 0\n",
            "loop-without-parametrize",
        ),
        ("tests/test_empty.py", "def test_noop() -> None:\n    x = 1 + 1\n", "missing-assertion"),
        (
            "tests/test_wait.py",
            "import time\ndef test_w() -> None:\n    time.sleep(0.1)\n    assert True\n",
            "real-sleep-in-test",
        ),
    ],
)
def test_multi_language_analyzers_detect_rules(filename: str, source: str, expected_code: str) -> None:
    """Built-in language analyzers detect expected rules uniformly across 6 languages."""
    analysis = analyze_source(filename, source, HealthConfig())
    assert expected_code in {f.code for f in analysis.findings}


def test_rust_cfg_test_exempts_unwrap_in_prod() -> None:
    """Rust unwrap inside #[cfg(test)] mod tests does not trigger rust-unwrap-in-prod."""
    source = (
        "pub fn ok(v: i32) -> i32 { v }\n"
        "#[cfg(test)]\n"
        "mod tests {\n"
        "    #[test]\n"
        "    fn parses() {\n"
        '        assert_eq!("7".parse::<i32>().unwrap(), 7);\n'
        "    }\n"
        "}\n"
    )
    analysis = analyze_source("src/lib.rs", source, HealthConfig())
    assert "rust-unwrap-in-prod" not in {f.code for f in analysis.findings}


@pytest.mark.parametrize(
    "cfg_item",
    ["#[cfg(test)]\nuse foo::bar;\n", "#[cfg(test)] use foo::bar;\n", "#[cfg(test)]\nmod tests;\n"],
)
def test_rust_cfg_test_semicolon_item_does_not_mark_following_code_as_test(cfg_item: str) -> None:
    """A semicolon-terminated `#[cfg(test)]` item ends the pending test scope before production code."""
    source = cfg_item + "pub fn parse(v: &str) -> i32 {\n    v.parse::<i32>().unwrap()\n}\n"
    analysis = analyze_source("src/lib.rs", source, HealthConfig())
    unwraps = [f for f in analysis.findings if f.code == "rust-unwrap-in-prod"]
    assert [f.line for f in unwraps] == [source.splitlines().index("    v.parse::<i32>().unwrap()") + 1]


def test_rust_cfg_test_semicolon_item_is_test_context() -> None:
    """The single-line item under `#[cfg(test)]` is itself test code."""
    source = '#[cfg(test)]\nstatic V: Lazy<i32> = Lazy::new(|| "1".parse().unwrap());\npub fn ok() {}\n'
    analysis = analyze_source("src/lib.rs", source, HealthConfig())
    assert "rust-unwrap-in-prod" not in {f.code for f in analysis.findings}


def test_symlinked_workspace_root_scans_files(tmp_path: Path) -> None:
    """Scanning `.` through a symlinked checkout finds the same files as the real root."""
    real = tmp_path / "real"
    (real / "src").mkdir(parents=True)
    (real / "src" / "mod.py").write_text("def f(x: int) -> int:\n    return x\n", encoding="utf-8")
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)

    report = run_scan(link, ["."], with_types=False, include_plugin_packs=False)
    assert report.file_count == 1
    assert report.root == real.resolve().as_posix()

    proc = subprocess.run(
        [sys.executable, "-m", "tools.health.cli", "scan", ".", "--no-types", "--format", "json"],
        cwd=link,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert decode_json(proc.stdout)["file_count"] == 1


def test_scan_reports_file_symlink_escaping_root(tmp_path: Path) -> None:
    """A file symlink pointing outside the workspace is reported by absolute path instead of crashing."""
    outside = tmp_path / "outside.py"
    outside.write_text("X = 1\n", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "inside.py").write_text("Y = 2\n", encoding="utf-8")
    (ws / "linked.py").symlink_to(outside)
    report = run_scan(ws, with_types=False, include_plugin_packs=False)
    assert report.file_count == 2


def test_baseline_paths_reject_escaping_symlinks(tmp_path: Path) -> None:
    """Baseline reads and writes stay in the workspace unless an outside path is given explicitly."""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "mod.py").write_text("X = 1\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "baseline.json").write_text('{"fingerprints": []}\n', encoding="utf-8")
    (ws / "escape.json").symlink_to(outside / "baseline.json")
    (ws / "escape-dir").symlink_to(outside, target_is_directory=True)

    assert resolve_baseline_path(ws, "base.json") == ws.resolve() / "base.json"
    assert resolve_baseline_path(ws, outside / "baseline.json", explicit=True) == outside / "baseline.json"
    for raw, explicit in (
        ("escape.json", True),
        (ws / "escape.json", True),
        ("escape-dir/new.json", True),
        ("../outside/baseline.json", True),
        (outside / "baseline.json", False),
    ):
        with pytest.raises(BaselinePathError):
            resolve_baseline_path(ws, raw, explicit=explicit)

    with pytest.raises(BaselinePathError):
        run_scan(ws, with_types=False, include_plugin_packs=False, baseline_path=ws / "escape.json")
    (ws / ".flow-health-baseline.json").symlink_to(outside / "baseline.json")
    with pytest.raises(BaselinePathError):
        run_scan(ws, with_types=False, include_plugin_packs=False)
    (ws / ".flow-health-baseline.json").unlink()

    for flag in ("--baseline", "--write-baseline"):
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "tools.health.cli",
                "--workspace",
                str(ws),
                "scan",
                "--no-types",
                flag,
                "escape-dir/b.json",
            ],
            env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 2
        assert "outside the workspace" in proc.stderr
    assert sorted(p.name for p in outside.iterdir()) == ["baseline.json"]


@pytest.mark.parametrize(
    ("comment", "expect_suppressed"),
    [
        ("# flow: ignore[literal-reflection] -- external plugin protocol", True),
        ("# flow: ignore[typing] -- dynamic wire adapter", True),
        ("# flow: ignore[all] -- blanket skip forbidden", False),
        ("# flow: ignore[*] -- wildcard skip forbidden", False),
        ("# flow: ignore[literal-reflection] -- no", False),
    ],
)
def test_inline_pragma_validation(comment: str, expect_suppressed: bool) -> None:
    """Inline pragmas require explicit rule/dimension target and reason >= 4 chars."""
    source = f"def read(x: object) -> object:\n    return getattr(x, 'name')  {comment}\n"
    analysis = analyze_source("src/mod.py", source, HealthConfig())
    codes = {f.code for f in analysis.findings}
    if expect_suppressed:
        assert "literal-reflection" not in codes
        assert len(analysis.suppressed) == 1
    else:
        assert "literal-reflection" in codes
        assert parse_ignore_pragmas(source) == {}


def test_markdown_fenced_pragma_skips_legacy_example() -> None:
    """Fenced code snippets annotated with prerelease/legacy pragma are skipped."""
    source = "# Example\n\n```python\n# pragma: legacy-example\ntry:\n    run()\nexcept Exception:\n    pass\n```\n"
    analysis = analyze_source("docs/ex.md", source, HealthConfig())
    assert "silent-broad-except" not in {f.code for f in analysis.findings}


def test_native_linter_json_parsers(tmp_path: Path) -> None:
    """Ruff, Oxlint, Biome, and Clippy JSON adapters emit normalized Findings."""
    ruff_raw = '[{"code":"F401","filename":"src/a.py","message":"unused","location":{"row":3,"column":1}}]'
    ox_raw = (
        '{"diagnostics":[{"code":"no-unused-vars","filename":"src/a.ts",'
        '"severity":"error","message":"unused","labels":[{"span":{"line":5,"column":2}}]}]}'
    )
    biome_raw = (
        '{"diagnostics":[{"category":"lint/suspicious/noExplicitAny","severity":"warning",'
        '"description":"avoid any","location":{"path":{"file":"src/b.tsx"},'
        '"sourceCode":"a\\nb\\nc","span":[4,5]}}]}'
    )
    clippy_raw = (
        '{"reason":"compiler-message","message":{"level":"warning",'
        '"code":{"code":"clippy::unwrap_used"},"message":"used unwrap",'
        '"spans":[{"file_name":"src/lib.rs","is_primary":true,"line_start":9,"column_start":5}]}}\n'
    )

    assert parse_ruff_json(ruff_raw, tmp_path)[0].code == "ruff:F401"
    assert parse_oxlint_json(ox_raw, tmp_path)[0].language == Language.TYPESCRIPT
    assert parse_biome_json(biome_raw, tmp_path)[0].dimension == Dimension.TYPING
    assert parse_clippy_json(clippy_raw, tmp_path)[0].line == 9


@pytest.mark.parametrize(
    ("pre", "yes", "no", "target", "local_any", "expected"),
    [
        ("int", "Never", "int", "str", False, "impossible-isinstance"),
        ("str", "str", "Never", "str", False, "redundant-isinstance"),
        ("str | None", "str", "None", "str", False, "isinstance-for-none"),
        ("Optional[int]", "int", "None", "int", False, "isinstance-for-none"),
        ("Any", "str", "Any", "str", True, "local-any-narrowing"),
        ("int | str", "int", "str", "int", False, "clean"),
    ],
)
def test_classify_narrowing_verdicts(
    pre: str,
    yes: str,
    no: str,
    target: str,
    local_any: bool,
    expected: str,
) -> None:
    """Zuban hover triples map to exact narrowing rule verdicts."""
    verdict, _ = classify_narrowing(pre, yes, no, target_type=target, origin_is_local_any=local_any)
    assert verdict == expected


def test_lsp_helpers_utf16_masking_and_hover_parser() -> None:
    """UTF-16 offsets, equal-length type-ignore masking, and hover markdown parsing stay exact."""
    line = "é = x"
    assert byte_col_to_utf16(line, len("é = ".encode())) == 4
    src = "# mypy: ignore-errors\nx: int = 1  # type: ignore[assignment]\n"
    masked = mask_file_type_ignores(src)
    assert len(masked) == len(src)
    assert "ignore-errors" not in masked
    assert "type: ignore" not in masked
    info = parse_hover_markdown("```python\n(variable) user: UserRecord | None\n```\n---\nActive user record.")
    assert info.type_text == "UserRecord | None"
    assert info.doc == "Active user record."


def test_build_isinstance_probes_tracks_local_any() -> None:
    """Probe extraction records pre/true/false offsets and flags locally erased Any variables."""
    src = (
        "from typing import Any\ndef f(x: Any) -> int:\n"
        "    if isinstance(x, str):\n        return len(x)\n    return 0\n"
    )
    probes = build_isinstance_probes("src/a.py", src)
    assert len(probes) == 1
    assert probes[0].origin_is_local_any is True
    assert probes[0].true_pos is not None


def test_pack_loading_and_dependency_gated_auto_discovery(tmp_path: Path) -> None:
    """TOML rule packs load only when workspace declares matching dependencies in auto mode."""
    packs_dir = tmp_path / ".flow" / "packs"
    packs_dir.mkdir(parents=True)
    litestar_pack = packs_dir / "demo-web.toml"
    litestar_pack.write_text(
        'retired_symbols = ["OldRouter"]\n\n'
        '[pack]\nname = "demo-web"\ndetect_dependencies = ["demo-web"]\n\n'
        '[rules]\nno-future-annotations = "required"\n\n'
        '[fakes."demo_web.Client"]\nfake = "demo_web.testing.TestClient"\nnote = "in-memory client"\n',
        encoding="utf-8",
    )
    assert load_pack_file(litestar_pack).name == "demo-web"
    assert load_packs(tmp_path, ("auto",), include_plugin_packs=False) == ()

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "app"\ndependencies = ["demo_web>=2.0"]\n',
        encoding="utf-8",
    )
    assert "demo-web" in detect_workspace_dependencies(tmp_path)
    cfg = load_health_config(tmp_path, include_plugin_packs=False)
    assert "demo-web" in cfg.loaded_packs
    assert "OldRouter" in cfg.retired_symbols
    assert any(f.fake == "demo_web.testing.TestClient" for f in cfg.fakes)


def test_tool_resolution_prefers_local_and_respects_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolver follows local venv -> global -> uvx/npx fallback and honors offline mode."""
    sub = "Scripts" if os.name == "nt" else "bin"
    exe_name = "zuban.exe" if os.name == "nt" else "zuban"
    local_bin = tmp_path / ".venv" / sub / exe_name
    local_bin.parent.mkdir(parents=True)
    local_bin.write_text("", encoding="utf-8")

    st_local = resolve_tool("zuban", tmp_path, offline=True)
    assert st_local.status == "local"
    assert st_local.command == (str(local_bin),)

    local_bin.unlink()
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/uvx" if name == "uvx" else None)
    assert resolve_tool("zuban", tmp_path, offline=False).status == "ephemeral-uvx"
    assert resolve_tool("zuban", tmp_path, offline=True).status == "missing"

    doc = run_doctor(tmp_path, offline=True)
    assert "tools" in doc


@pytest.mark.parametrize("fmt", ["text", "markdown", "json", "sarif", "html"])
def test_report_formatters_and_json_merge(tmp_path: Path, fmt: str) -> None:
    """All report formats render cleanly and --from-json merges saved reports."""
    f = Finding("internal-any", Dimension.TYPING, RuleLevel.SCORED, 0.5, Language.PYTHON, "src/a.py", 2, "avoid Any")
    report = build_report(str(tmp_path), [FileAnalysis("src/a.py", Language.PYTHON, False, 25, findings=(f,))])
    rendered = format_report(report, fmt, show_findings=True, explain=True)
    assert rendered.strip()
    if fmt == "sarif":
        parsed = decode_json(rendered)
        assert parsed["version"] == "2.1.0"
    elif fmt == "html":
        assert "<!doctype html>" in rendered
        assert "https://" not in rendered
    elif fmt == "json":
        p = tmp_path / "r1.json"
        p.write_text(rendered, encoding="utf-8")
        merged = merge_json_reports([p])
        assert merged.file_count == 1
        assert merged.scored_count == 1


def test_inspect_api_fakes_and_batch(tmp_path: Path) -> None:
    """AST public API outline, fake registry queries, and JSONL batch honor caps."""
    mod = tmp_path / "sample.py"
    mod.write_text(
        '"""Sample."""\n__all__ = ("PublicSvc",)\nclass PublicSvc:\n'
        "    def run(self, x: int) -> int:\n        return x\n"
        "    def _priv(self) -> None:\n        pass\n",
        encoding="utf-8",
    )
    out = inspect_api(mod)
    assert "PublicSvc" in out
    assert "_priv" not in out

    cfg = HealthConfig(fakes=(FakeEntry("pkg.Client", "pkg.FakeClient", "test double"),))
    assert inspect_fakes(cfg, query="client")[0]["fake"] == "pkg.FakeClient"
    batch_res = inspect_batch(
        tmp_path, '{"op": "fakes", "query": "Client"}\n{"op": "api", "target": "sample.py"}\n', config=cfg
    )
    assert len(batch_res) == 2


@pytest.mark.skipif(NODE_BIN is None, reason="node binary required")
def test_node_flow_cli_dispatches_health_and_inspect() -> None:
    """bin/flow.mjs forwards `flow health` and `flow inspect` directly to Python."""
    assert NODE_BIN is not None
    proc = subprocess.run(
        [NODE_BIN, str(REPO_ROOT / "bin" / "flow.mjs"), "health", "doctor", "--format", "json"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    payload = decode_json(proc.stdout)
    assert "tools" in payload
    assert len(RULES) >= 40


def test_conftest_sprawl_ratchet(tmp_path: Path) -> None:
    """Workspace scan enforces max_conftest_files and allowed_conftest."""
    (tmp_path / "tests" / "a").mkdir(parents=True)
    (tmp_path / "tests" / "b").mkdir(parents=True)
    (tmp_path / "tests" / "a" / "conftest.py").write_text("", encoding="utf-8")
    (tmp_path / "tests" / "b" / "conftest.py").write_text("", encoding="utf-8")
    cfg = HealthConfig(max_conftest_files=1, allowed_conftest=("tests/a/conftest.py",))
    report = run_scan(tmp_path, with_types=False, config=cfg)
    assert any(f.code == "conftest-sprawl-ratchet" for f in report.findings)


def test_python_cli_entrypoint_help() -> None:
    """Module CLI prints help cleanly with exit code 0."""
    proc = subprocess.run(
        [sys.executable, "-m", "tools.health.cli", "--help"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert "scan" in proc.stdout
    assert "doctor" in proc.stdout
