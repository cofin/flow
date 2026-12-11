"""Validate multi-harness manifests, hooks, subagents, skills, workflows, and OKF v0.3 bundles."""

from __future__ import annotations

import argparse
import ast
import fnmatch
import importlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import tomllib
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from tools.prose import ProseLinter, validate_prose
else:

    def _load_prose_module() -> ModuleType:
        """Load ``tools.prose`` whether run as a module or as a standalone script."""
        try:
            return importlib.import_module("tools.prose")
        except ModuleNotFoundError:
            prose_path = Path(__file__).resolve().with_name("prose.py")
            spec = importlib.util.spec_from_file_location("tools.prose", prose_path)
            if spec is None or spec.loader is None:
                raise
            module = importlib.util.module_from_spec(spec)
            sys.modules["tools.prose"] = module
            spec.loader.exec_module(module)
            return module

    _prose_module = _load_prose_module()
    ProseLinter = _prose_module.ProseLinter
    validate_prose = _prose_module.validate_prose

__all__ = (
    "ALLOWED_TOP_LEVEL_ENTRIES",
    "COMPACT_TASK_HEADINGS",
    "EXPECTED_AGENTS",
    "EXPECTED_SKILLS",
    "MAX_EXECUTOR_SCHEMA_CARD_LINES",
    "MAX_PLAN_SCHEMA_CARD_LINES",
    "MAX_SKILL_FILE_BYTES",
    "MAX_SKILL_DESCRIPTION_CHARS",
    "MAX_TRUTH_BLOCK_LINES",
    "PLANNING_QUALITY_VALUES",
    "ProseLinter",
    "READONLY_AGENTS",
    "REPO_ROOT",
    "REQUIRED_SPEC_HEADINGS",
    "REQUIRED_TASK_HEADINGS",
    "is_link_or_junction",
    "main",
    "validate_agents",
    "validate_anti_sprawl",
    "validate_content_hygiene",
    "validate_hooks",
    "validate_lockfile",
    "validate_manifests",
    "validate_markdown_links",
    "validate_okf_bundle",
    "validate_prose",
    "validate_repository",
    "validate_schema_cards",
    "validate_skills",
    "validate_workflows",
)


def is_link_or_junction(target: Path) -> bool:
    """Return True when ``target`` is a POSIX symlink or Windows symlink/NTFS junction."""
    if target.is_symlink():
        return True
    try:
        st = target.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    reparse_attr = getattr(st, "st_reparse_point", 0)
    if reparse_attr:
        return True
    if sys.platform == "win32" and target.exists():
        try:
            return os.path.realpath(target) != os.path.abspath(target)
        except OSError:
            return False
    return False


REPO_ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = REPO_ROOT / "skills"
AGENTS_DIR = REPO_ROOT / "agents"
CODEX_AGENTS_DIR = REPO_ROOT / ".codex" / "agents"

MAX_SKILL_FILE_BYTES = 24000
MAX_SKILL_DESCRIPTION_CHARS = 500
MAX_TRUTH_BLOCK_LINES = 40
MAX_PLAN_SCHEMA_CARD_LINES = 120
MAX_EXECUTOR_SCHEMA_CARD_LINES = 95
MAX_CATALOG_OVERVIEW_BYTES = 120832
SKILL_DESCRIPTION_PREFIX = "Use when"
FORBIDDEN_SKILL_DESCRIPTION_TERMS = (
    "Auto-activate",
    "Produces",
    "Expert knowledge",
    "Comprehensive",
)

OKF_DOCUMENT_STATUSES: frozenset[str] = frozenset({"draft", "stable", "deprecated"})
PLANNING_QUALITY_VALUES: frozenset[str] = frozenset({"standard", "degraded"})
OPEN_TASK_STATES: frozenset[str] = frozenset({"pending", "open", "in_progress", "blocked"})
DEFERRED_STATES: frozenset[str] = frozenset({"deferred", "skipped"})
KNOWN_CLAIM_HARNESSES: frozenset[str] = frozenset({"agy", "claude", "codex", "cursor", "opencode", "vscode", "cli"})
FORBIDDEN_WORKFLOW_AGENT_TYPES: frozenset[str] = frozenset(
    {
        "code-reviewer",
        "executor",
        "plan-generator",
        "prd-orchestrator",
        "quality-reviewer",
        "researcher",
    }
)
FORBIDDEN_TAG_STATE_WORDS: frozenset[str] = frozenset(
    {
        "active",
        "archived",
        "blocked",
        "closed",
        "completed",
        "deferred",
        "deprecated",
        "draft",
        "in-progress",
        "in_progress",
        "open",
        "pending",
        "planned",
        "skipped",
        "stable",
    }
)

REQUIRED_SPEC_HEADINGS: tuple[str, ...] = (
    "## 1. Specification, Context & Provenance",
    "## 2. Requirements, Concrete Contracts & Architecture",
    "## 3. Documentation & OKF Knowledge Plan",
    "## 4. Requirement-to-Task Traceability Matrix",
    "## 5. Implementation Plan",
    "## 6. Current State & Remaining Plan Snapshot",
)

REQUIRED_TASK_HEADINGS: tuple[str, ...] = (
    "## Objective & Scope Boundary",
    "## Bounded Read Manifest",
    "## Symbol & Signature Contracts",
    "## Edge Cases & Error Semantics",
    "## Public-Seam Test Blueprint",
    "## Verification",
    "## Acceptance Criteria",
    "## Notes & Discoveries",
)

COMPACT_TASK_HEADINGS: tuple[str, ...] = (
    "## Objective & Scope Boundary",
    "## Bounded Read Manifest",
    "## Contracts & Edge Cases",
    "## Test Matrix",
    "## Verification",
    "## Acceptance Criteria",
)

SCHEMA_CARD_REQUIRED_KEYS: tuple[str, ...] = (
    "type",
    "status",
    "state",
    "planning_quality",
    "planning_degraded_reason",
    "worksheet_format",
    "read_set",
    "estimated_loc",
    "sources",
    "tags",
)

EXPECTED_SKILLS: frozenset[str] = frozenset(
    {
        "debloat",
        "flow",
        "flow-completion",
        "flow-dispatch",
        "flow-docs",
        "flow-execution",
        "flow-learn",
        "flow-planning",
        "flow-setup",
        "multi-harness-plugins",
        "okf",
    }
)

EXPECTED_AGENTS: frozenset[str] = frozenset(
    {
        "code-reviewer",
        "executor",
        "plan-generator",
        "prd-orchestrator",
        "quality-reviewer",
        "researcher",
    }
)

READONLY_AGENTS: frozenset[str] = frozenset(
    {
        "code-reviewer",
        "quality-reviewer",
        "researcher",
    }
)

REQUIRED_AGENT_H1_HEADINGS: tuple[str, ...] = (
    "# Role & Identity",
    "# Responsibilities",
    "# Verification & Constraints",
    "# Output Contract",
)

REQUIRED_READONLY_DISALLOWED_TOOLS: frozenset[str] = frozenset(
    {
        "Agent",
        "Edit",
        "MultiEdit",
        "NotebookEdit",
        "Write",
    }
)

ALLOWED_ANTIGRAVITY_PLUGIN_KEYS: frozenset[str] = frozenset(
    {
        "$schema",
        "author",
        "description",
        "disabled",
        "displayName",
        "extensions",
        "homepage",
        "keywords",
        "license",
        "logo",
        "mcpServers",
        "name",
        "repository",
        "rules",
        "sidecars",
        "skills",
        "subagents",
        "suggestedPrompts",
        "version",
    }
)

ALLOWED_SIDECAR_SANDBOX_BOOL_KEYS: frozenset[str] = frozenset(
    {
        "disable_sandbox",
        "allow_unrestricted_network",
        "allow_unrestricted_rpcs",
    }
)

ALLOWED_SIDECAR_SANDBOX_LIST_KEYS: frozenset[str] = frozenset(
    {
        "read_only_paths",
        "read_write_paths",
        "allowed_http_hosts",
        "allowed_rpcs",
    }
)

ALLOWED_TOP_LEVEL_ENTRIES: frozenset[str] = frozenset(
    {
        ".agents",
        ".claude",
        ".claude-plugin",
        ".codex",
        ".codex-plugin",
        ".cursor-plugin",
        ".gemini",
        ".git",
        ".gitattributes",
        ".github",
        ".gitignore",
        ".markdownlint.json",
        ".mypy_cache",
        ".npmrc",
        ".opencode",
        ".pytest_cache",
        ".python-version",
        ".ruff_cache",
        ".venv",
        ".vscode",
        "CHANGELOG.md",
        "CONTRIBUTING.md",
        "LICENSE",
        "Makefile",
        "README.md",
        "agents",
        "assets",
        "bin",
        "dist",
        "hooks",
        "hooks.json",
        "mcp_config.json",
        "mods",
        "package.json",
        "plugin.json",
        "pyproject.toml",
        "rules",
        "sidecars",
        "skills",
        "templates",
        "tests",
        "tools",
        "uv.lock",
        "uv.toml",
        "vscode-extension",
        "workflows",
    }
)

PUBLIC_LOCK_SOURCE_HOSTS: frozenset[str] = frozenset({"pypi.org", "files.pythonhosted.org"})
_LOCK_URL_PATTERN = re.compile(r'https?://[^"\s]+')
_LINK_PATTERN = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_FENCED_BLOCK_PATTERN = re.compile(r"```.*?```|~~~.*?~~~|`[^`\n]+`", re.DOTALL)
_MULTILINE_FENCE_PATTERN = re.compile(r"^[ \t]*(?:```|~~~).*?^[ \t]*(?:```|~~~)[^\n]*$", re.MULTILINE | re.DOTALL)
_PYTHON_FENCE_PATTERN = re.compile(r"^[ \t]*```python[ \t]*\n(.*?)^[ \t]*```[ \t]*$", re.MULTILINE | re.DOTALL)
_FOOTNOTE_REF_PATTERN = re.compile(r"\[\^([^\]\s]+)\]")
_OPENING_FENCE_PATTERN = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_CLOSING_FENCE_PATTERN = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")
_INLINE_CODE_PATTERN = re.compile(r"`[^`]*`")
_URI_SCHEME_PATTERN = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_OKF_OPEN_SPEC_STATES = frozenset({"draft", "planned", "active", "in_progress", "pending", "paused", "blocked"})
_TRUTH_START_PATTERN = re.compile(r"<!--\s*truth:\s*start\s*-->")
_TRUTH_END_PATTERN = re.compile(r"<!--\s*truth:\s*end\s*-->")
_BODY_HR_PATTERN = re.compile(r"^[ \t]*---[ \t]*$", re.MULTILINE)
_ISO_UTC_OFFSET_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})$")
_ISO_DATE_ONLY_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CATALOG_SCOPE_SHORTHAND_PATTERN = re.compile(r"^(?:kb|entryGroup)\.[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+\.[@a-zA-Z0-9_-]+$")
_CATALOG_SCOPE_CANONICAL_PATTERN = re.compile(
    r"^projects/[a-zA-Z0-9_-]+/locations/[a-zA-Z0-9_-]+/entryGroups/[@a-zA-Z0-9_-]+$"
)
_HISTORY_HEADING_PATTERN = re.compile(
    r"^[ \t]*#+[ \t]*(?:revision history|change history|changelog|decision history)(?:[ \t:]|$)",
    re.IGNORECASE | re.MULTILINE,
)
_STRUCK_CHECKLIST_PATTERN = re.compile(r"^[ \t]*-[ \t]*\[[^\]]*\][ \t]*~~", re.MULTILINE)
_TAG_SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_CHAPTER_DIR_PATTERN = re.compile(r"^ch\d{2}-[a-z0-9-]+$")
_HEX_SHA_PATTERN = re.compile(r"^[0-9a-fA-F]{7,40}$")
_CHECKLIST_LINE_PATTERN = re.compile(r"^[ \t]*-[ \t]*\[([ xX~!>-])\][ \t]*(.+)$", re.MULTILINE)
_CHECKLIST_SHA_PATTERN = re.compile(r"^\[([0-9a-fA-F]{7,40})\]")


def validate_repository(repo_root: Path = REPO_ROOT) -> list[str]:
    """Run all structural and multi-harness validation checks against ``repo_root``."""
    errors: list[str] = []
    errors.extend(validate_manifests(repo_root))
    errors.extend(validate_hooks(repo_root))
    errors.extend(validate_agents(repo_root))
    errors.extend(validate_skills(repo_root))
    errors.extend(validate_workflows(repo_root))
    errors.extend(validate_schema_cards(repo_root))
    errors.extend(validate_markdown_links(repo_root))
    errors.extend(validate_anti_sprawl(repo_root))
    errors.extend(validate_content_hygiene(repo_root))
    errors.extend(validate_prose(repo_root))
    errors.extend(validate_lockfile(repo_root))
    return errors


def validate_manifests(repo_root: Path = REPO_ROOT) -> list[str]:
    """Verify manifest existence, schema compliance, and version synchronization across all harnesses."""
    errors: list[str] = []
    pyproject_path = repo_root / "pyproject.toml"
    if not pyproject_path.is_file():
        return ["Missing pyproject.toml"]

    pyproject_data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    expected_version = str(pyproject_data.get("project", {}).get("version", ""))
    if not expected_version:
        errors.append("pyproject.toml is missing [project].version")

    json_manifests = (
        "package.json",
        "plugin.json",
        ".claude-plugin/plugin.json",
        ".claude-plugin/marketplace.json",
        ".codex-plugin/plugin.json",
        ".cursor-plugin/plugin.json",
        ".agents/plugins/marketplace.json",
    )
    loaded: dict[str, dict[str, Any]] = {}
    for rel_path in json_manifests:
        full_path = repo_root / rel_path
        if not full_path.is_file():
            errors.append(f"Missing manifest file: {rel_path}")
            continue
        try:
            data = json.loads(full_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"{rel_path}: invalid JSON ({exc})")
            continue
        if not isinstance(data, dict):
            errors.append(f"{rel_path}: root JSON value must be an object")
            continue
        loaded[rel_path] = data

    expected_license = pyproject_data.get("project", {}).get("license")
    if isinstance(expected_license, dict):
        expected_license = expected_license.get("text")
    if expected_license is not None and str(expected_license) != "Apache-2.0":
        errors.append(f"pyproject.toml: license {expected_license!r} must be 'Apache-2.0'")

    for rel_path in (
        "package.json",
        "plugin.json",
        ".claude-plugin/plugin.json",
        ".codex-plugin/plugin.json",
        ".cursor-plugin/plugin.json",
    ):
        data = loaded.get(rel_path)
        if data is not None:
            if data.get("version") != expected_version:
                errors.append(
                    f"{rel_path}: version {data.get('version')!r} does not match pyproject.toml {expected_version!r}"
                )
            if "license" in data and data.get("license") != "Apache-2.0":
                errors.append(f"{rel_path}: license {data.get('license')!r} must be 'Apache-2.0'")

    claude_mp = loaded.get(".claude-plugin/marketplace.json")
    if claude_mp is not None:
        plugins = claude_mp.get("plugins")
        if not isinstance(plugins, list) or not plugins:
            errors.append(".claude-plugin/marketplace.json: missing non-empty plugins list")
        else:
            entry = plugins[0]
            if entry.get("version") != expected_version:
                errors.append(
                    f".claude-plugin/marketplace.json: plugin version {entry.get('version')!r} != {expected_version!r}"
                )
            if entry.get("source") != "./":
                errors.append(".claude-plugin/marketplace.json: plugins[0].source must be './'")

    codex_mp = loaded.get(".agents/plugins/marketplace.json")
    if codex_mp is not None:
        plugins = codex_mp.get("plugins")
        if not isinstance(plugins, list) or not plugins:
            errors.append(".agents/plugins/marketplace.json: missing non-empty plugins list")
        else:
            entry = plugins[0]
            source = entry.get("source", {})
            if not isinstance(source, dict) or source.get("path") != "./":
                errors.append(".agents/plugins/marketplace.json: plugins[0].source.path must be './'")

    agy_plugin = loaded.get("plugin.json")
    if agy_plugin is not None:
        extra_keys = sorted(set(agy_plugin.keys()) - ALLOWED_ANTIGRAVITY_PLUGIN_KEYS)
        if extra_keys:
            errors.append(f"plugin.json: disallowed Antigravity manifest keys: {extra_keys}")
        if agy_plugin.get("name") != "flow":
            errors.append("plugin.json: name must be 'flow'")
        if agy_plugin.get("displayName") != "Flow":
            errors.append("plugin.json: displayName must be 'Flow'")
        agy_logo = agy_plugin.get("logo")
        if agy_logo is not None and (not isinstance(agy_logo, str) or not (repo_root / agy_logo).is_file()):
            errors.append(f"plugin.json: logo {agy_logo!r} does not exist")

    claude_plugin = loaded.get(".claude-plugin/plugin.json")
    if claude_plugin is not None and claude_plugin.get("hooks") != "./hooks/hooks-claude.json":
        errors.append(".claude-plugin/plugin.json: hooks must be './hooks/hooks-claude.json'")

    codex_plugin = loaded.get(".codex-plugin/plugin.json")
    if codex_plugin is not None and codex_plugin.get("hooks") != "./hooks/hooks-codex.json":
        errors.append(".codex-plugin/plugin.json: hooks must be './hooks/hooks-codex.json'")

    cursor_plugin = loaded.get(".cursor-plugin/plugin.json")
    if cursor_plugin is not None:
        if cursor_plugin.get("hooks") != "./hooks/hooks-cursor.json":
            errors.append(".cursor-plugin/plugin.json: hooks must be './hooks/hooks-cursor.json'")
        cursor_logo = cursor_plugin.get("logo")
        if cursor_logo is not None and (not isinstance(cursor_logo, str) or not (repo_root / cursor_logo).is_file()):
            errors.append(f".cursor-plugin/plugin.json: logo {cursor_logo!r} does not exist")

    pkg_json = loaded.get("package.json")
    if pkg_json is not None:
        if pkg_json.get("main") != ".opencode/plugins/flow.js":
            errors.append("package.json: main must be '.opencode/plugins/flow.js'")
        pkg_exports = pkg_json.get("exports")
        if not isinstance(pkg_exports, dict) or any(
            pkg_exports.get(key) != "./.opencode/plugins/flow.js" for key in (".", "./server")
        ):
            errors.append("package.json: exports '.' and './server' must be './.opencode/plugins/flow.js'")
        pkg_files = pkg_json.get("files")
        if not isinstance(pkg_files, list) or not {".opencode/plugins/", "agents/", "skills/"} <= set(pkg_files):
            errors.append("package.json: files must include '.opencode/plugins/', 'agents/', and 'skills/'")

    vscode_dir = repo_root / "vscode-extension"
    if vscode_dir.is_dir():
        vscode_pkg_path = vscode_dir / "package.json"
        if not vscode_pkg_path.is_file():
            errors.append("Missing manifest file: vscode-extension/package.json")
        else:
            try:
                vscode_pkg = json.loads(vscode_pkg_path.read_text(encoding="utf-8"))
                if vscode_pkg.get("version") != expected_version:
                    errors.append(
                        f"vscode-extension/package.json: version {vscode_pkg.get('version')!r} "
                        f"does not match pyproject.toml {expected_version!r}"
                    )
                ext_main = str(vscode_pkg.get("main", ""))
                if ext_main != "./extension.js":
                    errors.append(
                        f"vscode-extension/package.json: main {ext_main!r} must be the bundled './extension.js'"
                    )
                for required in ("src/extension.mjs", "build.mjs", "install.mjs"):
                    if not (vscode_dir / required).is_file():
                        errors.append(f"Missing vscode-extension/{required}")
                ext_icon = vscode_pkg.get("icon")
                if ext_icon is not None and (not isinstance(ext_icon, str) or not (vscode_dir / ext_icon).is_file()):
                    errors.append(f"vscode-extension/package.json: icon {ext_icon!r} does not exist")
            except json.JSONDecodeError as exc:
                errors.append(f"vscode-extension/package.json: invalid JSON ({exc})")

    mcp_config_path = repo_root / "mcp_config.json"
    if mcp_config_path.is_file():
        try:
            mcp_cfg = json.loads(mcp_config_path.read_text(encoding="utf-8"))
            servers = mcp_cfg.get("mcpServers")
            if not isinstance(servers, dict) or not servers:
                errors.append("mcp_config.json: mcpServers must be a non-empty object")
            else:
                for server_name, server_spec in servers.items():
                    if len(str(server_name)) > 12:
                        errors.append(f"mcp_config.json: server key {server_name!r} exceeds 12 characters")
                    if not isinstance(server_spec, dict):
                        errors.append(f"mcp_config.json: server {server_name!r} must be an object")
                        continue
                    cmd = str(server_spec.get("command", ""))
                    if not cmd or "/" in cmd or "\\" in cmd or "${" in cmd:
                        errors.append(
                            f"mcp_config.json: server {server_name!r} command {cmd!r} must be a bare executable name"
                        )
                    args = server_spec.get("args", [])
                    if isinstance(args, list):
                        for raw_arg in args:
                            arg_str = str(raw_arg)
                            if arg_str.startswith("${PLUGIN_ROOT}/"):
                                rel_target = arg_str.removeprefix("${PLUGIN_ROOT}/")
                                if not (repo_root / rel_target).is_file():
                                    errors.append(
                                        f"mcp_config.json: server {server_name!r} arg target {rel_target!r} not found"
                                    )
        except json.JSONDecodeError as exc:
            errors.append(f"mcp_config.json: invalid JSON ({exc})")

    sidecar_dir = repo_root / "sidecars" / "studio"
    if sidecar_dir.is_dir():
        if not (sidecar_dir / "mcp-server.mjs").is_file():
            errors.append("Missing sidecars/studio/mcp-server.mjs")
        if not (sidecar_dir / "web" / "mcp-ext-apps.bundle.js").is_file():
            errors.append("Missing sidecars/studio/web/mcp-ext-apps.bundle.js")
        sidecar_manifest = sidecar_dir / "sidecar.json"
        if sidecar_manifest.is_file():
            try:
                sc_data = json.loads(sidecar_manifest.read_text(encoding="utf-8"))
                if not isinstance(sc_data, dict) or not sc_data.get("command"):
                    errors.append("sidecars/studio/sidecar.json: missing required 'command'")
                elif isinstance(sc_data.get("sandbox"), dict):
                    sandbox_cfg = sc_data["sandbox"]
                    allowed_sb = ALLOWED_SIDECAR_SANDBOX_BOOL_KEYS | ALLOWED_SIDECAR_SANDBOX_LIST_KEYS
                    unknown_sb = sorted(set(sandbox_cfg.keys()) - allowed_sb)
                    if unknown_sb:
                        errors.append(f"sidecars/studio/sidecar.json: unknown sandbox keys: {unknown_sb}")
                    for sb_key in ALLOWED_SIDECAR_SANDBOX_BOOL_KEYS:
                        if sb_key in sandbox_cfg and not isinstance(sandbox_cfg[sb_key], bool):
                            errors.append(f"sidecars/studio/sidecar.json: sandbox.{sb_key} must be boolean")
                    for sb_key in ALLOWED_SIDECAR_SANDBOX_LIST_KEYS:
                        if sb_key in sandbox_cfg and not isinstance(sandbox_cfg[sb_key], list):
                            errors.append(f"sidecars/studio/sidecar.json: sandbox.{sb_key} must be a list")
            except json.JSONDecodeError as exc:
                errors.append(f"sidecars/studio/sidecar.json: invalid JSON ({exc})")
            if not (sidecar_dir / "main.mjs").is_file():
                errors.append("Missing sidecars/studio/main.mjs for sidecars/studio/sidecar.json")
        css_candidate = sidecar_dir / "web" / "styles.css"
        if not css_candidate.is_file():
            css_candidate = sidecar_dir / "styles.css"
        if css_candidate.is_file():
            css_err = _validate_css_brace_balance(css_candidate, repo_root)
            if css_err:
                errors.append(css_err)

    claude_mod_dir = repo_root / "mods" / "claude-flow"
    if claude_mod_dir.is_dir():
        mod_manifest = claude_mod_dir / ".claude-plugin" / "plugin.json"
        if not mod_manifest.is_file():
            errors.append("Missing mods/claude-flow/.claude-plugin/plugin.json")
        else:
            try:
                mod_data = json.loads(mod_manifest.read_text(encoding="utf-8"))
                if not str(mod_data.get("name", "")).strip():
                    errors.append("mods/claude-flow/.claude-plugin/plugin.json: missing name")
                if "version" in mod_data and mod_data.get("version") != expected_version:
                    errors.append(
                        f"mods/claude-flow/.claude-plugin/plugin.json: version {mod_data.get('version')!r} "
                        f"does not match pyproject.toml {expected_version!r}"
                    )
                if "license" in mod_data and mod_data.get("license") != "Apache-2.0":
                    errors.append(
                        f"mods/claude-flow/.claude-plugin/plugin.json: license {mod_data.get('license')!r} "
                        "must be 'Apache-2.0'"
                    )
            except json.JSONDecodeError as exc:
                errors.append(f"mods/claude-flow/.claude-plugin/plugin.json: invalid JSON ({exc})")
        mod_hooks = claude_mod_dir / "hooks" / "hooks.json"
        if not mod_hooks.is_file():
            errors.append("Missing mods/claude-flow/hooks/hooks.json")
        else:
            try:
                json.loads(mod_hooks.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                errors.append(f"mods/claude-flow/hooks/hooks.json: invalid JSON ({exc})")
        mod_register = claude_mod_dir / "hooks" / "register.mjs"
        if not mod_register.is_file():
            errors.append("Missing mods/claude-flow/hooks/register.mjs")
        else:
            node_bin = shutil.which("node")
            if node_bin:
                proc = subprocess.run(
                    [node_bin, "--check", str(mod_register)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if proc.returncode != 0:
                    errors.append(f"mods/claude-flow/hooks/register.mjs: JS syntax error: {proc.stderr.strip()}")

    workflows_dir = repo_root / "workflows"
    if workflows_dir.is_dir():
        for wf_subdir in sorted(p for p in workflows_dir.iterdir() if p.is_dir()):
            wf_manifest = wf_subdir / "workflow.json"
            rel_wf = wf_manifest.relative_to(repo_root).as_posix()
            if not wf_manifest.is_file():
                errors.append(f"Missing {rel_wf}")
                continue
            try:
                wf_data = json.loads(wf_manifest.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                errors.append(f"{rel_wf}: invalid JSON ({exc})")
                continue
            if not str(wf_data.get("name", "")).strip():
                errors.append(f"{rel_wf}: missing workflow name")
            if not str(wf_data.get("description", "")).strip():
                errors.append(f"{rel_wf}: missing workflow description")
            entry_rel = str(wf_data.get("entry", "workflow.py"))
            if not wf_data.get("library", False) and not (wf_subdir / entry_rel).is_file():
                errors.append(f"{rel_wf}: missing entry script {entry_rel!r}")

    return errors


def validate_hooks(repo_root: Path = REPO_ROOT) -> list[str]:
    """Validate SessionStart and Stop hook configs, OpenCode V2 plugin entry, and sh + PowerShell execution."""
    errors: list[str] = []
    hook_script = repo_root / "hooks" / "session-start.sh"
    if not hook_script.is_file():
        return ["Missing hooks/session-start.sh"]

    ps1_script = repo_root / "hooks" / "session-start.ps1"
    if not ps1_script.is_file():
        errors.append("Missing hooks/session-start.ps1")

    stop_sh_script = repo_root / "hooks" / "stop-check.sh"
    if not stop_sh_script.is_file():
        errors.append("Missing hooks/stop-check.sh")

    stop_ps1_script = repo_root / "hooks" / "stop-check.ps1"
    if not stop_ps1_script.is_file():
        errors.append("Missing hooks/stop-check.ps1")

    agy_hooks_path = repo_root / "hooks.json"
    if not agy_hooks_path.is_file():
        errors.append("Missing root hooks.json for Google Antigravity")
    else:
        agy_hooks = json.loads(agy_hooks_path.read_text(encoding="utf-8"))
        session_start = agy_hooks.get("flow-session-start", {}).get("SessionStart")
        if not isinstance(session_start, list) or not session_start:
            errors.append("hooks.json: missing flow-session-start.SessionStart array")
        elif "matcher" in session_start[0]:
            errors.append("hooks.json: Antigravity SessionStart must be a flat array of command handlers")
        stop_handlers = agy_hooks.get("flow-stop-check", {}).get("Stop")
        if not isinstance(stop_handlers, list) or not stop_handlers:
            errors.append("hooks.json: missing flow-stop-check.Stop array")
        elif "matcher" in stop_handlers[0]:
            errors.append("hooks.json: Antigravity Stop must be a flat array of command handlers")

        for hook_group_name, group_spec in agy_hooks.items():
            if not isinstance(group_spec, dict):
                continue
            for flat_event in ("SessionStart", "PreInvocation", "PostInvocation", "Stop"):
                ev_list = group_spec.get(flat_event)
                if isinstance(ev_list, list) and ev_list and "matcher" in ev_list[0]:
                    if flat_event not in ("SessionStart", "Stop"):
                        errors.append(
                            f"hooks.json: {hook_group_name}.{flat_event} must be a flat array of command handlers"
                        )
            for tool_event in ("PreToolUse", "PostToolUse"):
                ev_list = group_spec.get(tool_event)
                if isinstance(ev_list, list) and ev_list and "matcher" not in ev_list[0]:
                    errors.append(f"hooks.json: {hook_group_name}.{tool_event} must use nested matcher format")

    claude_hooks_path = repo_root / "hooks" / "hooks-claude.json"
    if not claude_hooks_path.is_file():
        errors.append("Missing hooks/hooks-claude.json")
    else:
        claude_hooks = json.loads(claude_hooks_path.read_text(encoding="utf-8"))
        session_start = claude_hooks.get("hooks", {}).get("SessionStart")
        if not isinstance(session_start, list) or not session_start or "matcher" not in session_start[0]:
            errors.append("hooks/hooks-claude.json: SessionStart must use nested matcher format")
        else:
            handlers = session_start[0].get("hooks", [])
            if not isinstance(handlers, list) or not handlers:
                errors.append("hooks/hooks-claude.json: SessionStart[0].hooks must be a non-empty list")
        stop_entries = claude_hooks.get("hooks", {}).get("Stop")
        if not isinstance(stop_entries, list) or not stop_entries or "matcher" not in stop_entries[0]:
            errors.append("hooks/hooks-claude.json: Stop must use nested matcher format")
        else:
            stop_handlers = stop_entries[0].get("hooks", [])
            if not isinstance(stop_handlers, list) or not stop_handlers:
                errors.append("hooks/hooks-claude.json: Stop[0].hooks must be a non-empty list")
        for ev_name, ev_entries in claude_hooks.get("hooks", {}).items():
            if not isinstance(ev_entries, list):
                continue
            for entry_item in ev_entries:
                if not isinstance(entry_item, dict):
                    continue
                for handler in entry_item.get("hooks", []):
                    if not isinstance(handler, dict):
                        continue
                    for non_claude_key in ("commandWindows", "powershell"):
                        if non_claude_key in handler:
                            errors.append(
                                f"hooks/hooks-claude.json: {ev_name} handler must not contain "
                                f"non-Claude key {non_claude_key!r} (move to hooks/hooks-codex.json)"
                            )
        post_tool_entries = claude_hooks.get("hooks", {}).get("PostToolUse", [])
        if isinstance(post_tool_entries, list) and any(item.get("matcher") == "*" for item in post_tool_entries):
            errors.append("hooks/hooks-claude.json: wildcard PostToolUse matcher '*' is forbidden due to tool latency")

    codex_hooks_path = repo_root / "hooks" / "hooks-codex.json"
    if codex_hooks_path.is_file():
        codex_hooks = json.loads(codex_hooks_path.read_text(encoding="utf-8"))
        for ev_name in ("SessionStart", "Stop"):
            ev_list = codex_hooks.get("hooks", {}).get(ev_name)
            if not isinstance(ev_list, list) or not ev_list or "matcher" not in ev_list[0]:
                errors.append(f"hooks/hooks-codex.json: {ev_name} must use nested matcher format")
                continue
            handlers = ev_list[0].get("hooks", [])
            if not isinstance(handlers, list) or not handlers:
                errors.append(f"hooks/hooks-codex.json: {ev_name}[0].hooks must be a non-empty list")
            else:
                expected_ps1 = "session-start.ps1" if ev_name == "SessionStart" else "stop-check.ps1"
                if expected_ps1 not in str(handlers[0].get("commandWindows", "")):
                    errors.append(f"hooks/hooks-codex.json: {ev_name} handler must include commandWindows")
        for ev_name, ev_entries in codex_hooks.get("hooks", {}).items():
            if not isinstance(ev_entries, list):
                continue
            for entry_item in ev_entries:
                if not isinstance(entry_item, dict):
                    continue
                for handler in entry_item.get("hooks", []):
                    if not isinstance(handler, dict):
                        continue
                    win_cmd = str(handler.get("commandWindows", ""))
                    if "${CODEX_PLUGIN_ROOT:-" in win_cmd or "${PLUGIN_ROOT:-" in win_cmd:
                        errors.append(
                            f"hooks/hooks-codex.json: {ev_name} commandWindows must use exact"
                            " '${CODEX_PLUGIN_ROOT}' token without shell fallback syntax"
                        )
                    if "powershell" in handler:
                        errors.append(f"hooks/hooks-codex.json: {ev_name} handler must not declare 'powershell'")
        codex_post_tool = codex_hooks.get("hooks", {}).get("PostToolUse", [])
        if isinstance(codex_post_tool, list) and any(item.get("matcher") == "*" for item in codex_post_tool):
            errors.append("hooks/hooks-codex.json: wildcard PostToolUse matcher '*' is forbidden due to tool latency")

    cursor_hooks_path = repo_root / "hooks" / "hooks-cursor.json"
    if not cursor_hooks_path.is_file():
        errors.append("Missing hooks/hooks-cursor.json")
    else:
        cursor_hooks = json.loads(cursor_hooks_path.read_text(encoding="utf-8"))
        cursor_events = cursor_hooks.get("hooks", {})
        if cursor_hooks.get("version") != 1 or "sessionStart" not in cursor_events:
            errors.append("hooks/hooks-cursor.json: must declare version 1 and hooks.sessionStart")
        cursor_stop = cursor_events.get("stop")
        if (
            not isinstance(cursor_stop, list)
            or not cursor_stop
            or not isinstance(cursor_stop[0].get("loop_limit"), int)
        ):
            errors.append("hooks/hooks-cursor.json: must declare hooks.stop with integer loop_limit")

    opencode_plugin = repo_root / ".opencode" / "plugins" / "flow.js"
    if not opencode_plugin.is_file():
        errors.append("Missing .opencode/plugins/flow.js")
    else:
        js_text = opencode_plugin.read_text(encoding="utf-8")
        if 'id: "flow"' not in js_text or "async setup(ctx)" not in js_text:
            errors.append(".opencode/plugins/flow.js: must export OpenCode V2 { id: 'flow', async setup(ctx) }")
        if "const summary = readBundleSummary" in js_text:
            errors.append(".opencode/plugins/flow.js: must invoke readBundleSummary dynamically per turn")
        if "experimental.chat.system.transform" in js_text or "systemMessage" in js_text:
            errors.append(
                ".opencode/plugins/flow.js: must not use V1 hooks; push context with event.system.push in"
                " ctx.session.hook('context')"
            )

    hooks_dir = repo_root / "hooks"
    for sh_file in sorted(hooks_dir.glob("*.sh")):
        ps_twin = sh_file.with_suffix(".ps1")
        if not ps_twin.is_file():
            errors.append(f"Missing PowerShell twin for {sh_file.relative_to(repo_root).as_posix()}")
    lib_dir = hooks_dir / "lib"
    if lib_dir.is_dir():
        for sh_lib in sorted(lib_dir.glob("*.sh")):
            if not sh_lib.with_suffix(".ps1").is_file():
                errors.append(f"Missing PowerShell twin for {sh_lib.relative_to(repo_root).as_posix()}")

    if agy_hooks_path.is_file() and (hooks_dir / "pre-invocation.sh").is_file():
        agy_loaded = json.loads(agy_hooks_path.read_text(encoding="utf-8"))
        required_agy_events = {
            "SessionStart": "flow-session-start",
            "PreInvocation": "flow-pre-invocation",
            "PreToolUse": "flow-pre-tool-guard",
            "PostToolUse": "flow-post-tool-telemetry",
            "PostInvocation": "flow-post-invocation",
            "Stop": "flow-stop-check",
        }
        for ev_name, group_key in required_agy_events.items():
            if ev_name not in agy_loaded.get(group_key, {}):
                errors.append(f"hooks.json: missing {group_key}.{ev_name} registration")

    errors.extend(_run_session_start_smoke_checks(hook_script, ps1_script))
    if stop_sh_script.is_file():
        errors.extend(_run_stop_hook_smoke_checks(stop_sh_script, stop_ps1_script))

    return errors


def validate_agents(repo_root: Path = REPO_ROOT) -> list[str]:
    """Validate universal Markdown subagents and Codex CLI TOML subagent parity."""
    errors: list[str] = []
    agents_dir = repo_root / "agents"
    codex_dir = repo_root / ".codex" / "agents"

    if not agents_dir.is_dir():
        return ["Missing agents/ directory"]
    if not codex_dir.is_dir():
        return ["Missing .codex/agents/ directory"]

    md_names = {p.stem for p in agents_dir.glob("*.md")}
    toml_names = {p.stem for p in codex_dir.glob("*.toml")}

    if md_names != EXPECTED_AGENTS:
        errors.append(f"agents/*.md inventory {sorted(md_names)} != expected {sorted(EXPECTED_AGENTS)}")
    if toml_names != EXPECTED_AGENTS:
        errors.append(f".codex/agents/*.toml inventory {sorted(toml_names)} != expected {sorted(EXPECTED_AGENTS)}")

    for name in sorted(EXPECTED_AGENTS & md_names):
        md_path = agents_dir / f"{name}.md"
        frontmatter, body = _split_frontmatter(md_path.read_text(encoding="utf-8"))
        if frontmatter is None:
            errors.append(f"agents/{name}.md: missing YAML frontmatter")
            continue
        if frontmatter.get("name") != name:
            errors.append(f"agents/{name}.md: frontmatter name {frontmatter.get('name')!r} != {name!r}")
        if frontmatter.get("model") != "inherit":
            errors.append(f"agents/{name}.md: model must be 'inherit'")
        if frontmatter.get("mainAgent") is not False:
            errors.append(f"agents/{name}.md: mainAgent must be false")
        if frontmatter.get("subagent") is not True:
            errors.append(f"agents/{name}.md: subagent must be true")
        if frontmatter.get("commandExecutionPolicy") != "sandbox":
            errors.append(f"agents/{name}.md: commandExecutionPolicy must be 'sandbox'")

        skills_field = frontmatter.get("skills")
        if skills_field is not None:
            if not isinstance(skills_field, list):
                errors.append(f"agents/{name}.md: skills must be a YAML list when declared")
            else:
                unknown_skills = sorted(set(skills_field) - EXPECTED_SKILLS)
                if unknown_skills:
                    errors.append(f"agents/{name}.md: unknown skills in frontmatter: {unknown_skills}")

        for heading in REQUIRED_AGENT_H1_HEADINGS:
            if not re.search(rf"^{re.escape(heading)}\s*$", body, re.MULTILINE):
                errors.append(f"agents/{name}.md: missing required H1 heading {heading!r}")

        if name in READONLY_AGENTS:
            if frontmatter.get("readonly") is not True:
                errors.append(f"agents/{name}.md: read-only agent must declare readonly: true")
            disallowed = frontmatter.get("disallowedTools")
            if not isinstance(disallowed, list):
                errors.append(f"agents/{name}.md: disallowedTools must be a YAML list")
            elif not REQUIRED_READONLY_DISALLOWED_TOOLS.issubset(set(disallowed)):
                errors.append(
                    f"agents/{name}.md: disallowedTools must include {sorted(REQUIRED_READONLY_DISALLOWED_TOOLS)}"
                )

    for name in sorted(EXPECTED_AGENTS & toml_names):
        toml_path = codex_dir / f"{name}.toml"
        try:
            toml_data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            errors.append(f".codex/agents/{name}.toml: invalid TOML ({exc})")
            continue
        if toml_data.get("name") != name:
            errors.append(f".codex/agents/{name}.toml: name must be {name!r}")
        if not str(toml_data.get("developer_instructions", "")).strip():
            errors.append(f".codex/agents/{name}.toml: missing developer_instructions")
        if name in READONLY_AGENTS and toml_data.get("sandbox_mode") != "read-only":
            errors.append(f".codex/agents/{name}.toml: read-only agent must declare sandbox_mode = 'read-only'")

    return errors


def validate_skills(repo_root: Path = REPO_ROOT) -> list[str]:
    """Validate shipped skills inventory, frontmatter, 24 KB size cap, and structural headings."""
    errors: list[str] = []
    skills_dir = repo_root / "skills"
    if not skills_dir.is_dir():
        return ["Missing skills/ directory"]

    found_skills = {p.name for p in skills_dir.iterdir() if p.is_dir()}
    if found_skills != EXPECTED_SKILLS:
        errors.append(f"skills/ directory inventory {sorted(found_skills)} != expected {sorted(EXPECTED_SKILLS)}")

    for skill_name in sorted(EXPECTED_SKILLS & found_skills):
        skill_md = skills_dir / skill_name / "SKILL.md"
        if not skill_md.is_file():
            errors.append(f"skills/{skill_name}/SKILL.md: missing file")
            continue
        raw_bytes = skill_md.read_bytes()
        if len(raw_bytes) >= MAX_SKILL_FILE_BYTES:
            errors.append(
                f"skills/{skill_name}/SKILL.md: size {len(raw_bytes)} bytes exceeds {MAX_SKILL_FILE_BYTES} byte cap"
            )
        text = raw_bytes.decode("utf-8")
        frontmatter, body = _split_frontmatter(text)
        if frontmatter is None:
            errors.append(f"skills/{skill_name}/SKILL.md: missing YAML frontmatter")
            continue
        if frontmatter.get("name") != skill_name:
            errors.append(f"skills/{skill_name}/SKILL.md: name {frontmatter.get('name')!r} != {skill_name!r}")
        description = str(frontmatter.get("description", "")).strip()
        if not description.startswith(SKILL_DESCRIPTION_PREFIX):
            errors.append(f"skills/{skill_name}/SKILL.md: description must start with {SKILL_DESCRIPTION_PREFIX!r}")
        if len(description) > MAX_SKILL_DESCRIPTION_CHARS:
            errors.append(
                f"skills/{skill_name}/SKILL.md: description length {len(description)} > {MAX_SKILL_DESCRIPTION_CHARS}"
            )
        for forbidden_term in FORBIDDEN_SKILL_DESCRIPTION_TERMS:
            if forbidden_term.lower() in description.lower():
                errors.append(f"skills/{skill_name}/SKILL.md: description contains forbidden term {forbidden_term!r}")

        for section in ("Workflow", "Guardrails", "Validation"):
            if not re.search(rf"^##\s+.*\b{section}\b", body, re.IGNORECASE | re.MULTILINE):
                errors.append(f"skills/{skill_name}/SKILL.md: missing '## {section}' section")

        if not re.search(r"^##\s+.*\b(Example|Output)\b", body, re.IGNORECASE | re.MULTILINE):
            errors.append(f"skills/{skill_name}/SKILL.md: missing '## Example' or '## Output' section")

    return errors


def validate_workflows(repo_root: Path = REPO_ROOT) -> list[str]:
    """Validate workflow scripts and fenced Markdown workflow blocks with Python AST checks."""
    errors: list[str] = []
    workflows_dir = repo_root / "workflows"
    if workflows_dir.is_dir():
        for wf_subdir in sorted(p for p in workflows_dir.iterdir() if p.is_dir()):
            manifest_path = wf_subdir / "workflow.json"
            if not manifest_path.is_file():
                continue
            try:
                wf_data = json.loads(manifest_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                continue
            if not isinstance(wf_data, dict) or wf_data.get("library", False):
                continue
            entry_rel = str(wf_data.get("entry", "workflow.py"))
            script_path = wf_subdir / entry_rel
            if not script_path.is_file():
                continue
            rel_script = script_path.relative_to(repo_root).as_posix()
            raw_required = wf_data.get("args", {}).get("required", ())
            required_args = tuple(str(item) for item in raw_required) if isinstance(raw_required, list) else ()
            errors.extend(
                _lint_workflow_source(
                    script_path.read_text(encoding="utf-8"),
                    rel_script,
                    required_args=required_args,
                    enforce_workflow_agent_type=True,
                )
            )

    for sub in ("skills", "rules", "templates"):
        sub_dir = repo_root / sub
        if not sub_dir.is_dir():
            continue
        for md_path in sorted(sub_dir.rglob("*.md")):
            rel_md = md_path.relative_to(repo_root).as_posix()
            content = md_path.read_text(encoding="utf-8").replace("\r\n", "\n")
            for block_idx, match in enumerate(_PYTHON_FENCE_PATTERN.finditer(content), start=1):
                snippet = textwrap.dedent(match.group(1))
                if "agent(" not in snippet and "parallel(" not in snippet and "pipeline(" not in snippet:
                    continue
                errors.extend(
                    _lint_workflow_source(
                        snippet,
                        f"{rel_md}#python-block-{block_idx}",
                        required_args=(),
                        enforce_workflow_agent_type=True,
                    )
                )

    return errors


def validate_schema_cards(repo_root: Path = REPO_ROOT) -> list[str]:
    """Verify schema cards exist within line caps and match ``state.md`` task and frontmatter schemas."""
    errors: list[str] = []
    templates_dir = repo_root / "templates" / "agent"
    state_md = repo_root / "skills" / "flow" / "references" / "state.md"
    if not templates_dir.is_dir() or not state_md.is_file():
        return errors

    plan_card = templates_dir / "plan-schema-card.md"
    exec_card = templates_dir / "executor-schema-card.md"
    if not plan_card.is_file():
        errors.append("Missing templates/agent/plan-schema-card.md")
    else:
        plan_text = plan_card.read_text(encoding="utf-8").replace("\r\n", "\n")
        plan_lines = plan_text.splitlines()
        if len(plan_lines) > MAX_PLAN_SCHEMA_CARD_LINES:
            errors.append(
                f"templates/agent/plan-schema-card.md: {len(plan_lines)} lines exceeds "
                f"{MAX_PLAN_SCHEMA_CARD_LINES}-line cap"
            )
        state_text = state_md.read_text(encoding="utf-8")
        for heading in (*REQUIRED_TASK_HEADINGS, *COMPACT_TASK_HEADINGS):
            if heading not in plan_text:
                errors.append(f"templates/agent/plan-schema-card.md: missing task heading {heading!r}")
            if heading not in state_text:
                errors.append(f"skills/flow/references/state.md: missing task heading {heading!r}")
        for key in SCHEMA_CARD_REQUIRED_KEYS:
            if key not in plan_text:
                errors.append(f"templates/agent/plan-schema-card.md: missing frontmatter key {key!r}")
            if key not in state_text:
                errors.append(f"skills/flow/references/state.md: missing frontmatter key {key!r}")

    if not exec_card.is_file():
        errors.append("Missing templates/agent/executor-schema-card.md")
    else:
        exec_lines = exec_card.read_text(encoding="utf-8").replace("\r\n", "\n").splitlines()
        if len(exec_lines) > MAX_EXECUTOR_SCHEMA_CARD_LINES:
            errors.append(
                f"templates/agent/executor-schema-card.md: {len(exec_lines)} lines exceeds "
                f"{MAX_EXECUTOR_SCHEMA_CARD_LINES}-line cap"
            )

    simplify_card = templates_dir / "simplify-card.md"
    if simplify_card.is_file():
        simplify_text = simplify_card.read_text(encoding="utf-8").replace("\r\n", "\n")
        for req_token in ("equivalent", "behavior_change", "already_minimal", "estimated_net_lines_cut"):
            if req_token not in simplify_text:
                errors.append(f"templates/agent/simplify-card.md: missing required token {req_token!r}")

    return errors


def validate_markdown_links(repo_root: Path = REPO_ROOT) -> list[str]:
    """Verify that relative Markdown file links across shipped files resolve on disk."""
    errors: list[str] = []
    md_files: list[Path] = []
    for sub in ("skills", "agents", "rules", ".agents/rules"):
        sub_dir = repo_root / sub
        if sub_dir.is_dir():
            md_files.extend(sorted(sub_dir.rglob("*.md")))
    for root_doc in ("CONTRIBUTING.md", "README.md"):
        doc_path = repo_root / root_doc
        if doc_path.is_file():
            md_files.append(doc_path)

    for md_path in md_files:
        text = _FENCED_BLOCK_PATTERN.sub("", md_path.read_text(encoding="utf-8"))
        for match in _LINK_PATTERN.finditer(text):
            target = match.group(2).strip()
            if (
                not target
                or target.startswith(
                    ("#", "http://", "https://", "mailto:", "file://", "conversation://", "sidecar://")
                )
                or "<" in target
                or ">" in target
                or "{" in target
            ):
                continue
            path_part = target.split("#", 1)[0].strip()
            if not path_part:
                continue
            resolved = (md_path.parent / path_part).resolve()
            if not resolved.exists():
                rel_src = md_path.relative_to(repo_root).as_posix()
                errors.append(f"{rel_src}: broken relative link {target!r}")

    return errors


def _validate_css_brace_balance(css_path: Path, repo_root: Path) -> str | None:
    """Return SIDECAR_CSS_SYNTAX error string if CSS braces or strings are unbalanced."""
    rel = css_path.relative_to(repo_root).as_posix()
    text = css_path.read_text(encoding="utf-8")
    depth = 0
    in_comment = False
    quote_char = ""
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_comment:
            if ch == "*" and nxt == "/":
                in_comment = False
                i += 2
                continue
            i += 1
            continue
        if quote_char:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote_char:
                quote_char = ""
            i += 1
            continue
        if ch == "/" and nxt == "*":
            in_comment = True
            i += 2
            continue
        if ch in ('"', "'"):
            quote_char = ch
            i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return f"SIDECAR_CSS_SYNTAX: unexpected closing brace in {rel}"
        i += 1
    if in_comment or quote_char or depth != 0:
        return f"SIDECAR_CSS_SYNTAX: unclosed comment, string, or brace (depth={depth}) in {rel}"
    return None


def validate_anti_sprawl(repo_root: Path = REPO_ROOT) -> list[str]:
    """Verify present-tense top-level layout allowlist and ensure legacy shims stay deleted."""
    errors: list[str] = []
    for entry in sorted(repo_root.iterdir(), key=lambda p: p.name):
        if entry.name not in ALLOWED_TOP_LEVEL_ENTRIES:
            errors.append(f"Unexpected top-level path violates layout allowlist: {entry.name}")
    for legacy_tool in ("tools/model_router.py", "tools/optimize_specs.py", "tools/worktree_env.py"):
        if (repo_root / legacy_tool).exists():
            errors.append(f"Legacy deleted module must not exist: {legacy_tool}")
    for openai_yaml in (repo_root / "skills").glob("*/agents/openai.yaml"):
        errors.append(f"Retired openai.yaml must not exist: {openai_yaml.relative_to(repo_root).as_posix()}")
    return errors


_WORKSTATION_PATH_RE = re.compile(r"/(?:usr/local/google|home/[a-zA-Z0-9._-]+/code|Users/[a-zA-Z0-9._-]+)/")
_XML_TAG_RE = re.compile(r"<[A-Za-z/][^>\n]{0,80}>")


def validate_content_hygiene(repo_root: Path = REPO_ROOT) -> list[str]:
    """Scan shipped Flow files for workstation paths and optional local hygiene denylist leaks."""
    errors: list[str] = []
    denylist_path = Path.home() / ".config" / "flow" / "hygiene-denylist.txt"
    extra_terms: list[str] = []
    if denylist_path.is_file():
        for raw_ln in denylist_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            term = raw_ln.strip()
            if term and not term.startswith("#"):
                extra_terms.append(term.lower())

    scan_dirs = (
        "bin",
        "skills",
        "agents",
        "rules",
        ".agents/rules",
        "templates",
        "workflows",
        "sidecars",
        "mods",
        "vscode-extension",
    )
    scan_files: list[Path] = []
    for doc_name in ("CONTRIBUTING.md", "README.md"):
        doc_path = repo_root / doc_name
        if doc_path.is_file():
            scan_files.append(doc_path)
    for sub in scan_dirs:
        sub_dir = repo_root / sub
        if not sub_dir.is_dir():
            continue
        for fpath in sorted(sub_dir.rglob("*")):
            if not fpath.is_file() or {"node_modules", "dist"} & set(fpath.relative_to(sub_dir).parts):
                continue
            if fpath.suffix not in (".md", ".py", ".mjs", ".js", ".json", ".toml", ".sh", ".ps1", ".css", ".html"):
                continue
            scan_files.append(fpath)

    for fpath in scan_files:
        rel = fpath.relative_to(repo_root).as_posix()
        text = fpath.read_text(encoding="utf-8", errors="ignore")
        if _WORKSTATION_PATH_RE.search(text):
            errors.append(f"CONTENT_HYGIENE: workstation path leaked in {rel}")
        lowered = text.lower()
        for term in extra_terms:
            if term in lowered:
                errors.append(f"CONTENT_HYGIENE: forbidden denylist term {term!r} leaked in {rel}")
    return errors


def validate_lockfile(repo_root: Path = REPO_ROOT) -> list[str]:
    """Verify that uv.lock references only public PyPI package hosts."""
    errors: list[str] = []
    lock_path = repo_root / "uv.lock"
    if not lock_path.is_file():
        return errors
    for url in _LOCK_URL_PATTERN.findall(lock_path.read_text(encoding="utf-8")):
        host = url.split("://", 1)[1].split("/", 1)[0].lower()
        if host not in PUBLIC_LOCK_SOURCE_HOSTS:
            errors.append(f"uv.lock: non-public package host {host!r} in {url!r}")
    return errors


def validate_okf_bundle(
    bundle_dir: Path,
    *,
    flow_id: str | None = None,
    require_completed_flow: str | None = None,
    project_root: Path | None = None,
    allow_uncommitted: bool = False,
    warnings_out: list[str] | None = None,
) -> list[str]:
    """Validate an Open Knowledge Format (OKF v0.3) bundle directory, nested chapters, and task blueprints."""
    errors: list[str] = []
    if not bundle_dir.is_dir():
        return [f"Bundle directory does not exist: {bundle_dir}"]

    errors.extend(_validate_bundle_symlinks(bundle_dir, project_root=project_root))

    target_flow = require_completed_flow or flow_id
    effective_project = project_root or (bundle_dir.parent if bundle_dir.name == "bundle" else bundle_dir.parent.parent)
    kc_cfg, kc_excludes, kc_errors = _load_knowledge_catalog_config(effective_project, bundle_dir)
    errors.extend(kc_errors)
    catalog_enabled = bool(kc_cfg.get("enabled"))
    has_catalog_yaml = (effective_project / "catalog.yaml").is_file() or (bundle_dir / "catalog.yaml").is_file()

    root_index = bundle_dir / "index.md"
    if not root_index.is_file():
        return [*errors, f"{bundle_dir}: missing root index.md"]

    root_fm, _ = _split_frontmatter(root_index.read_text(encoding="utf-8"))
    okf_ver = "0.3"
    if root_fm is None:
        errors.append(f"{root_index}: missing YAML frontmatter")
    else:
        okf_ver = str(root_fm.get("okf_version", ""))
        if okf_ver not in ("0.2", "0.3"):
            errors.append(f"{root_index}: okf_version must be '0.3' (or '0.2' legacy)")
        elif okf_ver == "0.2" and warnings_out is not None:
            warnings_out.append(f"{root_index}: okf_version '0.2' can be upgraded to '0.3' via 'flow okf migrate'")
        if not has_catalog_yaml and not str(root_fm.get("bundle") or root_fm.get("title") or "").strip():
            errors.append(f"{root_index}: missing 'title' or 'bundle' key in root index.md")

    scan_paths: list[Path]
    if target_flow is not None:
        flow_target_dir = bundle_dir / "specs" / target_flow
        if not flow_target_dir.is_dir():
            return [*errors, f"specs/{target_flow}: flow spec directory does not exist"]
        scan_paths = [root_index, *sorted(flow_target_dir.rglob("*.md"))]
    else:
        scan_paths = sorted(bundle_dir.rglob("*.md"))

    for md_path in scan_paths:
        rel = md_path.relative_to(bundle_dir).as_posix()
        if any(part.startswith(".") for part in rel.split("/")):
            continue  # OKF v0.3 §3.2: dot-paths are not part of the bundle
        text = md_path.read_text(encoding="utf-8")
        fm, body = _split_frontmatter(text)
        errors.extend(_validate_bundle_body_hygiene_and_links(md_path, rel, body))

        if md_path == root_index:
            if fm is not None:
                for forbidden_key in ("type", "status", "sources"):
                    if forbidden_key in fm:
                        errors.append(f"{rel}: reserved file index.md must not declare {forbidden_key!r}")
            continue

        if md_path.name in ("index.md", "log.md", "learnings.md", "planner-notes.md"):
            if md_path.name in ("index.md", "log.md") and fm is not None:
                errors.append(f"{rel}: {md_path.name} must not contain YAML frontmatter")
            if md_path.name == "log.md" and okf_ver == "0.3":
                for line_no, raw_ln in enumerate(text.splitlines(), start=1):
                    if raw_ln.startswith("## "):
                        date_h = raw_ln[3:].strip()
                        if not _ISO_DATE_ONLY_PATTERN.match(date_h):
                            errors.append(f"{rel}:{line_no}: log.md date heading {date_h!r} must be YYYY-MM-DD")
            continue

        if fm is None:
            errors.append(f"{rel}: missing YAML frontmatter")
            continue
        dup_keys = fm.pop("__duplicate_keys__", None)
        if isinstance(dup_keys, list) and dup_keys:
            errors.append(f"{rel}: duplicate YAML frontmatter key(s): {dup_keys}")

        is_excluded = _is_catalog_excluded(md_path, bundle_dir, effective_project, fm, kc_excludes)
        errors.extend(
            _validate_concept_frontmatter_and_truth(
                rel,
                fm,
                body,
                project_root=project_root,
                check_overview_budget=catalog_enabled and not is_excluded,
                md_dir=md_path.parent,
                warnings_out=warnings_out,
            )
        )

    git_root = _resolve_git_worktree_root(effective_project)
    sha_tracking = _read_sha_tracking_mode(effective_project)
    specs_dir = bundle_dir / "specs"
    if specs_dir.is_dir():
        child_specs_by_prd: dict[str, list[tuple[str, str, dict[str, Any]]]] = {}
        for all_flow_dir in sorted(p for p in specs_dir.iterdir() if p.is_dir()):
            child_spec = all_flow_dir / "spec.md"
            if not child_spec.is_file():
                continue
            child_fm, _ = _split_frontmatter(child_spec.read_text(encoding="utf-8"))
            if child_fm is None:
                continue
            parent_prd = str(child_fm.get("parent_prd") or "").strip()
            if parent_prd:
                child_specs_by_prd.setdefault(parent_prd, []).append(
                    (all_flow_dir.name, str(child_fm.get("state") or "").strip(), child_fm)
                )

        flow_dirs = (
            [specs_dir / target_flow]
            if target_flow is not None
            else sorted(p for p in specs_dir.iterdir() if p.is_dir())
        )
        for flow_dir in flow_dirs:
            if not flow_dir.is_dir():
                continue
            errors.extend(
                _validate_flow_spec_directory(
                    bundle_dir,
                    flow_dir,
                    git_root=git_root,
                    require_completed=(require_completed_flow == flow_dir.name),
                    sha_tracking=sha_tracking,
                    child_specs=child_specs_by_prd.get(flow_dir.name, ()),
                    allow_uncommitted=allow_uncommitted,
                    warnings_out=warnings_out,
                )
            )

    return errors


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for repository and OKF v0.3 bundle validation."""
    parser = argparse.ArgumentParser(description="Validate Flow multi-harness manifests, skills, agents, and bundles.")
    parser.add_argument(
        "--bundle",
        type=Path,
        default=None,
        help="Optional path to an OKF v0.3 bundle directory (.agents/bundles or _agents/bundles) to validate.",
    )
    parser.add_argument(
        "--flow",
        type=str,
        default=None,
        help="Optional flow_id under specs/<flow_id> to scope OKF spec validation.",
    )
    parser.add_argument(
        "--require-completed",
        type=str,
        default=None,
        help="Verify that specs/<flow_id> is fully completed, reviewed, and backed by Git commits.",
    )
    parser.add_argument(
        "--project-root",
        type=Path,
        default=None,
        help="Optional project root used to resolve cited local source paths and Git history.",
    )
    parser.add_argument(
        "--allow-uncommitted",
        action="store_true",
        help="Downgrade missing hex SHAs on completed specs/tasks to warnings during uncommitted batch validation.",
    )
    args = parser.parse_args(argv)

    errors: list[str] = []
    warnings: list[str] = []
    if args.bundle is None:
        errors.extend(validate_repository(REPO_ROOT))
    else:
        errors.extend(
            validate_okf_bundle(
                args.bundle,
                flow_id=args.flow,
                require_completed_flow=args.require_completed,
                project_root=args.project_root,
                allow_uncommitted=args.allow_uncommitted,
                warnings_out=warnings,
            )
        )

    for warn in warnings:
        sys.stderr.write(f"WARNING: {warn}\n")

    if errors:
        for err in errors:
            sys.stderr.write(f"ERROR: {err}\n")
        sys.stderr.write(f"Validation failed with {len(errors)} error(s).\n")
        return 1

    sys.stdout.write("Validation passed: all manifests, hooks, subagents, skills, workflows, and links are valid.\n")
    return 0


def _lint_workflow_source(
    source: str,
    label: str,
    *,
    required_args: tuple[str, ...],
    enforce_workflow_agent_type: bool,
) -> list[str]:
    """Check Python workflow source with top-level await compilation and AST structural rules."""
    errors: list[str] = []
    try:
        tree = ast.parse(source, filename=label)
    except SyntaxError as exc:
        return [f"{label}: workflow syntax error at line {exc.lineno}: {exc.msg}"]

    for top_stmt in tree.body:
        for sub in _walk_excluding_nested_functions(top_stmt):
            if isinstance(sub, ast.Return):
                errors.append(f"{label}:{sub.lineno}: top-level 'return' is a runtime error; emit output with print()")
    if errors:
        return errors

    try:
        compile(tree, label, "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    except SyntaxError as exc:
        return [f"{label}: workflow syntax error at line {exc.lineno}: {exc.msg}"]

    awaited_call_ids = _collect_awaited_call_ids(tree)
    args_keys_read = _collect_args_keys(tree)

    for req_key in required_args:
        if req_key not in args_keys_read:
            errors.append(f"{label}: required workflow.json arg {req_key!r} is never read from 'args'")

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func_name = _call_func_name(node.func)
        if func_name == "agent":
            has_schema = len(node.args) >= 2 or any(kw.arg == "schema" for kw in node.keywords)
            if not has_schema:
                errors.append(f"{label}:{node.lineno}: agent() call missing required 'schema=' argument")
            if enforce_workflow_agent_type:
                type_kw = next((kw for kw in node.keywords if kw.arg == "type_name"), None)
                if (
                    type_kw is not None
                    and isinstance(type_kw.value, ast.Constant)
                    and isinstance(type_kw.value.value, str)
                ):
                    val = type_kw.value.value
                    if val in FORBIDDEN_WORKFLOW_AGENT_TYPES:
                        errors.append(
                            f"{label}:{node.lineno}: agent() must not hardcode type_name={val!r} on Antigravity "
                            "(use type_name='self' so write and shell tools are inherited)"
                        )
        elif func_name in ("parallel", "pipeline") and id(node) not in awaited_call_ids:
            errors.append(f"{label}:{node.lineno}: {func_name}() call must be awaited")

    return errors


def _walk_excluding_nested_functions(node: ast.AST) -> list[ast.AST]:
    """Walk AST children of ``node`` without descending into nested function definitions."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        return []
    collected: list[ast.AST] = [node]
    for child in ast.iter_child_nodes(node):
        collected.extend(_walk_excluding_nested_functions(child))
    return collected


def _collect_awaited_call_ids(tree: ast.AST) -> set[int]:
    """Return object IDs of Call nodes that are awaited, wrapped in budget/timeout helpers, or returned."""
    awaited: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Await):
            if isinstance(node.value, ast.Call):
                awaited.add(id(node.value))
                wrapper_name = _call_func_name(node.value.func)
                if wrapper_name in ("with_budget", "with_timeout", "advanced.with_timeout") and node.value.args:
                    first_arg = node.value.args[0]
                    if isinstance(first_arg, ast.Call):
                        awaited.add(id(first_arg))
        elif isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef, ast.Lambda)):
            for child in ast.walk(node):
                if isinstance(child, ast.Return) and isinstance(child.value, ast.Call):
                    awaited.add(id(child.value))
                elif isinstance(node, ast.Lambda) and isinstance(node.body, ast.Call):
                    awaited.add(id(node.body))
    return awaited


def _collect_args_keys(tree: ast.AST) -> set[str]:
    """Extract string keys accessed on ``args[...]`` or ``args.get(...)``."""
    keys: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "args":
            if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                keys.add(node.slice.value)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "args"
            and node.func.attr == "get"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            keys.add(node.args[0].value)
    return keys


def _call_func_name(func: ast.expr) -> str | None:
    """Return dotted or simple function name for ``ast.Name`` or ``module.attr`` call targets."""
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return f"{func.value.id}.{func.attr}"
    return None


def _validate_bundle_symlinks(bundle_dir: Path, *, project_root: Path | None) -> list[str]:
    """Allow symlinks targeting the main Git checkout while rejecting escaping arbitrary symlinks."""
    errors: list[str] = []
    base_proj = (project_root or bundle_dir.parent.parent).resolve()
    allowed_roots = {base_proj}
    main_wt = _resolve_git_worktree_root(base_proj)
    if main_wt is not None:
        allowed_roots.add(main_wt.resolve())

    agents_parent = bundle_dir.parent
    for candidate in (agents_parent, bundle_dir):
        if is_link_or_junction(candidate):
            resolved = candidate.resolve()
            if not any(resolved == root or root in resolved.parents for root in allowed_roots):
                errors.append(f"{candidate}: symlink target {resolved} escapes repository and main Git worktree")
    return errors


def _resolve_git_worktree_root(start_dir: Path) -> Path | None:
    """Resolve the primary Git working tree root for ``start_dir`` if inside Git."""
    git_bin = shutil.which("git")
    if git_bin is None or not start_dir.exists():
        return None
    proc = subprocess.run(
        [git_bin, "-C", str(start_dir), "rev-parse", "--git-common-dir"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        return None
    raw = proc.stdout.strip()
    if not raw:
        return None
    common = Path(raw)
    if not common.is_absolute():
        common = (start_dir / common).resolve()
    else:
        common = common.resolve()
    if common.name == ".git":
        return common.parent
    if common.parent.name == ".git":
        return common.parent.parent
    return common.parent


def _run_session_start_smoke_checks(sh_script: Path, ps1_script: Path) -> list[str]:
    """Execute session-start.sh and session-start.ps1 across harnesses and verify stdout JSON schemas."""
    errors: list[str] = []
    expected_keys = (
        ("agy", "injectSteps"),
        ("claude", "hookSpecificOutput"),
        ("cursor", "additional_context"),
    )
    with tempfile.TemporaryDirectory() as clean_proj:
        for harness, required_key in expected_keys:
            proc = subprocess.run(
                ["sh", str(sh_script), "--harness", harness, "--project", clean_proj],
                input="{}",
                text=True,
                encoding="utf-8",
                capture_output=True,
                check=False,
            )
            if proc.returncode != 0:
                errors.append(f"hooks/session-start.sh --harness {harness} failed: {proc.stderr.strip()}")
                continue
            try:
                payload = json.loads(proc.stdout)
            except json.JSONDecodeError as exc:
                errors.append(f"hooks/session-start.sh --harness {harness} emitted invalid JSON: {exc}")
                continue
            if required_key not in payload:
                errors.append(f"hooks/session-start.sh --harness {harness} missing top-level key {required_key!r}")
            if _contains_xml_tag_in_strings(payload):
                errors.append(f"hooks/session-start.sh --harness {harness} emitted raw XML/HTML tag in JSON output")

        pwsh_bin = shutil.which("pwsh") or shutil.which("powershell")
        if pwsh_bin and ps1_script.is_file():
            for harness, required_key in expected_keys:
                proc = subprocess.run(
                    [
                        pwsh_bin,
                        "-NoProfile",
                        "-NonInteractive",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(ps1_script),
                        "--harness",
                        harness,
                        "--project",
                        clean_proj,
                    ],
                    input="{}",
                    text=True,
                    encoding="utf-8",
                    capture_output=True,
                    check=False,
                )
                if proc.returncode != 0:
                    errors.append(f"hooks/session-start.ps1 --harness {harness} failed: {proc.stderr.strip()}")
                    continue
                try:
                    payload = json.loads(proc.stdout)
                except json.JSONDecodeError as exc:
                    errors.append(f"hooks/session-start.ps1 --harness {harness} emitted invalid JSON: {exc}")
                    continue
                if required_key not in payload:
                    errors.append(f"hooks/session-start.ps1 --harness {harness} missing top-level key {required_key!r}")

    return errors


def _run_stop_hook_smoke_checks(sh_script: Path, ps1_script: Path) -> list[str]:
    """Execute stop-check.sh and stop-check.ps1 across harnesses and verify clean allow JSON."""
    errors: list[str] = []
    with tempfile.TemporaryDirectory() as clean_proj:
        for harness in ("agy", "claude", "cursor"):
            proc = subprocess.run(
                ["sh", str(sh_script), "--harness", harness, "--project", clean_proj],
                input="{}",
                text=True,
                encoding="utf-8",
                capture_output=True,
                check=False,
            )
            if proc.returncode != 0:
                errors.append(f"hooks/stop-check.sh --harness {harness} failed: {proc.stderr.strip()}")
                continue
            try:
                payload = json.loads(proc.stdout)
            except json.JSONDecodeError as exc:
                errors.append(f"hooks/stop-check.sh --harness {harness} emitted invalid JSON: {exc}")
                continue
            if payload != {}:
                errors.append(f"hooks/stop-check.sh --harness {harness} expected {{}} on clean repo, got {payload!r}")

        pwsh_bin = shutil.which("pwsh") or shutil.which("powershell")
        if pwsh_bin and ps1_script.is_file():
            for harness in ("agy", "claude", "cursor"):
                proc = subprocess.run(
                    [
                        pwsh_bin,
                        "-NoProfile",
                        "-NonInteractive",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(ps1_script),
                        "--harness",
                        harness,
                        "--project",
                        clean_proj,
                    ],
                    input="{}",
                    text=True,
                    encoding="utf-8",
                    capture_output=True,
                    check=False,
                )
                if proc.returncode != 0:
                    errors.append(f"hooks/stop-check.ps1 --harness {harness} failed: {proc.stderr.strip()}")
                    continue
                try:
                    payload = json.loads(proc.stdout)
                except json.JSONDecodeError as exc:
                    errors.append(f"hooks/stop-check.ps1 --harness {harness} emitted invalid JSON: {exc}")
                    continue
                if payload != {}:
                    errors.append(
                        f"hooks/stop-check.ps1 --harness {harness} expected {{}} on clean repo, got {payload!r}"
                    )

    return errors


def _validate_bundle_body_hygiene_and_links(md_path: Path, rel: str, body: str) -> list[str]:
    """Check Markdown body for forbidden horizontal rules, historical headings, struck-through items, and dead links."""
    errors: list[str] = []
    unfenced_multiline = _MULTILINE_FENCE_PATTERN.sub("", body)
    if _BODY_HR_PATTERN.search(unfenced_multiline):
        errors.append(f"{rel}: standalone '---' horizontal rule forbidden in bundle Markdown body")
    if _HISTORY_HEADING_PATTERN.search(unfenced_multiline):
        errors.append(f"{rel}: historical revision/changelog heading forbidden in present-tense bundle file")
    if _STRUCK_CHECKLIST_PATTERN.search(unfenced_multiline):
        errors.append(f"{rel}: struck-through checklist item forbidden; rewrite in place in present tense")

    stripped_links = _FENCED_BLOCK_PATTERN.sub("", body)
    for match in _LINK_PATTERN.finditer(stripped_links):
        target = match.group(2).strip()
        if (
            not target
            or target.startswith(("#", "http://", "https://", "mailto:", "file://", "conversation://", "sidecar://"))
            or "<" in target
            or ">" in target
            or "{" in target
        ):
            continue
        path_part = target.split("#", 1)[0].strip()
        if not path_part:
            continue
        resolved = (md_path.parent / path_part).resolve()
        if not resolved.exists():
            errors.append(f"{rel}: broken relative link {target!r}")
    return errors


def _html_safe_json_byte_len(text: str) -> int:
    """Measure UTF-8 byte length after HTML-safe JSON escaping matching Knowledge Catalog limits."""
    escaped = (
        json.dumps(text, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    )
    return len(escaped.encode("utf-8"))


def _load_knowledge_catalog_config(
    project_root: Path,
    bundle_dir: Path,
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Load and validate optional setup-state knowledge_catalog configuration and catalog.yaml excludes."""
    errors: list[str] = []
    kc_cfg: dict[str, Any] = {}
    excludes: list[str] = []

    setup_path = project_root / ".agents" / "setup-state.json"
    if setup_path.is_file():
        try:
            raw_setup = json.loads(setup_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            errors.append(".agents/setup-state.json: invalid JSON")
        else:
            raw_kc = raw_setup.get("knowledge_catalog")
            if raw_kc is not None:
                if not isinstance(raw_kc, dict):
                    errors.append(".agents/setup-state.json: knowledge_catalog must be a JSON object")
                else:
                    kc_cfg = raw_kc
                    if "enabled" in kc_cfg and not isinstance(kc_cfg["enabled"], bool):
                        errors.append(".agents/setup-state.json: knowledge_catalog.enabled must be a boolean")
                    for key in ("project_id", "location", "entry_group"):
                        if key in kc_cfg and kc_cfg[key] is not None:
                            val = kc_cfg[key]
                            if not isinstance(val, str) or not val.strip():
                                errors.append(
                                    f".agents/setup-state.json: knowledge_catalog.{key} must be a non-empty string"
                                )
                    layout = kc_cfg.get("content_layout")
                    if layout is not None and layout not in ("progressive_disclosure", "okf"):
                        errors.append(
                            ".agents/setup-state.json: knowledge_catalog.content_layout must be "
                            "'progressive_disclosure' or 'okf'"
                        )
                    extra_groups = kc_cfg.get("entry_groups")
                    if extra_groups is not None and (
                        not isinstance(extra_groups, list)
                        or any(not isinstance(item, str) or not item.strip() for item in extra_groups)
                    ):
                        errors.append(
                            ".agents/setup-state.json: knowledge_catalog.entry_groups must be a list of strings"
                        )

    for candidate in (project_root / "catalog.yaml", bundle_dir / "catalog.yaml"):
        if not candidate.is_file():
            continue
        rel_yaml = (
            candidate.relative_to(project_root).as_posix() if candidate.is_relative_to(project_root) else candidate.name
        )
        raw_yaml = candidate.read_text(encoding="utf-8")
        yaml_fm, _ = _split_frontmatter(f"---\n{raw_yaml.strip()}\n---\n")
        if yaml_fm is None:
            errors.append(f"{rel_yaml}: invalid YAML mapping")
            continue
        scope_val = str(yaml_fm.get("scope") or "").strip()
        if (
            scope_val
            and not _CATALOG_SCOPE_SHORTHAND_PATTERN.match(scope_val)
            and not _CATALOG_SCOPE_CANONICAL_PATTERN.match(scope_val)
        ):
            errors.append(
                f"{rel_yaml}: scope must match kb.<project>.<location>.<entry_group> or projects/.../entryGroups/..."
            )
        yaml_layout = str(yaml_fm.get("layout") or "").strip()
        if yaml_layout and yaml_layout not in ("okf", "progressive_disclosure"):
            errors.append(f"{rel_yaml}: layout must be 'okf' or 'progressive_disclosure'")
        raw_ex = yaml_fm.get("catalog_exclude") if "catalog_exclude" in yaml_fm else yaml_fm.get("exclude")
        if isinstance(raw_ex, list):
            for pat in raw_ex:
                cleaned = str(pat).strip().lstrip("/")
                if cleaned and cleaned not in excludes:
                    excludes.append(cleaned)

    return kc_cfg, excludes, errors


def _is_catalog_excluded(
    md_path: Path,
    bundle_dir: Path,
    project_root: Path,
    fm: dict[str, Any],
    excludes: list[str],
) -> bool:
    """Return True when frontmatter, glob rules, or a .kc-no-export marker exclude md_path from catalog sync."""
    for publish_key in ("x-catalog-publish", "catalog_publish"):
        if fm.get(publish_key) is False or str(fm.get(publish_key, "")).strip().lower() == "false":
            return True
    cur = md_path.parent
    bundle_res = bundle_dir.resolve()
    while True:
        if (cur / ".kc-no-export").exists():
            return True
        if cur.resolve() == bundle_res or cur.parent == cur:
            break
        cur = cur.parent
    rel_bundle = md_path.relative_to(bundle_dir).as_posix()
    rel_parts = md_path.relative_to(bundle_dir).parts
    if len(rel_parts) >= 3 and rel_parts[0] == "specs" and "feedback" in rel_parts:
        return True
    rel_proj = md_path.relative_to(project_root).as_posix() if md_path.is_relative_to(project_root) else rel_bundle
    return any(fnmatch.fnmatch(rel_bundle, pat) or fnmatch.fnmatch(rel_proj, pat) for pat in excludes)


def _is_okf_blank(value: Any) -> bool:
    """OKF v0.3 §11.2: ``null``, ``""``, and ``[]`` mean an absent key."""
    return value is None or value == "" or value == []


def _okf_list(value: Any) -> list[Any]:
    """OKF v0.3 §11.2: a single item stands for a 1-item list."""
    if _is_okf_blank(value):
        return []
    return value if isinstance(value, list) else [value]


def _parse_okf_timestamp(value: Any) -> float | None:
    """Parse an OKF v0.3 §5 timestamp (date-time with offset, or ``YYYY-MM-DD`` at 00:00Z) to epoch seconds."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if _ISO_DATE_ONLY_PATTERN.match(text):
        text = f"{text}T00:00:00+00:00"
    elif not _ISO_UTC_OFFSET_PATTERN.match(text):
        return None
    try:
        return datetime.fromisoformat(text.upper().replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _okf_trust_findings(rel: str, fm: dict[str, Any]) -> list[str]:
    """Return OKF v0.3 §5.3 currency (``I204``) and open-spec trust cap (``W127``) findings for one concept."""
    generated = fm.get("generated")
    gen_text: Any = None
    if isinstance(generated, dict) and not _is_okf_blank(generated.get("at")):
        gen_text = generated.get("at")
    elif not _is_okf_blank(fm.get("timestamp")):
        gen_text = fm.get("timestamp")
    gen_at = _parse_okf_timestamp(gen_text)
    malformed_generated = gen_text is not None and gen_at is None

    events: list[tuple[str, float]] = []
    for ev in _okf_list(fm.get("verified")):
        if isinstance(ev, dict) and not _is_okf_blank(ev.get("by")):
            ev_at = _parse_okf_timestamp(ev.get("at"))
            if ev_at is not None:
                events.append((str(ev.get("by")), ev_at))
    current = [] if malformed_generated else [ev for ev in events if gen_at is None or ev[1] >= gen_at]

    findings: list[str] = []
    if events and not current:
        reason = (
            "generated.at does not parse" if malformed_generated else "each verified event is older than generated.at"
        )
        findings.append(f"{rel}: I204 no verification is current: {reason}, so the concept reads as unverified")

    is_spec = rel.split("/", 1)[0] == "specs"
    raw_status = fm.get("status")
    status = ("draft" if is_spec else "stable") if _is_okf_blank(raw_status) else str(raw_status)
    state = str(fm["state"]).strip().lower() if fm.get("state") else None
    is_open_spec = is_spec and (
        (state is not None and state in _OKF_OPEN_SPEC_STATES) or (state is None and status == "draft")
    )
    if is_open_spec and any(by.startswith("human:") for by, _ in current):
        findings.append(
            f"{rel}: W127 open working specs cannot claim human-reviewed trust until completed; "
            "consumers cap open spec trust to machine-confirmed"
        )
    return findings


def _okf_prose_lines(body: str) -> list[str]:
    """Return body lines outside CommonMark fenced/indented code, with inline code spans removed."""
    lines: list[str] = []
    fence: tuple[str, int] | None = None
    for line in body.splitlines():
        if fence is not None:
            close = _CLOSING_FENCE_PATTERN.match(line)
            if close and close.group(1)[0] == fence[0] and len(close.group(1)) >= fence[1]:
                fence = None
            continue
        opening = _OPENING_FENCE_PATTERN.match(line)
        if opening and not (opening.group(1)[0] == "`" and "`" in opening.group(2)):
            fence = (opening.group(1)[0], len(opening.group(1)))
            continue
        if line.startswith(("    ", "\t")):
            continue
        lines.append(_INLINE_CODE_PATTERN.sub("", line))
    return lines


def _repo_ref_path(ref: str) -> str:
    """Return the workspace-relative path of a ``repo:<path>[::Symbol|:start-end]`` or bare source reference."""
    clean = ref.strip().split("::", 1)[0].split("#", 1)[0].strip().removeprefix("repo:")
    clean = re.sub(r":\d+(?:-\d+)?$", "", clean)
    while clean.startswith("./"):
        clean = clean[2:]
    return clean.lstrip("/")


def _contains_xml_tag_in_strings(obj: Any) -> bool:
    """Return True if any string inside ``obj`` contains raw XML/HTML angle-bracket tags."""
    if isinstance(obj, str):
        return bool(_XML_TAG_RE.search(obj))
    if isinstance(obj, list):
        return any(_contains_xml_tag_in_strings(item) for item in obj)
    if isinstance(obj, dict):
        return any(_contains_xml_tag_in_strings(val) for val in obj.values())
    return False


def _validate_concept_frontmatter_and_truth(
    rel: str,
    fm: dict[str, Any],
    body: str,
    *,
    project_root: Path | None = None,
    check_overview_budget: bool = False,
    md_dir: Path | None = None,
    warnings_out: list[str] | None = None,
) -> list[str]:
    """Validate OKF v0.3 concept frontmatter, status/tags invariants, truth blocks, sources, and Spec/Task bodies."""
    errors: list[str] = []
    for req_key in ("type", "title", "description"):
        if not str(fm.get(req_key, "")).strip():
            errors.append(f"{rel}: missing required frontmatter key {req_key!r}")

    doc_type = str(fm.get("type", "")).strip()

    if "status" in fm:
        status_val = str(fm.get("status", "")).strip()
        if status_val not in OKF_DOCUMENT_STATUSES:
            errors.append(
                f"{rel}: invalid OKF status {status_val!r} (must be one of {sorted(OKF_DOCUMENT_STATUSES)}; "
                "workflow execution state belongs in 'state')"
            )

    if "superseded_by" in fm and fm["superseded_by"] is not None:
        sup_val = str(fm.get("superseded_by", "")).strip()
        if sup_val and str(fm.get("status", "")).strip() != "deprecated":
            errors.append(f"{rel}: superseded_by {sup_val!r} is valid only when status is 'deprecated'")

    if "stale_after" in fm and fm["stale_after"] is not None:
        stale_val = str(fm.get("stale_after", "")).strip()
        valid_stale = bool(_ISO_UTC_OFFSET_PATTERN.match(stale_val)) or (
            not check_overview_budget and bool(_ISO_DATE_ONLY_PATTERN.match(stale_val))
        )
        if stale_val and not valid_stale:
            errors.append(
                f"{rel}: stale_after {stale_val!r} must use RFC 3339 date-time with UTC offset "
                "(YYYY-MM-DDTHH:MM:SSZ or ±HH:MM, or YYYY-MM-DD when Knowledge Catalog export is off)"
            )

    if "verified" in fm and fm["verified"] is not None:
        raw_verified = fm["verified"]
        ver_items = raw_verified if isinstance(raw_verified, list) else [raw_verified]
        for idx, ver_ev in enumerate(ver_items):
            if (
                not isinstance(ver_ev, dict)
                or not str(ver_ev.get("by", "")).strip()
                or not str(ver_ev.get("at", "")).strip()
            ):
                errors.append(f"{rel}: verified[{idx}] must declare non-empty 'by' and 'at'")
            else:
                at_val = str(ver_ev.get("at", "")).strip()
                if not (_ISO_UTC_OFFSET_PATTERN.match(at_val) or _ISO_DATE_ONLY_PATTERN.match(at_val)):
                    errors.append(f"{rel}: verified[{idx}].at {at_val!r} must use RFC 3339 timestamp")

    if "contributors" in fm and isinstance(fm["contributors"], list):
        for entry in fm["contributors"]:
            if isinstance(entry, dict):
                if not str(entry.get("by", "")).strip():
                    errors.append(f"{rel}: contributor object must declare non-empty 'by' handle")
                at_val = str(entry.get("at", "")).strip()
                if at_val and not _ISO_UTC_OFFSET_PATTERN.match(at_val):
                    errors.append(f"{rel}: contributor.at {at_val!r} must use full ISO-8601 UTC timestamp")

    if check_overview_budget:
        byte_len = _html_safe_json_byte_len(body.strip())
        if byte_len > MAX_CATALOG_OVERVIEW_BYTES:
            h2s = re.findall(r"^##\s+(.+)$", body, re.MULTILINE)[:5]
            hint = f" Split on ## headings: {', '.join(h2s)}." if h2s else ""
            errors.append(
                f"{rel}: body exceeds {MAX_CATALOG_OVERVIEW_BYTES} HTML-safe JSON-escaped bytes ({byte_len}).{hint}"
            )

    if "planning_quality" in fm and fm["planning_quality"] is not None:
        pq_val = str(fm.get("planning_quality", "")).strip()
        if pq_val not in PLANNING_QUALITY_VALUES:
            errors.append(
                f"{rel}: invalid planning_quality {pq_val!r} (must be one of {sorted(PLANNING_QUALITY_VALUES)})"
            )
        elif pq_val == "degraded" and not str(fm.get("planning_degraded_reason") or "").strip():
            errors.append(f"{rel}: planning_quality is 'degraded' without non-empty planning_degraded_reason")

    if "tags" in fm:
        tags_val = fm.get("tags")
        if not isinstance(tags_val, list) or not (1 <= len(tags_val) <= 8):
            errors.append(f"{rel}: tags must be a list of 1..8 lowercase hyphenated strings")
        else:
            for raw_tag in tags_val:
                tag = str(raw_tag).strip()
                if not _TAG_SLUG_PATTERN.match(tag):
                    errors.append(f"{rel}: invalid tag {tag!r} (must be lowercase hyphenated slug)")
                elif tag in FORBIDDEN_TAG_STATE_WORDS:
                    errors.append(f"{rel}: tag {tag!r} encodes lifecycle state/status; use domain/work-kind tags")

    start_match = _TRUTH_START_PATTERN.search(body)
    end_match = _TRUTH_END_PATTERN.search(body)
    if doc_type == "Spec" and not start_match:
        errors.append(f"{rel}: Spec document must include a bounded '<!-- truth: start -->' block")
    if start_match and not end_match:
        errors.append(f"{rel}: '<!-- truth: start -->' missing matching '<!-- truth: end -->'")
    elif end_match and not start_match:
        errors.append(f"{rel}: '<!-- truth: end -->' missing matching '<!-- truth: start -->'")
    elif start_match and end_match:
        if end_match.start() < start_match.end():
            errors.append(f"{rel}: truth block end appears before start")
        else:
            inner_lines = [ln for ln in body[start_match.end() : end_match.start()].strip("\n").splitlines()]
            if len(inner_lines) > MAX_TRUTH_BLOCK_LINES:
                errors.append(
                    f"{rel}: truth block has {len(inner_lines)} lines (exceeds {MAX_TRUTH_BLOCK_LINES}-line limit)"
                )

    sources = _okf_list(fm.get("sources"))
    if doc_type == "Spec" and not sources:
        errors.append(f"{rel}: Spec document must declare non-empty OKF 'sources' provenance")
    source_ids: set[str] = set()
    for idx, src in enumerate(sources):
        if not isinstance(src, dict):
            errors.append(f"{rel}: each item in sources must be a mapping")
            continue
        src_id = str(src.get("id") or "").strip()
        if src_id:
            source_ids.add(src_id)
        src_res = str(src.get("resource") or "").strip()
        if not src_res:
            errors.append(f"{rel}: sources[{idx}] must declare 'resource'")
            continue
        if project_root is None:
            continue
        is_repo_uri = src_res.startswith("repo:")
        if not is_repo_uri and (_URI_SCHEME_PATTERN.match(src_res) or src_res.startswith("//")):
            continue
        local_rel = _repo_ref_path(src_res)
        if not local_rel:
            continue
        bundle_hit = not is_repo_uri and md_dir is not None and (md_dir / local_rel).exists()
        if not bundle_hit and not (project_root / local_rel).exists():
            errors.append(f"{rel}: cited source path {local_rel!r} does not exist under {project_root}")

    if warnings_out is not None:
        reported: set[str] = set()
        for prose in _okf_prose_lines(body):
            for label in _FOOTNOTE_REF_PATTERN.findall(prose):
                if label not in source_ids and label not in reported:
                    reported.add(label)
                    warnings_out.append(f"{rel}: W108 footnote [^{label}] has no sources entry with that id")
        warnings_out.extend(_okf_trust_findings(rel, fm))

    if doc_type == "Spec":
        unfenced = _MULTILINE_FENCE_PATTERN.sub("", body)
        for spec_heading in REQUIRED_SPEC_HEADINGS:
            if not re.search(rf"^{re.escape(spec_heading)}\s*$", unfenced, re.MULTILINE):
                errors.append(f"{rel}: missing required Spec heading {spec_heading!r}")

    if doc_type == "Task":
        errors.extend(_validate_task_blueprint_contract(rel, fm, body))

    return errors


def _validate_task_blueprint_contract(rel: str, fm: dict[str, Any], body: str) -> list[str]:
    """Validate full or compact Task worksheet headings, deferral authorization, and metadata types."""
    errors: list[str] = []
    unfenced = _MULTILINE_FENCE_PATTERN.sub("", body)
    ws_format = str(fm.get("worksheet_format", "full") or "full").strip().lower()
    if ws_format not in ("full", "compact"):
        errors.append(f"{rel}: invalid worksheet_format {ws_format!r} (expected 'full' or 'compact')")
        expected_headings = REQUIRED_TASK_HEADINGS
    elif ws_format == "compact":
        expected_headings = COMPACT_TASK_HEADINGS
    else:
        expected_headings = REQUIRED_TASK_HEADINGS

    for heading in expected_headings:
        if not re.search(rf"^{re.escape(heading)}\s*$", unfenced, re.MULTILINE):
            errors.append(f"{rel}: missing required Task blueprint heading {heading!r}")

    t_state = str(fm.get("state") or "pending").strip()
    if t_state in DEFERRED_STATES:
        errors.extend(_validate_user_deferral(rel, fm, t_state))

    if "read_set" in fm and fm["read_set"] is not None:
        read_set = fm["read_set"]
        if not isinstance(read_set, list) or not all(isinstance(item, str) for item in read_set):
            errors.append(f"{rel}: read_set must be a list of file paths")

    if "estimated_loc" in fm and fm["estimated_loc"] is not None:
        loc_val = fm["estimated_loc"]
        if not isinstance(loc_val, int) or isinstance(loc_val, bool):
            errors.append(f"{rel}: estimated_loc must be an integer")
        elif loc_val < 0:
            errors.append(f"{rel}: estimated_loc {loc_val} must be non-negative")

    return errors


def _validate_user_deferral(rel: str, fm: dict[str, Any], state_val: str) -> list[str]:
    """Require explicit user authorization whenever a task or chapter is marked deferred or skipped."""
    errors: list[str] = []
    deferred_by = str(fm.get("deferred_by") or "").strip().lower()
    deferred_reason = str(fm.get("deferred_reason") or "").strip()
    if deferred_by != "user" or not deferred_reason:
        errors.append(
            f"{rel}: state is {state_val!r} without user authorization "
            "(requires deferred_by: 'user' and non-empty deferred_reason)"
        )
    return errors


def _git_dirty_paths(git_root: Path | None) -> set[str]:
    """Return relative paths with uncommitted working-tree or staged modifications."""
    if git_root is None:
        return set()
    git_bin = shutil.which("git")
    if git_bin is None:
        return set()
    proc = subprocess.run(
        [git_bin, "-C", str(git_root), "status", "--porcelain"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        return set()
    dirty: set[str] = set()
    for line in proc.stdout.splitlines():
        if len(line) <= 3:
            continue
        raw = line[3:].strip().strip('"')
        if " -> " in raw:
            raw = raw.split(" -> ")[-1].strip().strip('"')
        clean = raw.replace("\\", "/").lstrip("./")
        if clean:
            dirty.add(clean)
    return dirty


def _has_dirty_declared_files(dirty_paths: set[str], fm: dict[str, Any]) -> bool:
    """Return True when any declared ``files`` or ``tests`` path is uncommitted in Git."""
    if not dirty_paths:
        return False
    owned: list[str] = []
    for key in ("files", "tests"):
        raw = fm.get(key)
        if isinstance(raw, list):
            owned.extend(str(item) for item in raw)
        elif isinstance(raw, str) and raw.strip():
            owned.append(raw.strip())
    for item in owned:
        clean = item.split("::", 1)[0].split("#", 1)[0].strip().lstrip("./")
        if not clean:
            continue
        for dirty in dirty_paths:
            if dirty == clean or dirty.startswith(f"{clean}/") or clean.startswith(f"{dirty}/"):
                return True
    return False


def _record_uncommitted_or_error(
    errors: list[str],
    warnings_out: list[str] | None,
    message: str,
    *,
    allow_uncommitted: bool,
) -> None:
    """Record a missing hex SHA as an error or, under ``--allow-uncommitted``, as a warning."""
    if allow_uncommitted:
        if warnings_out is not None:
            warnings_out.append(f"{message} (allowed under --allow-uncommitted)")
        return
    errors.append(message)


def _validate_flow_spec_directory(
    bundle_dir: Path,
    flow_dir: Path,
    *,
    git_root: Path | None = None,
    require_completed: bool = False,
    sha_tracking: str = "strict",
    child_specs: tuple[tuple[str, str, dict[str, Any]], ...] | list[tuple[str, str, dict[str, Any]]] = (),
    allow_uncommitted: bool = False,
    warnings_out: list[str] | None = None,
) -> list[str]:
    """Validate a single-chapter or multi-chapter specs/<flow_id>/ directory for anti-skip and review-stamp parity."""
    errors: list[str] = []
    rel_flow = flow_dir.relative_to(bundle_dir).as_posix()
    root_spec = flow_dir / "spec.md"
    if not root_spec.is_file():
        return [f"{rel_flow}: missing spec.md"]

    root_fm, root_body = _split_frontmatter(root_spec.read_text(encoding="utf-8"))
    if root_fm is None:
        return errors

    chapters_dir = flow_dir / "chapters"
    has_chapters = chapters_dir.is_dir() or root_fm.get("has_chapters") is True
    root_state = str(root_fm.get("state", "")).strip()
    root_rev_sha = str(root_fm.get("last_reviewed_commit") or "").strip()
    plan_commit = str(root_fm.get("plan_commit") or "").strip()

    if require_completed and root_state not in ("completed", "closed"):
        errors.append(f"{rel_flow}/spec.md: --require-completed failed because state is {root_state!r} != 'completed'")

    if root_state in ("completed", "closed") or require_completed:
        open_children: list[str] = []
        for child_id, child_state, child_fm in child_specs:
            if child_state in DEFERRED_STATES:
                errors.extend(_validate_user_deferral(f"specs/{child_id}/spec.md", child_fm, child_state))
            elif child_state not in ("completed", "closed"):
                open_children.append(f"{child_id} ({child_state or 'unspecified'})")
        if open_children:
            errors.append(
                f"{rel_flow}/spec.md: PRD cannot be marked 'completed' while child specs remain open: {open_children}"
            )

    if has_chapters:
        errors.extend(
            _validate_multi_chapter_flow(
                bundle_dir,
                flow_dir,
                rel_flow,
                root_fm,
                root_body,
                root_state,
                root_rev_sha,
                git_root=git_root,
                default_plan_commit=plan_commit,
                sha_tracking=sha_tracking,
                require_completed=require_completed,
                allow_uncommitted=allow_uncommitted,
                warnings_out=warnings_out,
            )
        )
        return errors

    tasks_dir = flow_dir / "tasks"
    task_errors, task_total, open_task_ids, dirty_relaxed = _validate_tasks_for_owner_spec(
        bundle_dir,
        f"{rel_flow}/spec.md",
        root_body,
        tasks_dir,
        git_root=git_root,
        plan_commit=plan_commit,
        sha_tracking=sha_tracking,
        allow_uncommitted=allow_uncommitted,
        warnings_out=warnings_out,
    )
    errors.extend(task_errors)

    if root_state in ("completed", "closed") or require_completed:
        if task_total == 0:
            errors.append(f"{rel_flow}/spec.md: cannot mark completed with zero task worksheets")
        elif open_task_ids:
            errors.append(f"{rel_flow}/spec.md: state is 'completed' while tasks remain incomplete: {open_task_ids}")
        if not _HEX_SHA_PATTERN.match(root_rev_sha):
            _record_uncommitted_or_error(
                errors,
                warnings_out,
                f"{rel_flow}/spec.md: state is 'completed' without valid hex last_reviewed_commit",
                allow_uncommitted=allow_uncommitted or dirty_relaxed,
            )
    return errors


def _validate_multi_chapter_flow(
    bundle_dir: Path,
    flow_dir: Path,
    rel_flow: str,
    root_fm: dict[str, Any],
    root_body: str,
    root_state: str,
    root_rev_sha: str,
    *,
    git_root: Path | None = None,
    default_plan_commit: str = "",
    sha_tracking: str = "strict",
    require_completed: bool = False,
    allow_uncommitted: bool = False,
    warnings_out: list[str] | None = None,
) -> list[str]:
    """Validate nested chapters/<ch_id>/ layout, 1:1 roadmap parity, anti-skip invariants, and review stamps."""
    errors: list[str] = []
    chapters_dir = flow_dir / "chapters"
    if not chapters_dir.is_dir():
        return [f"{rel_flow}: has_chapters is true but chapters/ directory is missing"]

    root_tasks_dir = flow_dir / "tasks"
    if root_tasks_dir.is_dir() and any(p.name != "index.md" for p in root_tasks_dir.glob("*.md")):
        errors.append(f"{rel_flow}: multi-chapter spec must not mix root tasks/*.md with chapters/")

    ch_index = chapters_dir / "index.md"
    ch_index_text = ""
    if not ch_index.is_file():
        errors.append(f"{rel_flow}/chapters/index.md: missing chapter catalog index.md")
    else:
        ch_index_text = ch_index.read_text(encoding="utf-8")

    ch_dirs = sorted(p for p in chapters_dir.iterdir() if p.is_dir())
    disk_ch_ids = [p.name for p in ch_dirs]
    for ch_id in disk_ch_ids:
        if not _CHAPTER_DIR_PATTERN.match(ch_id):
            errors.append(f"{rel_flow}/chapters/{ch_id}: directory name must match '^ch\\d{{2}}-[a-z0-9-]+$'")

    declared_chapters = root_fm.get("chapters")
    if isinstance(declared_chapters, list):
        declared_ids = [str(item).strip() for item in declared_chapters]
        if sorted(declared_ids) != disk_ch_ids:
            errors.append(f"{rel_flow}/spec.md: frontmatter chapters {declared_ids} != disk chapters {disk_ch_ids}")

    root_unfenced = _MULTILINE_FENCE_PATTERN.sub("", root_body)
    open_chapters: list[str] = []

    for ch_dir in ch_dirs:
        ch_id = ch_dir.name
        rel_ch = f"{rel_flow}/chapters/{ch_id}"
        if ch_index_text and ch_id not in ch_index_text:
            errors.append(f"{rel_flow}/chapters/index.md: missing entry for chapter {ch_id!r}")
        if ch_id not in root_unfenced:
            errors.append(f"{rel_flow}/spec.md: full-plan body/checklist missing chapter {ch_id!r}")

        ch_spec = ch_dir / "spec.md"
        if not ch_spec.is_file():
            errors.append(f"{rel_ch}: missing spec.md")
            open_chapters.append(ch_id)
            continue

        ch_fm, ch_body = _split_frontmatter(ch_spec.read_text(encoding="utf-8"))
        if ch_fm is None:
            open_chapters.append(ch_id)
            continue

        planning_status = str(ch_fm.get("planning_status", "complete")).strip()
        if planning_status not in ("complete", "empirical_dependent"):
            errors.append(f"{rel_ch}/spec.md: invalid planning_status {planning_status!r}")
        elif planning_status == "empirical_dependent":
            trigger = str(ch_fm.get("replan_trigger") or "").strip()
            deps = ch_fm.get("depends_on_chapters")
            if not trigger:
                errors.append(f"{rel_ch}/spec.md: empirical_dependent chapter requires non-empty replan_trigger")
            if not isinstance(deps, list) or not deps:
                errors.append(f"{rel_ch}/spec.md: empirical_dependent chapter requires non-empty depends_on_chapters")

        ch_state = str(ch_fm.get("state", "")).strip()
        ch_rev = str(ch_fm.get("last_reviewed_commit") or "").strip()
        ch_plan_commit = str(ch_fm.get("plan_commit") or default_plan_commit).strip()
        task_errors, task_total, open_tasks, ch_dirty_relaxed = _validate_tasks_for_owner_spec(
            bundle_dir,
            f"{rel_ch}/spec.md",
            ch_body,
            ch_dir / "tasks",
            git_root=git_root,
            plan_commit=ch_plan_commit,
            sha_tracking=sha_tracking,
            all_flow_task_ids=_collect_flow_task_refs(flow_dir),
            allow_uncommitted=allow_uncommitted,
            warnings_out=warnings_out,
        )
        errors.extend(task_errors)

        if ch_state in DEFERRED_STATES:
            errors.extend(_validate_user_deferral(f"{rel_ch}/spec.md", ch_fm, ch_state))
        elif ch_state in ("completed", "closed"):
            if task_total == 0:
                errors.append(f"{rel_ch}/spec.md: cannot mark chapter 'completed' with zero task worksheets")
            elif open_tasks:
                errors.append(f"{rel_ch}/spec.md: chapter is marked 'completed' while tasks remain open: {open_tasks}")
            if not _HEX_SHA_PATTERN.match(ch_rev):
                _record_uncommitted_or_error(
                    errors,
                    warnings_out,
                    f"{rel_ch}/spec.md: state is 'completed' without valid hex last_reviewed_commit",
                    allow_uncommitted=allow_uncommitted or ch_dirty_relaxed,
                )
            if not re.search(rf"^[ \t]*-[ \t]*\[[xX]\].*{re.escape(ch_id)}", root_unfenced, re.MULTILINE):
                errors.append(f"{rel_flow}/spec.md: completed chapter {ch_id!r} must be marked [x] in checklist")
        else:
            open_chapters.append(ch_id)

    seen_full_ids: dict[str, str] = {}
    for ch_dir in ch_dirs:
        tasks_sub = ch_dir / "tasks"
        if not tasks_sub.is_dir():
            continue
        for tf in sorted(p for p in tasks_sub.glob("*.md") if p.name != "index.md"):
            tfm, _ = _split_frontmatter(tf.read_text(encoding="utf-8"))
            if tfm is None:
                continue
            tid = str(tfm.get("id") or "").strip()
            if not tid:
                continue
            if tid in seen_full_ids:
                errors.append(
                    f"{rel_flow}: duplicate task id {tid!r} across chapters "
                    f"({seen_full_ids[tid]} and {ch_dir.name}/{tf.name})"
                )
            seen_full_ids[tid] = f"{ch_dir.name}/{tf.name}"

    curr_ch = str(root_fm.get("current_chapter") or "").strip()
    if root_state in ("completed", "closed") or require_completed:
        if not ch_dirs:
            errors.append(f"{rel_flow}/spec.md: cannot mark multi-chapter flow 'completed' with zero chapters")
        elif open_chapters:
            errors.append(
                f"{rel_flow}/spec.md: state is 'completed' while chapters remain open (cannot skip chapters): "
                f"{open_chapters}"
            )
        if not _HEX_SHA_PATTERN.match(root_rev_sha):
            _record_uncommitted_or_error(
                errors,
                warnings_out,
                f"{rel_flow}/spec.md: state is 'completed' without valid hex last_reviewed_commit",
                allow_uncommitted=allow_uncommitted,
            )
    elif open_chapters and curr_ch not in open_chapters:
        errors.append(
            f"{rel_flow}/spec.md: current_chapter {curr_ch!r} must reference an open chapter in {open_chapters}"
        )

    return errors


def _collect_flow_task_refs(flow_dir: Path) -> set[str]:
    """Collect all valid task identifiers and path aliases across a flow directory."""
    refs: set[str] = set()
    for tf in sorted(flow_dir.rglob("*.md")):
        if tf.parent.name != "tasks" or tf.name == "index.md":
            continue
        stem = tf.name.split("-", 1)[0]
        refs.add(stem)
        refs.add(tf.stem)
        refs.add(tf.name)
        tfm, _ = _split_frontmatter(tf.read_text(encoding="utf-8"))
        if tfm and tfm.get("id"):
            tid = str(tfm["id"]).strip()
            refs.add(tid)
            if ":" in tid:
                refs.add(tid.rsplit(":", 1)[-1])
        ch_parent = tf.parent.parent
        if ch_parent.parent.name == "chapters":
            refs.add(f"{ch_parent.name}:{stem}")
    return refs


def _validate_tasks_for_owner_spec(
    bundle_dir: Path,
    owner_rel: str,
    owner_body: str,
    tasks_dir: Path,
    *,
    git_root: Path | None = None,
    plan_commit: str = "",
    sha_tracking: str = "strict",
    all_flow_task_ids: set[str] | None = None,
    allow_uncommitted: bool = False,
    warnings_out: list[str] | None = None,
) -> tuple[list[str], int, list[str], bool]:
    """Verify chapter/spec task checklists, dependency targets, and Git file-ownership proofs."""
    errors: list[str] = []
    open_tasks: list[str] = []
    dirty_relaxed_any = False
    dirty_paths = _git_dirty_paths(git_root) if sha_tracking != "off" else set()
    if not tasks_dir.is_dir():
        return errors, 0, open_tasks, dirty_relaxed_any

    task_files = sorted(p for p in tasks_dir.glob("*.md") if p.name != "index.md")
    local_refs: set[str] = set(all_flow_task_ids or ())
    for tf in task_files:
        stem = tf.name.split("-", 1)[0]
        local_refs.update({stem, tf.stem, tf.name})
        tfm_peek, _ = _split_frontmatter(tf.read_text(encoding="utf-8"))
        if tfm_peek and tfm_peek.get("id"):
            tid_peek = str(tfm_peek["id"]).strip()
            local_refs.add(tid_peek)
            if ":" in tid_peek:
                local_refs.add(tid_peek.rsplit(":", 1)[-1])

    unfenced_owner = _MULTILINE_FENCE_PATTERN.sub("", owner_body)
    checklist_rows = [
        (m.group(1).lower(), m.group(2).strip()) for m in _CHECKLIST_LINE_PATTERN.finditer(unfenced_owner)
    ]

    for tf in task_files:
        rel_tf = tf.relative_to(bundle_dir).as_posix()
        tfm, _ = _split_frontmatter(tf.read_text(encoding="utf-8"))
        if tfm is None:
            open_tasks.append(tf.name)
            continue
        t_stem = tf.name.split("-", 1)[0]
        t_id = str(tfm.get("id") or t_stem).strip()
        t_state = str(tfm.get("state") or "pending").strip()
        t_commit = str(tfm.get("commit") or "").strip()

        deps = tfm.get("depends_on")
        if isinstance(deps, list):
            for raw_dep in deps:
                dep_str = str(raw_dep).strip()
                if dep_str and dep_str not in local_refs:
                    errors.append(f"DANGLING_TASK_DEP: {rel_tf} depends_on unknown target {dep_str!r}")

        errors.extend(_validate_task_claim_fields(rel_tf, tfm))

        if t_state in OPEN_TASK_STATES:
            open_tasks.append(tf.name)

        expected_mark = _expected_checklist_marker(t_state)
        if t_state in ("completed", "closed"):
            if not _HEX_SHA_PATTERN.match(t_commit):
                has_dirty = _has_dirty_declared_files(dirty_paths, tfm)
                if has_dirty:
                    dirty_relaxed_any = True
                _record_uncommitted_or_error(
                    errors,
                    warnings_out,
                    f"{rel_tf}: state is {t_state!r} without valid hex commit SHA",
                    allow_uncommitted=allow_uncommitted or has_dirty,
                )
            elif git_root is not None and sha_tracking != "off":
                errors.extend(
                    _verify_task_git_ownership(
                        rel_tf,
                        tfm,
                        t_commit,
                        git_root,
                        plan_commit,
                        sha_tracking=sha_tracking,
                    )
                )

        matched_row = _match_checklist_row(checklist_rows, tf.name, t_id, t_stem)
        if matched_row is None:
            errors.append(f"{owner_rel}: checklist missing entry for task worksheet {tf.name!r}")
            continue

        actual_mark, rest_text = matched_row
        if actual_mark != expected_mark:
            errors.append(
                f"{owner_rel}: task {tf.name!r} has checklist marker [{actual_mark}] "
                f"but worksheet state {t_state!r} requires [{expected_mark}]"
            )
        elif expected_mark == "x" and sha_tracking == "strict" and _HEX_SHA_PATTERN.match(t_commit):
            sha_match = _CHECKLIST_SHA_PATTERN.match(rest_text)
            if sha_match:
                c_sha = sha_match.group(1)
                if not (t_commit.startswith(c_sha) or c_sha.startswith(t_commit)):
                    if not (git_root is not None and _shas_represent_same_change(git_root, t_commit, c_sha)):
                        errors.append(
                            f"{owner_rel}: task {tf.name!r} commit {t_commit!r} mismatches checklist SHA {c_sha!r}"
                        )

    return errors, len(task_files), open_tasks, dirty_relaxed_any


def _read_sha_tracking_mode(project_root: Path) -> str:
    """Resolve workflow_preferences.sha_tracking (or top-level sha_tracking) from setup-state.json."""
    setup_path = project_root / ".agents" / "setup-state.json"
    if not setup_path.is_file():
        return "strict"
    try:
        data = json.loads(setup_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "strict"
    if not isinstance(data, dict):
        return "strict"
    raw = data.get("sha_tracking")
    if raw is None and isinstance(data.get("workflow_preferences"), dict):
        raw = data["workflow_preferences"].get("sha_tracking")
    val = str(raw or "strict").strip().lower()
    return val if val in ("strict", "advisory", "off") else "strict"


def _is_gitignored(git_bin: str, git_root: Path, rel_path: str) -> bool:
    """Return True when git_root's ignore rules exclude rel_path from commit tracking."""
    proc = subprocess.run(
        [git_bin, "-C", str(git_root), "check-ignore", "-q", "--", rel_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    return proc.returncode == 0


def _git_commit_patch_id(git_bin: str, git_root: Path, commit_sha: str) -> str:
    """Compute stable git patch-id for commit_sha or return empty string."""
    diff_proc = subprocess.run(
        [git_bin, "-C", str(git_root), "diff-tree", "--no-ext-diff", "-p", "--root", commit_sha],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if diff_proc.returncode != 0 or not diff_proc.stdout.strip():
        return ""
    pid_proc = subprocess.run(
        [git_bin, "patch-id", "--stable"],
        input=diff_proc.stdout,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if pid_proc.returncode != 0 or not pid_proc.stdout.strip():
        return ""
    return pid_proc.stdout.strip().split()[0]


def _git_is_ancestor(git_bin: str, git_root: Path, ancestor: str, descendant: str) -> bool:
    """Return True when ancestor is reachable from descendant in git_root."""
    proc = subprocess.run(
        [git_bin, "-C", str(git_root), "merge-base", "--is-ancestor", ancestor, descendant],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    return proc.returncode == 0


def _shas_represent_same_change(git_root: Path, sha_a: str, sha_b: str) -> bool:
    """Return True when two SHAs share a stable patch-id or one was rewritten off HEAD ancestry."""
    git_bin = shutil.which("git")
    if git_bin is None:
        return False
    a_exists = (
        subprocess.run(
            [git_bin, "-C", str(git_root), "cat-file", "-e", f"{sha_a}^{{commit}}"],
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )
    b_exists = (
        subprocess.run(
            [git_bin, "-C", str(git_root), "cat-file", "-e", f"{sha_b}^{{commit}}"],
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )
    if a_exists and b_exists:
        pid_a = _git_commit_patch_id(git_bin, git_root, sha_a)
        pid_b = _git_commit_patch_id(git_bin, git_root, sha_b)
        return bool(pid_a and pid_a == pid_b)
    return _git_is_ancestor(git_bin, git_root, sha_a, "HEAD") != _git_is_ancestor(git_bin, git_root, sha_b, "HEAD")


def _verify_task_git_ownership(
    rel_tf: str,
    tfm: dict[str, Any],
    commit_sha: str,
    git_root: Path,
    plan_commit: str,
    *,
    sha_tracking: str = "strict",
) -> list[str]:
    """Verify a completed task's recorded Git commit touched at least one declared non-ignored path."""
    declared_paths: list[str] = []
    for key in ("files", "tests"):
        raw_list = tfm.get(key)
        if isinstance(raw_list, list):
            for entry in raw_list:
                cleaned = str(entry).split("::", 1)[0].strip().strip("/")
                if cleaned:
                    declared_paths.append(cleaned)
    if not declared_paths:
        return []

    git_bin = shutil.which("git")
    if git_bin is None:
        return []

    exists_proc = subprocess.run(
        [git_bin, "-C", str(git_root), "cat-file", "-e", f"{commit_sha}^{{commit}}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if exists_proc.returncode != 0:
        if sha_tracking == "advisory":
            return []
        return [f"{rel_tf}: recorded commit {commit_sha!r} does not exist in Git history"]

    touched = _git_changed_files(git_bin, git_root, commit_sha, plan_commit)
    if any(decl in touched for decl in declared_paths):
        return []

    non_ignored = [decl for decl in declared_paths if not _is_gitignored(git_bin, git_root, decl)]
    if not non_ignored:
        return []
    if not any(decl in touched for decl in non_ignored):
        return [f"{rel_tf}: commit {commit_sha!r} modified none of the task's declared files/tests {non_ignored}"]
    return []


def _git_changed_files(git_bin: str, git_root: Path, commit_sha: str, plan_commit: str) -> set[str]:
    """Collect normalized relative paths touched by ``commit_sha`` (and ``plan_commit..commit_sha`` when valid)."""
    changed: set[str] = set()
    single = subprocess.run(
        [git_bin, "-C", str(git_root), "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", commit_sha],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if single.returncode == 0:
        changed.update(ln.strip() for ln in single.stdout.splitlines() if ln.strip())

    if _HEX_SHA_PATTERN.match(plan_commit):
        anc = subprocess.run(
            [git_bin, "-C", str(git_root), "merge-base", "--is-ancestor", plan_commit, commit_sha],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if anc.returncode == 0:
            span = subprocess.run(
                [git_bin, "-C", str(git_root), "diff", "--name-only", f"{plan_commit}..{commit_sha}"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            if span.returncode == 0:
                changed.update(ln.strip() for ln in span.stdout.splitlines() if ln.strip())
    return changed


def _validate_task_claim_fields(rel_tf: str, tfm: dict[str, Any]) -> list[str]:
    """Validate task ``claimed_by`` and ``claimed_at`` frontmatter fields while preserving legacy strings."""
    errors: list[str] = []
    if "claimed_by" in tfm and tfm["claimed_by"] is not None:
        claimed_by = tfm["claimed_by"]
        if not isinstance(claimed_by, str) or not claimed_by.strip():
            errors.append(f"{rel_tf}: claimed_by must be null or a non-empty string")
        elif ":" in claimed_by:
            parts = [part.strip() for part in claimed_by.split(":")]
            if parts[0].lower() in KNOWN_CLAIM_HARNESSES and (len(parts) < 2 or not parts[1]):
                errors.append(
                    f"{rel_tf}: structured claimed_by {claimed_by!r} must match "
                    "'<harness>:<session_id>[:<role_or_worktree>]'"
                )

    if "claimed_at" in tfm and tfm["claimed_at"] is not None:
        claimed_at = tfm["claimed_at"]
        if isinstance(claimed_at, str) and claimed_at.strip():
            raw_ts = claimed_at.strip()
            if raw_ts.endswith("Z"):
                raw_ts = f"{raw_ts[:-1]}+00:00"
            try:
                datetime.fromisoformat(raw_ts)
            except ValueError:
                errors.append(f"{rel_tf}: claimed_at {claimed_at!r} must be a valid ISO-8601 UTC timestamp")
        elif not isinstance(claimed_at, datetime):
            errors.append(f"{rel_tf}: claimed_at must be null or a valid ISO-8601 UTC timestamp")
    return errors


def _expected_checklist_marker(task_state: str) -> str:
    """Return the spec.md checklist character corresponding to ``task_state``."""
    if task_state in ("completed", "closed"):
        return "x"
    if task_state in ("deferred", "skipped"):
        return "-"
    if task_state == "in_progress":
        return "~"
    if task_state == "blocked":
        return "!"
    return " "


def _match_checklist_row(
    checklist_rows: list[tuple[str, str]],
    task_filename: str,
    task_id: str,
    task_stem: str,
) -> tuple[str, str] | None:
    """Find the checklist `(marker, text)` tuple referencing ``task_filename``, ``task_id``, or ``task_stem``."""
    for mark, rest in checklist_rows:
        stripped_rest = _CHECKLIST_SHA_PATTERN.sub("", rest).lstrip()
        if (
            f"tasks/{task_filename}" in rest
            or f"({task_filename})" in rest
            or stripped_rest.startswith(f"{task_id} ")
            or stripped_rest.startswith(f"{task_id}:")
            or stripped_rest.startswith(f"{task_stem} ")
            or stripped_rest.startswith(f"{task_stem}:")
        ):
            return mark, rest
    return None


def _split_frontmatter(text: str) -> tuple[dict[str, Any] | None, str]:
    """Parse leading YAML frontmatter using pure Python stdlib and return ``(frontmatter_dict, markdown_body)``."""
    normalized = text.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        return None, normalized
    end_idx = normalized.find("\n---\n", 4)
    if end_idx == -1:
        return None, normalized
    raw_yaml = normalized[4:end_idx]
    body = normalized[end_idx + 5 :]
    parsed = _parse_simple_yaml(raw_yaml)
    return parsed, body


def _parse_scalar(val: str) -> Any:
    """Parse a scalar YAML value into a Python bool, int, list, dict, or str."""
    stripped = val.strip()
    if not stripped:
        return ""
    if stripped in ("true", "True"):
        return True
    if stripped in ("false", "False"):
        return False
    if stripped in ("null", "None", "~"):
        return None
    if (stripped.startswith('"') and stripped.endswith('"')) or (stripped.startswith("'") and stripped.endswith("'")):
        return stripped[1:-1]
    if stripped.startswith("[") and stripped.endswith("]"):
        inner = stripped[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(item) for item in inner.split(",")]
    if stripped.startswith("{") and stripped.endswith("}"):
        inner = stripped[1:-1].strip()
        result: dict[str, Any] = {}
        if not inner:
            return result
        for pair in inner.split(","):
            if ":" in pair:
                k, v = pair.split(":", 1)
                result[k.strip()] = _parse_scalar(v)
        return result
    unsigned = stripped[1:] if stripped.startswith("-") else stripped
    if unsigned == "0" or (unsigned.isdigit() and not unsigned.startswith("0")):
        return int(stripped)
    return stripped


def _parse_simple_yaml(raw_yaml: str) -> dict[str, Any]:
    """Parse YAML frontmatter mappings, lists of scalars, and lists of mappings using stdlib."""
    result: dict[str, Any] = {}
    duplicates: list[str] = []
    current_key: str | None = None
    current_list: list[Any] | None = None
    current_dict_item: dict[str, Any] | None = None

    for raw_line in raw_yaml.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        line = raw_line.strip()

        if indent == 0 and ":" in line and not line.startswith("-"):
            current_dict_item = None
            current_list = None
            key, val_part = line.split(":", 1)
            current_key = key.strip()
            if current_key in result and current_key not in duplicates:
                duplicates.append(current_key)
            val_str = val_part.strip()
            if val_str:
                result[current_key] = _parse_scalar(val_str)
            else:
                current_list = []
                result[current_key] = current_list
        elif current_key is not None and line.startswith("- "):
            if current_list is None:
                current_list = []
                result[current_key] = current_list
            item_body = line[2:].strip()
            if ":" in item_body and not (item_body.startswith('"') or item_body.startswith("'")):
                k, v = item_body.split(":", 1)
                current_dict_item = {k.strip(): _parse_scalar(v)}
                current_list.append(current_dict_item)
            else:
                current_dict_item = None
                current_list.append(_parse_scalar(item_body))
        elif indent > 0 and current_dict_item is not None and ":" in line:
            k, v = line.split(":", 1)
            current_dict_item[k.strip()] = _parse_scalar(v)
        elif indent > 0 and current_key is not None and ":" in line:
            existing = result.get(current_key)
            if not isinstance(existing, dict):
                existing = {}
                result[current_key] = existing
            k, v = line.split(":", 1)
            existing[k.strip()] = _parse_scalar(v)

    if duplicates:
        result["__duplicate_keys__"] = duplicates
    return result


if __name__ == "__main__":
    raise SystemExit(main())
