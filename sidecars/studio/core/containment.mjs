/**
 * Canonical containment for caller-supplied paths: symlinks are resolved and the result must stay inside
 * the workspace root or one of its linked Git worktree roots.
 */

import fs from "node:fs";
import path from "node:path";

import { GitRunner } from "./git.mjs";

/**
 * @param {string} target
 * @returns {string | null}
 */
function realpathOrNull(target) {
  try {
    return fs.realpathSync.native(target);
  } catch {
    return null;
  }
}

/**
 * Canonicalize `target`, resolving the nearest existing ancestor when the path does not exist yet.
 * Returns null when a path segment is a dangling or looping symlink.
 *
 * @param {string} target
 * @returns {string | null}
 */
export function canonicalizePath(target) {
  let current = path.resolve(target);
  /** @type {string[]} */
  const tail = [];
  for (;;) {
    const real = realpathOrNull(current);
    if (real) return tail.length > 0 ? path.join(real, ...tail) : real;
    try {
      fs.lstatSync(current);
      return null;
    } catch {
      // Segment does not exist; canonicalize its parent.
    }
    const parent = path.dirname(current);
    if (parent === current) return null;
    tail.unshift(path.basename(current));
    current = parent;
  }
}

/**
 * @param {string} root
 * @param {string} candidate
 */
export function isWithinRoot(root, candidate) {
  const rel = path.relative(root, candidate);
  return rel === "" || (rel !== ".." && !rel.startsWith(`..${path.sep}`) && !path.isAbsolute(rel));
}

/**
 * Canonical workspace root plus every worktree root from `git worktree list --porcelain`.
 *
 * @param {string} workspaceRoot
 * @param {{ env?: NodeJS.ProcessEnv | null }} [options]
 * @returns {string[]}
 */
export function containmentRoots(workspaceRoot, { env = null } = {}) {
  const roots = new Set();
  const own = realpathOrNull(workspaceRoot);
  if (own) roots.add(own);
  for (const wt of new GitRunner(workspaceRoot, { env }).worktreeList().worktrees) {
    const real = realpathOrNull(wt.path);
    if (real) roots.add(real);
  }
  return [...roots];
}

/**
 * Resolve `userPath` against `workspaceRoot` and return its canonical path, or null when it escapes the
 * workspace and its linked worktrees (directly, through `..`, or through a symlink).
 *
 * @param {string} workspaceRoot
 * @param {string} userPath
 * @param {{ env?: NodeJS.ProcessEnv | null }} [options]
 * @returns {string | null}
 */
export function resolveContainedPath(workspaceRoot, userPath, { env = null } = {}) {
  const raw = String(userPath ?? "").trim();
  if (!raw || raw.includes("\0")) return null;
  const candidate = canonicalizePath(path.resolve(workspaceRoot, raw));
  if (!candidate) return null;
  const own = realpathOrNull(workspaceRoot);
  if (own && isWithinRoot(own, candidate)) return candidate;
  return containmentRoots(workspaceRoot, { env }).some((root) => isWithinRoot(root, candidate)) ? candidate : null;
}
