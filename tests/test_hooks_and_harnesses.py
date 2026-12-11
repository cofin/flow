"""Tests for POSIX sh + PowerShell SessionStart and Stop hooks and multi-harness surfaces."""

from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tools.validate import REPO_ROOT, is_link_or_junction

HOOK_SCRIPT = REPO_ROOT / "hooks" / "session-start.sh"
POWERSHELL_HOOK_SCRIPT = REPO_ROOT / "hooks" / "session-start.ps1"
STOP_HOOK_SCRIPT = REPO_ROOT / "hooks" / "stop-check.sh"
POWERSHELL_STOP_HOOK_SCRIPT = REPO_ROOT / "hooks" / "stop-check.ps1"
POWERSHELL_BIN = shutil.which("pwsh") or shutil.which("powershell")
NODE_BIN = shutil.which("node")


def _seed_sample_bundle(tmp_path: Path) -> None:
    """Create a sample single-chapter .agents/bundles and .agents/skills workspace in ``tmp_path``."""
    bundles_dir = tmp_path / ".agents" / "bundles"
    spec_dir = bundles_dir / "specs" / "auth-refactor"
    spec_dir.mkdir(parents=True)
    (tmp_path / ".agents" / "setup-state.json").write_text(
        json.dumps({"setup_status": "complete", "bundle_root": ".agents/bundles", "okf_version": "0.2"}),
        encoding="utf-8",
    )
    (bundles_dir / "index.md").write_text('---\nokf_version: "0.2"\nbundle: demo\n---\n', encoding="utf-8")
    (spec_dir / "spec.md").write_text(
        "---\ntype: Spec\ntitle: Auth Refactor\ndescription: Desc\nflow_id: auth-refactor\n"
        "state: active\ncurrent_task: TASK-1.2\n---\n",
        encoding="utf-8",
    )
    skills_dir = tmp_path / ".agents" / "skills"
    skills_dir.mkdir(parents=True)
    (skills_dir / "index.md").write_text("# Project Skills\n", encoding="utf-8")


def _init_git_repo_with_two_commits(tmp_path: Path) -> tuple[str, str]:
    """Initialize a sandboxed Git repository in ``tmp_path`` and return ``(older_sha, newer_sha)``."""
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Flow Test",
        "GIT_AUTHOR_EMAIL": "flow@example.com",
        "GIT_COMMITTER_NAME": "Flow Test",
        "GIT_COMMITTER_EMAIL": "flow@example.com",
    }
    subprocess.run(["git", "init"], cwd=str(tmp_path), env=git_env, check=True, capture_output=True, text=True)
    subprocess.run(
        ["git", "config", "commit.gpgsign", "false"],
        cwd=str(tmp_path),
        env=git_env,
        check=True,
        capture_output=True,
        text=True,
    )
    tracked = tmp_path / "app.py"
    tracked.write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(tmp_path), env=git_env, check=True, capture_output=True, text=True)
    subprocess.run(
        ["git", "commit", "-m", "feat: initial slice"],
        cwd=str(tmp_path),
        env=git_env,
        check=True,
        capture_output=True,
        text=True,
    )
    sha1 = subprocess.run(
        ["git", "rev-parse", "--short=7", "HEAD"],
        cwd=str(tmp_path),
        env=git_env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    tracked.write_text("VALUE = 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(tmp_path), env=git_env, check=True, capture_output=True, text=True)
    subprocess.run(
        ["git", "commit", "-m", "feat: reviewed checkpoint"],
        cwd=str(tmp_path),
        env=git_env,
        check=True,
        capture_output=True,
        text=True,
    )
    sha2 = subprocess.run(
        ["git", "rev-parse", "--short=7", "HEAD"],
        cwd=str(tmp_path),
        env=git_env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return sha1, sha2


def _seed_multichapter_workspace(tmp_path: Path, *, sha1: str = "1111111", sha2: str = "2222222") -> Path:
    """Seed a clean multi-chapter workspace where ch01 is reviewed/completed and ch02 is mid-flight."""
    bundles_dir = tmp_path / ".agents" / "bundles"
    flow_dir = bundles_dir / "specs" / "auth-refactor"
    ch1_tasks = flow_dir / "chapters" / "ch01-tokens" / "tasks"
    ch2_tasks = flow_dir / "chapters" / "ch02-session" / "tasks"
    ch1_tasks.mkdir(parents=True)
    ch2_tasks.mkdir(parents=True)

    (tmp_path / ".agents" / "setup-state.json").write_text(
        json.dumps({"setup_status": "complete", "bundle_root": ".agents/bundles", "okf_version": "0.2"}),
        encoding="utf-8",
    )
    (bundles_dir / "index.md").write_text('---\nokf_version: "0.2"\nbundle: demo\n---\n', encoding="utf-8")
    (flow_dir / "chapters" / "index.md").write_text(
        "# Chapters: Auth Refactor\n\n"
        "* [ch01-tokens](ch01-tokens/spec.md) — [completed] Token signing.\n"
        "* [ch02-session](ch02-session/spec.md) — [active] Session middleware.\n",
        encoding="utf-8",
    )
    (flow_dir / "spec.md").write_text(
        "---\n"
        "type: Spec\n"
        "flow_id: auth-refactor\n"
        "title: Auth Refactor\n"
        "description: Multi-chapter auth flow.\n"
        "state: active\n"
        "has_chapters: true\n"
        "current_chapter: ch02-session\n"
        "current_task: auth-refactor:ch02:t02\n"
        f"last_reviewed_commit: {sha2}\n"
        "---\n\n"
        "## 5. Implementation Plan\n\n"
        f"- [x] [{sha2}] [ch01-tokens](chapters/ch01-tokens/spec.md) — Token signing\n"
        "- [~] [ch02-session](chapters/ch02-session/spec.md) — Session middleware\n",
        encoding="utf-8",
    )
    (flow_dir / "chapters" / "ch01-tokens" / "spec.md").write_text(
        "---\n"
        "type: Spec\n"
        "chapter_id: ch01-tokens\n"
        "state: completed\n"
        f"last_reviewed_commit: {sha2}\n"
        "---\n\n"
        "## 5. Implementation Plan\n\n"
        f"- [x] [{sha1}] [t01](tasks/t01-signer.md) — Signer slice\n",
        encoding="utf-8",
    )
    (ch1_tasks / "t01-signer.md").write_text(
        f"---\ntype: Task\nid: auth-refactor:ch01:t01\nstate: completed\ncommit: {sha1}\n---\n\nBody.\n",
        encoding="utf-8",
    )
    (flow_dir / "chapters" / "ch02-session" / "spec.md").write_text(
        "---\n"
        "type: Spec\n"
        "chapter_id: ch02-session\n"
        "state: active\n"
        "last_reviewed_commit: null\n"
        "---\n\n"
        "## 5. Implementation Plan\n\n"
        f"- [x] [{sha2}] [t01](tasks/t01-cookie.md) — Cookie slice\n"
        "- [ ] [t02](tasks/t02-middleware.md) — Middleware slice\n",
        encoding="utf-8",
    )
    (ch2_tasks / "t01-cookie.md").write_text(
        f"---\ntype: Task\nid: auth-refactor:ch02:t01\nstate: completed\ncommit: {sha2}\n---\n\nBody.\n",
        encoding="utf-8",
    )
    (ch2_tasks / "t02-middleware.md").write_text(
        "---\ntype: Task\nid: auth-refactor:ch02:t02\nstate: pending\ncommit: null\n---\n\nBody.\n",
        encoding="utf-8",
    )
    return flow_dir


def _mark_ch02_all_tasks_completed_without_closing(flow_dir: Path, sha: str = "2222222") -> None:
    """Complete task t02 in ch02-session and update its checklist while leaving ch02-session unclosed."""
    ch2_spec = flow_dir / "chapters" / "ch02-session" / "spec.md"
    ch2_spec.write_text(
        ch2_spec.read_text(encoding="utf-8").replace(
            "- [ ] [t02](tasks/t02-middleware.md)",
            f"- [x] [{sha}] [t02](tasks/t02-middleware.md)",
        ),
        encoding="utf-8",
    )
    t02 = flow_dir / "chapters" / "ch02-session" / "tasks" / "t02-middleware.md"
    t02.write_text(
        f"---\ntype: Task\nid: auth-refactor:ch02:t02\nstate: completed\ncommit: {sha}\n---\n\nBody.\n",
        encoding="utf-8",
    )


def _run_sh_hook(
    script: Path,
    harness: str,
    stdin_payload: dict[str, Any],
    *,
    project_dir: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Execute a POSIX sh hook script and return its parsed JSON stdout."""
    env = {k: v for k, v in os.environ.items() if k != "CURSOR_VERSION"}
    if extra_env:
        env.update(extra_env)
    cmd = ["sh", str(script), "--harness", harness]
    if project_dir is not None:
        cmd.extend(["--project", str(project_dir)])
    proc = subprocess.run(
        cmd,
        input=json.dumps(stdin_payload),
        text=True,
        capture_output=True,
        cwd=str(REPO_ROOT),
        env=env,
        check=True,
    )
    parsed: dict[str, Any] = json.loads(proc.stdout)
    return parsed


def _run_ps1_hook(
    script: Path,
    harness: str,
    stdin_payload: dict[str, Any],
    *,
    project_dir: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Execute a PowerShell hook script and return its parsed JSON stdout."""
    assert POWERSHELL_BIN is not None
    env = {k: v for k, v in os.environ.items() if k != "CURSOR_VERSION"}
    if extra_env:
        env.update(extra_env)
    cmd = [
        POWERSHELL_BIN,
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "--harness",
        harness,
    ]
    if project_dir is not None:
        cmd.extend(["--project", str(project_dir)])
    proc = subprocess.run(
        cmd,
        input=json.dumps(stdin_payload),
        text=True,
        capture_output=True,
        cwd=str(REPO_ROOT),
        env=env,
        check=True,
    )
    parsed: dict[str, Any] = json.loads(proc.stdout)
    return parsed


def _mutate_stop_task_checklist_drift(flow_dir: Path, _sha1: str, sha2: str) -> None:
    """Mark t02 completed in frontmatter while leaving ch02-session/spec.md checklist at [ ]."""
    t02 = flow_dir / "chapters" / "ch02-session" / "tasks" / "t02-middleware.md"
    t02.write_text(
        f"---\ntype: Task\nid: auth-refactor:ch02:t02\nstate: completed\ncommit: {sha2}\n---\n\nBody.\n",
        encoding="utf-8",
    )


def _mutate_stop_unclosed_chapter(flow_dir: Path, _sha1: str, sha2: str) -> None:
    """Finish all tasks in ch02-session without running chapter review or closing the chapter."""
    _mark_ch02_all_tasks_completed_without_closing(flow_dir, sha=sha2)


def _mutate_stop_stale_git_review_stamp(flow_dir: Path, sha1: str, sha2: str) -> None:
    """Set ch01-tokens task commit to newer sha2 while last_reviewed_commit remains older sha1."""
    (flow_dir / "chapters" / "ch01-tokens" / "spec.md").write_text(
        "---\n"
        "type: Spec\n"
        "chapter_id: ch01-tokens\n"
        "state: completed\n"
        f"last_reviewed_commit: {sha1}\n"
        "---\n\n"
        "## 5. Implementation Plan\n\n"
        f"- [x] [{sha2}] [t01](tasks/t01-signer.md) — Signer slice\n",
        encoding="utf-8",
    )
    (flow_dir / "chapters" / "ch01-tokens" / "tasks" / "t01-signer.md").write_text(
        f"---\ntype: Task\nid: auth-refactor:ch01:t01\nstate: completed\ncommit: {sha2}\n---\n\nBody.\n",
        encoding="utf-8",
    )


def _mutate_stop_missing_from_index(flow_dir: Path, _sha1: str, _sha2: str) -> None:
    """Drop ch02-session from chapters/index.md."""
    (flow_dir / "chapters" / "index.md").write_text(
        "# Chapters: Auth Refactor\n\n* [ch01-tokens](ch01-tokens/spec.md) — [completed] Token signing.\n",
        encoding="utf-8",
    )


def _mutate_stop_missing_from_root_spec(flow_dir: Path, _sha1: str, sha2: str) -> None:
    """Drop ch02-session from root spec.md."""
    (flow_dir / "spec.md").write_text(
        "---\n"
        "type: Spec\n"
        "flow_id: auth-refactor\n"
        "state: active\n"
        "has_chapters: true\n"
        "current_chapter: ch01-tokens\n"
        f"last_reviewed_commit: {sha2}\n"
        "---\n\n"
        "## 5. Implementation Plan\n\n"
        f"- [x] [{sha2}] [ch01-tokens](chapters/ch01-tokens/spec.md) — Token signing\n",
        encoding="utf-8",
    )


def _mutate_stop_current_chapter_stuck(flow_dir: Path, _sha1: str, _sha2: str) -> None:
    """Point current_chapter at completed ch01-tokens while ch02-session remains open."""
    spec_path = flow_dir / "spec.md"
    spec_path.write_text(
        spec_path.read_text(encoding="utf-8").replace("current_chapter: ch02-session", "current_chapter: ch01-tokens"),
        encoding="utf-8",
    )


def _mutate_stop_standalone_hr(flow_dir: Path, _sha1: str, _sha2: str) -> None:
    """Append a standalone --- horizontal rule to root spec.md."""
    spec_path = flow_dir / "spec.md"
    spec_path.write_text(spec_path.read_text(encoding="utf-8") + "\n---\n\nExtra.\n", encoding="utf-8")


def _mutate_stop_revision_history(flow_dir: Path, _sha1: str, _sha2: str) -> None:
    """Append a forbidden ## Revision History section to root spec.md."""
    spec_path = flow_dir / "spec.md"
    spec_path.write_text(spec_path.read_text(encoding="utf-8") + "\n## Revision History\n\nOld.\n", encoding="utf-8")


def _mutate_stop_completed_root_open_chapter(flow_dir: Path, _sha1: str, _sha2: str) -> None:
    """Mark root spec.md completed while ch02-session remains active with pending tasks."""
    spec_path = flow_dir / "spec.md"
    spec_path.write_text(
        spec_path.read_text(encoding="utf-8").replace("state: active", "state: completed"),
        encoding="utf-8",
    )


def _mutate_stop_completed_chapter_open_task(flow_dir: Path, _sha1: str, sha2: str) -> None:
    """Mark ch02-session completed while task t02-middleware remains pending."""
    ch2_spec = flow_dir / "chapters" / "ch02-session" / "spec.md"
    ch2_spec.write_text(
        ch2_spec.read_text(encoding="utf-8")
        .replace("state: active", "state: completed")
        .replace("last_reviewed_commit: null", f"last_reviewed_commit: {sha2}"),
        encoding="utf-8",
    )


def _mutate_stop_unauthorized_deferred_task(flow_dir: Path, _sha1: str, _sha2: str) -> None:
    """Mark t02-middleware deferred without deferred_by: user."""
    ch2_spec = flow_dir / "chapters" / "ch02-session" / "spec.md"
    ch2_spec.write_text(
        ch2_spec.read_text(encoding="utf-8").replace("- [ ] [t02]", "- [-] [t02]"),
        encoding="utf-8",
    )
    t02 = flow_dir / "chapters" / "ch02-session" / "tasks" / "t02-middleware.md"
    t02.write_text(
        "---\ntype: Task\nid: auth-refactor:ch02:t02\nstate: deferred\ncommit: null\n---\n\nBody.\n",
        encoding="utf-8",
    )


def _mutate_stop_bogus_commit_ownership(flow_dir: Path, sha1: str, _sha2: str) -> None:
    """Declare files: [src/nonexistent.py] on t01-signer while commit sha1 only touched app.py."""
    t01 = flow_dir / "chapters" / "ch01-tokens" / "tasks" / "t01-signer.md"
    t01.write_text(
        f"---\ntype: Task\nid: auth-refactor:ch01:t01\nstate: completed\ncommit: {sha1}\n"
        "files: [src/nonexistent.py]\n---\n\nBody.\n",
        encoding="utf-8",
    )


def _mutate_stop_invalid_okf_status(flow_dir: Path, _sha1: str, _sha2: str) -> None:
    """Write invalid OKF document maturity status: active on root spec.md."""
    spec_path = flow_dir / "spec.md"
    spec_path.write_text(
        spec_path.read_text(encoding="utf-8").replace("type: Spec", "type: Spec\nstatus: active"),
        encoding="utf-8",
    )


def _add_inline_source_reference(flow_dir: Path) -> None:
    """Cite a root spec source inline (`[^app-ref]`) without a body footnote definition, as OKF v0.3 allows."""
    spec_path = flow_dir / "spec.md"
    text = spec_path.read_text(encoding="utf-8").replace(
        "type: Spec",
        "type: Spec\nsources:\n  - id: app-ref\n    resource: repo:app.py",
    )
    spec_path.write_text(text + "\nThe entry point lives in the app module.[^app-ref]\n", encoding="utf-8")


def _mutate_stop_degraded_without_reason(flow_dir: Path, _sha1: str, _sha2: str) -> None:
    """Set planning_quality: degraded on root spec.md without planning_degraded_reason."""
    spec_path = flow_dir / "spec.md"
    spec_path.write_text(
        spec_path.read_text(encoding="utf-8").replace("type: Spec", "type: Spec\nplanning_quality: degraded"),
        encoding="utf-8",
    )


STOP_VIOLATION_CASES: tuple[tuple[str, Callable[[Path, str, str], None], str], ...] = (
    ("task-checklist-drift", _mutate_stop_task_checklist_drift, "has state marker [ ] in spec.md but expected [x]"),
    ("unclosed-finished-chapter", _mutate_stop_unclosed_chapter, "all 2 task(s) are done, but chapter is not closed"),
    ("stale-git-review-stamp", _mutate_stop_stale_git_review_stamp, "is newer than last_reviewed_commit"),
    (
        "missing-from-index",
        _mutate_stop_missing_from_index,
        "chapters/index.md: missing entry for chapter ch02-session",
    ),
    (
        "missing-from-root-spec",
        _mutate_stop_missing_from_root_spec,
        "full-plan roadmap is missing chapter ch02-session",
    ),
    (
        "current-chapter-stuck",
        _mutate_stop_current_chapter_stuck,
        "current_chapter 'ch01-tokens' must advance to an open remaining chapter",
    ),
    ("standalone-body-hr", _mutate_stop_standalone_hr, "standalone --- horizontal rule forbidden"),
    ("revision-history-heading", _mutate_stop_revision_history, "historical changelog/revision section forbidden"),
    (
        "anti-skip-completed-root-open-chapter",
        _mutate_stop_completed_root_open_chapter,
        "chapters still open",
    ),
    (
        "anti-skip-completed-chapter-open-task",
        _mutate_stop_completed_chapter_open_task,
        "chapter cannot be marked completed while 1 of 2 task(s) remain incomplete",
    ),
    (
        "anti-skip-unauthorized-deferred-task",
        _mutate_stop_unauthorized_deferred_task,
        "requires deferred_by: user",
    ),
    (
        "anti-skip-bogus-commit-ownership",
        _mutate_stop_bogus_commit_ownership,
        "did not modify any declared files or tests",
    ),
    ("write-time-okf-invalid-status", _mutate_stop_invalid_okf_status, "invalid OKF status 'active'"),
    (
        "write-time-okf-degraded-missing-reason",
        _mutate_stop_degraded_without_reason,
        "planning_quality is degraded without non-empty planning_degraded_reason",
    ),
)

STOP_BYPASS_AND_LEAF_CASES: tuple[tuple[str, str, dict[str, Any], dict[str, str] | None], ...] = (
    ("cursor-dedup-on-claude", "claude", {}, {"CURSOR_VERSION": "1.0.0"}),
    ("agy-execution-num-cap", "agy", {"executionNum": 2}, None),
    ("agy-non-model-stop", "agy", {"terminationReason": "max_steps_exceeded"}, None),
    ("agy-error-present", "agy", {"error": "quota_exceeded"}, None),
    ("claude-stop-hook-active", "claude", {"stop_hook_active": True}, None),
    ("cursor-loop-count-cap", "cursor", {"loop_count": 1}, None),
    ("cursor-aborted-status", "cursor", {"status": "aborted"}, None),
    ("agy-leaf-subagent-parent-id", "agy", {"parentConversationId": "conv-parent-123"}, None),
    ("agy-leaf-subagent-prompt-path", "agy", {"lastUserInput": "Follow agents/executor.md for task t02"}, None),
    ("agy-leaf-swarm-worker-prompt", "agy", {"lastUserInput": "[Flow Swarm Worker] Execute task t02 in share"}, None),
    ("agy-leaf-swarm-runtime-agent", "agy", {"agentName": "runtime-executor"}, None),
    ("agy-leaf-swarm-worker-env", "agy", {}, {"FLOW_SWARM_WORKER": "1"}),
)


@pytest.mark.parametrize(
    ("harness", "stdin_key"),
    (
        ("agy", "workspacePaths"),
        ("claude", "cwd"),
        ("cursor", "workspace_roots"),
    ),
)
def test_session_start_hook_outputs_valid_json_for_all_harnesses(
    tmp_path: Path,
    harness: str,
    stdin_key: str,
) -> None:
    """Verify hooks/session-start.sh emits the expected JSON schema for Antigravity, Claude Code, and Cursor."""
    _seed_sample_bundle(tmp_path)
    stdin_val: Any = [str(tmp_path)] if stdin_key != "cwd" else str(tmp_path)
    payload = _run_sh_hook(HOOK_SCRIPT, harness, {stdin_key: stdin_val})

    if harness == "agy":
        msg = payload["injectSteps"][0]["systemMessage"]["systemMessage"]
        assert "auth-refactor(active, task=TASK-1.2)" in msg
        assert ".agents/skills/index.md" in msg
    elif harness == "claude":
        assert payload["continue"] is True
        assert "auth-refactor(active, task=TASK-1.2)" in payload["hookSpecificOutput"]["additionalContext"]
    else:
        assert payload["continue"] is True
        assert "auth-refactor(active, task=TASK-1.2)" in payload["additional_context"]


def test_session_start_reports_current_chapter_and_pending_sync(tmp_path: Path) -> None:
    """Verify session-start surfaces active chapter IDs and pending chapter review/Markdown sync alerts."""
    flow_dir = _seed_multichapter_workspace(tmp_path)
    _mark_ch02_all_tasks_completed_without_closing(flow_dir)

    payload = _run_sh_hook(HOOK_SCRIPT, "agy", {"workspacePaths": [str(tmp_path)]})
    msg = payload["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "auth-refactor(active, chapter=ch02-session, task=auth-refactor:ch02:t02)" in msg
    assert "Pending chapter review/Markdown sync: auth-refactor/ch02-session." in msg

    if POWERSHELL_BIN is not None:
        ps_payload = _run_ps1_hook(POWERSHELL_HOOK_SCRIPT, "agy", {"workspacePaths": [str(tmp_path)]})
        ps_msg = ps_payload["injectSteps"][0]["systemMessage"]["systemMessage"]
        assert "auth-refactor(active, chapter=ch02-session, task=auth-refactor:ch02:t02)" in ps_msg
        assert "Pending chapter review/Markdown sync: auth-refactor/ch02-session." in ps_msg


def test_session_start_claude_deduplicates_under_cursor(tmp_path: Path) -> None:
    """Verify --harness claude suppresses duplicate output when CURSOR_VERSION is set."""
    payload = _run_sh_hook(
        HOOK_SCRIPT,
        "claude",
        {},
        project_dir=tmp_path,
        extra_env={"CURSOR_VERSION": "1.0.0"},
    )
    assert payload == {"continue": True}


def test_powershell_hook_surface_and_windows_manifest_wiring() -> None:
    """Verify PowerShell SessionStart + Stop scripts exist and all harness manifests wire Stop hooks."""
    assert POWERSHELL_HOOK_SCRIPT.is_file()
    assert POWERSHELL_STOP_HOOK_SCRIPT.is_file()
    ps1_text = POWERSHELL_HOOK_SCRIPT.read_text(encoding="utf-8")
    common_ps1_text = (REPO_ROOT / "hooks" / "lib" / "common.ps1").read_text(encoding="utf-8")
    assert '$ErrorActionPreference = "Stop"' in ps1_text
    assert "--harness" in common_ps1_text
    assert "--project" in common_ps1_text
    assert "injectSteps" in ps1_text
    assert "hookSpecificOutput" in ps1_text
    assert "additional_context" in ps1_text

    stop_ps1_text = POWERSHELL_STOP_HOOK_SCRIPT.read_text(encoding="utf-8")
    assert '$ErrorActionPreference = "Stop"' in stop_ps1_text
    assert "last_reviewed_commit" in stop_ps1_text
    assert "followup_message" in stop_ps1_text

    agy_hooks = json.loads((REPO_ROOT / "hooks.json").read_text(encoding="utf-8"))
    assert "stop-check.sh" in agy_hooks["flow-stop-check"]["Stop"][0]["command"]

    claude_hooks = json.loads((REPO_ROOT / "hooks" / "hooks-claude.json").read_text(encoding="utf-8"))
    start_handler = claude_hooks["hooks"]["SessionStart"][0]["hooks"][0]
    assert "session-start.sh" in start_handler["command"]
    assert "commandWindows" not in start_handler

    stop_handler = claude_hooks["hooks"]["Stop"][0]["hooks"][0]
    assert "stop-check.sh" in stop_handler["command"]
    assert "commandWindows" not in stop_handler

    codex_hooks = json.loads((REPO_ROOT / "hooks" / "hooks-codex.json").read_text(encoding="utf-8"))
    codex_start = codex_hooks["hooks"]["SessionStart"][0]["hooks"][0]
    assert "session-start.ps1" in codex_start["commandWindows"]
    assert "-ExecutionPolicy Bypass" in codex_start["commandWindows"]
    codex_stop = codex_hooks["hooks"]["Stop"][0]["hooks"][0]
    assert "stop-check.ps1" in codex_stop["commandWindows"]
    assert "-ExecutionPolicy Bypass" in codex_stop["commandWindows"]

    cursor_hooks = json.loads((REPO_ROOT / "hooks" / "hooks-cursor.json").read_text(encoding="utf-8"))
    assert cursor_hooks["hooks"]["stop"][0]["loop_limit"] == 2
    assert "stop-check.sh" in cursor_hooks["hooks"]["stop"][0]["command"]

    codex_plugin = json.loads((REPO_ROOT / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert codex_plugin["hooks"] == "./hooks/hooks-codex.json"


@pytest.mark.skipif(POWERSHELL_BIN is None, reason="pwsh or powershell is not installed on this host")
@pytest.mark.parametrize(
    ("harness", "stdin_key"),
    (
        ("agy", "workspacePaths"),
        ("claude", "cwd"),
        ("cursor", "workspace_roots"),
    ),
)
def test_powershell_session_start_hook_outputs_valid_json_for_all_harnesses(
    tmp_path: Path,
    harness: str,
    stdin_key: str,
) -> None:
    """Verify hooks/session-start.ps1 emits the expected JSON schema across all harnesses and deduplicates Cursor."""
    _seed_sample_bundle(tmp_path)
    stdin_val: Any = [str(tmp_path)] if stdin_key != "cwd" else str(tmp_path)
    payload = _run_ps1_hook(POWERSHELL_HOOK_SCRIPT, harness, {stdin_key: stdin_val})

    if harness == "agy":
        msg = payload["injectSteps"][0]["systemMessage"]["systemMessage"]
        assert "auth-refactor(active, task=TASK-1.2)" in msg
        assert ".agents/skills/index.md" in msg
    elif harness == "claude":
        assert payload["continue"] is True
        assert "auth-refactor(active, task=TASK-1.2)" in payload["hookSpecificOutput"]["additionalContext"]
        dedup = _run_ps1_hook(
            POWERSHELL_HOOK_SCRIPT,
            "claude",
            {},
            project_dir=tmp_path,
            extra_env={"CURSOR_VERSION": "1.0.0"},
        )
        assert dedup == {"continue": True}
    else:
        assert payload["continue"] is True
        assert "auth-refactor(active, task=TASK-1.2)" in payload["additional_context"]


@pytest.mark.parametrize("harness", ("agy", "claude", "cursor"))
def test_stop_check_allows_clean_mid_chapter_and_reviewed_git_ancestry(tmp_path: Path, harness: str) -> None:
    """Verify stop-check allows clean mid-chapter progress and valid Git ancestry on reviewed chapters."""
    sha1, sha2 = _init_git_repo_with_two_commits(tmp_path)
    _add_inline_source_reference(_seed_multichapter_workspace(tmp_path, sha1=sha1, sha2=sha2))

    assert _run_sh_hook(STOP_HOOK_SCRIPT, harness, {}, project_dir=tmp_path) == {}
    if POWERSHELL_BIN is not None:
        assert _run_ps1_hook(POWERSHELL_STOP_HOOK_SCRIPT, harness, {}, project_dir=tmp_path) == {}


@pytest.mark.parametrize(
    ("harness", "expected_key", "expected_val"),
    (
        ("agy", "decision", "continue"),
        ("claude", "decision", "block"),
        ("cursor", "followup_message", None),
        ("json", "blocked", True),
    ),
)
def test_stop_check_emits_harness_specific_block_schema(
    tmp_path: Path,
    harness: str,
    expected_key: str,
    expected_val: str | bool | None,
) -> None:
    """Verify stop-check emits Antigravity 'continue', Claude 'block', and Cursor 'followup_message' payloads."""
    flow_dir = _seed_multichapter_workspace(tmp_path)
    _mark_ch02_all_tasks_completed_without_closing(flow_dir)

    payload = _run_sh_hook(STOP_HOOK_SCRIPT, harness, {}, project_dir=tmp_path)
    assert expected_key in payload
    if expected_val is not None:
        assert payload[expected_key] == expected_val
        assert "Flow stop check: update the spec files" in payload["reason"]
    else:
        assert "Flow stop check: update the spec files" in payload[expected_key]

    if POWERSHELL_BIN is not None:
        ps_payload = _run_ps1_hook(POWERSHELL_STOP_HOOK_SCRIPT, harness, {}, project_dir=tmp_path)
        assert expected_key in ps_payload
        if expected_val is not None:
            assert ps_payload[expected_key] == expected_val


@pytest.mark.parametrize(
    ("case_id", "mutator", "expected_substring"),
    STOP_VIOLATION_CASES,
    ids=[case[0] for case in STOP_VIOLATION_CASES],
)
def test_stop_check_blocks_unsynced_markdown_and_stale_review_stamps(
    tmp_path: Path,
    case_id: str,
    mutator: Callable[[Path, str, str], None],
    expected_substring: str,
) -> None:
    """Verify stop-check catches checklist drift, unclosed chapters, stale Git review SHAs, and history bloat."""
    sha1, sha2 = _init_git_repo_with_two_commits(tmp_path)
    flow_dir = _seed_multichapter_workspace(tmp_path, sha1=sha1, sha2=sha2)
    mutator(flow_dir, sha1, sha2)

    payload = _run_sh_hook(STOP_HOOK_SCRIPT, "agy", {}, project_dir=tmp_path)
    assert payload.get("decision") == "continue", f"[{case_id}] expected block payload, got {payload}"
    assert expected_substring in payload.get("reason", ""), f"[{case_id}] missing {expected_substring!r} in {payload}"

    if POWERSHELL_BIN is not None:
        ps_payload = _run_ps1_hook(POWERSHELL_STOP_HOOK_SCRIPT, "agy", {}, project_dir=tmp_path)
        assert ps_payload.get("decision") == "continue"
        assert expected_substring in ps_payload.get("reason", "")


@pytest.mark.parametrize(
    ("case_id", "harness", "stdin_payload", "extra_env"),
    STOP_BYPASS_AND_LEAF_CASES,
    ids=[case[0] for case in STOP_BYPASS_AND_LEAF_CASES],
)
def test_stop_check_respects_circuit_breakers_and_leaf_subagent_guards(
    tmp_path: Path,
    case_id: str,
    harness: str,
    stdin_payload: dict[str, Any],
    extra_env: dict[str, str] | None,
) -> None:
    """Verify stop-check prevents infinite loops and allows clean leaf subagent turns to return to coordinator."""
    flow_dir = _seed_multichapter_workspace(tmp_path)
    _mark_ch02_all_tasks_completed_without_closing(flow_dir)

    payload = _run_sh_hook(STOP_HOOK_SCRIPT, harness, stdin_payload, project_dir=tmp_path, extra_env=extra_env)
    assert payload == {}, f"[{case_id}] expected allow {{}}, got {payload}"

    if POWERSHELL_BIN is not None:
        ps_payload = _run_ps1_hook(
            POWERSHELL_STOP_HOOK_SCRIPT,
            harness,
            stdin_payload,
            project_dir=tmp_path,
            extra_env=extra_env,
        )
        assert ps_payload == {}, f"[{case_id}] expected PowerShell allow {{}}, got {ps_payload}"


OPENCODE_PLUGIN = REPO_ROOT / ".opencode" / "plugins" / "flow.js"
OPENCODE_AGENT_FILES = sorted((REPO_ROOT / "agents").glob("*.md"))
OPENCODE_SKILL_FILES = sorted((REPO_ROOT / "skills").glob("*/SKILL.md"))
OPENCODE_V2_HOST_PROBE = """
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const [pluginPath, ws, mode] = process.argv.slice(1);
const skills = new Map();
if (mode === "preexisting") {
  skills.set("flow", { id: "flow", name: "flow", path: "/user/skills/flow/SKILL.md", content: "user copy" });
}
const agents = new Map();
const hooks = {};
const registration = { dispose: async () => {} };
const transformReturns = [];

const skillEditor = {
  list: () => [...skills.values()],
  get: (id) => skills.get(id),
  add: (skill) => skills.set(skill.id, skill),
  update: (id, fn) => fn(skills.get(id)),
  remove: (id) => skills.delete(id),
};
const agentEditor = {
  list: () => [...agents.values()],
  get: (id) => agents.get(id),
  default: () => {},
  update: (id, fn) => {
    const current = agents.get(id) ?? {
      id,
      name: id,
      request: { settings: {}, headers: {}, body: {} },
      mode: "primary",
      hidden: false,
      permissions: [{ action: "*", resource: "*", effect: "allow" }],
    };
    agents.set(id, current);
    fn(current);
    current.id = id;
  },
  remove: (id) => agents.delete(id),
};

const ctx = {
  location: { directory: ws, project: { id: "p", directory: ws, canonical: ws } },
  skill: { transform: async (cb) => { transformReturns.push(cb(skillEditor)); return registration; } },
  agent: { transform: async (cb) => { transformReturns.push(cb(agentEditor)); return registration; } },
  session: { hook: async (name, cb) => { hooks[name] = cb; return registration; } },
};

const mod = await import(pathToFileURL(pluginPath).href);
const setupResult = await mod.default.setup(ctx);

async function turn() {
  const event = { sessionID: "s1", agent: "build", model: {}, system: [], messages: [], options: {}, tools: {} };
  const returned = await hooks.context(event);
  return { returned: returned === undefined ? null : typeof returned, system: event.system };
}

const turn1 = await turn();
if (mode === "mutate") {
  const ch2Dir = path.join(ws, ".agents/bundles/specs/auth-refactor/chapters/ch02-session");
  const ch2Spec = path.join(ch2Dir, "spec.md");
  const doneFm = [
    "---", "type: Task", "id: auth-refactor:ch02:t02", "state: completed", "commit: 2222222", "---", "",
  ].join("\\n");
  fs.writeFileSync(path.join(ch2Dir, "tasks/t02-middleware.md"), doneFm, "utf8");
  fs.writeFileSync(ch2Spec, fs.readFileSync(ch2Spec, "utf8").replace("- [ ] [t02]", "- [x] [2222222] [t02]"), "utf8");
}
const turn2 = await turn();

process.stdout.write(JSON.stringify({
  setupResult: setupResult === undefined ? null : typeof setupResult,
  transformReturns: transformReturns.map((value) => (value === undefined ? null : typeof value)),
  hookNames: Object.keys(hooks),
  skills: [...skills.values()],
  agents: [...agents.values()],
  turn1,
  turn2,
}) + "\\n");
"""


def _run_opencode_probe(
    plugin_path: Path, workspace: Path, mode: str = "plain", env: dict[str, str] | None = None
) -> tuple[dict[str, Any], str]:
    """Load the plugin into a fake OpenCode V2 host whose editors and hooks follow the Promise-plugin contract."""
    assert NODE_BIN is not None
    isolated = {
        "XDG_CONFIG_HOME": str(workspace / ".probe-config"),
        "XDG_CACHE_HOME": str(workspace / ".probe-cache"),
        "FLOW_UPDATE_CHECK": "0",
    }
    proc = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", OPENCODE_V2_HOST_PROBE, str(plugin_path), str(workspace), mode],
        text=True,
        encoding="utf-8",
        capture_output=True,
        cwd=str(workspace),
        env={**os.environ, **isolated, **(env or {})},
        check=True,
    )
    parsed: dict[str, Any] = json.loads(proc.stdout)
    return parsed, proc.stderr


def _frontmatter_value(path: Path, key: str) -> str:
    """Return a scalar frontmatter value from a Markdown file, unquoted."""
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    for line in text.split("---", 2)[1].splitlines():
        if line.startswith(f"{key}:"):
            return line.split(":", 1)[1].strip().strip('"').strip("'")
    return ""


@pytest.fixture(scope="module")
def opencode_probe(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """Run the packaged plugin once against a seeded multi-chapter workspace."""
    if NODE_BIN is None:
        pytest.skip("node is not installed on this host")
    workspace = tmp_path_factory.mktemp("opencode-ws")
    _seed_multichapter_workspace(workspace)
    payload, _stderr = _run_opencode_probe(OPENCODE_PLUGIN, workspace)
    return payload


def test_opencode_v2_plugin_is_self_contained() -> None:
    """Verify .opencode/plugins/flow.js uses native node:fs/node:path and carries no V1 hook surface."""
    plugin_js = OPENCODE_PLUGIN.read_text(encoding="utf-8")
    assert 'id: "flow"' in plugin_js
    assert "async setup(ctx)" in plugin_js
    assert "node:fs" in plugin_js
    assert "node:path" in plugin_js
    assert "python3" not in plugin_js
    assert "managedConfig" not in plugin_js
    assert "experimental.chat.system.transform" not in plugin_js
    assert "systemMessage" not in plugin_js


def test_opencode_v2_plugin_setup_follows_promise_plugin_contract(opencode_probe: dict[str, Any]) -> None:
    """Verify setup resolves to nothing (OpenCode calls any return value as cleanup) and registers via editors."""
    assert opencode_probe["setupResult"] is None
    assert opencode_probe["transformReturns"] == [None, None]
    assert opencode_probe["hookNames"] == ["context"]
    assert opencode_probe["turn1"]["returned"] is None


def test_opencode_v2_plugin_context_hook_pushes_system_text_part(opencode_probe: dict[str, Any]) -> None:
    """Verify the context hook mutates event.system with a text part carrying the live bundle summary."""
    system = opencode_probe["turn1"]["system"]
    assert len(system) == 1
    assert system[0]["type"] == "text"
    assert "auth-refactor(active, chapter=ch02-session, task=auth-refactor:ch02:t02)" in system[0]["text"]
    assert "npx --yes --package github:cofin/flow flow-studio" in system[0]["text"]


@pytest.mark.skipif(NODE_BIN is None, reason="node is not installed on this host")
def test_opencode_v2_plugin_recomputes_bundle_summary_dynamically_per_turn(tmp_path: Path) -> None:
    """Verify the context hook re-reads spec/chapter state on each turn without re-running setup(ctx)."""
    _seed_multichapter_workspace(tmp_path)
    payload, _stderr = _run_opencode_probe(OPENCODE_PLUGIN, tmp_path, "mutate")
    turn1 = payload["turn1"]["system"][0]["text"]
    turn2 = payload["turn2"]["system"][0]["text"]
    assert "Pending chapter review/Markdown sync" not in turn1
    assert "Pending chapter review/Markdown sync: auth-refactor/ch02-session." in turn2


@pytest.mark.parametrize("agent_file", OPENCODE_AGENT_FILES, ids=lambda p: p.stem)
def test_opencode_v2_plugin_registers_flow_subagent(opencode_probe: dict[str, Any], agent_file: Path) -> None:
    """Verify each agents/*.md becomes a V2 subagent with its prompt body, and read-only agents deny edits."""
    agents = {agent["id"]: agent for agent in opencode_probe["agents"]}
    agent_id = _frontmatter_value(agent_file, "name") or agent_file.stem
    assert agent_id in agents
    agent = agents[agent_id]
    assert agent["mode"] == "subagent"
    assert agent["description"] == _frontmatter_value(agent_file, "description")
    body = agent_file.read_text(encoding="utf-8").replace("\r\n", "\n").split("---", 2)[2].strip()
    assert agent["system"] == body
    edit_deny = {"action": "edit", "resource": "*", "effect": "deny"}
    if _frontmatter_value(agent_file, "readonly") == "true":
        assert edit_deny in agent["permissions"]
    else:
        assert edit_deny not in agent["permissions"]


@pytest.mark.parametrize("skill_file", OPENCODE_SKILL_FILES, ids=lambda p: p.parent.name)
def test_opencode_v2_plugin_registers_flow_skill(opencode_probe: dict[str, Any], skill_file: Path) -> None:
    """Verify each skills/*/SKILL.md is added as a V2 Skill.Info with an absolute path and full content."""
    skills = {skill["id"]: skill for skill in opencode_probe["skills"]}
    name = _frontmatter_value(skill_file, "name")
    assert name in skills
    skill = skills[name]
    assert skill["name"] == name
    assert skill["path"] == str(skill_file)
    assert Path(skill["path"]).is_absolute()
    raw = skill_file.read_text(encoding="utf-8").replace("\r\n", "\n")
    expected_body = raw.split("---\n", 2)[2].lstrip() if raw.startswith("---\n") else raw
    assert skill["content"] == expected_body
    assert not skill["content"].startswith("---\n")
    assert skill["description"] == _frontmatter_value(skill_file, "description")


@pytest.mark.skipif(NODE_BIN is None, reason="node is not installed on this host")
def test_opencode_v2_plugin_keeps_user_defined_skill(tmp_path: Path) -> None:
    """Verify a skill the user already defined with the same id is not overwritten by the plugin."""
    payload, _stderr = _run_opencode_probe(OPENCODE_PLUGIN, tmp_path, "preexisting")
    flow_skill = next(skill for skill in payload["skills"] if skill["id"] == "flow")
    assert flow_skill["content"] == "user copy"
    assert len(payload["skills"]) == len(OPENCODE_SKILL_FILES)


@pytest.mark.skipif(NODE_BIN is None, reason="node is not installed on this host")
def test_opencode_v2_plugin_standalone_copy_injects_summary_and_warns(tmp_path: Path) -> None:
    """Verify a ~/.config/opencode/plugins/ copy still loads, injects context, and points to the package install."""
    standalone = tmp_path / "home" / ".config" / "opencode" / "plugins" / "flow.js"
    standalone.parent.mkdir(parents=True)
    shutil.copyfile(OPENCODE_PLUGIN, standalone)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _seed_multichapter_workspace(workspace)
    payload, stderr = _run_opencode_probe(standalone, workspace)
    assert payload["setupResult"] is None
    assert payload["skills"] == []
    assert payload["agents"] == []
    assert "auth-refactor(active" in payload["turn1"]["system"][0]["text"]
    assert "opencode plugin add github:cofin/flow" in stderr


def _run_opencode_module(js: str, env: dict[str, str]) -> Any:
    """Import the OpenCode plugin module in Node, run `js` against it as `mod`, and parse its JSON stdout."""
    assert NODE_BIN is not None
    script = f"const mod = await import({json.dumps(OPENCODE_PLUGIN.as_uri())});\n{js}"
    proc = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", script],
        text=True,
        encoding="utf-8",
        capture_output=True,
        env={**os.environ, "FLOW_UPDATE_CHECK": "0", **env},
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(NODE_BIN is None, reason="node is not installed on this host")
def test_opencode_v2_plugin_warns_about_duplicate_flow_registrations(tmp_path: Path) -> None:
    """Every Flow specifier in OpenCode configs and plugins/ entries is named in the context summary and stderr."""
    config_dir = tmp_path / "cfg" / "opencode"
    (config_dir / "plugins").mkdir(parents=True)
    (config_dir / "plugins" / "flow").mkdir()
    (config_dir / "opencode.jsonc").write_text(
        "{\n"
        '  // "plugin": ["github:cofin/flow"] is commented out\n'
        '  "$schema": "https://opencode.ai/config.json",\n'
        '  "plugin": ["flow@git+https://github.com/cofin/flow.git", "superpowers@git+https://github.com/obra/superpowers.git"],\n'
        '  "plugins": ["github:cofin/flow", "https://github.com/cofin/flow",],\n'
        "}\n",
        encoding="utf-8",
    )
    workspace = tmp_path / "ws"
    workspace.mkdir()
    payload, stderr = _run_opencode_probe(OPENCODE_PLUGIN, workspace, env={"XDG_CONFIG_HOME": str(tmp_path / "cfg")})
    text = payload["turn1"]["system"][0]["text"]
    assert "Flow is registered 4 times" in text
    for spec in (
        "flow@git+https://github.com/cofin/flow.git",
        "plugins: github:cofin/flow",
        "https://github.com/cofin/flow",
    ):
        assert spec in text
    assert str(config_dir / "plugins" / "flow") in text
    assert "superpowers" not in text
    assert "Flow is registered 4 times" in stderr


@pytest.mark.skipif(NODE_BIN is None, reason="node is not installed on this host")
def test_opencode_v2_plugin_single_registration_has_no_notice(tmp_path: Path) -> None:
    """The canonical single registration produces no install notice."""
    config_dir = tmp_path / "cfg" / "opencode"
    config_dir.mkdir(parents=True)
    (config_dir / "opencode.json").write_text(json.dumps({"plugins": ["github:cofin/flow"]}), encoding="utf-8")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    payload, stderr = _run_opencode_probe(OPENCODE_PLUGIN, workspace, env={"XDG_CONFIG_HOME": str(tmp_path / "cfg")})
    assert "registered" not in payload["turn1"]["system"][0]["text"]
    assert "[flow]" not in stderr


def _plugin_copy(root: Path, version: str) -> Path:
    """Copy the OpenCode plugin under `root` as a Flow install declaring `version`."""
    plugin = root / ".opencode" / "plugins" / "flow.js"
    plugin.parent.mkdir(parents=True)
    shutil.copyfile(OPENCODE_PLUGIN, plugin)
    (root / "package.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    return plugin


OPENCODE_TWO_COPIES_PROBE = """
const [firstPath, secondPath, wsA, wsB] = JSON.parse(process.env.PROBE_ARGS);
const first = await import(firstPath);
const second = await import(secondPath);
const calls = [];
const warnings = [];
const hooks = {};
console.warn = (msg) => warnings.push(String(msg));
const skills = new Map();
const skillEditor = {
  get: (id) => skills.get(id),
  add: (skill) => skills.set(skill.id, skill),
  remove: (id) => skills.delete(id),
};
const ctx = (label, ws) => ({
  location: { directory: ws },
  skill: { transform: async (cb) => { calls.push(label + ":skill"); cb(skillEditor); } },
  agent: { transform: async () => calls.push(label + ":agent") },
  session: { hook: async (name, cb) => { hooks[label] = cb; } },
});
await first.default.setup(ctx("first", wsA));
await second.default.setup(ctx("second", wsB));
const pushed = {};
for (const [label, hook] of Object.entries(hooks)) {
  const event = { system: [] };
  await hook(event);
  pushed[label] = event.system.length;
}
const flowSkill = skills.get("flow");
process.stdout.write(JSON.stringify({ calls, warnings, pushed, flowSkillPath: flowSkill && flowSkill.path }) + "\\n");
"""


def _run_two_copies(tmp_path: Path, first: Path, second: Path, ws_a: Path, ws_b: Path) -> Any:
    assert NODE_BIN is not None
    proc = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", OPENCODE_TWO_COPIES_PROBE],
        text=True,
        encoding="utf-8",
        capture_output=True,
        env={
            **os.environ,
            "FLOW_UPDATE_CHECK": "0",
            "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
            "PROBE_ARGS": json.dumps([first.as_uri(), second.as_uri(), str(ws_a), str(ws_b)]),
        },
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(NODE_BIN is None, reason="node is not installed on this host")
def test_opencode_v2_plugin_older_second_copy_stays_inactive(tmp_path: Path) -> None:
    """An older Flow copy loaded second for the same workspace warns, names both copies, and registers nothing."""
    old = _plugin_copy(tmp_path / "old", "0.1.0")
    out = _run_two_copies(tmp_path, OPENCODE_PLUGIN, old, tmp_path, tmp_path)
    assert not any(call.startswith("second:") for call in out["calls"])
    assert out["pushed"] == {"first": 1}
    assert len(out["warnings"]) == 1
    assert "Flow is loaded more than once" in out["warnings"][0]
    assert f"{tmp_path / 'old'} (0.1.0)" in out["warnings"][0] and str(REPO_ROOT) in out["warnings"][0]


@pytest.mark.skipif(NODE_BIN is None, reason="node is not installed on this host")
def test_opencode_v2_plugin_newer_second_copy_takes_over(tmp_path: Path) -> None:
    """A newer copy loaded after an older one registers, replaces its skills, and silences the older context hook."""
    old = _plugin_copy(tmp_path / "old", "0.1.0")
    new = _plugin_copy(tmp_path / "new", "99.0.0")
    (tmp_path / "old" / "skills" / "flow").mkdir(parents=True)
    (tmp_path / "old" / "skills" / "flow" / "SKILL.md").write_text("---\nname: flow\n---\nold\n", encoding="utf-8")
    shutil.copytree(REPO_ROOT / "skills" / "flow", tmp_path / "new" / "skills" / "flow")
    out = _run_two_copies(tmp_path, old, new, tmp_path, tmp_path)
    assert "second:skill" in out["calls"]
    assert out["pushed"] == {"first": 0, "second": 1}
    assert out["flowSkillPath"] == str(tmp_path / "new" / "skills" / "flow" / "SKILL.md")


@pytest.mark.skipif(NODE_BIN is None, reason="node is not installed on this host")
def test_opencode_v2_plugin_copies_in_different_workspaces_both_serve(tmp_path: Path) -> None:
    """Copies loaded for different workspaces in one process do not suppress each other."""
    old = _plugin_copy(tmp_path / "old", "0.1.0")
    ws_a, ws_b = tmp_path / "a", tmp_path / "b"
    ws_a.mkdir()
    ws_b.mkdir()
    out = _run_two_copies(tmp_path, OPENCODE_PLUGIN, old, ws_a, ws_b)
    assert out["pushed"] == {"first": 1, "second": 1}
    assert not any("loaded more than once" in warning for warning in out["warnings"])


@pytest.mark.skipif(NODE_BIN is None, reason="node is not installed on this host")
def test_opencode_v2_plugin_reports_newer_release_and_caches_the_check(tmp_path: Path) -> None:
    """The latest-release check is cached for a day, honours FLOW_UPDATE_CHECK=0, and drives the upgrade notice."""
    js = """
let fetches = 0;
const fetchImpl = async () => { fetches += 1; return { ok: true, json: async () => ({ tag_name: "v99.0.0" }) }; };
const env = { XDG_CACHE_HOME: process.env.XDG_CACHE_HOME };
const first = await mod.fetchLatestRelease({ env, fetchImpl, now: 1000 });
const cached = await mod.fetchLatestRelease({ env, fetchImpl, now: 2000 });
const disabled = await mod.fetchLatestRelease({ env: { ...env, FLOW_UPDATE_CHECK: "0" }, fetchImpl, now: 3000 });
const behind = mod.behindNotice("0.39.0", first);
const current = mod.behindNotice("99.0.0", first);
process.stdout.write(JSON.stringify({ first, cached, disabled, fetches, behind, current }) + "\\n");
"""
    out = _run_opencode_module(js, {"XDG_CACHE_HOME": str(tmp_path / "cache"), "FLOW_UPDATE_CHECK": "1"})
    assert out["first"] == "99.0.0" and out["cached"] == "99.0.0" and out["disabled"] is None
    assert out["fetches"] == 1
    assert out["current"] is None
    notice = out["behind"]
    assert "Flow 0.39.0 is behind the latest release 99.0.0" in notice
    assert "opencode plugin remove github:cofin/flow" in notice
    assert "rm -rf ~/.cache/opencode/npm/git-flow-*" in notice
    assert notice.endswith("opencode plugin add github:cofin/flow")


LEGACY_OPENCODE_V1_PLUGIN = (
    "/** Generated from rules/flow-core.md and contracts/flow.yaml. */\n"
    "// flow-rule-adapter:start\n"
    "const FLOW_RULE_ADAPTER = Object.freeze({});\n"
    "// flow-rule-adapter:end\n"
    "export default async (ctx) => {\n"
    "  return { 'experimental.chat.system.transform': async (_input, output) => {} };\n"
    "};\n"
)


@pytest.mark.parametrize(
    ("shell", "installed", "expect_notice"),
    (
        ("sh", "legacy-v1", True),
        ("sh", "current-v2", False),
        ("sh", "absent", False),
        ("ps1", "legacy-v1", True),
        ("ps1", "current-v2", False),
        ("ps1", "absent", False),
    ),
)
def test_session_start_flags_stale_opencode_v1_plugin_copy(
    tmp_path: Path,
    shell: str,
    installed: str,
    expect_notice: bool,
) -> None:
    """Verify SessionStart warns about a pre-0.26 standalone OpenCode plugin without deleting it."""
    if shell == "ps1" and POWERSHELL_BIN is None:
        pytest.skip("pwsh or powershell is not installed on this host")
    home = tmp_path / "home"
    plugin_file = home / ".config" / "opencode" / "plugins" / "flow.js"
    if installed != "absent":
        plugin_file.parent.mkdir(parents=True)
        source = LEGACY_OPENCODE_V1_PLUGIN if installed == "legacy-v1" else OPENCODE_PLUGIN.read_text(encoding="utf-8")
        plugin_file.write_text(source, encoding="utf-8")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"), "FLOW_SKIP_VSCODE_AUTO_INSTALL": "1"}

    runner = _run_sh_hook if shell == "sh" else _run_ps1_hook
    script = HOOK_SCRIPT if shell == "sh" else POWERSHELL_HOOK_SCRIPT
    payload = runner(script, "claude", {}, project_dir=workspace, extra_env=env)
    context = payload["hookSpecificOutput"]["additionalContext"]

    assert ("Stale pre-0.26 OpenCode Flow plugin" in context) is expect_notice
    if expect_notice:
        assert "opencode plugin add github:cofin/flow" in context
    assert plugin_file.exists() is (installed != "absent")


@pytest.mark.skipif(NODE_BIN is None, reason="node is not installed on this host")
def test_opencode_v2_plugin_handles_windows_crlf_line_endings(tmp_path: Path) -> None:
    """Verify plugin normalizes CRLF line endings when parsing skills and agents on Windows."""
    plugin_dir = tmp_path / "flow-pkg"
    plugin_dir.mkdir()
    agents_dir = plugin_dir / "agents"
    agents_dir.mkdir()
    skills_dir = plugin_dir / "skills" / "sample"
    skills_dir.mkdir(parents=True)
    plugin_script_dir = plugin_dir / ".opencode" / "plugins"
    plugin_script_dir.mkdir(parents=True)
    (plugin_script_dir / "flow.js").write_text(OPENCODE_PLUGIN.read_text(encoding="utf-8"), encoding="utf-8")

    (agents_dir / "helper.md").write_bytes(
        b"---\r\n"
        b"name: helper\r\n"
        b"description: CRLF agent.\r\n"
        b"readonly: true\r\n"
        b"---\r\n\r\n"
        b"# Prompt\r\n\r\n"
        b"CRLF body.\r\n"
    )
    (skills_dir / "SKILL.md").write_bytes(
        b"---\r\nname: sample\r\ndescription: CRLF skill.\r\n---\r\n\r\n# Sample\r\n\r\nCRLF content.\r\n"
    )

    workspace = tmp_path / "ws"
    workspace.mkdir()
    _seed_multichapter_workspace(workspace)

    payload, _stderr = _run_opencode_probe(plugin_script_dir / "flow.js", workspace)
    agent = payload["agents"][0]
    assert agent["id"] == "helper"
    assert "\r" not in agent["system"]
    assert agent["system"] == "# Prompt\n\nCRLF body."

    skill = payload["skills"][0]
    assert skill["id"] == "sample"
    assert "\r" not in skill["content"]
    assert skill["content"] == "# Sample\n\nCRLF content.\n"


def test_session_start_worktree_symlinking_subagent_fastpath_and_degraded_warning(tmp_path: Path) -> None:
    """Verify session-start and flow.js symlink .venv/.agents in local-only worktrees and flag degraded plans."""
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Flow Test",
        "GIT_AUTHOR_EMAIL": "flow@example.com",
        "GIT_COMMITTER_NAME": "Flow Test",
        "GIT_COMMITTER_EMAIL": "flow@example.com",
    }
    main_repo = tmp_path / "main-checkout"
    wt_repo = tmp_path / "linked-worktree"
    cfg_dir = tmp_path / "cfg"
    main_repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=main_repo, env=git_env, check=True)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=main_repo, env=git_env, check=True)
    (main_repo / "app.py").write_text("X = 1\n", encoding="utf-8")
    (main_repo / ".venv" / "bin").mkdir(parents=True)
    subprocess.run(["git", "add", "app.py"], cwd=main_repo, env=git_env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "chore: init"], cwd=main_repo, env=git_env, check=True)

    flow_dir = _seed_multichapter_workspace(main_repo)
    (main_repo / ".agents" / "setup-state.json").write_text(
        json.dumps(
            {
                "setup_status": "complete",
                "bundle_root": ".agents/bundles",
                "okf_version": "0.2",
                "workflow_preferences": {"ignore_policy": "local-only"},
            }
        ),
        encoding="utf-8",
    )
    (flow_dir / "spec.md").write_text(
        (flow_dir / "spec.md")
        .read_text(encoding="utf-8")
        .replace(
            "state: active",
            'state: active\nplanning_quality: degraded\nplanning_degraded_reason: "quota fallback"',
        ),
        encoding="utf-8",
    )
    subprocess.run(
        ["git", "worktree", "add", "-q", "-b", "feat/linked", str(wt_repo)],
        cwd=main_repo,
        env=git_env,
        check=True,
    )

    sub_payload = _run_sh_hook(
        HOOK_SCRIPT,
        "agy",
        {"workspacePaths": [str(wt_repo)], "parentConversationId": "parent-conv-99"},
        extra_env={"FLOW_CONFIG_DIR": str(cfg_dir), "FLOW_SKIP_VSCODE_AUTO_INSTALL": "1"},
    )
    sub_msg = sub_payload["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "Flow subagent context:" in sub_msg
    assert not (cfg_dir / "recent-workspaces.tsv").exists()
    assert is_link_or_junction(wt_repo / ".venv")
    assert is_link_or_junction(wt_repo / ".agents")
    assert (wt_repo / ".venv").resolve() == (main_repo / ".venv").resolve()
    assert (wt_repo / ".agents").resolve() == (main_repo / ".agents").resolve()

    main_payload = _run_sh_hook(
        HOOK_SCRIPT,
        "agy",
        {"workspacePaths": [str(wt_repo)]},
        extra_env={"FLOW_CONFIG_DIR": str(cfg_dir), "FLOW_SKIP_VSCODE_AUTO_INSTALL": "1"},
    )
    main_msg = main_payload["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "Linked Git worktree (local-only .agents)" in main_msg
    assert "uv run --no-sync" in main_msg
    assert "planning_quality=degraded" in main_msg
    assert "auth-refactor(active, chapter=ch02-session, task=auth-refactor:ch02:t02)" in main_msg

    if NODE_BIN is not None:
        oc_payload, _ = _run_opencode_probe(OPENCODE_PLUGIN, wt_repo)
        oc_text = oc_payload["turn1"]["system"][0]["text"]
        assert "Linked Git worktree (local-only .agents)" in oc_text
        assert "planning_quality=degraded" in oc_text


def _init_git_repo_two_commits(tmp_path: Path) -> tuple[str, str, dict[str, str]]:
    """Initialize a Git repository with two commits and unsigned commit config."""
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Flow Test",
        "GIT_AUTHOR_EMAIL": "flow@example.com",
        "GIT_COMMITTER_NAME": "Flow Test",
        "GIT_COMMITTER_EMAIL": "flow@example.com",
    }
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, env=git_env, check=True)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=tmp_path, env=git_env, check=True)
    (tmp_path / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=tmp_path, env=git_env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "feat: one"], cwd=tmp_path, env=git_env, check=True)
    sha1 = subprocess.run(
        ["git", "rev-parse", "--short=7", "HEAD"], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout.strip()
    (tmp_path / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=tmp_path, env=git_env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "feat: two"], cwd=tmp_path, env=git_env, check=True)
    sha2 = subprocess.run(
        ["git", "rev-parse", "--short=7", "HEAD"], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout.strip()
    return sha1, sha2, git_env


@pytest.mark.parametrize(
    ("ignore_target", "declared_files", "expect_block", "expected_snippet"),
    (
        ("gitignore", "[.agents/bundles/knowledge/arch.md]", False, None),
        ("git-exclude", "[.agents/bundles/knowledge/arch.md]", False, None),
        ("gitignore", "[.agents/bundles/knowledge/arch.md, src/missing.py]", True, "src/missing.py"),
    ),
)
def test_stop_hook_gitignored_declared_files_ownership(
    tmp_path: Path,
    ignore_target: str,
    declared_files: str,
    expect_block: bool,
    expected_snippet: str | None,
) -> None:
    """Verify stop-check ignores gitignored declared paths while enforcing tracked declared paths."""
    sha1, sha2, _ = _init_git_repo_two_commits(tmp_path)
    if ignore_target == "gitignore":
        (tmp_path / ".gitignore").write_text(".agents/\n", encoding="utf-8")
    else:
        exclude_path = tmp_path / ".git" / "info" / "exclude"
        exclude_path.parent.mkdir(parents=True, exist_ok=True)
        exclude_path.write_text(".agents/\n", encoding="utf-8")

    flow_dir = _seed_multichapter_workspace(tmp_path, sha1=sha1, sha2=sha2)
    t01 = flow_dir / "chapters" / "ch01-tokens" / "tasks" / "t01-signer.md"
    t01.write_text(
        f"---\ntype: Task\nid: auth-refactor:ch01:t01\nstate: completed\ncommit: {sha1}\n"
        f"files: {declared_files}\n---\n\nBody.\n",
        encoding="utf-8",
    )

    payload = _run_sh_hook(STOP_HOOK_SCRIPT, "claude", {"cwd": str(tmp_path)})
    if expect_block:
        assert payload["decision"] == "block"
        assert expected_snippet is not None
        assert expected_snippet in payload["reason"]
        assert ".agents/bundles/knowledge/arch.md" not in payload["reason"]
    else:
        assert payload == {}


@pytest.mark.parametrize(
    "case_id",
    (
        "cherry-pick-patch-id",
        "rewritten-head-rebase",
        "checklist-patch-id-mismatch",
        "sha-tracking-advisory",
        "sha-tracking-off",
    ),
)
def test_stop_hook_sha_resilience_across_rewritten_history_and_modes(tmp_path: Path, case_id: str) -> None:
    """Verify stop-check handles patch-id equivalence, rebased HEAD, and sha_tracking modes without false positives."""
    sha1, sha2, git_env = _init_git_repo_two_commits(tmp_path)
    flow_dir = _seed_multichapter_workspace(tmp_path, sha1=sha1, sha2=sha2)

    if case_id == "cherry-pick-patch-id":
        subprocess.run(["git", "checkout", "-q", "-b", "side"], cwd=tmp_path, env=git_env, check=True)
        (tmp_path / "feature.py").write_text("FEATURE = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "feature.py"], cwd=tmp_path, env=git_env, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "feat: side"], cwd=tmp_path, env=git_env, check=True)
        src_sha = subprocess.run(
            ["git", "rev-parse", "--short=7", "HEAD"], cwd=tmp_path, capture_output=True, text=True, check=True
        ).stdout.strip()
        subprocess.run(["git", "checkout", "-q", "-"], cwd=tmp_path, env=git_env, check=True)
        subprocess.run(
            ["git", "cherry-pick", src_sha],
            cwd=tmp_path,
            env=git_env,
            capture_output=True,
            text=True,
            check=True,
        )
        rev_sha = subprocess.run(
            ["git", "rev-parse", "--short=7", "HEAD"], cwd=tmp_path, capture_output=True, text=True, check=True
        ).stdout.strip()
        (flow_dir / "chapters" / "ch01-tokens" / "spec.md").write_text(
            "---\ntype: Spec\nchapter_id: ch01-tokens\nstate: completed\n"
            f"last_reviewed_commit: {rev_sha}\n---\n\n"
            "## 5. Implementation Plan\n\n"
            f"- [x] [{src_sha}] [t01](tasks/t01-signer.md) — Signer slice\n",
            encoding="utf-8",
        )
        (flow_dir / "chapters" / "ch01-tokens" / "tasks" / "t01-signer.md").write_text(
            f"---\ntype: Task\nid: auth-refactor:ch01:t01\nstate: completed\ncommit: {src_sha}\n"
            "files: [feature.py]\n---\n\nBody.\n",
            encoding="utf-8",
        )
    elif case_id == "rewritten-head-rebase":
        subprocess.run(["git", "checkout", "-q", "--orphan", "rewritten"], cwd=tmp_path, env=git_env, check=True)
        (tmp_path / "app.py").write_text("VALUE = 3\n", encoding="utf-8")
        subprocess.run(["git", "add", "app.py"], cwd=tmp_path, env=git_env, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "feat: squashed"], cwd=tmp_path, env=git_env, check=True)
        rebased_sha = subprocess.run(
            ["git", "rev-parse", "--short=7", "HEAD"], cwd=tmp_path, capture_output=True, text=True, check=True
        ).stdout.strip()
        (flow_dir / "chapters" / "ch02-session" / "spec.md").write_text(
            "---\ntype: Spec\nchapter_id: ch02-session\nstate: active\nlast_reviewed_commit: null\n---\n\n"
            "## 5. Implementation Plan\n\n"
            f"- [x] [{rebased_sha}] [t01](tasks/t01-cookie.md) — Cookie slice\n"
            "- [ ] [t02](tasks/t02-middleware.md) — Middleware slice\n",
            encoding="utf-8",
        )
        (flow_dir / "chapters" / "ch02-session" / "tasks" / "t01-cookie.md").write_text(
            f"---\ntype: Task\nid: auth-refactor:ch02:t01\nstate: completed\ncommit: {rebased_sha}\n---\n\nBody.\n",
            encoding="utf-8",
        )
    elif case_id == "checklist-patch-id-mismatch":
        subprocess.run(["git", "checkout", "-q", "-b", "alt"], cwd=tmp_path, env=git_env, check=True)
        (tmp_path / "auth.py").write_text("TOKEN = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "auth.py"], cwd=tmp_path, env=git_env, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "feat: auth"], cwd=tmp_path, env=git_env, check=True)
        pre_sha = subprocess.run(
            ["git", "rev-parse", "--short=7", "HEAD"], cwd=tmp_path, capture_output=True, text=True, check=True
        ).stdout.strip()
        subprocess.run(["git", "checkout", "-q", "-"], cwd=tmp_path, env=git_env, check=True)
        subprocess.run(
            ["git", "cherry-pick", pre_sha],
            cwd=tmp_path,
            env=git_env,
            capture_output=True,
            text=True,
            check=True,
        )
        post_sha = subprocess.run(
            ["git", "rev-parse", "--short=7", "HEAD"], cwd=tmp_path, capture_output=True, text=True, check=True
        ).stdout.strip()
        (flow_dir / "chapters" / "ch01-tokens" / "spec.md").write_text(
            "---\ntype: Spec\nchapter_id: ch01-tokens\nstate: completed\n"
            f"last_reviewed_commit: {post_sha}\n---\n\n"
            "## 5. Implementation Plan\n\n"
            f"- [x] [{pre_sha}] [t01](tasks/t01-signer.md) — Signer slice\n",
            encoding="utf-8",
        )
        (flow_dir / "chapters" / "ch01-tokens" / "tasks" / "t01-signer.md").write_text(
            f"---\ntype: Task\nid: auth-refactor:ch01:t01\nstate: completed\ncommit: {post_sha}\n"
            "files: [auth.py]\n---\n\nBody.\n",
            encoding="utf-8",
        )
    else:
        mode = "advisory" if case_id == "sha-tracking-advisory" else "off"
        (tmp_path / ".agents" / "setup-state.json").write_text(
            json.dumps(
                {
                    "setup_status": "complete",
                    "bundle_root": ".agents/bundles",
                    "okf_version": "0.2",
                    "workflow_preferences": {"sha_tracking": mode},
                }
            ),
            encoding="utf-8",
        )
        (flow_dir / "chapters" / "ch01-tokens" / "spec.md").write_text(
            "---\ntype: Spec\nchapter_id: ch01-tokens\nstate: completed\n"
            f"last_reviewed_commit: {sha1}\n---\n\n"
            "## 5. Implementation Plan\n\n"
            f"- [x] [{sha1}] [t01](tasks/t01-signer.md) — Signer slice\n",
            encoding="utf-8",
        )
        untouched_decl = "files: [src/nonexistent.py]\n" if mode == "off" else ""
        (flow_dir / "chapters" / "ch01-tokens" / "tasks" / "t01-signer.md").write_text(
            f"---\ntype: Task\nid: auth-refactor:ch01:t01\nstate: completed\ncommit: {sha2}\n"
            f"{untouched_decl}---\n\nBody.\n",
            encoding="utf-8",
        )

    assert _run_sh_hook(STOP_HOOK_SCRIPT, "claude", {"cwd": str(tmp_path)}) == {}


@pytest.mark.parametrize(
    "case_id",
    (
        "env-off",
        "env-advisory",
        "setup-stop-gate-off",
        "setup-stop-gate-advisory",
        "spec-gate-advisory",
        "spec-gate-off",
        "root-state-paused",
        "root-paused-flag",
        "root-handoff-flag",
        "chapter-paused",
    ),
)
def test_stop_hook_bypass_and_pause_states_allow_clean_exit(tmp_path: Path, case_id: str) -> None:
    """Verify explicit bypass flags and paused/handoff states allow clean Stop without blocking."""
    flow_dir = _seed_multichapter_workspace(tmp_path)
    _mark_ch02_all_tasks_completed_without_closing(flow_dir)
    extra_env: dict[str, str] | None = None

    if case_id == "env-off":
        extra_env = {"FLOW_STOP_CHECK": "off"}
    elif case_id == "env-advisory":
        extra_env = {"FLOW_STOP_CHECK": "advisory"}
    elif case_id in ("setup-stop-gate-off", "setup-stop-gate-advisory"):
        gate_val = "off" if case_id == "setup-stop-gate-off" else "advisory"
        (tmp_path / ".agents" / "setup-state.json").write_text(
            json.dumps(
                {
                    "setup_status": "complete",
                    "bundle_root": ".agents/bundles",
                    "okf_version": "0.2",
                    "stop_check": gate_val,
                }
            ),
            encoding="utf-8",
        )
    elif case_id in ("spec-gate-advisory", "spec-gate-off"):
        gate_val = "advisory" if case_id == "spec-gate-advisory" else "off"
        root_spec = flow_dir / "spec.md"
        root_spec.write_text(
            root_spec.read_text(encoding="utf-8").replace("state: active", f"state: active\nstop_check: {gate_val}"),
            encoding="utf-8",
        )
    elif case_id == "root-state-paused":
        root_spec = flow_dir / "spec.md"
        root_spec.write_text(
            root_spec.read_text(encoding="utf-8").replace("state: active", "state: paused"),
            encoding="utf-8",
        )
    elif case_id == "root-paused-flag":
        root_spec = flow_dir / "spec.md"
        root_spec.write_text(
            root_spec.read_text(encoding="utf-8").replace("state: active", "state: active\npaused: true"),
            encoding="utf-8",
        )
    elif case_id == "root-handoff-flag":
        root_spec = flow_dir / "spec.md"
        root_spec.write_text(
            root_spec.read_text(encoding="utf-8").replace("state: active", "state: active\nhandoff: true"),
            encoding="utf-8",
        )
    elif case_id == "chapter-paused":
        ch2_spec = flow_dir / "chapters" / "ch02-session" / "spec.md"
        ch2_spec.write_text(
            ch2_spec.read_text(encoding="utf-8").replace("state: active", "state: paused"),
            encoding="utf-8",
        )

    assert _run_sh_hook(STOP_HOOK_SCRIPT, "claude", {"cwd": str(tmp_path)}, extra_env=extra_env) == {}


def test_stop_hook_subagent_lease_and_live_telemetry_downgrade(tmp_path: Path) -> None:
    """Verify live subagent leases and foreign active turns downgrade coordinator Stop until released."""
    flow_dir = _seed_multichapter_workspace(tmp_path)
    _mark_ch02_all_tasks_completed_without_closing(flow_dir)
    runtime_dir = tmp_path / "runtime"
    env = {"FLOW_RUNTIME_DIR": str(runtime_dir), "FLOW_CONFIG_DIR": str(tmp_path / "cfg")}

    _run_sh_hook(
        HOOK_SCRIPT,
        "agy",
        {
            "workspacePaths": [str(tmp_path)],
            "parentConversationId": "coord-1",
            "conversationId": "sub-1",
        },
        extra_env=env,
    )
    lease_files = list(runtime_dir.glob("*/subagents/sub-1.lease"))
    assert len(lease_files) == 1
    lease_lines = lease_files[0].read_text(encoding="utf-8").splitlines()
    assert len(lease_lines) == 2
    assert lease_lines[0].isdigit()
    lease_meta = json.loads(lease_lines[1])
    assert lease_meta["v"] == 1
    assert lease_meta["harness"] == "agy"
    assert lease_meta["conversation_id"] == "sub-1"
    assert lease_meta["parent_conversation_id"] == "coord-1"
    assert lease_meta["workspace"] == tmp_path.as_posix()
    assert lease_meta["worktree"] == tmp_path.as_posix()
    assert lease_meta["role"] == "flow-subagent"
    assert lease_meta["task_ids"] == []
    assert (
        _run_sh_hook(
            STOP_HOOK_SCRIPT,
            "agy",
            {"workspacePaths": [str(tmp_path)], "conversationId": "coord-1"},
            extra_env=env,
        )
        == {}
    )

    _run_sh_hook(
        STOP_HOOK_SCRIPT,
        "agy",
        {
            "workspacePaths": [str(tmp_path)],
            "parentConversationId": "coord-1",
            "conversationId": "sub-1",
        },
        extra_env=env,
    )
    resumed = _run_sh_hook(
        STOP_HOOK_SCRIPT,
        "agy",
        {"workspacePaths": [str(tmp_path)], "conversationId": "coord-1"},
        extra_env=env,
    )
    assert resumed["decision"] == "continue"
    assert "all 2 task(s) are done" in resumed["reason"]

    runtime_live_state = lease_files[0].parent.parent / "studio-live-state.json"
    runtime_live_state.write_text(
        json.dumps({"v": 1, "activeTurn": True, "conversationId": "sub-rt"}),
        encoding="utf-8",
    )
    assert (
        _run_sh_hook(
            STOP_HOOK_SCRIPT,
            "agy",
            {"workspacePaths": [str(tmp_path)], "conversationId": "coord-1"},
            extra_env=env,
        )
        == {}
    )
    runtime_live_state.unlink()

    live_state = tmp_path / ".agents" / "studio-live-state.json"
    live_state.write_text(
        json.dumps({"activeTurn": True, "conversationId": "sub-2"}),
        encoding="utf-8",
    )
    assert (
        _run_sh_hook(
            STOP_HOOK_SCRIPT,
            "agy",
            {"workspacePaths": [str(tmp_path)], "conversationId": "coord-1"},
            extra_env=env,
        )
        == {}
    )
    self_turn = _run_sh_hook(
        STOP_HOOK_SCRIPT,
        "agy",
        {"workspacePaths": [str(tmp_path)], "conversationId": "sub-2"},
        extra_env=env,
    )
    assert self_turn["decision"] == "continue"


def test_flow_chapter_pipeline_lease_writes_v1_two_line_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify flow_common and flow-chapter-pipeline write a two-line v1 .lease file."""
    flow_common = importlib.import_module("workflows.flow_common")
    acquire_runtime_lease = flow_common.acquire_runtime_lease
    release_runtime_lease = flow_common.release_runtime_lease

    wf_source = (REPO_ROOT / "workflows" / "flow-chapter-pipeline" / "workflow.py").read_text(encoding="utf-8")
    assert "acquire_runtime_lease" in wf_source
    assert "release_runtime_lease" in wf_source

    runtime_dir = tmp_path / "rt"
    monkeypatch.setenv("FLOW_RUNTIME_DIR", str(runtime_dir))
    monkeypatch.chdir(tmp_path)

    lease = acquire_runtime_lease(
        tmp_path,
        flow_id="payments-v2",
        chapter_id="ch02-webhooks",
        task_ids=["t01", "t02"],
    )
    assert lease is not None
    try:
        lines = lease.path.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2
        assert lines[0].isdigit()
        meta = json.loads(lines[1])
        assert meta["v"] == 1
        assert meta["harness"] == "agy"
        assert meta["role"] == "flow-subagent"
        assert meta["flow_id"] == "payments-v2"
        assert meta["chapter_id"] == "ch02-webhooks"
        assert meta["task_ids"] == ["t01", "t02"]
        assert meta["workspace"] == tmp_path.as_posix()
        assert meta["worktree"] == tmp_path.as_posix()
        assert meta["holder"] == lease.holder
    finally:
        release_runtime_lease(lease)
    assert not lease.path.exists()
