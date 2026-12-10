/**
 * @fileoverview Canonical spec closeout: readiness checks, bundle graph lint, OKF v0.3 `verified`
 * provenance, chapter and `chapters/index.md` completion, index/log updates, and optional cleanup.
 */

import fs from "node:fs";
import path from "node:path";

import { FrontmatterCodec, FrontmatterDocument } from "../core/frontmatter.mjs";
import { isClosedState, readTextSafe, sha256Hex, toPosixRelative, writeTextAtomic } from "../core/fs-io.mjs";
import { GitRunner } from "../core/git.mjs";
import { BundleGraph, BundleGraphLinter } from "../knowledge/bundle-graph.mjs";
import { AgentsBranchSync } from "./git-spec-branch.mjs";
import { SpecEngine } from "./spec-engine.mjs";

const DEFAULT_VERIFIER = "agent:flow-closeout";
const DEFERRED_STATES = new Set(["deferred", "skipped"]);
const LEGACY_VERIFIED_KEYS = new Set(["verified_by", "verified_at"]);

/**
 * Resolve the closeout verifier: `agent:flow-closeout` unless one is given explicitly, with a
 * `human:` / `agent:` scheme lowercased (`Human:dev` -> `human:dev`).
 *
 * @param {unknown} verifiedBy
 * @returns {string}
 */
export function normalizeVerifier(verifiedBy) {
  const raw = verifiedBy === null || verifiedBy === undefined ? "" : String(verifiedBy).trim();
  if (!raw) return DEFAULT_VERIFIER;
  const normalized = raw.replace(/^(human|agent)\s*:\s*/i, (_m, scheme) => `${scheme.toLowerCase()}:`);
  if (/^(?:human|agent):$/.test(normalized)) throw new Error(`--verified-by '${raw}' names no actor id.`);
  return normalized;
}

/**
 * Drop top-level frontmatter keys (and their indented continuation lines).
 *
 * @param {string} rawText
 * @param {Set<string>} keys
 * @returns {string}
 */
function dropFrontmatterKeys(rawText, keys) {
  const eol = rawText.includes("\r\n") ? "\r\n" : "\n";
  const lines = rawText.replace(/\r\n/g, "\n").split("\n");
  if (lines[0] !== "---") return rawText;
  const close = lines.indexOf("---", 1);
  if (close === -1) return rawText;
  const kept = [];
  let dropping = false;
  for (const line of lines.slice(1, close)) {
    const key = line.match(/^([A-Za-z_][\w-]*):/)?.[1];
    if (key) dropping = keys.has(key);
    else if (!/^\s/.test(line) && line.trim()) dropping = false;
    if (!dropping) kept.push(line);
  }
  return ["---", ...kept, ...lines.slice(close)].join("\n").replace(/\n/g, eol);
}

/**
 * The single spec closeout path. Checks readiness (open tasks in non-deferred chapters, open
 * PRD children), lints the bundle graph, and on `apply` marks root `spec.md` and every
 * non-deferred chapter `completed`, appends `verified: [{ by, at }]`, syncs checklists and
 * `chapters/index.md`, updates `specs/index.md` + `log.md`, and optionally removes the spec
 * folder. Applying holds the spec mutation lock; a report-only run writes nothing.
 */
export class SpecCloseout {
  constructor(workspacePath, { env = process.env } = {}) {
    this.workspace = path.resolve(workspacePath);
    this.env = env;
    this.engine = new SpecEngine({ workspacePath: this.workspace, env });
    this.git = GitRunner.forWorkspace(this.engine.effectiveRoot, { env });
  }

  /**
   * @param {string} flowId
   * @param {{ apply?: boolean, keep?: boolean, verifiedBy?: string | null }} [options]
   */
  run(flowId, { apply = false, keep = true, verifiedBy = null } = {}) {
    const cleanFlow = String(flowId || "").trim();
    if (!cleanFlow || /[\\/]|\.\./.test(cleanFlow)) {
      throw new Error(`Invalid flowId: ${flowId}`);
    }
    const by = normalizeVerifier(verifiedBy);
    if (!apply) return this.#closeout(cleanFlow, { apply: false, keep, by });
    return this.engine.withLock(() => this.#closeout(cleanFlow, { apply: true, keep, by }));
  }

  #closeout(cleanFlow, { apply, keep, by }) {
    const { spec } = this.engine.status(cleanFlow);
    const liveChapters = spec.has_chapters ? (spec.chapters || []).filter((c) => !DEFERRED_STATES.has(c.state)) : [];
    const allTasks = spec.has_chapters ? liveChapters.flatMap((c) => c.tasks || []) : spec.tasks || [];
    const openTasks = allTasks.filter((t) => !isClosedState(t.state));
    const reasons = [];
    if (openTasks.length > 0) reasons.push("open_tasks");

    if (String(spec.type || "").toUpperCase() === "PRD") {
      const openChildren = this.engine
        .listSpecs({ includeArchived: true })
        .filter((s) => s.parent_prd === cleanFlow && !isClosedState(s.state));
      if (openChildren.length > 0) reasons.push("open_child_specs");
    }

    const graph = BundleGraph.load(this.engine.bundleDir, { workspaceRoot: this.engine.effectiveRoot });
    const graphFindings = BundleGraphLinter.lint(graph);
    const headSha = this.git.isGitRepo()
      ? this.git.revParseVerify("HEAD", { short: 7 }).value || spec.last_reviewed_commit || null
      : spec.last_reviewed_commit || null;
    const at = new Date().toISOString();

    if (reasons.length > 0) {
      return {
        ok: false,
        flow_id: cleanFlow,
        dry_run: !apply,
        reasons,
        open_tasks: openTasks.map((t) => t.id),
        graph: graphFindings,
        message: `${openTasks.length} open task(s) or child specs block closeout.`,
      };
    }

    const chapterSpecs = liveChapters
      .map((c) => ({ chapter: c, absPath: path.join(spec.spec_dir, "chapters", c.chapter_id, "spec.md") }))
      .filter(({ absPath }) => fs.existsSync(absPath));
    const updatedFiles = [];
    let removedSpecDir = false;
    if (apply) {
      for (const { absPath } of chapterSpecs) {
        if (this.#rewriteFrontmatter(absPath, () => ({ state: "completed" }))) {
          updatedFiles.push(toPosixRelative(this.engine.effectiveRoot, absPath));
        }
      }
      const rootChanged = this.#rewriteFrontmatter(spec.spec_path, (doc) => ({
        state: "completed",
        status: "stable",
        last_reviewed_commit: headSha,
        verified: [...SpecCloseout.#priorVerifications(doc), { by, at }],
      }));
      if (rootChanged) updatedFiles.push(spec.rel_path);
      const synced = this.engine.syncChecklists({ flowId: cleanFlow });
      updatedFiles.push(...synced.updated_files);
      this.#prependArchiveLog(cleanFlow, spec.title, headSha);
      updatedFiles.push(toPosixRelative(this.engine.effectiveRoot, path.join(this.engine.bundleDir, "log.md")));

      if (!keep && spec.spec_dir && fs.existsSync(spec.spec_dir)) {
        fs.rmSync(spec.spec_dir, { recursive: true, force: true });
        removedSpecDir = true;
      }
      const specsDir = path.join(this.engine.bundleDir, "specs");
      if (AgentsBranchSync.rebuildSpecsIndex(specsDir, { dryRun: false })) {
        updatedFiles.push(toPosixRelative(this.engine.effectiveRoot, path.join(specsDir, "index.md")));
      }
    }

    return {
      ok: true,
      flow_id: cleanFlow,
      dry_run: !apply,
      verified: { by, at },
      last_reviewed_commit: headSha,
      graph: graphFindings,
      chapters_completed: chapterSpecs.map(({ chapter }) => chapter.chapter_id),
      updated_files: [...new Set(updatedFiles)],
      removed_spec_dir: removedSpecDir,
      spec_sha256: spec.spec_path && fs.existsSync(spec.spec_path) ? sha256Hex(readTextSafe(spec.spec_path) || "") : null,
    };
  }

  /**
   * Existing `verified` entries, or the legacy `verified_by` / `verified_at` pair as one entry.
   *
   * @param {FrontmatterDocument} doc
   * @returns {Array<Record<string, any>>}
   */
  static #priorVerifications(doc) {
    const listed = Array.isArray(doc.data.verified)
      ? doc.data.verified.filter((ev) => ev && typeof ev === "object" && !Array.isArray(ev))
      : [];
    if (listed.length > 0) return listed;
    const legacyBy = doc.text("verified_by");
    const legacyAt = doc.text("verified_at");
    return legacyBy && legacyAt ? [{ by: legacyBy, at: legacyAt }] : [];
  }

  /**
   * Apply frontmatter `updates(doc)` and drop legacy `verified_by` / `verified_at` keys.
   *
   * @param {string} absPath
   * @param {(doc: FrontmatterDocument) => Record<string, any>} updates
   * @returns {boolean} `true` when the file changed
   */
  #rewriteFrontmatter(absPath, updates) {
    const raw = readTextSafe(absPath) || "";
    const next = dropFrontmatterKeys(
      FrontmatterCodec.updateKeys(raw, updates(FrontmatterDocument.parse(raw))),
      LEGACY_VERIFIED_KEYS,
    );
    if (next === raw) return false;
    writeTextAtomic(absPath, next);
    return true;
  }


  #prependArchiveLog(flowId, title, headSha) {
    const logPath = path.join(this.engine.bundleDir, "log.md");
    const dateStr = new Date().toISOString().slice(0, 10);
    const dateHeading = `## ${dateStr}`;
    const entry = `- **archive**: \`${flowId}\` — ${title} (verified at \`${headSha}\`)`;
    const raw = readTextSafe(logPath);
    if (raw && raw.includes(entry)) return;
    if (!raw || !raw.trim()) {
      writeTextAtomic(logPath, `# Bundle Log\n\n${dateHeading}\n\n${entry}\n`);
      return;
    }
    const normalized = raw.replace(/\r\n/g, "\n");
    const lines = normalized.split("\n");
    // Strip any accidental frontmatter per OKF v0.3 §9 (E006).
    let startIdx = 0;
    if (lines[0] === "---") {
      const closeIdx = lines.indexOf("---", 1);
      if (closeIdx !== -1) startIdx = closeIdx + 1;
    }
    const cleanLines = lines.slice(startIdx);
    const existingDateIdx = cleanLines.findIndex((line) => line.trim() === dateHeading);
    if (existingDateIdx !== -1) {
      let insertAt = existingDateIdx + 1;
      while (insertAt < cleanLines.length && cleanLines[insertAt].trim() === "") insertAt += 1;
      cleanLines.splice(insertAt, 0, entry);
      writeTextAtomic(logPath, `${cleanLines.join("\n").trimEnd()}\n`);
      return;
    }
    const h1Idx = cleanLines.findIndex((line) => /^#\s+/.test(line.trim()));
    if (h1Idx === -1) {
      const rest = cleanLines.join("\n").trim();
      writeTextAtomic(logPath, `# Bundle Log\n\n${dateHeading}\n\n${entry}${rest ? `\n\n${rest}` : ""}\n`);
      return;
    }
    const before = cleanLines.slice(0, h1Idx + 1).join("\n");
    const afterLines = cleanLines.slice(h1Idx + 1);
    while (afterLines.length > 0 && afterLines[0].trim() === "") afterLines.shift();
    const after = afterLines.join("\n").trimEnd();
    const next = after
      ? `${before}\n\n${dateHeading}\n\n${entry}\n\n${after}\n`
      : `${before}\n\n${dateHeading}\n\n${entry}\n`;
    writeTextAtomic(logPath, next);
  }
}
