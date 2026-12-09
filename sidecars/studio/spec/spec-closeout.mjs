/**
 * @fileoverview Spec closeout validation, hygiene and graph checks, provenance stamping,
 * index/log updates, and optional cleanup (`SpecCloseout`).
 */

import fs from "node:fs";
import path from "node:path";

import { FrontmatterCodec } from "../core/frontmatter.mjs";
import { isClosedState, readTextSafe, sha256Hex, toPosixRelative, writeTextAtomic } from "../core/fs-io.mjs";
import { GitRunner } from "../core/git.mjs";
import { BundleGraph, BundleGraphLinter } from "../knowledge/bundle-graph.mjs";
import { AgentsBranchSync } from "./git-spec-branch.mjs";
import { SpecEngine } from "./spec-engine.mjs";

/**
 * Validates spec completion, runs bundle graph checks, stamps `verified_*` metadata,
 * updates `specs/index.md` + `log.md`, and optionally archives/removes the spent spec folder.
 */
export class SpecCloseout {
  constructor(workspacePath, { env = process.env } = {}) {
    this.workspace = path.resolve(workspacePath);
    this.env = env;
    this.engine = new SpecEngine({ workspacePath: this.workspace, env });
    this.git = GitRunner.forWorkspace(this.engine.effectiveRoot, { env });
  }

  run(flowId, { apply = false, keep = true, verifiedBy = null } = {}) {
    const cleanFlow = String(flowId || "").trim();
    if (!cleanFlow || /[\\/]|\.\./.test(cleanFlow)) {
      throw new Error(`Invalid flowId: ${flowId}`);
    }
    const { spec } = this.engine.status(cleanFlow);
    const allTasks = spec.has_chapters ? (spec.chapters || []).flatMap((c) => c.tasks || []) : spec.tasks || [];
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
    // Never spoof human:<git-email> on automated closeout; reserve human: for explicit --verified-by human:<id>.
    const by = verifiedBy ? String(verifiedBy).trim() : "agent:flow-closeout";
    const at = new Date().toISOString();

    if (reasons.length > 0) {
      return {
        ok: false,
        flow_id: cleanFlow,
        reasons,
        open_tasks: openTasks.map((t) => t.id),
        graph: graphFindings,
        message: `${openTasks.length} open task(s) or child specs block closeout.`,
      };
    }

    const updatedFiles = [];
    let removedSpecDir = false;
    if (apply) {
      const rawSpec = readTextSafe(spec.spec_path) || "";
      const next = FrontmatterCodec.updateKeys(rawSpec, {
        state: "completed",
        status: "stable",
        last_reviewed_commit: headSha,
        verified: [{ by, at }],
        verified_by: by,
        verified_at: at,
      });
      if (next !== rawSpec) {
        writeTextAtomic(spec.spec_path, next);
        updatedFiles.push(spec.rel_path);
      }
      this.engine.syncChecklists({ flowId: cleanFlow });
      this.#prependArchiveLog(cleanFlow, spec.title, headSha);
      updatedFiles.push(toPosixRelative(this.engine.effectiveRoot, path.join(this.engine.bundleDir, "log.md")));

      if (!keep && spec.spec_dir && fs.existsSync(spec.spec_dir)) {
        fs.rmSync(spec.spec_dir, { recursive: true, force: true });
        removedSpecDir = true;
      }
      AgentsBranchSync.rebuildSpecsIndex(path.join(this.engine.bundleDir, "specs"), { dryRun: false });
    }

    return {
      ok: true,
      flow_id: cleanFlow,
      verified: { by, at },
      last_reviewed_commit: headSha,
      graph: graphFindings,
      updated_files: [...new Set(updatedFiles)],
      removed_spec_dir: removedSpecDir,
      spec_sha256: spec.spec_path && fs.existsSync(spec.spec_path) ? sha256Hex(readTextSafe(spec.spec_path) || "") : null,
    };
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
