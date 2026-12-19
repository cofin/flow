"""Tests for `flow setup`, `flow sync`, `flow spec preflight`, and per-command `--help` through the CLI."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tools.validate import REPO_ROOT

NODE_BIN = shutil.which("node")
FLOW_BIN = REPO_ROOT / "bin" / "flow.mjs"

pytestmark = pytest.mark.skipif(NODE_BIN is None, reason="node binary required")


def _flow_raw(root: Path, *args: str) -> str:
    assert NODE_BIN is not None
    proc = subprocess.run(
        [NODE_BIN, str(FLOW_BIN), *args, "--root", str(root)],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout


def _flow(root: Path, *args: str) -> Any:
    return json.loads(_flow_raw(root, *args, "--json"))


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout.strip()


def _init_repo(root: Path) -> None:
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "dev@example.com")
    _git(root, "config", "user.name", "Dev User")
    _git(root, "config", "commit.gpgsign", "false")


def _commit_all(root: Path, message: str) -> str:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)
    return _git(root, "rev-parse", "--short=7", "HEAD")


def _bundle(root: Path, setup: dict[str, Any] | None = None) -> Path:
    bundle = root / ".agents" / "bundles"
    (bundle / "specs").mkdir(parents=True)
    state = setup or {
        "setup_status": "complete",
        "bundle_root": ".agents/bundles",
        "okf_version": "0.3",
        "stop_check": "enforce",
        "workflow_preferences": {
            "ignore_policy": "shared",
            "model_routing": "auto",
            "sha_tracking": "strict",
            "spec_branch": "flow-specs",
        },
    }
    (root / ".agents" / "setup-state.json").write_text(json.dumps(state), encoding="utf-8")
    (bundle / "index.md").write_text('---\nokf_version: "0.3"\n---\n\n# Root\n', encoding="utf-8")
    return bundle


def _codes(audit: dict[str, Any]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for issue in audit["issues"]:
        out.setdefault(issue["code"], []).append(issue["path"])
    return out


def test_setup_apply_keeps_frontmatter_and_fenced_blank_lines(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    (bundle / "knowledge").mkdir()
    clean = "---\ntype: Guide\ntitle: Workflow\nstatus: stable\n---\n\n# Project Workflow\n"
    (bundle / "knowledge" / "workflow.md").write_text(clean, encoding="utf-8")
    ruled = "---\ntype: Guide\ntitle: Ruled\n---\n\n# Ruled\n\nA\n\n---\n\nB\n\n```text\nx\n\n\n\ny\n---\n```\n"
    (bundle / "knowledge" / "ruled.md").write_text(ruled, encoding="utf-8")
    root_index = (bundle / "index.md").read_text(encoding="utf-8")

    dry = _flow(tmp_path, "setup", "apply", "--dry-run")
    assert ".agents/bundles/knowledge/ruled.md" in dry["updated_files"]
    assert ".agents/bundles/knowledge/workflow.md" not in dry["updated_files"]
    assert (bundle / "knowledge" / "ruled.md").read_text(encoding="utf-8") == ruled

    _flow(tmp_path, "setup", "apply")

    assert (bundle / "knowledge" / "workflow.md").read_text(encoding="utf-8") == clean
    assert (bundle / "index.md").read_text(encoding="utf-8") == root_index
    assert (bundle / "knowledge" / "ruled.md").read_text(encoding="utf-8") == (
        "---\ntype: Guide\ntitle: Ruled\n---\n\n# Ruled\n\nA\n\nB\n\n```text\nx\n\n\n\ny\n---\n```\n"
    )


def test_setup_apply_drops_legacy_setup_keys_and_fills_defaults(tmp_path: Path) -> None:
    _bundle(
        tmp_path,
        {
            "setup_status": "complete",
            "bundles_directory": ".agents/bundles",
            "beads_enabled": True,
            "beads_backend": "sqlite",
            "knowledge_catalog": {"enabled": False},
            "workflow_preferences": {"ignore_policy": "shared", "task_summary_storage": "git_notes"},
        },
    )
    codes = _codes(_flow(tmp_path, "setup", "audit"))
    assert "legacy_setup_keys" in codes
    assert "missing_setup_defaults" in codes

    _flow(tmp_path, "setup", "apply")
    state = json.loads((tmp_path / ".agents" / "setup-state.json").read_text(encoding="utf-8"))
    assert not {"bundles_directory", "beads_enabled", "beads_backend"} & state.keys()
    assert state["knowledge_catalog"] == {"enabled": False}
    assert state["stop_check"] == "enforce"
    prefs = state["workflow_preferences"]
    assert "task_summary_storage" not in prefs
    assert (prefs["model_routing"], prefs["sha_tracking"], prefs["spec_branch"]) == ("auto", "strict", "flow-specs")
    after = _codes(_flow(tmp_path, "setup", "audit"))
    assert "legacy_setup_keys" not in after
    assert "missing_setup_defaults" not in after


def test_setup_audit_reports_legacy_layout_files(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    agents = tmp_path / ".agents"
    for rel in ("index.md", "workflow.md", "config.json", "migration-inventory.json"):
        (agents / rel).write_text("{}\n", encoding="utf-8")
    (bundle / "flows.md").write_text("# Flows\n", encoding="utf-8")
    (bundle / "plans").mkdir()
    (bundle / "archive").mkdir()

    audit = _flow(tmp_path, "setup", "audit")
    codes = _codes(audit)
    assert sorted(codes["deprecated_artifact"]) == [
        ".agents/bundles/flows.md",
        ".agents/config.json",
        ".agents/index.md",
        ".agents/migration-inventory.json",
        ".agents/workflow.md",
    ]
    assert sorted(codes["nonstandard_layout"]) == [".agents/bundles/archive", ".agents/bundles/plans"]
    assert all(
        i.get("suggestion") for i in audit["issues"] if i["code"] in ("deprecated_artifact", "nonstandard_layout")
    )


def test_setup_audit_reports_broken_index_links(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    styles = bundle / "knowledge" / "code-styleguides"
    styles.mkdir(parents=True)
    (styles / "python.md").write_text("---\ntype: Guide\ntitle: Python\n---\n\n# Python\n", encoding="utf-8")
    (styles / "index.md").write_text(
        "# Styleguides\n\n- [Python](python.md)\n- [TypeScript](languages/typescript.md#rules)\n"
        "- [Site](https://example.com/x.md)\n- `[Inline](inline.md)`\n\n```md\n[Fenced](fenced.md)\n```\n",
        encoding="utf-8",
    )
    skills = tmp_path / ".agents" / "skills"
    skills.mkdir()
    (skills / "index.md").write_text("# Skills\n\n[API](api/SKILL.md)\n", encoding="utf-8")

    audit = _flow(tmp_path, "setup", "audit")
    assert sorted((b["path"], b["target"]) for b in audit["broken_links"]) == [
        (".agents/bundles/knowledge/code-styleguides/index.md", "languages/typescript.md"),
        (".agents/skills/index.md", "api/SKILL.md"),
    ]
    assert len(_codes(audit)["broken_link"]) == 2


def test_prd_only_specs_are_reported_and_migrated(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    bundle = _bundle(tmp_path)
    prd_dir = bundle / "specs" / "billing"
    prd_dir.mkdir()
    (prd_dir / "prd.md").write_text(
        "---\ntype: PRD\ntitle: Billing\nstate: planned\n---\n\n# Billing\n\n- [ ] Ship invoices\n", encoding="utf-8"
    )
    (bundle / "specs" / "empty-dir").mkdir()
    (tmp_path / "README.md").write_text("x\n", encoding="utf-8")
    _commit_all(tmp_path, "chore: seed")

    codes = _codes(_flow(tmp_path, "setup", "audit"))
    assert codes["prd_only_spec"] == [".agents/bundles/specs/billing"]
    assert codes["unrecognized_spec_dir"] == [".agents/bundles/specs/empty-dir"]
    status = _flow(tmp_path, "status")
    assert {d["flow_id"]: d["reason"] for d in status["skipped_spec_dirs"]} == {
        "billing": "prd_only",
        "empty-dir": "no_spec",
    }
    sync = _flow(tmp_path, "sync", "--local", "--dry-run")
    assert sorted(p["path"] for p in sync["problems"] if p["code"] == "SPEC_DIR_SKIPPED") == [
        ".agents/bundles/specs/billing",
        ".agents/bundles/specs/empty-dir",
    ]

    applied = _flow(tmp_path, "setup", "apply", "--migrate-specs")
    assert "billing" in applied["migrated_specs"]
    assert (prd_dir / "spec.md").is_file()
    assert not (prd_dir / "prd.md").exists()
    assert "billing" in [s["flow_id"] for s in _flow(tmp_path, "status")["specs"]]
    assert "(billing/spec.md)" in (bundle / "specs" / "index.md").read_text(encoding="utf-8")


def test_sync_never_stamps_unrelated_head_and_keeps_checklist_keys_inline(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    bundle = _bundle(tmp_path)
    checklist_dir = bundle / "specs" / "old-work"
    checklist_dir.mkdir()
    checklist_spec = (
        "---\ntype: Spec\nflow_id: old-work\ntitle: Old Work\nstate: completed\nhas_chapters: false\n---\n\n"
        "# Old Work\n\n- [x] 1.1 Parse config\n- [x] 1.2 Write report\n"
    )
    (checklist_dir / "spec.md").write_text(checklist_spec, encoding="utf-8")
    ws_dir = bundle / "specs" / "worksheet-flow"
    (ws_dir / "tasks").mkdir(parents=True)
    (ws_dir / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: worksheet-flow\ntitle: Worksheet Flow\n"
        "state: completed\nhas_chapters: false\n---\n\n"
        "- [x] t01 — Done long ago (tasks/t01-done.md)\n",
        encoding="utf-8",
    )
    task_text = (
        "---\ntype: Task\nid: worksheet-flow:t01\ntitle: Done long ago\n"
        "state: completed\nfiles: [legacy.py]\n---\n\n# Done\n"
    )
    (ws_dir / "tasks" / "t01-done.md").write_text(task_text, encoding="utf-8")
    (tmp_path / "unrelated.py").write_text("x = 1\n", encoding="utf-8")
    _commit_all(tmp_path, "feat: unrelated feature")

    report = _flow(tmp_path, "sync", "--local")
    assert report["stamped_commits"] == []
    assert sorted(m["task_id"] for m in report["missing_commits"] if m["commit"] is None) == [
        "old-work:t01",
        "old-work:t02",
        "worksheet-flow:t01",
    ]
    assert "commit:" not in (ws_dir / "tasks" / "t01-done.md").read_text(encoding="utf-8")
    spec_after = (checklist_dir / "spec.md").read_text(encoding="utf-8")
    assert not re.search(r"^(commit|claimed_by|claimed_at):", spec_after, re.M)

    head = _git(tmp_path, "rev-parse", "--short=7", "HEAD")
    stamped = _flow(tmp_path, "sync", "--local", "--flow", "old-work", "--stamp-head")
    assert sorted(s["task_id"] for s in stamped["stamped_commits"]) == ["old-work:t01", "old-work:t02"]
    spec_stamped = (checklist_dir / "spec.md").read_text(encoding="utf-8")
    assert f"- [x] [{head}] 1.1 Parse config" in spec_stamped
    assert f"- [x] [{head}] 1.2 Write report" in spec_stamped
    assert not re.search(r"^(commit|claimed_by|claimed_at):", spec_stamped, re.M)


def _preflight_spec(bundle: Path, read_set: list[str], verification: str, plan_commit: str) -> Path:
    spec_dir = bundle / "specs" / "anchors"
    (spec_dir / "tasks").mkdir(parents=True)
    (spec_dir / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: anchors\ntitle: Anchors\nstate: planned\nhas_chapters: false\n"
        f"plan_commit: {plan_commit}\n---\n\n# Anchors\n\n## 5. Implementation Plan\n\n"
        "- [ ] t01 — Build (tasks/t01-build.md)\n\nChapter check: `make lint-all`\n",
        encoding="utf-8",
    )
    reads = "".join(f'  - "{r}"\n' for r in read_set)
    (spec_dir / "tasks" / "t01-build.md").write_text(
        "---\ntype: Task\nid: anchors:t01\ntitle: Build\nstate: pending\nworksheet_format: compact\n"
        f"verification_strategy: unit\nread_set:\n{reads}files: [src/new_mod.py]\ntests: []\n---\n\n"
        "## Objective & Scope Boundary\nBuild.\n## Bounded Read Manifest\nSee read_set.\n"
        "## Contracts & Edge Cases\nNone.\n"
        f"## Test Matrix\nNone.\n## Verification\n`{verification}`\n## Acceptance Criteria\nPasses.\n",
        encoding="utf-8",
    )
    return spec_dir


def test_preflight_line_anchors_plan_commit_and_slow_checks(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    bundle = _bundle(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "core.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    plan = _commit_all(tmp_path, "feat: core")
    _preflight_spec(bundle, ["src/core.py:1-2", "src/new_mod.py:3"], "make check", plan)

    findings = _flow(tmp_path, "spec", "preflight", "anchors")["findings"]
    codes = {f["code"] for f in findings}
    assert "TARGET_PATH_MISSING" not in codes
    assert "PLAN_COMMIT_MISSING" not in codes
    assert "PLAN_ANCHORS_STALE" not in codes
    slow = sorted(f["message"].split("'")[1] for f in findings if f["code"] == "SLOW_CHAPTER_CHECK")
    assert slow == ["check", "lint-all"]

    (tmp_path / "src" / "core.py").write_text("def run():\n    return 2\n", encoding="utf-8")
    _commit_all(tmp_path, "fix: core")
    stale = _flow(tmp_path, "spec", "preflight", "anchors")["findings"]
    assert any(f["code"] == "PLAN_ANCHORS_STALE" and "src/core.py" in f["message"] for f in stale)

    spec_md = bundle / "specs" / "anchors" / "spec.md"
    spec_md.write_text(
        spec_md.read_text(encoding="utf-8").replace(f"plan_commit: {plan}", "plan_commit: 1e737c47"), encoding="utf-8"
    )
    state_path = tmp_path / ".agents" / "setup-state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["workflow_preferences"]["slow_check_targets"] = []
    state_path.write_text(json.dumps(state), encoding="utf-8")
    missing = _flow(tmp_path, "spec", "preflight", "anchors")
    assert any(f["code"] == "PLAN_COMMIT_MISSING" and f["severity"] == "warning" for f in missing["findings"])
    assert not any(f["code"] == "SLOW_CHAPTER_CHECK" for f in missing["findings"])
    sync = _flow(tmp_path, "sync", "--local", "--dry-run")
    assert any(p["code"] == "PLAN_COMMIT_MISSING" for p in sync["problems"])


def test_setup_audit_flags_research_cited_by_open_spec(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    (bundle / "research").mkdir()
    (bundle / "research" / "cache-study.md").write_text(
        "---\ntype: Research\ntitle: Cache\n---\n\n# Cache\n", encoding="utf-8"
    )
    (bundle / "research" / "unused.md").write_text(
        "---\ntype: Research\ntitle: Unused\n---\n\n# Unused\n", encoding="utf-8"
    )
    spec_dir = bundle / "specs" / "cache"
    spec_dir.mkdir()
    (spec_dir / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: cache\ntitle: Cache\nstate: active\n---\n\n"
        "# Cache\n\nSee ../../research/cache-study.md.\n",
        encoding="utf-8",
    )
    assert _codes(_flow(tmp_path, "setup", "audit"))["research_needs_promotion"] == [
        ".agents/bundles/research/cache-study.md"
    ]


def test_subcommand_help_describes_flags_and_writes(tmp_path: Path) -> None:
    apply_help = _flow_raw(tmp_path, "setup", "apply", "--help")
    assert apply_help.startswith("flow setup apply")
    assert "--dry-run" in apply_help
    assert "Writes:" in apply_help
    group_help = _flow_raw(tmp_path, "setup", "--help")
    assert "setup audit" in group_help
    assert "setup apply" in group_help
    assert "--stamp-head" in _flow_raw(tmp_path, "help", "sync")
    assert _flow_raw(tmp_path, "--help").startswith("flow — ")


def test_router_discloses_all_internal_guides_on_demand() -> None:
    root = REPO_ROOT / "skills" / "flow"
    router = (root / "SKILL.md").read_text(encoding="utf-8")
    assert "disable-model-invocation" not in router.split("---", 2)[1]
    guides = {p.stem for p in (root / "guides").glob("*.md")}
    assert guides == {
        "flow-setup",
        "flow-planning",
        "flow-execution",
        "flow-dispatch",
        "flow-learn",
        "flow-docs",
        "flow-completion",
        "debloat",
        "okf",
        "multi-harness-plugins",
    }
    for name in guides:
        assert f"(guides/{name}.md)" in router
        assert "```" in (root / "guides" / f"{name}.md").read_text(encoding="utf-8")


def test_checklist_trailing_sha_is_read_and_setext_headings_survive_apply(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    bundle = _bundle(tmp_path)
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    sha = _commit_all(tmp_path, "feat: a")
    spec_dir = bundle / "specs" / "trail"
    spec_dir.mkdir()
    (spec_dir / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: trail\ntitle: Trail\nstate: completed\nhas_chapters: false\n---\n\n"
        f"# Trail\n\n- [x] 1.1 Parse config [{sha}]\n",
        encoding="utf-8",
    )
    (bundle / "knowledge").mkdir()
    (bundle / "knowledge" / "setext.md").write_text(
        "---\ntype: Guide\ntitle: Setext\n---\n\nIntro\n\nUsage\n---\n\nRun it.\n", encoding="utf-8"
    )

    task = _flow(tmp_path, "spec", "status", "trail")["spec"]["tasks"][0]
    assert (task["title"], task["commit"]) == ("1.1 Parse config", sha)
    report = _flow(tmp_path, "sync", "--local", "--flow", "trail")
    assert report["missing_commits"] == []
    assert report["stamped_commits"] == []

    _flow(tmp_path, "setup", "apply")
    assert (bundle / "knowledge" / "setext.md").read_text(encoding="utf-8") == (
        "---\ntype: Guide\ntitle: Setext\n---\n\nIntro\n\n## Usage\n\nRun it.\n"
    )


def test_default_verification_skips_slow_targets_and_closeout_never_stamps_fake_sha(tmp_path: Path) -> None:
    assert NODE_BIN is not None
    (tmp_path / "Makefile").write_text("check:\n\techo all\ntest:\n\techo unit\n", encoding="utf-8")
    engine_uri = (REPO_ROOT / "sidecars" / "studio" / "spec" / "spec-engine.mjs").as_uri()
    js = (
        f"import {{ detectWorkspaceVerificationCommands }} from {json.dumps(engine_uri)};"
        f"process.stdout.write(JSON.stringify(detectWorkspaceVerificationCommands({json.dumps(str(tmp_path))})));"
    )
    proc = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", js], capture_output=True, text=True, encoding="utf-8", check=True
    )
    detected = json.loads(proc.stdout)
    assert detected["commands"][:2] == ["make check", "make test"]
    assert detected["primary"] == "make test"

    bundle = _bundle(tmp_path)
    spec_dir = bundle / "specs" / "done"
    spec_dir.mkdir()
    (spec_dir / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: done\ntitle: Done\nstate: active\nhas_chapters: false\n---\n\n# Done\n",
        encoding="utf-8",
    )
    closed = _flow(tmp_path, "spec", "closeout", "done", "--apply", "--keep", "--verified-by", "human:dev")
    assert closed["last_reviewed_commit"] is None
    assert "0000000" not in (spec_dir / "spec.md").read_text(encoding="utf-8")


def _parse_flow_flags(*argv: str) -> dict[str, Any]:
    assert NODE_BIN is not None
    js = (
        f"import {{ parseFlowFlags }} from {json.dumps(FLOW_BIN.as_uri())};"
        f"const opts = parseFlowFlags({json.dumps(list(argv))});"
        "process.stdout.write(JSON.stringify({ ...opts, _at: opts._at }));"
    )
    proc = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", js], capture_output=True, text=True, encoding="utf-8", check=True
    )
    parsed: dict[str, Any] = json.loads(proc.stdout)
    return parsed


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["agent", "list", "--status", "running"], {"_": ["agent", "list"], "status": "running"}),
        (["agent", "list", "--status=idle"], {"_": ["agent", "list"], "status": "idle"}),
        (["install-cli", "--status", "extra"], {"_": ["install-cli", "extra"], "status": True}),
        (["git", "stack-check", "--branches", "a,b"], {"_": ["git", "stack-check"], "branches": "a,b"}),
        (["status", "--branches", "demo"], {"_": ["status", "demo"], "branches": True}),
        (["okf", "scan", "--grep", "-h"], {"_": ["okf", "scan"], "grep": "-h"}),
        (["okf", "scan", "--grep=--help"], {"_": ["okf", "scan"], "grep": "--help"}),
        (["sync", "--json=false", "--flow=a=b"], {"_": ["sync"], "json": False, "flow": "a=b"}),
        (
            ["spec", "activity", "--parent-conv", "--file", "x.py"],
            {"_": ["spec", "activity"], "parent-conv": "", "file": "x.py"},
        ),
        (["spec", "claim", "--", "--tasks", "-h"], {"_": ["spec", "claim", "--tasks", "-h"]}),
        (["sync", "-h"], {"_": ["sync"], "help": True}),
    ],
)
def test_flow_flags_follow_per_command_schemas(argv: list[str], expected: dict[str, Any]) -> None:
    parsed = _parse_flow_flags(*argv)
    parsed.pop("_at")
    assert parsed == expected


def test_flow_okf_grep_value_is_not_help_and_group_may_follow_flags(tmp_path: Path) -> None:
    (tmp_path / "index.md").write_text('---\nokf_version: "0.3"\ntitle: Demo\n---\n\n# Demo\n', encoding="utf-8")
    assert _parse_flow_flags("--json", "okf", "scan")["_at"] == [1, 2]
    scanned = json.loads(_flow_raw(tmp_path, "--json", "okf", "scan", str(tmp_path), "--grep", "-h"))
    assert scanned["bundle"]["path"] == str(tmp_path)
    assert _flow_raw(tmp_path, "okf", "scan", "--help").startswith("flow okf scan")


def _linked_worktree(tmp_path: Path, policy: str, *, track_agents: bool) -> tuple[Path, Path]:
    main = tmp_path / "main"
    wt = tmp_path / "wt"
    main.mkdir()
    _init_repo(main)
    (main / "app.py").write_text("X = 1\n", encoding="utf-8")
    (main / ".tool-cache").mkdir()
    agents = main / ".agents"
    (agents / "bundles").mkdir(parents=True)
    (agents / "setup-state.json").write_text(
        json.dumps({"workflow_preferences": {"ignore_policy": policy}}), encoding="utf-8"
    )
    (agents / "bundles" / "index.md").write_text("# Demo\n", encoding="utf-8")
    _git(main, "add", "app.py", *([".agents"] if track_agents else []))
    _git(main, "commit", "-q", "-m", "chore: seed")
    _git(main, "worktree", "add", "-q", "-b", "feat/wt", str(wt))
    return main, wt


@pytest.mark.parametrize("name", ["..", ".", "../escape", "a/b", "a\\b", "/abs", "C:evil", ".agents", "a\x00b"])
def test_worktree_bootstrap_rejects_unsafe_link_names(tmp_path: Path, name: str) -> None:
    assert NODE_BIN is not None
    _, wt = _linked_worktree(tmp_path, "local-only", track_agents=False)
    worktree_uri = (REPO_ROOT / "sidecars" / "studio" / "core" / "worktree.mjs").as_uri()
    js = (
        f"import {{ inspectOrBootstrapWorktree }} from {json.dumps(worktree_uri)};"
        f"const opts = {{ createLinks: true, extraLinks: [{json.dumps(name)}] }};"
        f"try {{ inspectOrBootstrapWorktree({json.dumps(str(wt))}, opts); }}"
        "catch (err) { process.stdout.write(err.message); }"
    )
    proc = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", js], capture_output=True, text=True, encoding="utf-8", check=True
    )
    assert "Invalid worktree link entry" in proc.stdout
    assert not (wt / ".agents").is_symlink()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["main", "wt"]


def test_worktree_bootstrap_links_custom_entries(tmp_path: Path) -> None:
    main, wt = _linked_worktree(tmp_path, "local-only", track_agents=False)
    data = _flow(wt, "worktree", "bootstrap", "--link", ".tool-cache")
    assert ".tool-cache" in data["linked_artifacts"]
    link = wt / ".tool-cache"
    assert link.is_symlink() or link.is_junction()
    assert (wt / ".agents").resolve() == (main / ".agents").resolve()


@pytest.mark.parametrize("policy", ["shared", "local-only"])
def test_worktree_bootstrap_never_links_over_tracked_agents(tmp_path: Path, policy: str) -> None:
    _, wt = _linked_worktree(tmp_path, policy, track_agents=True)
    _flow(wt, "worktree", "bootstrap")
    assert not (wt / ".agents").is_symlink()
    assert (wt / ".agents" / "bundles" / "index.md").is_file()

    shutil.rmtree(wt / ".agents")
    _flow(wt, "worktree", "bootstrap")
    assert not (wt / ".agents").exists()
    assert _git(wt, "status", "--porcelain", "--", ".agents").startswith("D")


def test_setup_audit_flags_outdated_okf_version_and_apply_migrates(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    state_path = tmp_path / ".agents" / "setup-state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["okf_version"] = "0.2"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    (bundle / "index.md").write_text(
        '---\nokf_version: "0.2"\ntitle: Root\ndescription: Root bundle.\n---\n\n# Root\n',
        encoding="utf-8",
    )
    (bundle / "knowledge").mkdir()
    (bundle / "knowledge" / "guide.md").write_text(
        "---\ntype: Guide\ntitle: Guide\ndescription: A guide.\nresource: knowledge/guide.md\n---\n\n# Guide\n",
        encoding="utf-8",
    )

    audit = _flow(tmp_path, "setup", "audit")
    outdated = [i for i in audit["issues"] if i["code"] == "okf_version_outdated"]
    assert sorted(i["path"] for i in outdated) == [".agents/bundles/index.md", ".agents/setup-state.json"]
    assert all(i["auto_fixable"] and "flow okf migrate" in i["message"] for i in outdated)
    assert audit["needs_migration"] is True
    summary = audit["okf_validation"]
    assert summary["okf_version"] == "0.2"
    assert summary["by_code"]["W119"] == 1
    assert summary["top_codes"][0] == {"code": "W119", "level": "warning", "count": 1}
    assert summary["warnings"] >= 1

    applied = _flow(tmp_path, "setup", "apply")
    assert "okf_migrated" in applied["actions"]
    assert 'okf_version: "0.3"' in (bundle / "index.md").read_text(encoding="utf-8")
    assert "resource: /knowledge/guide.md" in (bundle / "knowledge" / "guide.md").read_text(encoding="utf-8")
    assert json.loads(state_path.read_text(encoding="utf-8"))["okf_version"] == "0.3"
    after = _flow(tmp_path, "setup", "audit")
    assert "okf_version_outdated" not in _codes(after)
    assert "W119" not in after["okf_validation"]["by_code"]


@pytest.mark.parametrize(("body", "title"), [("# Demo Docs\n\nIntro.\n", "Demo Docs"), ("Intro.\n", None)])
def test_setup_apply_titles_frontmatter_free_root_index(tmp_path: Path, body: str, title: str | None) -> None:
    bundle = _bundle(tmp_path)
    (bundle / "index.md").write_text(body, encoding="utf-8")

    applied = _flow(tmp_path, "setup", "apply")

    assert "okf_migrated" in applied["actions"]
    text = (bundle / "index.md").read_text(encoding="utf-8")
    keys = {k: v for k, _, v in (line.partition(": ") for line in text.split("---\n")[1].splitlines())}
    assert keys["title"].strip('"') == (title or f"{tmp_path.name} Bundle")
    assert keys["description"].strip('"') == f"Open Knowledge Format v0.3 bundle for {tmp_path.name}."
    assert text.endswith(body)


WORKFLOW_MD = """---
type: Guide
title: Workflow
description: Verification commands.
---

# Workflow

```bash
# fast chapter check (< 60s - run once per chapter group): make lint-all && make lint
# full release check (run once at finish): make check && make core-wheel-check && make missing-target
# docs check: make docs && make -f docs/Makefile html && make -C sub anything
# parallel check: make -j 8 lint && make --jobs 4 -l 2.5 -o docs check && make -I mk docs
```

## Fast Chapter Gate

- `just clippy-all` then `npm run test`
"""


def test_setup_audit_checks_fast_chapter_check_and_make_targets(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    (bundle / "knowledge").mkdir()
    (bundle / "knowledge" / "workflow.md").write_text(WORKFLOW_MD, encoding="utf-8")
    marker = tmp_path / "executed"
    (tmp_path / "Makefile").write_text(
        f"X := $(shell touch {marker})\n.PHONY: lint check\nlint check:\n\t+touch {marker}\n"
        "%-wheel-check: ; @echo $@\ninclude mk/docs.mk\nVAR = not:a-rule\n",
        encoding="utf-8",
    )
    (tmp_path / "mk").mkdir()
    (tmp_path / "mk" / "docs.mk").write_text("docs:: build\n\t@echo docs\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "Makefile").write_text("html:\n\t@echo html\n", encoding="utf-8")

    audit = _flow(tmp_path, "setup", "audit")
    workflow_rel = ".agents/bundles/knowledge/workflow.md"
    slow = [i for i in audit["issues"] if i["code"] == "fast_check_slow_target"]
    assert [i["message"].split("'")[1] for i in slow] == ["lint-all"]
    assert all(i["path"] == workflow_rel and "slow_check_targets" in i["suggestion"] for i in slow)
    unresolved = sorted(i["message"].split("'")[1] for i in audit["issues"] if i["code"] == "make_target_unresolved")
    assert unresolved == ["make lint-all", "make missing-target"]
    assert not marker.exists()
    fast = audit["fast_check"]
    assert fast["commands"] == ["make lint-all && make lint", "just clippy-all", "npm run test"]
    assert fast["make"]["makefile"] == "Makefile"
    assert audit["needs_migration"] is False

    state_path = tmp_path / ".agents" / "setup-state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["workflow_preferences"]["slow_check_targets"] = ["clippy-*"]
    state_path.write_text(json.dumps(state), encoding="utf-8")
    custom = _flow(tmp_path, "setup", "audit")
    assert [i["message"].split("'")[1] for i in custom["issues"] if i["code"] == "fast_check_slow_target"] == [
        "clippy-all"
    ]

    (tmp_path / "Makefile").unlink()
    bare = _flow(tmp_path, "setup", "audit")["fast_check"]["make"]
    assert bare["makefile"] is None
    assert {u["target"] for u in bare["unresolved"]} == {
        "lint-all",
        "lint",
        "check",
        "core-wheel-check",
        "missing-target",
        "docs",
    }
    assert all("no GNUmakefile" in u["detail"] for u in bare["unresolved"])


def _parse_flow_error(*argv: str) -> str:
    assert NODE_BIN is not None
    js = (
        f"import {{ parseFlowFlags }} from {json.dumps(FLOW_BIN.as_uri())};"
        f"try {{ parseFlowFlags({json.dumps(list(argv))}); process.stdout.write('ok'); }}"
        "catch (err) { process.stdout.write(err.message); }"
    )
    proc = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", js], capture_output=True, text=True, encoding="utf-8", check=True
    )
    return proc.stdout


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (
            ["spec", "claim", "x", "--bogus"],
            "Unknown flag '--bogus' for 'flow spec claim'. Run 'flow spec claim --help'.",
        ),
        (["okf", "scan", "--bogus=1"], "Unknown flag '--bogus' for 'flow okf scan'. Run 'flow okf scan --help'."),
        (["spec", "--bogus", "claim"], "Unknown flag '--bogus' for 'flow spec'. Run 'flow spec --help'."),
        (["install-cli", "--force"], "Unknown flag '--force' for 'flow install-cli'. Run 'flow install-cli --help'."),
        (["spec", "--flow", "a", "claim"], "ok"),
        (["spec", "--branch", "b", "pr"], "ok"),
        (
            ["spec", "share", "a", "--branch"],
            "Unknown flag '--branch' for 'flow spec share'. Run 'flow spec share --help'.",
        ),
        (["health", "scan", "--format", "json"], "ok"),
        (["nosuch", "--anything"], "ok"),
    ],
)
def test_flow_flags_reject_flags_the_command_does_not_read(argv: list[str], expected: str) -> None:
    assert _parse_flow_error(*argv) == expected


def _install_cli(tmp_path: Path, bin_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
    assert NODE_BIN is not None
    env = {"FLOW_CLI_BIN_DIR": str(bin_dir), "PATH": str(bin_dir), "HOME": str(tmp_path)}
    return subprocess.run(
        [NODE_BIN, str(FLOW_BIN), "install-cli", *args],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlink shim")
def test_install_cli_status_separates_existing_stale_shim_from_current(tmp_path: Path) -> None:
    other = tmp_path / "other-install"
    (other / "bin").mkdir(parents=True)
    (other / "bin" / "flow.mjs").write_text("// old\n", encoding="utf-8")
    (other / "package.json").write_text(json.dumps({"name": "flow", "version": "0.0.1"}), encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "flow").symlink_to(other / "bin" / "flow.mjs")
    this_version = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))["version"]

    stale = json.loads(_install_cli(tmp_path, bin_dir, "--status", "--json").stdout)
    assert (stale["exists"], stale["current"], stale["installed"]) == (True, False, False)
    assert stale["target"] == str((other / "bin" / "flow.mjs").resolve())
    assert stale["target_version"] == "0.0.1"
    assert stale["version"] == this_version
    assert stale["on_path"] is True

    text = _install_cli(tmp_path, bin_dir, "--status").stdout
    assert "exists=true, current=false" in text
    assert "(v0.0.1)" in text
    assert (
        f"""points at another Flow install, not this one (v{this_version}). Run 'node "{FLOW_BIN}" install-cli'"""
        in text
    )

    _install_cli(tmp_path, bin_dir)
    current = json.loads(_install_cli(tmp_path, bin_dir, "--status", "--json").stdout)
    assert (current["exists"], current["current"], current["target_version"]) == (True, True, this_version)
    assert "another Flow install" not in _install_cli(tmp_path, bin_dir, "--status").stdout

    (bin_dir / "flow").unlink()
    missing_text = _install_cli(tmp_path, bin_dir, "--status").stdout
    assert "exists=false, current=false, target=none" in missing_text
    assert "install-cli' to install it." in missing_text


def test_make_audit_ignores_only_shell_comments(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    (bundle / "knowledge").mkdir()
    (tmp_path / "Makefile").write_text("install:\n", encoding="utf-8")
    (bundle / "knowledge/workflow.md").write_text(
        "```bash\n"
        "make install # uv sync\n"
        "make install missing # uv sync && make ignored\n"
        "make VAR='a # b' single\n"
        'make VAR="a # b" double\n'
        r"make \# escaped"
        "\n"
        "make VAR=value#hash attached\n"
        "```\n",
        encoding="utf-8",
    )
    audit = _flow(tmp_path, "setup", "audit")
    missing = {i["message"].split("'")[1] for i in audit["issues"] if i["code"] == "make_target_unresolved"}
    assert missing == {"make missing", "make single", "make double", "make escaped", "make attached"}


def test_studio_resolves_mise_before_volta_with_minimal_path(tmp_path: Path) -> None:
    assert NODE_BIN
    binary = "node.exe" if sys.platform == "win32" else "node"
    mise = tmp_path / ".local/share/mise/shims" / binary
    volta = tmp_path / ".volta/bin" / binary
    for shim in (mise, volta):
        shim.parent.mkdir(parents=True)
        shim.touch()
    module = (REPO_ROOT / "sidecars/studio/core/fs-io.mjs").as_uri()
    script = f"""
import {{resolveNodeBinary}} from {json.dumps(module)};
const HOME = {json.dumps(str(tmp_path))};
console.log(resolveNodeBinary({{ HOME, PATH: "" }}));
console.log(resolveNodeBinary({{ HOME, PATH: {json.dumps(str(volta.parent))} }}));
"""
    output = subprocess.check_output([NODE_BIN, "--input-type=module", "-e", script], text=True)
    assert output.splitlines() == [str(mise), str(volta)]
