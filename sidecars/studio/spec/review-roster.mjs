/**
 * Deterministic parallel review roster planner from a Git range,
 * risk escalation signals, repository `AGENTIC_REVIEW` lenses,
 * `false-positive-suppressions.md` rules, 3-seat committee mode,
 * and cross-vendor adversarial routing.
 */

import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

import { readTextSafe, resolveConfinedPath, toPosixRelative } from "../core/fs-io.mjs";
import { FrontmatterDocument } from "../core/frontmatter.mjs";
import { HARNESS_OVERRIDE_HINT, resolveHarnessId } from "../core/harness-skills.mjs";
import { resolveWorktreeContext } from "../core/worktree.mjs";
import { AdaptiveModelRouter } from "../models/routing.mjs";

const SQL_PATH_RE = /(?:^|\/)(?:migrations|alembic|queries|sql)(?:\/|$)|\.sql$/i;
const AUTH_PATH_RE = /(?:auth|security|iam|oauth|iap|token|credential|crypto|permission|rbac|acl)/i;
const CONCURRENCY_PATH_RE = /(?:lease|lock|pool|queue|worker|stream|bridge|transaction|ipc|subprocess)/i;
const SEAM_PATH_RE = /^(?:plugin\.json|mcp_config\.json|hooks\.json|pyproject\.toml|package\.json)$|\/__init__\.py$/;
const DIFF_ESCALATION_RE =
  /\b(?:SELECT\s+.+\s+FROM|ALTER\s+TABLE|CREATE\s+INDEX|FOR\s+UPDATE|BEGIN\s+TRANSACTION|Authorization|id_token|access_token|Mutex|Semaphore|Lock\(|spawnSync)\b/i;

let endOfOptionsSupport = null;

/**
 * `true` when the installed Git understands `--end-of-options` (Git 2.24+).
 *
 * @returns {boolean}
 */
function gitSupportsEndOfOptions() {
  if (endOfOptionsSupport === null) {
    let version = "";
    try {
      version = execFileSync("git", ["--version"], { encoding: "utf8", timeout: 4000, stdio: ["ignore", "pipe", "ignore"] });
    } catch {
      version = "";
    }
    const [major, minor] = (version.match(/(\d+)\.(\d+)/) || []).slice(1).map(Number);
    endOfOptionsSupport = Number.isFinite(major) && (major > 2 || (major === 2 && minor >= 24));
  }
  return endOfOptionsSupport;
}

export class ReviewRoster {
  /**
   * Resolve the harness, discover its models through `catalog`, and plan a roster routed over them.
   * Adds `harness_source`, plus `override_hint` when the inventory is empty.
   *
   * @param {string} workspacePath
   * @param {{
   *   catalog: { discoverHarnessCatalog: (options: { harness: string }) => Promise<any[]> },
   *   harness?: string | null,
   *   env?: NodeJS.ProcessEnv,
   *   range?: string,
   *   specPath?: string | null,
   *   mode?: "auto" | "single" | "dual" | "committee" | "simplify",
   *   authorVendor?: string | null,
   * }} options
   */
  static async planForHarness(workspacePath, { catalog, harness = null, env = process.env, ...planOptions }) {
    const resolved = resolveHarnessId({ explicit: harness, env });
    const candidates = await catalog.discoverHarnessCatalog({ harness: resolved.harness });
    const router = new AdaptiveModelRouter();
    const plan = ReviewRoster.plan(workspacePath, {
      ...planOptions,
      harness: resolved.harness,
      router: { route: (rOpts) => router.select(candidates, rOpts) },
    });
    return {
      ...plan,
      harness_source: resolved.source,
      ...(plan.inventory_empty ? { override_hint: HARNESS_OVERRIDE_HINT } : {}),
    };
  }

  /**
   * Plan a deterministic review roster for a workspace Git range and optional spec.
   *
   * @param {string} workspacePath
   * @param {{
   *   range?: string,
   *   specPath?: string | null,
   *   mode?: "auto" | "single" | "dual" | "committee" | "simplify",
   *   harness?: string | null,
   *   authorVendor?: string | null,
   *   router?: any,
   *   env?: NodeJS.ProcessEnv,
   * }} [options]
   *   `harness` defaults to the one resolved from `env`.
   */
  static plan(
    workspacePath,
    {
      range = "HEAD~1..HEAD",
      specPath = null,
      mode = "auto",
      harness = null,
      authorVendor = null,
      router = null,
      env = process.env,
    } = {},
  ) {
    const root = path.resolve(workspacePath);
    const { effectiveAgentsRoot: effectiveRoot } = resolveWorktreeContext(root);
    range = ReviewRoster.normalizeRange(range);
    harness = resolveHarnessId({ explicit: harness, env }).harness;
    const diffInfo = ReviewRoster.#inspectDiff(root, range);

    let specDegraded = false;
    let resolvedSpecRel = null;
    if (specPath) {
      const absSpec = path.isAbsolute(specPath) ? path.resolve(specPath) : path.resolve(effectiveRoot, specPath);
      if (fs.existsSync(absSpec)) {
        resolvedSpecRel = toPosixRelative(effectiveRoot, absSpec);
        const doc = FrontmatterDocument.parse(readTextSafe(absSpec) || "");
        specDegraded = doc.text("planning_quality") === "degraded";
      }
    }

    const escalationReasons = [];
    if (diffInfo.files.some((f) => SQL_PATH_RE.test(f))) escalationReasons.push("SQL or migration files changed");
    if (diffInfo.files.some((f) => AUTH_PATH_RE.test(f))) escalationReasons.push("Authentication or security files changed");
    if (diffInfo.files.some((f) => CONCURRENCY_PATH_RE.test(f))) escalationReasons.push("Concurrency, lock, or transport files changed");
    if (diffInfo.files.some((f) => SEAM_PATH_RE.test(f)) || diffInfo.surfaces.length >= 3) {
      escalationReasons.push("Public manifest or multi-surface seam changed");
    }
    if (diffInfo.highRiskSnippet && escalationReasons.length === 0) {
      escalationReasons.push("SQL, auth, or concurrency primitives modified in diff");
    }
    if (specDegraded) escalationReasons.push("Plan marked planning_quality: degraded");

    const repoLenses = ReviewRoster.#discoverRepoReviewLenses(effectiveRoot, diffInfo.files);
    const suppressions = Array.from(new Set(repoLenses.map((l) => l.suppressions).filter(Boolean)));
    const isHighRisk = escalationReasons.length > 0;
    const isSmallSingleSurface =
      mode === "single" ||
      (mode === "auto" &&
        diffInfo.total_lines > 0 &&
        (isHighRisk
          ? diffInfo.total_lines < 150 && diffInfo.surfaces.length <= 1
          : diffInfo.total_lines < 350 && diffInfo.surfaces.length <= 2));

    const routeFor = (kind, riskVal = isHighRisk ? "high" : "normal", extra = {}) =>
      router
        ? router.route({
            harness,
            taskKind: kind,
            risk: riskVal,
            complexity: isHighRisk ? 3.5 : 2.0,
            authorVendor,
            ...extra,
          })
        : { model: null, effort: isHighRisk ? "high" : "medium", role: isHighRisk ? "strong" : "standard" };

    const reviewers = [];
    if (mode === "committee") {
      for (const [seat, agentName, cardPath, desc] of [
        ["architecture", "code-reviewer", "agents/code-reviewer.md", "Long-term architectural boundaries and public interfaces"],
        ["correctness", "quality-reviewer", "agents/quality-reviewer.md", "Failure modes, test strength, and edge cases"],
        [
          "operations",
          "quality-reviewer",
          "agents/quality-reviewer.md",
          "Simplicity, runtime ergonomics, and whether any layer, flag, or abstraction can be deleted or deferred while meeting the goal",
        ],
      ]) {
        const r = routeFor("committee", "high");
        reviewers.push({
          id: `committee-${seat}`,
          agent: agentName,
          card: cardPath,
          role: r.role,
          model: r.model,
          effort: r.effort,
          paths: diffInfo.files,
          ...(resolvedSpecRel ? { spec_path: resolvedSpecRel } : {}),
          suppressions,
          reason: desc,
        });
      }
    } else if (mode === "simplify") {
      const simpRoute = routeFor("code_review");
      reviewers.push({
        id: "simplify",
        agent: "quality-reviewer",
        card: "templates/agent/simplify-card.md",
        title: "Subtraction-Only Simplify Review",
        role: simpRoute.role,
        model: simpRoute.model,
        effort: simpRoute.effort,
        paths: diffInfo.files,
        ...(resolvedSpecRel ? { spec_path: resolvedSpecRel } : {}),
        suppressions,
        reason: "Subtraction-only pass checking unearned layers, pass-through wrappers, and safe cuts",
      });
    } else if (isSmallSingleSurface) {
      const combinedAgent = resolvedSpecRel || isHighRisk ? "code-reviewer" : "quality-reviewer";
      const r = routeFor("code_review");
      reviewers.push({
        id: "combined",
        agent: combinedAgent,
        card: combinedAgent === "code-reviewer" ? "agents/code-reviewer.md" : "agents/quality-reviewer.md",
        role: r.role,
        model: r.model,
        effort: r.effort,
        paths: diffInfo.files,
        skills: repoLenses.map((l) => l.skill).filter(Boolean),
        agents: repoLenses.map((l) => l.custom_agent).filter(Boolean),
        suppressions,
        reason: isHighRisk ? escalationReasons.join("; ") : "Routine diff under 350 lines",
      });
    } else {
      const confRoute = routeFor(resolvedSpecRel ? "spec_review" : "code_review");
      const qualRoute = routeFor("code_review");
      reviewers.push({
        id: "conformance",
        agent: "code-reviewer",
        card: "agents/code-reviewer.md",
        title: "Correctness & Spec-Sync Review",
        role: confRoute.role,
        model: confRoute.model,
        effort: confRoute.effort,
        paths: diffInfo.files,
        ...(resolvedSpecRel ? { spec_path: resolvedSpecRel } : {}),
        suppressions,
        reason: isHighRisk ? escalationReasons.join("; ") : "Specification and contract conformance",
      });
      reviewers.push({
        id: "quality",
        agent: "quality-reviewer",
        card: "agents/quality-reviewer.md",
        title: "Quality & Debloat Review",
        role: qualRoute.role,
        model: qualRoute.model,
        effort: qualRoute.effort,
        paths: diffInfo.files,
        suppressions,
        reason: "Dead code, prose hygiene, and public-interface test strength",
      });
      reviewers.push({
        id: "simplify",
        agent: "quality-reviewer",
        card: "templates/agent/simplify-card.md",
        title: "Subtraction-Only Simplify Review",
        role: qualRoute.role,
        model: qualRoute.model,
        effort: qualRoute.effort,
        paths: diffInfo.files,
        ...(resolvedSpecRel ? { spec_path: resolvedSpecRel } : {}),
        suppressions,
        reason: "Subtraction-only pass checking unearned layers, pass-through wrappers, and safe cuts",
      });
      for (const lens of repoLenses) {
        const lr = routeFor("code_review", lens.matched_high_risk || specDegraded ? "high" : "normal");
        reviewers.push({
          id: lens.id,
          agent: "quality-reviewer",
          ...(lens.skill ? { skill: lens.skill } : {}),
          ...(lens.checklist ? { checklist: lens.checklist } : {}),
          ...(lens.suppressions ? { suppressions: [lens.suppressions] } : {}),
          ...(lens.custom_agent ? { custom_agent: lens.custom_agent } : {}),
          role: lr.role,
          model: lr.model,
          effort: lr.effort,
          paths: lens.paths.length > 0 ? lens.paths : diffInfo.files,
          source: lens.source,
          reason: lens.reason,
        });
      }
    }

    const advRoute = routeFor("adversarial", isHighRisk ? "high" : "normal", { requireVendorDiversity: true });
    const isHighComplexity = isHighRisk || diffInfo.total_lines >= 350 || diffInfo.surfaces.length >= 3;

    return {
      range,
      workspace: root,
      harness,
      inventory_empty: Boolean(advRoute.inventory_empty),
      mode: isSmallSingleSurface ? "single" : mode === "committee" ? "committee" : mode === "simplify" ? "simplify" : "dual",
      spec_path: resolvedSpecRel,
      escalation_reasons: escalationReasons,
      suppressions,
      needs_strong_recheck: reviewers.some((r) => r.role !== "strong"),
      adversarial_review: {
        recommended: Boolean(isHighComplexity || resolvedSpecRel),
        model: advRoute.model,
        effort: advRoute.effort,
        vendor: advRoute.vendor || null,
        cross_vendor: Boolean(authorVendor && advRoute.vendor && advRoute.vendor !== authorVendor),
        reason: isHighRisk
          ? `High-risk surfaces changed (${escalationReasons.join("; ")})`
          : "Complex diff or spec review; second-vendor pass when quota allows",
      },
      stats: {
        files_changed: diffInfo.files.length,
        insertions: diffInfo.insertions,
        deletions: diffInfo.deletions,
        total_lines: diffInfo.total_lines,
        surfaces: diffInfo.surfaces,
      },
      reviewers,
    };
  }

  /**
   * Determine whether Critical/Important findings require verification on the strongest model.
   *
   * @param {any[]} findings
   */
  static needsStrongRecheck(findings) {
    return (findings || []).some((f) => {
      const sev = String(f?.severity || "").toLowerCase();
      return (sev === "critical" || sev === "important") && f?.verified_by_strong !== true;
    });
  }

  /**
   * Validate a Git revision range passed to `git diff`: one whitespace-trimmed token with no
   * control characters that cannot be read as an option.
   *
   * @param {unknown} range
   * @returns {string}
   */
  static normalizeRange(range) {
    const raw = range === null || range === undefined ? "" : String(range);
    const clean = raw.trim();
    if (!clean) throw new Error("Review range is empty.");
    if ([...clean].some((c) => c < " " || c === "\u007f")) throw new Error("Review range contains control characters.");
    if (/\s/.test(clean)) throw new Error(`Review range must be a single revision range: ${JSON.stringify(clean)}`);
    if (clean.startsWith("-")) throw new Error(`Review range must not start with '-': ${JSON.stringify(clean)}`);
    return clean;
  }

  static #inspectDiff(root, range) {
    const safeGit = (args) => {
      try {
        return execFileSync("git", ["-C", root, ...args], {
          encoding: "utf8",
          timeout: 4000,
          stdio: ["ignore", "pipe", "ignore"],
        });
      } catch {
        return null;
      }
    };
    const revArgs = gitSupportsEndOfOptions() ? ["--end-of-options", range] : [range];
    let numstatRaw = safeGit(["diff", "--numstat", ...revArgs]);
    if (numstatRaw === null) numstatRaw = safeGit(["diff-tree", "--numstat", "--no-commit-id", "-r", "HEAD"]) || "";
    const files = [];
    let insertions = 0;
    let deletions = 0;
    for (const line of String(numstatRaw || "").trim().split("\n")) {
      if (!line.trim()) continue;
      const parts = line.split("\t");
      if (parts.length < 3) continue;
      const ins = Number(parts[0]);
      const del = Number(parts[1]);
      if (Number.isFinite(ins)) insertions += ins;
      if (Number.isFinite(del)) deletions += del;
      files.push(parts.slice(2).join("\t").trim());
    }

    const surfaces = Array.from(
      new Set(
        files
          .filter((f) => !f.startsWith("tests/"))
          .map((f) => {
            const segs = f.split("/");
            return segs.length > 1 ? `${segs[0]}/${segs[1]}` : segs[0];
          }),
      ),
    );
    const patch = safeGit(["diff", "--unified=0", ...revArgs]) || "";
    const added = patch
      .split("\n")
      .filter((l) => l.startsWith("+") && !l.startsWith("+++"))
      .join("\n");

    return {
      files,
      insertions,
      deletions,
      total_lines: insertions + deletions,
      surfaces,
      highRiskSnippet: DIFF_ESCALATION_RE.test(added),
    };
  }

  static #discoverRepoReviewLenses(effectiveRoot, changedFiles) {
    const lenses = [];
    const seen = new Set();
    const addSkillLens = (relSkill, source, domainHint = "") => {
      const cleanRel = String(relSkill || "").replace(/\\/g, "/").replace(/^\.\//, "");
      if (!cleanRel || seen.has(cleanRel)) return;
      let absSkill;
      try {
        absSkill = resolveConfinedPath(effectiveRoot, cleanRel);
      } catch {
        return;
      }
      if (!fs.existsSync(absSkill)) return;
      seen.add(cleanRel);
      const skillDir = path.dirname(absSkill);
      const checklistAbs = path.join(skillDir, "references", "checklist.md");
      const suppAbs = path.join(skillDir, "references", "false-positive-suppressions.md");
      const matched = domainHint
        ? changedFiles.filter((f) => f.toLowerCase().includes(domainHint.toLowerCase()))
        : changedFiles;
      if (domainHint && changedFiles.length > 0 && matched.length === 0) return;
      lenses.push({
        id: `repo-${path.basename(skillDir)}`,
        skill: cleanRel,
        checklist: fs.existsSync(checklistAbs) ? toPosixRelative(effectiveRoot, checklistAbs) : null,
        suppressions: fs.existsSync(suppAbs) ? toPosixRelative(effectiveRoot, suppAbs) : null,
        custom_agent: null,
        paths: matched,
        matched_high_risk: matched.some((f) => SQL_PATH_RE.test(f) || AUTH_PATH_RE.test(f)),
        source,
        reason: `Repository review skill (${source})`,
      });
    };

    const agenticReview = path.join(effectiveRoot, "AGENTIC_REVIEW");
    if (fs.existsSync(agenticReview)) {
      for (const line of (readTextSafe(agenticReview) || "").split("\n")) {
        if (line.trimStart().startsWith("#")) continue;
        const m = line.match(/^\s*review_capability_skills\s*:\s*["']?([^"'\s#]+)/);
        if (m) addSkillLens(m[1], "AGENTIC_REVIEW");
      }
    }

    const localSkillsDir = path.join(effectiveRoot, ".agents", "skills");
    if (fs.existsSync(localSkillsDir) && fs.statSync(localSkillsDir).isDirectory()) {
      for (const ent of fs.readdirSync(localSkillsDir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
        if (!ent.isDirectory() || !ent.name.startsWith("review-")) continue;
        const relSkill = `.agents/skills/${ent.name}/SKILL.md`;
        const slug = ent.name.slice("review-".length);
        const repoWide = slug === path.basename(effectiveRoot);
        addSkillLens(relSkill, ".agents/skills", repoWide ? "" : slug);
      }
    }

    const localAgentsDir = path.join(effectiveRoot, ".agents", "agents");
    if (fs.existsSync(localAgentsDir) && fs.statSync(localAgentsDir).isDirectory()) {
      for (const ent of fs.readdirSync(localAgentsDir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
        if (!ent.isFile() || !ent.name.endsWith("-reviewer.md")) continue;
        const slug = ent.name.slice(0, -"-reviewer.md".length);
        const matched = changedFiles.filter((f) => f.toLowerCase().includes(slug.toLowerCase()));
        if (changedFiles.length > 0 && matched.length === 0) continue;
        lenses.push({
          id: `agent-${slug}-reviewer`,
          skill: null,
          checklist: null,
          suppressions: null,
          custom_agent: `.agents/agents/${ent.name}`,
          paths: matched,
          matched_high_risk: matched.some((f) => SQL_PATH_RE.test(f) || AUTH_PATH_RE.test(f)),
          source: ".agents/agents",
          reason: `Domain reviewer matched '${slug}' paths`,
        });
      }
    }
    return lenses;
  }
}
