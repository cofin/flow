#!/usr/bin/env node
/**
 * Standalone zero-install `flow-okf` CLI for OKF v0.3 validation, scanning, migration,
 * and Google Cloud Knowledge Catalog (Dataplex) sync (`npx --yes --package github:cofin/flow flow-okf`).
 */

import fs from "node:fs";
import path from "node:path";
import { pathToFileURL, fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const KNOWLEDGE_DIR = fs.existsSync(path.join(HERE, "..", "sidecars", "studio", "knowledge", "okf-v03.mjs"))
  ? path.join(HERE, "..", "sidecars", "studio", "knowledge")
  : path.join(HERE, "..", "knowledge");

const okfMod = await import(pathToFileURL(path.join(KNOWLEDGE_DIR, "okf-v03.mjs")).href);
const kcMod = await import(pathToFileURL(path.join(KNOWLEDGE_DIR, "kc-sync.mjs")).href);

const FALSE_VALUES = new Set(["false", "0", "no", "off"]);

/**
 * Build a flag schema from boolean and value-taking flag names.
 *
 * @param {string[]} [booleans]
 * @param {string[]} [values]
 * @returns {{ boolean: Set<string>, value: Set<string> }}
 */
export function flagSchema(booleans = [], values = []) {
  return { boolean: new Set(booleans), value: new Set(values) };
}

/**
 * Merge schemas; a flag that is boolean in one and value-taking in another belongs to neither.
 *
 * @param {Array<{ boolean: Set<string>, value: Set<string> }>} schemas
 */
export function mergeFlagSchemas(schemas) {
  const booleans = new Set(schemas.flatMap((s) => [...s.boolean]));
  const values = new Set(schemas.flatMap((s) => [...s.value]));
  return flagSchema(
    [...booleans].filter((f) => !values.has(f)),
    [...values].filter((f) => !booleans.has(f)),
  );
}

/**
 * Parse argv into `{ _: positionals, [flag]: value }` using the schema for the command named so far.
 *
 * `schemaFor(positionals)` is called per flag with the positionals seen before it. Boolean flags take
 * no argument (`--flag=false|0|no|off` turns one off). Value flags and unknown flags take `--flag=value`
 * or the next token unless it starts with `--`; a value flag without one is `""`, an unknown flag is
 * `true`. `-h` and `--help` set `help` only where they are not consumed as a value. `--` ends flags.
 * `onUnknown(name, positionals)` runs for each flag outside the schema and may throw to reject it.
 * The non-enumerable `_at` lists each positional's index in `args`.
 *
 * @param {string[]} args
 * @param {(positionals: string[]) => { boolean: Set<string>, value: Set<string> }} schemaFor
 * @param {{ onUnknown?: (name: string, positionals: string[]) => void }} [options]
 * @returns {Record<string, any> & { _: string[], _at: number[] }}
 */
export function parseCliFlags(args, schemaFor, { onUnknown } = {}) {
  /** @type {Record<string, any> & { _: string[], _at: number[] }} */
  const opts = Object.defineProperty({ _: [] }, "_at", { value: [], enumerable: false });
  for (let i = 0; i < args.length; i += 1) {
    const a = String(args[i]);
    if (a === "--") {
      for (let j = i + 1; j < args.length; j += 1) {
        opts._.push(String(args[j]));
        opts._at.push(j);
      }
      break;
    }
    if (a === "-h") {
      opts.help = true;
      continue;
    }
    if (!a.startsWith("--")) {
      opts._.push(a);
      opts._at.push(i);
      continue;
    }
    const eq = a.indexOf("=");
    const name = eq === -1 ? a.slice(2) : a.slice(2, eq);
    const inline = eq === -1 ? undefined : a.slice(eq + 1);
    const schema = schemaFor(opts._);
    if (schema.boolean.has(name)) {
      opts[name] = inline === undefined || !FALSE_VALUES.has(inline.toLowerCase());
      continue;
    }
    if (onUnknown && !schema.value.has(name)) onUnknown(name, opts._);
    if (inline !== undefined) {
      opts[name] = inline;
      continue;
    }
    const nxt = args[i + 1];
    if (nxt !== undefined && !String(nxt).startsWith("--")) {
      opts[name] = String(nxt);
      i += 1;
    } else {
      opts[name] = schema.value.has(name) ? "" : true;
    }
  }
  return opts;
}

const OKF_GLOBAL_FLAGS = flagSchema(["json", "help"], ["bundle"]);
const OKF_ACTION_FLAGS = {
  validate: flagSchema(["strict"], ["now"]),
  scan: flagSchema(["current", "stale", "deprecated", "unverified"], ["scope", "type", "tag", "grep", "now"]),
  migrate: flagSchema(["dry-run"], ["offset", "now"]),
  kc: flagSchema(["dry-run", "include-specs"], ["manifest", "project", "location", "entry-group"]),
};
const OKF_SCHEMAS = new Map(
  Object.entries(OKF_ACTION_FLAGS).map(([action, schema]) => [action, mergeFlagSchemas([OKF_GLOBAL_FLAGS, schema])]),
);
const OKF_ANY_ACTION = mergeFlagSchemas([OKF_GLOBAL_FLAGS, ...Object.values(OKF_ACTION_FLAGS)]);

/**
 * Flag schema for `okf <action>` given the positionals seen so far (action first).
 *
 * @param {string[]} positionals
 */
export function okfFlagSchema(positionals) {
  return OKF_SCHEMAS.get(positionals[0]) || OKF_ANY_ACTION;
}

function configuredBundleRoot(base) {
  for (const agentsDir of [".agents", "_agents"]) {
    try {
      const setup = JSON.parse(fs.readFileSync(path.join(base, agentsDir, "setup-state.json"), "utf8"));
      const rel = String(setup?.bundle_root || "").trim().replace(/^\/+|\/+$/g, "");
      if (rel && !path.isAbsolute(rel) && !rel.split(/[/\\]/).includes("..")) return rel;
    } catch {
      // Missing or unreadable setup state: fall back to the conventional roots.
    }
  }
  return null;
}

/**
 * Resolve the bundle a command targets: a workspace's configured `bundle_root`
 * (`.agents/setup-state.json`), then `.agents/bundles`, then `_agents/bundles`, else the path itself.
 *
 * @param {string | undefined | null} rawTarget
 * @param {string} [cwd]
 */
export function resolveTargetBundleDir(rawTarget, cwd = process.cwd()) {
  const base = rawTarget ? path.resolve(cwd, String(rawTarget)) : path.resolve(cwd);
  const configured = configuredBundleRoot(base);
  for (const rel of [configured, ".agents/bundles", "_agents/bundles"]) {
    if (!rel) continue;
    const candidate = path.join(base, rel);
    if (fs.existsSync(candidate) && fs.statSync(candidate).isDirectory()) return candidate;
  }
  return base;
}

const HELP = `flow-okf — Zero-install Open Knowledge Format v0.3 & Knowledge Catalog CLI

Usage:
  flow-okf validate [<bundle-dir>] [--strict] [--now <rfc3339>] [--json]
  flow-okf scan [<bundle-dir>] [--scope knowledge|product|research|spec] [--type <t>] [--tag <t>] [--grep <q>] [--current] [--stale] [--deprecated] [--unverified] [--now <rfc3339>] [--json]
  flow-okf migrate [<bundle-dir>] [--dry-run] [--offset <tz>] [--now <rfc3339>] [--json]
  flow-okf kc init [<bundle-dir>] [--project <id>] [--location <loc>] [--entry-group <id>] [--manifest <path>] [--dry-run] [--json]
  flow-okf kc push [<bundle-dir>] [--project <id>] [--location <loc>] [--entry-group <id>] [--manifest <path>] [--include-specs] [--dry-run] [--json]
  flow-okf kc pull [<bundle-dir>] [--project <id>] [--location <loc>] [--entry-group <id>] [--manifest <path>] [--dry-run] [--json]
`;

/**
 * Execute an `okf` command (`validate`, `scan`, `migrate`, or `kc <init|push|pull>`).
 *
 * @param {string[]} argv
 * @param {{ cwd?: string, env?: NodeJS.ProcessEnv }} [ctx]
 * @returns {Promise<{ data: any, text: string, json: boolean, exitCode: number }>}
 */
export async function executeOkfCli(argv, ctx = {}) {
  const cwd = ctx.cwd || process.cwd();
  const env = ctx.env || process.env;
  const opts = parseCliFlags(argv, okfFlagSchema);
  const wantJson = Boolean(opts.json);
  const action = opts._[0];

  if (!action || action === "help" || opts.help) {
    return { data: HELP, text: HELP, json: false, exitCode: 0 };
  }

  if (action === "validate") {
    const bundleDir = resolveTargetBundleDir(opts.bundle || opts._[1], cwd);
    const report = okfMod.validateOkfBundle(bundleDir, {
      strict: Boolean(opts.strict),
      now: opts.now,
    });
    return {
      data: report,
      text: okfMod.formatOkfValidationText(report),
      json: wantJson,
      exitCode: report.exitCode,
    };
  }

  if (action === "scan") {
    const bundleDir = resolveTargetBundleDir(opts.bundle || opts._[1], cwd);
    const report = okfMod.scanOkfBundle(bundleDir, {
      scope: opts.scope || null,
      type: opts.type || null,
      tag: opts.tag || null,
      grep: opts.grep || null,
      current: Boolean(opts.current),
      stale: Boolean(opts.stale),
      deprecated: Boolean(opts.deprecated),
      unverified: Boolean(opts.unverified),
      now: opts.now,
    });
    return {
      data: report,
      text: okfMod.formatOkfScanText(report),
      json: wantJson,
      exitCode: 0,
    };
  }

  if (action === "migrate") {
    const bundleDir = resolveTargetBundleDir(opts.bundle || opts._[1], cwd);
    const report = okfMod.migrateOkfBundle(bundleDir, {
      dryRun: Boolean(opts["dry-run"]),
      defaultOffset: opts.offset ? String(opts.offset) : "Z",
      now: opts.now,
    });
    const repoRewrites = report.changes.filter((c) => c.action === "rewrote_workspace_path_to_repo_uri").length;
    const text = [
      `${report.dry_run ? "[dry-run] " : ""}Migrated ${report.updated_files.length} file(s) in ${report.bundle} (errors: ${report.validation.errors}, warnings: ${report.validation.warnings}, lost trust I204: ${report.lost_trust_concepts.length}, repo: rewrites: ${repoRewrites}, unresolved paths: ${report.unresolved_paths.length}).`,
      ...report.unresolved_paths.map((u) => `unresolved: ${u.path} ${u.field} ${JSON.stringify(u.value)}`),
    ].join("\n");
    return {
      data: report,
      text,
      json: wantJson,
      exitCode: report.ok ? 0 : 1,
    };
  }

  if (action === "kc") {
    const sub = opts._[1];
    const bundleDir = resolveTargetBundleDir(opts.bundle || opts._[2], cwd);
    const common = {
      bundleDir,
      catalogYamlPath: opts.manifest ? path.resolve(cwd, String(opts.manifest)) : null,
      project: opts.project ? String(opts.project) : null,
      location: opts.location ? String(opts.location) : null,
      entryGroup: opts["entry-group"] ? String(opts["entry-group"]) : undefined,
      dryRun: Boolean(opts["dry-run"]),
      env,
    };
    if (sub === "init") {
      const data = await kcMod.initKnowledgeCatalog(common);
      const text = `${data.dry_run ? "[dry-run] " : ""}Initialized Knowledge Catalog scope kb.${data.project}.${data.location}.${data.entry_group} -> ${data.manifest_path}`;
      return { data, text, json: wantJson, exitCode: 0 };
    }
    if (sub === "push") {
      const data = await kcMod.pushBundleToKnowledgeCatalog({
        ...common,
        includeSpecs: opts["include-specs"] === undefined ? undefined : String(opts["include-specs"]).toLowerCase() !== "false",
      });
      const text = data.dry_run
        ? `[dry-run] Planned ${data.entries_planned} Knowledge Catalog entry push(es) (${data.skipped.length} skipped) for kb.${data.project}.${data.location}.${data.entry_group}.`
        : `Pushed Knowledge Catalog entries to kb.${data.project}.${data.location}.${data.entry_group}: ${data.created.length} created, ${data.updated.length} updated (${data.skipped.length} skipped).`;
      return { data, text, json: wantJson, exitCode: 0 };
    }
    if (sub === "pull") {
      const data = await kcMod.pullBundleFromKnowledgeCatalog(common);
      const text = `${data.dry_run ? "[dry-run] " : ""}Pulled ${data.files.length} OKF document(s) from kb.${data.project}.${data.location}.${data.entry_group} into ${data.bundle}.`;
      return { data, text, json: wantJson, exitCode: 0 };
    }
    throw new Error(`Unknown 'kc' action '${sub || ""}'. Expected 'init', 'push', or 'pull'.`);
  }

  throw new Error(`Unknown okf action '${action}'. Expected 'validate', 'scan', 'migrate', or 'kc'.`);
}

const isEntrypoint = (() => {
  try {
    return Boolean(process.argv[1]) && fs.realpathSync(process.argv[1]) === fs.realpathSync(fileURLToPath(import.meta.url));
  } catch {
    return false;
  }
})();

if (isEntrypoint) {
  executeOkfCli(process.argv.slice(2))
    .then(({ data, text, json, exitCode }) => {
      if (json) {
        process.stdout.write(`${JSON.stringify(data, null, 2)}\n`);
      } else {
        process.stdout.write(text.endsWith("\n") ? text : `${text}\n`);
      }
      process.exitCode = exitCode;
    })
    .catch((err) => {
      const wantJson = process.argv.includes("--json");
      const msg = err instanceof Error ? err.message : String(err);
      if (wantJson) {
        process.stderr.write(`${JSON.stringify({ ok: false, error: msg })}\n`);
      } else {
        process.stderr.write(`flow-okf error: ${msg}\n`);
      }
      process.exitCode = 2;
    });
}
