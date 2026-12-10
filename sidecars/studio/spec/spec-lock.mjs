/**
 * Exclusive, reentrant, cross-process lockfile serializing spec mutations.
 */

import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";

const SLEEP_CELL = new Int32Array(new SharedArrayBuffer(4));

/** Lock paths this process holds, with their reentrancy depth and ownership token. */
const heldLocks = new Map();

/**
 * @param {number} ms
 */
function sleepSync(ms) {
  Atomics.wait(SLEEP_CELL, 0, 0, Math.max(1, Math.round(ms)));
}

/**
 * @param {number} pid
 * @returns {boolean}
 */
function isPidAlive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return /** @type {NodeJS.ErrnoException} */ (err)?.code === "EPERM";
  }
}

/**
 * Read a lockfile's raw content, parsed owner record, and mtime (`null` when absent).
 *
 * @param {string} filePath
 * @returns {{ raw: string, meta: Record<string, any> | null, mtimeMs: number } | null}
 */
function readLockFile(filePath) {
  try {
    const mtimeMs = fs.statSync(filePath).mtimeMs;
    const raw = fs.readFileSync(filePath, "utf8");
    let meta = null;
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object") meta = parsed;
    } catch {
      meta = null;
    }
    return { raw, meta, mtimeMs };
  } catch (err) {
    if (/** @type {NodeJS.ErrnoException} */ (err)?.code === "ENOENT") return null;
    throw err;
  }
}

/**
 * Create `filePath` exclusively (`wx`, `0600`) holding this process's owner record.
 * Returns `null` when the file already exists. A failed write closes and removes the new file.
 *
 * @param {string} filePath
 * @param {string} token
 * @returns {string | null} the written content
 */
function createExclusive(filePath, token) {
  let fd;
  try {
    fd = fs.openSync(filePath, "wx", 0o600);
  } catch (err) {
    if (/** @type {NodeJS.ErrnoException} */ (err)?.code === "EEXIST") return null;
    throw err;
  }
  const content = JSON.stringify({
    pid: process.pid,
    hostname: os.hostname(),
    acquired_at: new Date().toISOString(),
    token,
  });
  try {
    fs.writeSync(fd, content);
  } catch (err) {
    fs.closeSync(fd);
    fs.rmSync(filePath, { force: true });
    throw err;
  }
  fs.closeSync(fd);
  return content;
}

/**
 * Remove `filePath` only while it still carries `token`.
 *
 * @param {string} filePath
 * @param {string} token
 */
function removeIfOwned(filePath, token) {
  const current = readLockFile(filePath);
  if (current?.meta?.token === token) fs.rmSync(filePath, { force: true });
}

export class SpecMutationLock {
  /**
   * @param {string} lockPath
   * @param {{ timeoutMs?: number, staleMs?: number }} [options]
   */
  constructor(lockPath, { timeoutMs = 30_000, staleMs = 60_000 } = {}) {
    this.lockPath = lockPath;
    this.recoverPath = `${lockPath}.recover`;
    this.timeoutMs = timeoutMs;
    this.staleMs = staleMs;
  }

  /**
   * Run `fn` while holding the lock. Nested calls in the same process reuse the held lock.
   *
   * @template T
   * @param {() => T} fn
   * @returns {T}
   */
  run(fn) {
    const held = heldLocks.get(this.lockPath);
    if (held) {
      held.depth += 1;
      try {
        return fn();
      } finally {
        held.depth -= 1;
      }
    }
    const token = this.#acquire();
    heldLocks.set(this.lockPath, { depth: 1, token });
    try {
      return fn();
    } finally {
      heldLocks.delete(this.lockPath);
      removeIfOwned(this.lockPath, token);
    }
  }

  /**
   * A lock is stale when its owner process is gone from this host, or when neither its
   * `acquired_at` timestamp nor its mtime is within `staleMs`.
   *
   * @param {{ meta: Record<string, any> | null, mtimeMs: number }} info
   * @returns {boolean}
   */
  isStale(info) {
    const meta = info.meta;
    if (meta && Number.isInteger(meta.pid) && meta.hostname === os.hostname() && !isPidAlive(meta.pid)) {
      return true;
    }
    const stamped = meta ? Date.parse(String(meta.acquired_at || "")) : Number.NaN;
    const lastTouch = Number.isFinite(stamped) ? Math.max(stamped, info.mtimeMs) : info.mtimeMs;
    return Date.now() - lastTouch > this.staleMs;
  }

  #acquire() {
    const token = crypto.randomBytes(12).toString("hex");
    const deadline = Date.now() + this.timeoutMs;
    let delay = 5;
    for (;;) {
      if (createExclusive(this.lockPath, token) !== null) return token;
      const observed = readLockFile(this.lockPath);
      if (observed && this.isStale(observed) && this.#recover(observed)) continue;
      if (!observed) continue;
      if (Date.now() >= deadline) {
        const owner = observed.meta
          ? `pid ${observed.meta.pid} on ${observed.meta.hostname} since ${observed.meta.acquired_at}`
          : "an unknown owner";
        throw new Error(`Timed out after ${this.timeoutMs}ms waiting for spec lock ${this.lockPath} held by ${owner}.`);
      }
      sleepSync(delay / 2 + Math.random() * (delay / 2));
      delay = Math.min(delay * 2, 200);
    }
  }

  /**
   * Remove a stale lock under the exclusive `.recover` lock. The lock is removed only when it
   * still matches the stale snapshot, so a refreshed or replaced lock is never stolen.
   *
   * @param {{ raw: string, mtimeMs: number }} observed
   * @returns {boolean} `true` when the stale lock is gone
   */
  #recover(observed) {
    const token = crypto.randomBytes(12).toString("hex");
    if (createExclusive(this.recoverPath, token) === null) {
      this.#clearAbandonedRecover();
      return false;
    }
    try {
      const current = readLockFile(this.lockPath);
      if (!current) return true;
      if (current.raw !== observed.raw || current.mtimeMs !== observed.mtimeMs || !this.isStale(current)) return false;
      fs.rmSync(this.lockPath, { force: true });
      return true;
    } finally {
      removeIfOwned(this.recoverPath, token);
    }
  }

  /**
   * Clear a `.recover` lock left by a contender that died mid-recovery.
   */
  #clearAbandonedRecover() {
    const info = readLockFile(this.recoverPath);
    if (!info || !this.isStale(info)) return;
    const again = readLockFile(this.recoverPath);
    if (again && again.raw === info.raw && again.mtimeMs === info.mtimeMs) fs.rmSync(this.recoverPath, { force: true });
  }
}
