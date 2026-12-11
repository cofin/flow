/**
 * @fileoverview Installer and inspector for the global `flow` CLI shim (`~/.local/bin/flow`).
 */

import fs from "node:fs";
import os from "node:os";
import path from "node:path";

/**
 * @param {string} a
 * @param {string} b
 */
function samePath(a, b) {
  if (path.resolve(a) === path.resolve(b)) return true;
  try {
    return fs.realpathSync(a) === fs.realpathSync(b);
  } catch {
    return false;
  }
}

/**
 * Version from a Flow install's `package.json`, or `null` when unreadable.
 *
 * @param {string} root
 * @returns {string | null}
 */
function readInstallVersion(root) {
  try {
    const version = JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8")).version;
    return typeof version === "string" && version ? version : null;
  } catch {
    return null;
  }
}

/**
 * Installs and checks `~/.local/bin/flow` (or `flow.cmd` on Windows) pointing at `bin/flow.mjs`.
 */
export class CliShimInstaller {
  /**
   * @param {{ pluginRoot: string, env?: NodeJS.ProcessEnv }} options
   */
  constructor({ pluginRoot, env = process.env }) {
    this.pluginRoot = path.resolve(pluginRoot);
    this.env = env;
  }

  get binDir() {
    if (this.env.FLOW_CLI_BIN_DIR && String(this.env.FLOW_CLI_BIN_DIR).trim()) {
      return path.resolve(String(this.env.FLOW_CLI_BIN_DIR).trim());
    }
    const home = path.resolve(this.env.HOME || this.env.USERPROFILE || os.homedir());
    return path.join(home, ".local", "bin");
  }

  get shimPath() {
    return path.join(this.binDir, process.platform === "win32" ? "flow.cmd" : "flow");
  }

  get targetScript() {
    return path.join(this.pluginRoot, "bin", "flow.mjs");
  }

  /**
   * Report the `flow` shim:
   * - `exists`: a shim file or link is present at `shim_path`.
   * - `current` (alias `installed`): the shim runs this install.
   * - `target` / `target_version`: the script the shim runs and that install's version.
   * - `target_path` / `version`: this install's expected target and its version.
   * - `bin_dir` / `on_path`: the shim directory and whether it is on `PATH`.
   */
  status() {
    const shim = this.shimPath;
    const expected = this.targetScript;
    let exists = false;
    /** @type {string | null} */
    let target = null;
    try {
      const st = fs.lstatSync(shim);
      exists = true;
      if (st.isSymbolicLink()) {
        target = path.resolve(path.dirname(shim), fs.readlinkSync(shim));
        try {
          target = fs.realpathSync(target);
        } catch {
          // Dangling link: report the recorded target.
        }
      } else if (st.isFile()) {
        const quoted = [...fs.readFileSync(shim, "utf8").matchAll(/"([^"\r\n]+)"/g)].map((m) => m[1]);
        target = quoted.find((p) => path.basename(p) === "flow.mjs") || null;
      }
    } catch {
      // Absent or unreadable shim.
    }
    const current = Boolean(target) && samePath(/** @type {string} */ (target), expected);

    const pathSep = process.platform === "win32" ? ";" : ":";
    const pathDirs = String(this.env.PATH || "")
      .split(pathSep)
      .filter(Boolean)
      .map((dir) => path.resolve(dir));
    return {
      installed: current,
      exists,
      current,
      shim_path: shim,
      target,
      target_version: target ? readInstallVersion(path.dirname(path.dirname(target))) : null,
      target_path: expected,
      version: readInstallVersion(this.pluginRoot),
      bin_dir: this.binDir,
      on_path: pathDirs.includes(this.binDir),
    };
  }

  /**
   * Create or update `~/.local/bin/flow` linking to `bin/flow.mjs`.
   */
  install() {
    const target = this.targetScript;
    if (!fs.existsSync(target)) {
      throw new Error(`CLI script not found at ${target}`);
    }
    try {
      fs.chmodSync(target, 0o755);
    } catch {
      // Read-only mounts (EROFS / EPERM) may prevent chmod on the plugin script.
    }
    fs.mkdirSync(this.binDir, { recursive: true });
    const shim = this.shimPath;

    if (process.platform === "win32") {
      const cmdBody = `@echo off\r\n"${process.execPath}" "${target}" %*\r\n`;
      fs.writeFileSync(shim, cmdBody, "utf8");
      return { ...this.status(), installed: true, mode: "cmd" };
    }

    try {
      const existing = fs.lstatSync(shim);
      if (existing.isSymbolicLink() || existing.isFile()) {
        fs.unlinkSync(shim);
      }
    } catch {
      // Absent shim is expected on first install.
    }
    fs.symlinkSync(target, shim);
    return { ...this.status(), installed: true, mode: "symlink" };
  }
}
