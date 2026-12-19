"""Portable Copilot plugin discovery and native tool decision tests."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tools.validate import REPO_ROOT

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node is required to build the Copilot package")


def test_generated_copilot_package(tmp_path: Path) -> None:
    """Launch the packaged MCP server and verify namespace, tool restrictions and relative links."""
    assert NODE
    root = tmp_path / "flow package"
    subprocess.run([NODE, str(REPO_ROOT / "tools/scripts/build-copilot.mjs"), str(root)], check=True)
    manifest = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["$schema"] == "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
    assert manifest["version"] == json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))["version"]
    agents = root / "com.github.copilot/agents"
    assert {a.name for a in agents.glob("*.agent.md")} == {
        a.stem + ".agent.md" for a in (REPO_ROOT / "agents").glob("*.md")
    }
    assert 'tools: ["read","search","web"]' in (agents / "researcher.agent.md").read_text(encoding="utf-8")
    assert "../../templates/agent/executor-schema-card.md" in (agents / "executor.agent.md").read_text(encoding="utf-8")
    assert list((root / "skills").rglob("SKILL.md")) == [root / "skills/flow/SKILL.md"]
    for guide in (REPO_ROOT / "skills/flow/guides").rglob("*.md"):
        assert (root / guide.relative_to(REPO_ROOT)).read_bytes() == guide.read_bytes()
    mcp = json.loads((root / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]["studio"]
    assert mcp["type"] == "stdio"
    assert "FLOW_STUDIO_SIDECAR" not in mcp.get("env", {})
    server = mcp["args"][0].replace("${PLUGIN_ROOT}", str(root))
    proc = subprocess.run(
        [NODE, server],
        input='{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n',
        cwd=tmp_path,
        capture_output=True,
        check=True,
        text=True,
        timeout=15,
    )
    assert "flow_status" in {tool["name"] for tool in json.loads(proc.stdout)["result"]["tools"]}


def test_native_copilot_hook_decisions(tmp_path: Path) -> None:
    """Use native camelCase input and preserve the host's default permission flow for a safe command."""
    assert NODE
    root = tmp_path / "flow package"
    subprocess.run([NODE, str(REPO_ROOT / "tools/scripts/build-copilot.mjs"), str(root)], check=True)
    hooks = json.loads((root / "com.github.copilot/hooks/hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert set(hooks) == {"sessionStart", "userPromptSubmitted", "preToolUse", "postToolUse", "agentStop"}
    assert hooks["preToolUse"][0]["command"] == 'node "${PLUGIN_ROOT}/hooks/copilot.mjs" preToolUse'
    env = {**os.environ, "FLOW_CONFIG_DIR": str(tmp_path / "cfg"), "PLUGIN_ROOT": str(root)}

    def guard(command: str) -> dict[str, str]:
        assert NODE
        return json.loads(
            subprocess.check_output(
                [NODE, str(root / "hooks/copilot.mjs"), "preToolUse"],
                input=json.dumps({"cwd": str(tmp_path), "toolName": "bash", "toolArgs": {"command": command}}),
                env=env,
                cwd=tmp_path,
                text=True,
                timeout=15,
            )
        )

    assert guard("git status") == {}
    assert guard("git tag v1")["permissionDecision"] == "deny"
    assert guard("git reset --hard")["permissionDecision"] == "ask"
    if os.name != "nt":
        result = subprocess.check_output(
            ["sh", "-c", hooks["sessionStart"][0]["bash"]],
            input=json.dumps({"cwd": str(tmp_path), "sessionId": "test"}),
            env=env,
            cwd=tmp_path,
            text=True,
            timeout=15,
        )
        assert "Flow" in json.loads(result)["additionalContext"]
