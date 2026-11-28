#!/usr/bin/env node
/**
 * Bundle the Flow Studio extension into a single CommonJS file and package it as a `.vsix`.
 *
 *   node vscode-extension/build.mjs            # bundle into vscode-extension/dist/pkg
 *   node vscode-extension/build.mjs --package  # bundle, then write dist/flow-studio-<version>.vsix
 *
 * Requires the dev dependencies in vscode-extension/package.json (`npm ci --prefix vscode-extension`).
 */

import { spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const EXT_DIR = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(EXT_DIR, "..");
const STAGE_DIR = path.join(EXT_DIR, "dist", "pkg");
const WEB_SRC_DIR = path.join(REPO_ROOT, "sidecars", "studio", "web");
const WEB_ASSETS = ["index.html", "app.js", "host-bridge.js", "styles.css", "logo.svg", "favicon.svg"];
const STATIC_FILES = ["README.md", "icon.png", "logo.svg"];

const IMPORT_META_URL_SHIM = 'const __importMetaUrl = require("node:url").pathToFileURL(__filename).href;';

function vsixFileName(version) {
  return `flow-studio-${version}.vsix`;
}

async function bundle() {
  const { build } = await import("esbuild");
  fs.rmSync(STAGE_DIR, { recursive: true, force: true });
  fs.mkdirSync(path.join(STAGE_DIR, "web"), { recursive: true });

  await build({
    entryPoints: [path.join(EXT_DIR, "src", "extension.mjs")],
    outfile: path.join(STAGE_DIR, "extension.js"),
    bundle: true,
    platform: "node",
    format: "cjs",
    target: "node20",
    external: ["vscode"],
    define: { "import.meta.url": "__importMetaUrl" },
    banner: { js: IMPORT_META_URL_SHIM },
    minify: true,
    sourcemap: false,
    logLevel: "warning",
  });

  for (const name of WEB_ASSETS) {
    fs.copyFileSync(path.join(WEB_SRC_DIR, name), path.join(STAGE_DIR, "web", name));
  }
  for (const name of STATIC_FILES) {
    fs.copyFileSync(path.join(EXT_DIR, name), path.join(STAGE_DIR, name));
  }
  fs.copyFileSync(path.join(REPO_ROOT, "LICENSE"), path.join(STAGE_DIR, "LICENSE"));

  const manifest = JSON.parse(fs.readFileSync(path.join(EXT_DIR, "package.json"), "utf8"));
  delete manifest.devDependencies;
  delete manifest.scripts;
  manifest.main = "./extension.js";
  fs.writeFileSync(path.join(STAGE_DIR, "package.json"), `${JSON.stringify(manifest, null, 2)}\n`);
  return manifest;
}

function packageVsix(manifest) {
  const outDir = path.join(REPO_ROOT, "dist");
  fs.mkdirSync(outDir, { recursive: true });
  const outFile = path.join(outDir, vsixFileName(manifest.version));
  const vsceBin = path.join(EXT_DIR, "node_modules", ".bin", process.platform === "win32" ? "vsce.cmd" : "vsce");
  const res = spawnSync(vsceBin, ["package", "--no-dependencies", "--out", outFile], {
    cwd: STAGE_DIR,
    stdio: "inherit",
    shell: process.platform === "win32",
  });
  if (res.status !== 0) {
    throw new Error(`vsce package failed (exit ${res.status ?? "signal"})`);
  }
  const digest = crypto.createHash("sha256").update(fs.readFileSync(outFile)).digest("hex");
  fs.writeFileSync(`${outFile}.sha256`, `${digest}  ${path.basename(outFile)}\n`);
  return outFile;
}

const manifest = await bundle();
if (process.argv.includes("--package")) {
  const outFile = packageVsix(manifest);
  process.stdout.write(`[flow-studio] Packaged ${path.relative(REPO_ROOT, outFile)}\n`);
} else {
  process.stdout.write(`[flow-studio] Bundled ${path.relative(REPO_ROOT, STAGE_DIR)}\n`);
}
