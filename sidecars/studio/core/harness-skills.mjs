/**
 * Canonical 6-harness skill display, namespacing, and explicit trigger formatter.
 *
 * Maps Flow's single registered skill across:
 *   - Google Antigravity (`agy`): `/<skill>` (flat `/` picker, `/flow:<skill>` only on collision)
 *   - Cursor (`cursor`): `/<skill>` (`/` picker; `@` is for files/rules, not skills)
 *   - Claude Code (`claude`): `/flow:<skill>` (always `<plugin>:<skill>`)
 *   - VS Code / Copilot (`vscode`, `copilot`): `/flow:<skill>` (always `<plugin>:<skill>`)
 *   - OpenAI Codex CLI (`codex`): `$flow:<skill>` (`$` sigil only; `/` is reserved for CLI builtins)
 *   - OpenCode V2 (`opencode`): `<skill>` via `skill` tool (plus `/flow-*` when registered via `ctx.command`)
 */

export const FLOW_PLUGIN_NAME = "flow";

export const FLOW_SKILLS = Object.freeze(["flow"]);

/** @type {Record<string, { actionText: (target?: string) => string }>} */
export const FLOW_OPERATIONS = Object.freeze({
  setup: {
    actionText: (target) =>
      target ? `initialize and align Flow (.agents/bundles/) for ${target}` : "initialize and align Flow (.agents/bundles/) in this workspace",
  },
  prd: {
    actionText: (target) => (target ? `author a Master PRD for ${target}` : "author a Master PRD"),
  },
  spec: {
    actionText: (target) => (target ? `plan specification ${target}` : "plan a feature specification"),
  },
  plan: {
    actionText: (target) => (target ? `plan specification ${target}` : "plan a feature specification"),
  },
  revise: {
    actionText: (target) => (target ? `revise ${target} in present tense` : "revise the active specification in present tense"),
  },
  research: {
    actionText: (target) => (target ? `run primary-source research on ${target}` : "run primary-source research"),
  },
  implement: {
    actionText: (target) => (target ? `implement ${target}` : "implement all ready chapters"),
  },
  status: {
    actionText: (target) => (target ? `report status for ${target}` : "report active Flow status and ready tasks"),
  },
  dispatch: {
    actionText: (target) => (target ? `coordinate and dispatch ${target}` : "coordinate and dispatch tasks"),
  },
  learn: {
    actionText: (target) => (target ? `audit drift and refresh OKF v0.3 knowledge for ${target}` : "audit drift and refresh OKF v0.3 knowledge"),
  },
  sync: {
    actionText: (target) => (target ? `sync checklists and Git state for ${target}` : "sync checklists and Git state"),
  },
  docs: {
    actionText: (target) => (target ? `update documentation for ${target}` : "update documentation"),
  },
  review: {
    actionText: (target) => (target ? `run independent review on ${target}` : "run independent review"),
  },
  simplify: {
    actionText: (target) => (target ? `simplify and review on ${target}` : "simplify and review"),
  },
  finish: {
    actionText: (target) => (target ? `close out and sync ${target}` : "close out and sync the completed specification"),
  },
  validate: {
    actionText: (target) => (target ? `validate OKF v0.3 bundle ${target}` : "validate the OKF v0.3 bundle"),
  },
});

/**
 * Normalize a harness identifier into one of `"agy" | "claude" | "codex" | "cursor" | "opencode" | "vscode" | "generic"`.
 *
 * @param {string | null | undefined} harness
 * @returns {"agy" | "claude" | "codex" | "cursor" | "opencode" | "vscode" | "generic"}
 */
export function normalizeHarnessId(harness) {
  const raw = String(harness || "").trim().toLowerCase();
  if (raw === "agy" || raw === "antigravity") return "agy";
  if (raw === "claude" || raw === "claude-code") return "claude";
  if (raw === "codex" || raw === "codex-cli") return "codex";
  if (raw === "cursor" || raw === "cursor-agent") return "cursor";
  if (raw === "opencode") return "opencode";
  if (raw === "vscode" || raw === "copilot" || raw === "github-copilot") return "vscode";
  return "generic";
}

/** Harness ids `--harness` accepts. */
export const HARNESS_IDS = Object.freeze(["agy", "claude", "codex", "cursor", "opencode", "vscode", "generic"]);

/** Hint shown when the resolved harness has no model inventory. */
export const HARNESS_OVERRIDE_HINT = `pass --harness <${HARNESS_IDS.filter((h) => h !== "generic").join("|")}>`;

const isSet = (val) => val !== undefined && val !== null && String(val).trim() !== "";

/**
 * Environment variables each harness sets for its child processes, checked in order.
 * Agent CLIs come before Antigravity, and Antigravity before editor terminals: an agent in a VS Code,
 * Cursor, or Antigravity terminal resolves to the agent, and Antigravity terminals also set `TERM_PROGRAM=vscode`.
 * A variable ending in `*` matches any set variable with that prefix.
 *
 * @type {ReadonlyArray<readonly [string, string, string?]>} `[harness, variable, required value]`
 */
export const HARNESS_ENV_SIGNALS = Object.freeze([
  ["codex", "CODEX_THREAD_ID"],
  ["codex", "CODEX_CI"],
  ["codex", "CODEX_SANDBOX"],
  ["codex", "CODEX_SANDBOX_NETWORK_DISABLED"],
  ["cursor", "CURSOR_AGENT"],
  ["cursor", "CURSOR_VERSION"],
  ["claude", "CLAUDECODE"],
  ["claude", "CLAUDE_CODE_ENTRYPOINT"],
  ["opencode", "OPENCODE"],
  ["agy", "ANTIGRAVITY_*"],
  ["cursor", "CURSOR_TRACE_ID"],
  ["vscode", "TERM_PROGRAM", "vscode"],
]);

/**
 * @param {Record<string, string | undefined>} vars
 * @param {string} signal
 * @param {string | undefined} value
 * @returns {string | null} the matching variable name
 */
function matchSignal(vars, signal, value) {
  if (signal.endsWith("*")) {
    const prefix = signal.slice(0, -1);
    return Object.keys(vars).find((key) => key.startsWith(prefix) && isSet(vars[key])) || null;
  }
  const hit = value ? String(vars[signal] || "").toLowerCase() === value : isSet(vars[signal]);
  return hit ? signal : null;
}

/**
 * Resolve the active harness: `explicit` (a `--harness` value), else `FLOW_HARNESS`, else the
 * environment variables the harness sets for child processes, else `generic`.
 *
 * @param {{ explicit?: string | null, env?: NodeJS.ProcessEnv }} [options]
 * @returns {{ harness: ReturnType<typeof normalizeHarnessId>, source: "flag" | "env" | "default", signal: string | null }}
 */
export function resolveHarnessId({ explicit = null, env = process.env } = {}) {
  if (isSet(explicit)) return { harness: normalizeHarnessId(explicit), source: "flag", signal: null };
  const vars = env || {};
  if (isSet(vars.FLOW_HARNESS) && normalizeHarnessId(vars.FLOW_HARNESS) !== "generic") {
    return { harness: normalizeHarnessId(vars.FLOW_HARNESS), source: "env", signal: "FLOW_HARNESS" };
  }
  for (const [harness, signal, value] of HARNESS_ENV_SIGNALS) {
    const hit = matchSignal(vars, signal, value);
    if (hit) return { harness: normalizeHarnessId(harness), source: "env", signal: hit };
  }
  return { harness: "generic", source: "default", signal: null };
}

// Normalize stored prompts created before the single-skill layout.
function routerName(name) {
  const id = String(name || "flow").trim();
  return /^(flow-(setup|planning|execution|dispatch|learn|docs|completion)|debloat|okf|multi-harness-plugins)$/.test(id) ? "flow" : id;
}

/**
 * Return the explicit user/prompt trigger token for `skillName` on `harness`.
 *
 * @param {string | null | undefined} harness
 * @param {string} skillName
 * @param {{ pluginName?: string }} [options]
 * @returns {string}
 */
export function formatHarnessSkillTrigger(harness, skillName, { pluginName = FLOW_PLUGIN_NAME } = {}) {
  const cleanSkill = routerName(skillName);
  const h = normalizeHarnessId(harness);
  if (h === "agy" || h === "cursor") return `/${cleanSkill}`;
  if (h === "claude" || h === "vscode") return `/${pluginName}:${cleanSkill}`;
  if (h === "codex") return `$${pluginName}:${cleanSkill}`;
  if (h === "opencode") return cleanSkill;
  return cleanSkill;
}

/**
 * Format an operation prompt (`setup`, `spec`, `prd`, `revise`, `implement`, `review`, `finish`, `status`, ...)
 * using a real registered Flow skill and the target harness's native trigger syntax.
 *
 * @param {string} operation
 * @param {{ harness?: string | null, target?: string, body?: string }} [options]
 * @returns {string}
 */
export function formatFlowOperationPrompt(operation, { harness = null, target = "", body = "" } = {}) {
  const opKey = String(operation || "").trim().toLowerCase();
  const entry = FLOW_OPERATIONS[opKey] || {
    actionText: (t) => (t ? `${opKey} ${t}`.trim() : opKey),
  };
  const cleanTarget = String(target || "").trim();
  const actionClause = entry.actionText(cleanTarget);
  const h = normalizeHarnessId(harness);
  let head;
  if (h === "generic" || h === "opencode") {
    head = `Use the flow skill to ${actionClause}.`;
  } else {
    const trigger = formatHarnessSkillTrigger(h, "flow");
    head = `${trigger} ${actionClause.charAt(0).toUpperCase()}${actionClause.slice(1)}.`;
  }
  const cleanBody = String(body || "").trim();
  return cleanBody ? `${head}\n\n${cleanBody}` : head;
}

/**
 * Adapt any generic or legacy Flow prompt (`Use the <skill> skill ...`, `/flow-<skill> ...`,
 * `/flow:<verb> ...`) to the target `harness`'s exact skill trigger token.
 *
 * @param {string} prompt
 * @param {string | null | undefined} harness
 * @returns {string}
 */
export function adaptPromptForHarness(prompt, harness) {
  const text = String(prompt || "").trim();
  if (!text) return "";
  const h = normalizeHarnessId(harness);

  // 1. Adapt `Use the <skill> skill to <rest>`
  const genericMatch = text.match(/^Use the ([a-z0-9-]+) skill to ([\s\S]+)$/i);
  if (genericMatch) {
    const [, skillName, rest] = genericMatch;
    if (h === "generic" || h === "opencode") return `Use the ${routerName(skillName)} skill to ${rest}`;
    const trigger = formatHarnessSkillTrigger(h, skillName.toLowerCase());
    return `${trigger} ${rest.charAt(0).toUpperCase()}${rest.slice(1)}`;
  }

  // 2. Adapt explicit skill trigger tokens (`/flow-setup`, `/flow:flow-setup`, `$flow:flow-setup`)
  const explicitMatch = text.match(/^(?:\/|\$)(?:flow:)?(flow(?:-[a-z0-9]+)?|debloat|okf|multi-harness-plugins)(?=\s|$)([\s\S]*)$/i);
  if (explicitMatch) {
    const skillName = explicitMatch[1].toLowerCase();
    const name = routerName(skillName);
    const rest = [name === skillName ? "" : skillName.replace(/^flow-/, ""), explicitMatch[2].trim()].filter(Boolean).join(" ");
    if (h === "generic" || h === "opencode") {
      return rest ? `Use the ${name} skill: ${rest}` : `Use the ${name} skill.`;
    }
    const trigger = formatHarnessSkillTrigger(h, skillName);
    return rest ? `${trigger} ${rest}` : trigger;
  }

  // 3. Adapt legacy `/flow:<operation> <rest>` if typed by a user in an omnibar
  const legacyMatch = text.match(/^\/flow:([a-z-]+)(?:\s+([^\n]*))?(?:\n([\s\S]*))?$/i);
  if (legacyMatch) {
    const op = legacyMatch[1].toLowerCase();
    const target = (legacyMatch[2] || "").trim();
    const body = (legacyMatch[3] || "").trim();
    if (FLOW_OPERATIONS[op]) {
      return formatFlowOperationPrompt(op, { harness: h, target, body });
    }
  }

  return text;
}
