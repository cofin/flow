#!/usr/bin/env node
/**
 * Build the self-contained Node ESM bundle for `yaml` (`eemeli/yaml` v2.x, YAML 1.2 Core Schema)
 * at `sidecars/studio/core/yaml.bundle.mjs` using an ephemeral temp directory so the plugin
 * repository keeps zero runtime `node_modules` and zero workstation path leaks.
 */

import { execFileSync, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(SCRIPT_DIR, "..", "..");
const OUT_FILE = path.join(REPO_ROOT, "sidecars", "studio", "core", "yaml.bundle.mjs");

const ENTRY_SRC = `
export {
  Document,
  Scalar,
  YAMLMap,
  YAMLSeq,
  isMap,
  isNode,
  isPair,
  isScalar,
  isSeq,
  parse,
  parseAllDocuments,
  parseDocument,
  stringify,
} from "yaml";
`;

const WORKSTATION_PATH_RE = /(?:\/Users\/|\/home\/[A-Za-z0-9._-]+\/|\/usr\/local\/google\/|\/google\/src\/|[A-Za-z]:\\Users\\)/;

function hasBinary(name) {
  const res = spawnSync(name, ["--version"], { stdio: "ignore" });
  return res.status === 0;
}

const env = {
  ...process.env,
  NPM_CONFIG_REGISTRY: process.env.NPM_CONFIG_REGISTRY || "https://registry.npmjs.org",
};

const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "flow-okf-yaml-"));
try {
  fs.writeFileSync(
    path.join(tmpDir, "package.json"),
    JSON.stringify({ name: "flow-okf-yaml-build", private: true, type: "module" }, null, 2),
    "utf8",
  );
  fs.writeFileSync(path.join(tmpDir, "entry.mjs"), ENTRY_SRC, "utf8");

  if (hasBinary("bun")) {
    execFileSync("bun", ["add", "yaml@^2.6.0"], {
      cwd: tmpDir,
      env,
      stdio: "inherit",
    });
    execFileSync(
      "bun",
      [
        "build",
        path.join(tmpDir, "entry.mjs"),
        "--target=node",
        "--format=esm",
        "--minify",
        `--outfile=${OUT_FILE}`,
      ],
      { cwd: tmpDir, env, stdio: "inherit" },
    );
  } else {
    execFileSync("npm", ["install", "--no-audit", "--no-fund", "yaml@^2.6.0", "esbuild"], {
      cwd: tmpDir,
      env,
      stdio: "inherit",
    });
    const esbuildBin = path.join(
      tmpDir,
      "node_modules",
      ".bin",
      process.platform === "win32" ? "esbuild.cmd" : "esbuild",
    );
    execFileSync(
      esbuildBin,
      [
        path.join(tmpDir, "entry.mjs"),
        "--bundle",
        "--format=esm",
        "--platform=node",
        "--target=node20",
        "--minify",
        "--legal-comments=none",
        `--outfile=${OUT_FILE}`,
      ],
      { cwd: tmpDir, env, stdio: "inherit" },
    );
  }

  let bundled = fs.readFileSync(OUT_FILE, "utf8");
  // Strip any bundler comment lines that might mention temp paths
  bundled = bundled
    .split("\n")
    .filter((line) => !line.trimStart().startsWith("// "))
    .join("\n");
  fs.writeFileSync(OUT_FILE, `// Bundled eemeli/yaml (ISC License) for Flow OKF v0.3 YAML 1.2 Core Schema\n${bundled}`, "utf8");

  const checkContent = fs.readFileSync(OUT_FILE, "utf8");
  if (WORKSTATION_PATH_RE.test(checkContent)) {
    throw new Error(`Bundled ${OUT_FILE} contains a workstation path match!`);
  }

  const stat = fs.statSync(OUT_FILE);
  process.stdout.write(`Built ${path.relative(REPO_ROOT, OUT_FILE)} (${stat.size} bytes)\n`);
} finally {
  fs.rmSync(tmpDir, { recursive: true, force: true });
}
