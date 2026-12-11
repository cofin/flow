# Skills, Subagents, `.agents/`, & MCP Limits

Author skills, subagents, local `.agents/` directories, and MCP configurations for Google Antigravity, Claude Code, Codex CLI, Cursor, OpenCode V2, and VS Code.

## How Harnesses Use Local `.agents/` Folders

### 1. Project-Local Skills (`.agents/skills/`)

- **Native `.agents/skills/<name>/SKILL.md` Discovery**:
  Google Antigravity (`agy`), Codex CLI (`codex`), Cursor (`cursor`), OpenCode V2 (`opencode`), and VS Code (`code`) all natively discover project-local skills in `.agents/skills/<name>/SKILL.md`.
- **Claude Code Compatibility**:
  Claude Code discovers project-local skills from `.claude/skills/<name>/SKILL.md`. If a project uses Claude Code alongside `.agents/skills/`, either symlink `.claude/skills` &rarr; `../.agents/skills` or load the `.agents/skills/index.md` catalog at `SessionStart`.
- **Recommended Project-Local Skill Layout**:

  ```text
  .agents/skills/
  ├── index.md                                     # Concise catalog of project-local skills & triggers
  ├── <domain>/
  │   ├── SKILL.md                                 # Domain architecture & implementation rules (< 24 KB)
  │   └── references/
  │       ├── checklist.md                         # High-signal engineering checklist
  │       └── false-positive-suppressions.md       # Known safe patterns reviewers must not flag
  └── review-<domain>/
      ├── SKILL.md                                 # Independent review lens for specs & diffs (< 24 KB)
      └── references/
          ├── checklist.md
          └── false-positive-suppressions.md
  ```

### 2. Project-Local Subagents (`.agents/agents/`, `.codex/agents/`, `.claude/agents/`)

- **Google Antigravity**: Loads `.agents/agents/<name>.md` and `.agents/agents/<name>/agent.md` (plus `_agents/agents/`).
- **Codex CLI**: Loads `.codex/agents/<name>.toml` recursively in trusted projects (Codex plugins cannot register custom subagents via the plugin loader, so project-local `.codex/agents/*.toml` or `~/.codex/agents/*.toml` is required).
- **Cursor**: Loads `.cursor/agents/*.md` plus compatibility `.claude/agents/*.md` and `.codex/agents/`.
- **Claude Code & VS Code**: Load `.claude/agents/*.md` (and `.github/agents/*.agent.md` in VS Code).
- **OpenCode V2**: Loads `.opencode/agents/*.md` or registers `.agents/agents/*.md` dynamically via `ctx.agent.transform` inside `.opencode/plugins/<name>.js`.
- **Mirroring**: Run `flow agents sync` after changing `.agents/agents/`. It writes generated pointer subagents for every `.agents/agents/*.md` into `.claude/agents/`, `.codex/agents/`, `.cursor/agents/`, and `.github/agents/` (skipped when `.claude/agents/` covers VS Code), and keeps them out of Git through `info/exclude`.

### 3. Project-Local Rules & Instructions (`AGENTS.md` & `.agents/rules/`)

- **Universal Baseline (`AGENTS.md`)**:
  All six harnesses natively read `AGENTS.md` at the repository root (and nested directory `AGENTS.md` files).
  - Never place a `CLAUDE.md` file alongside `AGENTS.md` unless `CLAUDE.md` imports `@AGENTS.md`. Claude Code suppresses `AGENTS.md` when `CLAUDE.md` exists, while Cursor loads both and duplicates prompt tokens.
- **Scoped Rules (`.agents/rules/*.md` & `.cursor/rules/*.mdc`)**:
  - In Google Antigravity, `.agents/rules/*.md` supports YAML frontmatter `trigger: always_on | model_decision | glob | manual` (with `globs:` and `description:`).
  - In Cursor, `.cursor/rules/*.mdc` (or `.md`) supports `alwaysApply: true|false`, `globs:`, and `description:`.

### 4. Project-Local & Plugin MCP Configurations

Each harness reads MCP server definitions from a distinct file and applies different variable expansion and tool-name length rules:

| Harness | Local Project MCP File | Plugin MCP File | Variable Expansion | Tool Naming & Length Limit |
| --- | --- | --- | --- | --- |
| **Google Antigravity** | `.agents/mcp_config.json` (or `~/.gemini/antigravity/mcp_config.json`) | Root `mcp_config.json` | Expands `${PLUGIN_ROOT}` and `${PLUGIN_DATA}` in `args`, `env`, `cwd` only (**never** in `command`) | `mcp_<pluginDir>_<server>_<tool>` — **strict `<= 64` char limit** (`^[a-zA-Z0-9_-]{1,64}$`); longer names are silently force-disabled |
| **Claude Code** | Root `.mcp.json` (`mcpServers`) | `.mcp.json` or inline `mcpServers` in `.claude-plugin/plugin.json` | Expands `${CLAUDE_PLUGIN_ROOT}` and `${CLAUDE_PLUGIN_DATA}` | `mcp__plugin_<plugin>_<server>__<tool>` (or `mcp__<server>__<tool>`) — **`<= 128` char limit**; longer names are dropped |
| **Codex CLI** | Root `.mcp.json` or `[mcp_servers.<name>]` in `.codex/config.toml` | `.mcp.json` or inline `mcpServers` in `.codex-plugin/plugin.json` | No `${PLUGIN_ROOT}` expansion in `.mcp.json`; resolves relative `"cwd": "."` against plugin root | `mcp__<server>__<tool>` (sanitized to `[A-Za-z0-9_]`) — **`<= 128` bytes**; longer names get truncated + 12-hex SHA-1 suffix |
| **Cursor** | `.cursor/mcp.json` (`mcpServers`) | Root `mcp.json` or `mcpServers` in `.cursor-plugin/plugin.json` | Expands `${workspaceFolder}`, `${CURSOR_PLUGIN_ROOT}`, and `${CLAUDE_PLUGIN_ROOT}` (not `${PLUGIN_ROOT}`) | `<server>` + `<tool>` — **strict `<= 59` char limit**; longer names are filtered out with a warning |
| **OpenCode V2** | `opencode.json` (`mcp.servers.<name>`) | `ctx.mcp.transform` in `.opencode/plugins/<name>.js` | Relative `cwd` resolves from workspace | In Code Mode (`codemode: true`), called as `tools.<server>.<tool>()`; with `codemode: false`, `<server>_<tool>` (`<= 64` chars on Bedrock) |
| **VS Code** | `.vscode/mcp.json` (`servers` key) | Inline `mcpServers` in `.claude-plugin/plugin.json` or `.mcp.json` | Expands `${workspaceFolder}`, `${CLAUDE_PLUGIN_ROOT}`, `${PLUGIN_ROOT}` | `mcp_<serverInfo.name, <=13 chars>_<tool>` — truncated at **`64` chars** |

**MCP Best Practices**:

- Keep plugin directory names (`<= 12` chars), server keys (`<= 12` chars), and tool names (`<= 30` chars) short so `mcp_<plugin>_<server>_<tool>` stays well under Cursor's `59`-character and Antigravity's `64`-character limits.
- In Antigravity `mcp_config.json`, always put the bare executable name (`"command": "uv"` or `"command": "sh"`) in `command` and place `${PLUGIN_ROOT}/...` paths inside `args` or `cwd`.

### 5. Cross-Harness Skill Display, Namespacing & Explicit Triggers

Harnesses display and invoke plugin skills with distinct sigils and namespace prefixes:

| Harness | UI Picker & Display | Explicit Plugin Skill Trigger | Notes |
| --- | --- | --- | --- |
| **Google Antigravity** | Bare `name` under plugin `displayName` card | **`/<skill>`** (e.g., `/flow-setup`; `/flow:flow-setup` on collision) | Progressive disclosure via `description` (`< 24,000` bytes) |
| **Claude Code** | Always `<plugin>:<skill>` | **`/<plugin>:<skill>`** (e.g., `/flow:flow-setup`) | Supports `user-invocable` and `disable-model-invocation` |
| **Codex CLI** | `$<plugin>:<skill>` in `/skills` & `$` picker | **`$<plugin>:<skill>`** (e.g., `$flow:flow-setup`) | `$` sigil only; `/` is reserved for built-in CLI commands |
| **Cursor** | Bare `/<skill>` with plugin badge | **`/<skill>`** (e.g., `/flow-setup`) | `/` picker invokes skills; `@` is for files/rules, not skills |
| **OpenCode V2** | Registered `{ id, name }` (`ctx.skill.transform`) | Native `skill` tool (or `/<skill>` via `ctx.command.transform`) | Auto-triggered by `description` |
| **VS Code / Copilot** | Always `<plugin>:<skill>` in Chat `/` picker | **`/<plugin>:<skill>`** (e.g., `/flow:flow-setup`) | Supports `user-invocable` and `disable-model-invocation` |

Never emit unregistered `/<plugin>:<verb>` slash commands; map every prompt to a real registered skill name via `sidecars/studio/core/harness-skills.mjs`.

## Progressive-Disclosure Skill Rules (`SKILL.md`)

1. **`24,000`-Byte (`24 KB`) Hard Cap**:
   Google Antigravity truncates `SKILL.md` files past `24,000` bytes (`MaxWorkflowContentBytes = 24000`), silently dropping `Guardrails` and `Validation` sections at the bottom of oversized files. Keep `SKILL.md` under `200` lines and `< 24,000` bytes.
2. **Frontmatter Contract**:
   `name` must match the parent directory slug; `description` must start with `Use when ...` and stay `<= 500` characters.

## Universal Subagent Format (`agents/*.md` & `.agents/agents/*.md`)

```yaml
---
name: api-reviewer
description: "Review an exact Git range for API contract conformance, correctness, and verification depth."
model: inherit
mainAgent: false
subagent: true
readonly: true
commandExecutionPolicy: sandbox
skills:
  - api
  - review-api
disallowedTools:
  - Agent
  - Edit
  - Write
  - MultiEdit
  - NotebookEdit
---
```

- **Read-Only Enforcement by Harness**:
  - **Claude Code**: Enforces `disallowedTools`; include `Agent` so read-only subagents cannot spawn write-enabled child subagents.
  - **Google Antigravity**: Does not enforce `readonly` or `disallowedTools` in custom agent frontmatter; omitting `tools` keeps the default set, so read-only rules are prompt-enforced unless paired with an explicit `tools` allowlist.
  - **VS Code**: Ignores `disallowedTools`; requires an explicit `tools` allowlist for hard write blocking.
  - **Cursor**: Plugin subagents ignore `readonly: true` (`permissionMode: readonly` blocks MCP tools where enforced).
  - **Codex CLI**: Declares `sandbox_mode = "read-only"` in `.codex/agents/*.toml` for read-only subagents alongside `developer_instructions`.

- **Top-Level H1 (`# `) Headings**: Antigravity splits subagent bodies only on H1 (`# Header`) lines, while `##` headings collapse into one fallback block. Use `# Role & Identity`, `# Responsibilities`, `# Verification & Constraints`, and `# Output Contract`, with `###` subsections.
- **`mainAgent: false` + `subagent: true`**: Keeps specialized reviewers and executors out of the primary top-level agent dropdown while keeping them invokable via `invoke_subagent` and `run_workflow`.
- **Lean Subagent Prompt & Preload Budgets**: Omit multi-skill `skills:` arrays on leaf subagents unless one focused policy is required. Claude Code eagerly injects every listed `SKILL.md` into Turn 1, inflating context; pass a single compact schema card on disk instead.
- **YAML List `tools` / `disallowedTools`**: Never use comma-separated strings (`tools: Read, Grep`), which fail YAML list parsing in Antigravity. Omit `tools:` in universal `agents/*.md` files so Claude Code and Cursor inherit parent tools. On Google Antigravity, pass `type_name="self"` with the on-disk `agents/<role>.md` path so write and shell tools stay available.
- **Valid `model` Values & Dynamic Call-Site Routing**: Keep `model: inherit` in universal `agents/*.md` frontmatter. Resolve live `(model, effort)` routes and materialized profiles via `flow models` (`bin/flow.mjs`, with `sidecars/studio/flow-cli.mjs` kept as a JSON wrapper, [`orchestration.md`](../../flow/references/orchestration.md)).
  - **Strongest Model vs. Execution Workers**: Planning, spec review, trade-off committees, and bug diagnosis require the `strong` model role (stamping `planning_quality: degraded` on fallback). Implementation tasks with compact briefs route to `standard` or `fast`, while narrow reads route to `light` or `flow`.
  - **Ephemeral Profile Materialization**: `flow models materialize --ws <ws> --harness <h>` writes gitignored native role profiles (`.agents/agents/flow-model-*.md`, `.claude/agents/flow-model-*.md`, `.codex/agents/flow-model-*.toml`, `.cursor/agents/flow-model-*.md`, and `.github/agents/flow-model-*.agent.md`). Keep `<= 4` workers per parallel step when dispatching from the Coordinator.

## Google Antigravity `run_workflow` Script Rules

Prefer invoking shipped workflows (`workflows/flow-spec-planning/workflow.py`, `workflows/flow-scout/workflow.py`, `workflows/flow-chapter-pipeline/workflow.py`, `workflows/flow-dual-review/workflow.py`) via `run_workflow(ScriptPath=..., Args={...})`. Whenever authoring a custom `run_workflow` script:

1. **Top-Level `await`, Zero Bare `return`**: Scripts compile with `PyCF_ALLOW_TOP_LEVEL_AWAIT` at module scope; a top-level `return` raises `SyntaxError`. Emit structured JSON output with `print(json.dumps(report))`.
2. **Mandatory `schema=` and `type_name="self"`**: Every `agent(...)` call requires a JSON `schema` (`ValueError: agent: schema is required` when omitted) and `type_name="self"` so write and shell tools are inherited.
3. **Always `await` `parallel(...)` and `pipeline(...)` with Budgets**: Wrap worker calls in `with_budget(agent(...), max_tokens=..., timeout=...)` and `await parallel(items, fn)` / `await pipeline(items, fn)`:

   ```python
   import json

   ITEM_SCHEMA = {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}
   results = await parallel(
       items,
       lambda item: with_budget(
           agent(
               f"Inspect `{item}` in read-only mode without BypassSandbox.",
               schema=ITEM_SCHEMA,
               role=f"Inspect {item}",
               type_name="self",
               workspace="inherit",
               model="flash",
           ),
           max_tokens=100000,
           timeout=300,
       ),
   )
   print(json.dumps(results))
   ```

4. **Zero Interactive Prompts Inside Workflows**: Background workflow agents cannot prompt the user. Instruct them never to set `BypassSandbox: true`, never to run network-fetching `npx --yes` wrappers, and to defer `git commit` to the coordinator (`commit_deferred_to_coordinator: true`) if `.git/` is read-only.
