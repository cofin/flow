"""Tests for 6-harness skill trigger formatting and zero fake `/flow:<verb>` prompt regressions."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from tools.validate import REPO_ROOT

HARNESS_SKILLS_MJS = REPO_ROOT / "sidecars" / "studio" / "core" / "harness-skills.mjs"
FAKE_FLOW_COMMAND_RE = re.compile(
    r"(?<![A-Za-z0-9_-])/flow:(setup|prd|spec|plan|revise|refine|research|task|implement|status|dispatch|delegate|coordinate|learn|refresh|sync|docs|review|simplify|finish|archive|cleanup|revert|validate)\b"
)


def _registered_skill_names() -> set[str]:
    skills_dir = REPO_ROOT / "skills"
    return {p.parent.name for p in skills_dir.glob("*/SKILL.md")}


def test_harness_skill_triggers_across_all_six_harnesses() -> None:
    """Verify explicit trigger sigils and namespacing for Antigravity, Cursor, Claude, VS Code, Codex, and OpenCode."""
    registered = sorted(_registered_skill_names())
    script = f"""
import {{
  FLOW_SKILLS,
  FLOW_OPERATIONS,
  formatHarnessSkillTrigger,
  formatFlowOperationPrompt,
  adaptPromptForHarness,
}} from {json.dumps(HARNESS_SKILLS_MJS.as_uri())};

const triggers = {{
  agy: formatHarnessSkillTrigger("agy", "flow-planning"),
  cursor: formatHarnessSkillTrigger("cursor", "flow-planning"),
  claude: formatHarnessSkillTrigger("claude", "flow-planning"),
  vscode: formatHarnessSkillTrigger("copilot", "flow-planning"),
  codex: formatHarnessSkillTrigger("codex", "flow-planning"),
  opencode: formatHarnessSkillTrigger("opencode", "flow-planning"),
}};

const adapted = {{
  agy: adaptPromptForHarness("Use the flow-execution skill to implement auth-flow ch01.", "agy"),
  cursor: adaptPromptForHarness("Use the flow-execution skill to implement auth-flow ch01.", "cursor"),
  claude: adaptPromptForHarness("Use the flow-execution skill to implement auth-flow ch01.", "claude"),
  vscode: adaptPromptForHarness("Use the flow-execution skill to implement auth-flow ch01.", "copilot"),
  codex: adaptPromptForHarness("Use the flow-execution skill to implement auth-flow ch01.", "codex"),
  opencode: adaptPromptForHarness("Use the flow-execution skill to implement auth-flow ch01.", "opencode"),
  legacyCodex: adaptPromptForHarness("/flow:revise auth-flow", "codex"),
}};

const ops = Object.fromEntries(
  Object.keys(FLOW_OPERATIONS).map((k) => [k, formatFlowOperationPrompt(k, {{ harness: "claude", target: "demo" }})])
);

process.stdout.write(JSON.stringify({{ skills: FLOW_SKILLS, triggers, adapted, ops }}));
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    data = json.loads(proc.stdout)

    assert set(data["skills"]) == set(registered)
    assert data["triggers"] == {
        "agy": "/flow-planning",
        "cursor": "/flow-planning",
        "claude": "/flow:flow-planning",
        "vscode": "/flow:flow-planning",
        "codex": "$flow:flow-planning",
        "opencode": "flow-planning",
    }
    assert data["adapted"]["agy"].startswith("/flow-execution ")
    assert data["adapted"]["cursor"].startswith("/flow-execution ")
    assert data["adapted"]["claude"].startswith("/flow:flow-execution ")
    assert data["adapted"]["vscode"].startswith("/flow:flow-execution ")
    assert data["adapted"]["codex"].startswith("$flow:flow-execution ")
    assert data["adapted"]["opencode"].startswith("Use the flow-execution skill to ")
    assert data["adapted"]["legacyCodex"].startswith("$flow:flow-planning ")

    for prompt in data["ops"].values():
        assert FAKE_FLOW_COMMAND_RE.search(prompt) is None


def test_runtime_code_and_manifests_emit_zero_fake_flow_colon_commands() -> None:
    """Ensure hooks, Studio UI, OpenCode plugin, and VS Code extension emit zero fake `/flow:<verb>` commands."""
    targets: list[Path] = [
        REPO_ROOT / "plugin.json",
        REPO_ROOT / "hooks" / "session-start.sh",
        REPO_ROOT / "hooks" / "session-start.ps1",
        REPO_ROOT / ".opencode" / "plugins" / "flow.js",
        REPO_ROOT / "vscode-extension" / "package.json",
        REPO_ROOT / "vscode-extension" / "src" / "extension.mjs",
        REPO_ROOT / "sidecars" / "studio" / "web" / "app.js",
        REPO_ROOT / "sidecars" / "studio" / "snapshot.mjs",
        REPO_ROOT / "sidecars" / "studio" / "activity-monitor.mjs",
        REPO_ROOT / "sidecars" / "studio" / "spec" / "spec-engine.mjs",
        REPO_ROOT / "sidecars" / "studio" / "spec" / "workspace-sync.mjs",
        REPO_ROOT / "sidecars" / "studio" / "spec" / "feedback.mjs",
    ]
    offenders: list[str] = []
    for path in targets:
        text = path.read_text(encoding="utf-8")
        for line_no, line in enumerate(text.splitlines(), start=1):
            match = FAKE_FLOW_COMMAND_RE.search(line)
            if match:
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{line_no}: {match.group(0)}")
    assert offenders == []
