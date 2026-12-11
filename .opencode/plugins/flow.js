import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const PLUGIN_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const PLUGIN_SPEC = "github:cofin/flow";
const INSTALL_HINT = `opencode plugin add ${PLUGIN_SPEC}`;
const UPGRADE_HINT = `opencode plugin remove ${PLUGIN_SPEC} && rm -rf ~/.cache/opencode/npm/git-flow-* && ${INSTALL_HINT}`;
const LATEST_RELEASE_URL = "https://api.github.com/repos/cofin/flow/releases/latest";
const UPDATE_CHECK_TTL_MS = 24 * 60 * 60 * 1000;
const LOADED_COPIES = Symbol.for("flow.opencode.loadedCopies");
const STUDIO_ROOT = path.join(PLUGIN_ROOT, "sidecars", "studio");

async function loadOptionalStudioModule(relPath) {
  const full = path.join(STUDIO_ROOT, relPath);
  if (!fs.existsSync(full)) return null;
  try {
    return await import(pathToFileURL(full).href);
  } catch {
    return null;
  }
}

const _fmMod = await loadOptionalStudioModule("core/frontmatter.mjs");
const _wtMod = await loadOptionalStudioModule("core/worktree.mjs");
const _invMod = await loadOptionalStudioModule("models/inventory.mjs");
const _routeMod = await loadOptionalStudioModule("models/routing.mjs");
const _plannerMod = await loadOptionalStudioModule("spec/task-planner.mjs");

/**
 * Minimal standalone YAML frontmatter parser fallback when loaded without `sidecars/studio/`.
 *
 * @param {string} markdown
 * @returns {{ data: Record<string, any>, body: string }}
 */
function fallbackParseFrontmatter(markdown) {
  const normalized = String(markdown || "").replace(/\r\n/g, "\n");
  const match = normalized.match(/^---\n([\s\S]*?)\n---\n?([\s\S]*)$/);
  if (!match) return { data: {}, body: normalized };
  /** @type {Record<string, any>} */
  const data = {};
  for (const line of match[1].split("\n")) {
    const kv = line.match(/^([A-Za-z0-9_]+):\s*(.*)$/);
    if (!kv) continue;
    let val = kv[2].replace(/\s+#.*$/, "").trim();
    if ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'"))) {
      val = val.slice(1, -1);
    }
    if (val === "true") data[kv[1]] = true;
    else if (val === "false") data[kv[1]] = false;
    else if (val === "null") data[kv[1]] = null;
    else data[kv[1]] = val;
  }
  return { data, body: match[2] };
}

function fallbackResolveWorktreeContext(workspaceDir) {
  const root = path.resolve(workspaceDir || process.cwd());
  let bundleRel = ".agents/bundles";
  try {
    const setupPath = path.join(root, ".agents", "setup-state.json");
    if (fs.existsSync(setupPath)) {
      const cfg = JSON.parse(fs.readFileSync(setupPath, "utf8"));
      if (cfg?.bundle_root) bundleRel = String(cfg.bundle_root);
    }
  } catch {
    // Keep default bundleRel on invalid JSON.
  }
  return { effectiveAgentsRoot: root, bundleRel, isLinkedWorktree: false, ignorePolicy: "shared", mainWorktree: null };
}

const parseFrontmatter = _fmMod?.parseFrontmatter || fallbackParseFrontmatter;
const resolveWorktreeContext = _wtMod?.resolveWorktreeContext || fallbackResolveWorktreeContext;
const DynamicModelCatalog = _invMod?.DynamicModelCatalog || null;
const AdaptiveModelRouter = _routeMod?.AdaptiveModelRouter || null;
const TaskPlanner = _plannerMod?.TaskPlanner || null;

/**
 * Version of the Flow package at `root`, or null.
 *
 * @param {string} root
 * @returns {string | null}
 */
function readPackageVersion(root) {
  try {
    const version = JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8")).version;
    return version ? String(version) : null;
  } catch {
    return null;
  }
}

/**
 * `-1`, `0`, or `1` comparing dotted numeric versions (`0.39.0` < `0.40.0`).
 *
 * @param {string} a
 * @param {string} b
 */
function compareVersions(a, b) {
  const pa = String(a).replace(/^v/, "").split(/[.+-]/).map((n) => Number.parseInt(n, 10) || 0);
  const pb = String(b).replace(/^v/, "").split(/[.+-]/).map((n) => Number.parseInt(n, 10) || 0);
  for (let i = 0; i < Math.max(pa.length, pb.length); i += 1) {
    const diff = (pa[i] || 0) - (pb[i] || 0);
    if (diff !== 0) return diff < 0 ? -1 : 1;
  }
  return 0;
}

/**
 * Parse JSON with `//` and block comments, keeping comment markers inside strings.
 *
 * @param {string} text
 */
function parseJsonc(text) {
  let out = "";
  let inString = false;
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (inString) {
      out += ch;
      if (ch === "\\") out += text[++i] ?? "";
      else if (ch === '"') inString = false;
    } else if (ch === '"') {
      inString = true;
      out += ch;
    } else if (ch === "/" && text[i + 1] === "/") {
      while (i < text.length && text[i] !== "\n") i += 1;
      out += "\n";
    } else if (ch === "/" && text[i + 1] === "*") {
      i = text.indexOf("*/", i + 2);
      if (i === -1) break;
      i += 1;
    } else {
      out += ch;
    }
  }
  return JSON.parse(out.replace(/,(\s*[}\]])/g, "$1"));
}

/** True for plugin specifiers that load Flow (`github:cofin/flow`, `flow@git+https://github.com/cofin/flow.git`, ...). */
function isFlowSpecifier(spec) {
  const s = String(spec || "").trim();
  return /(^|[/:])cofin\/flow(\.git)?([#@].*)?$/i.test(s) || /^flow@/i.test(s);
}

/**
 * Every place OpenCode would load Flow from: `plugin`/`plugins` entries in the global and workspace
 * configs, plus `flow` entries under the global `plugins/` directory and a `~/.config/opencode/flow` link.
 *
 * @param {{ workspaceDir?: string, env?: NodeJS.ProcessEnv, homeDir?: string }} [options]
 * @returns {string[]}
 */
function findFlowRegistrations({ workspaceDir = process.cwd(), env = process.env, homeDir = os.homedir() } = {}) {
  const configDir = path.join(env.XDG_CONFIG_HOME || path.join(homeDir, ".config"), "opencode");
  const configFiles = [
    ...["opencode.json", "opencode.jsonc", "config.json"].map((name) => path.join(configDir, name)),
    ...["opencode.json", "opencode.jsonc", ".opencode/opencode.json", ".opencode/opencode.jsonc"].map((name) =>
      path.join(workspaceDir, name)
    ),
  ];
  const found = [];
  for (const file of [...new Set(configFiles)]) {
    let cfg;
    try {
      cfg = parseJsonc(fs.readFileSync(file, "utf8"));
    } catch {
      continue;
    }
    for (const key of ["plugin", "plugins"]) {
      for (const entry of Array.isArray(cfg?.[key]) ? cfg[key] : []) {
        const spec = Array.isArray(entry) ? entry[0] : entry;
        if (isFlowSpecifier(spec)) found.push(`${file} ${key}: ${spec}`);
      }
    }
  }
  const pluginsDir = path.join(configDir, "plugins");
  try {
    for (const name of fs.readdirSync(pluginsDir).sort()) {
      if (/^flow(\.m?js)?$/i.test(name)) found.push(path.join(pluginsDir, name));
    }
  } catch {
    // No global plugins directory.
  }
  if (fs.existsSync(path.join(configDir, "flow"))) found.push(path.join(configDir, "flow"));
  return found;
}

/**
 * Latest published Flow release version, cached for a day under the user cache directory.
 * Returns null when the check is disabled (`FLOW_UPDATE_CHECK=0`) or GitHub is unreachable.
 *
 * @param {{ env?: NodeJS.ProcessEnv, homeDir?: string, fetchImpl?: typeof fetch, now?: number }} [options]
 * @returns {Promise<string | null>}
 */
async function fetchLatestRelease({ env = process.env, homeDir = os.homedir(), fetchImpl = globalThis.fetch, now = Date.now() } = {}) {
  if (env.FLOW_UPDATE_CHECK === "0" || typeof fetchImpl !== "function") return null;
  const cacheFile = path.join(env.XDG_CACHE_HOME || path.join(homeDir, ".cache"), "flow", "latest-release.json");
  try {
    const cached = JSON.parse(fs.readFileSync(cacheFile, "utf8"));
    if (cached?.version && now - Number(cached.checked_at || 0) < UPDATE_CHECK_TTL_MS) return String(cached.version);
  } catch {
    // No usable cache entry.
  }
  try {
    const res = await fetchImpl(LATEST_RELEASE_URL, {
      headers: { accept: "application/vnd.github+json", "user-agent": "flow-opencode-plugin" },
      signal: AbortSignal.timeout(3000),
    });
    if (!res.ok) return null;
    const version = String((await res.json())?.tag_name || "").replace(/^v/, "");
    if (!version) return null;
    fs.mkdirSync(path.dirname(cacheFile), { recursive: true });
    fs.writeFileSync(cacheFile, JSON.stringify({ version, checked_at: now }));
    return version;
  } catch {
    return null;
  }
}

/**
 * Upgrade and duplicate-registration notices for this Flow copy.
 *
 * @param {{ version: string | null, latest: string | null, registrations: string[], otherCopies: { root: string, version: string | null }[] }} state
 * @returns {string[]}
 */
function buildInstallNotices({ version, latest, registrations, otherCopies }) {
  const notices = [];
  if (otherCopies.length > 0) {
    const copies = otherCopies.map((c) => `${c.root} (${c.version || "unknown"})`).join(", ");
    notices.push(
      `Flow is loaded more than once: ${PLUGIN_ROOT} (${version || "unknown"}) and ${copies}. Keep one registration (${PLUGIN_SPEC}).`
    );
  }
  if (registrations.length > 1) {
    notices.push(`Flow is registered ${registrations.length} times: ${registrations.join("; ")}. Keep only "${PLUGIN_SPEC}".`);
  }
  if (version && latest && compareVersions(version, latest) < 0) {
    notices.push(`Flow ${version} is behind the latest release ${latest}. Upgrade: ${UPGRADE_HINT}`);
  }
  return notices;
}

/**
 * Load Flow skills from `<plugin root>/skills/<name>/SKILL.md` as OpenCode V2 `Skill.Info` records.
 *
 * @param {string} [pluginRoot]
 * @returns {Array<{ id: string, name: string, description?: string, path: string, content: string }>}
 */
function loadSkills(pluginRoot = PLUGIN_ROOT) {
  const skillsDir = path.join(pluginRoot, "skills");
  if (!fs.existsSync(skillsDir)) return [];
  const skills = [];
  for (const entry of fs.readdirSync(skillsDir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
    if (!entry.isDirectory()) continue;
    const skillPath = path.join(skillsDir, entry.name, "SKILL.md");
    if (!fs.existsSync(skillPath)) continue;
    const raw = fs.readFileSync(skillPath, "utf8").replace(/\r\n/g, "\n");
    const { data, body } = parseFrontmatter(raw);
    const name = data.name || entry.name;
    skills.push({
      id: name,
      name,
      ...(data.description ? { description: data.description } : {}),
      path: skillPath,
      content: body.trimStart(),
    });
  }
  return skills;
}

/**
 * Load Flow subagents from `<plugin root>/agents/*.md`.
 *
 * @param {string} [pluginRoot]
 * @returns {Array<{ id: string, name: string, description: string, system: string, readonly: boolean, taskKind: string }>}
 */
function loadSubagents(pluginRoot = PLUGIN_ROOT) {
  const agentsDir = path.join(pluginRoot, "agents");
  if (!fs.existsSync(agentsDir)) return [];
  const agents = [];
  for (const file of fs.readdirSync(agentsDir).filter((f) => f.endsWith(".md")).sort()) {
    const { data, body } = parseFrontmatter(fs.readFileSync(path.join(agentsDir, file), "utf8"));
    const id = data.name || path.basename(file, ".md");
    const readonly = data.readonly === true || data.readonly === "true";
    const taskKind =
      id === "prd-orchestrator" || id === "plan-generator"
        ? "planning"
        : id === "code-reviewer" || id === "quality-reviewer"
          ? "spec_review"
          : id === "researcher"
            ? "narrow_fetch"
            : "implementation";
    agents.push({
      id,
      name: id,
      description: String(data.description ?? ""),
      system: body.trim(),
      readonly,
      taskKind,
    });
  }
  return agents;
}

/**
 * Build concise OKF bundle summary and active task digest for the OpenCode session context hook.
 *
 * @param {string} workspaceDir
 * @param {string[]} [notices] install notices appended to the summary
 * @returns {string}
 */
function readBundleSummary(workspaceDir, notices = []) {
  const baseMsg =
    "Flow Spec-Driven Development is active. Resolve the bundle root from .agents/setup-state.json (default .agents/bundles/), read its index.md and applicable nested knowledge chapters, and follow skills/flow/references/state.md for direct Markdown + Git continuity.";
  if (!workspaceDir) return [baseMsg, ...notices].join(" ");

  const wt = resolveWorktreeContext(workspaceDir);
  const effectiveRoot = wt.effectiveAgentsRoot;
  const agentsDir = path.join(effectiveRoot, ".agents");
  if (!fs.existsSync(agentsDir)) {
    return ["Flow plugin loaded (no .agents/ bundle in this workspace; invoke the flow-setup skill to initialize).", ...notices].join(" ");
  }

  const bundleRel = wt.bundleRel || ".agents/bundles";
  const activeSpecs = [];
  const pendingSync = [];
  const degradedPlans = [];
  const nextStepHints = [];
  const specsDir = path.join(effectiveRoot, bundleRel, "specs");

  if (fs.existsSync(specsDir)) {
    try {
      const flowEntries = fs
        .readdirSync(specsDir, { withFileTypes: true })
        .filter((entry) => entry.isDirectory())
        .sort((a, b) => a.name.localeCompare(b.name));
      for (const entry of flowEntries) {
        const flowDir = path.join(specsDir, entry.name);
        const specPath = path.join(flowDir, "spec.md");
        if (!fs.existsSync(specPath)) continue;
        const { data } = parseFrontmatter(fs.readFileSync(specPath, "utf8"));
        const flowId = String(data.flow_id || entry.name);
        const state = String(data.state || "unknown");
        let currentChapter = data.current_chapter ? String(data.current_chapter) : "";
        const currentTask = data.current_task ? String(data.current_task) : "";
        let planningQuality = data.planning_quality ? String(data.planning_quality) : "";

        const chaptersDir = path.join(flowDir, "chapters");
        if (fs.existsSync(chaptersDir)) {
          const chEntries = fs
            .readdirSync(chaptersDir, { withFileTypes: true })
            .filter((ch) => ch.isDirectory() && ch.name.startsWith("ch"))
            .sort((a, b) => a.name.localeCompare(b.name));
          for (const ch of chEntries) {
            const chSpecPath = path.join(chaptersDir, ch.name, "spec.md");
            if (!fs.existsSync(chSpecPath)) continue;
            const { data: chData } = parseFrontmatter(fs.readFileSync(chSpecPath, "utf8"));
            const chState = String(chData.state || "");
            const chRev = chData.last_reviewed_commit ? String(chData.last_reviewed_commit) : "";
            if (chData.planning_quality === "degraded") planningQuality = "degraded";
            if ((!currentChapter || currentChapter === "null") && !["completed", "deferred", "skipped"].includes(chState)) {
              currentChapter = ch.name;
            }
            const chTasksDir = path.join(chaptersDir, ch.name, "tasks");
            if (fs.existsSync(chTasksDir)) {
              const taskFiles = fs
                .readdirSync(chTasksDir)
                .filter((f) => f.endsWith(".md") && f !== "index.md")
                .sort();
              let doneCount = 0;
              for (const tf of taskFiles) {
                const { data: tData } = parseFrontmatter(fs.readFileSync(path.join(chTasksDir, tf), "utf8"));
                if (["completed", "closed", "deferred", "skipped"].includes(String(tData.state || ""))) {
                  doneCount += 1;
                }
              }
              const unclosedDone =
                taskFiles.length > 0 &&
                doneCount === taskFiles.length &&
                !["completed", "deferred", "skipped"].includes(chState);
              const unreviewedCompleted = chState === "completed" && (!chRev || chRev === "null");
              if (unclosedDone || unreviewedCompleted) {
                pendingSync.push(`${flowId}/${ch.name}`);
              }
            }
          }
        }

        if (state !== "completed" && state !== "archived") {
          const hasCh = Boolean(currentChapter && currentChapter !== "null");
          const hasTk = Boolean(currentTask && currentTask !== "null");
          if (hasCh && hasTk) activeSpecs.push(`${flowId}(${state}, chapter=${currentChapter}, task=${currentTask})`);
          else if (hasCh) activeSpecs.push(`${flowId}(${state}, chapter=${currentChapter})`);
          else if (hasTk) activeSpecs.push(`${flowId}(${state}, task=${currentTask})`);
          else activeSpecs.push(`${flowId}(${state})`);

          if (planningQuality === "degraded") degradedPlans.push(flowId);
          try {
            if (TaskPlanner) {
              const planned = new TaskPlanner(effectiveRoot).plan({ flowId, chapterId: hasCh ? currentChapter : null });
              if (planned.steps?.length > 0) {
                const s0 = planned.steps[0];
                nextStepHints.push(`${flowId} step-1: ${s0.tasks.map((t) => t.task_id).join(",")}`);
              }
            }
          } catch {
            // Optional task summary fallback when spec has no tasks.
          }
        }
      }
    } catch {
      // Ignore transient filesystem errors during priming.
    }
  }

  const parts = [baseMsg, `Workspace bundle root: ${bundleRel}.`];
  if (wt.isLinkedWorktree) {
    parts.push(
      wt.ignorePolicy === "local-only" && wt.mainWorktree
        ? `Linked Git worktree (local-only .agents): .agents is shared from primary checkout ${wt.mainWorktree}/.agents.`
        : "Linked Git worktree (shared .agents): edit worktree .agents/ directly and reuse linked environments."
    );
  }
  if (fs.existsSync(path.join(agentsDir, "skills", "index.md"))) {
    parts.push("Project-local domain and review skills index: .agents/skills/index.md.");
  }
  if (activeSpecs.length > 0) parts.push(`Active specs: ${activeSpecs.join(", ")}.`);
  if (nextStepHints.length > 0) parts.push(`Ready tasks: ${nextStepHints.join("; ")}.`);
  if (degradedPlans.length > 0) {
    parts.push(
      `Degraded planning quality warning (planning_quality=degraded — not planned with the strongest model): ${degradedPlans.join(", ")}.`
    );
  }
  if (pendingSync.length > 0) parts.push(`Pending chapter review/Markdown sync: ${pendingSync.join(", ")}.`);
  parts.push("Flow Studio UI: npx --yes --package github:cofin/flow flow-studio.");
  parts.push(...notices);
  return parts.join(" ");
}

/**
 * OpenCode V2 Promise plugin.
 */
const flowPlugin = {
  id: "flow",
  async setup(ctx) {
    const workspaceDir = ctx.location?.directory ?? process.cwd();
    const version = readPackageVersion(PLUGIN_ROOT);
    const loaded = (globalThis[LOADED_COPIES] ??= []);
    const otherCopies = loaded.filter((c) => c.root !== PLUGIN_ROOT);
    loaded.push({ root: PLUGIN_ROOT, version });
    const notices = buildInstallNotices({
      version,
      latest: null,
      registrations: findFlowRegistrations({ workspaceDir }),
      otherCopies,
    });
    for (const notice of notices) console.warn(`[flow] ${notice}`);
    if (otherCopies.length > 0) return;
    fetchLatestRelease()
      .then((latest) => {
        const behind = buildInstallNotices({ version, latest, registrations: [], otherCopies: [] });
        notices.push(...behind);
        for (const notice of behind) console.warn(`[flow] ${notice}`);
      })
      .catch(() => {});

    const skills = loadSkills();
    const agents = loadSubagents();

    if (skills.length === 0 && agents.length === 0) {
      console.warn(
        `[flow] skills/ and agents/ not found next to ${PLUGIN_ROOT}; install the full package with: ${INSTALL_HINT}`
      );
    }

    if (skills.length > 0) {
      await ctx.skill.transform((editor) => {
        for (const skill of skills) {
          if (!editor.get(skill.id)) editor.add(skill);
        }
      });
      if (typeof ctx.command?.transform === "function") {
        await ctx.command.transform((editor) => {
          for (const skill of skills) {
            if (!editor.get(skill.id)) {
              editor.add({
                id: skill.id,
                name: skill.name,
                description: skill.description,
                template: `Use the ${skill.name} skill. $ARGUMENTS`,
              });
            }
          }
        });
      }
    }

    if (typeof ctx.mcp?.transform === "function") {
      const mcpEntry = path.join(PLUGIN_ROOT, "sidecars", "studio", "mcp-server.mjs");
      if (fs.existsSync(mcpEntry)) {
        await ctx.mcp.transform((editor) => {
          if (!editor.get("flow-studio")) {
            editor.set("flow-studio", {
              type: "local",
              command: ["node", mcpEntry],
              cwd: workspaceDir,
              codemode: true,
            });
          }
        });
      }
    }

    if (agents.length > 0) {
      let candidates = [];
      if (DynamicModelCatalog) {
        try {
          const catalog = new DynamicModelCatalog({ projectRoot: workspaceDir });
          candidates = await catalog.discoverHarnessCatalog({ harness: "opencode", allowNetwork: false });
        } catch {
          candidates = [];
        }
      }
      const router = AdaptiveModelRouter ? new AdaptiveModelRouter() : null;
      await ctx.agent.transform((editor) => {
        for (const agent of agents) {
          const decision =
            router && candidates.length > 0 ? router.select(candidates, { taskKind: agent.taskKind }) : null;
          editor.update(agent.id, (item) => {
            item.name = agent.name;
            item.description = agent.description;
            item.system = agent.system;
            item.mode = "subagent";
            if (decision?.model) item.model = decision.model;
            if (decision?.effort && decision.effort !== "default") item.variant = decision.effort;
            if (agent.readonly) {
              (item.permissions ??= []).push({ action: "edit", resource: "*", effect: "deny" });
            }
          });
        }
      });
    }

    await ctx.session.hook("context", (event) => {
      event.system.push({ type: "text", text: readBundleSummary(workspaceDir, notices) });
    });
  },
};

export {
  buildInstallNotices,
  compareVersions,
  fetchLatestRelease,
  findFlowRegistrations,
  flowPlugin,
  loadSkills,
  loadSubagents,
  parseFrontmatter,
  readBundleSummary,
};
export default flowPlugin;
