# Flow Project Context

Flow is a multi-harness Spec-Driven Development plugin for **Google Antigravity**, **Claude Code**, **Codex CLI**, **Cursor**, **OpenCode V2**, and **VS Code / Copilot**. Use the `flow` CLI (`bin/flow.mjs`, installable via `node bin/flow.mjs install-cli` or `npm link`) alongside the [`flow`](skills/flow/SKILL.md) skill and its operations.

## Architecture & Routing

- **Lifecycle Router**: [skills/flow/SKILL.md](skills/flow/SKILL.md) routes across seven internal guides: [`flow-setup`](skills/flow/guides/flow-setup.md), [`flow-planning`](skills/flow/guides/flow-planning.md), [`flow-execution`](skills/flow/guides/flow-execution.md), [`flow-dispatch`](skills/flow/guides/flow-dispatch.md), [`flow-learn`](skills/flow/guides/flow-learn.md), [`flow-docs`](skills/flow/guides/flow-docs.md), and [`flow-completion`](skills/flow/guides/flow-completion.md). Operations cover setup, planning, execution, dispatch, sync, docs, review, simplify, finish, archive, cleanup, revert, and validate.
- **Foundation & Harness Guides**: [`okf`](skills/flow/guides/okf.md) (`OKF v0.3` knowledge bundles and provenance), [`debloat`](skills/flow/guides/debloat.md) (deep-module deletion test, public-interface test strength, and prose pruning), and [`multi-harness-plugins`](skills/flow/guides/multi-harness-plugins.md) (local `.agents/` and cross-harness plugin standards).
- **Planning, Execution, & Independent Review**: Planners (`@prd-orchestrator`, `@plan-generator`) default cohesive features to one single-chapter `spec.md` (`has_chapters: false`) and split into `ch01-<slug>/..chNN-<slug>/` only at real checkpoints or independent subsystems. Model roles (`strong`, `standard`, `fast`, `light`), task briefs (`<= 250` LOC, `<= 3` files), and `flow spec sync` are defined in [`skills/flow/references/orchestration.md`](skills/flow/references/orchestration.md). Independent reviewers and isolated workers (`@code-reviewer`, `@quality-reviewer`, `@researcher`, `@executor`) use read lists, parallel work within the shared budget, public-interface TDD, and cross-harness `Stop` completion checks.
- **Present-Tense Markdown State Contract**: Root specs (`.agents/bundles/specs/<flow_id>/spec.md`), chapter catalogs (`chapters/index.md`), chapter specs (`chapters/<ch_id>/spec.md`), and task worksheets (`tasks/<id>-<slug>.md`) stay synced in place in present tense ([`skills/flow/references/state.md`](skills/flow/references/state.md)).

## Development & Verification

- **Plugin Root Hygiene**: Keep the root free of `AGENTS.md` and `CLAUDE.md` so `make lint` and plugin validation pass. Place contributor instructions in `CONTRIBUTING.md` and workspace-scoped Antigravity rules in `.agents/rules/`.
- **Quality Checks**: Use Node 22 and run `npm ci` to install the pinned linters, then run `make check` locally before committing or opening a pull request.
- **Releases**: Bump the version in every manifest together. When the bump merges to `main`, the `Release` workflow waits for approval in the `release` environment, then tags `v<version>` and publishes the GitHub release with `flow-studio-<version>.vsix` and its `.sha256`.

## Discipline

Initialize with [the setup guide](skills/flow/references/setup.md), then use `.agents/bundles/index.md`, `.agents/bundles/knowledge/workflow.md`, and `.agents/skills/index.md`. Run all eligible chapters by default. An explicit task, chapter or `--current` narrows the run. `--all` retains the default. Run the `< 60s` chapter check, sync present-tense OKF/docs, and pass independent chapter review before stopping. Preserve unrelated work, stage exact paths, and commit locally only after verification passes. Never create or mutate Git tags, and never push without explicit user instruction.

## Packaging

- Run `make vsix` to install extension build dependencies and package the editor extension.
- Run `node tools/scripts/build-copilot.mjs` for a portable plugin in `dist/flow-copilot`. The shared Copilot runtime reads its own agent and hook definitions.
- Run `node tools/scripts/build-claude-mod.mjs` for the optional Claude companion. Install with `claude plugin marketplace add ./dist/flow-mod-marketplace` then `claude plugin install flow-mod@flow-mod-marketplace`.
- Install OpenCode from `github:cofin/flow` once. Remove duplicate local plugin registrations. Set `FLOW_UPDATE_CHECK=0` to disable release checks.
