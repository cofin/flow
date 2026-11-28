#!/usr/bin/env node
/**
 * Install the Flow Studio extension (`cofin.flow-studio`) through each editor's own CLI
 * (`code --install-extension <vsix>`). Run inside a Remote-SSH / WSL / container terminal, the
 * `code` on PATH is the remote CLI, so the extension lands on the remote host where it runs.
 *
 * The `.vsix` comes from `--vsix <path>`, a local `make vsix` build in `dist/`, or the GitHub
 * release matching this version (checked against the release's `.sha256`).
 */

import { spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const EXT_DIR = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(EXT_DIR, "..");
const RELEASE_BASE_URL = "https://github.com/cofin/flow/releases/download";

export const EDITOR_CLIS = Object.freeze({
  vscode: "code",
  "vscode-insiders": "code-insiders",
  cursor: "cursor",
  windsurf: "windsurf",
  positron: "positron",
});

/**
 * @param {string[]} argv
 */
export function parseArgs(argv) {
  const opts = { target: "auto", vsix: "", ifNeeded: false, updateOnly: false, dryRun: false, quiet: false, help: false };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--target" && argv[i + 1]) opts.target = argv[++i].toLowerCase();
    else if (arg.startsWith("--target=")) opts.target = arg.slice("--target=".length).toLowerCase();
    else if (arg === "--vsix" && argv[i + 1]) opts.vsix = path.resolve(argv[++i]);
    else if (arg.startsWith("--vsix=")) opts.vsix = path.resolve(arg.slice("--vsix=".length));
    else if (arg === "--if-needed") opts.ifNeeded = true;
    else if (arg === "--update-only") opts.updateOnly = true;
    else if (arg === "--dry-run") opts.dryRun = true;
    else if (arg === "--quiet" || arg === "-q") opts.quiet = true;
    else if (arg === "--help" || arg === "-h") opts.help = true;
  }
  return opts;
}

export const USAGE = `Usage: flow-studio-vscode [options]

Install the Flow Studio extension (cofin.flow-studio) with each editor's CLI.
Run it from a Remote/WSL terminal to install on that remote host.

Options:
  --target <name>   auto (default: every editor CLI on PATH), vscode, vscode-insiders, cursor, windsurf, positron
  --vsix <path>     Install this .vsix instead of the local build or GitHub release
  --if-needed       Skip editors that already have this version
  --update-only     Only update editors that already have cofin.flow-studio installed
  --dry-run         Print the planned editor commands without running them
  --quiet, -q       Suppress output
  --help, -h        Show this help
`;

export function readManifest() {
  const pkg = JSON.parse(fs.readFileSync(path.join(EXT_DIR, "package.json"), "utf8"));
  return { extensionId: `${pkg.publisher}.${pkg.name}`.toLowerCase(), version: String(pkg.version) };
}

/**
 * Resolve an executable on PATH without spawning a shell.
 *
 * @param {string} name
 * @param {NodeJS.ProcessEnv} [env]
 * @returns {string | null}
 */
export function findOnPath(name, env = process.env) {
  const exts = process.platform === "win32" ? (env.PATHEXT || ".EXE;.CMD;.BAT").split(";") : [""];
  for (const dir of String(env.PATH || "").split(path.delimiter)) {
    if (!dir) continue;
    for (const ext of exts) {
      const candidate = path.join(dir, `${name}${ext}`);
      try {
        fs.accessSync(candidate, fs.constants.X_OK);
        if (fs.statSync(candidate).isFile()) return candidate;
      } catch {
        // Not here.
      }
    }
  }
  return null;
}

/**
 * Editor CLIs to install into.
 *
 * @param {string} target
 * @param {NodeJS.ProcessEnv} [env]
 * @returns {{ editor: string, cli: string }[]}
 */
export function resolveEditorClis(target = "auto", env = process.env) {
  const names = target === "auto" || target === "all" ? Object.keys(EDITOR_CLIS) : [target];
  const found = [];
  for (const editor of names) {
    const bin = EDITOR_CLIS[editor];
    if (!bin) throw new Error(`Unknown --target '${editor}'. Expected one of: auto, ${Object.keys(EDITOR_CLIS).join(", ")}`);
    const cli = findOnPath(bin, env);
    if (cli) found.push({ editor, cli });
  }
  return found;
}

function runCli(cli, args) {
  return spawnSync(cli, args, {
    encoding: "utf8",
    timeout: 120_000,
    windowsHide: true,
    shell: process.platform === "win32",
  });
}

/**
 * Installed version of `extensionId` for one editor CLI, or null when absent.
 *
 * @param {string} cli
 * @param {string} extensionId
 */
export function installedVersion(cli, extensionId) {
  const res = runCli(cli, ["--list-extensions", "--show-versions"]);
  if (res.status !== 0) return null;
  for (const line of String(res.stdout || "").split(/\r?\n/)) {
    const [id, version] = line.trim().split("@");
    if (id && id.toLowerCase() === extensionId) return version || "";
  }
  return null;
}

/**
 * Locate or download the `.vsix` for `version`.
 *
 * @param {{ vsix?: string, version: string }} options
 */
export async function resolveVsix({ vsix = "", version }) {
  if (vsix) {
    if (!fs.existsSync(vsix)) throw new Error(`.vsix not found: ${vsix}`);
    return vsix;
  }
  const fileName = `flow-studio-${version}.vsix`;
  const localBuild = path.join(REPO_ROOT, "dist", fileName);
  if (fs.existsSync(localBuild)) {
    if (fs.existsSync(`${localBuild}.sha256`)) verifyChecksum(localBuild, fs.readFileSync(`${localBuild}.sha256`, "utf8"));
    return localBuild;
  }

  const cacheDir = userCacheDir();
  const cached = path.join(cacheDir, fileName);
  const url = `${RELEASE_BASE_URL}/v${version}/${fileName}`;
  const expected = await download(`${url}.sha256`);
  if (isPrivateFile(cached)) {
    try {
      verifyChecksum(cached, expected.toString("utf8"));
      return cached;
    } catch {
      // Stale or damaged cache entry; download again below.
    }
  }
  fs.rmSync(cached, { force: true });
  const bytes = await download(url);
  const tmp = `${cached}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, bytes, { mode: 0o600, flag: "wx" });
  try {
    verifyChecksum(tmp, expected.toString("utf8"));
  } catch (err) {
    fs.rmSync(tmp, { force: true });
    throw err;
  }
  fs.renameSync(tmp, cached);
  return cached;
}

async function download(url) {
  const res = await fetch(url, { redirect: "follow" });
  if (!res.ok) {
    throw new Error(`Could not download ${url} (${res.status}). Build one locally with 'make vsix'.`);
  }
  return Buffer.from(await res.arrayBuffer());
}

/**
 * Throw unless `filePath` matches the SHA-256 in a `sha256sum`-style line.
 *
 * @param {string} filePath
 * @param {string} checksumText
 */
export function verifyChecksum(filePath, checksumText) {
  const expected = String(checksumText || "").trim().split(/\s+/)[0]?.toLowerCase() || "";
  if (!/^[0-9a-f]{64}$/.test(expected)) throw new Error(`Malformed checksum for ${path.basename(filePath)}`);
  const actual = crypto.createHash("sha256").update(fs.readFileSync(filePath)).digest("hex");
  if (actual !== expected) throw new Error(`Checksum mismatch for ${path.basename(filePath)}; refusing to install.`);
}

/**
 * Per-user download cache (`$XDG_CACHE_HOME/flow/vsix`, `~/.cache/flow/vsix`, or `%LOCALAPPDATA%\flow\vsix`),
 * created owner-only so no other local account can plant a `.vsix` the installer would pick up.
 */
export function userCacheDir(env = process.env) {
  const base =
    process.platform === "win32"
      ? env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local")
      : env.XDG_CACHE_HOME || path.join(os.homedir(), ".cache");
  const dir = path.join(base, "flow", "vsix");
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  if (process.platform !== "win32") {
    const st = fs.statSync(dir);
    if (st.uid !== process.getuid?.() || (st.mode & 0o077) !== 0) {
      throw new Error(`Refusing to use ${dir}: it must be owned by you and not accessible to others (chmod 700).`);
    }
  }
  return dir;
}

/** A cached file is reused only when it is a regular file owned by this user and not group/world-writable. */
function isPrivateFile(filePath) {
  let st;
  try {
    st = fs.lstatSync(filePath);
  } catch {
    return false;
  }
  if (!st.isFile()) return false;
  if (process.platform === "win32") return true;
  return st.uid === process.getuid?.() && (st.mode & 0o022) === 0;
}

/**
 * Install or update Flow Studio in every resolved editor.
 *
 * @param {ReturnType<typeof parseArgs>} opts
 * @param {NodeJS.ProcessEnv} [env]
 */
export async function installFlowStudioExtension(opts, env = process.env) {
  const { extensionId, version } = readManifest();
  const plan = [];
  for (const { editor, cli } of resolveEditorClis(opts.target, env)) {
    const current = opts.ifNeeded || opts.updateOnly ? installedVersion(cli, extensionId) : null;
    if (opts.updateOnly && current === null) continue;
    if (opts.ifNeeded && current === version) {
      plan.push({ editor, cli, action: "up-to-date" });
      continue;
    }
    plan.push({ editor, cli, action: "install" });
  }

  const pending = plan.filter((p) => p.action === "install");
  if (pending.length === 0 || opts.dryRun) {
    return { extensionId, version, vsix: null, results: plan };
  }

  const vsix = await resolveVsix({ vsix: opts.vsix, version });
  for (const item of pending) {
    const res = runCli(item.cli, ["--install-extension", vsix, "--force"]);
    item.action = res.status === 0 ? "installed" : "failed";
    if (res.status !== 0) item.error = String(res.stderr || res.stdout || "").trim();
  }
  return { extensionId, version, vsix, results: plan };
}

function isDirectInvocation(argv1 = process.argv[1]) {
  if (!argv1) return false;
  try {
    return fs.realpathSync(argv1) === fs.realpathSync(fileURLToPath(import.meta.url));
  } catch {
    return false;
  }
}

if (isDirectInvocation()) {
  const opts = parseArgs(process.argv.slice(2));
  if (opts.help) {
    process.stdout.write(USAGE);
    process.exit(0);
  }
  try {
    const result = await installFlowStudioExtension(opts);
    if (opts.dryRun) {
      process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
    } else if (!opts.quiet) {
      for (const item of result.results) {
        const detail = item.error ? `: ${item.error}` : "";
        process.stdout.write(`[flow-studio] ${item.editor} (${item.cli}): ${item.action}${detail}\n`);
      }
      if (result.results.length === 0) {
        process.stdout.write("[flow-studio] No editor CLI found on PATH (code, cursor, windsurf, positron).\n");
      }
    }
    if (result.results.some((r) => r.action === "failed")) process.exit(1);
  } catch (err) {
    if (!opts.quiet) process.stderr.write(`[flow-studio] ${err instanceof Error ? err.message : String(err)}\n`);
    process.exit(1);
  }
}
