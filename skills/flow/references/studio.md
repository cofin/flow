# Flow Studio & Extensions

Flow Studio is a companion UI and editor integration for specs, chapter progress, line-anchored review comments, bundle notes, and cross-harness runs. It needs no Python, DuckDB, or database by default.

## Working with a spec

Studio opens the active document. Use Edit beside a heading for a section, Source for Markdown and Changes to compare a draft with disk. Saving returns the plan to draft. Review the saved revision before resuming execution. The Graph view shows dependencies and the critical path. Open Actions to find operations and preview the message to your agent.

Antigravity Apps advertising MCP UI entrypoints offer Flow Studio in the side panel and full page. The inline status card works separately. Sandboxed MCP views recover drafts from the Flow configuration directory under `drafts/`. Other views use session storage where available. Remote and historical documents remain read-only.

## Where Specs Come From

- **Working tree**: `<bundle-root>/specs/` is read straight from disk on every view.
- **Spec branch**: the one branch named by `spec_branch` in `setup-state.json` (default `flow-specs`) is read when it exists, with one `ls-tree` and one batched `cat-file` per commit, memoized in memory by commit SHA.
- **Other branches**: loaded only on an explicit request (`flow_spec_branches`, `/api/spec-branches`, `flow status --branches`). Nothing polls them.
- **No database by default**: Studio keeps no on-disk cache. DuckDB search is opt-in (`FLOW_ENABLE_DUCKDB=1`).

## Host Surfaces

1. **Google Antigravity Sidecar (`sidecars/studio/sidecar.json` + `main.mjs`)**: The Studio UI for Antigravity App and Antigravity Web (`hub`): Flow Companion (`AUX_PANE`) and Flow Studio (`SIDEBAR`). Reads use `GET`; identical concurrent reads share one computation; polls send the last etag and pause while hidden. Writes use the sidecar token; a pane without one reads normally and says so when a write is refused. The sidecar runs sandboxed, reaching only loopback, Dataplex, `models.dev`, and GitHub over HTTP.
2. **MCP Tools (`mcp_config.json` + `mcp-server.mjs`)**: Agent tools (`flow_status`, `flow_preflight`, `flow_tasks`, `flow_sync`, `flow_spec_branches`, `flow_spec_feedback`, `flow_spec_pr`, `flow_plan_strong`, `flow_verify_strong`) plus the inline `flow_status` card (`ui://flow/status-card.html`). The bundled server leaves both Studio views to the native sidecar. A standalone MCP server can provide the views when the host requests them. Clients without MCP Apps receive plain JSON. `flow_okf` `bundle_dir` and Studio `/api/okf-*` paths must resolve, symlinks included, inside the workspace or one of its linked worktrees.
3. **Standalone Loopback Server (`npx --yes --package github:cofin/flow flow-studio` / `make studio`)**: Binds `127.0.0.1` (`--port 0` or `$FLOW_STUDIO_PORT`) with Server-Sent Events (`/api/events`) for Claude Code, Codex CLI, OpenCode V2, or a browser tab. Requests must name the loopback host; `POST /api/*` and `POST /a2a` also need `Content-Type: application/json`, a same-origin or absent `Origin`, and the per-launch `X-Flow-Studio-Token` (carried by the dashboard page; set `FLOW_STUDIO_TOKEN` to choose it).
4. **VS Code & Cursor Extension (`vscode-extension/`)**:
   - **Inline Spec Review (`CommentController`)**: Add, reply to, resolve, and reopen review threads in the gutter of `.agents/bundles/specs/**/*.md` and bundle notes, stored in `<git-common-dir>/spec-feedback/` and sent to `/flow revise`.
   - **Status Bar, Specs & Tasks Tree, CodeLenses**: Active spec progress and open notes, Active Work, Specifications and Review trees, and `spec.md` CodeLenses (`Implement`, `Review`, `Sync`, `Revise`, `Open in Flow Studio`). Activation only registers views and commands; spec files refresh on a debounced watcher. The Studio webview and its backing service start the first time you open them.
   - **Installation**: `npx --yes --package github:cofin/flow flow-studio-vscode [--target vscode|cursor|windsurf|positron]` (or `make install-vscode` from a checkout) installs the `.vsix` with each editor CLI on `PATH` (`code --install-extension`). Run it from a Remote-SSH / WSL terminal to install on the remote host. `SessionStart` updates existing installs in the background.

## Spec Review & Authoring Loop

- **Create Spec / PRD (`+ New Spec`)**: Scaffolds `.agents/bundles/specs/<flow_id>/spec.md` (and optional `chapters/` directory) on disk and dispatches `/flow spec` or `/flow prd` to plan the full spec.
- **Line-Anchored Review Comments & Multi-Branch Sync**: Attach review notes in VS Code gutters or Flow Studio's `Reader` / `Source` views. Notes store under `<git-common-dir>/spec-feedback/<flow_id>/<author_slug>.json` (with `<spec_dir>/feedback/` fallback outside Git), merge across sibling stores, sync with spec PRs (`flow spec pr`), and dispatch `/flow revise`.

## Instant Bundle Search & Optional DuckDB Catalog (`flow-catalog`)

Markdown files under `.agents/bundles/` remain the single source of truth.
By default, Flow Studio and the VS Code extension use the zero-Python **pure-Node BM25 + bundle-graph** engine (`sidecars/studio/knowledge/catalog.mjs`) for instant local/sibling search, reverse provenance, and citation drift checks.

Optional **DuckDB + EmbeddingGemma** hybrid semantic search (`tools/catalog/`) and Google Knowledge Catalog (`kcmd`) compatibility remain available strictly as opt-in features (`FLOW_ENABLE_DUCKDB=1` or explicit CLI invocation):

```bash
uv sync --group catalog
FLOW_ENABLE_DUCKDB=1 uv run flow-catalog index .
FLOW_ENABLE_DUCKDB=1 uv run flow-catalog search "hybrid catalog" --mode hybrid
```

## Native Python Runner Detection

Flow Studio probes target workspaces in priority order (`uv.lock` &rarr; `[tool.hatch]` &rarr; `pdm.lock` &rarr; `poetry.lock` &rarr; `Pipfile.lock` &rarr; `.venv` &rarr; `python3`) to run `[project.scripts]` entrypoints without publishing to PyPI.

## Cross-Harness Execution Modes & Loopback A2A

When dispatching a task or second-opinion review to `claude`, `codex`, `opencode`, `cursor-agent`, or `agy`, pick the execution mode via `flow.executionMode` or the per-dispatch toggle:

| Mode | Workspace Isolation | Best For |
| --- | --- | --- |
| `direct-workspace` (Default) | Runs in the repository root with an advisory active-writer banner if another turn is mid-flight | Sequential implementation and interactive handoffs across harnesses |
| `worktree-isolated` | Creates a temporary Git worktree under `.agents/scratch/worktrees/<harness>-<runId>/` | Parallel cross-harness tasks without index or working-tree collisions |
| `read-only` | Enforces read-only sandbox flags (`--sandbox read-only` / disallowed write tools) | Cross-model spec critiques and independent code reviews |

The standalone Studio server also exposes a loopback-only **A2A v1** facade (`GET /.well-known/agent-card.json` and `POST /a2a` supporting `message/send`, `tasks/get`, and `tasks/cancel`).
