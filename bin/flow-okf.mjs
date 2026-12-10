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

const BOOLEAN_FLAGS = new Set([
  "json",
  "strict",
  "dry-run",
  "include-specs",
  "current",
  "stale",
  "deprecated",
  "unverified",
  "help",
]);

function parseArgs(args) {
  /** @type {Record<string, any>} */
  const opts = { _: [] };
  for (let i = 0; i < args.length; i += 1) {
    const a = String(args[i]);
    if (a === "-h") {
      opts.help = true;
      continue;
    }
    if (!a.startsWith("--")) {
      opts._.push(a);
      continue;
    }
    const stripped = a.slice(2);
    if (stripped.includes("=")) {
      const [k, ...rest] = stripped.split("=");
      opts[k] = rest.join("=");
      continue;
    }
    const nxt = args[i + 1];
    if (!BOOLEAN_FLAGS.has(stripped) && nxt !== undefined && !String(nxt).startsWith("--")) {
      opts[stripped] = nxt;
      i += 1;
    } else {
      opts[stripped] = true;
    }
  }
  return opts;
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
  const opts = parseArgs(argv);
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
    const text = `${report.dry_run ? "[dry-run] " : ""}Migrated ${report.updated_files.length} file(s) in ${report.bundle} (errors: ${report.validation.errors}, warnings: ${report.validation.warnings}, lost trust I204: ${report.lost_trust_concepts.length}).`;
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
        includeSpecs: Boolean(opts["include-specs"]),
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
