/**
 * Canonical OKF v0.3 Specification Engine for Flow.
 *
 * Owns spec status, scaffolding, markdown document reading, plan import,
 * dependency ordering, preflight checks, and lock-serialized checklist, claim, and
 * completion mutations across CLI, workflows, MCP, and Studio UI.
 */

import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

import {
  expectedMarkerForState,
  isClosedState,
  isExistingDir,
  readJsonSafe,
  readTextSafe,
  resolveConfinedPath,
  sha256Hex,
  sharedParseMemo,
  stateFromChecklistMarker,
  toPosixRelative,
  uriToWorkspacePath,
  walkMarkdownFiles,
  writeJsonAtomic,
  writeTextAtomic,
} from "../core/fs-io.mjs";
import {
  FrontmatterCodec,
  FrontmatterDocument,
  extractHeadings,
  extractTruthBlock,
  hasOrderedRequiredHeadings,
  scanWikilinks,
} from "../core/frontmatter.mjs";
import { formatFlowOperationPrompt } from "../core/harness-skills.mjs";
import { discoverSpecRoots, resolveWorktreeContext } from "../core/worktree.mjs";
import { computeConceptContentHash, escapeRegExp, repoSymbolDefined } from "../knowledge/okf-v03.mjs";
import { SpecComment, SpecFeedbackStore, resolveAuthorIdentity } from "./feedback.mjs";
import { commandTargets, DEFAULT_SLOW_CHECK_TARGETS, slowTargetMatcher } from "./chapter-check.mjs";
import { SpecMutationLock } from "./spec-lock.mjs";

const VALID_SLUG_RE = /^[a-z0-9][a-z0-9-]{1,62}$/;
const HEX_SHA_RE = /^[0-9a-fA-F]{7,40}$/;
const COMPLETION_STATUSES = new Set(["completed", "blocked"]);
const DEFERRED_STATES = new Set(["deferred", "skipped"]);
const CHECKLIST_LINE_RE = /^(\s*-\s*)\[([ xX~!>-])\](\s*)(?:\[([0-9a-fA-F]{6,40})\]\s*)?(.+)$/;
const TRAILING_SHA_RE = /\s+\[([0-9a-fA-F]{7,40})\]\s*$/;

export const FULL_TASK_HEADINGS = Object.freeze([
  "Objective & Scope Boundary",
  "Bounded Read Manifest",
  "Symbol & Signature Contracts",
  "Edge Cases & Error Semantics",
  "Public-Seam Test Blueprint",
  "Verification",
  "Acceptance Criteria",
  "Notes & Discoveries",
]);

export const COMPACT_TASK_HEADINGS = Object.freeze([
  "Objective & Scope Boundary",
  "Bounded Read Manifest",
  "Contracts & Edge Cases",
  "Test Matrix",
  "Verification",
  "Acceptance Criteria",
]);

/**
 * Parse a file's frontmatter through the process mtime-keyed parse memo.
 *
 * @param {string} absPath
 * @returns {FrontmatterDocument | null}
 */
function parseFileMemoized(absPath) {
  return sharedParseMemo.readAndParse(absPath, (raw) => FrontmatterDocument.parse(raw));
}

/**
 * Detect workspace-appropriate verification commands without hardcoding `make check`.
 *
 * @param {string} workspaceRoot
 * @returns {{ primary: string, commands: string[] }}
 */
export function detectWorkspaceVerificationCommands(workspaceRoot) {
  const root = path.resolve(workspaceRoot || process.cwd());
  /** @type {string[]} */
  const commands = [];
  const pushCmd = (cmd) => {
    const clean = String(cmd || "").trim();
    if (clean && !commands.includes(clean)) commands.push(clean);
  };

  const setupState = readJsonSafe(path.join(root, ".agents", "setup-state.json"));
  const configured = setupState?.workflow_preferences?.commands;
  if (configured && typeof configured === "object" && !Array.isArray(configured)) {
    for (const key of ["fast_gate", "check", "lint", "test", "validate"]) {
      const val = configured[key];
      if (typeof val === "string") pushCmd(val);
      else if (Array.isArray(val)) for (const item of val) pushCmd(item);
    }
  } else if (Array.isArray(configured)) {
    for (const item of configured) pushCmd(item);
  }

  const makefilePath = path.join(root, "Makefile");
  if (fs.existsSync(makefilePath)) {
    const mk = readTextSafe(makefilePath) || "";
    for (const target of ["check", "test", "lint"]) {
      if (new RegExp(`^${target}:`, "m").test(mk)) pushCmd(`make ${target}`);
    }
  }

  if (fs.existsSync(path.join(root, "pyproject.toml"))) {
    if (fs.existsSync(path.join(root, "uv.lock"))) {
      pushCmd("uv run --no-sync pytest -q");
    } else if (fs.existsSync(path.join(root, ".venv", "bin", "pytest"))) {
      pushCmd(".venv/bin/pytest -q");
    } else {
      pushCmd("pytest -q");
    }
  }

  const pkg = readJsonSafe(path.join(root, "package.json"));
  if (pkg?.scripts && typeof pkg.scripts === "object") {
    for (const name of ["check", "lint", "test"]) {
      const script = String(pkg.scripts[name] || "").trim();
      if (script && !script.includes("no test specified")) {
        pushCmd(name === "test" ? "npm test" : `npm run ${name}`);
      }
    }
  }

  if (fs.existsSync(path.join(root, "Cargo.toml"))) pushCmd("cargo test");
  if (fs.existsSync(path.join(root, "go.mod"))) pushCmd("go test ./...");

  const slowTargets = Array.isArray(setupState?.workflow_preferences?.slow_check_targets)
    ? setupState.workflow_preferences.slow_check_targets.map(String)
    : DEFAULT_SLOW_CHECK_TARGETS;
  const slow = slowTargetMatcher(slowTargets);
  const primary =
    commands.find((c) => !commandTargets(c).some(slow)) ||
    commands[0] ||
    "Run the repository's targeted tests and linter for modified files.";
  return { primary, commands };
}

/**
 * Match a task record against an identifier, short ID, stem, or worksheet relative path.
 *
 * @param {any} task
 * @param {string} targetRef
 * @returns {boolean}
 */
function matchesTaskRef(task, targetRef) {
  const ref = String(targetRef || "")
    .trim()
    .replace(/^`(.*)`$/, "$1")
    .replace(/^\.\//, "");
  if (!ref) return false;
  return (
    task.id === ref ||
    task.short_id === ref ||
    task.stem === ref ||
    task.rel_path === ref ||
    (task.filename && (ref === task.filename || ref === `tasks/${task.filename}` || ref.endsWith(`/${task.filename}`)))
  );
}

/**
 * Rank how strongly a checklist label names `task`: `3` links its worksheet file, `2` starts with
 * its id (optionally backticked), `1` mentions its id as a whole token (such as `` `t01` ``), `0`
 * does not name it. Ids match on exact boundaries, so `t1` never matches `t10` or `t10-x.md`.
 *
 * @param {string} label
 * @param {{ id?: string, short_id?: string, stem?: string, filename?: string | null }} task
 * @returns {number}
 */
function taskLabelMatchRank(label, task) {
  const text = String(label || "");
  if (task.filename) {
    const file = escapeRegExp(task.filename);
    if (new RegExp(`(?:(?:^|[^\\w.-])tasks/|\\()${file}(?![\\w.-])`).test(text)) return 3;
  }
  const tokens = [...new Set([task.id, task.short_id, task.stem].filter(Boolean))].map(escapeRegExp);
  if (tokens.length === 0) return 0;
  const alt = tokens.join("|");
  if (new RegExp(`^\\s*(?:\`(?:${alt})\`|(?:${alt})(?!\\w))`, "i").test(text)) return 2;
  if (new RegExp(`(?<!\\w)(?:${alt})(?!\\w)`, "i").test(text)) return 1;
  return 0;
}

/**
 * Pick the chapter a root checklist label or `chapters/index.md` row cell names most strongly:
 * a `chapters/<id>/spec.md`, `(<id>/spec.md)`, or `[<id>]` link first, then the id as the label's
 * first token (`leading`) or as any whole token. `ch01-core` never matches `ch01-core-v2`.
 *
 * @template {{ chapter_id: string }} C
 * @param {string} label
 * @param {C[]} chapters
 * @param {{ leading: boolean }} options
 * @returns {C | null}
 */
function chapterForLabel(label, chapters, { leading }) {
  const text = String(label || "").trim();
  let found = null;
  let best = 0;
  for (const ch of chapters) {
    const id = escapeRegExp(ch.chapter_id);
    let rank = 0;
    if (new RegExp(`(?:(?:^|[/(])${id}/spec\\.md|\\[${id}\\])`).test(text)) rank = 2;
    else if (new RegExp(leading ? `^\`?${id}\`?(?![\\w-])` : `(?<![\\w-])${id}(?![\\w-])`).test(text)) rank = 1;
    if (rank > best) {
      best = rank;
      found = ch;
    }
  }
  return found;
}

/**
 * Pick the task a checklist label names most strongly (earliest task wins ties).
 *
 * @template {{ id?: string, short_id?: string, stem?: string, filename?: string | null }} T
 * @param {string} label
 * @param {T[]} tasks
 * @returns {{ task: T, rank: number } | null}
 */
function taskForChecklistLabel(label, tasks) {
  let found = null;
  for (const task of tasks) {
    const rank = taskLabelMatchRank(label, task);
    if (rank > (found?.rank ?? 0)) found = { task, rank };
  }
  return found;
}

/**
 * Normalize a `files` / `tests` / `read_set` entry to a workspace-relative path by dropping a
 * `repo:` scheme, `::Symbol`, `#anchor`, a trailing `:start-end` line range, and a leading `./`.
 *
 * @param {unknown} ref
 * @returns {string}
 */
export function taskRefPath(ref) {
  return String(ref ?? "")
    .split("::")[0]
    .split("#")[0]
    .trim()
    .replace(/^repo:/, "")
    .replace(/:\d+(?:-\d+)?$/, "")
    .replace(/^\.\//, "");
}

/**
 * Write `updates` to the file that owns `task`. Worksheet tasks get frontmatter keys; inline
 * checklist tasks (no worksheet) get their checklist marker and `[sha]` rewritten in place, and
 * claim keys are dropped because a checklist line cannot hold them.
 *
 * @param {{ abs_path: string, worksheet_format?: string, checklist_index?: number, state?: string, commit?: string | null }} task
 * @param {Record<string, any>} updates
 * @returns {boolean} `true` when the file changed
 */
export function writeTaskUpdates(task, updates) {
  if (!task?.abs_path || !fs.existsSync(task.abs_path)) return false;
  const raw = readTextSafe(task.abs_path) || "";
  let next;
  if (task.worksheet_format === "checklist" && Number.isInteger(task.checklist_index)) {
    const state = updates.state ?? task.state;
    const commit = "commit" in updates ? updates.commit : task.commit;
    next = rewriteChecklistLine(raw, task.checklist_index, (prefix, spacing, rest) => {
      const mark = expectedMarkerForState(state);
      const sha = mark === "x" && commit && HEX_SHA_RE.test(commit) ? `[${String(commit).slice(0, 7)}] ` : "";
      return `${prefix}[${mark}]${spacing}${sha}${rest.replace(TRAILING_SHA_RE, "")}`;
    });
  } else {
    next = FrontmatterCodec.updateKeys(raw, updates);
  }
  if (next === raw) return false;
  writeTextAtomic(task.abs_path, next);
  return true;
}

/**
 * Replace the `index`-th body checklist line (outside frontmatter and code fences).
 *
 * @param {string} raw
 * @param {number} index
 * @param {(prefix: string, spacing: string, rest: string) => string} render
 * @returns {string}
 */
function rewriteChecklistLine(raw, index, render) {
  const doc = FrontmatterDocument.parse(raw);
  const lines = raw.split("\n");
  const start = doc.hasFrontmatter ? doc.frontmatterEndLine : 0;
  let inFence = false;
  let seen = 0;
  for (let i = start; i < lines.length; i += 1) {
    if (/^\s*(```|~~~)/.test(lines[i])) {
      inFence = !inFence;
      continue;
    }
    if (inFence) continue;
    const m = lines[i].replace(/\r$/, "").match(CHECKLIST_LINE_RE);
    if (!m) continue;
    if (seen === index) {
      const cr = lines[i].endsWith("\r") ? "\r" : "";
      lines[i] = `${render(m[1], m[3], m[5])}${cr}`;
      return lines.join("\n");
    }
    seen += 1;
  }
  return raw;
}

/**
 * Commands in an owner spec's `Implementation Plan` section: fenced lines and inline code spans with a space.
 *
 * @param {string} rawSpec
 * @returns {string[]}
 */
function implementationPlanCommands(rawSpec) {
  const out = [];
  let inSection = false;
  let inFence = false;
  for (const line of FrontmatterDocument.parse(rawSpec).body.split("\n")) {
    if (/^\s*(```|~~~)/.test(line)) {
      inFence = !inFence;
      continue;
    }
    if (!inFence && /^##\s/.test(line)) {
      inSection = /implementation plan/i.test(line);
      continue;
    }
    if (!inSection) continue;
    if (inFence) {
      if (line.trim() && !line.trim().startsWith("#")) out.push(line.trim());
      continue;
    }
    for (const m of line.matchAll(/`([^`\n]+)`/g)) if (/\s/.test(m[1].trim())) out.push(m[1].trim());
  }
  return out;
}

/**
 * Read task worksheet Markdown into a normalized task object.
 *
 * @param {string} taskFile
 * @param {string} agentsBaseRoot
 * @param {{ flowId: string, chapterId?: string | null }} context
 */
function readTaskWorksheet(taskFile, agentsBaseRoot, { flowId, chapterId = null }) {
  const raw = readTextSafe(taskFile) || "";
  const doc = FrontmatterDocument.parse(raw);
  const filename = path.basename(taskFile);
  const fileBase = path.basename(taskFile, ".md");
  const stem = fileBase.split("-")[0];
  const chPrefix = chapterId ? chapterId.split("-")[0] : null;
  const fallbackId = chPrefix ? `${flowId}:${chPrefix}:${stem}` : `${flowId}:${stem}`;
  const rawId = doc.text("id") || doc.text("task_id") || fallbackId;
  const shortId = rawId.includes(":") ? rawId.split(":").pop() : stem;
  const headingTitle = doc.body.match(/^#\s+(.+?)\s*$/m)?.[1] || fileBase;
  const title = doc.text("title") || headingTitle;
  const state = (doc.text("state") || doc.text("status") || "pending").toLowerCase();

  let inFence = false;
  let inVerification = false;
  let verificationBody = "";
  /** @type {string[]} */
  const verificationCommands = [];
  const symbolRefs = [];
  for (const line of doc.body.split("\n")) {
    if (/^\s*(```|~~~)/.test(line)) {
      inFence = !inFence;
      continue;
    }
    if (inFence) {
      if (inVerification) {
        verificationBody += `${line}\n`;
        const cleanCmd = line.trim();
        if (cleanCmd && !cleanCmd.startsWith("#") && !verificationCommands.includes(cleanCmd)) {
          verificationCommands.push(cleanCmd);
        }
      }
      continue;
    }
    if (line.trim().startsWith("## ")) {
      inVerification = line.trim().slice(3).trim() === "Verification";
      continue;
    }
    if (inVerification && line.trim()) {
      verificationBody += `${line}\n`;
      for (const cm of line.matchAll(/`([^`\n]+)`/g)) {
        const cand = cm[1].trim();
        if (cand && /\s/.test(cand) && !verificationCommands.includes(cand)) {
          verificationCommands.push(cand);
        }
      }
    }
    for (const m of line.matchAll(/`([A-Za-z0-9_./-]*[/.][A-Za-z0-9_.-]+::[A-Za-z_][\w.]*)`/g)) {
      symbolRefs.push(m[1]);
    }
  }

  return {
    id: rawId,
    short_id: shortId,
    stem,
    filename,
    chapter_id: chapterId || doc.text("chapter_id") || null,
    title,
    state,
    worksheet_format: (doc.text("worksheet_format") || "compact").toLowerCase(),
    verification_strategy: doc.text("verification_strategy") || doc.text("verification") || null,
    has_verification_body: Boolean(verificationBody.trim()),
    verification_commands: verificationCommands,
    depends_on: doc.textList("depends_on"),
    read_set: doc.textList("read_set"),
    files: doc.textList("files"),
    tests: doc.textList("tests"),
    lock_scopes: doc.textList("lock_scopes"),
    priority: doc.text("priority") || "P2",
    plan_commit: doc.text("plan_commit"),
    estimated_loc: doc.integer("estimated_loc"),
    plan_revision: doc.integer("plan_revision"),
    commit: doc.text("commit_sha") || doc.text("commit") || null,
    claimed_by: doc.text("claimed_by") || null,
    claimed_at: doc.text("claimed_at") || null,
    headings: extractHeadings(doc.body, { minLevel: 2, maxLevel: 2 }).map((h) => h.text),
    symbol_refs: symbolRefs,
    abs_path: taskFile,
    rel_path: toPosixRelative(agentsBaseRoot, taskFile),
  };
}

/**
 * Reconcile checklist markers and SHAs from an owning `spec.md` onto parsed tasks.
 *
 * @param {string} body
 * @param {ReturnType<typeof readTaskWorksheet>[]} tasks
 * @param {{ flowId: string, chapterId?: string | null, specRelPath: string, specAbsPath: string }} ctx
 */
function reconcileChecklistWithTasks(body, tasks, { flowId, chapterId = null, specRelPath, specAbsPath }) {
  const checklistItems = [];
  let inFence = false;
  for (const line of String(body || "").split("\n")) {
    if (/^\s*(```|~~~)/.test(line)) {
      inFence = !inFence;
      continue;
    }
    if (inFence) continue;
    const m = line.match(CHECKLIST_LINE_RE);
    if (!m) continue;
    const trailing = m[5].match(TRAILING_SHA_RE);
    checklistItems.push({
      state: stateFromChecklistMarker(m[2]),
      commit: m[4] || trailing?.[1] || null,
      label: (trailing ? m[5].slice(0, trailing.index) : m[5]).trim(),
    });
  }

  if (tasks.length === 0) {
    return checklistItems.map((item, idx) => {
      const short = `t${String(idx + 1).padStart(2, "0")}`;
      const chPrefix = chapterId ? `${chapterId.split("-")[0]}:` : "";
      return {
        id: `${flowId}:${chPrefix}${short}`,
        short_id: short,
        stem: short,
        filename: null,
        chapter_id: chapterId,
        title: item.label,
        state: item.state,
        worksheet_format: "checklist",
        verification_strategy: null,
        has_verification_body: false,
        verification_commands: [],
        depends_on: [],
        read_set: [],
        files: [],
        tests: [],
        lock_scopes: [],
        estimated_loc: null,
        plan_revision: null,
        commit: item.commit,
        claimed_by: null,
        claimed_at: null,
        headings: [],
        symbol_refs: [],
        checklist_index: idx,
        abs_path: specAbsPath,
        rel_path: specRelPath,
      };
    });
  }

  const owners = checklistItems.map((item) => taskForChecklistLabel(item.label, tasks));
  for (const task of tasks) {
    let hit = null;
    let best = 0;
    checklistItems.forEach((item, idx) => {
      if (owners[idx]?.task === task && owners[idx].rank > best) {
        best = owners[idx].rank;
        hit = item;
      }
    });
    if (hit) {
      // An old [~] marker must never reclaim a worksheet just released by its owner.
      if (task.state === "pending" && hit.state !== "in_progress") task.state = hit.state;
      if (!task.commit && hit.commit) task.commit = hit.commit;
    }
  }
  return tasks;
}

/**
 * Compute zero-based topological layers for DAG visualization.
 *
 * @param {string[]} ids
 * @param {Map<string, string[]>} depsMap
 * @returns {Map<string, number>}
 */
function computeTopologicalLayers(ids, depsMap) {
  const idSet = new Set(ids);
  /** @type {Map<string, number>} */
  const memo = new Map();
  /** @type {Set<string>} */
  const visiting = new Set();

  const visit = (id) => {
    if (memo.has(id)) return memo.get(id);
    if (visiting.has(id)) return 0;
    visiting.add(id);
    let maxDep = -1;
    for (const depId of depsMap.get(id) || []) {
      if (depId === id || !idSet.has(depId) || visiting.has(depId)) continue;
      const layer = visit(depId);
      if (layer > maxDep) maxDep = layer;
    }
    visiting.delete(id);
    const out = maxDep + 1;
    memo.set(id, out);
    return out;
  };
  for (const id of ids) visit(id);
  return memo;
}

/**
 * Resolve `rawDep` against `allTasks` matching full ids first and bare ids strictly within the same chapter.
 *
 * @param {any} ownerTask
 * @param {string} rawDep
 * @param {any[]} allTasks
 * @param {string} flowId
 */
export function resolveTaskDependency(ownerTask, rawDep, allTasks, flowId) {
  const dep = String(rawDep || "").trim();
  if (!dep) return null;
  const parts = dep.split(":");
  if (parts.length > 3 || (parts.length === 3 && parts[0] !== flowId)) return null;
  const tail = parts.pop();
  const chapter = parts.pop();
  if (dep.includes(":")) {
    const exact = allTasks.filter((task) => task.id === dep);
    if (exact.length) return exact.length === 1 ? exact[0] : null;
  }
  const matches = allTasks.filter((task) => {
    if (!chapter || chapter === flowId) {
      if (task.chapter_id !== ownerTask.chapter_id) return false;
    } else if (chapter !== task.chapter_id && chapter !== task.chapter_id?.split("-")[0]) return false;
    return [task.id, task.short_id, task.stem, task.filename?.replace(/\.md$/i, "")].includes(tail);
  });
  return matches.length === 1 ? matches[0] : null;
}

export function ownershipPaths(task) {
  return [...new Set([...(task.files || []), ...(task.tests || []), ...(task.lock_scopes || [])]
    .map(taskRefPath).filter(Boolean).map((ref) => path.posix.normalize(ref.replaceAll("\\", "/")).replace(/\/$/, "")))];
}

export function reviewedChapter(chapter) {
  return isClosedState(chapter.state) && HEX_SHA_RE.test(chapter.last_reviewed_commit || "");
}

// Chapter gates are zero-cost vertices so a chapter dependency does not produce
// a quadratic number of task edges. A mixed chapter/task cycle is still a cycle.
export function executionGraph(spec) {
  const chapters = new Map((spec.chapters || []).map((c) => [c.chapter_id, c]));
  const tasks = spec.has_chapters ? spec.chapters.flatMap((c) => c.tasks) : spec.tasks;
  const nodes = new Map();
  const findings = [];
  const blocked = [];
  const error = (task, code, message) => findings.push({ code, severity: "error", path: task.rel_path, message });
  const reviewed = new Set([...chapters.values()].filter(reviewedChapter).map((c) => c.chapter_id));
  const active = tasks.filter((t) => t.state === "in_progress");
  const occupied = new Set(active.flatMap(ownershipPaths));
  const unscopedWriter = active.some((t) => !ownershipPaths(t).length);
  const gate = (id) => chapters.get(id);
  for (const chapter of chapters.values()) {
    const deps = chapter.depends_on_chapters || [];
    for (const dep of deps) {
      if (!chapters.has(dep)) error(chapter, "DANGLING_CHAPTER_DEP", `Unknown chapter '${dep}'`);
    }
    nodes.set(chapter, { deps: [...chapter.tasks.map((t) => t.id), ...deps.map(gate)], weight: 0 });
  }
  for (const task of tasks) {
    const chapter = chapters.get(task.chapter_id);
    const owner = chapter || spec;
    const gates = chapter?.depends_on_chapters || [];
    const deps = gates.map(gate);
    const reasons = [];
    if (nodes.has(task.id)) error(task, "DUPLICATE_TASK_ID", `Duplicate task '${task.id}'`);
    if (!isClosedState(task.state)) {
      for (const field of ["plan_revision", "plan_commit"]) {
        if (task[field] != null && owner[field] != null && task[field] !== owner[field]) {
          error(task, "PLAN_IDENTITY_DRIFT", `${task.id} has a different ${field} than its spec`);
        }
      }
    }
    if (isClosedState(spec.state) || ["draft", "paused", "blocked"].includes(spec.state)) reasons.push(spec.state);
    if (chapter && (isClosedState(chapter.state) || ["paused", "blocked"].includes(chapter.state))) reasons.push(chapter.state);
    if (owner.planning_status === "empirical_dependent") reasons.push("empirical_replan");
    for (const id of gates) if (!reviewed.has(id)) reasons.push(`chapter_review:${id}`);
    if (task.state === "blocked") reasons.push("blocked");
    if (task.state === "in_progress") reasons.push(`claimed:${task.claimed_by || "unknown"}`);
    else if (active.length) {
      const paths = ownershipPaths(task);
      if (!paths.length || unscopedWriter) reasons.push("unscoped_writer");
      for (const file of paths) if (occupied.has(file)) reasons.push(`owned:${file}`);
    }
    for (const ref of task.depends_on || []) {
      const dep = resolveTaskDependency(task, ref, tasks, spec.flow_id);
      if (!dep) error(task, "DANGLING_TASK_DEP", `Missing or ambiguous dependency '${ref}' of '${task.id}'`);
      else {
        deps.push(dep.id);
        if (!isClosedState(dep.state)) reasons.push(`task:${dep.id}`);
      }
    }
    if (reasons.length && !isClosedState(task.state)) blocked.push({ id: task.id, reasons });
    nodes.set(task.id, { deps, weight: isClosedState(task.state) ? 0 : Math.max(1, task.estimated_loc || 80) });
  }
  const order = [];
  const visiting = new Set();
  const visited = new Set();
  function visit(id) {
    if (!nodes.has(id) || visited.has(id)) return;
    if (visiting.has(id)) {
      error(spec, "DEPENDENCY_CYCLE", `Dependency cycle through ${id.chapter_id || id}`);
      return;
    }
    visiting.add(id);
    const node = nodes.get(id);
    for (const dep of node.deps) visit(dep);
    visiting.delete(id);
    visited.add(id);
    order.push(id);
  }
  for (const id of nodes.keys()) visit(id);
  const forecast = [];
  const rank = new Map();
  const next = new Map();
  for (const id of order) {
    const node = nodes.get(id);
    let layer = 0;
    for (const dep of node.deps) layer = Math.max(layer, nodes.get(dep)?.finish || 0);
    node.finish = layer + Number(node.weight > 0);
    if (node.weight) (forecast[layer] ??= []).push(id);
  }
  let start = null;
  for (const id of order.reverse()) {
    const { deps, weight } = nodes.get(id);
    const score = (rank.get(id) || 0) + weight;
    rank.set(id, score);
    if (weight && score > (rank.get(start) || 0)) start = id;
    for (const dep of deps) {
      if (score > (rank.get(dep) || 0)) {
        rank.set(dep, score);
        next.set(dep, id);
      }
    }
  }
  const critical_path = [];
  if (!findings.length) {
    for (let id = start; id != null; id = next.get(id)) if (nodes.get(id).weight) critical_path.push(id);
  }
  const waiting = new Set(blocked.map((b) => b.id));
  const eligible = (task) => !isClosedState(task.state) && !waiting.has(task.id);
  const ready = (task) => !findings.length && eligible(task);
  return { eligible, ready, rank, summary: { forecast, critical_path, blocked, findings } };
}

export class SpecEngine {
  /**
   * @param {string | { workspacePath: string, env?: NodeJS.ProcessEnv, lockTimeoutMs?: number, lockStaleMs?: number }} workspaceOrOpts
   */
  constructor(workspaceOrOpts) {
    const isOpts = typeof workspaceOrOpts === "object" && workspaceOrOpts !== null;
    this.workspace = path.resolve(isOpts ? workspaceOrOpts.workspacePath : workspaceOrOpts);
    this.env = (isOpts && workspaceOrOpts.env) || process.env;
    this.worktree = resolveWorktreeContext(this.workspace);
    this.effectiveRoot = this.worktree.effectiveAgentsRoot;
    this.bundleRel = this.worktree.bundleRel;
    this.bundleDir = resolveConfinedPath(this.effectiveRoot, this.bundleRel);
    this.specsDir = path.join(this.bundleDir, "specs");
    this.feedback = new SpecFeedbackStore(this.workspace);
    this.mutationLock = new SpecMutationLock(path.join(this.specsDir, ".flow-spec.lock"), {
      ...(isOpts && Number.isFinite(workspaceOrOpts.lockTimeoutMs) ? { timeoutMs: workspaceOrOpts.lockTimeoutMs } : {}),
      ...(isOpts && Number.isFinite(workspaceOrOpts.lockStaleMs) ? { staleMs: workspaceOrOpts.lockStaleMs } : {}),
    });
  }

  /**
   * Run `fn` under the bundle's exclusive spec mutation lock (`specs/.flow-spec.lock`), reading
   * fresh file state once the lock is held. Nested calls reuse the held lock.
   *
   * @template T
   * @param {() => T} fn
   * @returns {T}
   */
  withLock(fn) {
    if (!isExistingDir(this.specsDir)) return fn();
    return this.mutationLock.run(() => {
      sharedParseMemo.invalidate(this.effectiveRoot);
      return fn();
    });
  }

  /**
   * Ensure `.agents/` setup-state and bundle root exist (`local-only` when `plugin.json` is present).
   *
   * @param {{ ignorePolicy?: string }} [options]
   */
  ensureInitialized({ ignorePolicy = null } = {}) {
    const agentsDir = path.join(this.effectiveRoot, ".agents");
    const setupPath = path.join(agentsDir, "setup-state.json");
    const existing = readJsonSafe(setupPath) || {};
    const hasPlugin = fs.existsSync(path.join(this.effectiveRoot, "plugin.json"));
    const policy =
      ignorePolicy ||
      existing?.workflow_preferences?.ignore_policy ||
      existing?.ignore_policy ||
      (hasPlugin ? "local-only" : "shared");

    fs.mkdirSync(this.bundleDir, { recursive: true });
    if (!fs.existsSync(setupPath)) {
      writeJsonAtomic(setupPath, {
        ...existing,
        setup_status: "complete",
        bundle_root: this.bundleRel,
        okf_version: "0.3",
        workflow_preferences: {
          ...(existing.workflow_preferences || {}),
          ignore_policy: policy,
        },
      });
    }
    if (policy === "local-only") {
      const gitExclude = path.join(this.effectiveRoot, ".git", "info", "exclude");
      if (fs.existsSync(path.dirname(gitExclude))) {
        const cur = readTextSafe(gitExclude) || "";
        if (!cur.split("\n").some((l) => l.trim() === ".agents/" || l.trim() === ".agents/*")) {
          writeTextAtomic(gitExclude, `${cur.trimEnd()}${cur.trimEnd() ? "\n" : ""}.agents/\n`);
        }
      }
    }
    const indexMd = path.join(this.bundleDir, "index.md");
    if (!fs.existsSync(indexMd)) {
      const bundleName = path.basename(this.effectiveRoot);
      writeTextAtomic(
        indexMd,
        `---\nokf_version: "0.3"\ntitle: "${bundleName} Bundle"\ndescription: "Open Knowledge Format v0.3 bundle for ${bundleName}."\nbundle: ${bundleName}\n---\n\n# ${bundleName} Bundle\n`,
      );
    }
    return { bundle_dir: this.bundleDir, ignore_policy: policy };
  }

  /**
   * List all specs sorted by lifecycle activity.
   *
   * @param {{ includeArchived?: boolean }} [options]
   */
  listSpecs({ includeArchived = false } = {}) {
    if (!isExistingDir(this.specsDir)) return [];
    const items = [];
    for (const ent of fs.readdirSync(this.specsDir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
      if (!ent.isDirectory()) continue;
      const spec = this.#readSpecDir(path.join(this.specsDir, ent.name));
      if (!spec) continue;
      if (!includeArchived && spec.state === "archived") continue;
      items.push(spec);
    }
    const rank = { active: 0, in_progress: 0, planned: 1, draft: 2, paused: 3, completed: 4, archived: 5 };
    return items.sort((a, b) => (rank[a.state] ?? 3) - (rank[b.state] ?? 3) || a.flow_id.localeCompare(b.flow_id));
  }

  /**
   * Directories under `specs/` that `listSpecs` skips because they hold no `spec.md`
   * (`archive/` and dot-directories are not spec folders and are never reported).
   *
   * @returns {Array<{ flow_id: string, rel_path: string, reason: "prd_only" | "no_spec" }>}
   */
  skippedSpecDirs() {
    if (!isExistingDir(this.specsDir)) return [];
    return fs
      .readdirSync(this.specsDir, { withFileTypes: true })
      .filter(
        (ent) =>
          ent.isDirectory() &&
          ent.name !== "archive" &&
          !ent.name.startsWith(".") &&
          !fs.existsSync(path.join(this.specsDir, ent.name, "spec.md")),
      )
      .sort((a, b) => a.name.localeCompare(b.name))
      .map((ent) => ({
        flow_id: ent.name,
        rel_path: toPosixRelative(this.effectiveRoot, path.join(this.specsDir, ent.name)),
        reason: fs.existsSync(path.join(this.specsDir, ent.name, "prd.md")) ? "prd_only" : "no_spec",
      }));
  }

  /** Read a spec without computing the next runnable set during every mutation. */
  readSpec(flowId) {
    const cleanId = String(flowId).trim();
    if (!cleanId || /[\\/]|\.\./.test(cleanId)) throw new Error(`Invalid flowId '${flowId}'`);
    const specDir = path.join(this.specsDir, cleanId);
    const spec = this.#readSpecDir(specDir);
    if (!spec) throw new Error(`Spec '${cleanId}' not found under ${this.bundleRel}/specs/.`);
    return spec;
  }

  /**
   * Return single-spec or workspace-wide status summary + next runnable tasks.
   *
   * @param {string | null} [flowId]
   */
  status(flowId = null) {
    if (flowId) {
      const spec = this.readSpec(flowId);
      return {
        workspace: this.workspace,
        effective_root: this.effectiveRoot,
        bundle_root: this.bundleRel,
        spec,
        next_runnable: this.#computeNextForSpec(spec),
      };
    }
    const specs = this.listSpecs({ includeArchived: false });
    let nextRunnable = null;
    for (const s of specs) {
      if (isClosedState(s.state) || s.state === "paused") continue;
      nextRunnable = this.#computeNextForSpec(s);
      if (nextRunnable) break;
    }
    return {
      workspace: this.workspace,
      effective_root: this.effectiveRoot,
      bundle_root: this.bundleRel,
      specs,
      skipped_spec_dirs: this.skippedSpecDirs(),
      next_runnable: nextRunnable,
    };
  }

  /**
   * Return `true` when `gitRef` refers to the live working tree (`null`, `"HEAD"`,
   * current branch name, or `refs/heads/<currentBranch>`).
   *
   * @param {string | null | undefined} gitRef
   * @returns {boolean}
   */
  isWorkingTreeRef(gitRef) {
    const cleanRef = typeof gitRef === "string" && gitRef.trim() ? gitRef.trim() : null;
    if (!cleanRef || cleanRef === "HEAD") return true;
    try {
      const branch = execFileSync("git", ["rev-parse", "--abbrev-ref", "HEAD"], {
        cwd: this.workspace,
        encoding: "utf8",
        stdio: ["ignore", "pipe", "ignore"],
      }).trim();
      if (!branch || branch === "HEAD") return false;
      return cleanRef === branch || cleanRef === `refs/heads/${branch}`;
    } catch {
      return false;
    }
  }

  /**
   * Read an arbitrary bundle/workspace Markdown document safely with headings, siblings, and feedback attached.
   *
   * @param {string} relPath
   */
  readDocument(relPath) {
    let clean = String(relPath || "").replace(/\\/g, "/").trim().replace(/^\/+/, "").replace(/\/+$/, "");
    if (!clean || clean.includes("\0")) throw new Error(`Invalid relPath: ${relPath}`);
    if (!clean.toLowerCase().endsWith(".md")) {
      const leaf = clean.split("/").pop() || "";
      if (!/\.[a-z0-9]{1,8}$/i.test(leaf)) clean = `${clean}/spec.md`;
    }
    let baseRoot = clean.startsWith(".agents/") || clean.startsWith("_agents/") ? this.effectiveRoot : this.workspace;
    let target = resolveConfinedPath(baseRoot, clean);
    if (fs.existsSync(target) && fs.statSync(target).isDirectory() && fs.existsSync(path.join(target, "spec.md"))) {
      target = path.join(target, "spec.md");
    }
    if (!fs.existsSync(target) || !fs.statSync(target).isFile()) {
      const movedMatch = clean.match(
        /^(?:(?:\.agents|_agents)\/bundles\/specs|(?:\.agents|_agents|\.flow)\/specs|(?:\.agents|_agents)\/tracks|specs)\/([^/]+)\/(.+)$/,
      );
      if (movedMatch) {
        const [, movedFlow, subPath] = movedMatch;
        if (/^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(movedFlow) && movedFlow !== "." && movedFlow !== "..") {
          for (const rootInfo of discoverSpecRoots(this.effectiveRoot)) {
            let candidate = null;
            try {
              candidate = resolveConfinedPath(rootInfo.root, `${movedFlow}/${subPath}`);
            } catch {
              continue;
            }
            if (!fs.existsSync(candidate)) continue;
            try {
              const realRoot = fs.realpathSync(rootInfo.root);
              const realCand = fs.realpathSync(candidate);
              const rel = path.relative(realRoot, realCand);
              if (rel.startsWith("..") || path.isAbsolute(rel)) continue;
              if (fs.statSync(realCand).isFile()) {
                target = realCand;
                baseRoot = this.effectiveRoot;
                break;
              }
            } catch {
              continue;
            }
          }
        }
      }
    }
    const raw = readTextSafe(target);
    if (raw === null) throw new Error(`Markdown document not found: ${relPath}`);
    const doc = FrontmatterDocument.parse(raw);
    const allLines = raw.split("\n");
    const headings = extractHeadings(doc.body, { minLevel: 1, maxLevel: 4, lineOffset: doc.frontmatterEndLine });
    const normalizedRel = toPosixRelative(baseRoot, target);
    const comments = this.feedback.list(normalizedRel);
    const flowId = doc.text("flow_id") || this.feedback.inferFlowId(normalizedRel);
    const siblings = [];
    if (flowId) {
      const flowDir = path.join(this.specsDir, flowId);
      const pushSibling = (absPath, label, kind) => {
        if (!fs.existsSync(absPath) || !fs.statSync(absPath).isFile()) return;
        const r = toPosixRelative(this.effectiveRoot, absPath);
        siblings.push({ rel_path: r, label, kind, active: r === normalizedRel });
      };
      if (isExistingDir(flowDir)) {
        pushSibling(path.join(flowDir, "spec.md"), "spec.md", "root");
        pushSibling(path.join(flowDir, "planner-notes.md"), "planner-notes.md", "notes");
        pushSibling(path.join(flowDir, "chapters", "index.md"), "chapters/index.md", "index");
        const chDir = path.join(flowDir, "chapters");
        if (isExistingDir(chDir)) {
          for (const ent of fs.readdirSync(chDir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
            if (!ent.isDirectory()) continue;
            pushSibling(path.join(chDir, ent.name, "spec.md"), `${ent.name}/spec.md`, "chapter");
            const tDir = path.join(chDir, ent.name, "tasks");
            if (isExistingDir(tDir)) {
              for (const f of fs.readdirSync(tDir).filter((n) => n.endsWith(".md")).sort()) {
                pushSibling(path.join(tDir, f), `${ent.name}/${f.replace(/\.md$/, "")}`, "task");
              }
            }
          }
        }
        const rootTasks = path.join(flowDir, "tasks");
        if (isExistingDir(rootTasks)) {
          for (const f of fs.readdirSync(rootTasks).filter((n) => n.endsWith(".md")).sort()) {
            pushSibling(path.join(rootTasks, f), f.replace(/\.md$/, ""), "task");
          }
        }
      }
    }
    return {
      relPath: normalizedRel,
      rel_path: normalizedRel,
      title: doc.text("title") || headings[0]?.text || path.basename(target, ".md"),
      frontmatter: doc.data,
      frontmatterEndLine: doc.frontmatterEndLine,
      body_start_line: doc.bodyLine,
      truthBlock: extractTruthBlock(doc.body),
      headings,
      raw,
      markdown: doc.body,
      lines: allLines.map((text, idx) => ({ lineNumber: idx + 1, text })),
      comments,
      siblings,
      flowId,
    };
  }

  /**
   * Scaffold a new Feature Spec or Master PRD inside `.agents/bundles/specs/<flow_id>/`.
   *
   * @param {Record<string, any>} payload
   */
  scaffold(payload = {}) {
    const rawId = String(payload.flowId || payload.flow_id || "").trim();
    const slugSrc = rawId || String(payload.title || payload.problem || "").trim();
    let flowId = slugSrc
      .toLowerCase()
      .replace(/[^a-z0-9-]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 63)
      .replace(/-+$/g, "");
    if (!rawId && flowId.length === 1) flowId = `${flowId}-spec`;
    if (!VALID_SLUG_RE.test(flowId)) {
      throw new Error(`Invalid spec slug '${payload.flowId || flowId}'. Use lowercase letters, digits, and hyphens.`);
    }

    this.ensureInitialized();
    const specDir = path.join(this.specsDir, flowId);
    const specFile = path.join(specDir, "spec.md");
    if (fs.existsSync(specFile)) {
      throw new Error(`Specification '${flowId}' already exists at ${this.bundleRel}/specs/${flowId}/spec.md`);
    }

    const title = String(payload.title || "").trim() || flowId;
    const kind = payload.kind === "PRD" ? "PRD" : "Spec";
    const hasChapters = Boolean(payload.hasChapters || kind === "PRD");
    const problem = String(payload.problem || "Define problem context and target outcomes.").trim();
    const goals = String(payload.goals || "- Establish public-seam contracts and verification gates.").trim();

    const fmLines = [
      "---",
      `type: ${kind}`,
      `flow_id: ${flowId}`,
      `title: ${JSON.stringify(title)}`,
      `description: ${JSON.stringify(problem.split("\n")[0].slice(0, 140))}`,
      "status: draft",
      "state: draft",
      `has_chapters: ${hasChapters ? "true" : "false"}`,
      ...(payload.parentPrd ? [`parent_prd: ${String(payload.parentPrd).trim()}`] : []),
      ...(hasChapters && kind === "Spec" ? ["current_chapter: ch01-foundation"] : []),
      "---",
      "",
    ];
    const bodyLines = [
      `# ${title}`,
      "",
      "## 1. Problem & Context",
      "",
      problem,
      "",
      "## 2. Goals & Non-Goals",
      "",
      goals,
      "",
      "## 3. Architecture & Public Seams",
      "",
      "- Document module boundaries, alternatives evaluated, and verification strategy.",
      "",
      "## 4. Roadmap Checklist",
      "",
      hasChapters
        ? "- [ ] `ch01-foundation` — Initial foundation chapter"
        : "- [ ] `t01` — Initial implementation task",
      "",
    ];
    writeTextAtomic(specFile, `${fmLines.join("\n")}${bodyLines.join("\n")}`);

    if (hasChapters && kind === "Spec") {
      const ch01 = path.join(specDir, "chapters", "ch01-foundation");
      fs.mkdirSync(path.join(ch01, "tasks"), { recursive: true });
      writeTextAtomic(
        path.join(specDir, "chapters", "index.md"),
        `# ${title} — Chapter Catalog\n\n- [ ] [ch01-foundation](ch01-foundation/spec.md) — Initial foundation chapter\n`,
      );
      writeTextAtomic(
        path.join(ch01, "spec.md"),
        [
          "---",
          "type: Spec",
          `flow_id: ${flowId}`,
          "chapter_id: ch01-foundation",
          `title: ${JSON.stringify(`${title} — Chapter 01`)}`,
          "status: draft",
          "state: pending",
          "planning_status: complete",
          "---",
          "",
          "# Chapter 01 — Foundation",
          "",
          "- [ ] `t01` — Define public interface and tests",
          "",
        ].join("\n"),
      );
    }

    const relPath = toPosixRelative(this.effectiveRoot, specFile);
    return {
      flowId,
      kind,
      title,
      relPath,
      absPath: specFile,
      dispatchCommand: formatFlowOperationPrompt(kind === "PRD" ? "prd" : "spec", {
        target: `${flowId} — ${title}`,
      }),
    };
  }

  /**
   * Materialize an implementation plan Markdown file directly into `.agents/bundles/specs/<flow_id>/`,
   * extracting real `[MODIFY]` / `[NEW]` / `[DELETE]` and workspace `file://` links into `files:`/`tests:`.
   *
   * @param {{ markdownText: string, sourcePath?: string | null, flowId?: string | null, title?: string | null }} options
   */
  importPlan({ markdownText, sourcePath = null, flowId = null, title = null } = {}) {
    const raw = String(markdownText || "").trim();
    if (!raw) throw new Error("Plan Markdown text is empty.");
    this.ensureInitialized();

    const h1 = raw.match(/^#\s+(.+)$/m)?.[1]?.trim();
    const inferredTitle = String(title || h1 || "Imported Plan").trim();
    const rawSlug = String(flowId || inferredTitle)
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 48);
    const cleanId = VALID_SLUG_RE.test(rawSlug) ? rawSlug : `plan-${Date.now().toString(36)}`;
    const goalMatch = raw.match(/##\s*(?:\[?Goal(?:\s+Description)?\]?|Summary)\s*\n+([^\n#][\s\S]*?)(?=\n##\s|$)/i);
    const cleanDesc = goalMatch ? goalMatch[1].trim().split(/\n+/)[0].slice(0, 220) : `${inferredTitle} plan.`;

    const sections = [];
    let current = null;
    let inFence = false;
    for (const line of raw.split(/\r?\n/)) {
      if (/^\s*(```|~~~)/.test(line)) {
        inFence = !inFence;
        continue;
      }
      if (inFence) continue;
      const h3 = line.match(/^###\s+(.+)$/);
      if (h3) {
        if (current && current.lines.length > 0) sections.push(current);
        current = { title: h3[1].trim(), lines: [] };
        continue;
      }
      const h4 = line.match(/^####\s+\[(?:MODIFY|NEW|DELETE)[^\]]*\]\s+(.+)$/i);
      if (h4) {
        if (!current) current = { title: inferredTitle, lines: [] };
        current.lines.push(h4[0]);
        continue;
      }
      if (/^##\s+(?!Verification|User Review|Open Questions)/i.test(line)) {
        if (current && current.lines.length > 0) sections.push(current);
        current = null;
        continue;
      }
      if (current) current.lines.push(line);
    }
    if (current && current.lines.length > 0) sections.push(current);

    const rootNorm = this.effectiveRoot.replace(/\\/g, "/").replace(/\/+$/, "");
    const extractPaths = (text) => {
      const files = [];
      const tests = [];
      const pushPath = (cand) => {
        let clean = String(cand || "").trim().replace(/^`+|`+$/g, "");
        if (!clean) return;
        if (/^file:\/\//i.test(clean)) {
          const decoded = uriToWorkspacePath(clean.split("#")[0]);
          if (!decoded) return;
          clean = decoded.replace(/\\/g, "/");
        } else {
          clean = clean.split("#")[0];
        }
        clean = clean.split("::")[0].trim();
        if (!clean || clean.includes("://")) return;
        if (clean.startsWith(`${rootNorm}/`)) {
          clean = clean.slice(rootNorm.length + 1);
        } else if (path.isAbsolute(clean)) {
          return;
        }
        clean = clean.replace(/^\.\//, "");
        if (!/[./]/.test(clean)) return;
        if (/(?:^|\/)tests?\//.test(clean) || /(?:^|\/)test_[^/]+\.py$/.test(clean)) {
          if (!tests.includes(clean)) tests.push(clean);
        } else if (!files.includes(clean)) {
          files.push(clean);
        }
      };
      for (const m of text.matchAll(/\[[^\]]+\]\(([^)\s]+)\)/g)) pushPath(m[1]);
      for (const m of text.matchAll(/`([A-Za-z0-9_./-]+\.[A-Za-z0-9]+(?:::[A-Za-z0-9_.]+)?)`/g)) pushPath(m[1]);
      return { files, tests };
    };

    const parsedTasks = [];
    for (const sec of sections) {
      if (/^(?:Automated Tests|Manual Verification)$/i.test(sec.title)) continue;
      const bodyText = sec.lines.join("\n");
      const { files, tests } = extractPaths(bodyText);
      const slugBase = sec.title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 32);
      const short = `t${String(parsedTasks.length + 1).padStart(2, "0")}`;
      parsedTasks.push({
        short,
        slug: `${short}-${slugBase || "task"}`,
        taskId: `${cleanId}:${short}`,
        title: sec.title,
        description: sec.lines.find((l) => l.trim().startsWith("- "))?.trim().slice(2) || sec.title,
        files,
        tests,
        read_set: [...files, ...tests],
      });
    }

    if (parsedTasks.length === 0) {
      const { files, tests } = extractPaths(raw);
      parsedTasks.push({
        short: "t01",
        slug: "t01-deliverable",
        taskId: `${cleanId}:t01`,
        title: inferredTitle,
        description: cleanDesc,
        files,
        tests,
        read_set: [...files, ...tests],
      });
    }

    const specDir = path.join(this.specsDir, cleanId);
    const written = [];
    const nowIso = new Date().toISOString();
    const headSha = this.#headSha() || "null";
    const detectedVerify = detectWorkspaceVerificationCommands(this.workspace).primary;
    const sourceRel = sourcePath && !path.isAbsolute(sourcePath) ? sourcePath : "implementation_plan.md";
    const checklist = parsedTasks.map((t) => `- [ ] ${t.short} — ${t.title} (tasks/${t.slug}.md)`).join("\n");

    const specMd = [
      "---",
      "type: Spec",
      `flow_id: ${cleanId}`,
      `title: ${JSON.stringify(inferredTitle)}`,
      `description: ${JSON.stringify(cleanDesc)}`,
      "status: draft",
      "state: planned",
      "has_chapters: false",
      "plan_revision: 1",
      `plan_commit: ${headSha}`,
      `current_task: ${JSON.stringify(parsedTasks[0].taskId)}`,
      "last_reviewed_commit: null",
      `created_at: ${nowIso}`,
      "sources:",
      "  - id: plan-src",
      `    resource: ${sourceRel}`,
      "    title: Imported implementation plan",
      "tags: [imported]",
      "---",
      "",
      `# ${inferredTitle}`,
      "",
      "<!-- truth: start -->",
      `- ${cleanDesc}[^plan-src]`,
      "<!-- truth: end -->",
      "",
      "## 1. Specification, Context & Provenance",
      "",
      `${cleanDesc}[^plan-src]`,
      "",
      "## 2. Requirements, Concrete Contracts & Architecture",
      "",
      `- ${cleanDesc}`,
      "",
      "## 3. Documentation & OKF Knowledge Plan",
      "",
      `- Keep \`${this.bundleRel}/index.md\` synchronized in present tense.`,
      "",
      "## 4. Requirement-to-Task Traceability Matrix",
      "",
      "| Requirement | Task | Verification |",
      "| --- | --- | --- |",
      ...parsedTasks.map((t) => `| R1 | ${t.taskId} | \`${detectedVerify}\` |`),
      "",
      "## 5. Implementation Plan",
      "",
      checklist,
      "",
      "## 6. Current State & Remaining Plan Snapshot",
      "",
      `- Active task: \`${parsedTasks[0].taskId}\`.`,
      "",
      `[^plan-src]: \`${sourceRel}\``,
      "",
    ].join("\n");

    const specPath = path.join(specDir, "spec.md");
    writeTextAtomic(specPath, specMd);
    written.push(toPosixRelative(this.effectiveRoot, specPath));

    for (const t of parsedTasks) {
      const taskPath = path.join(specDir, "tasks", `${t.slug}.md`);
      const taskMd = [
        "---",
        "type: Task",
        `id: ${JSON.stringify(t.taskId)}`,
        `title: ${JSON.stringify(t.title)}`,
        `description: ${JSON.stringify(t.description)}`,
        "status: draft",
        "state: pending",
        "priority: P1",
        "worksheet_format: compact",
        "verification_strategy: behavior_tdd",
        "depends_on: []",
        ...FrontmatterCodec.formatFieldLines("read_set", t.read_set),
        ...FrontmatterCodec.formatFieldLines("files", t.files),
        ...FrontmatterCodec.formatFieldLines("tests", t.tests),
        "estimated_loc: 120",
        "plan_revision: 1",
        `plan_commit: ${headSha}`,
        "commit: null",
        "claimed_by: null",
        "claimed_at: null",
        "sources:",
        "  - id: task-src",
        `    resource: ${t.files[0] || t.tests[0] || sourceRel}`,
        `    title: ${JSON.stringify(t.title)}`,
        "tags: [imported]",
        "---",
        "",
        "## Objective & Scope Boundary",
        "",
        `${t.description}[^task-src]`,
        "",
        "## Bounded Read Manifest",
        "",
        ...(t.read_set.length > 0 ? t.read_set.map((p) => `- \`${p}\``) : ["- See owning spec.md"]),
        "",
        "## Contracts & Edge Cases",
        "",
        "- Preserve public module seams and error semantics.",
        "",
        "## Test Matrix",
        "",
        ...(t.tests.length > 0 ? t.tests.map((p) => `- \`${p}\``) : ["- Add targeted public-seam tests."]),
        "",
        "## Verification",
        "",
        "```bash",
        detectedVerify,
        "```",
        "",
        "## Acceptance Criteria",
        "",
        "- [ ] Implementation and tests pass cleanly.",
        "",
        `[^task-src]: \`${t.files[0] || t.tests[0] || sourceRel}\``,
        "",
      ].join("\n");
      writeTextAtomic(taskPath, taskMd);
      written.push(toPosixRelative(this.effectiveRoot, taskPath));
    }

    return { flow_id: cleanId, spec_dir: toPosixRelative(this.effectiveRoot, specDir), written_files: written };
  }

  /**
   * Build the chapter + task dependency DAG and compute parallel lanes on separate files.
   *
   * @param {string} flowId
   */
  buildDag(flowId) {
    const spec = this.readSpec(flowId);
    const openComments = this.feedback
      .listForFlow(spec.flow_id)
      .filter((c) => c.state === "open" && c.commentKind !== "approval");
    return SpecEngine.buildDagFromSpec(spec, openComments);
  }

  /**
   * Build a DAG structure from any parsed `spec` object (disk, Git branch ref, or remote repo).
   *
   * @param {Record<string, any>} spec
   * @param {any[]} [openComments]
   */
  static buildDagFromSpec(spec, openComments = []) {
    const chList = Array.isArray(spec.chapters) ? spec.chapters : [];
    const chIds = chList.map((c) => c.chapter_id);
    const chDepsMap = new Map(chList.map((c) => [c.chapter_id, c.depends_on_chapters || []]));
    const chLayers = computeTopologicalLayers(chIds, chDepsMap);
    const graph = executionGraph(spec);
    const closedCh = new Set(chList.filter(reviewedChapter).map((c) => c.chapter_id));

    const allTasks = spec.has_chapters ? chList.flatMap((c) => c.tasks || []) : spec.tasks || [];
    const taskDepsMap = new Map();
    const resolvedEdges = new Map();
    for (const t of allTasks) {
      const deps = [];
      const edgeSrcs = [];
      for (const rawDep of t.depends_on || []) {
        const src = resolveTaskDependency(t, rawDep, allTasks, spec.flow_id);
        if (src && !deps.includes(src.id)) {
          deps.push(src.id);
          edgeSrcs.push(src);
        }
      }
      taskDepsMap.set(t.id, deps);
      resolvedEdges.set(t.id, edgeSrcs);
    }
    const taskLayers = computeTopologicalLayers(allTasks.map((t) => t.id), taskDepsMap);

    /** @type {Map<string, { chKey: string, layer: number, tasks: any[] }>} */
    const buckets = new Map();
    for (const t of allTasks) {
      const chKey = t.chapter_id || "_root";
      const layer = taskLayers.get(t.id) ?? 0;
      const bKey = `${chKey}::${layer}`;
      if (!buckets.has(bKey)) buckets.set(bKey, { chKey, layer, tasks: [] });
      buckets.get(bKey).tasks.push(t);
    }

    const parallel_lanes = [];
    const taskLaneMap = new WeakMap();
    for (const bucket of [...buckets.values()].sort(
      (a, b) => (a.chKey === b.chKey ? a.layer - b.layer : a.chKey === "_root" ? -1 : b.chKey === "_root" ? 1 : a.chKey.localeCompare(b.chKey)),
    )) {
      const owners = new Map();
      const overlaps = [];
      const lanes = [];
      for (const t of bucket.tasks) {
        const writePaths = ownershipPaths(t);
        for (const p of writePaths) {
          const prev = owners.get(p);
          if (prev && prev !== t.id && !overlaps.includes(p)) overlaps.push(p);
          else owners.set(p, t.id);
        }
        let laneIdx = lanes.findIndex((ln) => writePaths.every((p) => !ln.used.has(p)));
        if (laneIdx === -1) {
          laneIdx = lanes.length;
          lanes.push({ used: new Set(), taskIds: [] });
        }
        for (const p of writePaths) lanes[laneIdx].used.add(p);
        lanes[laneIdx].taskIds.push(t.id);
        taskLaneMap.set(t, laneIdx);
      }
      parallel_lanes.push({
        layer: bucket.layer,
        chapter_id: bucket.chKey === "_root" ? null : bucket.chKey,
        disjoint_write_sets: overlaps.length === 0,
        overlapping_paths: overlaps,
        groups: lanes.map((ln, idx) => ({ lane: idx, task_ids: ln.taskIds, files: Array.from(ln.used) })),
      });
    }

    const commentMatchesTask = (c, t) =>
      Boolean(c.taskId && (!c.chapterId || !t.chapter_id || c.chapterId === t.chapter_id) && (c.taskId === t.id || c.taskId === t.short_id || c.taskId === t.stem));

    const edges = [];
    for (const c of chList) {
      for (const dep of c.depends_on_chapters || []) {
        edges.push({ id: `ch:${dep}->${c.chapter_id}`, kind: "chapter", source: dep, target: c.chapter_id, unsatisfied: !closedCh.has(dep) });
      }
    }
    for (const t of allTasks) {
      for (const src of resolvedEdges.get(t.id) || []) {
        edges.push({ id: `task:${src.id}->${t.id}`, kind: "task", source: src.id, target: t.id, chapter_id: t.chapter_id, unsatisfied: !isClosedState(src.state) });
      }
    }

    return {
      ok: !graph.summary.findings.length,
      ...graph.summary,
      flow_id: spec.flow_id,
      title: spec.title,
      state: spec.state,
      has_chapters: Boolean(spec.has_chapters),
      plan_revision: spec.plan_revision ?? 1,
      current_chapter: spec.current_chapter || null,
      current_task: spec.current_task || null,
      chapters: chList.map((c) => ({
        id: c.chapter_id,
        chapter_id: c.chapter_id,
        title: c.title,
        state: c.state,
        planning_status: c.planning_status || "complete",
        replan_trigger: c.replan_trigger || null,
        depends_on_chapters: [...(c.depends_on_chapters || [])],
        layer: chLayers.get(c.chapter_id) ?? 0,
        rel_path: c.rel_path,
        open_comment_count: openComments.filter((cm) => cm.chapterId === c.chapter_id || (c.tasks || []).some((t) => commentMatchesTask(cm, t))).length,
        task_counts: c.task_counts,
        task_ids: (c.tasks || []).map((t) => t.id),
      })),
      tasks: allTasks.map((t) => ({
        id: t.id,
        short_id: t.short_id,
        stem: t.stem,
        chapter_id: t.chapter_id,
        title: t.title,
        state: t.state,
        claimed_by: t.claimed_by,
        depends_on: [...(t.depends_on || [])],
        files: [...(t.files || [])],
        tests: [...(t.tests || [])],
        lock_scopes: [...(t.lock_scopes || [])],
        estimated_loc: t.estimated_loc ?? null,
        rel_path: t.rel_path,
        layer: taskLayers.get(t.id) ?? 0,
        parallel_lane: taskLaneMap.get(t) ?? 0,
        open_comment_count: openComments.filter((cm) => commentMatchesTask(cm, t)).length,
      })),
      edges,
      parallel_lanes,
    };
  }

  /**
   * Run runtime dispatch readiness checks with cross-chapter scoped id matching,
   * upstream `depends_on` creation closure for `read_set`, and `DANGLING_TASK_DEP` detection.
   *
   * @param {string} flowId
   * @param {{ chapterId?: string | null, allReadyChapters?: boolean }} [options]
   */
  preflight(flowId, { chapterId = null, allReadyChapters = !chapterId } = {}) {
    const spec = this.readSpec(flowId);
    const graph = executionGraph(spec);
    const findings = [...graph.summary.findings];
    const add = (code, severity, relPath, message) => findings.push({ code, severity, path: relPath, message });

    const allTasks = spec.has_chapters ? spec.chapters.flatMap((c) => c.tasks) : spec.tasks;
    let targetChapter = null;
    let runnableChapters = [];
    let deferredChapters = [];
    let scopedScopes = [];

    if (spec.has_chapters) {
      const closedCh = new Set(spec.chapters.filter(reviewedChapter).map((c) => c.chapter_id));
      if (allReadyChapters && !chapterId) {
        const openReady = spec.chapters.filter(
          (c) => !isClosedState(c.state) && c.depends_on_chapters.every((depCh) => closedCh.has(depCh)),
        );
        runnableChapters = openReady.filter((c) => c.planning_status !== "empirical_dependent");
        deferredChapters = openReady
          .filter((c) => c.planning_status === "empirical_dependent")
          .map((c) => ({ chapter_id: c.chapter_id, reason: c.replan_trigger || "upstream baseline" }));

        if (runnableChapters.length === 0) {
          if (deferredChapters.length > 0) {
            const firstEmp = openReady.find((c) => c.planning_status === "empirical_dependent");
            add(
              "EMPIRICAL_REPLAN_REQUIRED",
              "error",
              firstEmp.rel_path,
              `Chapter '${firstEmp.chapter_id}' requires empirical replan (${firstEmp.replan_trigger || "upstream baseline"}).`,
            );
          } else if (spec.chapters.every((c) => isClosedState(c.state))) {
            add("NO_OPEN_CHAPTER", "error", spec.rel_path, `Spec '${spec.flow_id}' has no open chapter to run.`);
          } else {
            const blockedCh = spec.chapters.find((c) => !isClosedState(c.state));
            if (blockedCh) {
              for (const depCh of blockedCh.depends_on_chapters) {
                if (!closedCh.has(depCh)) {
                  add(
                    "CHAPTER_DEPENDENCY_OPEN",
                    "error",
                    blockedCh.rel_path,
                    `Chapter '${blockedCh.chapter_id}' depends on open chapter '${depCh}'.`,
                  );
                }
              }
            }
          }
        } else {
          targetChapter = runnableChapters[0];
          scopedScopes = runnableChapters.map((c) => ({
            tasks: c.tasks,
            ownerPlanRevision: c.plan_revision ?? spec.plan_revision,
          }));
        }
      } else {
        const requestedId =
          chapterId || spec.current_chapter || spec.chapters.find((c) => !isClosedState(c.state))?.chapter_id;
        if (!requestedId) {
          add("NO_OPEN_CHAPTER", "error", spec.rel_path, `Spec '${spec.flow_id}' has no open chapter to run.`);
        } else {
          targetChapter = spec.chapters.find((c) => c.chapter_id === requestedId) || null;
          if (!targetChapter) add("CHAPTER_MISSING", "error", spec.rel_path, `Chapter '${requestedId}' does not exist on disk.`);
        }
        if (targetChapter) {
          const scopeRel = targetChapter.rel_path;
          for (const depCh of targetChapter.depends_on_chapters) {
            if (!closedCh.has(depCh)) {
              add(
                "CHAPTER_DEPENDENCY_OPEN",
                "error",
                scopeRel,
                `Chapter '${targetChapter.chapter_id}' depends on open chapter '${depCh}'.`,
              );
            }
          }
          if (targetChapter.planning_status === "empirical_dependent") {
            add(
              "EMPIRICAL_REPLAN_REQUIRED",
              "error",
              scopeRel,
              `Chapter '${targetChapter.chapter_id}' requires empirical replan (${targetChapter.replan_trigger || "upstream baseline"}).`,
            );
          }
          scopedScopes = [{ tasks: targetChapter.tasks, ownerPlanRevision: targetChapter.plan_revision ?? spec.plan_revision }];
        }
      }
    } else {
      scopedScopes = [{ tasks: spec.tasks, ownerPlanRevision: spec.plan_revision }];
    }

    const upstreamCreatedPaths = (startTask) => {
      const created = new Set();
      const seen = new Set();
      const queue = startTask.depends_on.map((ref) => [startTask, ref]);
      while (queue.length > 0) {
        const [owner, rawDep] = queue.shift();
        const depTask = resolveTaskDependency(owner, rawDep, allTasks, spec.flow_id);
        if (!depTask || seen.has(depTask.id)) continue;
        seen.add(depTask.id);
        for (const f of depTask.files) created.add(taskRefPath(f));
        for (const nextDep of depTask.depends_on) queue.push([depTask, nextDep]);
      }
      return created;
    };

    const readyTasks = [];
    for (const scope of scopedScopes) {
      readyTasks.push(...this.#evaluatePreflightTasks(spec, scope.tasks, scope.ownerPlanRevision, allTasks, add, upstreamCreatedPaths).filter(graph.eligible));
    }
    const scopedOpenTasks = scopedScopes.flatMap((scope) => scope.tasks).filter((t) => !isClosedState(t.state));
    this.#checkPlanAnchors(spec, targetChapter, scopedOpenTasks, add);
    this.#checkSlowChapterChecks(spec, targetChapter, scopedOpenTasks, add);

    const sourceOwners = new Map();
    const overlappingPaths = [];
    const testOwners = new Map();
    const sharedTestFiles = [];
    for (const t of readyTasks) {
      for (const rawFile of t.files) {
        const clean = taskRefPath(rawFile);
        if (!clean) continue;
        const prev = sourceOwners.get(clean);
        if (prev && prev !== t.id && !overlappingPaths.includes(clean)) overlappingPaths.push(clean);
        else sourceOwners.set(clean, t.id);
      }
      for (const rawTest of t.tests) {
        const clean = taskRefPath(rawTest);
        if (!clean) continue;
        const prev = testOwners.get(clean);
        if (prev && prev !== t.id && !sharedTestFiles.includes(clean)) sharedTestFiles.push(clean);
        else testOwners.set(clean, t.id);
      }
    }

    return {
      ok: !findings.some((f) => f.severity === "error"),
      flow_id: spec.flow_id,
      chapter_id: targetChapter?.chapter_id || null,
      runnable_chapter_ids: spec.has_chapters
        ? allReadyChapters && !chapterId
          ? runnableChapters.map((c) => c.chapter_id)
          : targetChapter
            ? [targetChapter.chapter_id]
            : []
        : [],
      deferred_chapters: deferredChapters,
      all_ready_chapters: Boolean(allReadyChapters),
      ready_tasks: readyTasks.map((t) => ({ id: t.id, title: t.title, chapter_id: t.chapter_id || null, rel_path: t.rel_path })),
      disjoint_write_sets: overlappingPaths.length === 0,
      overlapping_paths: overlappingPaths,
      shared_test_files: sharedTestFiles,
      findings,
    };
  }

  #evaluatePreflightTasks(spec, tasks, ownerPlanRevision, allTasks, add, upstreamCreatedPaths) {
    const readyTasks = [];
    for (const task of tasks.filter((t) => !isClosedState(t.state))) {
      if (!["compact", "full", "quick"].includes(task.worksheet_format)) {
        add("WORKSHEET_FORMAT", "error", task.rel_path, `Invalid worksheet_format '${task.worksheet_format}'.`);
      } else if (task.worksheet_format === "compact" || task.worksheet_format === "full") {
        const expected = task.worksheet_format === "compact" ? COMPACT_TASK_HEADINGS : FULL_TASK_HEADINGS;
        if (!hasOrderedRequiredHeadings(task.headings, expected)) {
          add("WORKSHEET_INCOMPLETE", "error", task.rel_path, `Worksheet headings do not match '${task.worksheet_format}' contract.`);
        }
      }
      if (!task.verification_strategy || !task.has_verification_body) {
        add("VERIFICATION_MISSING", "error", task.rel_path, "Task must declare verification_strategy and non-empty ## Verification.");
      }
      if (ownerPlanRevision !== null && task.plan_revision !== null && task.plan_revision !== ownerPlanRevision) {
        add("PLAN_REVISION_DRIFT", "error", task.rel_path, `Task plan_revision (${task.plan_revision}) != spec plan_revision (${ownerPlanRevision}).`);
      }

      const selfCreated = new Set(task.files.map((f) => taskRefPath(f)));
      const depCreated = upstreamCreatedPaths(task);
      for (const ref of [...task.read_set, ...task.symbol_refs]) {
        // `localhost:3000`, `127.0.0.1:8080`, and `[::1]:8080` are network endpoints, not file anchors.
        if (/^(?:localhost|[\w.-]+\.localhost|(?:\d{1,3}\.){3}\d{1,3}|\[[0-9a-f:.]+\]):\d{1,5}(?:\/\S*)?$/i.test(String(ref).trim())) continue;
        const refText = String(ref);
        const rawSym = refText.includes("::") ? refText.slice(refText.indexOf("::") + 2) : "";
        const cleanPath = taskRefPath(ref);
        if (!cleanPath || /^(?:[a-z][a-z0-9+.-]*:|\/)/i.test(cleanPath)) continue;
        let absRef = null;
        for (const base of [this.workspace, this.effectiveRoot]) {
          try {
            const candidate = resolveConfinedPath(base, cleanPath);
            if (fs.existsSync(candidate)) {
              absRef = candidate;
              break;
            }
          } catch {
            // Outside workspace root.
          }
        }
        if (!absRef) {
          if (!selfCreated.has(cleanPath) && !depCreated.has(cleanPath)) {
            add("TARGET_PATH_MISSING", "error", task.rel_path, `Referenced path '${cleanPath}' does not exist and is not created by this task or upstream dependencies.`);
          }
          continue;
        }
        if (rawSym && rawSym.trim() && fs.statSync(absRef).isFile()) {
          const sym = rawSym.trim();
          const text = readTextSafe(absRef) || "";
          if (sym && !repoSymbolDefined(text, sym, cleanPath)) {
            add("TARGET_SYMBOL_MISSING", "warning", task.rel_path, `Symbol '${sym}' is not defined in '${cleanPath}'.`);
          }
        }
      }

      let allDepsResolvedAndClosed = true;
      for (const rawDep of task.depends_on) {
        const depTask = resolveTaskDependency(task, rawDep, allTasks, spec.flow_id);
        if (!depTask) {
          allDepsResolvedAndClosed = false;
        } else if (!isClosedState(depTask.state)) {
          allDepsResolvedAndClosed = false;
        }
      }
      if (allDepsResolvedAndClosed && task.state !== "blocked") readyTasks.push(task);
    }
    return readyTasks;
  }

  /**
   * Warn when `plan_commit` / `last_reviewed_commit` are not in the repository, or when
   * `plan_commit..HEAD` changed files the open tasks read (their line anchors may be stale).
   */
  #checkPlanAnchors(spec, targetChapter, openTasks, add) {
    if (!this.#git(["rev-parse", "--is-inside-work-tree"])) return;
    const stamps = [
      ["plan_commit", spec.plan_commit, spec.rel_path],
      ["last_reviewed_commit", spec.last_reviewed_commit, spec.rel_path],
      ["last_reviewed_commit", targetChapter?.last_reviewed_commit, targetChapter?.rel_path],
    ];
    for (const [key, sha, relPath] of stamps) {
      if (!sha || !HEX_SHA_RE.test(sha) || /^0+$/.test(sha) || this.#git(["cat-file", "-e", `${sha}^{commit}`]) !== null) continue;
      add("PLAN_COMMIT_MISSING", "warning", relPath, `${key} ${sha} is not in this repository; re-verify the plan's anchors and stamp a current commit.`);
    }
    if (!spec.plan_commit || !HEX_SHA_RE.test(spec.plan_commit)) return;
    const changed = this.#git(["diff", "--name-only", `${spec.plan_commit}..HEAD`]);
    if (!changed) return;
    const changedSet = new Set(changed.split("\n").map((l) => l.trim()).filter(Boolean));
    // A Markdown concept whose OKF ContentHash is unchanged only moved YAML layout or `generated`.
    const factualChange = (relPath) => {
      if (!/\.md$/i.test(relPath)) return true;
      const before = this.#git(["show", `${spec.plan_commit}:${relPath}`]);
      const after = this.#git(["show", `HEAD:${relPath}`]);
      return before === null || after === null || computeConceptContentHash(before) !== computeConceptContentHash(after);
    };
    const stale = [...new Set(openTasks.flatMap((t) => t.read_set.map(taskRefPath)))]
      .filter((p) => changedSet.has(p) && factualChange(p))
      .sort();
    if (stale.length > 0) {
      const shown = stale.slice(0, 5).join(", ");
      const more = stale.length > 5 ? ` (+${stale.length - 5} more)` : "";
      add("PLAN_ANCHORS_STALE", "warning", spec.rel_path, `Files in read_set changed since plan_commit ${spec.plan_commit}: ${shown}${more}.`);
    }
  }

  /**
   * Warn when a chapter check (task `## Verification` or the owner spec's Implementation Plan)
   * runs a target from `workflow_preferences.slow_check_targets`.
   */
  #checkSlowChapterChecks(spec, targetChapter, openTasks, add) {
    const prefs = readJsonSafe(path.join(this.effectiveRoot, ".agents", "setup-state.json"))?.workflow_preferences;
    const targets = Array.isArray(prefs?.slow_check_targets) ? prefs.slow_check_targets.map(String) : DEFAULT_SLOW_CHECK_TARGETS;
    if (targets.length === 0) return;
    const isSlow = slowTargetMatcher(targets);
    const ownerPath = targetChapter ? path.join(spec.spec_dir, "chapters", targetChapter.chapter_id, "spec.md") : spec.spec_path;
    const sources = [
      ...openTasks.map((t) => [t.rel_path, t.verification_commands]),
      [toPosixRelative(this.effectiveRoot, ownerPath), implementationPlanCommands(readTextSafe(ownerPath) || "")],
    ];
    const reported = new Set();
    for (const [relPath, commands] of sources) {
      for (const cmd of commands) {
        for (const target of commandTargets(cmd)) {
          const key = `${relPath}\0${target}`;
          if (reported.has(key) || !isSlow(target)) continue;
          reported.add(key);
          add("SLOW_CHAPTER_CHECK", "warning", relPath, `Chapter check runs slow target '${target}' (${cmd}); keep chapter checks under 60s and run it at finish.`);
        }
      }
    }
  }

  #git(args) {
    try {
      return execFileSync("git", ["-C", this.workspace, ...args], {
        encoding: "utf8",
        timeout: 5000,
        stdio: ["ignore", "pipe", "ignore"],
      });
    } catch {
      return null;
    }
  }

  /**
   * Synchronize checklist markers, SHAs, and `current_task` / `current_chapter` / `state` in code (`0` LLM tokens).
   *
   * @param {{ flowId: string, chapterId?: string | null, dryRun?: boolean, releaseStaleClaims?: boolean, staleAfterSeconds?: number }} params
   */
  syncChecklists(params) {
    return params?.dryRun ? this.#syncChecklists(params) : this.withLock(() => this.#syncChecklists(params));
  }

  #syncChecklists({ flowId, chapterId = null, dryRun = false, releaseStaleClaims = true, staleAfterSeconds = 900 }) {
    let spec = this.readSpec(flowId);
    const updatedFiles = [];
    const releasedClaims = [];

    if (releaseStaleClaims) {
      const nowMs = Date.now();
      const staleMs = Math.max(60, Number(staleAfterSeconds) || 900) * 1000;
      const candidateTasks = spec.has_chapters
        ? spec.chapters.filter((c) => !chapterId || c.chapter_id === chapterId).flatMap((c) => c.tasks)
        : spec.tasks;
      for (const task of candidateTasks) {
        if (task.state !== "in_progress" || (task.commit && HEX_SHA_RE.test(task.commit))) continue;
        if (!task.claimed_at) continue;
        const parsedMs = Date.parse(task.claimed_at);
        if (!Number.isFinite(parsedMs) || nowMs - parsedMs < staleMs) continue;
        releasedClaims.push(task.id);
        if (!dryRun) {
          writeTaskUpdates(task, { state: "pending", claimed_by: null, claimed_at: null });
          updatedFiles.push(task.rel_path);
        }
      }
      if (releasedClaims.length > 0 && !dryRun) {
        sharedParseMemo.invalidate(this.effectiveRoot);
        spec = this.readSpec(flowId);
      }
    }

    if (spec.has_chapters) {
      let anyChapterChanged = false;
      for (const ch of spec.chapters) {
        if (chapterId && ch.chapter_id !== chapterId) continue;
        const chSpecPath = path.join(spec.spec_dir, "chapters", ch.chapter_id, "spec.md");
        const { changed } = this.#syncOwnerSpecTasks(chSpecPath, ch.tasks, { dryRun });
        if (changed) {
          anyChapterChanged = true;
          updatedFiles.push(toPosixRelative(this.effectiveRoot, chSpecPath));
        }
      }
      if (anyChapterChanged && !dryRun) {
        sharedParseMemo.invalidate(this.effectiveRoot);
        spec = this.readSpec(flowId);
      }
      const allTasks = spec.chapters.flatMap((c) => c.tasks);
      const chIndexPath = path.join(spec.spec_dir, "chapters", "index.md");
      const { rootChanged, indexChanged } = this.#syncMultiChapterRoot(spec.spec_path, chIndexPath, spec.chapters, {
        dryRun,
        allTasks,
      });
      if (rootChanged) updatedFiles.push(spec.rel_path);
      if (indexChanged) updatedFiles.push(toPosixRelative(this.effectiveRoot, chIndexPath));
    } else {
      const { changed } = this.#syncOwnerSpecTasks(spec.spec_path, spec.tasks, { dryRun });
      if (changed) updatedFiles.push(spec.rel_path);
    }

    sharedParseMemo.invalidate(this.effectiveRoot);
    return {
      ok: true,
      flow_id: spec.flow_id,
      dry_run: dryRun,
      release_stale_claims: Boolean(releaseStaleClaims),
      released_claims: releasedClaims,
      updated_files: Array.from(new Set(updatedFiles)),
    };
  }

  /**
   * Claim active tasks consistently before dispatching parallel workers.
   *
   * @param {{ flowId: string, taskIds: string[], chapterId?: string | null, claimedBy?: string, claimedAt?: string | null, sync?: boolean, releaseStaleClaims?: boolean }} params
   */
  claimTasks(params) {
    return this.withLock(() => this.#claimTasks(params));
  }

  #claimTasks({
    flowId,
    taskIds = [],
    chapterId = null,
    claimedBy = "coordinator:scheduler",
    claimedAt = null,
    sync = true,
    releaseStaleClaims = false,
  }) {
    const spec = this.readSpec(flowId);
    const pool = spec.has_chapters
      ? spec.chapters.filter((c) => !chapterId || c.chapter_id === chapterId).flatMap((c) => c.tasks)
      : spec.tasks;
    const timestamp = claimedAt || new Date().toISOString();
    const claimed = [];
    const skipped = [];

    const graph = executionGraph(spec);
    const requested = new Set();
    for (const ref of taskIds) {
      const matches = pool.filter((t) => matchesTaskRef(t, ref));
      const task = matches[0];
      if (matches.length !== 1) {
        skipped.push({ ref, reason: matches.length ? "ambiguous" : "not_found" });
      } else if (isClosedState(task.state)) {
        skipped.push({ ref: task.id, reason: `already_${task.state}` });
      } else if (!graph.ready(task)) {
        skipped.push({ ref: task.id, reason: graph.summary.blocked.find((b) => b.id === task.id)?.reasons[0] || "invalid_graph" });
      } else {
        requested.add(task);
      }
    }
    // Validate the entire group under the lock before reserving any worksheet.
    if (skipped.length) return { ok: false, flow_id: spec.flow_id, claimed, skipped };
    for (const task of requested) {
      writeTaskUpdates(task, { state: "in_progress", claimed_by: claimedBy, claimed_at: timestamp });
      claimed.push(task.id);
    }

    sharedParseMemo.invalidate(this.effectiveRoot);
    if (sync && claimed.length > 0) {
      this.syncChecklists({ flowId: spec.flow_id, chapterId, releaseStaleClaims });
    }
    return { ok: true, flow_id: spec.flow_id, claimed, skipped };
  }

  /**
   * Deterministically complete or block tasks from coordinator receipts without releasing sibling claims.
   *
   * Each receipt's `status` is `completed` (default) or `blocked`; any other value throws before
   * any file is written.
   *
   * @param {{ flowId: string, completions: Array<string | Record<string, any>>, sync?: boolean, releaseStaleClaims?: boolean, dryRun?: boolean }} params
   */
  completeTasks(params) {
    return params?.dryRun ? this.#completeTasks(params) : this.withLock(() => this.#completeTasks(params));
  }

  #completeTasks({ flowId, claimedBy = "coordinator:scheduler", completions = [], sync = true, releaseStaleClaims = false, dryRun = false }) {
    const items = completions.map((entry) => {
      const item = typeof entry === "string" ? { taskId: entry } : entry || {};
      const nextStatus = String(item.status ?? "completed").trim().toLowerCase();
      if (!COMPLETION_STATUSES.has(nextStatus)) {
        const ref = item.taskId || item.task_id || item.id || item.task_rel_path || "";
        throw new Error(
          `Unsupported completion status '${item.status}' for task '${ref}'; expected one of: ${[...COMPLETION_STATUSES].join(", ")}.`,
        );
      }
      return { item, nextStatus };
    });
    const spec = this.readSpec(flowId);
    const allTasks = spec.has_chapters ? spec.chapters.flatMap((c) => c.tasks) : spec.tasks;
    const completed = [];
    const blocked = [];
    const missing = [];
    const verifiedAt = new Date().toISOString();

    const resolved = items.map(({ item, nextStatus }) => {
      const ref = String(item.taskId || item.task_id || item.id || item.task_rel_path || "").trim();
      const matches = allTasks.filter((t) => matchesTaskRef(t, ref));
      if (matches.length > 1) throw new Error(`Ambiguous task '${ref}'`);
      const task = matches[0];
      if (task && (task.claimed_by || "coordinator:scheduler") !== claimedBy && task.worksheet_format !== "checklist") throw new Error(`Claim owner mismatch for '${ref}'`);
      if (!task && ref) missing.push(ref);
      return { task, item, nextStatus };
    });
    for (const { task, item, nextStatus } of resolved) {
      if (!task) continue;
      if (nextStatus === "blocked") {
        blocked.push(task.id);
        if (!dryRun) {
          writeTaskUpdates(task, {
            state: "blocked",
            claimed_by: null,
            claimed_at: null,
            ...(item.blocked_reason ? { blocked_reason: String(item.blocked_reason) } : {}),
          });
        }
        continue;
      }

      const rawSha = String(item.commit || item.code_commit || "").trim();
      const validSha = HEX_SHA_RE.test(rawSha) ? rawSha : task.commit && HEX_SHA_RE.test(task.commit) ? task.commit : null;
      const deferredCommit = Boolean(item.commit_deferred_to_coordinator);
      const nextCommit = validSha || (deferredCommit ? "pending_coordinator" : task.commit || null);

      completed.push(task.id);
      if (!dryRun) {
        const updates = {
          state: "completed",
          claimed_by: null,
          claimed_at: null,
          commit: nextCommit,
          last_verified_at: String(item.verified_at || verifiedAt),
        };
        if (validSha) updates.last_verified_commit = validSha;
        if (item.verification_evidence) updates.verification_evidence = String(item.verification_evidence);
        writeTaskUpdates(task, updates);
      }
    }

    sharedParseMemo.invalidate(this.effectiveRoot);
    const syncResult = sync
      ? this.syncChecklists({ flowId: spec.flow_id, releaseStaleClaims, dryRun })
      : null;

    return {
      ok: true,
      flow_id: spec.flow_id,
      dry_run: dryRun,
      completed,
      drained_chapters: spec.chapters
        .filter((c) => !reviewedChapter(c) && c.tasks.some((t) => completed.includes(t.id))
          && c.tasks.every((t) => completed.includes(t.id) || (isClosedState(t.state) && !blocked.includes(t.id))))
        .map((c) => c.chapter_id),
      blocked,
      missing,
      sync: syncResult,
    };
  }

  /** Record an independent review only when its snapshot contains all task commits. */
  reviewChapter({ flowId, chapterId, commit }) {
    return this.withLock(() => {
      const spec = this.readSpec(flowId);
      const chapter = spec.chapters.find((c) => c.chapter_id === chapterId);
      if (!chapter?.tasks.length || !isClosedState(chapter.state) || chapter.planning_status !== "complete") {
        throw new Error(`Chapter '${chapterId}' is not complete`);
      }
      if (!HEX_SHA_RE.test(commit || "") || this.#git(["merge-base", "--is-ancestor", commit, "HEAD"]) === null) {
        throw new Error("Review commit must be in the working branch history");
      }
      for (const task of chapter.tasks) {
        if (!isClosedState(task.state) || !HEX_SHA_RE.test(task.commit || "") ||
            this.#git(["merge-base", "--is-ancestor", task.commit, commit]) === null) {
          throw new Error(`Review commit does not cover task '${task.id}'`);
        }
      }
      const file = path.join(spec.spec_dir, "chapters", chapterId, "spec.md");
      const text = fs.readFileSync(file, "utf8");
      writeTextAtomic(file, FrontmatterCodec.updateKeys(text, { last_reviewed_commit: commit }));
      sharedParseMemo.invalidate(this.effectiveRoot);
      this.syncChecklists({ flowId, chapterId, releaseStaleClaims: false });
      return { ok: true, flow_id: flowId, chapter_id: chapterId, last_reviewed_commit: commit };
    });
  }

  /**
   * Release an active claim on a task worksheet and sync checklists.
   *
   * @param {{ flowId: string, taskId: string, chapterId?: string | null }} params
   */
  releaseClaim(params) {
    return this.withLock(() => this.#releaseClaim(params));
  }

  #releaseClaim({ flowId, taskId, chapterId = null, claimedBy = "coordinator:scheduler" }) {
    const spec = this.readSpec(flowId);
    const pool = spec.has_chapters
      ? spec.chapters.filter((c) => !chapterId || c.chapter_id === chapterId).flatMap((c) => c.tasks)
      : spec.tasks;
    const matches = pool.filter((t) => matchesTaskRef(t, taskId));
    if (matches.length > 1) throw new Error(`Ambiguous task '${taskId}'`);
    const match = matches[0];
    if (match && (match.claimed_by || "coordinator:scheduler") !== claimedBy && match.worksheet_format !== "checklist") throw new Error(`Claim owner mismatch for '${taskId}'`);
    if (!match) throw new Error(`Task '${taskId}' not found in spec '${flowId}'.`);
    writeTaskUpdates(match, {
      claimed_by: null,
      claimed_at: null,
      ...(match.state === "in_progress" && !match.commit ? { state: "pending" } : {}),
    });
    this.syncChecklists({ flowId: spec.flow_id, chapterId: match.chapter_id || null });
    return { released: true, flow_id: spec.flow_id, task_id: match.id, path: match.rel_path };
  }

  /**
   * Combine spec review metadata, comments, and DAG for UI & CLI inspection.
   *
   * @param {string} flowId
   */
  getSpecReview(flowId) {
    const spec = this.readSpec(flowId);
    const specMarkdown = readTextSafe(spec.spec_path) || "";
    const dag = this.buildDag(spec.flow_id);
    const meta = this.feedback.readMeta(spec.flow_id);
    const viewer = resolveAuthorIdentity(this.workspace).email;
    const comments = this.feedback.listForFlow(spec.flow_id, { viewerEmail: viewer });
    const { openCommentCount, addressedCommentCount, approvalCount } = SpecComment.summarize(comments);
    const hasOpenChangeRequest = comments.some((c) => c.state === "open" && c.commentKind === "change_request");

    let derived = "draft";
    if (hasOpenChangeRequest) derived = "changes_requested";
    else if (approvalCount > 0 && openCommentCount === 0) derived = "approved";
    else if (openCommentCount > 0) derived = "in_review";
    else if (addressedCommentCount > 0) derived = "addressed";

    return {
      ok: true,
      id: meta.id || spec.flow_id,
      flowId: spec.flow_id,
      title: spec.title,
      planRevision: spec.plan_revision ?? 1,
      reviewState: meta.reviewState || derived,
      specMarkdown,
      dag,
      contentSha256: sha256Hex(specMarkdown),
      openCommentCount,
      addressedCommentCount,
      approvalCount,
      comments,
      revisePromptMarkdown: this.feedback.buildRevisePrompt(spec.flow_id, spec.flow_id, comments),
    };
  }

  #readSpecDir(specDir) {
    const rootSpecPath = path.join(specDir, "spec.md");
    if (!fs.existsSync(rootSpecPath)) return null;
    const doc = parseFileMemoized(rootSpecPath);
    if (!doc) return null;
    const flowId = doc.text("flow_id") || path.basename(specDir);
    const relPath = toPosixRelative(this.effectiveRoot, rootSpecPath);
    const state = (doc.text("state") || doc.text("status") || "draft").toLowerCase();
    const chaptersDir = path.join(specDir, "chapters");
    const hasChapters = Boolean(doc.bool("has_chapters") || isExistingDir(chaptersDir));

    const chapters = [];
    if (hasChapters && isExistingDir(chaptersDir)) {
      for (const chEnt of fs.readdirSync(chaptersDir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
        if (!chEnt.isDirectory() || !chEnt.name.startsWith("ch")) continue;
        const chapterId = chEnt.name;
        const chSpecPath = path.join(chaptersDir, chapterId, "spec.md");
        const chDoc = fs.existsSync(chSpecPath) ? parseFileMemoized(chSpecPath) : null;
        const chRel = fs.existsSync(chSpecPath) ? toPosixRelative(this.effectiveRoot, chSpecPath) : relPath;
        const chTasksDir = path.join(chaptersDir, chapterId, "tasks");
        const rawTasks = isExistingDir(chTasksDir)
          ? walkMarkdownFiles(chTasksDir)
              .filter((f) => path.basename(f) !== "index.md")
              .map((f) => readTaskWorksheet(f, this.effectiveRoot, { flowId, chapterId }))
          : [];
        const tasks = reconcileChecklistWithTasks(chDoc?.body || "", rawTasks, {
          flowId,
          chapterId,
          specRelPath: chRel,
          specAbsPath: chSpecPath,
        });
        const completed = tasks.filter((t) => isClosedState(t.state)).length;
        const chState = (
          chDoc?.text("state") ||
          chDoc?.text("status") ||
          (tasks.length > 0 && completed === tasks.length ? "completed" : completed > 0 ? "active" : "pending")
        ).toLowerCase();
        chapters.push({
          chapter_id: chapterId,
          title: chDoc?.text("title") || chDoc?.body.match(/^#\s+(.+?)\s*$/m)?.[1] || chapterId,
          state: chState,
          planning_status: chDoc?.text("planning_status") || "complete",
          planning_quality: (chDoc?.text("planning_quality") || "standard").toLowerCase(),
          planning_degraded_reason: chDoc?.text("planning_degraded_reason") || null,
          depends_on_chapters: chDoc ? chDoc.textList("depends_on_chapters") : [],
          replan_trigger: chDoc?.text("replan_trigger") || null,
          plan_commit: chDoc?.text("plan_commit") || doc.text("plan_commit"),
          plan_revision: chDoc?.integer("plan_revision") ?? doc.integer("plan_revision"),
          last_reviewed_commit: chDoc?.text("last_reviewed_commit") || null,
          rel_path: chRel,
          tasks,
          task_counts: SpecEngine.#summarizeTasks(tasks),
        });
      }
    }

    const directTasksDir = path.join(specDir, "tasks");
    const rawDirect = isExistingDir(directTasksDir)
      ? walkMarkdownFiles(directTasksDir)
          .filter((f) => path.basename(f) !== "index.md")
          .map((f) => readTaskWorksheet(f, this.effectiveRoot, { flowId }))
      : [];
    const directTasks = reconcileChecklistWithTasks(doc.body, rawDirect, {
      flowId,
      chapterId: null,
      specRelPath: relPath,
      specAbsPath: rootSpecPath,
    });

    const degradedChapter = chapters.find((c) => c.planning_quality === "degraded");
    const planningQuality =
      (doc.text("planning_quality") || "").toLowerCase() === "degraded" || degradedChapter
        ? "degraded"
        : "standard";
    const planningDegradedReason =
      doc.text("planning_degraded_reason") || degradedChapter?.planning_degraded_reason || null;

    return {
      flow_id: flowId,
      title: doc.text("title") || doc.body.match(/^#\s+(.+?)\s*$/m)?.[1] || flowId,
      type: doc.text("type") || "Spec",
      description: doc.text("description") || "",
      status: doc.text("status") || "draft",
      state,
      planning_status: doc.text("planning_status") || "complete",
      planning_quality: planningQuality,
      planning_degraded_reason: planningDegradedReason,
      planned_with_model: doc.text("planned_with_model") || null,
      parent_prd: doc.text("parent_prd") || null,
      has_chapters: hasChapters,
      plan_revision: doc.integer("plan_revision"),
      current_chapter: doc.text("current_chapter") || chapters.find((c) => !isClosedState(c.state))?.chapter_id || null,
      current_task: doc.text("current_task") || null,
      plan_commit: doc.text("plan_commit") || null,
      last_reviewed_commit: doc.text("last_reviewed_commit") || null,
      spec_dir: specDir,
      spec_path: rootSpecPath,
      rel_path: relPath,
      chapters,
      tasks: directTasks,
      task_counts: SpecEngine.#summarizeTasks(chapters.length > 0 ? chapters.flatMap((c) => c.tasks) : directTasks),
    };
  }

  static #summarizeTasks(tasks) {
    const counts = { total: tasks.length, completed: 0, in_progress: 0, pending: 0, blocked: 0, deferred: 0 };
    for (const t of tasks) {
      if (t.state === "completed" || t.state === "closed") counts.completed += 1;
      else if (t.state === "in_progress" || t.state === "active") counts.in_progress += 1;
      else if (t.state === "blocked") counts.blocked += 1;
      else if (t.state === "deferred" || t.state === "skipped") counts.deferred += 1;
      else counts.pending += 1;
    }
    return counts;
  }

  #computeNextForSpec(spec) {
    const graph = executionGraph(spec);
    if (spec.has_chapters) {
      const closedCh = new Set(spec.chapters.filter(reviewedChapter).map((c) => c.chapter_id));
      const openReady = spec.chapters.filter(
        (ch) => !isClosedState(ch.state) && ch.depends_on_chapters.every((d) => closedCh.has(d)),
      );
      const runnable = openReady.filter((ch) => ch.planning_status !== "empirical_dependent");
      const deferred = openReady.filter((ch) => ch.planning_status === "empirical_dependent");

      if (runnable.length > 0) {
        const readyAcross = runnable.flatMap((ch) => ch.tasks.filter(graph.ready));
        return {
          flow_id: spec.flow_id,
          chapter_id: runnable[0].chapter_id,
          chapter_ids: runnable.map((ch) => ch.chapter_id),
          deferred_chapters: deferred.map((ch) => ch.chapter_id),
          planning_status: "complete",
          ready_tasks: readyAcross.map((t) => ({ id: t.id, title: t.title, chapter_id: t.chapter_id, rel_path: t.rel_path })),
        };
      }

      if (deferred.length > 0) {
        const ch = deferred[0];
        return {
          flow_id: spec.flow_id,
          chapter_id: ch.chapter_id,
          chapter_ids: [],
          deferred_chapters: deferred.map((dch) => dch.chapter_id),
          planning_status: ch.planning_status,
          ready_tasks: [],
        };
      }
      return null;
    }
    const ready = spec.tasks.filter(graph.ready);
    if (ready.length === 0) return null;
    return {
      flow_id: spec.flow_id,
      chapter_id: null,
      chapter_ids: [],
      deferred_chapters: [],
      planning_status: "complete",
      ready_tasks: ready.map((t) => ({ id: t.id, title: t.title, chapter_id: null, rel_path: t.rel_path })),
    };
  }

  #syncOwnerSpecTasks(specPath, tasks, { dryRun = false } = {}) {
    if (!fs.existsSync(specPath)) return { changed: false };
    const original = readTextSafe(specPath) || "";
    const doc = FrontmatterDocument.parse(original);
    const lines = original.split("\n");
    let inFm = false;
    let fmClosed = false;
    let inFence = false;
    const matched = new Set();

    const rewritten = lines.map((line, idx) => {
      if (idx === 0 && line.trim() === "---") {
        inFm = true;
        return line;
      }
      if (inFm) {
        if (line.trim() === "---") {
          inFm = false;
          fmClosed = true;
        }
        return line;
      }
      if (!fmClosed && doc.hasFrontmatter) return line;
      if (/^\s*(```|~~~)/.test(line)) {
        inFence = !inFence;
        return line;
      }
      if (inFence) return line;
      const m = line.match(CHECKLIST_LINE_RE);
      if (!m) return line;
      const [, prefix, , spacing, , rest] = m;
      const task = taskForChecklistLabel(rest.replace(TRAILING_SHA_RE, ""), tasks)?.task;
      if (!task) return line;
      matched.add(task.filename || task.id);
      const mark = expectedMarkerForState(task.state);
      const sha = mark === "x" && task.commit && HEX_SHA_RE.test(task.commit) ? `[${task.commit.slice(0, 7)}] ` : "";
      return `${prefix}[${mark}]${spacing}${sha}${sha ? rest.replace(TRAILING_SHA_RE, "") : rest}`;
    });

    const missing = tasks.filter((t) => t.filename && !matched.has(t.filename));
    if (missing.length > 0) {
      const planIdx = rewritten.findIndex((l) => l.trim() === "## 5. Implementation Plan");
      const insertLines = missing.map((t) => {
        const mark = expectedMarkerForState(t.state);
        const sha = mark === "x" && t.commit && HEX_SHA_RE.test(t.commit) ? `[${t.commit.slice(0, 7)}] ` : "";
        return `- [${mark}] ${sha}${t.short_id} — ${t.title} (tasks/${t.filename})`;
      });
      if (planIdx >= 0) rewritten.splice(planIdx + 2, 0, ...insertLines);
      else rewritten.push("", "## 5. Implementation Plan", "", ...insertLines);
    }

    const openTask = tasks.find((t) => t.state === "in_progress") || tasks.find((t) => !isClosedState(t.state)) || null;
    const allClosed = tasks.length > 0 && tasks.every((t) => isClosedState(t.state));
    const anyStarted = tasks.some((t) => t.state === "in_progress" || isClosedState(t.state));
    const curState = (doc.text("state") || "planned").toLowerCase();
    let nextState = curState;
    if (DEFERRED_STATES.has(curState) || tasks.length === 0) {
      nextState = curState;
    } else if (allClosed) {
      nextState = curState === "closed" ? "closed" : "completed";
    } else if (isClosedState(curState)) {
      nextState = anyStarted ? "active" : "planned";
    } else if ((curState === "planned" || curState === "pending" || curState === "ready") && anyStarted) {
      nextState = "active";
    }

    const updated = FrontmatterCodec.updateKeys(rewritten.join("\n"), {
      current_task: openTask ? openTask.id : null,
      state: nextState,
    });
    const changed = updated !== original;
    if (changed && !dryRun) writeTextAtomic(specPath, updated);
    return { changed };
  }

  #syncMultiChapterRoot(rootSpecPath, chIndexPath, chStatuses, { dryRun = false, allTasks = [] } = {}) {
    if (!fs.existsSync(rootSpecPath)) return false;
    const original = readTextSafe(rootSpecPath) || "";
    const doc = FrontmatterDocument.parse(original);
    let inFm = false;
    let inFence = false;

    const rewritten = original.split("\n").map((line, idx) => {
      if (idx === 0 && line.trim() === "---") {
        inFm = true;
        return line;
      }
      if (inFm) {
        if (line.trim() === "---") inFm = false;
        return line;
      }
      if (/^\s*(```|~~~)/.test(line)) {
        inFence = !inFence;
        return line;
      }
      if (inFence) return line;
      const m = line.match(CHECKLIST_LINE_RE);
      if (!m) return line;
      const [, prefix, , spacing, , rest] = m;
      const ch = chapterForLabel(rest, chStatuses, { leading: true });
      if (!ch) return line;
      const mark = expectedMarkerForState(ch.state);
      const sha = mark === "x" && ch.last_reviewed_commit && HEX_SHA_RE.test(ch.last_reviewed_commit) ? `[${ch.last_reviewed_commit.slice(0, 7)}] ` : "";
      return `${prefix}[${mark}]${spacing}${sha}${sha ? rest.replace(TRAILING_SHA_RE, "") : rest}`;
    });

    const openCh = chStatuses.find((c) => !isClosedState(c.state)) || null;
    const activeCh = chStatuses.find((c) => c.state === "active") || openCh;
    const allClosed = chStatuses.length > 0 && chStatuses.every((c) => isClosedState(c.state));
    const anyActive = chStatuses.some((c) => c.state === "active" || isClosedState(c.state));
    const curState = (doc.text("state") || "planned").toLowerCase();
    let nextState = curState;
    if (DEFERRED_STATES.has(curState) || chStatuses.length === 0) {
      nextState = curState;
    } else if (allClosed) {
      nextState = curState === "closed" ? "closed" : "completed";
    } else if (isClosedState(curState)) {
      nextState = anyActive ? "active" : "planned";
    } else if ((curState === "planned" || curState === "pending" || curState === "ready") && anyActive) {
      nextState = "active";
    }

    const activeTask =
      allTasks.find((t) => t.state === "in_progress") ||
      (activeCh?.tasks || []).find((t) => !isClosedState(t.state)) ||
      null;

    const updated = FrontmatterCodec.updateKeys(rewritten.join("\n"), {
      current_chapter: activeCh ? activeCh.chapter_id : null,
      current_task: activeTask ? activeTask.id : null,
      state: nextState,
    });
    const changed = updated !== original;
    if (changed && !dryRun) writeTextAtomic(rootSpecPath, updated);

    let indexChanged = false;
    if (fs.existsSync(chIndexPath)) {
      const idxOrig = readTextSafe(chIndexPath) || "";
      const idxLines = idxOrig.split("\n");
      let stateColIdx = -1;
      const isSeparatorRow = (ln) => /^\s*\|(?:\s*:?-+:?\s*\|)+\s*$/.test(ln);
      const idxNext = idxLines
        .map((line, i) => {
          const trimmed = line.trim();
          if (!trimmed.startsWith("|")) {
            stateColIdx = -1;
            return line;
          }
          if (isSeparatorRow(trimmed)) return line;
          const cells = line.split("|");
          if (i + 1 < idxLines.length && isSeparatorRow(idxLines[i + 1].trim())) {
            stateColIdx = cells.findIndex((c) => /^(?:state|status)$/i.test(c.trim()));
            return line;
          }
          if (stateColIdx <= 0 || stateColIdx >= cells.length - 1) return line;
          const ch = chapterForLabel(cells[1] || "", chStatuses, { leading: false });
          if (!ch) return line;
          cells[stateColIdx] = ` ${ch.state} `;
          return cells.join("|");
        })
        .join("\n");
      indexChanged = idxNext !== idxOrig;
      if (indexChanged && !dryRun) writeTextAtomic(chIndexPath, idxNext);
    }
    return { rootChanged: changed, indexChanged };
  }

  #headSha() {
    try {
      return execFileSync("git", ["-C", this.workspace, "rev-parse", "--short=7", "HEAD"], {
        encoding: "utf8",
        timeout: 1500,
        stdio: ["ignore", "pipe", "ignore"],
      }).trim();
    } catch {
      return null;
    }
  }
}
