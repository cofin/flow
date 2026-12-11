"""Tests for `flow agents sync` native pointer subagents."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tools.validate import REPO_ROOT

NODE_BIN = shutil.which("node")
FLOW_BIN = REPO_ROOT / "bin" / "flow.mjs"

pytestmark = pytest.mark.skipif(NODE_BIN is None, reason="node binary required")

REVIEWER = """---
name: api-reviewer
description: "Review API changes for contract drift."
model: inherit
readonly: true
tools:
  - read_file
  - grep_search
---

# Role & Identity
"""

SPECIALIST = """---
name: api-specialist
description: >-
  Implement API changes
  with tests.
tools:
  - read_file
  - edit_file
  - run_command
---

# Role & Identity
"""


def _sync(root: Path, *args: str) -> Any:
    assert NODE_BIN is not None
    proc = subprocess.run(
        [NODE_BIN, str(FLOW_BIN), "agents", "sync", *args, "--root", str(root), "--json"],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(proc.stdout)


def _workspace(root: Path) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    agents = root / ".agents" / "agents"
    agents.mkdir(parents=True)
    (agents / "api-reviewer.md").write_text(REVIEWER, encoding="utf-8")
    (agents / "api-specialist.md").write_text(SPECIALIST, encoding="utf-8")
    (agents / "flow-model-light.md").write_text("---\nname: flow-model-light\ndescription: x\n---\n", encoding="utf-8")
    return agents


def test_agents_sync_writes_pointer_mirrors_per_harness(tmp_path: Path) -> None:
    _workspace(tmp_path)
    result = _sync(tmp_path, "--harness", "all")

    assert result["harnesses"] == ["claude", "codex", "cursor", "vscode"]
    assert sorted(result["created"]) == [
        ".claude/agents/api-reviewer.md",
        ".claude/agents/api-specialist.md",
        ".codex/agents/api-reviewer.toml",
        ".codex/agents/api-specialist.toml",
        ".cursor/agents/api-reviewer.md",
        ".cursor/agents/api-specialist.md",
    ]
    assert not (tmp_path / ".github" / "agents").exists()

    claude = (tmp_path / ".claude" / "agents" / "api-reviewer.md").read_text(encoding="utf-8")
    assert claude.startswith('---\nname: api-reviewer\ndescription: "Review API changes for contract drift."\n')
    assert "disallowedTools:\n  - Agent\n  - Write\n  - Edit\n" in claude
    assert claude.endswith("Read `.agents/agents/api-reviewer.md` and follow it.\n")
    specialist = (tmp_path / ".claude" / "agents" / "api-specialist.md").read_text(encoding="utf-8")
    assert 'description: "Implement API changes with tests."' in specialist
    assert "tools" not in specialist

    codex = (tmp_path / ".codex" / "agents" / "api-reviewer.toml").read_text(encoding="utf-8")
    assert 'name = "api-reviewer"' in codex
    assert 'sandbox_mode = "read-only"' in codex
    assert 'developer_instructions = "Read `.agents/agents/api-reviewer.md` and follow it."' in codex
    assert "sandbox_mode" not in (tmp_path / ".codex" / "agents" / "api-specialist.toml").read_text(encoding="utf-8")

    assert "readonly: true" in (tmp_path / ".cursor" / "agents" / "api-reviewer.md").read_text(encoding="utf-8")
    assert "readonly" not in (tmp_path / ".cursor" / "agents" / "api-specialist.md").read_text(encoding="utf-8")

    exclude = (tmp_path / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert ".claude/agents/api-reviewer.md" in exclude
    assert ".codex/agents/api-specialist.toml" in exclude

    again = _sync(tmp_path, "--harness", "all")
    assert again["changed"] is False
    assert (again["created"], again["updated"], again["removed"]) == ([], [], [])


def test_agents_sync_vscode_only_writes_agent_md_with_read_tools(tmp_path: Path) -> None:
    _workspace(tmp_path)
    result = _sync(tmp_path, "--harness", "vscode")
    assert sorted(result["created"]) == [
        ".github/agents/api-reviewer.agent.md",
        ".github/agents/api-specialist.agent.md",
    ]
    reviewer = (tmp_path / ".github" / "agents" / "api-reviewer.agent.md").read_text(encoding="utf-8")
    assert 'tools: ["read", "search"]' in reviewer

    claude = _sync(tmp_path, "--harness", "claude,vscode")
    assert sorted(claude["removed"]) == [
        ".github/agents/api-reviewer.agent.md",
        ".github/agents/api-specialist.agent.md",
    ]
    assert (tmp_path / ".claude" / "agents" / "api-reviewer.md").exists()


def test_agents_sync_keeps_hand_written_files_and_removes_orphans(tmp_path: Path) -> None:
    agents = _workspace(tmp_path)
    claude_dir = tmp_path / ".claude" / "agents"
    claude_dir.mkdir(parents=True)
    hand = claude_dir / "api-specialist.md"
    hand.write_text("---\nname: api-specialist\ndescription: mine\n---\n\nCustom.\n", encoding="utf-8")
    (claude_dir / "other.md").write_text("---\nname: other\ndescription: mine\n---\n", encoding="utf-8")

    first = _sync(tmp_path)
    assert first["harnesses"] == ["claude"]
    assert first["conflicts"] == [
        {"path": ".claude/agents/api-specialist.md", "reason": "hand-written file; not overwritten"}
    ]
    assert hand.read_text(encoding="utf-8").endswith("Custom.\n")

    dry = _sync(tmp_path, "--harness", "codex", "--dry-run")
    assert sorted(dry["created"]) == [".codex/agents/api-reviewer.toml", ".codex/agents/api-specialist.toml"]
    assert not (tmp_path / ".codex").exists()

    (agents / "api-reviewer.md").unlink()
    removed = _sync(tmp_path, "--harness", "codex")
    assert removed["removed"] == [".claude/agents/api-reviewer.md"]
    assert (claude_dir / "other.md").exists()
    assert hand.exists()
    assert ".claude/agents/api-reviewer.md" not in (tmp_path / ".git" / "info" / "exclude").read_text(encoding="utf-8")


def test_agents_sync_keeps_files_that_only_quote_the_marker(tmp_path: Path) -> None:
    _workspace(tmp_path)
    claude_dir = tmp_path / ".claude" / "agents"
    claude_dir.mkdir(parents=True)
    quoted = "<!-- Generated by `flow agents sync` from .agents/agents/gone.md; edit the source and rerun it. -->"
    mine = claude_dir / "mine.md"
    mine.write_text(f"---\nname: mine\ndescription: mine\n---\n\nMirrors look like:\n\n{quoted}\n", encoding="utf-8")
    readme = claude_dir / "README.md"
    readme.write_text(f"# Agents\n\n{quoted}\n", encoding="utf-8")

    result = _sync(tmp_path, "--harness", "claude")

    assert result["removed"] == []
    assert mine.exists()
    assert readme.exists()


def test_agents_sync_removes_vscode_mirror_once_claude_mirror_exists(tmp_path: Path) -> None:
    _workspace(tmp_path)
    _sync(tmp_path, "--harness", "vscode")

    result = _sync(tmp_path, "--harness", "claude")

    assert sorted(result["removed"]) == [
        ".github/agents/api-reviewer.agent.md",
        ".github/agents/api-specialist.agent.md",
    ]
    assert (tmp_path / ".claude" / "agents" / "api-reviewer.md").exists()


def test_agents_sync_rejects_unknown_harness(tmp_path: Path) -> None:
    _workspace(tmp_path)
    assert NODE_BIN is not None
    proc = subprocess.run(
        [NODE_BIN, str(FLOW_BIN), "agents", "sync", "--harness", "emacs", "--root", str(tmp_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 1
    assert "Unknown --harness 'emacs'" in proc.stderr
