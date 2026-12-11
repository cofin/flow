/**
 * @fileoverview Workspace OKF v0.3 bundle auditor, non-destructive brownfield migrator,
 * and over-split chapter compactor (`WorkspaceBundleMigrator`).
 */

import fs from "node:fs";
import path from "node:path";

import {
  extractH1,
  FrontmatterCodec,
  FrontmatterDocument,
  hasBodyHorizontalRule,
  parseFrontmatter,
  scanRelativeLinks,
  stripBodyHorizontalRules,
  stripDocumentHorizontalRules,
} from "../core/frontmatter.mjs";
import { isClosedState, readTextSafe, toPosixRelative, walkFiles, writeTextAtomic } from "../core/fs-io.mjs";
import { DEFAULT_FEEDBACK_STORE_DIR, DEFAULT_SPEC_BRANCH, discoverSpecRoots, readSetupConfig } from "../core/worktree.mjs";
import { FRONTMATTER_FREE_NAMES, migrateOkfBundle, OKF_VERSION, validateOkfBundle } from "../knowledge/okf-v03.mjs";
import { AgentsBranchSync } from "./git-spec-branch.mjs";
import { SpecEngine } from "./spec-engine.mjs";
import { auditFastChapterCheck, DEFAULT_SLOW_CHECK_TARGETS } from "./chapter-check.mjs";

/**
 * `"outdated"` when `declared` is an OKF version older than {@link OKF_VERSION}, `"missing"` when blank,
 * `"current"` when equal, and `"other"` for newer or unparseable values.
 *
 * @param {unknown} declared
 * @returns {"current" | "missing" | "outdated" | "other"}
 */
function okfVersionStatus(declared) {
  const raw = String(declared ?? "").trim();
  if (!raw) return "missing";
  if (raw === OKF_VERSION) return "current";
  const parse = (v) => (/^\d+(\.\d+)*$/.test(v) ? v.split(".").map(Number) : null);
  const have = parse(raw);
  const want = parse(OKF_VERSION);
  if (!have || !want) return "other";
  for (let i = 0; i < Math.max(have.length, want.length); i += 1) {
    const diff = (have[i] ?? 0) - (want[i] ?? 0);
    if (diff !== 0) return diff < 0 ? "outdated" : "other";
  }
  return "current";
}

/**
 * `okf_version_outdated` audit issue for the file at `issuePath`.
 *
 * @param {string} issuePath
 * @param {string} declared
 */
function outdatedIssue(issuePath, declared) {
  return {
    code: "okf_version_outdated",
    severity: "warning",
    path: issuePath,
    message: `${issuePath} declares okf_version ${declared}; Flow writes OKF ${OKF_VERSION}. Run flow okf migrate (flow setup apply runs it).`,
    suggestion: "flow okf migrate",
    auto_fixable: true,
  };
}

/**
 * Validator totals, per-code counts, and the five most frequent codes for `flow setup audit`.
 *
 * @param {ReturnType<typeof validateOkfBundle>} report
 */
function summarizeOkfValidation(report) {
  /** @type {Map<string, { code: string, level: string, count: number }>} */
  const byCode = new Map();
  for (const f of report.findings) {
    const entry = byCode.get(f.code) || { code: f.code, level: f.level, count: 0 };
    entry.count += 1;
    byCode.set(f.code, entry);
  }
  const ranked = [...byCode.values()].sort((a, b) => b.count - a.count || a.code.localeCompare(b.code));
  return {
    okf_version: report.okf_version,
    files_checked: report.files_checked,
    errors: report.errors,
    warnings: report.warnings,
    info: report.info,
    by_code: Object.fromEntries(ranked.map((e) => [e.code, e.count])),
    top_codes: ranked.slice(0, 5),
  };
}

/**
 * Audits `.agents/` setup, migrates legacy spec layouts, strips stray frontmatter/HRs,
 * and compacts over-split multi-chapter specs while keeping completed states and dependencies.
 */
export class WorkspaceBundleMigrator {
  static DEPRECATED_PATHS = Object.freeze([
    { path: ".beads", code: "deprecated_artifact", suggestion: "delete" },
    { path: ".agents/beads.json", code: "deprecated_artifact", suggestion: "delete" },
    { path: ".agents/transactions", code: "deprecated_artifact", suggestion: "delete" },
    { path: ".agents/skills/flow-memory-keeper", code: "deprecated_artifact", suggestion: "delete" },
    { path: ".agents/index.md", code: "deprecated_artifact", suggestion: "fold into .agents/bundles/index.md, then delete" },
    { path: ".agents/workflow.md", code: "deprecated_artifact", suggestion: "fold into .agents/bundles/knowledge/workflow.md, then delete" },
    { path: ".agents/config.json", code: "deprecated_artifact", suggestion: "delete; .agents/setup-state.json holds bundle_root" },
    { path: ".agents/migration-inventory.json", code: "deprecated_artifact", suggestion: "delete" },
    { path: ".agents/bundles/flows.md", code: "deprecated_artifact", suggestion: "delete; specs/index.md lists flows" },
    { path: ".agents/bundles/plans", code: "nonstandard_layout", suggestion: "move live plans to specs/ or research/, then delete" },
    { path: ".agents/bundles/archive", code: "nonstandard_layout", suggestion: "fold durable facts into knowledge/, then delete" },
  ]);

  static LEGACY_SETUP_KEYS = Object.freeze(["bundles_directory", "beads_enabled", "beads_backend"]);

  /** Documented setup-state defaults (`skills/flow/references/setup.md`), as `[dotted key, value]`. */
  static SETUP_DEFAULTS = Object.freeze([
    ["stop_check", "enforce"],
    ["workflow_preferences.model_routing", "auto"],
    ["workflow_preferences.sha_tracking", "strict"],
    ["workflow_preferences.spec_branch", DEFAULT_SPEC_BRANCH],
  ]);

  static #legacySetupKeys(setup) {
    const keys = WorkspaceBundleMigrator.LEGACY_SETUP_KEYS.filter((k) => k in setup);
    if (setup.workflow_preferences?.task_summary_storage === "git_notes") keys.push("workflow_preferences.task_summary_storage");
    return keys;
  }

  static #missingSetupDefaults(setup) {
    return WorkspaceBundleMigrator.SETUP_DEFAULTS.map(([key]) => key).filter((key) => {
      const [head, leaf] = key.split(".");
      const holder = leaf ? setup[head] : setup;
      return !holder || typeof holder !== "object" || (holder[leaf || head] ?? "") === "";
    });
  }

  constructor(workspacePath, { env = process.env } = {}) {
    this.workspace = path.resolve(workspacePath);
    this.env = env;
    this.setup = readSetupConfig(this.workspace);
    this.effectiveRoot = this.setup.effective_root;
  }

  audit() {
    const setupFile = path.join(this.effectiveRoot, ".agents", "setup-state.json");
    const setupExists = fs.existsSync(setupFile);
    let rawSetup = null;
    /** @type {Array<{ code: string, detail?: string }>} */
    const setupIssues = [];
    if (!setupExists) {
      setupIssues.push({ code: "missing_setup_state" });
    } else {
      try {
        rawSetup = JSON.parse(fs.readFileSync(setupFile, "utf8"));
        if (!rawSetup || typeof rawSetup !== "object" || Array.isArray(rawSetup)) {
          setupIssues.push({ code: "invalid_setup_state_json" });
          rawSetup = null;
        }
      } catch {
        setupIssues.push({ code: "invalid_setup_state_json" });
      }
    }
    if (rawSetup) {
      if (String(rawSetup.bundle_root || "").trim() !== ".agents/bundles") setupIssues.push({ code: "nonstandard_bundle_root" });
      const setupVersion = okfVersionStatus(rawSetup.okf_version);
      if (setupVersion === "outdated") setupIssues.push({ code: "okf_version_outdated", detail: String(rawSetup.okf_version) });
      else if (setupVersion !== "current") setupIssues.push({ code: "missing_okf_version" });
      if (!rawSetup.workflow_preferences || typeof rawSetup.workflow_preferences !== "object") {
        setupIssues.push({ code: "missing_workflow_preferences" });
      }
      const legacyKeys = WorkspaceBundleMigrator.#legacySetupKeys(rawSetup);
      if (legacyKeys.length > 0) setupIssues.push({ code: "legacy_setup_keys", detail: legacyKeys.join(", ") });
      const missingDefaults = WorkspaceBundleMigrator.#missingSetupDefaults(rawSetup);
      if (missingDefaults.length > 0) setupIssues.push({ code: "missing_setup_defaults", detail: missingDefaults.join(", ") });
    }

    const bundleDir = path.join(this.effectiveRoot, ".agents", "bundles");
    const rootIndexPath = path.join(bundleDir, "index.md");
    const missingBundleIndex = !fs.existsSync(rootIndexPath);
    let rootIndexVersion = "current";
    let rootIndexDeclared = "";
    if (!missingBundleIndex) {
      const idxDoc = FrontmatterDocument.parse(fs.readFileSync(rootIndexPath, "utf8"));
      rootIndexDeclared = idxDoc.hasFrontmatter ? idxDoc.text("okf_version") : "";
      rootIndexVersion = okfVersionStatus(rootIndexDeclared);
    }

    const legacySpecRoots = [];
    for (const cand of discoverSpecRoots(this.effectiveRoot)) {
      if (cand.canonical || !fs.existsSync(cand.root) || !fs.statSync(cand.root).isDirectory()) continue;
      const specIds = WorkspaceBundleMigrator.#specDirsIn(cand.root).map((d) => d.name);
      if (specIds.length > 0) legacySpecRoots.push({ rel: cand.rel, kind: cand.kind, spec_ids: specIds });
    }

    const engine = new SpecEngine({ workspacePath: this.effectiveRoot, env: this.env });
    const allSpecs = engine.listSpecs({ includeArchived: true });
    const fragmentedSpecs = WorkspaceBundleMigrator.#findFragmentedSpecs(allSpecs);
    const skippedSpecDirs = engine.skippedSpecDirs();

    const nestedIndexFrontmatter = [];
    const bodyHrFiles = [];
    const unindexedDocs = [];
    const brokenLinks = [];
    const researchDocs = [];
    const checkLinks = (file, rel, body) => {
      for (const link of scanRelativeLinks(body)) {
        let target = link.target;
        try {
          target = decodeURI(target);
        } catch {
          // Keep the raw target when it is not valid URI encoding.
        }
        if (!fs.existsSync(path.resolve(path.dirname(file), target))) brokenLinks.push({ path: rel, target: link.target });
      }
    };
    const rootIndexText = !missingBundleIndex ? fs.readFileSync(rootIndexPath, "utf8") : "";

    if (fs.existsSync(bundleDir) && fs.statSync(bundleDir).isDirectory()) {
      for (const file of walkFiles(bundleDir, { extensions: [".md"] })) {
        const rel = toPosixRelative(this.effectiveRoot, file);
        const name = path.basename(file);
        const content = fs.readFileSync(file, "utf8");
        const doc = FrontmatterDocument.parse(content);
        if (file !== rootIndexPath && FRONTMATTER_FREE_NAMES.has(name) && doc.hasFrontmatter) {
          nestedIndexFrontmatter.push(rel);
        }
        if (hasBodyHorizontalRule(doc.hasFrontmatter ? doc.body : content)) {
          bodyHrFiles.push(rel);
        }
        if (name === "index.md") checkLinks(file, rel, doc.body);
        const subRel = toPosixRelative(bundleDir, file);
        const topDir = subRel.split("/")[0];
        if (["knowledge", "product", "research"].includes(topDir) && !FRONTMATTER_FREE_NAMES.has(name)) {
          if (!rootIndexText.includes(subRel)) unindexedDocs.push(subRel);
        }
        if (topDir === "research" && name !== "index.md") researchDocs.push(subRel);
      }
    }
    const skillsIndex = path.join(this.effectiveRoot, ".agents", "skills", "index.md");
    if (fs.existsSync(skillsIndex)) {
      checkLinks(skillsIndex, toPosixRelative(this.effectiveRoot, skillsIndex), FrontmatterDocument.parse(fs.readFileSync(skillsIndex, "utf8")).body);
    }

    const researchToPromote = [];
    for (const spec of allSpecs.filter((s) => !isClosedState(s.state))) {
      const specText = walkFiles(spec.spec_dir, { extensions: [".md"] })
        .map((f) => fs.readFileSync(f, "utf8"))
        .join("\n");
      for (const docRel of researchDocs) {
        const ownCopy = path.join(spec.spec_dir, "research", path.basename(docRel));
        if (specText.includes(docRel) && !fs.existsSync(ownCopy)) {
          researchToPromote.push({ path: `.agents/bundles/${docRel}`, flow_id: spec.flow_id });
        }
      }
    }

    const deprecatedEntries = WorkspaceBundleMigrator.DEPRECATED_PATHS.filter((d) =>
      fs.existsSync(path.join(this.effectiveRoot, d.path)),
    );
    const deprecatedArtifacts = deprecatedEntries.map((d) => d.path);

    let okfValidation = null;
    if (fs.existsSync(bundleDir) && fs.statSync(bundleDir).isDirectory()) {
      try {
        okfValidation = summarizeOkfValidation(validateOkfBundle(bundleDir, { workspaceRoot: this.effectiveRoot }));
      } catch (err) {
        okfValidation = { error: err instanceof Error ? err.message : String(err) };
      }
    }

    const workflowPath = path.join(bundleDir, "knowledge", "workflow.md");
    const workflowRel = toPosixRelative(this.effectiveRoot, workflowPath);
    const prefs = this.setup.workflow_preferences || {};
    const fastCheck = fs.existsSync(workflowPath)
      ? auditFastChapterCheck(readTextSafe(workflowPath) || "", {
          cwd: this.workspace,
          slowTargets: Array.isArray(prefs.slow_check_targets) ? prefs.slow_check_targets.map(String) : [...DEFAULT_SLOW_CHECK_TARGETS],
        })
      : null;

    const issues = [];
    for (const { code, detail } of setupIssues) {
      if (code === "okf_version_outdated") {
        issues.push(outdatedIssue(".agents/setup-state.json", detail));
        continue;
      }
      issues.push({
        code,
        severity: "warning",
        path: ".agents/setup-state.json",
        message: `Setup state alignment needed (${code}${detail ? `: ${detail}` : ""}).`,
        auto_fixable: true,
      });
    }
    if (rootIndexVersion === "outdated") {
      issues.push(outdatedIssue(".agents/bundles/index.md", rootIndexDeclared));
    } else if (missingBundleIndex || rootIndexVersion !== "current") {
      issues.push({
        code: missingBundleIndex ? "missing_bundle_index" : "bundle_index_okf_version",
        severity: missingBundleIndex ? "error" : "warning",
        path: ".agents/bundles/index.md",
        message: missingBundleIndex ? "Missing .agents/bundles/index.md." : `Root index.md should declare okf_version: "${OKF_VERSION}".`,
        auto_fixable: true,
      });
    }
    for (const leg of legacySpecRoots) {
      issues.push({
        code: "legacy_spec_root",
        severity: "warning",
        path: leg.rel,
        message: `${leg.spec_ids.length} spec(s) stored in legacy layout '${leg.rel}'.`,
        auto_fixable: true,
      });
    }
    for (const idxRel of nestedIndexFrontmatter) {
      issues.push({
        code: "nested_index_frontmatter",
        severity: "error",
        path: idxRel,
        message: `Nested bundle file '${idxRel}' must not contain YAML frontmatter.`,
        auto_fixable: true,
      });
    }
    for (const hrRel of bodyHrFiles) {
      issues.push({
        code: "body_horizontal_rule",
        severity: "warning",
        path: hrRel,
        message: `Bundle document '${hrRel}' contains standalone Markdown --- separators.`,
        auto_fixable: true,
      });
    }
    for (const dep of deprecatedEntries) {
      issues.push({
        code: dep.code,
        severity: "warning",
        path: dep.path,
        message: `Legacy Flow layout path '${dep.path}' present; ${dep.suggestion}.`,
        suggestion: dep.suggestion,
        auto_fixable: false,
      });
    }
    for (const link of brokenLinks) {
      issues.push({
        code: "broken_link",
        severity: "error",
        path: link.path,
        message: `Link target '${link.target}' in '${link.path}' does not exist.`,
        auto_fixable: false,
      });
    }
    for (const skipped of skippedSpecDirs) {
      issues.push({
        code: skipped.reason === "prd_only" ? "prd_only_spec" : "unrecognized_spec_dir",
        severity: "warning",
        path: skipped.rel_path,
        message:
          skipped.reason === "prd_only"
            ? `Spec directory '${skipped.rel_path}' has prd.md but no spec.md; run flow setup apply --migrate-specs.`
            : `Spec directory '${skipped.rel_path}' has no spec.md; sync and status skip it.`,
        auto_fixable: skipped.reason === "prd_only",
      });
    }
    for (const item of researchToPromote) {
      issues.push({
        code: "research_needs_promotion",
        severity: "warning",
        path: item.path,
        message: `Research '${item.path}' is cited by open spec '${item.flow_id}'; move it to specs/${item.flow_id}/research/.`,
        auto_fixable: false,
      });
    }
    for (const docRel of unindexedDocs) {
      issues.push({
        code: "unindexed_bundle_doc",
        severity: "warning",
        path: `.agents/bundles/${docRel}`,
        message: `Document '${docRel}' is missing from .agents/bundles/index.md.`,
        auto_fixable: true,
      });
    }
    for (const frag of fragmentedSpecs) {
      issues.push({
        code: "fragmented_spec",
        severity: "warning",
        path: frag.spec_path,
        message: `Spec '${frag.flow_id}' splits small open work across ${frag.total_chapters} chapters and can be compacted.`,
        auto_fixable: true,
      });
    }
    for (const item of fastCheck?.slow || []) {
      const suggestion = `replace it with a scoped check (lint on touched files, one crate or package, targeted tests), or drop '${item.pattern}' from workflow_preferences.slow_check_targets`;
      issues.push({
        code: "fast_check_slow_target",
        severity: "warning",
        path: workflowRel,
        message: `Fast Chapter Check runs slow target '${item.target}' (${item.command}); ${suggestion}.`,
        suggestion,
        auto_fixable: false,
      });
    }
    for (const item of fastCheck?.make.unresolved || []) {
      issues.push({
        code: "make_target_unresolved",
        severity: "warning",
        path: workflowRel,
        message: `'make ${item.target}' (${item.command}) does not resolve: ${item.detail}`,
        auto_fixable: false,
      });
    }

    const needsMigration =
      setupIssues.length > 0 ||
      missingBundleIndex ||
      rootIndexVersion !== "current" ||
      legacySpecRoots.length > 0 ||
      nestedIndexFrontmatter.length > 0 ||
      bodyHrFiles.length > 0 ||
      fragmentedSpecs.length > 0 ||
      skippedSpecDirs.some((d) => d.reason === "prd_only");

    return {
      workspace: this.workspace,
      effective_root: this.effectiveRoot,
      initialized: fs.existsSync(path.join(this.effectiveRoot, ".agents")),
      bundle_initialized: fs.existsSync(bundleDir),
      bundle_root: ".agents/bundles",
      ignore_policy: this.setup.ignore_policy,
      needs_migration: needsMigration,
      issues,
      legacy_spec_roots: legacySpecRoots,
      fragmented_specs: fragmentedSpecs,
      nested_index_frontmatter: nestedIndexFrontmatter,
      body_hr_files: bodyHrFiles,
      deprecated_artifacts: deprecatedArtifacts,
      unindexed_docs: unindexedDocs,
      broken_links: brokenLinks,
      skipped_spec_dirs: skippedSpecDirs,
      research_to_promote: researchToPromote,
      okf_validation: okfValidation,
      fast_check: fastCheck,
    };
  }

  apply({ migrateSpecs = false, compactSpecs = false, policy = null, dryRun = false } = {}) {
    const updatedFiles = [];
    const actions = [];
    const migratedSpecs = [];
    const compactedSpecs = [];
    const bundleDir = path.join(this.effectiveRoot, ".agents", "bundles");
    const canonicalSpecsDir = path.join(bundleDir, "specs");

    if (!dryRun) {
      for (const dir of [
        path.join(this.effectiveRoot, ".agents"),
        bundleDir,
        path.join(bundleDir, "knowledge"),
        path.join(bundleDir, "product"),
        path.join(bundleDir, "research"),
        canonicalSpecsDir,
      ]) {
        if (!fs.existsSync(dir)) fs.mkdirSync(dir, { recursive: true });
      }
    }

    const setupFile = path.join(this.effectiveRoot, ".agents", "setup-state.json");
    let existingSetup = {};
    if (fs.existsSync(setupFile)) {
      try {
        const parsed = JSON.parse(fs.readFileSync(setupFile, "utf8"));
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) existingSetup = parsed;
      } catch {
        existingSetup = {};
      }
    }
    const prevPrefs =
      existingSetup.workflow_preferences && typeof existingSetup.workflow_preferences === "object"
        ? existingSetup.workflow_preferences
        : {};
    const isPlugin = fs.existsSync(path.join(this.effectiveRoot, "plugin.json"));
    const requestedPolicy = policy === "shared" || policy === "local-only" ? policy : prevPrefs.ignore_policy || this.setup.ignore_policy;
    const nextPolicy = isPlugin ? "local-only" : requestedPolicy;
    const keptSetup = { ...existingSetup };
    for (const key of WorkspaceBundleMigrator.LEGACY_SETUP_KEYS) delete keptSetup[key];
    const keptPrefs = { ...prevPrefs };
    if (keptPrefs.task_summary_storage === "git_notes") delete keptPrefs.task_summary_storage;
    const nextSetup = {
      ...keptSetup,
      setup_status: "complete",
      last_successful_step: "complete",
      schema_version: "0.3",
      okf_version: OKF_VERSION,
      root_directory: ".agents",
      bundle_root: ".agents/bundles",
      workflow_preferences: {
        ...keptPrefs,
        ignore_policy: nextPolicy,
        feedback_store_dir: keptPrefs.feedback_store_dir || DEFAULT_FEEDBACK_STORE_DIR,
      },
    };
    for (const [key, value] of WorkspaceBundleMigrator.SETUP_DEFAULTS) {
      const [head, leaf] = key.split(".");
      const holder = leaf ? nextSetup[head] : nextSetup;
      if ((holder[leaf || head] ?? "") === "") holder[leaf || head] = value;
    }
    const nextSetupText = `${JSON.stringify(nextSetup, null, 2)}\n`;
    const curSetupText = fs.existsSync(setupFile) ? fs.readFileSync(setupFile, "utf8") : "";
    if (curSetupText !== nextSetupText) {
      if (!dryRun) writeTextAtomic(setupFile, nextSetupText);
      updatedFiles.push(".agents/setup-state.json");
      actions.push("normalized_setup_state");
    }

    if (migrateSpecs) {
      for (const leg of discoverSpecRoots(this.effectiveRoot).filter((c) => !c.canonical)) {
        if (!fs.existsSync(leg.root) || !fs.statSync(leg.root).isDirectory()) continue;
        for (const entry of WorkspaceBundleMigrator.#specDirsIn(leg.root)) {
          const srcDir = path.join(leg.root, entry.name);
          const dstDir = path.join(canonicalSpecsDir, entry.name);
          if (!fs.existsSync(path.join(dstDir, "spec.md")) && !fs.existsSync(path.join(dstDir, "prd.md"))) {
            if (!dryRun) {
              fs.mkdirSync(path.dirname(dstDir), { recursive: true });
              fs.cpSync(srcDir, dstDir, { recursive: true, force: true });
              if (leg.kind !== "legacy_root_specs") fs.rmSync(srcDir, { recursive: true, force: true });
            }
            migratedSpecs.push(entry.name);
            updatedFiles.push(`.agents/bundles/specs/${entry.name}/spec.md`);
            actions.push(`moved_spec:${entry.name}`);
          }
        }
      }
      for (const entry of WorkspaceBundleMigrator.#specDirsIn(canonicalSpecsDir)) {
        const dir = path.join(canonicalSpecsDir, entry.name);
        if (fs.existsSync(path.join(dir, "spec.md"))) continue;
        if (!dryRun) fs.renameSync(path.join(dir, "prd.md"), path.join(dir, "spec.md"));
        if (!migratedSpecs.includes(entry.name)) migratedSpecs.push(entry.name);
        const rel = `.agents/bundles/specs/${entry.name}/spec.md`;
        if (!updatedFiles.includes(rel)) updatedFiles.push(rel);
        actions.push(`renamed_prd:${entry.name}`);
      }
    }

    const rootIndexPath = path.join(bundleDir, "index.md");
    const bundleName = path.basename(this.effectiveRoot);
    /** Title and description for a root index that lacks them. */
    const indexDefaults = (/** @type {FrontmatterDocument} */ doc) => {
      /** @type {Record<string, string>} */
      const patch = {};
      if (!doc.text("title")) patch.title = extractH1(doc.body) || `${bundleName} Bundle`;
      if (!doc.text("description")) patch.description = `Open Knowledge Format v0.3 bundle for ${bundleName}.`;
      return patch;
    };
    let okfMigrated = false;
    if (fs.existsSync(rootIndexPath)) {
      const idxDoc = FrontmatterDocument.parse(fs.readFileSync(rootIndexPath, "utf8"));
      const status = okfVersionStatus(idxDoc.hasFrontmatter ? idxDoc.text("okf_version") : "");
      if (status === "outdated" || status === "missing") {
        const defaults = indexDefaults(idxDoc);
        const migrated = migrateOkfBundle(bundleDir, { dryRun, workspaceRoot: this.effectiveRoot });
        okfMigrated = true;
        if (!dryRun && Object.keys(defaults).length > 0) {
          const cur = fs.readFileSync(rootIndexPath, "utf8");
          const next = FrontmatterCodec.updateKeys(cur, defaults);
          if (next !== cur) writeTextAtomic(rootIndexPath, next);
        }
        for (const rel of migrated.updated_files) {
          const full = `.agents/bundles/${rel}`;
          if (!updatedFiles.includes(full)) updatedFiles.push(full);
        }
        actions.push("okf_migrated");
      }
    }
    if (fs.existsSync(bundleDir)) {
      for (const file of walkFiles(bundleDir, { extensions: [".md"] })) {
        const orig = fs.readFileSync(file, "utf8");
        let next = orig;
        if (file !== rootIndexPath && FRONTMATTER_FREE_NAMES.has(path.basename(file))) {
          const parsed = parseFrontmatter(next);
          if (parsed.hasFrontmatter && parsed.state !== "unclosed") next = parsed.body.replace(/^\r?\n+/, "");
          if (hasBodyHorizontalRule(next)) next = stripBodyHorizontalRules(next);
        } else {
          next = stripDocumentHorizontalRules(next);
        }
        if (next !== orig) {
          if (!dryRun) writeTextAtomic(file, next);
          const rel = toPosixRelative(this.effectiveRoot, file);
          if (!updatedFiles.includes(rel)) updatedFiles.push(rel);
          actions.push(`cleaned_markdown:${rel}`);
        }
      }
    }

    if (!fs.existsSync(rootIndexPath)) {
      const lines = [
        "---",
        `okf_version: "${OKF_VERSION}"`,
        `title: "${bundleName} Bundle"`,
        `description: "Open Knowledge Format v0.3 bundle for ${bundleName}."`,
        `bundle: ${bundleName}`,
        "---",
        "",
        `# ${bundleName} Bundle`,
        "",
      ];
      if (!dryRun) writeTextAtomic(rootIndexPath, lines.join("\n"));
      updatedFiles.push(".agents/bundles/index.md");
      actions.push("created_bundle_index");
    } else if (!okfMigrated) {
      // Preserve existing root index.md frontmatter per OKF v0.3 §8.1 while upgrading okf_version -> "0.3"
      const curRoot = fs.readFileSync(rootIndexPath, "utf8");
      const idxDoc = FrontmatterDocument.parse(curRoot);
      if (!idxDoc.hasFrontmatter || idxDoc.text("okf_version") !== OKF_VERSION) {
        const patch = { okf_version: OKF_VERSION, ...indexDefaults(idxDoc) };
        const nextRoot = FrontmatterCodec.updateKeys(curRoot, patch);
        if (nextRoot !== curRoot) {
          if (!dryRun) writeTextAtomic(rootIndexPath, nextRoot);
          if (!updatedFiles.includes(".agents/bundles/index.md")) updatedFiles.push(".agents/bundles/index.md");
          actions.push("upgraded_bundle_index_v03");
        }
      }
    }

    if (compactSpecs && fs.existsSync(canonicalSpecsDir)) {
      const engine = new SpecEngine({ workspacePath: this.effectiveRoot, env: this.env });
      for (const frag of WorkspaceBundleMigrator.#findFragmentedSpecs(engine.listSpecs({ includeArchived: true }))) {
        const comp = this.compactSpec(frag.flow_id, { dryRun });
        if (comp.compacted) {
          compactedSpecs.push(frag.flow_id);
          for (const f of comp.updated_files) {
            if (!updatedFiles.includes(f)) updatedFiles.push(f);
          }
          actions.push(`compacted_spec:${frag.flow_id}`);
        }
      }
    }

    if (fs.existsSync(canonicalSpecsDir) && AgentsBranchSync.rebuildSpecsIndex(canonicalSpecsDir, { dryRun })) {
      if (!updatedFiles.includes(".agents/bundles/specs/index.md")) {
        updatedFiles.push(".agents/bundles/specs/index.md");
      }
      actions.push("synced_specs_index");
    }

    return {
      ok: true,
      dry_run: Boolean(dryRun),
      ignore_policy: nextPolicy,
      updated_files: updatedFiles,
      migrated_specs: migratedSpecs,
      compacted_specs: compactedSpecs,
      actions,
    };
  }

  compactSpec(flowId, { dryRun = false } = {}) {
    const engine = new SpecEngine({ workspacePath: this.effectiveRoot, env: this.env });
    const { spec } = engine.status(flowId);
    if (!spec.has_chapters || (spec.chapters || []).length < 2) {
      return { ok: true, flow_id: flowId, compacted: false, updated_files: [] };
    }
    const eligibleChapters = (spec.chapters || []).filter(
      (c) => !isClosedState(c.state) && c.planning_status !== "empirical_dependent",
    );
    if (eligibleChapters.length < 2) {
      return { ok: true, flow_id: flowId, compacted: false, updated_files: [] };
    }

    const updatedFiles = [];
    const targetChapter = eligibleChapters[0];
    const targetTasksDir = path.join(spec.spec_dir, "chapters", targetChapter.chapter_id, "tasks");
    if (!dryRun) fs.mkdirSync(targetTasksDir, { recursive: true });

    const allEligibleTasks = eligibleChapters.flatMap((c) => c.tasks || []);
    const renameMap = new Map();
    let nextIdx = 1;
    for (const t of allEligibleTasks) {
      const newShort = `t${String(nextIdx).padStart(2, "0")}`;
      nextIdx += 1;
      const newId = `${spec.flow_id}:${targetChapter.chapter_id.split("-")[0]}:${newShort}`;
      renameMap.set(t.id, newId);
    }

    for (let i = 0; i < allEligibleTasks.length; i += 1) {
      const task = allEligibleTasks[i];
      const newId = renameMap.get(task.id);
      const newShort = newId.split(":").pop();
      const slugBase = String(task.filename || `${newShort}.md`).replace(/^[a-z0-9]+-/, "");
      const newPath = path.join(targetTasksDir, `${newShort}-${slugBase}`);
      const nextDeps = (task.depends_on || []).map((dep) => renameMap.get(dep) || dep);
      if (!dryRun && task.abs_path && fs.existsSync(task.abs_path)) {
        const nextText = FrontmatterCodec.updateKeys(fs.readFileSync(task.abs_path, "utf8"), {
          id: newId,
          chapter_id: targetChapter.chapter_id,
          depends_on: nextDeps,
        });
        writeTextAtomic(newPath, nextText);
        if (path.resolve(newPath) !== path.resolve(task.abs_path)) fs.rmSync(task.abs_path, { force: true });
      }
      updatedFiles.push(toPosixRelative(this.effectiveRoot, newPath));
    }

    const removedChapters = new Set(eligibleChapters.slice(1).map((c) => c.chapter_id));
    if (!dryRun) {
      for (const remId of removedChapters) {
        fs.rmSync(path.join(spec.spec_dir, "chapters", remId), { recursive: true, force: true });
      }
      const nextChapters = (spec.chapters || []).map((c) => c.chapter_id).filter((id) => !removedChapters.has(id));
      const rootSpecRaw = fs.readFileSync(spec.spec_path, "utf8");
      writeTextAtomic(
        spec.spec_path,
        FrontmatterCodec.updateKeys(rootSpecRaw, { chapters: nextChapters, current_chapter: targetChapter.chapter_id }),
      );
      updatedFiles.push(spec.rel_path);
    }

    return { ok: true, flow_id: flowId, compacted: true, updated_files: updatedFiles };
  }

  /** Spec directories under `root` holding `spec.md` or `prd.md`, sorted by name. */
  static #specDirsIn(root) {
    if (!fs.existsSync(root) || !fs.statSync(root).isDirectory()) return [];
    return fs
      .readdirSync(root, { withFileTypes: true })
      .filter((d) => d.isDirectory() && ["spec.md", "prd.md"].some((f) => fs.existsSync(path.join(root, d.name, f))))
      .sort((a, b) => a.name.localeCompare(b.name));
  }

  static #findFragmentedSpecs(allSpecs) {
    const out = [];
    for (const s of allSpecs || []) {
      if (!s.has_chapters || isClosedState(s.state)) continue;
      const openChapters = (s.chapters || []).filter((c) => !isClosedState(c.state) && c.planning_status !== "empirical_dependent");
      if (openChapters.length >= 3 && openChapters.every((c) => (c.tasks || []).length <= 2)) {
        out.push({ flow_id: s.flow_id, total_chapters: openChapters.length, spec_path: s.rel_path });
      }
    }
    return out;
  }
}
