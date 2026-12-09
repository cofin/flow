"""Tests for the consolidated multi-harness repository validator."""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tools.prose import ProseLinter
from tools.validate import (
    EXPECTED_AGENTS,
    EXPECTED_SKILLS,
    MAX_EXECUTOR_SCHEMA_CARD_LINES,
    MAX_PLAN_SCHEMA_CARD_LINES,
    MAX_SKILL_FILE_BYTES,
    READONLY_AGENTS,
    REPO_ROOT,
    _collect_awaited_call_ids,
    _lint_workflow_source,
    main,
    validate_agents,
    validate_anti_sprawl,
    validate_content_hygiene,
    validate_hooks,
    validate_lockfile,
    validate_manifests,
    validate_markdown_links,
    validate_okf_bundle,
    validate_repository,
    validate_schema_cards,
    validate_skills,
    validate_workflows,
)
from workflows.flow_common import (
    _strip_read_file_framing,
    compose_worker_prompt,
    resolve_workspace_commands,
)


def test_validate_repository_passes_on_live_checkout() -> None:
    """Verify that the live repository passes all multi-harness validation checks."""
    assert validate_repository(REPO_ROOT) == []
    assert main([]) == 0


def test_validate_manifests_detects_version_mismatch_and_invalid_keys(tmp_path: Path) -> None:
    """Verify that manifest validation flags version drift and disallowed Antigravity keys."""
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "flow"\nversion = "0.26.0"\n', encoding="utf-8")
    (tmp_path / "package.json").write_text(
        json.dumps({"name": "flow", "version": "0.25.0", "main": ".opencode/plugins/flow.js"}),
        encoding="utf-8",
    )
    (tmp_path / "plugin.json").write_text(
        json.dumps({"name": "flow", "displayName": "Flow", "version": "0.26.0", "hooks": "./hooks.json"}),
        encoding="utf-8",
    )
    (tmp_path / ".claude-plugin").mkdir()
    (tmp_path / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "flow", "version": "0.26.0", "hooks": "./hooks/hooks-claude.json"}),
        encoding="utf-8",
    )
    (tmp_path / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"plugins": [{"name": "flow", "version": "0.26.0", "source": "./"}]}),
        encoding="utf-8",
    )
    (tmp_path / ".codex-plugin").mkdir()
    (tmp_path / ".codex-plugin" / "plugin.json").write_text(
        json.dumps({"name": "flow", "version": "0.26.0"}),
        encoding="utf-8",
    )
    (tmp_path / ".cursor-plugin").mkdir()
    (tmp_path / ".cursor-plugin" / "plugin.json").write_text(
        json.dumps({"name": "flow", "version": "0.26.0", "hooks": "./hooks/hooks-cursor.json"}),
        encoding="utf-8",
    )
    (tmp_path / ".agents" / "plugins").mkdir(parents=True)
    (tmp_path / ".agents" / "plugins" / "marketplace.json").write_text(
        json.dumps({"plugins": [{"name": "flow", "version": "0.26.0", "source": {"path": "./"}}]}),
        encoding="utf-8",
    )

    errors = validate_manifests(tmp_path)
    assert any("package.json: version" in err for err in errors)
    assert any("disallowed Antigravity manifest keys: ['hooks']" in err for err in errors)

    (tmp_path / "vscode-extension").mkdir()
    (tmp_path / "vscode-extension" / "package.json").write_text(
        json.dumps({"name": "flow-studio", "version": "0.24.0", "main": "./extension.mjs"}),
        encoding="utf-8",
    )
    ext_errors = validate_manifests(tmp_path)
    assert any("vscode-extension/package.json: version" in err for err in ext_errors)
    assert any("main './extension.mjs' must be the bundled './extension.js'" in err for err in ext_errors)
    assert any("Missing vscode-extension/src/extension.mjs" in err for err in ext_errors)


@pytest.mark.parametrize(
    ("package_overrides", "expected_error"),
    (
        ({"exports": None}, "package.json: exports '.' and './server' must be './.opencode/plugins/flow.js'"),
        (
            {"exports": {".": "./.opencode/plugins/flow.js"}},
            "package.json: exports '.' and './server' must be './.opencode/plugins/flow.js'",
        ),
        ({"files": None}, "package.json: files must include '.opencode/plugins/', 'agents/', and 'skills/'"),
        (
            {"files": [".opencode/plugins/"]},
            "package.json: files must include '.opencode/plugins/', 'agents/', and 'skills/'",
        ),
    ),
)
def test_validate_manifests_requires_opencode_package_entrypoints(
    tmp_path: Path,
    package_overrides: dict[str, object],
    expected_error: str,
) -> None:
    """Verify package.json keeps OpenCode local-directory exports and ships the plugin's skills and agents."""
    package = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))
    for key, value in package_overrides.items():
        if value is None:
            package.pop(key, None)
        else:
            package[key] = value
    (tmp_path / "package.json").write_text(json.dumps(package), encoding="utf-8")
    shutil.copy2(REPO_ROOT / "pyproject.toml", tmp_path / "pyproject.toml")

    assert expected_error in validate_manifests(tmp_path)


def test_validate_hooks_enforces_stop_hook_schemas_and_dynamic_opencode_context(tmp_path: Path) -> None:
    """Verify validate_hooks flags nested Antigravity Stop matchers, missing loop_limit, and static OpenCode caching."""
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir(parents=True)
    for script_name in ("session-start.sh", "session-start.ps1", "stop-check.sh", "stop-check.ps1"):
        shutil.copy2(REPO_ROOT / "hooks" / script_name, hooks_dir / script_name)

    (tmp_path / "hooks.json").write_text(
        json.dumps(
            {
                "flow-session-start": {"SessionStart": [{"type": "command", "command": "sh ./hooks/session-start.sh"}]},
                "flow-stop-check": {
                    "Stop": [{"matcher": "*", "hooks": [{"type": "command", "command": "sh ./hooks/stop-check.sh"}]}]
                },
            }
        ),
        encoding="utf-8",
    )
    (hooks_dir / "hooks-claude.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [
                        {
                            "matcher": "startup",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "sh ./hooks/session-start.sh",
                                    "commandWindows": "powershell -File ${CLAUDE_PLUGIN_ROOT}/hooks/session-start.ps1",
                                    "powershell": "powershell -File ${CLAUDE_PLUGIN_ROOT}/hooks/session-start.ps1",
                                }
                            ],
                        }
                    ],
                    "Stop": [{"type": "command", "command": "sh ./hooks/stop-check.sh"}],
                }
            }
        ),
        encoding="utf-8",
    )
    (hooks_dir / "hooks-cursor.json").write_text(
        json.dumps(
            {
                "version": 1,
                "hooks": {
                    "sessionStart": [{"command": "sh ./hooks/session-start.sh --harness cursor"}],
                    "stop": [{"command": "sh ./hooks/stop-check.sh --harness cursor"}],
                },
            }
        ),
        encoding="utf-8",
    )
    opencode_dir = tmp_path / ".opencode" / "plugins"
    opencode_dir.mkdir(parents=True)
    (opencode_dir / "flow.js").write_text(
        'const flowPlugin = { id: "flow", async setup(ctx) {\n'
        "  const summary = readBundleSummary(ctx.cwd);\n"
        "  return { 'experimental.chat.system.transform': async () => summary };\n"
        "} };\n",
        encoding="utf-8",
    )

    errors = validate_hooks(tmp_path)
    assert "hooks.json: Antigravity Stop must be a flat array of command handlers" in errors
    assert "hooks/hooks-claude.json: Stop must use nested matcher format" in errors
    assert "hooks/hooks-cursor.json: must declare hooks.stop with integer loop_limit" in errors
    assert ".opencode/plugins/flow.js: must invoke readBundleSummary dynamically per turn" in errors
    assert any(err.startswith(".opencode/plugins/flow.js: must not use V1 hooks") for err in errors)


def test_validate_skills_enforces_byte_cap_and_frontmatter(tmp_path: Path) -> None:
    """Verify that skill validation enforces the 24 KB Antigravity cap and description rules."""
    skills_dir = tmp_path / "skills"
    for name in EXPECTED_SKILLS:
        sdir = skills_dir / name
        sdir.mkdir(parents=True)
        (sdir / "SKILL.md").write_bytes(
            (
                f"---\r\nname: {name}\r\ndescription: Use when testing {name}.\r\n---\r\n\r\n"
                "## Workflow\r\n\r\nStep.\r\n\r\n## Guardrails\r\n\r\nRule.\r\n\r\n"
                "## Validation\r\n\r\nCheck.\r\n\r\n## Example\r\n\r\nEx.\r\n"
            ).encode()
        )

    assert validate_skills(tmp_path) == []

    oversized = "x" * MAX_SKILL_FILE_BYTES
    (skills_dir / "flow" / "SKILL.md").write_text(
        f"---\nname: flow\ndescription: Auto-activate for everything.\n---\n{oversized}",
        encoding="utf-8",
    )
    errors = validate_skills(tmp_path)
    assert any("exceeds 24000 byte cap" in err for err in errors)
    assert any("description must start with 'Use when'" in err for err in errors)
    assert any("forbidden term 'Auto-activate'" in err for err in errors)


def test_validate_agents_enforces_sandbox_policy_h1_headings_and_yaml_lists(tmp_path: Path) -> None:
    """Verify subagent validation enforces commandExecutionPolicy: sandbox, H1 headings, and YAML disallowedTools."""
    agents_dir = tmp_path / "agents"
    codex_dir = tmp_path / ".codex" / "agents"
    agents_dir.mkdir(parents=True)
    codex_dir.mkdir(parents=True)

    for name in EXPECTED_AGENTS:
        (agents_dir / f"{name}.md").write_text(
            f"---\nname: {name}\ndescription: Desc\nmodel: inherit\nmainAgent: true\nsubagent: true\n"
            "commandExecutionPolicy: off\nskills:\n  - flow\n---\n\n## Role\n",
            encoding="utf-8",
        )
        (codex_dir / f"{name}.toml").write_text(
            f'name = "{name}"\ndescription = "Desc"\nsandbox_mode = "read-only"\ndeveloper_instructions = "Follow."\n',
            encoding="utf-8",
        )

    errors = validate_agents(tmp_path)
    assert any("mainAgent must be false" in err for err in errors)
    assert any("commandExecutionPolicy must be 'sandbox'" in err for err in errors)
    assert any("missing required H1 heading '# Role & Identity'" in err for err in errors)
    assert any("read-only agent must declare readonly: true" in err for err in errors)

    for name in EXPECTED_AGENTS:
        is_ro = name in READONLY_AGENTS
        ro_yaml = (
            "readonly: true\ndisallowedTools:\n  - Agent\n  - Edit\n  - MultiEdit\n  - NotebookEdit\n  - Write\n"
            if is_ro
            else ""
        )
        (agents_dir / f"{name}.md").write_text(
            f"---\nname: {name}\ndescription: Desc\nmodel: inherit\nmainAgent: false\nsubagent: true\n"
            f"commandExecutionPolicy: sandbox\n{ro_yaml}skills:\n  - flow\n---\n\n"
            "# Role & Identity\n\nRole.\n\n# Responsibilities\n\nWork.\n\n"
            "# Verification & Constraints\n\nVerify.\n\n# Output Contract\n\nOut.\n",
            encoding="utf-8",
        )
        codex_ro = 'sandbox_mode = "read-only"\n' if is_ro else ""
        (codex_dir / f"{name}.toml").write_text(
            f'name = "{name}"\ndescription = "Desc"\n{codex_ro}developer_instructions = "Follow."\n',
            encoding="utf-8",
        )

    assert validate_agents(tmp_path) == []


def test_validate_anti_sprawl_and_lockfile(tmp_path: Path) -> None:
    """Verify anti-sprawl checks and lockfile host portability."""
    (tmp_path / "skills").mkdir()
    assert validate_anti_sprawl(tmp_path) == []

    (tmp_path / "AGENTS.md").write_text("# Wrong root location\n", encoding="utf-8")
    (tmp_path / "CLAUDE.md").write_text("# Obsolete\n", encoding="utf-8")
    (tmp_path / "plugins" / "flow").mkdir(parents=True)
    sprawl_errors = validate_anti_sprawl(tmp_path)
    assert "Unexpected top-level path violates layout allowlist: AGENTS.md" in sprawl_errors
    assert "Unexpected top-level path violates layout allowlist: CLAUDE.md" in sprawl_errors
    assert "Unexpected top-level path violates layout allowlist: plugins" in sprawl_errors

    (tmp_path / "uv.lock").write_text(
        'registry = "https://pypi.org/simple"\nsdist = "https://files.pythonhosted.org/pkg.tar.gz"\n',
        encoding="utf-8",
    )
    assert validate_lockfile(tmp_path) == []

    (tmp_path / "uv.lock").write_text('registry = "https://internal.example.corp/simple"\n', encoding="utf-8")
    assert validate_lockfile(tmp_path) == [
        "uv.lock: non-public package host 'internal.example.corp' in 'https://internal.example.corp/simple'"
    ]


def test_validate_markdown_links_detects_broken_links(tmp_path: Path) -> None:
    """Verify that broken relative Markdown links are detected while code spans are ignored."""
    skills_dir = tmp_path / "skills" / "flow"
    skills_dir.mkdir(parents=True)
    (skills_dir / "SKILL.md").write_text(
        "See [missing](references/missing.md) and `[ignored](references/not-real.md)`.\n",
        encoding="utf-8",
    )
    errors = validate_markdown_links(tmp_path)
    assert errors == ["skills/flow/SKILL.md: broken relative link 'references/missing.md'"]


@pytest.mark.parametrize(
    ("case_id", "workflow_py", "required_args", "md_fence", "expected_substring"),
    (
        (
            "top-level-return",
            'x = args["flow_id"]\nreturn {"status": x}\n',
            ["flow_id"],
            "",
            "top-level 'return' is a runtime error",
        ),
        (
            "syntax-error",
            "def broken(:\n    pass\n",
            [],
            "",
            "workflow syntax error",
        ),
        (
            "missing-schema-kwarg",
            'res = await agent("run check", type_name="self")\nprint(res)\n',
            [],
            "",
            "agent() call missing required 'schema=' argument",
        ),
        (
            "forbidden-hardcoded-type-name",
            'res = await agent("run", schema={"type": "string"}, type_name="executor")\nprint(res)\n',
            [],
            "",
            "must not hardcode type_name='executor'",
        ),
        (
            "unawaited-parallel-call",
            'parallel(["a"], lambda item: agent(item, schema={"type": "string"}, type_name="self"))\n',
            [],
            "",
            "parallel() call must be awaited",
        ),
        (
            "unread-required-workflow-arg",
            'print("hello")\n',
            ["flow_id"],
            "",
            "required workflow.json arg 'flow_id' is never read",
        ),
        (
            "markdown-python-fence-violation",
            'x = args["flow_id"]\nprint(x)\n',
            ["flow_id"],
            '```python\nawait agent("bad", type_name="researcher")\n```\n',
            "agent() call missing required 'schema=' argument",
        ),
    ),
)
def test_validate_workflows_rejects_ast_and_contract_violations(
    tmp_path: Path,
    case_id: str,
    workflow_py: str,
    required_args: list[str],
    md_fence: str,
    expected_substring: str,
) -> None:
    """Verify validate_workflows catches syntax, top-level return, missing schema, type_name, and await bugs."""
    wf_dir = tmp_path / "workflows" / "sample-wf"
    wf_dir.mkdir(parents=True)
    (wf_dir / "workflow.json").write_text(
        json.dumps(
            {
                "name": "sample-wf",
                "description": "Sample workflow",
                "entry": "workflow.py",
                "args": {"type": "object", "properties": {}, "required": required_args},
            }
        ),
        encoding="utf-8",
    )
    (wf_dir / "workflow.py").write_text(workflow_py, encoding="utf-8")
    if md_fence:
        skill_dir = tmp_path / "skills" / "flow"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(f"# Sample\n\n{md_fence}", encoding="utf-8")

    errors = validate_workflows(tmp_path)
    assert any(expected_substring in err for err in errors), f"[{case_id}] expected {expected_substring!r} in {errors}"


@pytest.mark.parametrize(
    ("case_id", "plan_override", "exec_override", "expected_substring"),
    (
        (
            "oversized-plan-card",
            "\n".join(f"line {idx}" for idx in range(MAX_PLAN_SCHEMA_CARD_LINES + 5)),
            None,
            f"exceeds {MAX_PLAN_SCHEMA_CARD_LINES}-line cap",
        ),
        (
            "missing-heading-in-plan-card",
            (
                "type status state planning_quality planning_degraded_reason "
                "worksheet_format read_set estimated_loc sources tags\n"
            ),
            None,
            "missing task heading",
        ),
        (
            "oversized-executor-card",
            None,
            "\n".join(f"line {idx}" for idx in range(MAX_EXECUTOR_SCHEMA_CARD_LINES + 5)),
            f"exceeds {MAX_EXECUTOR_SCHEMA_CARD_LINES}-line cap",
        ),
    ),
)
def test_validate_schema_cards_enforces_line_caps_and_state_parity(
    tmp_path: Path,
    case_id: str,
    plan_override: str | None,
    exec_override: str | None,
    expected_substring: str,
) -> None:
    """Verify validate_schema_cards enforces line budgets and task/frontmatter parity with state.md."""
    templates_dir = tmp_path / "templates" / "agent"
    refs_dir = tmp_path / "skills" / "flow" / "references"
    templates_dir.mkdir(parents=True)
    refs_dir.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "skills" / "flow" / "references" / "state.md", refs_dir / "state.md")
    shutil.copy2(REPO_ROOT / "templates" / "agent" / "plan-schema-card.md", templates_dir / "plan-schema-card.md")
    shutil.copy2(
        REPO_ROOT / "templates" / "agent" / "executor-schema-card.md",
        templates_dir / "executor-schema-card.md",
    )

    if plan_override is not None:
        (templates_dir / "plan-schema-card.md").write_text(plan_override, encoding="utf-8")
    if exec_override is not None:
        (templates_dir / "executor-schema-card.md").write_text(exec_override, encoding="utf-8")

    errors = validate_schema_cards(tmp_path)
    assert any(expected_substring in err for err in errors), f"[{case_id}] expected {expected_substring!r} in {errors}"


def test_validate_hooks_rejects_wildcard_claude_post_tool_use(tmp_path: Path) -> None:
    """Verify validate_hooks rejects PostToolUse matcher '*' in hooks/hooks-claude.json."""
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir(parents=True)
    for script_name in ("session-start.sh", "session-start.ps1", "stop-check.sh", "stop-check.ps1"):
        shutil.copy2(REPO_ROOT / "hooks" / script_name, hooks_dir / script_name)
    shutil.copy2(REPO_ROOT / "hooks.json", tmp_path / "hooks.json")
    shutil.copy2(REPO_ROOT / "hooks" / "hooks-cursor.json", hooks_dir / "hooks-cursor.json")
    opencode_dir = tmp_path / ".opencode" / "plugins"
    opencode_dir.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / ".opencode" / "plugins" / "flow.js", opencode_dir / "flow.js")

    claude_cfg = json.loads((REPO_ROOT / "hooks" / "hooks-claude.json").read_text(encoding="utf-8"))
    claude_cfg["hooks"]["PostToolUse"] = [{"matcher": "*", "hooks": [{"type": "command", "command": "true"}]}]
    (hooks_dir / "hooks-claude.json").write_text(json.dumps(claude_cfg), encoding="utf-8")

    errors = validate_hooks(tmp_path)
    assert "hooks/hooks-claude.json: wildcard PostToolUse matcher '*' is forbidden due to tool latency" in errors


@pytest.mark.parametrize(
    ("case_id", "claimed_by", "claimed_at", "expect_error_substring"),
    (
        ("structured-v1-claim", "agy:conv-coord-01:executor", "2026-11-13T16:00:00Z", ""),
        ("legacy-freeform-claim", "alice", "2026-11-13T16:00:00Z", ""),
        ("null-unclaimed", "null", "null", ""),
        ("invalid-structured-missing-session", "claude:", "2026-11-13T16:00:00Z", "must match"),
        ("invalid-claimed-at", "agy:conv-coord-01:executor", "not-an-iso-timestamp", "ISO-8601"),
    ),
)
def test_validate_okf_bundle_checks_task_claim_identity_and_legacy_compat(
    tmp_path: Path,
    case_id: str,
    claimed_by: str,
    claimed_at: str,
    expect_error_substring: str,
) -> None:
    """Verify validate_okf_bundle enforces structured claimed_by/claimed_at while allowing legacy claims."""
    bundle = tmp_path / ".agents" / "bundles"
    spec_dir = bundle / "specs" / "claim-check"
    tasks_dir = spec_dir / "tasks"
    tasks_dir.mkdir(parents=True)
    (bundle / "index.md").write_text("---\nokf_version: '0.2'\nbundle: demo\n---\n\n# Demo\n", encoding="utf-8")
    (spec_dir / "spec.md").write_text(
        "---\n"
        "type: Spec\n"
        "flow_id: claim-check\n"
        "title: Claim Check\n"
        "description: Verify task claim fields.\n"
        "status: stable\n"
        "state: active\n"
        "planning_quality: standard\n"
        "planning_degraded_reason: null\n"
        "has_chapters: false\n"
        "plan_revision: 1\n"
        "plan_commit: abc1234\n"
        "sources:\n"
        "  - id: src-1\n"
        "    resource: tools/validate.py::main\n"
        "    title: Validator\n"
        "tags: [validation, telemetry]\n"
        "---\n\n"
        "<!-- truth: start -->\n- Check task claims[^src-1].\n<!-- truth: end -->\n\n"
        "## 1. Specification, Context & Provenance\n\nContext[^src-1].\n\n"
        "## 2. Requirements, Concrete Contracts & Architecture\n\nContracts.\n\n"
        "## 3. Documentation & OKF Knowledge Plan\n\n[0/0 files documented]\n\n"
        "## 4. Requirement-to-Task Traceability Matrix\n\nMatrix.\n\n"
        "## 5. Implementation Plan\n\n- [~] t01 — Claim task (tasks/t01-claim.md)\n\n"
        "## 6. Current State & Remaining Plan Snapshot\n\nActive.\n\n"
        "[^src-1]: tools/validate.py::main\n",
        encoding="utf-8",
    )
    (tasks_dir / "t01-claim.md").write_text(
        "---\n"
        "type: Task\n"
        "id: claim-check:t01\n"
        "title: Claim Task\n"
        "description: Test claim fields.\n"
        "status: stable\n"
        "state: in_progress\n"
        "priority: P1\n"
        "verification_strategy: static_validation\n"
        "worksheet_format: compact\n"
        "depends_on: []\n"
        "read_set: [tools/validate.py]\n"
        "files: [tools/validate.py]\n"
        "tests: [tests/test_validate.py]\n"
        "estimated_loc: 20\n"
        "plan_revision: 1\n"
        "plan_commit: abc1234\n"
        f"claimed_by: {claimed_by}\n"
        f"claimed_at: {claimed_at}\n"
        "commit: null\n"
        "sources:\n"
        "  - id: src-1\n"
        "    resource: tools/validate.py::main\n"
        "    title: Validator\n"
        "tags: [validation]\n"
        "---\n\n"
        "## Objective & Scope Boundary\n\nScope.\n\n"
        "## Bounded Read Manifest\n\n- tools/validate.py\n\n"
        "## Contracts & Edge Cases\n\nContracts.\n\n"
        "## Test Matrix\n\nMatrix.\n\n"
        "## Verification\n\nCommand.\n\n"
        "## Acceptance Criteria\n\nDone.\n\n"
        "[^src-1]: tools/validate.py::main\n",
        encoding="utf-8",
    )

    errors = validate_okf_bundle(bundle)
    if expect_error_substring:
        assert any(expect_error_substring in err for err in errors), f"[{case_id}] unexpected errors: {errors}"
    else:
        assert errors == [], f"[{case_id}] unexpected errors: {errors}"


def test_validate_hooks_checks_sidecar_css_balance(tmp_path: Path) -> None:
    """Verify validate_manifests detects unbalanced CSS braces in sidecars/studio/web/styles.css."""
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "flow"\nversion = "0.1.0"\n', encoding="utf-8")
    for src_rel in (
        "package.json",
        "mcp_config.json",
        "sidecars/studio/mcp-server.mjs",
        "sidecars/studio/web/mcp-ext-apps.bundle.js",
    ):
        dst = tmp_path / src_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / src_rel, dst)

    css_path = tmp_path / "sidecars" / "studio" / "web" / "styles.css"
    css_path.parent.mkdir(parents=True, exist_ok=True)
    css_path.write_text(".card { color: #111;\n", encoding="utf-8")

    errors = validate_manifests(tmp_path)
    assert any("SIDECAR_CSS_SYNTAX:" in err and "sidecars/studio/web/styles.css" in err for err in errors), errors


def test_validate_content_hygiene_flags_workstation_paths(tmp_path: Path) -> None:
    """Verify validate_content_hygiene catches leaked local workstation paths."""
    skills_dir = tmp_path / "skills" / "flow"
    skills_dir.mkdir(parents=True)
    leaked = "/home/example" + "/code/private-repo/spec.md"
    (skills_dir / "SKILL.md").write_text(f"Do not leak {leaked}.\n", encoding="utf-8")

    errors = validate_content_hygiene(tmp_path)
    assert errors == ["CONTENT_HYGIENE: workstation path leaked in skills/flow/SKILL.md"]


def test_validate_okf_bundle_checks_dangling_deps_and_duplicate_task_ids(tmp_path: Path) -> None:
    """Verify validate_okf_bundle flags dangling depends_on targets and cross-chapter duplicate task ids."""
    bundle = tmp_path / "bundles"
    spec_dir = bundle / "specs" / "dep-check"
    ch1_tasks = spec_dir / "chapters" / "ch01-alpha" / "tasks"
    ch2_tasks = spec_dir / "chapters" / "ch02-beta" / "tasks"
    ch1_tasks.mkdir(parents=True)
    ch2_tasks.mkdir(parents=True)

    (bundle / "index.md").write_text("---\nokf_version: '0.2'\nbundle: dirty-repo\n---\n\n# Root\n", encoding="utf-8")

    (spec_dir / "spec.md").write_text(
        "---\n"
        "type: Spec\n"
        "flow_id: dep-check\n"
        "title: Dependency Check\n"
        "description: Verify dangling deps and duplicate task ids.\n"
        "status: stable\n"
        "state: active\n"
        "planning_quality: standard\n"
        "planning_degraded_reason: null\n"
        "has_chapters: true\n"
        "current_chapter: ch01-alpha\n"
        "plan_revision: 1\n"
        "plan_commit: abc1234\n"
        "sources:\n"
        "  - id: src-1\n"
        "    resource: tools/validate.py::main\n"
        "    title: Validator\n"
        "tags: [validation]\n"
        "---\n\n"
        "<!-- truth: start -->\n- Check deps[^src-1].\n<!-- truth: end -->\n\n"
        "## 1. Specification, Context & Provenance\n\nContext[^src-1].\n\n"
        "## 2. Requirements, Concrete Contracts & Architecture\n\nContracts.\n\n"
        "## 3. Documentation & OKF Knowledge Plan\n\n[0/0 files documented]\n\n"
        "## 4. Requirement-to-Task Traceability Matrix\n\nMatrix.\n\n"
        "## 5. Chapters & Rollout Plan\n\n- [ ] ch01-alpha — Alpha\n- [ ] ch02-beta — Beta\n\n"
        "## 6. Current State & Remaining Plan Snapshot\n\nActive.\n\n"
        "[^src-1]: tools/validate.py::main\n",
        encoding="utf-8",
    )

    for ch_id in ("ch01-alpha", "ch02-beta"):
        ch_spec = spec_dir / "chapters" / ch_id / "spec.md"
        ch_spec.write_text(
            "---\n"
            "type: Spec\n"
            f"flow_id: dep-check\n"
            f"chapter_id: {ch_id}\n"
            f"title: {ch_id}\n"
            "description: Chapter spec.\n"
            "status: stable\n"
            "state: pending\n"
            "sources:\n"
            "  - id: src-1\n"
            "    resource: tools/validate.py::main\n"
            "    title: Validator\n"
            "tags: [validation]\n"
            "---\n\n"
            "## 1. Chapter Goal & Context\n\nGoal[^src-1].\n\n"
            "## 2. Implementation Plan\n\n- [ ] t01 — Task (tasks/t01-item.md)\n\n"
            "[^src-1]: tools/validate.py::main\n",
            encoding="utf-8",
        )

    for tasks_dir, deps_line in ((ch1_tasks, "depends_on: [missing-task]"), (ch2_tasks, "depends_on: []")):
        (tasks_dir / "t01-item.md").write_text(
            "---\n"
            "type: Task\n"
            "id: dep-check:t01\n"
            "title: Task\n"
            "description: Task worksheet.\n"
            "status: stable\n"
            "state: pending\n"
            "priority: P1\n"
            "verification_strategy: static_validation\n"
            "worksheet_format: compact\n"
            f"{deps_line}\n"
            "read_set: [tools/validate.py]\n"
            "files: [tools/validate.py]\n"
            "tests: [tests/test_validate.py]\n"
            "estimated_loc: 20\n"
            "plan_revision: 1\n"
            "plan_commit: abc1234\n"
            "claimed_by: null\n"
            "claimed_at: null\n"
            "commit: null\n"
            "sources:\n"
            "  - id: src-1\n"
            "    resource: tools/validate.py::main\n"
            "    title: Validator\n"
            "tags: [validation]\n"
            "---\n\n"
            "## Objective & Scope Boundary\n\nScope.\n\n"
            "## Bounded Read Manifest\n\n- tools/validate.py\n\n"
            "## Contracts & Edge Cases\n\nContracts.\n\n"
            "## Test Matrix\n\nMatrix.\n\n"
            "## Verification\n\nCommand.\n\n"
            "## Acceptance Criteria\n\nDone.\n\n"
            "[^src-1]: tools/validate.py::main\n",
            encoding="utf-8",
        )

    errors = validate_okf_bundle(bundle)
    assert any("DANGLING_TASK_DEP:" in err and "missing-task" in err for err in errors), errors
    assert any("duplicate task id 'dep-check:t01' across chapters" in err for err in errors), errors


def test_validate_okf_bundle_allow_uncommitted_and_workflow_ast_dotted_calls(tmp_path: Path) -> None:
    """Verify --allow-uncommitted downgrades missing hex SHAs to warnings and AST lint unwraps dotted helpers."""
    bundle = tmp_path / ".agents" / "bundles"
    spec_dir = bundle / "specs" / "uncommitted-flow"
    ch_tasks = spec_dir / "chapters" / "ch01-core" / "tasks"
    ch_tasks.mkdir(parents=True)
    (bundle / "index.md").write_text("---\nokf_version: '0.2'\nbundle: test\n---\n\n# Index\n", encoding="utf-8")
    (spec_dir / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: uncommitted-flow\ntitle: Uncommitted\ndescription: Uncommitted spec.\n"
        "status: stable\nstate: completed\nhas_chapters: true\ncurrent_chapter: null\n"
        "last_reviewed_commit: null\nplan_revision: 1\nsources:\n  - id: src-1\n    resource: tools/validate.py::main\n"
        "    title: Validator\ntags: [test]\n---\n\n<!-- truth: start -->\n- Check.[^src-1]\n<!-- truth: end -->\n\n"
        "## 1. Specification, Context & Provenance\n\nContext[^src-1].\n\n"
        "## 2. Requirements, Concrete Contracts & Architecture\n\nContracts.\n\n"
        "## 3. Documentation & OKF Knowledge Plan\n\n[0/0 files documented]\n\n"
        "## 4. Requirement-to-Task Traceability Matrix\n\nMatrix.\n\n"
        "## 5. Implementation Plan\n\n- [x] ch01-core — Core\n\n"
        "## 6. Current State & Remaining Plan Snapshot\n\nCompleted.\n\n[^src-1]: tools/validate.py::main\n",
        encoding="utf-8",
    )
    (spec_dir / "chapters" / "index.md").write_text(
        "# Chapters\n\n| Chapter | State |\n| --- | --- |\n| ch01-core | completed |\n",
        encoding="utf-8",
    )
    (spec_dir / "chapters" / "ch01-core" / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: uncommitted-flow\nchapter_id: ch01-core\ntitle: Core\n"
        "description: Core chapter.\nstatus: stable\nstate: completed\nlast_reviewed_commit: null\n"
        "sources:\n  - id: src-1\n    resource: tools/validate.py::main\n    title: Validator\ntags: [test]\n---\n\n"
        "<!-- truth: start -->\n- Chapter truth.[^src-1]\n<!-- truth: end -->\n\n"
        "## 1. Specification, Context & Provenance\n\nContext[^src-1].\n\n"
        "## 2. Requirements, Concrete Contracts & Architecture\n\nContracts.\n\n"
        "## 3. Documentation & OKF Knowledge Plan\n\n[0/0 files documented]\n\n"
        "## 4. Requirement-to-Task Traceability Matrix\n\nMatrix.\n\n"
        "## 5. Implementation Plan\n\n- [x] [t01](tasks/t01-work.md) — Work\n\n"
        "## 6. Current State & Remaining Plan Snapshot\n\nCompleted.\n\n[^src-1]: tools/validate.py::main\n",
        encoding="utf-8",
    )
    (ch_tasks / "t01-work.md").write_text(
        "---\ntype: Task\nid: uncommitted-flow:ch01-core:t01\ntitle: Work\ndescription: Task item.\n"
        "status: stable\nstate: completed\ncommit: pending_coordinator\nfiles: [tools/validate.py]\n"
        "tests: []\ndepends_on: []\nsources:\n  - id: src-1\n    resource: tools/validate.py::main\n"
        "    title: Validator\ntags: [test]\n---\n\n"
        "## Objective & Scope Boundary\n\nWork[^src-1].\n\n"
        "## Bounded Read Manifest\n\n- tools/validate.py\n\n"
        "## Symbol & Signature Contracts\n\nNone.\n\n"
        "## Edge Cases & Error Semantics\n\nNone.\n\n"
        "## Public-Seam Test Blueprint\n\nTests.\n\n"
        "## Verification\n\npytest\n\n"
        "## Acceptance Criteria\n\nDone.\n\n"
        "## Notes & Discoveries\n\nNone.\n\n[^src-1]: tools/validate.py::main\n",
        encoding="utf-8",
    )

    strict_errors = validate_okf_bundle(bundle, flow_id="uncommitted-flow", allow_uncommitted=False)
    assert any("without valid hex" in err for err in strict_errors)

    warnings: list[str] = []
    soft_errors = validate_okf_bundle(
        bundle,
        flow_id="uncommitted-flow",
        allow_uncommitted=True,
        warnings_out=warnings,
    )
    assert soft_errors == []
    assert len(warnings) >= 2
    assert main(["--bundle", str(bundle), "--flow", "uncommitted-flow", "--allow-uncommitted"]) == 0
    assert main(["--bundle", str(bundle), "--flow", "uncommitted-flow"]) == 1

    workflow_src = (
        "async def _run():\n"
        "    res = await advanced.with_timeout(\n"
        "        agent('Check', schema={'type': 'object'}, role='x', type_name='self', model='flash'), 30\n"
        "    )\n"
        "    return res\n"
    )
    assert len(_collect_awaited_call_ids(ast.parse(workflow_src))) >= 2
    assert (
        _lint_workflow_source(
            workflow_src,
            "synthetic/workflow.py",
            required_args=(),
            enforce_workflow_agent_type=False,
        )
        == []
    )


@pytest.mark.parametrize(
    ("label", "sample"),
    (
        ("wave", "Run each wave in parallel."),
        ("slice", "Split the feature into a micro-slice."),
        ("context pack", "Send the context pack to the worker."),
        ("slot", "Each slot runs one task."),
        ("batch size", "Set batch size to four."),
        ("disjoint", "Run tasks with disjoint file sets."),
        ("reconcile", "Reconcile the spec with Git."),
        ("gate", "Pass the chapter gate before stopping."),
        ("cold-read", "Run a cold-read review."),
        ("zero-context", "Use a zero-context reviewer."),
        ("zero-LLM", "Run zero-token sync."),
        ("deterministic", "Run deterministic checks."),
        ("frontier", "Use a frontier model for planning."),
        ("tier", "Pick the right model tier."),
        ("compaction", "Avoid context compaction."),
        ("cold start", "Avoid a cold start."),
        ("bin-packed", "Tasks are bin-packed."),
        ("work-conserving", "Use a work-conserving pool."),
        ("semaphore", "Use semaphore-bounded concurrency."),
        ("true-up", "Run a true-up before starting."),
        ("reorient", "Reorient across machines."),
        ("resynthesize", "Resynthesize knowledge chapters."),
        ("contraction", "Follow the strict contraction order."),
        ("adjudicate", "Adjudicate every review finding."),
        ("adjudication ledger", "Print the review ledger."),
        ("blueprint", "Author each task blueprint."),
        ("bounded read manifest", "Stay inside the bounded read manifest."),
        ("read fence", "Respect the read fence."),
        ("public-seam", "Write public-seam tests."),
        ("iron law", "Follow the iron law."),
        ("north star", "Define the north star goal."),
        ("altitude control", "Apply altitude control."),
        ("red-capable", "Build a red-capable loop."),
        ("worked test matrix", "Add a worked test matrix."),
        ("circuit breaker", "Trip the circuit breaker."),
        ("hypothesis-driven bug diagnosis", "Run hypothesis-driven diagnosis."),
        ("System Under Test", "Do not mock the System Under Test."),
        ("SUT", "Do not mock the SUT."),
        ("mock-echo", "Reject mock-echo tests."),
        ("tautological", "Reject tautological tests."),
        ("implementation-coupled", "Avoid implementation-coupled tests."),
        ("anti-skip", "Enforce the anti-skip check."),
        ("anti-truncation", "Apply the anti-truncation rule."),
        ("anti-sprawl", "Run the anti-sprawl check."),
        ("chronological sediment", "Avoid chronological sediment."),
        ("co-designer", "Act as a co-designer."),
        ("stateful planner", "Use a stateful planner."),
        ("orthogonal", "Batch orthogonal questions."),
        ("sharded", "Run sharded research."),
        ("reconnaissance", "Run reconnaissance first."),
        ("scout", "Dispatch a read-only scout."),
        ("upward delegation", "Use upward delegation for specs."),
        ("fail-closed", "Fail closed before editing."),
        ("manifest-driven", "Use manifest-driven coverage."),
        ("deliverable-sized", "Keep chapters deliverable-sized."),
        ("write-time", "Run write-time validation."),
        ("commit-first", "Use commit-first sequencing."),
        ("local-substitutable", "Classify local-substitutable dependencies."),
        ("SubsystemDigest", "Return a SubsystemDigest payload."),
        ("Token Stratum", "Open the Token Stratum view."),
        ("System-One", "Evaluate with System-One."),
        ("structured-choice-v1", "Ask via structured-choice-v1."),
        ("flow-memory-keeper", "Remove flow-memory-keeper."),
    ),
)
def test_prose_linter_rejects_retired_terms(label: str, sample: str) -> None:
    """Verify ProseLinter flags every retired term outside backticks."""
    errors = ProseLinter().lint_text(sample, "skills/example/SKILL.md")
    assert any("PROSE_RETIRED_TERM" in err for err in errors), f"Expected {label!r} to be flagged in {sample!r}"


def test_prose_linter_exemptions_and_length_limits() -> None:
    """Verify ProseLinter ignores code spans/fences and enforces puffery, count labels, and length limits."""
    linter = ProseLinter()

    safe_doc = (
        "# Short Heading\n\n"
        "Quote on-disk keys like `## Bounded Read Manifest`, `wave`, `frontier`, and `slice` in backticks.\n\n"
        "```python\n"
        "wave = 'context pack for zero-context frontier slice'\n"
        "```\n"
    )
    assert linter.lint_text(safe_doc, "skills/example/SKILL.md") == []

    puff_errors = linter.lint_text("This seamless workflow is robust.", "skills/example/SKILL.md")
    assert any("PROSE_PUFFERY" in err for err in puff_errors)

    count_errors = linter.lint_text("## 3-Layer Validation", "skills/example/SKILL.md")
    assert any("PROSE_COUNT_LABEL" in err for err in count_errors)

    long_sentence = " ".join(["word"] * 36) + "."
    sent_errors = linter.lint_text(long_sentence, "skills/example/SKILL.md")
    assert any("PROSE_LONG_SENTENCE" in err for err in sent_errors)

    long_heading = "# One Two Three Four Five Six Seven Eight Nine"
    head_errors = linter.lint_text(long_heading, "skills/example/SKILL.md")
    assert any("PROSE_LONG_HEADING" in err for err in head_errors)


def test_prose_linter_terms_documented_in_vocabulary() -> None:
    """Verify every retired term checked by ProseLinter is documented in vocabulary.md."""
    vocab_path = REPO_ROOT / "skills" / "flow" / "references" / "vocabulary.md"
    vocab_text = vocab_path.read_text(encoding="utf-8").lower()
    missing = [key for key, _pat, _adv in ProseLinter.RETIRED_TERMS if key.lower() not in vocab_text]
    assert missing == []


def test_prose_linter_multiline_comments_fences_yaml_and_nested_json(tmp_path: Path) -> None:
    """Verify CRLF normalization, multi-line comments, 4-backtick fences, folded YAML, and nested JSON linting."""
    linter = ProseLinter()

    md = (
        "---\r\n"
        "description: >-\r\n"
        "  Use a frontier model here.\r\n"
        "---\r\n\r\n"
        "<!-- multi-line comment\r\n"
        "wave slice zero-context\r\n"
        "-->\r\n\r\n"
        "````markdown\r\n"
        "```bash\r\n"
        "echo wave slice\r\n"
        "```\r\n"
        "Still inside 4-backtick fence with frontier.\r\n"
        "````\r\n"
    )
    errors = linter.lint_text(md, "skills/example/SKILL.md")
    assert len(errors) == 1
    assert "PROSE_RETIRED_TERM: skills/example/SKILL.md:1:" in errors[0]

    wf_json = tmp_path / "workflows" / "demo" / "workflow.json"
    wf_json.parent.mkdir(parents=True)
    wf_json.write_text(
        json.dumps(
            {
                "description": "Plain workflow description.",
                "args": {
                    "type": "object",
                    "properties": {
                        "mode": {"type": "string", "description": "Use a frontier execution slice."},
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    json_errors = linter._lint_json_descriptions(wf_json, tmp_path)
    assert len(json_errors) == 2
    assert any("frontier" in err for err in json_errors)
    assert any("slice" in err for err in json_errors)


@pytest.mark.parametrize(
    ("command_value", "expect_cmd_error"),
    (
        ("node", False),
        ("/usr/bin/node", True),
    ),
)
def test_validate_mcp_config_and_dirty_file_sha_relaxation(
    tmp_path: Path,
    command_value: str,
    expect_cmd_error: bool,
) -> None:
    """Verify validate_manifests checks mcp_config.json bare commands and validate_okf_bundle relaxes dirty SHAs."""
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "flow"\nversion = "0.1.0"\n', encoding="utf-8")
    for src_rel in (
        "package.json",
        "sidecars/studio/mcp-server.mjs",
        "sidecars/studio/web/mcp-ext-apps.bundle.js",
    ):
        dst = tmp_path / src_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / src_rel, dst)
    mcp_cfg = {
        "mcpServers": {
            "studio": {
                "command": command_value,
                "args": ["${PLUGIN_ROOT}/sidecars/studio/mcp-server.mjs"],
            }
        }
    }
    (tmp_path / "mcp_config.json").write_text(json.dumps(mcp_cfg), encoding="utf-8")

    manifest_errors = validate_manifests(tmp_path)
    has_cmd_err = any("bare executable name" in e for e in manifest_errors)
    assert has_cmd_err is expect_cmd_error

    repo = tmp_path / "dirty-repo"
    bundle = repo / ".agents" / "bundles"
    spec_dir = bundle / "specs" / "dirty-flow"
    (spec_dir / "tasks").mkdir(parents=True)
    (repo / ".agents" / "setup-state.json").write_text(
        json.dumps({"setup_status": "complete", "bundle_root": ".agents/bundles"}),
        encoding="utf-8",
    )
    (bundle / "index.md").write_text("---\nokf_version: '0.2'\nbundle: dirty-repo\n---\n\n# Root\n", encoding="utf-8")
    (spec_dir / "spec.md").write_text(
        "---\n"
        "type: Spec\n"
        "flow_id: dirty-flow\n"
        "title: Dirty Flow\n"
        "description: Relax SHA when owned files are uncommitted.\n"
        "status: stable\n"
        "state: completed\n"
        "last_reviewed_commit: null\n"
        "sources:\n"
        "  - id: s1\n"
        "    resource: src/app.py\n"
        "    title: App\n"
        "tags: [test]\n"
        "---\n\n"
        "<!-- truth: start -->\n- App works[^s1].\n<!-- truth: end -->\n\n"
        "## 1. Specification, Context & Provenance\n\nApp[^s1].\n\n"
        "## 2. Requirements, Concrete Contracts & Architecture\n\nContracts.\n\n"
        "## 3. Documentation & OKF Knowledge Plan\n\n[0/0 files documented]\n\n"
        "## 4. Requirement-to-Task Traceability Matrix\n\nMatrix.\n\n"
        "## 5. Implementation Plan\n\n- [x] t01 — Done (tasks/t01-done.md)\n\n"
        "## 6. Current State & Remaining Plan Snapshot\n\nDone.\n\n"
        "[^s1]: src/app.py\n",
        encoding="utf-8",
    )
    (spec_dir / "tasks" / "t01-done.md").write_text(
        "---\n"
        "type: Task\n"
        "id: dirty-flow:t01\n"
        "title: Done\n"
        "description: Done task\n"
        "status: stable\n"
        "state: completed\n"
        "priority: P1\n"
        "worksheet_format: compact\n"
        "verification_strategy: behavior_tdd\n"
        "depends_on: []\n"
        "files: [src/app.py]\n"
        "tests: []\n"
        "read_set: [src/app.py]\n"
        "commit: null\n"
        "sources:\n"
        "  - id: s1\n"
        "    resource: src/app.py\n"
        "    title: App\n"
        "tags: [test]\n"
        "---\n\n"
        "## Objective & Scope Boundary\nApp.\n\n"
        "## Bounded Read Manifest\n- src/app.py\n\n"
        "## Contracts & Edge Cases\nContracts.\n\n"
        "## Test Matrix\nTests.\n\n"
        "## Verification\npytest\n\n"
        "## Acceptance Criteria\nDone.\n\n"
        "[^s1]: src/app.py\n",
        encoding="utf-8",
    )
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("v = 1\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "seed"], cwd=repo, check=True, capture_output=True)

    assert len(validate_okf_bundle(bundle, project_root=repo)) >= 2

    (repo / "src" / "app.py").write_text("v = 2\n", encoding="utf-8")
    assert validate_okf_bundle(bundle, project_root=repo) == []


def test_validate_schema_cards_checks_simplify_card_tokens(tmp_path: Path) -> None:
    """Verify validate_schema_cards checks required contract tokens inside templates/agent/simplify-card.md."""
    templates_dir = tmp_path / "templates" / "agent"
    refs_dir = tmp_path / "skills" / "flow" / "references"
    templates_dir.mkdir(parents=True)
    refs_dir.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "skills" / "flow" / "references" / "state.md", refs_dir / "state.md")
    shutil.copy2(REPO_ROOT / "templates" / "agent" / "plan-schema-card.md", templates_dir / "plan-schema-card.md")
    shutil.copy2(
        REPO_ROOT / "templates" / "agent" / "executor-schema-card.md",
        templates_dir / "executor-schema-card.md",
    )
    (templates_dir / "simplify-card.md").write_text("# Simplify\n\nIncomplete card.\n", encoding="utf-8")

    errors = validate_schema_cards(tmp_path)
    assert any("templates/agent/simplify-card.md: missing required token 'equivalent'" in err for err in errors)
    assert any("templates/agent/simplify-card.md: missing required token 'already_minimal'" in err for err in errors)


@pytest.mark.parametrize("skill_name", EXPECTED_SKILLS)
def test_shipped_skills_include_negative_trigger_and_example_fence(skill_name: str) -> None:
    """Verify every shipped SKILL.md contains explicit negative routing guidance and a fenced example."""
    skill_text = (REPO_ROOT / "skills" / skill_name / "SKILL.md").read_text(encoding="utf-8")
    assert skill_text.startswith("---\n"), f"{skill_name}: missing frontmatter"
    frontmatter = skill_text.split("---\n", 2)[1]
    assert "Don't use for" in frontmatter, f"{skill_name}: description missing explicit negative trigger clause"
    assert "```" in skill_text, f"{skill_name}: missing fenced runnable example block"


def test_session_start_claude_omits_top_level_system_message(tmp_path: Path) -> None:
    """Verify hooks/session-start.sh emits additionalContext without top-level systemMessage for Claude."""
    proc = subprocess.run(
        ["sh", str(REPO_ROOT / "hooks" / "session-start.sh"), "--harness", "claude"],
        cwd=str(tmp_path),
        input="{}",
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    payload = json.loads(proc.stdout)
    assert "systemMessage" not in payload
    assert "hookSpecificOutput" in payload


def test_spec_engine_symbol_refs_and_routing_defaults(tmp_path: Path) -> None:
    """Verify bare Rust namespaces do not fail preflight and routing_mode defaults to hands_off."""
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node binary required")
    inv_url = (REPO_ROOT / "sidecars" / "studio" / "models" / "inventory.mjs").as_uri()
    eng_url = (REPO_ROOT / "sidecars" / "studio" / "spec" / "spec-engine.mjs").as_uri()
    script = (
        "import fs from 'node:fs';"
        f"import {{ loadModelCalibrationConfig }} from {json.dumps(inv_url)};"
        f"import {{ SpecEngine }} from {json.dumps(eng_url)};"
        f"const cfg = loadModelCalibrationConfig({json.dumps(str(tmp_path))});"
        f"const eng = new SpecEngine({{ workspacePath: {json.dumps(str(tmp_path))} }});"
        "eng.ensureInitialized({ ignorePolicy: 'local-only' });"
        "eng.scaffold({ flowId: 'demo', title: 'Demo' });"
        "const specPath = `${eng.bundleDir}/specs/demo/spec.md`;"
        "fs.appendFileSync(specPath, '\\nUses `AccessLogger::new` for logging.\\n');"
        "const pre = eng.preflight('demo');"
        "process.stdout.write(JSON.stringify({ cfg, pre }));"
    )
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    data = json.loads(proc.stdout)
    assert data["cfg"]["routing_mode"] == "hands_off"
    assert data["cfg"]["confirm_model_switch"] is True
    missing = [issue for issue in (data["pre"].get("issues") or []) if "AccessLogger" in str(issue)]
    assert missing == []


def test_flow_common_parity_helpers(tmp_path: Path) -> None:
    """Verify compose_worker_prompt, _strip_read_file_framing, and health command discovery."""
    framed = "Showing lines 1-2 of 2\n1: def ok():\n2:     return 1\n"
    assert _strip_read_file_framing(framed) == "def ok():\n    return 1\n"
    prompt = compose_worker_prompt(
        static_prefix="Card text",
        shared_context="Shared context",
        dynamic_payload="Goal text",
    )
    assert prompt.index("Card text") < prompt.index("Shared context") < prompt.index("Goal text")
    (tmp_path / ".flow-health.toml").write_text("min_score = 80\n", encoding="utf-8")
    cmds = resolve_workspace_commands(str(tmp_path))
    assert isinstance(cmds, dict)
