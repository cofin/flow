/**
 * Zero-dependency OKF v0.3 conformance validator, concept scanner, AST-preserving migrator,
 * and Spec vs. Curated Knowledge trust/authority evaluator.
 *
 * Implements Open Knowledge Format v0.3 (`SPEC.md` §§3–13) using vendored YAML 1.2 Core Schema
 * (`../core/yaml.bundle.mjs`) with zero runtime `node_modules` or Python requirements.
 */

import fs from "node:fs";
import path from "node:path";

import {
  isMap,
  isScalar,
  isSeq,
  parseDocument,
  stringify as stringifyYaml,
} from "../core/yaml.bundle.mjs";

export const OKF_VERSION = "0.3";
export const OKF_STATUSES = Object.freeze(["draft", "stable", "deprecated"]);
export const OKF_CURRENT_STATUSES = Object.freeze(["stable", "draft"]);
export const OKF_TRUST_ORDER = Object.freeze(["human-reviewed", "machine-confirmed", "unverified"]);

const DATETIME_RE = /^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})$/;
const NAIVE_DATETIME_RE = /^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?$/;
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const ACTOR_RE = /^(?:[^\s/:]+\/\S+|[A-Za-z][A-Za-z0-9+.-]*:\S+)$/;
const SPDX_RE = /^[A-Za-z0-9.+-]+(?: (?:AND|OR|WITH) [A-Za-z0-9.+-]+)*$/;
const LINK_RE = /(?<!!)\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"]*")?\s*\)/g;
const FOOTNOTE_RE = /\[\^([^\]\s]+)\]/g;
const INLINE_CODE_RE = /`[^`]*`/g;
const HEADING_RE = /^(#{1,6})\s+(.*?)\s*#*\s*$/;
const SCHEME_RE = /^[a-zA-Z][a-zA-Z0-9+.-]*:/;
const BOM = "\uFEFF";

export const OKF_KNOWN_KEYS = new Set([
  "type",
  "title",
  "description",
  "resource",
  "tags",
  "sources",
  "usage_window",
  "generated",
  "verified",
  "status",
  "superseded_by",
  "stale_after",
  "runtime",
  "parameters",
  "computation",
  "executor",
  "attester",
  "timestamp",
]);

const OPEN_SPEC_STATES = new Set(["draft", "planned", "active", "in_progress", "pending", "paused", "blocked"]);

/** Reserved Markdown file names that carry no frontmatter and are never concepts. */
export const FRONTMATTER_FREE_NAMES = new Set(["index.md", "log.md", "learnings.md", "planner-notes.md"]);
const PLANNER_NOTES_HEADINGS = Object.freeze(["Files Written", "Task Summaries", "Root Spec Issues", "Open Questions"]);
const LEGACY_FLOW_ACTOR_RE = /^flow-[A-Za-z0-9][A-Za-z0-9_-]*$/;

/**
 * OKF v0.3 §11.2: `null`, `""`, and `[]` mean an absent key.
 *
 * @param {unknown} value
 * @returns {boolean}
 */
export function isOkfBlank(value) {
  return value === null || value === undefined || value === "" || (Array.isArray(value) && value.length === 0);
}

/**
 * OKF v0.3 §11.2: a single item stands for a 1-item list.
 *
 * @param {unknown} value
 * @returns {any[]}
 */
export function asOkfList(value) {
  if (isOkfBlank(value)) return [];
  return Array.isArray(value) ? value : [value];
}

/**
 * OKF v0.3 §11.2: a scalar `tags` value is ONE tag; never split at commas.
 *
 * @param {unknown} value
 * @returns {string[]}
 */
export function asOkfTags(value) {
  return asOkfList(value)
    .filter((item) => !isOkfBlank(item))
    .map((item) => String(item));
}

/**
 * Parse an OKF v0.3 §5 RFC 3339 timestamp (`date-time` with offset or `YYYY-MM-DD` = `00:00:00Z`).
 * Returns epoch milliseconds, or `null` when invalid.
 *
 * @param {unknown} value
 * @returns {number | null}
 */
export function parseOkfTimestamp(value) {
  if (typeof value !== "string") return null;
  if (DATE_RE.test(value)) {
    const [y, m, d] = value.split("-").map(Number);
    const dt = new Date(Date.UTC(y, m - 1, d, 0, 0, 0));
    if (
      dt.getUTCFullYear() !== y ||
      dt.getUTCMonth() + 1 !== m ||
      dt.getUTCDate() !== d
    ) {
      return null;
    }
    return dt.getTime();
  }
  if (!DATETIME_RE.test(value)) return null;
  const upper = value.toUpperCase();
  const datePart = upper.slice(0, 10);
  const [y, m, d] = datePart.split("-").map(Number);
  const timeMatch = upper.slice(11).match(/^(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(?:Z|([+-])(\d{2}):(\d{2}))$/);
  if (!timeMatch) return null;
  const hh = Number(timeMatch[1]);
  const mm = Number(timeMatch[2]);
  const ss = Number(timeMatch[3]);
  if (hh > 23 || mm > 59 || ss > 60) return null;
  if (timeMatch[4]) {
    const offH = Number(timeMatch[5]);
    const offM = Number(timeMatch[6]);
    if (offH > 23 || offM > 59) return null;
  }
  const checkDay = new Date(Date.UTC(y, m - 1, d));
  if (
    checkDay.getUTCFullYear() !== y ||
    checkDay.getUTCMonth() + 1 !== m ||
    checkDay.getUTCDate() !== d
  ) {
    return null;
  }
  const ms = Date.parse(upper);
  return Number.isNaN(ms) ? null : ms;
}

/**
 * Classify a bundle-relative path into Flow's Spec vs. Curated Knowledge authority tiers.
 *
 * @param {string} relToBundle
 * @returns {{
 *   scope: "knowledge" | "product" | "research" | "spec",
 *   trust_bucket: "knowledge" | "research" | "spec",
 *   authority_rank: 1 | 2 | 3,
 *   publishable_by_default: boolean
 * }}
 */
export function classifyBundleScope(relToBundle) {
  const clean = String(relToBundle || "").replace(/\\/g, "/").replace(/^\/+/, "");
  const top = clean.split("/")[0];
  if (top === "specs") {
    return {
      scope: "spec",
      trust_bucket: "spec",
      authority_rank: 3,
      publishable_by_default: false,
    };
  }
  if (top === "research") {
    return {
      scope: "research",
      trust_bucket: "research",
      authority_rank: 2,
      publishable_by_default: false,
    };
  }
  if (top === "product") {
    return {
      scope: "product",
      trust_bucket: "knowledge",
      authority_rank: 1,
      publishable_by_default: true,
    };
  }
  return {
    scope: "knowledge",
    trust_bucket: "knowledge",
    authority_rank: 1,
    publishable_by_default: true,
  };
}

/**
 * Evaluate OKF v0.3 §5.3 current-only trust tier, §5.4–5.5 lifecycle/staleness, and Flow's
 * strict Spec vs. Curated Knowledge trust separation.
 *
 * @param {Record<string, any>} meta
 * @param {{ relToBundle?: string, nowMs?: number }} [options]
 */
export function evaluateTrust(meta, { relToBundle = "", nowMs = Date.now() } = {}) {
  const fm = meta && typeof meta === "object" ? meta : {};
  const scopeInfo = classifyBundleScope(relToBundle);
  const generated = fm.generated && typeof fm.generated === "object" && !Array.isArray(fm.generated) ? fm.generated : null;
  const generatedAtText = (generated && !isOkfBlank(generated.at) ? generated.at : null) ?? (!isOkfBlank(fm.timestamp) ? fm.timestamp : null);
  const generatedAtMs = parseOkfTimestamp(generatedAtText);

  const validEvents = [];
  for (const ev of asOkfList(fm.verified)) {
    if (ev && typeof ev === "object" && !Array.isArray(ev) && !isOkfBlank(ev.by)) {
      const atMs = parseOkfTimestamp(ev.at);
      if (atMs !== null) {
        validEvents.push({ by: String(ev.by), at: String(ev.at), atMs });
      }
    }
  }

  const malformedGenerated = !isOkfBlank(generatedAtText) && generatedAtMs === null;
  const currentEvents = malformedGenerated
    ? []
    : validEvents.filter((ev) => generatedAtMs === null || ev.atMs >= generatedAtMs);
  /** @type {"human-reviewed" | "machine-confirmed" | "unverified"} */
  let rawTrust = "unverified";
  if (currentEvents.length > 0) {
    rawTrust = currentEvents.some((ev) => ev.by.startsWith("human:")) ? "human-reviewed" : "machine-confirmed";
  }

  const rawStatus = fm.status;
  const status = isOkfBlank(rawStatus)
    ? scopeInfo.scope === "spec"
      ? "draft"
      : "stable"
    : String(rawStatus);
  const specState = fm.state ? String(fm.state).trim().toLowerCase() : null;
  const isOpenSpec =
    scopeInfo.scope === "spec" &&
    ((specState !== null && OPEN_SPEC_STATES.has(specState)) || (specState === null && status === "draft"));

  // Working in-flight specs cannot hold curated human-reviewed trust while still open/draft.
  /** @type {"human-reviewed" | "machine-confirmed" | "unverified"} */
  let effectiveTrust = rawTrust;
  if (isOpenSpec && rawTrust === "human-reviewed") {
    effectiveTrust = "machine-confirmed";
  }

  const staleAfterText = isOkfBlank(fm.stale_after) ? null : String(fm.stale_after);
  const staleAfterMs = staleAfterText !== null ? parseOkfTimestamp(staleAfterText) : null;
  const malformedStale = staleAfterText !== null && staleAfterMs === null;
  const stale = malformedStale || (staleAfterMs !== null && nowMs >= staleAfterMs);

  return {
    trust: rawTrust,
    trust_tier: effectiveTrust,
    raw_trust_tier: rawTrust,
    scoped_trust: `${scopeInfo.trust_bucket}:${effectiveTrust}`,
    scope: scopeInfo.scope,
    trust_bucket: scopeInfo.trust_bucket,
    authority_rank: scopeInfo.authority_rank,
    publishable_by_default: scopeInfo.publishable_by_default,
    is_open_spec: isOpenSpec,
    verified_before_change: validEvents.length > 0 && currentEvents.length === 0,
    current_verifications: currentEvents.length,
    total_verifications: validEvents.length,
    generated_at: isOkfBlank(generatedAtText) ? null : String(generatedAtText),
    malformed_generated: malformedGenerated,
    stale_after: staleAfterText,
    stale,
    malformed_stale: malformedStale,
    status,
    current: OKF_CURRENT_STATUSES.includes(status),
  };
}

/**
 * Split Markdown text into OKF v0.3 frontmatter state, mapping, body, and 1-based first body line.
 *
 * @param {string} text
 * @returns {{ state: string, meta: Record<string, any>, body: string, bodyLine: number, doc: any | null }}
 */
export function splitOkfFrontmatter(text) {
  const clean = String(text ?? "").replace(/^\uFEFF/, "");
  const lines = clean.split(/\r?\n/);
  if (lines.length === 0 || lines[0] !== "---") {
    return { state: "absent", meta: {}, body: clean, bodyLine: 1, doc: null };
  }
  let endIdx = -1;
  for (let i = 1; i < lines.length; i += 1) {
    if (lines[i] === "---") {
      endIdx = i;
      break;
    }
  }
  if (endIdx === -1) {
    return { state: "the closing --- line is missing", meta: {}, body: "", bodyLine: lines.length + 1, doc: null };
  }
  const block = lines.slice(1, endIdx).join("\n");
  const body = lines.slice(endIdx + 1).join("\n");
  const bodyLine = endIdx + 2;

  const doc = parseDocument(block, { schema: "core", uniqueKeys: true, strict: false });
  if (doc.errors && doc.errors.length > 0) {
    const err = doc.errors[0];
    const firstLine = String(err.message || "invalid YAML").split("\n")[0];
    if (err.code === "DUPLICATE_KEY" || /Map keys must be unique/i.test(firstLine)) {
      const offset = Array.isArray(err.pos) ? err.pos[0] : 0;
      const relLine = block.slice(0, Math.max(0, offset)).split("\n").length;
      const lineStr = block.split("\n")[relLine - 1] || "";
      const m = lineStr.trim().match(/^([^:#]+):/);
      const key = m ? m[1].trim().replace(/^["']|["']$/g, "") : "key";
      return { state: `duplicate:${relLine + 1}:${key}`, meta: {}, body, bodyLine, doc: null };
    }
    return { state: `invalid YAML (${firstLine})`, meta: {}, body, bodyLine, doc: null };
  }
  const meta = doc.toJS();
  if (doc.contents === null) {
    return { state: "ok", meta: {}, body, bodyLine, doc };
  }
  if (!isMap(doc.contents)) {
    return { state: "frontmatter is not a YAML mapping", meta: {}, body, bodyLine, doc: null };
  }
  return { state: "ok", meta, body, bodyLine, doc };
}

export function isOkfConcept(file, meta) {
  return !["index.md", "log.md"].includes(path.basename(file)) &&
    typeof meta.type === "string" && meta.type.trim() !== "";
}

function startsWithFrontmatter(text) {
  const lines = String(text ?? "").replace(/^\uFEFF/, "").split(/\r?\n/);
  return lines.length > 0 && lines[0] === "---";
}

function parseVersionTuple(val) {
  if (val === null || val === undefined) return null;
  const parts = String(val).split(".");
  const nums = [];
  for (const p of parts) {
    if (!/^\d+$/.test(p)) return null;
    nums.push(Number(p));
  }
  return nums;
}

function isVersionAtMost02(tuple) {
  if (!tuple || tuple.length === 0) return true;
  if (tuple[0] < 0) return true;
  if (tuple[0] > 0) return false;
  return (tuple[1] ?? 0) <= 2;
}

function isInsideRoot(rootResolved, candidatePath) {
  const resolved = path.resolve(candidatePath);
  const rel = path.relative(rootResolved, resolved);
  return rel === "" || (rel !== ".." && !rel.startsWith(`..${path.sep}`) && !path.isAbsolute(rel));
}

function realpathOrResolve(target) {
  try {
    return fs.realpathSync(target);
  } catch {
    return path.resolve(target);
  }
}

/**
 * Resolve a Markdown link target or OKF path field according to OKF v0.3 §6 & §12.1.
 *
 * @param {string} bundleRoot
 * @param {string} sourceFile
 * @param {string} target
 * @param {{ field?: boolean, rootFallback?: boolean }} [options]
 * @returns {{ kind: "external" | "found" | "fallback" | "missing", resolvedPath: string | null }}
 */
export function resolveOkfPath(bundleRoot, sourceFile, target, { field = false, rootFallback = false } = {}) {
  const root = path.resolve(bundleRoot);
  const src = path.resolve(sourceFile);
  const raw = String(target ?? "");
  if (SCHEME_RE.test(raw) || raw.startsWith("//")) {
    return { kind: "external", resolvedPath: null };
  }
  let clean = raw.split("#")[0].split("?")[0];
  try {
    clean = decodeURIComponent(clean);
  } catch {
    // Keep raw target if percent-encoding is malformed.
  }
  if (!clean) {
    return { kind: "found", resolvedPath: src };
  }
  const base = clean.startsWith("/") ? root : path.dirname(src);
  const candidate = path.normalize(path.join(base, clean.replace(/^\/+/, "")));
  if (!isInsideRoot(root, candidate)) {
    return { kind: "external", resolvedPath: null };
  }
  const rootReal = realpathOrResolve(root);
  // OKF v0.3 §3.2: a symlink whose target leaves the bundle root is not part of the bundle.
  const containedTarget = (p) => fs.existsSync(p) && isInsideRoot(rootReal, fs.realpathSync(p));
  if (containedTarget(candidate)) {
    return { kind: "found", resolvedPath: candidate };
  }
  if (field && rootFallback && !clean.startsWith("/")) {
    const alt = path.normalize(path.join(root, clean));
    if (isInsideRoot(root, alt) && containedTarget(alt)) {
      return { kind: "fallback", resolvedPath: alt };
    }
  }
  return { kind: "missing", resolvedPath: null };
}

/**
 * Split a path field value into its path and its `#fragment`, `:start[-end]`, or `::Symbol` tail.
 *
 * @param {string} value
 * @returns {{ head: string, tail: string }}
 */
function splitPathTail(value) {
  const symIdx = value.indexOf("::");
  let head = symIdx >= 0 ? value.slice(0, symIdx) : value;
  const hashIdx = head.indexOf("#");
  if (hashIdx >= 0) head = head.slice(0, hashIdx);
  const lm = REPO_LINE_SUFFIX_RE.exec(head);
  if (lm) head = head.slice(0, lm.index);
  return { head, tail: value.slice(head.length) };
}

/**
 * Find the `repo:` URI for a path field value that misses the bundle but names a workspace file:
 * a bare path that exists from the workspace root (`bare`), or a relative path that leaves the
 * bundle and lands on a workspace file (`escape`). The `::Symbol` or `:start-end` tail is kept.
 *
 * @param {string} bundleRoot
 * @param {string | null} workspaceRoot
 * @param {string} sourceFile
 * @param {unknown} value
 * @returns {{ kind: "bare" | "escape", ref: string } | null}
 */
function workspaceRepoRef(bundleRoot, workspaceRoot, sourceFile, value) {
  if (!workspaceRoot || typeof value !== "string" || !value || value.startsWith("/") || value.startsWith('repo:')) {
    return null;
  }
  const { head, tail } = splitPathTail(value);
  const clean = head.replace(/\\/g, "/").replace(/^(?:\.\/)+/, "");
  if (!clean || /\s/.test(clean)) return null;
  const rootReal = realpathOrResolve(bundleRoot);
  const wsReal = realpathOrResolve(workspaceRoot);
  const fromFile = path.resolve(path.dirname(realpathOrResolve(sourceFile)), clean);
  const kind = isInsideRoot(rootReal, fromFile) ? "bare" : "escape";
  const target = kind === "bare" ? path.resolve(wsReal, clean) : fromFile;
  if (isInsideRoot(rootReal, target)) return null;
  const rel = path.relative(wsReal, target).split(path.sep).join("/");
  const hit = resolveRepoUri(wsReal, `repo:${rel}`);
  return hit?.exists ? { kind, ref: `repo:${rel}${tail}` } : null;
}

/**
 * Infer the workspace that holds a bundle: the nearest ancestor whose discovered bundle
 * ({@link findWorkspaceBundleRoot}) is this bundle, else the nearest ancestor with `.git`.
 *
 * @param {string} bundleRoot
 * @returns {string | null}
 */
export function inferWorkspaceRoot(bundleRoot) {
  const bundleReal = realpathOrResolve(bundleRoot);
  let dir = path.dirname(bundleReal);
  while (true) {
    const found = findWorkspaceBundleRoot(dir);
    if (found && realpathOrResolve(found) === bundleReal) return dir;
    if (fs.existsSync(path.join(dir, ".git"))) return dir;
    const parent = path.dirname(dir);
    if (parent === dir) return null;
    dir = parent;
  }
}

const FENCE_OPEN_RE = /^ {0,3}(`{3,}|~{3,})(.*)$/;
const FENCE_CLOSE_RE = /^ {0,3}(`{3,}|~{3,})[ \t]*$/;

/**
 * CommonMark §4.5: an opening code fence is 3+ backticks or tildes indented at most 3 spaces;
 * a backtick fence's info string holds no backtick.
 *
 * @param {string} line
 * @returns {{ char: string, len: number } | null}
 */
function openingFence(line) {
  const m = FENCE_OPEN_RE.exec(line);
  if (!m || (m[1][0] === "`" && m[2].includes("`"))) return null;
  return { char: m[1][0], len: m[1].length };
}

/**
 * CommonMark §4.5: only a fence of the opener's character, at least as long, followed by
 * whitespace only, closes the block.
 *
 * @param {string} line
 * @param {{ char: string, len: number }} fence
 */
function closesFence(line, fence) {
  const m = FENCE_CLOSE_RE.exec(line);
  return Boolean(m && m[1][0] === fence.char && m[1].length >= fence.len);
}

function* proseLines(body) {
  let fence = null;
  const lines = String(body ?? "").split(/\r?\n/);
  for (let offset = 0; offset < lines.length; offset += 1) {
    const line = lines[offset];
    if (fence !== null) {
      if (closesFence(line, fence)) fence = null;
      continue;
    }
    fence = openingFence(line);
    if (fence !== null) continue;
    if (line.startsWith("    ") || line.startsWith("\t")) continue;
    yield [offset, line.replace(INLINE_CODE_RE, "")];
  }
}

function countComputationFences(body) {
  let level = null;
  let count = 0;
  let fence = null;
  for (const line of String(body ?? "").split(/\r?\n/)) {
    if (fence !== null) {
      if (closesFence(line, fence)) fence = null;
      continue;
    }
    fence = openingFence(line);
    if (fence !== null) {
      if (level !== null) count += 1;
      continue;
    }
    const match = line.match(HEADING_RE);
    if (match) {
      const depth = match[1].length;
      if (level !== null && depth <= level) break;
      if (level === null && match[2].trim().toLowerCase() === "computation") {
        level = depth;
      }
    }
  }
  return count;
}

function walkBundleMarkdown(bundleRoot) {
  const root = realpathOrResolve(bundleRoot);
  /** @type {string[]} */
  const results = [];
  const visitedDirs = new Set();

  function walk(currentDir) {
    const realDir = realpathOrResolve(currentDir);
    if (visitedDirs.has(realDir)) return;
    visitedDirs.add(realDir);
    const entries = fs.readdirSync(currentDir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name));
    for (const entry of entries) {
      if (entry.name.startsWith(".")) continue; // OKF v0.3 §3.2: dot-paths excluded
      const full = path.join(currentDir, entry.name);
      let real;
      try {
        real = fs.realpathSync(full);
      } catch {
        continue;
      }
      if (!isInsideRoot(root, real)) continue; // OKF v0.3 §3.2: symlinks leaving root excluded
      const stat = fs.statSync(real);
      if (stat.isDirectory()) {
        walk(full);
      } else if (stat.isFile() && entry.name.endsWith(".md")) {
        results.push(full);
      }
    }
  }

  walk(root);
  return results.sort((a, b) => {
    const relA = path.relative(root, a).split(path.sep).join("/");
    const relB = path.relative(root, b).split(path.sep).join("/");
    return relA.localeCompare(relB);
  });
}

function toBundleRel(bundleRoot, filePath) {
  const rel = path.relative(bundleRoot, filePath).split(path.sep).join("/");
  return rel || ".";
}

function parseNowOption(now) {
  if (now === undefined || now === null || now === "") {
    const ms = Date.now();
    return { ms, iso: new Date(ms).toISOString() };
  }
  if (now instanceof Date) {
    return { ms: now.getTime(), iso: now.toISOString() };
  }
  if (typeof now === "number" && Number.isFinite(now)) {
    return { ms: now, iso: new Date(now).toISOString() };
  }
  const ms = parseOkfTimestamp(String(now));
  if (ms === null) {
    throw new Error("--now must be an RFC 3339 date-time with an offset (or YYYY-MM-DD)");
  }
  return { ms, iso: new Date(ms).toISOString() };
}

/**
 * Validate an OKF v0.3 bundle directory for conformance (`E002`–`E007`), field shape (`W101`–`W128`),
 * informational freshness/trust/paths (`I201`–`I206`), and Flow Spec vs. Knowledge trust boundaries.
 * `workspaceRoot` defaults to {@link inferWorkspaceRoot}.
 *
 * @param {string} bundleDir
 * @param {{ now?: string | number | Date, strict?: boolean, workspaceRoot?: string | null }} [options]
 */
export function validateOkfBundle(bundleDir, { now, strict = false, workspaceRoot } = {}) {
  const root = fs.existsSync(bundleDir) ? fs.realpathSync(bundleDir) : path.resolve(bundleDir);
  if (!fs.existsSync(root) || !fs.statSync(root).isDirectory()) {
    throw new Error(`${bundleDir} is not a directory`);
  }
  const { ms: nowMs } = parseNowOption(now);
  const wsRoot = workspaceRoot === undefined ? inferWorkspaceRoot(root) : workspaceRoot;

  /** @type {Array<{ path: string, line: number | null, level: "error" | "warning" | "info", code: string, message: string }>} */
  const findings = [];
  const add = (filePath, line, level, code, message) => {
    findings.push({
      path: filePath === root ? "." : toBundleRel(root, filePath),
      line: line ?? null,
      level,
      code,
      message,
    });
  };

  let okfVersion = null;
  const rootIndex = path.join(root, "index.md");
  if (fs.existsSync(rootIndex) && fs.statSync(rootIndex).isFile()) {
    const { state, meta } = splitOkfFrontmatter(fs.readFileSync(rootIndex, "utf8").replace(/^\uFEFF/, ""));
    if (state === "ok" && meta.okf_version !== undefined) {
      okfVersion = meta.okf_version;
    }
  } else {
    add(root, null, "warning", "W125", 'add a bundle-root index.md with okf_version: "0.3" (section 8.1)');
  }

  const declaredTuple = okfVersion !== null ? parseVersionTuple(okfVersion) : null;
  const rootFallback = isVersionAtMost02(declaredTuple);

  const checkFrontmatter = (filePath, text) => {
    const res = splitOkfFrontmatter(text);
    if (res.state.startsWith("duplicate:")) {
      const [, lineStr, key] = res.state.split(":", 3);
      add(filePath, Number(lineStr), "error", "E007", `frontmatter repeats the key '${key}'; keys must be unique (section 4)`);
    } else if (res.state !== "ok" && res.state !== "absent") {
      add(filePath, 1, "error", "E002", `frontmatter does not parse as a YAML mapping: ${res.state} (section 4)`);
    }
    return res;
  };

  const checkActor = (filePath, field, value) => {
    if (typeof value !== "string" || !ACTOR_RE.test(value)) {
      add(
        filePath,
        1,
        "warning",
        "W103",
        `${field} is an actor: <producer>/<version> or <scheme>:<id>, such as human:<id> (section 7); found ${JSON.stringify(value)}`,
      );
    }
  };

  const checkTimestamp = (filePath, field, value) => {
    const ms = parseOkfTimestamp(value);
    if (ms === null) {
      add(
        filePath,
        1,
        "warning",
        "W101",
        `${field} is an RFC 3339 date-time with an offset, such as 2026-06-30T14:00:00Z, or a date such as 2026-06-30 (section 5); found ${JSON.stringify(value)}`,
      );
    }
    return ms;
  };

  const checkPathField = (filePath, field, value, { workspace = false } = {}) => {
    if (typeof value !== "string") return;
    const { kind } = resolveOkfPath(root, filePath, value, { field: true, rootFallback });
    const hint = workspace && (kind === "missing" || kind === "external") ? workspaceRepoRef(root, wsRoot, filePath, value) : null;
    if (kind === "missing") {
      const suggest = hint ? `; it names a workspace file, so write it as ${hint.ref}` : "";
      add(filePath, 1, "warning", "W116", `${field} ${JSON.stringify(value)} does not resolve to a file in the bundle (section 6.2)${suggest}`);
    } else if (hint) {
      add(
        filePath,
        1,
        "info",
        "I206",
        `${field} ${JSON.stringify(value)} names a workspace file outside the bundle, so no check follows it; write it as ${hint.ref} (section 6)`,
      );
    } else if (kind === "fallback") {
      add(
        filePath,
        1,
        "warning",
        "W119",
        `${field} ${JSON.stringify(value)} resolves only from the bundle root, through the v0.2 fallback; write it as /${value} (section 6.2)`,
      );
    }
  };

  const checkWindow = (filePath, field, win) => {
    if (!win || typeof win !== "object" || Array.isArray(win) || isOkfBlank(win.from) || isOkfBlank(win.to)) {
      add(filePath, 1, "warning", "W101", `${field} is a { from, to } mapping of timestamps (section 5.1)`);
      return;
    }
    checkTimestamp(filePath, `${field}.from`, win.from);
    checkTimestamp(filePath, `${field}.to`, win.to);
  };

  const mdFiles = walkBundleMarkdown(root);
  let filesChecked = 0;

  for (const filePath of mdFiles) {
    filesChecked += 1;
    const text = fs.readFileSync(filePath, "utf8").replace(/^\uFEFF/, "");
    const baseName = path.basename(filePath);
    const rel = toBundleRel(root, filePath);

    if (baseName === "index.md") {
      if (path.dirname(filePath) !== root) {
        if (startsWithFrontmatter(text)) {
          add(filePath, 1, "error", "E004", "an index.md below the bundle root has no frontmatter (section 8)");
        }
        continue;
      }
      const { state, meta } = checkFrontmatter(filePath, text);
      if (state === "absent") {
        add(filePath, 1, "warning", "W125", 'give the root index.md frontmatter with okf_version: "0.3" (section 8.1)');
        continue;
      }
      if (state !== "ok") continue;
      const ver = meta.okf_version;
      if (isOkfBlank(ver)) {
        add(filePath, 1, "warning", "W125", 'add okf_version: "0.3" to the root index.md (section 8.1)');
      } else if (typeof ver !== "string") {
        add(filePath, 1, "warning", "W117", `quote okf_version as a string, for example "0.3" (section 8.1); found ${JSON.stringify(ver)}`);
      }
      const lic = meta.license;
      if (
        typeof lic === "string" &&
        !SPDX_RE.test(lic) &&
        resolveOkfPath(root, filePath, lic, { field: true, rootFallback }).kind === "missing"
      ) {
        add(filePath, 1, "warning", "W116", `license ${JSON.stringify(lic)} is not an SPDX expression or a file in the bundle (section 8.1)`);
      }
      continue;
    }

    if (baseName === "log.md") {
      if (startsWithFrontmatter(text)) {
        add(filePath, 1, "error", "E006", "log.md has no frontmatter (section 9)");
      }
      /** @type {Array<[number, string]>} */
      const dates = [];
      for (const [idx, line] of proseLines(text)) {
        if (line.startsWith("## ")) {
          const heading = line.slice(3).trim();
          if (DATE_RE.test(heading)) {
            dates.push([idx + 1, heading]);
          } else {
            add(filePath, idx + 1, "error", "E005", `a log.md date heading must be YYYY-MM-DD (section 9); found ${JSON.stringify(heading)}`);
          }
        }
      }
      for (let i = 0; i + 1 < dates.length; i += 1) {
        const [, newer] = dates[i];
        const [lineNo, older] = dates[i + 1];
        if (older > newer) {
          add(filePath, lineNo, "warning", "W118", `log.md puts the newest date first (section 9); ${older} follows ${newer}`);
        }
      }
      continue;
    }

    const { state, meta, body, bodyLine } = checkFrontmatter(filePath, text);
    if (state === "absent") {
      if (baseName === "planner-notes.md") {
        const headings = new Set();
        for (const [, line] of proseLines(text)) {
          const m = line.match(HEADING_RE);
          if (m && m[1].length === 2) headings.add(m[2].trim());
        }
        const missing = PLANNER_NOTES_HEADINGS.filter((h) => !headings.has(h));
        if (missing.length > 0) {
          add(filePath, 1, "warning", "W128", `planner-notes.md needs the headings ${missing.map((h) => `## ${h}`).join(", ")}`);
        }
      } else if (!FRONTMATTER_FREE_NAMES.has(baseName)) {
        add(filePath, 1, "warning", "W120", "not a concept: the file has no frontmatter (section 3.2)");
      }
      continue;
    }
    if (state !== "ok") continue;

    const conceptType = meta.type;
    if (!isOkfConcept(filePath, meta)) {
      add(filePath, 1, "warning", "W120", "not a concept: the frontmatter has no non-empty type (section 3.2)");
      continue;
    }

    for (const key of ["type", "title", "description", "status"]) {
      const val = meta[key];
      if (val !== undefined && val !== null && typeof val !== "string") {
        add(filePath, 1, "warning", "W117", `quote ${key}: it parses as ${typeof val}, not a string (section 4)`);
      }
    }

    const tags = meta.tags;
    if (typeof tags === "string" && tags.trim()) {
      const hint = tags.includes(",") ? `; consumers read it as the single tag ${JSON.stringify(tags)}` : "";
      add(filePath, 1, "warning", "W110", `write tags as a YAML list (sections 4.1 and 11.2)${hint}`);
    } else if (tags !== undefined && tags !== null && !Array.isArray(tags) && typeof tags !== "string") {
      add(filePath, 1, "warning", "W110", "write tags as a YAML list of strings (section 4.1)");
    }

    const status = meta.status;
    if (!isOkfBlank(status) && !OKF_STATUSES.includes(status)) {
      add(
        filePath,
        1,
        "warning",
        "W105",
        `status is draft, stable, or deprecated; consumers treat ${JSON.stringify(status)} as not current (section 5.4)`,
      );
    }
    const supersededBy = meta.superseded_by;
    if (!isOkfBlank(supersededBy)) {
      if (status !== "deprecated") {
        add(filePath, 1, "warning", "W123", "superseded_by has a meaning only with status: deprecated (section 5.4)");
      }
      checkPathField(filePath, "superseded_by", supersededBy);
    }

    const generated = meta.generated;
    if (!isOkfBlank(generated)) {
      if (typeof generated !== "object" || Array.isArray(generated) || isOkfBlank(generated.by)) {
        add(filePath, 1, "warning", "W102", "generated is a mapping with a by field (section 5.2)");
      } else {
        checkActor(filePath, "generated.by", generated.by);
        if (!isOkfBlank(generated.at)) {
          const generatedAtMs = checkTimestamp(filePath, "generated.at", generated.at);
          if (generatedAtMs !== null && DATE_RE.test(String(generated.at))) {
            add(
              filePath,
              1,
              "warning",
              "W122",
              "write generated.at as a date-time, because consumers compare it with verified[].at (section 5)",
            );
          }
        }
      }
    }

    const verifiedList = asOkfList(meta.verified);
    for (let i = 0; i < verifiedList.length; i += 1) {
      const ev = verifiedList[i];
      const field = `verified[${i}]`;
      if (!ev || typeof ev !== "object" || Array.isArray(ev) || isOkfBlank(ev.by) || isOkfBlank(ev.at)) {
        add(filePath, 1, "warning", "W104", `${field} needs by and at; consumers ignore it (section 5.2)`);
        continue;
      }
      checkActor(filePath, `${field}.by`, ev.by);
      const ms = checkTimestamp(filePath, `${field}.at`, ev.at);
      if (ms !== null) {
        if (DATE_RE.test(String(ev.at))) {
          add(
            filePath,
            1,
            "warning",
            "W122",
            `write ${field}.at as a date-time, because consumers compare it with generated.at (section 5)`,
          );
        }
      }
    }
    const trustEval = evaluateTrust(meta, { relToBundle: rel, nowMs });
    if (trustEval.verified_before_change) {
      add(
        filePath,
        1,
        "info",
        "I204",
        trustEval.malformed_generated
          ? "no verification is current: generated.at does not parse, so consumers read the concept as unverified (section 5.3)"
          : "no verification is current: each verified event is older than generated.at, so consumers read the concept as unverified (section 5.3)",
      );
    }

    // Flow Spec vs. Knowledge trust boundary check
    if (trustEval.is_open_spec && trustEval.raw_trust_tier === "human-reviewed") {
      add(
        filePath,
        1,
        "warning",
        "W127",
        "open working specs under specs/ cannot claim human-reviewed trust until completed; consumers cap open spec trust to machine-confirmed",
      );
    }

    const sourceIds = new Set();
    const sharedWindow = meta.usage_window;
    if (!isOkfBlank(sharedWindow)) {
      checkWindow(filePath, "usage_window", sharedWindow);
    }
    const sourcesList = asOkfList(meta.sources);
    for (let i = 0; i < sourcesList.length; i += 1) {
      const entry = sourcesList[i];
      const field = `sources[${i}]`;
      if (!entry || typeof entry !== "object" || Array.isArray(entry) || isOkfBlank(entry.resource)) {
        add(filePath, 1, "warning", "W106", `${field} needs a resource; consumers ignore it (section 5.1)`);
        continue;
      }
      if (!isOkfBlank(entry.id)) {
        const sid = String(entry.id);
        if (sourceIds.has(sid)) {
          add(filePath, 1, "warning", "W107", `${field}.id ${JSON.stringify(sid)} is not unique (section 5.1)`);
        }
        sourceIds.add(sid);
      }
      if (!isOkfBlank(entry.author)) {
        checkActor(filePath, `${field}.author`, entry.author);
      }
      if (!isOkfBlank(entry.last_modified)) {
        checkTimestamp(filePath, `${field}.last_modified`, entry.last_modified);
      }
      if (!isOkfBlank(entry.usage_window)) {
        checkWindow(filePath, `${field}.usage_window`, entry.usage_window);
      }
      if (!isOkfBlank(entry.usage_count) && isOkfBlank(sharedWindow) && isOkfBlank(entry.usage_window)) {
        add(filePath, 1, "warning", "W109", `${field}.usage_count needs a usage_window that gives its period (section 5.1)`);
      }
      if (typeof entry.resource === "string" && !/\s/.test(entry.resource)) {
        checkPathField(filePath, `${field}.resource`, entry.resource, { workspace: true });
      }
    }

    const staleAfter = meta.stale_after;
    if (!isOkfBlank(staleAfter)) {
      const ms = parseOkfTimestamp(staleAfter);
      if (ms === null) {
        add(
          filePath,
          1,
          "warning",
          "W101",
          `stale_after does not parse, so consumers never treat the concept as fresh (section 5.5); found ${JSON.stringify(staleAfter)}`,
        );
      } else if (nowMs >= ms) {
        add(filePath, 1, "info", "I201", `the concept is stale: stale_after ${staleAfter} has passed (section 5.5)`);
      }
    }

    if (!isOkfBlank(meta.resource)) {
      checkPathField(filePath, "resource", meta.resource, { workspace: true });
    }

    const reportedFootnotes = new Set();
    for (const [offset, proseLine] of proseLines(body)) {
      const lineNum = bodyLine + offset;
      FOOTNOTE_RE.lastIndex = 0;
      let fm;
      while ((fm = FOOTNOTE_RE.exec(proseLine)) !== null) {
        const label = fm[1];
        if (!sourceIds.has(label) && !reportedFootnotes.has(label)) {
          reportedFootnotes.add(label);
          add(filePath, lineNum, "warning", "W108", `footnote [^${label}] has no sources entry with that id (section 5.1)`);
        }
      }
      LINK_RE.lastIndex = 0;
      let lm;
      while ((lm = LINK_RE.exec(proseLine)) !== null) {
        const target = lm[1];
        if (target.startsWith("#")) continue;
        if (resolveOkfPath(root, filePath, target, { field: false, rootFallback }).kind === "missing") {
          add(filePath, lineNum, "warning", "W115", `link target ${JSON.stringify(target)} is not in the bundle (section 6.1)`);
        }
      }
    }

    if (conceptType === "Attested Computation") {
      if (isOkfBlank(meta.runtime)) {
        add(filePath, 1, "warning", "W111", "an Attested Computation needs runtime (section 10.2)");
      }
      const fences = countComputationFences(body);
      if (!isOkfBlank(meta.computation)) {
        checkPathField(filePath, "computation", meta.computation);
        if (fences > 0) {
          add(
            filePath,
            1,
            "warning",
            "W112",
            "with a computation field, do not also put a fenced block in the Computation section (section 10.3)",
          );
        }
      } else if (fences === 0) {
        add(
          filePath,
          1,
          "warning",
          "W112",
          "no computation: no computation field and no fenced block in a Computation section, so the concept is not attestable (section 10.3)",
        );
      } else if (fences > 1) {
        add(
          filePath,
          1,
          "warning",
          "W126",
          `put exactly one fenced block in the Computation section; consumers use the first of ${fences} (section 10.3)`,
        );
      }
      const paramsList = asOkfList(meta.parameters);
      for (let i = 0; i < paramsList.length; i += 1) {
        const p = paramsList[i];
        if (!p || typeof p !== "object" || Array.isArray(p) || isOkfBlank(p.name) || isOkfBlank(p.type)) {
          add(filePath, 1, "warning", "W113", `parameters[${i}] needs name and type (section 10.2)`);
        }
      }
      for (const key of ["executor", "attester"]) {
        const val = meta[key];
        if (isOkfBlank(val)) continue;
        if (typeof val !== "object" || Array.isArray(val) || isOkfBlank(val.resource)) {
          add(filePath, 1, "warning", "W114", `${key} is a mapping with a resource field (section 10.2)`);
          continue;
        }
        if (key === "executor" && !Array.isArray(val.receipt)) {
          add(filePath, 1, "warning", "W114", "executor.receipt lists the fields that a run returns (section 10.2)");
        }
        checkPathField(filePath, `${key}.resource`, val.resource, { workspace: true });
      }
      if (isOkfBlank(meta.attester)) {
        add(
          filePath,
          1,
          "info",
          "I205",
          "without an attester, consumers cannot show values from this computation as attested (section 10.2)",
        );
      }
    }

    const unknownKeys = Object.keys(meta)
      .filter((k) => !OKF_KNOWN_KEYS.has(k) && !k.startsWith("x-"))
      .sort();
    if (unknownKeys.length > 0) {
      add(filePath, 1, "info", "I203", `extension keys without the x- prefix: ${unknownKeys.join(", ")} (section 4.1)`);
    }
  }

  const errors = findings.filter((f) => f.level === "error").length;
  const warnings = findings.filter((f) => f.level === "warning").length;
  const info = findings.filter((f) => f.level === "info").length;
  const exitCode = errors > 0 || (strict && warnings > 0) ? 1 : 0;

  return {
    bundle: root,
    okf_version: okfVersion !== null ? String(okfVersion) : null,
    files_checked: filesChecked,
    errors,
    warnings,
    info,
    ok: exitCode === 0,
    exitCode,
    findings,
  };
}

/**
 * Scan an OKF v0.3 bundle's frontmatter, returning trust, freshness, lifecycle, and split
 * Curated Knowledge vs. Research vs. Spec trust summaries.
 *
 * @param {string} bundleDir
 * @param {{
 *   scope?: string | null,
 *   type?: string | null,
 *   tag?: string | null,
 *   grep?: string | null,
 *   current?: boolean,
 *   stale?: boolean,
 *   deprecated?: boolean,
 *   unverified?: boolean,
 *   now?: string | number | Date
 * }} [options]
 */
export function scanOkfBundle(bundleDir, options = {}) {
  const root = fs.existsSync(bundleDir) ? fs.realpathSync(bundleDir) : path.resolve(bundleDir);
  if (!fs.existsSync(root) || !fs.statSync(root).isDirectory()) {
    throw new Error(`${bundleDir} is not a directory`);
  }
  const { ms: nowMs, iso: nowIso } = parseNowOption(options.now);

  let rootMeta = {};
  const rootIndex = path.join(root, "index.md");
  if (fs.existsSync(rootIndex) && fs.statSync(rootIndex).isFile()) {
    const res = splitOkfFrontmatter(fs.readFileSync(rootIndex, "utf8").replace(BOM, ""));
    if (res.state === "ok") rootMeta = res.meta;
  }
  const okfVersion = rootMeta.okf_version !== undefined && rootMeta.okf_version !== null ? String(rootMeta.okf_version) : null;
  const rootFallback = isVersionAtMost02(okfVersion ? parseVersionTuple(okfVersion) : null);

  const resolveConceptId = (sourceFile, target) => {
    if (typeof target !== "string" || SCHEME_RE.test(target)) return null;
    const { kind, resolvedPath } = resolveOkfPath(root, sourceFile, target, { field: true, rootFallback });
    if ((kind === "found" || kind === "fallback") && resolvedPath && resolvedPath.endsWith(".md") && fs.statSync(resolvedPath).isFile()) {
      return toBundleRel(root, resolvedPath).replace(/\.md$/i, "");
    }
    return null;
  };

  const concepts = [];
  const notConcepts = [];

  for (const filePath of walkBundleMarkdown(root)) {
    const baseName = path.basename(filePath);
    if (baseName === "index.md" || baseName === "log.md") continue;
    const rel = toBundleRel(root, filePath);
    const rawText = fs.readFileSync(filePath, "utf8").replace(BOM, "");
    const { state, meta } = splitOkfFrontmatter(rawText);
    if (state !== "ok") {
      const reason =
        state === "absent"
          ? "no frontmatter"
          : state === "the closing --- line is missing"
            ? "frontmatter is not closed"
            : state === "frontmatter is not a YAML mapping"
              ? "frontmatter is not a mapping"
              : "frontmatter does not parse";
      notConcepts.push({ path: rel, reason });
      continue;
    }
    const conceptType = meta.type;
    if (!isOkfConcept(filePath, meta)) {
      notConcepts.push({ path: rel, reason: "no type" });
      continue;
    }

    const trustEval = evaluateTrust(meta, { relToBundle: rel, nowMs });
    const notes = [];
    if (trustEval.malformed_stale) {
      notes.push(`stale_after ${JSON.stringify(meta.stale_after)} is malformed, so the concept counts as stale`);
    }
    if (trustEval.verified_before_change) {
      notes.push("verified only before the last change");
    }
    if (!OKF_STATUSES.includes(trustEval.status)) {
      notes.push(`unknown status ${JSON.stringify(trustEval.status)}: not current`);
    }
    if (trustEval.is_open_spec && trustEval.raw_trust_tier === "human-reviewed") {
      notes.push("open working spec: trust capped to machine-confirmed until completion");
    }

    const supersededBy = isOkfBlank(meta.superseded_by) ? null : String(meta.superseded_by);
    const replacementId = trustEval.status === "deprecated" && supersededBy ? resolveConceptId(filePath, supersededBy) : null;
    const stemTitle = path.basename(filePath, ".md").replace(/[-_]/g, " ").trim();
    const title = String(meta.title || stemTitle);

    concepts.push({
      id: rel.replace(/\.md$/i, ""),
      path: rel,
      scope: trustEval.scope,
      trust_bucket: trustEval.trust_bucket,
      authority_rank: trustEval.authority_rank,
      type: conceptType,
      title,
      description: meta.description ?? null,
      tags: asOkfTags(meta.tags),
      resource: meta.resource ?? null,
      status: trustEval.status,
      current: trustEval.current,
      superseded_by: supersededBy,
      replacement_id: replacementId,
      trust: trustEval.trust_tier,
      raw_trust: trustEval.raw_trust_tier,
      scoped_trust: trustEval.scoped_trust,
      verified_before_change: trustEval.verified_before_change,
      generated_at: trustEval.generated_at,
      stale_after: trustEval.stale_after,
      stale: trustEval.stale,
      runtime: meta.runtime ?? null,
      notes,
    });
  }

  const filterScope = options.scope ? String(options.scope).trim().toLowerCase() : null;
  const filterType = options.type ? String(options.type).toLowerCase() : null;
  const filterTag = options.tag ? String(options.tag).toLowerCase() : null;
  const filterGrep = options.grep ? String(options.grep).toLowerCase() : null;

  const selected = concepts.filter((c) => {
    if (filterScope && c.scope !== filterScope && c.trust_bucket !== filterScope) return false;
    if (filterType && String(c.type || "").toLowerCase() !== filterType) return false;
    if (filterTag && !c.tags.some((t) => t.toLowerCase() === filterTag)) return false;
    if (filterGrep) {
      const fullText = fs.readFileSync(path.join(root, c.path), "utf8");
      const hay = `${c.id} ${c.title} ${fullText}`.toLowerCase();
      if (!hay.includes(filterGrep)) return false;
    }
    if (options.current && !c.current) return false;
    if (options.stale && !c.stale) return false;
    if (options.deprecated && c.status !== "deprecated") return false;
    if (options.unverified && c.trust !== "unverified") return false;
    return true;
  });

  /** @type {Record<string, number>} */
  const typeCounts = {};
  for (const c of concepts) {
    const key = String(c.type);
    typeCounts[key] = (typeCounts[key] || 0) + 1;
  }
  const sortedTypes = Object.fromEntries(Object.entries(typeCounts).sort((a, b) => b[1] - a[1]));

  const makeTrustCounts = (list) =>
    Object.fromEntries(OKF_TRUST_ORDER.map((tier) => [tier, list.filter((c) => c.trust === tier).length]));

  const trustByScope = {
    knowledge: makeTrustCounts(concepts.filter((c) => c.trust_bucket === "knowledge")),
    research: makeTrustCounts(concepts.filter((c) => c.trust_bucket === "research")),
    spec: makeTrustCounts(concepts.filter((c) => c.trust_bucket === "spec")),
  };

  const summary = {
    concepts: concepts.length,
    selected: selected.length,
    not_concepts: notConcepts.length,
    types: sortedTypes,
    trust: makeTrustCounts(concepts),
    trust_by_scope: trustByScope,
    stale: concepts.filter((c) => c.stale).length,
    deprecated: concepts.filter((c) => c.status === "deprecated").length,
    draft: concepts.filter((c) => c.status === "draft").length,
    not_current: concepts.filter((c) => !c.current).length,
  };

  return {
    bundle: {
      path: root,
      title: rootMeta.title ?? null,
      description: rootMeta.description ?? null,
      license: rootMeta.license ?? null,
    },
    okf_version: okfVersion,
    now: nowIso,
    summary,
    concepts: selected,
    not_concepts: notConcepts,
  };
}

/**
 * Migrate an OKF v0.1/v0.2 bundle to OKF v0.3 using AST-preserving YAML edits (`migration.md` steps 1–7).
 * Resource paths that name workspace files become `repo:` URIs; `workspaceRoot` defaults to
 * {@link inferWorkspaceRoot}. Resource paths that resolve nowhere are listed in `unresolved_paths`.
 *
 * @param {string} bundleDir
 * @param {{ dryRun?: boolean, now?: string | number | Date, defaultOffset?: string, workspaceRoot?: string | null }} [options]
 */
export function migrateOkfBundle(bundleDir, { dryRun = false, now, defaultOffset = "Z", workspaceRoot } = {}) {
  const root = fs.existsSync(bundleDir) ? fs.realpathSync(bundleDir) : path.resolve(bundleDir);
  if (!fs.existsSync(root) || !fs.statSync(root).isDirectory()) {
    throw new Error(`${bundleDir} is not a directory`);
  }
  const wsRoot = workspaceRoot === undefined ? inferWorkspaceRoot(root) : workspaceRoot;

  /** @type {string[]} */
  const updatedFiles = [];
  /** @type {Array<{ path: string, action: string, field?: string, from?: string, to?: string }>} */
  const changes = [];
  /** @type {Array<{ path: string, field: string, value: string }>} */
  const unresolvedPaths = [];

  const rootIndex = path.join(root, "index.md");
  const bundleTitle = `${path.basename(root)} Knowledge Bundle`;
  const defaultDesc = `Open Knowledge Format v0.3 bundle for ${path.basename(root)}.`;

  if (!fs.existsSync(rootIndex)) {
    const content = `---\nokf_version: "0.3"\ntitle: ${JSON.stringify(bundleTitle)}\ndescription: ${JSON.stringify(defaultDesc)}\n---\n\n# ${bundleTitle}\n`;
    if (!dryRun) fs.writeFileSync(rootIndex, content, "utf8");
    updatedFiles.push("index.md");
    changes.push({ path: "index.md", action: "created_root_index_v03" });
  } else {
    const orig = fs.readFileSync(rootIndex, "utf8");
    const lines = orig.replace(/^\uFEFF/, "").split(/\r?\n/);
    if (lines[0] === "---") {
      const endIdx = lines.indexOf("---", 1);
      if (endIdx !== -1) {
        const doc = parseDocument(lines.slice(1, endIdx).join("\n"), { schema: "core", uniqueKeys: false });
        let touched = false;
        if (String(doc.get("okf_version") ?? "") !== "0.3") {
          const scalar = doc.createNode("0.3");
          scalar.type = "QUOTE_DOUBLE";
          doc.set("okf_version", scalar);
          touched = true;
        }
        if (!doc.has("title")) {
          const h1 = lines.slice(endIdx + 1).find((l) => /^#\s+/.test(l));
          doc.set("title", h1 ? h1.replace(/^#\s+/, "").trim() : String(doc.get("bundle") || bundleTitle));
          touched = true;
        }
        if (!doc.has("description")) {
          doc.set("description", defaultDesc);
          touched = true;
        }
        if (touched) {
          const nextFm = doc.toString().trimEnd();
          const next = `---\n${nextFm}\n---\n${lines.slice(endIdx + 1).join("\n")}`;
          if (next !== orig) {
            if (!dryRun) fs.writeFileSync(rootIndex, next, "utf8");
            updatedFiles.push("index.md");
            changes.push({ path: "index.md", action: "upgraded_root_index_to_v03" });
          }
        }
      }
    } else {
      const next = `---\nokf_version: "0.3"\ntitle: ${JSON.stringify(bundleTitle)}\ndescription: ${JSON.stringify(defaultDesc)}\n---\n\n${orig}`;
      if (!dryRun) fs.writeFileSync(rootIndex, next, "utf8");
      updatedFiles.push("index.md");
      changes.push({ path: "index.md", action: "added_root_index_frontmatter_v03" });
    }
  }

  /**
   * Rewrite a path scalar in place: a bundle-root-only path gains a leading `/`; with `workspace`,
   * a path naming a workspace file becomes `repo:<path>` (recorded in `fileChanges`) and a path
   * resolving nowhere is listed. Returns whether the node changed.
   *
   * @param {Array<{ path: string, action: string, field?: string, from?: string, to?: string }>} fileChanges
   */
  const fixPathNode = (filePath, rel, field, node, fileChanges, { workspace = false } = {}) => {
    if (!isScalar(node) || typeof node.value !== "string") return false;
    const rawVal = node.value;
    if (!rawVal || rawVal.startsWith("/")) return false;
    const { kind } = resolveOkfPath(root, filePath, rawVal, { field: true, rootFallback: true });
    if (kind === "fallback") {
      node.value = `/${rawVal}`;
      return true;
    }
    if (!workspace || kind === "found") return false;
    const hint = workspaceRepoRef(root, wsRoot, filePath, rawVal);
    if (hint) {
      node.value = hint.ref;
      fileChanges.push({ path: rel, action: "rewrote_workspace_path_to_repo_uri", field, from: rawVal, to: hint.ref });
      return true;
    }
    if (kind === "missing") unresolvedPaths.push({ path: rel, field, value: rawVal });
    return false;
  };

  const maybeFixNaiveTimestamp = (rawVal) => {
    if (typeof rawVal === "string" && NAIVE_DATETIME_RE.test(rawVal)) {
      return `${rawVal}${defaultOffset}`;
    }
    return null;
  };

  for (const filePath of walkBundleMarkdown(root)) {
    const rel = toBundleRel(root, filePath);
    const baseName = path.basename(filePath);
    if (filePath === rootIndex) continue;

    const orig = fs.readFileSync(filePath, "utf8");
    if (baseName === "log.md" || baseName === "index.md") {
      let curText = orig;
      if (startsWithFrontmatter(curText)) {
        const lines = curText.replace(/^\uFEFF/, "").split(/\r?\n/);
        const endIdx = lines.indexOf("---", 1);
        if (endIdx !== -1) {
          curText = lines.slice(endIdx + 1).join("\n").replace(/^\r?\n+/, "");
        }
      }
      if (baseName === "log.md") {
        let fence = null;
        const rewritten = [];
        for (const rawLine of curText.split(/\r?\n/)) {
          if (fence !== null) {
            if (closesFence(rawLine, fence)) fence = null;
          } else {
            fence = openingFence(rawLine);
          }
          if (fence === null) {
            const m = rawLine.match(/^##\s+(\d{4}-\d{2}-\d{2})\s*(?:—|–|-|:)\s*(.+)$/);
            if (m) {
              rewritten.push(`## ${m[1]}`, "", `### ${m[2].trim()}`);
              continue;
            }
          }
          rewritten.push(rawLine);
        }
        curText = rewritten.join("\n");
      }
      if (curText !== orig) {
        if (!dryRun) fs.writeFileSync(filePath, curText, "utf8");
        updatedFiles.push(rel);
        changes.push({ path: rel, action: `migrated_reserved:${baseName}` });
      }
      continue;
    }

    const lines = orig.replace(/^\uFEFF/, "").split(/\r?\n/);
    if (lines[0] !== "---") continue;
    const endIdx = lines.indexOf("---", 1);
    if (endIdx === -1) continue;

    const fmBlock = lines.slice(1, endIdx).join("\n");
    const doc = parseDocument(fmBlock, { schema: "core", uniqueKeys: false });
    if (doc.errors && doc.errors.length > 0) continue;
    if (!isMap(doc.contents)) continue;

    let touched = false;

    // Step 4: scalar tags -> YAML list (split comma-separated strings during v0.2 -> v0.3 migration)
    const tagsNode = doc.get("tags", true);
    if (isScalar(tagsNode) && typeof tagsNode.value === "string" && tagsNode.value.trim()) {
      const splitTags = tagsNode.value
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      doc.set("tags", splitTags);
      touched = true;
    }

    // Legacy Flow flat verified_by + verified_at -> OKF v0.3 verified: [{ by, at }]
    if (!doc.has("verified") && doc.has("verified_by") && doc.has("verified_at")) {
      const byVal = String(doc.get("verified_by") || "").trim();
      const atVal = String(doc.get("verified_at") || "").trim();
      if (byVal && atVal) {
        doc.set("verified", [{ by: byVal, at: maybeFixNaiveTimestamp(atVal) || atVal }]);
        doc.delete("verified_by");
        doc.delete("verified_at");
        touched = true;
      }
    }

    // Step 2: bare bundle-root path fields -> leading /; workspace resource paths -> repo:
    /** @type {Array<{ path: string, action: string, field?: string, from?: string, to?: string }>} */
    const fileChanges = [];
    for (const topKey of ["resource", "computation", "superseded_by"]) {
      const workspace = topKey === "resource";
      if (fixPathNode(filePath, rel, topKey, doc.get(topKey, true), fileChanges, { workspace })) touched = true;
    }
    for (const mapKey of ["executor", "attester"]) {
      const mapNode = doc.get(mapKey, true);
      if (isMap(mapNode)) {
        const resNode = mapNode.get("resource", true);
        if (fixPathNode(filePath, rel, `${mapKey}.resource`, resNode, fileChanges, { workspace: true })) touched = true;
      }
    }
    const sourcesNode = doc.get("sources", true);
    if (isSeq(sourcesNode)) {
      for (const [idx, item] of sourcesNode.items.entries()) {
        if (isMap(item)) {
          const resNode = item.get("resource", true);
          if (fixPathNode(filePath, rel, `sources[${idx}].resource`, resNode, fileChanges, { workspace: true })) touched = true;
          const lmNode = item.get("last_modified", true);
          if (isScalar(lmNode) && typeof lmNode.value === "string") {
            const fixedTs = maybeFixNaiveTimestamp(lmNode.value);
            if (fixedTs) {
              lmNode.value = fixedTs;
              touched = true;
            }
          }
        }
      }
    }

    // Step 6: naive date-times without offset; legacy bare Flow producer ids -> agent:<id>
    const genNode = doc.get("generated", true);
    if (isMap(genNode)) {
      const byNode = genNode.get("by", true);
      if (isScalar(byNode) && typeof byNode.value === "string" && LEGACY_FLOW_ACTOR_RE.test(byNode.value)) {
        const actor = `agent:${byNode.value}`;
        fileChanges.push({ path: rel, action: "normalized_legacy_actor", field: "generated.by", from: byNode.value, to: actor });
        byNode.value = actor;
        touched = true;
      }
      const atNode = genNode.get("at", true);
      if (isScalar(atNode) && typeof atNode.value === "string") {
        const fixedTs = maybeFixNaiveTimestamp(atNode.value);
        if (fixedTs) {
          atNode.value = fixedTs;
          touched = true;
        }
      }
    }
    const verNode = doc.get("verified", true);
    if (isSeq(verNode)) {
      for (const item of verNode.items) {
        if (isMap(item)) {
          const atNode = item.get("at", true);
          if (isScalar(atNode) && typeof atNode.value === "string") {
            const fixedTs = maybeFixNaiveTimestamp(atNode.value);
            if (fixedTs) {
              atNode.value = fixedTs;
              touched = true;
            }
          }
        }
      }
    } else if (isMap(verNode)) {
      const atNode = verNode.get("at", true);
      if (isScalar(atNode) && typeof atNode.value === "string") {
        const fixedTs = maybeFixNaiveTimestamp(atNode.value);
        if (fixedTs) {
          atNode.value = fixedTs;
          touched = true;
        }
      }
    }
    const staleNode = doc.get("stale_after", true);
    if (isScalar(staleNode) && typeof staleNode.value === "string") {
      const fixedTs = maybeFixNaiveTimestamp(staleNode.value);
      if (fixedTs) {
        staleNode.value = fixedTs;
        touched = true;
      }
    }

    if (touched) {
      const nextFm = doc.toString().trimEnd();
      const next = `---\n${nextFm}\n---\n${lines.slice(endIdx + 1).join("\n")}`;
      if (next !== orig) {
        if (!dryRun) fs.writeFileSync(filePath, next, "utf8");
        updatedFiles.push(rel);
        changes.push({ path: rel, action: "migrated_concept_to_v03" }, ...fileChanges);
      }
    }
  }

  // Step 7: run validator and report concepts that lost trust (I204)
  const validation = validateOkfBundle(root, { now, workspaceRoot: wsRoot });
  const lostTrust = validation.findings.filter((f) => f.code === "I204").map((f) => f.path);

  return {
    ok: validation.errors === 0,
    dry_run: dryRun,
    bundle: root,
    okf_version: "0.3",
    updated_files: updatedFiles,
    changes,
    unresolved_paths: unresolvedPaths,
    lost_trust_concepts: lostTrust,
    validation: {
      files_checked: validation.files_checked,
      errors: validation.errors,
      warnings: validation.warnings,
      info: validation.info,
    },
  };
}

/**
 * Format human-readable validation report matching upstream `validate.py`.
 *
 * @param {ReturnType<typeof validateOkfBundle>} report
 * @returns {string}
 */
export function formatOkfValidationText(report) {
  const lines = [];
  for (const f of report.findings) {
    const loc = f.line ? `${f.path}:${f.line}` : f.path;
    lines.push(`${loc}: ${f.level} ${f.code} ${f.message}`);
  }
  const verdict = report.errors === 0 ? "conformant" : "not conformant";
  lines.push(
    `${report.files_checked} files checked: ${report.errors} errors, ${report.warnings} warnings, ${report.info} info. The bundle is ${verdict}.`,
  );
  return lines.join("\n");
}

function formatFreshness(concept) {
  if (concept.stale) {
    if (concept.stale_after && concept.notes.some((n) => n.includes("malformed"))) {
      return "stale (malformed stale_after)";
    }
    return `stale since ${concept.stale_after}`;
  }
  if (concept.stale_after) return `fresh until ${concept.stale_after}`;
  return "no stale_after";
}

/**
 * Format human-readable scan report matching upstream `scan.py` + split Knowledge vs. Spec trust.
 *
 * @param {ReturnType<typeof scanOkfBundle>} report
 * @returns {string}
 */
export function formatOkfScanText(report) {
  const lines = [];
  const name = report.bundle.title || path.basename(report.bundle.path);
  lines.push(
    `Bundle ${name}: ${report.summary.concepts} concepts, okf_version ${report.okf_version || "not declared"}, now ${report.now}`,
  );
  if (report.bundle.description) {
    lines.push(`Scope: ${report.bundle.description}`);
  }
  const typePairs = Object.entries(report.summary.types).map(([t, n]) => `${t} ${n}`);
  lines.push(`Types: ${typePairs.join(", ") || "none"}`);
  const trustPairs = Object.entries(report.summary.trust).map(([t, n]) => `${t} ${n}`);
  lines.push(
    `Trust: ${trustPairs.join(", ")}. Stale ${report.summary.stale}, deprecated ${report.summary.deprecated}, draft ${report.summary.draft}, not current ${report.summary.not_current}.`,
  );
  const tbs = report.summary.trust_by_scope;
  if (tbs) {
    const fmtBucket = (label, b) =>
      `${label} (human ${b["human-reviewed"]}, machine ${b["machine-confirmed"]}, unverified ${b.unverified})`;
    lines.push(
      `Scoped Trust: ${fmtBucket("Knowledge", tbs.knowledge)} | ${fmtBucket("Research", tbs.research)} | ${fmtBucket("Specs", tbs.spec)}`,
    );
  }
  if (report.not_concepts.length > 0) {
    lines.push(
      `Skipped ${report.not_concepts.length} Markdown files that are not concepts: ${report.not_concepts
        .map((n) => `${n.path} (${n.reason})`)
        .join(", ")}`,
    );
  }
  if (report.summary.selected !== report.summary.concepts) {
    lines.push(`Showing ${report.summary.selected} concepts that match the filters.`);
  }
  lines.push("");
  for (const c of report.concepts) {
    let line = `${c.id}  [${c.type}]  (${c.scope}) ${c.trust}, ${c.status}, ${formatFreshness(c)}`;
    if (c.status === "deprecated" && c.superseded_by) {
      line += `, superseded by ${c.replacement_id || c.superseded_by}`;
    }
    lines.push(line);
    let desc = `    ${c.title}`;
    if (c.description) desc += `: ${c.description}`;
    lines.push(desc);
    for (const note of c.notes) {
      lines.push(`    note: ${note}`);
    }
  }
  return lines.join("\n");
}

const M64 = 0xffffffffffffffffn;
const M32 = 0xffffffffn;
const HH_INIT_MUL0 = Object.freeze([0xdbe6d5d5fe4cce2fn, 0xa4093822299f31d0n, 0x13198a2e03707344n, 0x243f6a8885a308d3n]);
const HH_INIT_MUL1 = Object.freeze([0x3bd39e10cb0ef593n, 0xc0acf169b5f18a8cn, 0xbe5466cf34e90c6cn, 0x452821e638d01377n]);

/**
 * Key of Google's HighwayFingerprint128 (`Hashing.highwayFingerprint128()`): HighwayHash-128
 * keyed with these four 64-bit words.
 */
export const HIGHWAY_FINGERPRINT128_KEY = Object.freeze(
  [170812023762188163n, -5455047387790545786n, 1233609594968713065n, 8033701941145375414n].map((k) =>
    BigInt.asUintN(64, k),
  ),
);

const rotate64By32 = (x) => (x >> 32n) | ((x << 32n) & M64);

function zipperMerge0(v1, v0) {
  return (
    (((v0 & 0xff000000n) | (v1 & 0xff00000000n)) >> 24n) |
    (((v0 & 0xff0000000000n) | (v1 & 0xff000000000000n)) >> 16n) |
    (v0 & 0xff0000n) |
    ((v0 & 0xff00n) << 32n) |
    ((v1 & 0xff00000000000000n) >> 8n) |
    ((v0 << 56n) & M64)
  );
}

function zipperMerge1(v1, v0) {
  return (
    (((v1 & 0xff000000n) | (v0 & 0xff00000000n)) >> 24n) |
    (v1 & 0xff0000n) |
    ((v1 & 0xff0000000000n) >> 16n) |
    ((v1 & 0xff00n) << 24n) |
    ((v0 & 0xff000000000000n) >> 8n) |
    ((v1 & 0xffn) << 48n) |
    (v0 & 0xff00000000000000n)
  );
}

function hhUpdate(s, a) {
  const { v0, v1, mul0, mul1 } = s;
  for (let i = 0; i < 4; i += 1) v1[i] = (v1[i] + mul0[i] + a[i]) & M64;
  for (let i = 0; i < 4; i += 1) {
    mul0[i] ^= (v1[i] & M32) * (v0[i] >> 32n);
    v0[i] = (v0[i] + mul1[i]) & M64;
    mul1[i] ^= (v0[i] & M32) * (v1[i] >> 32n);
  }
  v0[0] = (v0[0] + zipperMerge0(v1[1], v1[0])) & M64;
  v0[1] = (v0[1] + zipperMerge1(v1[1], v1[0])) & M64;
  v0[2] = (v0[2] + zipperMerge0(v1[3], v1[2])) & M64;
  v0[3] = (v0[3] + zipperMerge1(v1[3], v1[2])) & M64;
  v1[0] = (v1[0] + zipperMerge0(v0[1], v0[0])) & M64;
  v1[1] = (v1[1] + zipperMerge1(v0[1], v0[0])) & M64;
  v1[2] = (v1[2] + zipperMerge0(v0[3], v0[2])) & M64;
  v1[3] = (v1[3] + zipperMerge1(v0[3], v0[2])) & M64;
}

function hhPacket(s, bytes, pos) {
  const view = new DataView(bytes.buffer, bytes.byteOffset + pos, 32);
  hhUpdate(s, [0, 8, 16, 24].map((off) => view.getBigUint64(off, true)));
}

function hhRemainder(s, bytes, pos, size) {
  const sizeMod4 = size & 3;
  const remainder = size & ~3;
  const big = BigInt(size);
  for (let i = 0; i < 4; i += 1) s.v0[i] = (s.v0[i] + ((big << 32n) + big)) & M64;
  const rot = (half) => ((half << big) & M32) | (half >> (32n - big));
  for (let i = 0; i < 4; i += 1) {
    s.v1[i] = rot(s.v1[i] & M32) | (rot(s.v1[i] >> 32n) << 32n);
  }
  const packet = new Uint8Array(32);
  packet.set(bytes.subarray(pos, pos + remainder));
  if (size & 16) {
    for (let i = 0; i < 4; i += 1) packet[28 + i] = bytes[pos + remainder + i + sizeMod4 - 4];
  } else if (sizeMod4 !== 0) {
    packet[16] = bytes[pos + remainder];
    packet[17] = bytes[pos + remainder + (sizeMod4 >> 1)];
    packet[18] = bytes[pos + remainder + sizeMod4 - 1];
  }
  hhPacket(s, packet, 0);
}

/**
 * HighwayHash-128 (google/highwayhash, frozen reference algorithm) of `data` under a 256-bit key.
 *
 * @param {Uint8Array | string} data UTF-8 encoded when a string
 * @param {ReadonlyArray<bigint>} [key] four 64-bit words; defaults to the HighwayFingerprint128 key
 * @returns {[bigint, bigint]} the two 64-bit result words
 */
export function highwayHash128(data, key = HIGHWAY_FINGERPRINT128_KEY) {
  const bytes = typeof data === "string" ? new TextEncoder().encode(data) : data;
  const k = key.map((w) => BigInt.asUintN(64, BigInt(w)));
  const s = {
    mul0: [...HH_INIT_MUL0],
    mul1: [...HH_INIT_MUL1],
    v0: k.map((w, i) => HH_INIT_MUL0[i] ^ w),
    v1: k.map((w, i) => HH_INIT_MUL1[i] ^ rotate64By32(w)),
  };
  let pos = 0;
  for (; pos + 32 <= bytes.length; pos += 32) hhPacket(s, bytes, pos);
  if (bytes.length & 31) hhRemainder(s, bytes, pos, bytes.length & 31);
  for (let round = 0; round < 6; round += 1) {
    const { v0 } = s;
    hhUpdate(s, [rotate64By32(v0[2]), rotate64By32(v0[3]), rotate64By32(v0[0]), rotate64By32(v0[1])]);
  }
  return [
    (s.v0[0] + s.mul0[0] + s.v1[2] + s.mul1[2]) & M64,
    (s.v0[1] + s.mul0[1] + s.v1[3] + s.mul1[3]) & M64,
  ];
}

/**
 * HighwayFingerprint128 digest as 32 lowercase hex characters (both words big-endian, in order,
 * matching Guava's `HashCode` rendering).
 *
 * @param {Uint8Array | string} data
 * @returns {string}
 */
export function highwayFingerprint128Hex(data) {
  return highwayHash128(data)
    .map((w) => w.toString(16).padStart(16, "0"))
    .join("");
}

const CONTENT_HASH_LIST_KEYS = new Set(["tags", "sources", "verified", "parameters"]);

function canonicalJson(value) {
  if (value === null || value === undefined) return "null";
  if (typeof value === "number") return Number.isFinite(value) ? JSON.stringify(value) : String(value);
  if (typeof value === "bigint") return value.toString();
  if (typeof value === "string" || typeof value === "boolean") return JSON.stringify(value);
  if (value instanceof Date) return JSON.stringify(value.toISOString());
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (typeof value === "object") {
    const keys = Object.keys(value).sort();
    return `{${keys.map((k) => `${JSON.stringify(k)}:${canonicalJson(value[k])}`).join(",")}}`;
  }
  return JSON.stringify(String(value));
}

/**
 * Canonical ContentHash input of one concept: the parsed frontmatter without `generated` (OKF
 * §11.2 blank keys dropped, single items of list fields promoted to 1-item lists), encoded as
 * sorted-key JSON, then a newline and the body with LF line endings and no leading or trailing
 * blank lines. Frontmatter that does not parse hashes as the raw LF-normalized text.
 *
 * @param {string} markdown
 * @returns {string}
 */
export function canonicalConceptContent(markdown) {
  const text = String(markdown ?? "").replace(/^﻿/, "").replace(/\r\n?/g, "\n");
  const { state, meta, body } = splitOkfFrontmatter(text);
  if (state !== "ok" && state !== "absent") return text;
  /** @type {Record<string, unknown>} */
  const facts = {};
  for (const [key, value] of Object.entries(meta)) {
    if (key === "generated" || isOkfBlank(value)) continue;
    facts[key] = CONTENT_HASH_LIST_KEYS.has(key) ? asOkfList(value) : value;
  }
  const cleanBody = body.replace(/^(?:[ \t]*\n)+/, "").replace(/\s+$/, "");
  return `${canonicalJson(facts)}\n${cleanBody}`;
}

/**
 * OKF ContentHash of one concept document: HighwayFingerprint128 over
 * {@link canonicalConceptContent}. YAML layout, quoting, key order, and `generated` do not
 * affect it; any factual frontmatter or body change does.
 *
 * @param {string} markdown
 * @returns {string} 32 hex characters
 */
export function computeConceptContentHash(markdown) {
  return highwayFingerprint128Hex(canonicalConceptContent(markdown));
}

/**
 * OKF ContentHash of a whole bundle: HighwayFingerprint128 over `<rel path>\t<concept hash>\n`
 * lines for every Markdown file in the bundle (OKF §3.2 walk), sorted by path.
 *
 * @param {string} bundleDir
 * @returns {string} 32 hex characters
 */
export function computeBundleContentHash(bundleDir) {
  const root = realpathOrResolve(bundleDir);
  if (!fs.existsSync(root) || !fs.statSync(root).isDirectory()) {
    throw new Error(`${bundleDir} is not a directory`);
  }
  const lines = walkBundleMarkdown(root).map(
    (filePath) => `${toBundleRel(root, filePath)}\t${computeConceptContentHash(fs.readFileSync(filePath, "utf8"))}\n`,
  );
  return highwayFingerprint128Hex(lines.join(""));
}

const REPO_URI_RE = /^repo:(.+)$/;
const REPO_LINE_SUFFIX_RE = /:(\d+)(?:-(\d+))?$/;

/**
 * Parse a workspace source reference `repo:<path>[::Symbol | :start[-end]][#fragment]`. Under
 * OKF v0.3 §6 bare paths resolve inside the bundle, so workspace files use the `repo:` scheme.
 *
 * @param {unknown} ref
 * @returns {{ path: string, symbol: string | null, lineStart: number | null, lineEnd: number | null } | null}
 */
export function parseRepoUri(ref) {
  const m = REPO_URI_RE.exec(String(ref ?? "").trim());
  if (!m) return null;
  let rest = m[1].split("#")[0];
  let symbol = null;
  const symIdx = rest.indexOf("::");
  if (symIdx >= 0) {
    symbol = rest.slice(symIdx + 2).trim() || null;
    rest = rest.slice(0, symIdx);
  }
  let lineStart = null;
  let lineEnd = null;
  const lm = REPO_LINE_SUFFIX_RE.exec(rest);
  if (lm) {
    lineStart = Number(lm[1]);
    lineEnd = lm[2] ? Number(lm[2]) : lineStart;
    rest = rest.slice(0, lm.index);
  }
  const clean = rest.trim().replace(/\\/g, "/").replace(/^(?:\.\/)+/, "").replace(/^\/+/, "");
  if (!clean) return null;
  return { path: clean, symbol, lineStart, lineEnd };
}

const DEFINITION_KEYWORDS = "fn|def|function|func|class|struct|enum|trait|interface|type|impl|mod|module|const|let|var|val|static|sub";
const DATA_FILE_EXTENSIONS = new Set([".json", ".jsonc", ".toml", ".yaml", ".yml", ".md", ".mdx", ".ini", ".cfg", ".txt"]);

/**
 * Escape `text` for literal use inside a `RegExp`.
 *
 * @param {unknown} text
 * @returns {string}
 */
export function escapeRegExp(text) {
  return String(text ?? "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * Whether `text`, the contents of `filePath`, holds a `repo:` symbol. `::` and `.` both separate
 * segments (`Type::method` equals `Type.method`) and every segment occurs in the text. In source
 * files the last segment of a qualified symbol also occurs as a definition (`fn method`,
 * `def self.method`, `method(`, `method =`, `"method":`, `[table.method]`); data and doc files
 * (JSON, TOML, YAML, Markdown, INI, text) need only the segments.
 *
 * @param {string} text
 * @param {string | null} symbol
 * @param {string} filePath
 * @returns {boolean}
 */
export function repoSymbolDefined(text, symbol, filePath) {
  const segments = String(symbol ?? "")
    .split(/::|\./)
    .map((s) => s.trim().replace(/\(\)$/, ""))
    .filter(Boolean);
  const src = String(text ?? "");
  if (!segments.every((seg) => src.includes(seg))) return false;
  if (segments.length < 2 || DATA_FILE_EXTENSIONS.has(path.extname(String(filePath ?? "")).toLowerCase())) return true;
  const name = escapeRegExp(segments[segments.length - 1]);
  return new RegExp(
    `\\b(?:${DEFINITION_KEYWORDS})\\s+(?:self\\.)?${name}(?![\\w$])` +
      `|(?<![\\w$])${name}(?:\\s*(?:\\(|=(?![=>]))|["']?\\s*:(?!:))` +
      `|^\\s*\\[\\[?(?:[^\\]\\n]*\\.)?${name}\\]`,
    "m",
  ).test(src);
}

/**
 * Resolve a `repo:` reference against `workspaceRoot`, confining it (after symlinks) to the
 * workspace. Returns `null` when `ref` is not a `repo:` URI.
 *
 * @param {string} workspaceRoot
 * @param {unknown} ref
 * @returns {null | { path: string, symbol: string | null, lineStart: number | null, lineEnd: number | null, absPath: string | null, exists: boolean, contained: boolean }}
 */
export function resolveRepoUri(workspaceRoot, ref) {
  const parsed = parseRepoUri(ref);
  if (!parsed) return null;
  const wsReal = realpathOrResolve(workspaceRoot);
  const candidate = path.resolve(wsReal, parsed.path);
  const contained = isInsideRoot(wsReal, candidate) && isInsideRoot(wsReal, realpathOrResolve(candidate));
  const exists = contained && fs.existsSync(candidate);
  return { ...parsed, absPath: contained ? candidate : null, exists, contained };
}

/**
 * Locate a workspace's OKF bundle: the configured `bundle_root` from `.agents/setup-state.json` or
 * `_agents/setup-state.json` (relative, inside the workspace), then `.agents/bundles`, then `_agents/bundles`.
 *
 * @param {string} workspaceRoot
 * @returns {string | null}
 */
export function findWorkspaceBundleRoot(workspaceRoot) {
  const ws = path.resolve(workspaceRoot);
  const candidates = [];
  for (const agentsDir of [".agents", "_agents"]) {
    try {
      const setup = JSON.parse(fs.readFileSync(path.join(ws, agentsDir, "setup-state.json"), "utf8"));
      const rel = String(setup?.bundle_root || "").trim();
      if (rel && !path.isAbsolute(rel)) candidates.push(rel);
    } catch {
      // Missing or unreadable setup state falls back to the conventional roots.
    }
  }
  candidates.push(".agents/bundles", "_agents/bundles");
  const wsReal = realpathOrResolve(ws);
  for (const rel of candidates) {
    const candidate = path.resolve(ws, rel);
    if (!isInsideRoot(wsReal, realpathOrResolve(candidate))) continue;
    try {
      if (fs.statSync(candidate).isDirectory()) return candidate;
    } catch {
      // Not present; try the next root.
    }
  }
  return null;
}

// Re-export stringifyYaml so callers don't need separate yaml bundle imports.
export { stringifyYaml };
