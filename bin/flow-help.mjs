/**
 * Per-command help text for the `flow` CLI (`flow <group> [action] --help`).
 */

import { HARNESS_IDS } from "../sidecars/studio/core/harness-skills.mjs";

const READ_ONLY = "Nothing (read-only).";

/**
 * @param {string} usage
 * @param {string} summary
 * @param {Array<[string, string]>} [flags]
 * @param {string} [writes]
 */
const cmd = (usage, summary, flags = [], writes = READ_ONLY) => ({ usage, summary, flags, writes });

const SYNC_FLAGS = [
  ["--flow <id>", "Sync one spec (default: every non-archived spec)."],
  ["--chapter <ch>", "Limit task updates to one chapter."],
  ["--dry-run", "Report what would change without writing."],
  ["--local", "Skip the remote spec branch; reconcile the working tree only."],
  ["--no-local", "Skip Git entirely; only resync checklists from task files."],
  ["--sync-branch", "Also commit the bundle to the shared spec branch."],
  ["--push", "With --sync-branch, push the spec branch."],
  ["--stamp-head", "Record HEAD on completed tasks that no commit names or touches (off by default)."],
  ["--no-release-stale", "Keep stale task claims instead of freeing them."],
  ["--ack <ids>", "Comma-separated task ids to acknowledge in live activity."],
];
const SYNC_WRITES =
  "Task worksheet state/commit/claim keys (inline checklist tasks: their checklist line), spec checklists and state, specs/index.md, and log.md. --sync-branch also writes the spec branch.";

const HARNESS_FLAG = `${HARNESS_IDS.slice(0, -1).join(", ")}, or ${HARNESS_IDS.at(-1)} (default: detected from the environment).`;
const MODELS_INVENTORY_FLAGS = [
  ["--models-file <path>", "Use a JSON model inventory instead of probing the harness."],
  ["--config <path>", "Model calibration config."],
  ["--network", "Allow fetching model metadata."],
];

/** @type {Record<string, ReturnType<typeof cmd>>} */
export const COMMAND_HELP = {
  sync: cmd("flow sync [--flow <id>] [flags]", "Reconcile spec and task state with Git history and the working tree.", SYNC_FLAGS, SYNC_WRITES),
  status: cmd("flow status [--flow <id>] [--branches]", "Show specs, task counts, live activity, and the next runnable task.", [
    ["--flow <id>", "Show one spec."],
    ["--branches", "Include specs found on other local and remote branches."],
  ]),
  "install-cli": cmd("flow install-cli [--status]", "Install or repoint the `flow` shim on PATH (~/.local/bin) at this install.", [
    ["--status", "Report whether the shim exists, which install it runs, and whether that is this install."],
  ], "The shim file."),

  "spec list": cmd("flow spec list [--branches] [--include-archived] [--repo <owner/name>]", "List specs in this workspace, across branches, or in a remote repo.", [
    ["--branches", "Merge specs found on other branches."],
    ["--include-archived", "Include archived specs."],
    ["--repo <owner/name>", "List specs from a GitHub repository instead."],
  ]),
  "spec status": cmd("flow spec status [<flow>]", "Show one spec's chapters, tasks, and next runnable task."),
  "spec init": cmd("flow spec init [<title>] [--flow <id>] [--kind Spec|PRD] [--chapters] [--policy shared|local-only]", "Initialize .agents/ and optionally scaffold a new spec.", [
    ["--flow <id>", "Spec slug (default: derived from the title)."],
    ["--kind Spec|PRD", "Document type (PRD implies chapters)."],
    ["--chapters", "Scaffold a multi-chapter layout."],
    ["--policy shared|local-only", "Git tracking policy for .agents/."],
  ], ".agents/setup-state.json, bundle index.md, and the new spec directory."),
  "spec preflight": cmd("flow spec preflight <flow> [--chapter <ch>] [--all-ready-chapters]", "Check worksheets, paths, dependencies, plan anchors, and chapter check cost before execution.", [
    ["--chapter <ch>", "Check one chapter."],
    ["--current", "Check only the current chapter."],
    ["--all-ready-chapters", "Check every ready chapter (default)."],
  ]),
  "spec sync": cmd("flow spec sync [<flow>] [flags]", "Same as `flow sync`.", SYNC_FLAGS, SYNC_WRITES),
  "spec claim": cmd("flow spec claim <flow> <task,...> [--chapter <ch>] [--by <who>]", "Mark tasks in_progress and record the claim.", [
    ["--tasks <ids>", "Comma-separated task ids (or second positional)."],
    ["--chapter <ch>", "Resolve tasks within one chapter."],
    ["--by <who>", "Claim owner (default: coordinator:scheduler)."],
    ["--no-release-stale", "Keep stale claims on other tasks."],
  ], "Task worksheets and spec checklists."),
  "spec complete": cmd("flow spec complete <flow> --tasks <ids> [--commit <sha>] [--payload <json>] [--dry-run]", "Mark tasks completed (or blocked) with commit provenance.", [
    ["--tasks <ids>", "Comma-separated task ids."],
    ["--by <who>", "Match the original claim owner."],
    ["--commit <sha>", "Commit to record on each task."],
    ["--payload <json>", "Receipt object or array ({ taskId, commit, status, verification_evidence })."],
    ["--dry-run", "Report without writing."],
  ], "Task worksheets and spec checklists."),
  "spec release-claim": cmd("flow spec release-claim <flow> <task> [--chapter <ch>] [--by <who>]", "Clear a task's claim (in_progress without a commit returns to pending).", [], "The task worksheet and spec checklists."),
  "spec review-chapter": cmd("flow spec review-chapter <flow> --chapter <ch> --commit <sha>", "Record a successful independent chapter review at a commit containing every task.", [], "The reviewed chapter and parent checklists."),
  "spec phase": cmd("flow spec phase <flow> <phase> [--detail <text>]", "Set the live phase shown in status and Studio.", [["--detail <text>", "Short phase detail."]], "Runtime live-state file (outside the bundle)."),
  "spec activity": cmd("flow spec activity --conv <id> --file <path> [--tool <name>] [--worker] [--finish|--clear]", "Record editor activity for live status (used by hooks).", [], "Runtime live-state file (outside the bundle)."),
  "spec import": cmd("flow spec import <file> [--flow <id>] [--title <text>]", "Convert a Markdown plan into a spec with task worksheets.", [], "The new spec directory."),
  "spec dag": cmd("flow spec dag <flow> [--git-ref <ref>] [--repo <owner/name>]", "Print the task dependency graph."),
  "spec pull": cmd("flow spec pull <flow> --from <ref> [--force] [--dry-run]", "Copy a spec from another branch into this workspace.", [
    ["--from <ref>", "Source branch or ref."],
    ["--force", "Overwrite an existing local spec."],
    ["--dry-run", "Report without writing."],
  ], "The spec directory."),
  "spec share": cmd("flow spec share [<flow>] [--push] [--local]", "Commit the bundle to the shared spec branch.", [
    ["--push", "Push the spec branch."],
    ["--local", "Never touch the remote."],
  ], "The spec branch."),
  "spec pr": cmd("flow spec pr <flow> [publish|comments|review] [flags]", "Publish a spec as a pull request, sync its comments, or post a review.", [
    ["--branch <name>", "PR branch."],
    ["--base <name>", "PR base branch."],
    ["--draft", "Open as draft."],
    ["--push", "Push before opening."],
    ["--pr <n>", "Existing PR number."],
    ["--approve | --request-changes", "Review verdict (review)."],
    ["--confirm-foreign-pr", "Allow reviewing a PR you did not open."],
  ], "A Git branch and the remote pull request."),
  "spec feedback": cmd("flow spec feedback [list|add|reply|resolve|edit] [--flow <id>] [--rel-path <path>] [--body <text>]", "List or edit review comments on spec documents.", [
    ["--rel-path <path>", "Target document."],
    ["--start-line <n> / --end-line <n>", "Anchor lines (add)."],
    ["--comment-id <id>", "Target comment (reply, resolve, edit)."],
    ["--body <text>", "Comment text."],
  ], "The feedback store for add, reply, resolve, and edit."),
  "spec closeout": cmd("flow spec closeout <flow> [--apply] [--keep] [--verified-by <who>]", "Check closeout readiness and stamp verification provenance.", [
    ["--apply", "Write the closeout (default: report only)."],
    ["--keep", "Keep the spec directory after closeout."],
  ], "With --apply: spec frontmatter, log.md, and (without --keep) removes the spec directory."),

  "tasks plan": cmd("flow tasks plan --flow <id> [--chapter <ch>] [--briefs] [--workers <n>]", "Group ready tasks into worker batches with disjoint write sets.", [
    ["--chapter <ch>", "Plan one chapter."],
    ["--current", "Plan only the current chapter."],
    ["--all-ready-chapters", "Plan across every ready chapter (default)."],
    ["--briefs", "Include worker briefs."],
    ["--workers <n>", "Worker count."],
    ["--max-loc <n> / --max-files <n>", "Brief size limits."],
    ["--exclude-tasks <ids> / --exclude-paths <paths>", "Skip tasks or paths."],
  ]),

  "setup audit": cmd("flow setup audit", "Report setup-state drift, outdated okf_version, OKF validator totals by code, legacy layouts, frontmatter and --- rule problems, broken index links, skipped spec directories, research to promote, slow Fast Chapter Check targets, and workflow.md make targets with no rule in the workspace Makefile (read as text, never run)."),
  "setup apply": cmd("flow setup apply [--migrate-specs] [--compact-specs] [--policy shared|local-only] [--dry-run]", "Align .agents/ with the current Flow layout.", [
    ["--dry-run", "List every file that would change without writing."],
    ["--migrate-specs", "Move legacy spec roots into .agents/bundles/specs/ and rename prd.md-only specs to spec.md."],
    ["--compact-specs", "Merge over-split chapters with little open work."],
    ["--policy shared|local-only", "Set workflow_preferences.ignore_policy."],
  ], "Normalizes .agents/setup-state.json (drops legacy keys, fills documented defaults, sets okf_version); runs `flow okf migrate` when root index.md declares an older or no okf_version; strips frontmatter from nested index.md and log.md; removes standalone --- rules from every bundle Markdown body (frontmatter is kept); creates index.md if missing; rebuilds specs/index.md."),
  "setup migrate": cmd("flow setup migrate [--compact-specs] [--policy shared|local-only] [--dry-run]", "Same as `flow setup apply --migrate-specs`.", [["--dry-run", "List every file that would change without writing."]], "Everything `setup apply` writes, plus migrated spec directories."),
  "setup compact": cmd("flow setup compact <flow> [--dry-run]", "Merge one spec's open chapters into its first open chapter.", [["--dry-run", "Report without writing."]], "Task worksheets, removed chapter directories, and the root spec."),

  "catalog lint": cmd("flow catalog lint", "Report wanted concepts, ambiguous wikilinks, unlinked mentions, stale syntheses, and duplicates."),
  "catalog scan": cmd("flow catalog scan", "Same report as `catalog lint`."),
  "catalog correct": cmd("flow catalog correct --claim <text> --replace <text> [--canonical <path>] [--dry-run]", "Replace a stale claim with its correction and link restatements to the canonical note.", [], "Bundle notes containing the claim."),
  "catalog search": cmd("flow catalog search <query> [--planes local,siblings] [--limit <n>]", "Search the local knowledge catalog."),
  "catalog index": cmd("flow catalog index", "Index this workspace into the local DuckDB catalog.", [], "The local catalog database."),
  "catalog drift": cmd("flow catalog drift", "Report catalog entries that drifted from disk."),
  "catalog status": cmd("flow catalog status", "Show catalog status."),
  "catalog validate": cmd("flow catalog validate [--strict]", "Validate .agents/bundles/ against Open Knowledge Format v0.3.", [
    ["--strict", "Treat OKF warnings as exit-1 failures."],
  ]),

  "okf validate": cmd("flow okf validate [<bundle-dir>] [--strict] [--now <rfc3339>]", "Check an OKF v0.3 bundle for conformance, field shape, and Spec vs. Knowledge trust rules.", [
    ["--strict", "Exit 1 when warnings are present."],
    ["--now <rfc3339>", "Override current timestamp for stale_after checks."],
  ]),
  "okf scan": cmd("flow okf scan [<bundle-dir>] [--scope knowledge|product|research|spec] [--type <t>] [--tag <t>] [--grep <q>]", "List OKF v0.3 concepts with current-only trust tiers, scoped authority, and freshness.", [
    ["--scope <s>", "Filter by bundle scope (knowledge, product, research, spec)."],
    ["--type <t>", "Filter by concept type (case-insensitive)."],
    ["--tag <t>", "Filter by tag (case-insensitive)."],
    ["--grep <q>", "Filter concepts whose ID, frontmatter, or body contains text."],
    ["--current", "Only current concepts (stable or draft)."],
    ["--stale", "Only stale concepts."],
    ["--deprecated", "Only deprecated concepts."],
    ["--unverified", "Only unverified concepts."],
    ["--now <rfc3339>", "Override current timestamp for staleness."],
  ]),
  "okf migrate": cmd("flow okf migrate [<bundle-dir>] [--dry-run] [--offset <tz>]", "Migrate an OKF v0.1/v0.2 bundle to OKF v0.3 using AST-preserving YAML edits.", [
    ["--dry-run", "Report planned file updates without writing."],
    ["--offset <tz>", "Default UTC offset appended to naive timestamps (default: Z)."],
  ], "Root index.md, reserved index.md/log.md frontmatter, path fields, scalar tags, and naive timestamps."),
  "okf kc": cmd("flow okf kc <init|push|pull> [<bundle-dir>] [--project <id>] [--location <loc>] [--entry-group <id>] [--dry-run]", "Zero-dependency Google Cloud Knowledge Catalog (Dataplex) OKF v0.3 sync.", [
    ["--project <id>", "GCP project ID (fallback: catalog.yaml or gcloud config)."],
    ["--location <loc>", "Dataplex location (fallback: catalog.yaml or global)."],
    ["--entry-group <id>", "Dataplex EntryGroup ID (default: okf_bundle)."],
    ["--manifest <path>", "Path to catalog.yaml manifest."],
    ["--include-specs", "Include working specs/** during push (excluded by default)."],
    ["--dry-run", "Preview Knowledge Catalog operations offline without writing."],
  ], "init writes catalog.yaml and Dataplex types; push writes Dataplex entries; pull writes clean OKF v0.3 Markdown."),

  "review plan": cmd("flow review plan [--range <r>] [--spec <path>] [--mode auto|single|dual|committee|simplify] [--harness <h>]", "Choose reviewer seats and models for a change.", [
    ["--range <r>", "Git range (default HEAD~1..HEAD)."],
    ["--spec <path>", "Spec to review against."],
    ["--mode <m>", "Review mode."],
    ["--harness <h>", HARNESS_FLAG],
    ["--author-vendor <v>", "Prefer reviewers from a different vendor."],
  ]),

  "models inspect": cmd("flow models inspect [--harness <h>] [--network]", "List model candidates for a harness.", [
    ["--harness <h>", HARNESS_FLAG],
    ...MODELS_INVENTORY_FLAGS,
  ]),
  "models route": cmd("flow models route [--kind <task-kind>] [--harness <h>] [--files <n>] [--loc <n>] [--risk <r>] [--cross-vendor]", "Pick a model for a task. `degraded` means the inventory has no model strong enough; `inventory_empty` means no models were found for the harness.", [
    ["--kind <k> / --task-kind <k>", "Task kind (planning, implementation, code_review, sync, ...)."],
    ["--harness <h>", HARNESS_FLAG],
    ["--files <n> / --loc <n>", "Expected files touched and lines changed."],
    ["--risk low|normal|high", "Task risk."],
    ["--complexity <0-4>", "Override the complexity score."],
    ["--failed-attempts <n>", "Prior failed attempts (raises complexity)."],
    ["--author-vendor <v> / --cross-vendor", "Prefer a model from a different vendor."],
    ...MODELS_INVENTORY_FLAGS,
  ]),
  "models materialize": cmd("flow models materialize [--harness <h>] [--out-dir <dir>] [--target ide|copilot-cli]", "Write harness model profiles.", [
    ["--harness <h>", HARNESS_FLAG],
    ["--out-dir <dir>", "Output directory (default: the harness's agents directory)."],
    ["--target ide|copilot-cli", "VS Code profile format."],
    ...MODELS_INVENTORY_FLAGS,
  ], "Profile files under --out-dir."),

  "agent list": cmd("flow agent list [--status <s>] [--include-subagents] [--limit <n>]", "List Antigravity conversations."),
  "agent inspect": cmd("flow agent inspect <conv> [--steps <n>]", "Show a conversation's recent steps."),
  "agent send": cmd("flow agent send <conv> <prompt> [--blocking]", "Send a message to a conversation.", [], "A message in the target conversation."),
  "agent start": cmd("flow agent start <prompt> [--title <t>] [--model <m>]", "Start a conversation in this workspace.", [], "A new conversation."),

  "agents sync": cmd("flow agents sync [--harness claude|codex|cursor|vscode|all] [--dry-run]", "Write native pointer subagents for every .agents/agents/*.md and remove generated ones whose source is gone.", [
    ["--harness <h>", "claude, codex, cursor, vscode, all, or a comma-separated list (default: harnesses with a project directory here, else all)."],
    ["--dry-run", "Report what would change without writing."],
  ], ".claude/agents/<name>.md, .codex/agents/<name>.toml, .cursor/agents/<name>.md, .github/agents/<name>.agent.md (VS Code, only without Claude mirrors), and a managed block in .git/info/exclude. Files without the generated marker are never touched."),

  "git validate-pr-body": cmd("flow git validate-pr-body --title <t> (--body <text> | --from <file>)", "Check a PR title and body against Flow conventions."),
  "git stack-check": cmd("flow git stack-check [--base <b>] [--branches a,b]", "Inspect a stacked-branch chain."),
  "git stack-plan": cmd("flow git stack-plan [--base <b>] [--branches a,b]", "Plan a restack of stacked branches."),
  "git coauthors": cmd("flow git coauthors [--base <b>] [--head <h>]", "Audit Co-authored-by trailers in a range."),

  "harness detect": cmd("flow harness detect", "List installed agent harness CLIs."),
  "harness dispatch": cmd("flow harness dispatch <harness> <prompt> [--mode <m>] [--model <m>] [--effort <e>]", "Run a prompt in another harness and wait for it.", [], "Whatever the dispatched harness writes."),
  "harness delegate": cmd("flow harness delegate <prompt> [--harness <h>] [--kind <task-kind>] [--app-server]", "Delegate a task to the best available harness.", [], "Whatever the delegated harness writes."),

  "worktree inspect": cmd("flow worktree inspect", "Show linked-worktree bundle routing."),
  "worktree bootstrap": cmd("flow worktree bootstrap [--link <names>]", "Symlink env artifacts (and .agents under local-only) into a linked worktree; never over existing or Git-tracked paths.", [
    ["--link <names>", "Comma-separated extra top-level entry names to link from the main checkout."],
  ], "Symlinks in the linked worktree."),
  "worktree sync-from-main": cmd("flow worktree sync-from-main", "Copy the main checkout's bundle into this worktree.", [], "This worktree's .agents/."),
  "worktree sync-to-main": cmd("flow worktree sync-to-main", "Copy this worktree's bundle back to the main checkout.", [], "The main checkout's .agents/."),
};

const GLOBAL_FLAGS = [
  ["--root <path>", "Workspace root (default: current directory)."],
  ["--json", "Print JSON."],
];

/**
 * @param {string} key
 * @param {ReturnType<typeof cmd>} entry
 */
function renderEntry(key, entry) {
  const lines = [`flow ${key} — ${entry.summary}`, "", "Usage:", `  ${entry.usage}`];
  const flags = [...entry.flags, ...GLOBAL_FLAGS];
  const width = Math.max(...flags.map(([f]) => f.length));
  lines.push("", "Flags:", ...flags.map(([f, d]) => `  ${f.padEnd(width)}  ${d}`));
  lines.push("", "Writes:", `  ${entry.writes}`);
  return `${lines.join("\n")}\n`;
}

/**
 * Help for `flow <group> [action]`, or `null` when no command matches.
 *
 * @param {string | undefined} group
 * @param {string | undefined} action
 * @returns {string | null}
 */
export function renderCommandHelp(group, action) {
  if (!group) return null;
  const exact = action ? COMMAND_HELP[`${group} ${action}`] : null;
  if (exact) return renderEntry(`${group} ${action}`, exact);
  if (COMMAND_HELP[group]) return renderEntry(group, COMMAND_HELP[group]);
  const actions = Object.entries(COMMAND_HELP).filter(([key]) => key.startsWith(`${group} `));
  if (actions.length === 0) return null;
  const width = Math.max(...actions.map(([key]) => key.length));
  const lines = [`flow ${group} — actions:`, "", ...actions.map(([key, e]) => `  ${key.padEnd(width)}  ${e.summary}`)];
  lines.push("", `Run 'flow ${group} <action> --help' for flags and what it writes.`);
  return `${lines.join("\n")}\n`;
}
