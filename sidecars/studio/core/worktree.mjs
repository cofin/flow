/**
 * Linked Git worktree inspector, environment artifact linker, and fallback bundle sync.
 * Replaces separate Python, plugin, and sidecar worktree helpers with one canonical module.
 */

import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

import { isExistingDir, readJsonSafe, writeTextAtomic } from "./fs-io.mjs";

export const DEFAULT_SPEC_BRANCH = "flow-specs";
export const DEFAULT_FEEDBACK_STORE_DIR = "spec-feedback";
export const FRONTMATTER_FREE_NAMES = new Set(["index.md", "log.md", "learnings.md", "planner-notes.md"]);

export const LINKED_ENV_ARTIFACTS = Object.freeze([
  ".venv",
  "node_modules",
  "uv.toml",
  ".npmrc",
  ".python-version",
]);

const SKIP_SYNC_NAMES = new Set(["worktrees", "scratch", "studio-live-state.json"]);

/**
 * Throw unless `name` is a single top-level entry name safe to link into a worktree root:
 * non-empty, not `.`, `..`, or `.agents`, and free of path separators, NUL, and drive prefixes.
 *
 * @param {string} name
 */
export function assertLinkEntryName(name) {
  const value = String(name ?? "");
  const invalid =
    !value ||
    value === "." ||
    value === ".." ||
    value === ".agents" ||
    /[/\\\0]/.test(value) ||
    /^[A-Za-z]:/.test(value) ||
    path.isAbsolute(value) ||
    path.win32.isAbsolute(value);
  if (invalid) throw new Error(`Invalid worktree link entry '${value}': expected a single top-level file or directory name.`);
  return value;
}

/**
 * Top-level entries among `names` that Git tracks in the checkout at `root`.
 *
 * @param {string} root
 * @param {string[]} names
 * @returns {Set<string>}
 */
function trackedTopLevelEntries(root, names) {
  if (names.length === 0) return new Set();
  const res = spawnSync("git", ["-C", root, "ls-files", "-z", "--", ...names.map((n) => `:(literal)${n}`)], {
    encoding: "utf8",
    timeout: 10000,
  });
  if (res.status !== 0) return new Set();
  return new Set(
    String(res.stdout || "")
      .split("\0")
      .filter(Boolean)
      .map((rel) => rel.split("/")[0]),
  );
}

/**
 * Detect whether `targetPath` is a POSIX symlink or Windows symlink/NTFS junction.
 *
 * @param {string} targetPath
 * @returns {boolean}
 */
export function isLinkOrJunction(targetPath) {
  try {
    const st = fs.lstatSync(targetPath);
    if (st.isSymbolicLink()) return true;
  } catch {
    return false;
  }
  if (process.platform === "win32") {
    try {
      const real = fs.realpathSync(targetPath);
      return path.resolve(real) !== path.resolve(targetPath);
    } catch {
      return false;
    }
  }
  return false;
}

/**
 * Safe symlink / Windows junction helper returning true if created or already present.
 *
 * @param {string} src
 * @param {string} dst
 * @returns {boolean}
 */
export function safeLinkPath(src, dst) {
  try {
    fs.lstatSync(dst);
    return true;
  } catch {
    // Destination absent; link below.
  }
  try {
    if (!fs.existsSync(src)) return false;
    const isDir = fs.statSync(src).isDirectory();
    fs.symlinkSync(src, dst, isDir ? (process.platform === "win32" ? "junction" : "dir") : "file");
    return true;
  } catch {
    return false;
  }
}

/**
 * Locate the per-worktree Git dir and `<git-common-dir>` for `startDir` by walking up to the nearest
 * `.git` marker, without spawning git.
 *
 * @param {string} startDir
 * @returns {{ gitDir: string, commonDir: string } | null}
 */
export function findGitDirs(startDir) {
  let dir = path.resolve(startDir);
  for (;;) {
    const marker = path.join(dir, ".git");
    try {
      const st = fs.statSync(marker);
      if (st.isDirectory()) return { gitDir: marker, commonDir: marker };
      if (st.isFile()) {
        const match = fs.readFileSync(marker, "utf8").match(/^gitdir:\s*(.+)$/m);
        if (!match) return null;
        const gitDir = path.resolve(dir, match[1].trim());
        const commonFile = path.join(gitDir, "commondir");
        const commonDir = fs.existsSync(commonFile)
          ? path.resolve(gitDir, fs.readFileSync(commonFile, "utf8").trim())
          : gitDir;
        return { gitDir, commonDir };
      }
    } catch {
      // No marker at this level.
    }
    const parent = path.dirname(dir);
    if (parent === dir) return null;
    dir = parent;
  }
}

/**
 * @param {string} startDir
 * @returns {string | null}
 */
export function findCommonGitDir(startDir) {
  return findGitDirs(startDir)?.commonDir || null;
}

/**
 * Current branch name from `HEAD`, or null when detached or outside Git.
 * Reads files only for the standard `files` ref backend and falls back to `git symbolic-ref`
 * only when `HEAD` holds the reftable placeholder `refs/heads/.invalid`.
 *
 * @param {string} startDir
 * @returns {string | null}
 */
export function readCurrentBranch(startDir) {
  const dirs = findGitDirs(startDir);
  if (!dirs) return null;
  try {
    const head = fs.readFileSync(path.join(dirs.gitDir, "HEAD"), "utf8").trim();
    const match = head.match(/^ref:\s*refs\/heads\/(.+)$/);
    if (!match) return null;
    if (match[1] === ".invalid") {
      const res = spawnSync("git", ["-C", startDir, "symbolic-ref", "--short", "-q", "HEAD"], {
        encoding: "utf8",
        timeout: 3000,
      });
      const branch = res.status === 0 ? String(res.stdout || "").trim() : "";
      return branch && branch !== ".invalid" ? branch : null;
    }
    return match[1];
  } catch {
    return null;
  }
}

/**
 * Resolve linked Git worktree metadata without spawning git when `.git` is a regular file,
 * falling back to `git rev-parse --git-common-dir` when needed.
 *
 * @param {string} workspaceRoot
 */
export function resolveWorktreeContext(workspaceRoot) {
  const root = path.resolve(workspaceRoot);
  const gitMarker = path.join(root, ".git");
  let mainWorktree = null;

  try {
    if (fs.existsSync(gitMarker) && fs.statSync(gitMarker).isFile()) {
      const rawGit = fs.readFileSync(gitMarker, "utf8").trim();
      const match = rawGit.match(/^gitdir:\s*(.+)$/m);
      if (match) {
        const gitDir = path.resolve(root, match[1].trim());
        const commonFile = path.join(gitDir, "commondir");
        const commonGitDir = fs.existsSync(commonFile)
          ? path.resolve(gitDir, fs.readFileSync(commonFile, "utf8").trim())
          : path.resolve(gitDir, "../..");
        const candidateMain = path.dirname(commonGitDir);
        if (candidateMain && path.resolve(candidateMain) !== root) {
          mainWorktree = path.resolve(candidateMain);
        }
      }
    }
  } catch {
    mainWorktree = null;
  }

  const localSetup = readJsonSafe(path.join(root, ".agents", "setup-state.json"));
  const mainSetup = mainWorktree ? readJsonSafe(path.join(mainWorktree, ".agents", "setup-state.json")) : null;

  let ignorePolicy = String(
    localSetup?.workflow_preferences?.ignore_policy ||
      localSetup?.ignore_policy ||
      mainSetup?.workflow_preferences?.ignore_policy ||
      mainSetup?.ignore_policy ||
      "",
  ).trim();

  if (!ignorePolicy) {
    if (mainWorktree) {
      const localAgents = path.join(root, ".agents");
      let hasRealLocal = false;
      try {
        hasRealLocal = fs.existsSync(localAgents) && !fs.lstatSync(localAgents).isSymbolicLink();
      } catch {
        hasRealLocal = false;
      }
      ignorePolicy = !hasRealLocal && fs.existsSync(path.join(mainWorktree, ".agents")) ? "local-only" : "shared";
    } else {
      ignorePolicy = "shared";
    }
  }

  const effectiveAgentsRoot =
    mainWorktree && ignorePolicy === "local-only" && fs.existsSync(path.join(mainWorktree, ".agents"))
      ? mainWorktree
      : root;

  const defaultBundleRel =
    !fs.existsSync(path.join(effectiveAgentsRoot, ".agents", "bundles")) &&
    fs.existsSync(path.join(effectiveAgentsRoot, "_agents", "bundles"))
      ? "_agents/bundles"
      : ".agents/bundles";
  const rawBundleRel = String(
    localSetup?.bundle_root || mainSetup?.bundle_root || defaultBundleRel,
  ).trim().replace(/^\/+|\/+$/g, "");
  const bundleRel =
    rawBundleRel && !path.isAbsolute(rawBundleRel) && !rawBundleRel.split(/[/\\]/).includes("..")
      ? rawBundleRel
      : defaultBundleRel;

  const prefs = {
    ...(mainSetup?.workflow_preferences && typeof mainSetup.workflow_preferences === "object"
      ? mainSetup.workflow_preferences
      : {}),
    ...(localSetup?.workflow_preferences && typeof localSetup.workflow_preferences === "object"
      ? localSetup.workflow_preferences
      : {}),
  };

  const rootDir = String(localSetup?.root_directory || mainSetup?.root_directory || ".agents").trim() || ".agents";
  const specBranch = String(prefs.spec_branch || localSetup?.spec_branch || DEFAULT_SPEC_BRANCH).trim() || DEFAULT_SPEC_BRANCH;
  const feedbackStoreDir =
    String(prefs.feedback_store_dir || localSetup?.feedback_store_dir || DEFAULT_FEEDBACK_STORE_DIR).trim() ||
    DEFAULT_FEEDBACK_STORE_DIR;

  return {
    projectDir: root,
    isLinkedWorktree: Boolean(mainWorktree),
    mainWorktree,
    ignorePolicy,
    effectiveAgentsRoot,
    effectiveRoot: effectiveAgentsRoot,
    rootDirectory: rootDir,
    bundleRel,
    specBranch,
    feedbackStoreDir,
    setupState: localSetup || mainSetup || {},
  };
}

/**
 * Resolve normalized setup-state configuration for `workspaceRoot`.
 *
 * @param {string} workspaceRoot
 */
export function readSetupConfig(workspaceRoot) {
  const ctx = resolveWorktreeContext(workspaceRoot);
  const setup = ctx.setupState || {};
  const prefs = setup.workflow_preferences && typeof setup.workflow_preferences === "object" ? setup.workflow_preferences : {};
  const isPlugin = fs.existsSync(path.join(ctx.effectiveRoot, "plugin.json"));
  const ignorePolicy = isPlugin ? "local-only" : ctx.ignorePolicy;
  return {
    effective_root: ctx.effectiveRoot,
    workspace_root: ctx.projectDir,
    is_linked_worktree: ctx.isLinkedWorktree,
    main_worktree: ctx.mainWorktree,
    root_directory: ctx.rootDirectory,
    bundle_root: ctx.bundleRel,
    okf_version: String(setup.okf_version || "0.3"),
    ignore_policy: ignorePolicy,
    chapter_check: prefs.chapter_gate === "full" ? "full" : "targeted",
    stop_check: String(setup.stop_gate ?? prefs.stop_gate ?? "enforce").trim().toLowerCase(),
    sha_tracking: String(setup.sha_tracking ?? prefs.sha_tracking ?? "strict").trim().toLowerCase(),
    spec_branch: ctx.specBranch,
    feedback_store_dir: ctx.feedbackStoreDir,
    workflow_preferences: prefs,
  };
}

/**
 * Return `targetRel` resolved strictly within `rootDir`, or `null` if it escapes `rootDir`.
 *
 * @param {string} rootDir
 * @param {string} targetRel
 * @returns {string | null}
 */
export function containedPath(rootDir, targetRel) {
  const base = path.resolve(rootDir);
  const candidate = path.resolve(base, String(targetRel || ""));
  const rel = path.relative(base, candidate);
  if (rel.startsWith("..") || path.isAbsolute(rel)) return null;
  return candidate;
}

/**
 * Discover canonical and legacy spec root directories on disk for `effectiveRoot`.
 *
 * @param {string} effectiveRoot
 * @returns {Array<{ rel: string, root: string, kind: string, canonical: boolean }>}
 */
export function discoverSpecRoots(effectiveRoot) {
  const root = path.resolve(effectiveRoot);
  const candidates = [
    { rel: ".agents/bundles/specs", kind: "okf_bundle", canonical: true },
    { rel: "_agents/bundles/specs", kind: "okf_bundle", canonical: true },
    { rel: ".agents/specs", kind: "legacy_agents_specs", canonical: false },
    { rel: ".agents/tracks", kind: "legacy_tracks", canonical: false },
    { rel: ".flow/specs", kind: "legacy_flow_specs", canonical: false },
    { rel: "specs", kind: "legacy_root_specs", canonical: false },
  ];
  return candidates.map((c) => ({ ...c, root: path.join(root, c.rel) }));
}

/**
 * Inspect linked Git worktree environment and optionally link `.venv`, `node_modules`, and `.agents/`.
 * Links never replace an existing path or a path Git tracks in the worktree; `.agents/` is linked only
 * under the `local-only` ignore policy. `extraLinks` names further top-level entries to link.
 *
 * @param {string} workspaceRoot
 * @param {{ createLinks?: boolean, extraLinks?: string[] }} [options]
 */
export function inspectOrBootstrapWorktree(workspaceRoot, { createLinks = false, extraLinks = [] } = {}) {
  const entries = [...new Set([...LINKED_ENV_ARTIFACTS, ...extraLinks.map(assertLinkEntryName)])];
  const ctx = resolveWorktreeContext(workspaceRoot);
  /** @type {string[]} */
  const linkedArtifacts = [];
  /** @type {string[]} */
  const warnings = [];
  let routingMode = "primary";

  if (ctx.isLinkedWorktree && ctx.mainWorktree) {
    const tracked = trackedTopLevelEntries(ctx.projectDir, [...entries, ".agents"]);
    /** @param {string} name */
    const linkEntry = (name) => {
      const dst = path.join(ctx.projectDir, name);
      if (isLinkOrJunction(dst)) return true;
      if (!createLinks || tracked.has(name) || fs.existsSync(dst)) return false;
      return safeLinkPath(path.join(ctx.mainWorktree, name), dst);
    };
    for (const art of entries) {
      if (linkEntry(art)) linkedArtifacts.push(art);
      else if (createLinks && tracked.has(art) && !fs.existsSync(path.join(ctx.projectDir, art))) {
        warnings.push(`${art} is tracked in this worktree but missing; restore it with Git instead of linking.`);
      }
    }

    if (ctx.ignorePolicy === "local-only" && isExistingDir(path.join(ctx.mainWorktree, ".agents"))) {
      if (linkEntry(".agents")) {
        routingMode = "symlink";
      } else {
        routingMode = "copy-fallback";
        warnings.push(
          tracked.has(".agents")
            ? ".agents is tracked in this worktree; it is never replaced by a symlink."
            : "Local-only .agents could not be symlinked into linked worktree; use worktree sync.",
        );
      }
    } else {
      routingMode = "shared";
    }
  }

  const targetAgentsDir = path.join(ctx.effectiveAgentsRoot, ".agents");
  const hasFlow = fs.existsSync(targetAgentsDir);
  let bundleWritable = true;
  if (hasFlow) {
    try {
      fs.accessSync(targetAgentsDir, fs.constants.W_OK);
    } catch {
      bundleWritable = false;
    }
  }

  return {
    project_dir: ctx.projectDir,
    main_worktree: ctx.mainWorktree,
    is_linked_worktree: ctx.isLinkedWorktree,
    has_flow: hasFlow,
    ignore_policy: ctx.ignorePolicy,
    bundle_rel: ctx.bundleRel,
    target_agents_dir: hasFlow ? targetAgentsDir : null,
    target_bundle_dir: hasFlow ? path.join(ctx.effectiveAgentsRoot, ctx.bundleRel) : null,
    routing_mode: routingMode,
    bundle_writable: bundleWritable,
    linked_artifacts: linkedArtifacts,
    warnings,
  };
}

/**
 * Copy non-transient `.agents/` files from `srcRoot` to `dstRoot`.
 *
 * @param {string} srcAgents
 * @param {string} dstAgents
 */
function mergeAgentsTrees(srcAgents, dstAgents) {
  let copied = 0;
  let skipped = 0;
  if (!isExistingDir(srcAgents)) return { copied, skipped };
  const walkCopy = (curDir) => {
    for (const ent of fs.readdirSync(curDir, { withFileTypes: true })) {
      if (SKIP_SYNC_NAMES.has(ent.name)) {
        skipped += 1;
        continue;
      }
      const full = path.join(curDir, ent.name);
      const rel = path.relative(srcAgents, full);
      const target = path.join(dstAgents, rel);
      if (ent.isDirectory()) {
        fs.mkdirSync(target, { recursive: true });
        walkCopy(full);
      } else if (ent.isFile()) {
        writeTextAtomic(target, fs.readFileSync(full, "utf8"));
        copied += 1;
      }
    }
  };
  walkCopy(srcAgents);
  return { copied, skipped };
}

/**
 * Seed a linked worktree's `.agents/` copy from the primary checkout.
 *
 * @param {string} workspaceRoot
 */
export function syncMainBundleToWorktree(workspaceRoot) {
  const ctx = resolveWorktreeContext(workspaceRoot);
  if (!ctx.isLinkedWorktree || !ctx.mainWorktree) {
    return { ok: false, reason: "Not inside a linked Git worktree." };
  }
  const srcAgents = path.join(ctx.mainWorktree, ".agents");
  const dstAgents = path.join(ctx.projectDir, ".agents");
  const stats = mergeAgentsTrees(srcAgents, dstAgents);
  return { ok: true, direction: "main-to-worktree", ...stats };
}

/**
 * Sync local-only changes from a linked worktree back to the primary checkout.
 *
 * @param {string} workspaceRoot
 */
export function syncWorktreeBundleToMain(workspaceRoot) {
  const ctx = resolveWorktreeContext(workspaceRoot);
  if (!ctx.isLinkedWorktree || !ctx.mainWorktree) {
    return { ok: false, reason: "Not inside a linked Git worktree." };
  }
  const srcAgents = path.join(ctx.projectDir, ".agents");
  const dstAgents = path.join(ctx.mainWorktree, ".agents");
  const stats = mergeAgentsTrees(srcAgents, dstAgents);
  return { ok: true, direction: "worktree-to-main", ...stats };
}

/**
 * Provision an isolated detached Git worktree under `.agents/worktrees/<harness>-<runId>`
 * with shared `.venv`, `node_modules`, `uv.toml`, `.npmrc`, `.python-version`, and `local-only` `.agents`.
 *
 * @param {string} workspacePath
 * @param {string} harness
 * @param {string} runId
 * @returns {string}
 */
export function provisionIsolatedWorktree(workspacePath, harness, runId) {
  const root = path.resolve(workspacePath);
  const wtRoot = path.join(root, ".agents", "worktrees");
  fs.mkdirSync(wtRoot, { recursive: true });
  const targetDir = path.join(wtRoot, `${harness}-${runId}`);
  const res = spawnSync("git", ["worktree", "add", "--detach", targetDir, "HEAD"], {
    cwd: root,
    encoding: "utf8",
  });
  if (res.status !== 0) {
    throw new Error(`Failed to create isolated git worktree: ${res.stderr || res.stdout}`);
  }
  const tracked = trackedTopLevelEntries(targetDir, [...LINKED_ENV_ARTIFACTS, ".agents"]);
  for (const art of LINKED_ENV_ARTIFACTS) {
    if (!tracked.has(art)) safeLinkPath(path.join(root, art), path.join(targetDir, art));
  }
  if (!tracked.has(".agents") && fs.existsSync(path.join(root, ".agents"))) {
    safeLinkPath(path.join(root, ".agents"), path.join(targetDir, ".agents"));
  }
  return targetDir;
}
