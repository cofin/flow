/**
 * @fileoverview Fast Chapter Check audit for `knowledge/workflow.md`: slow build targets and
 * `make` targets with no rule in the workspace Makefile (read statically, never run).
 */

import fs from "node:fs";
import path from "node:path";

import { parseFrontmatter } from "../core/frontmatter.mjs";
import { escapeRegExp } from "../knowledge/okf-v03.mjs";

export const DEFAULT_SLOW_CHECK_TARGETS = Object.freeze(["check", "lint-all", "*-wheel-check", "db-conformance"]);
const TARGET_RUNNERS = new Set(["make", "just", "task"]);
const SCRIPT_RUNNERS = new Set(["npm", "pnpm", "yarn", "bun"]);
const FAST_CHECK_LABEL_RE = /fast[\s-]+chapter[\s-]+(?:check|gate)/i;
const MAKE_TARGET_RE = /^[\w./+-]+$/;
const DEFAULT_MAKEFILES = Object.freeze(["GNUmakefile", "makefile", "Makefile"]);
const MAX_MAKEFILES = 32;
const MAKE_VALUE_OPTIONS = new Set([
  "-C", "-E", "-I", "-W", "-f", "-o", "--assume-new", "--assume-old", "--directory", "--eval", "--file",
  "--include-dir", "--makefile", "--new-file", "--old-file", "--what-if",
]);
const MAKE_NUMBER_OPTIONS = new Set(["-j", "-l", "--jobs", "--load-average", "--max-load"]);

/**
 * Predicate matching a build target against `slow_check_targets` globs (`*` wildcard).
 *
 * @param {string[]} targets
 * @returns {(target: string) => boolean}
 */
export function slowTargetMatcher(targets) {
  const patterns = targets.map((t) => new RegExp(`^${t.split("*").map((s) => escapeRegExp(s)).join(".*")}$`));
  return (target) => patterns.some((re) => re.test(target));
}

/** Split simple shell commands without interpreting separators or comments inside words. */
function* commandWords(command) {
  let quote = "";
  let word = "";
  let words = [];
  for (let i = 0; i < command.length; i++) {
    const c = command[i];
    if (c === "\\" && quote !== "'") {
      word += command.slice(i, i + 2);
      i++;
    } else if (quote) {
      if (c === quote) quote = "";
      word += c;
    } else if (c === "'" || c === '"') {
      quote = c;
      word += c;
    } else if (c === "#" && !word) {
      break;
    } else if (/\s|[;&|]/.test(c)) {
      if (word) words.push(word);
      word = "";
      if (words.length && ";&|".includes(c)) {
        yield words;
        words = [];
      }
    } else {
      word += c;
    }
  }
  if (word) words.push(word);
  if (words.length) yield words;
}

/**
 * Build-tool targets a shell command runs: `make a b`, `just a`, `task a`, `npm run a`, `pnpm a`.
 *
 * @param {string} command
 * @returns {string[]}
 */
export function commandTargets(command) {
  const out = [];
  for (const words of commandWords(String(command || ""))) {
    for (let i = 0; i < words.length; i += 1) {
      const runner = words[i];
      if (runner === "make") {
        out.push(...parseMakeArgs(words.slice(i + 1)).targets);
        break;
      }
      if (TARGET_RUNNERS.has(runner)) {
        out.push(...words.slice(i + 1).filter((w) => !w.startsWith("-") && !w.includes("=")));
        break;
      }
      if (SCRIPT_RUNNERS.has(runner)) {
        const rest = words.slice(i + 1).filter((w) => !w.startsWith("-"));
        const script = rest[0] === "run" ? rest[1] : rest[0];
        if (script && !["install", "ci", "exec", "x", "dlx"].includes(script)) out.push(script);
        break;
      }
    }
  }
  return out;
}

/** Inline code spans that look like commands (contain a space). */
function codeSpans(line) {
  return [...line.matchAll(/`([^`]+)`/g)].map((m) => m[1].trim()).filter((s) => s.includes(" "));
}

/** Text after the label's first `:` (`# fast chapter check (< 60s): make lint` -> `make lint`). */
function afterLabel(line) {
  const idx = line.indexOf(":", line.search(FAST_CHECK_LABEL_RE));
  return idx === -1 ? "" : line.slice(idx + 1).trim();
}

/**
 * Commands in `workflow.md`: every fenced line (labelled comment lines contribute their text after
 * `:`) and every inline code span with a space; `fast` holds the Fast Chapter Check commands, from a
 * `fast chapter check|gate` labelled line or the body of a heading with that name.
 *
 * @param {string} text
 * @returns {{ fast: string[], all: string[] }}
 */
function workflowCommands(text) {
  const parsed = parseFrontmatter(text);
  const fast = [];
  const all = [];
  let fence = null;
  let fastLevel = 0;
  for (const raw of parsed.body.split("\n")) {
    const line = raw.replace(/\r$/, "");
    const fenceMatch = line.match(/^\s*(`{3,}|~{3,})/);
    if (fenceMatch) {
      if (fence === null) fence = fenceMatch[1];
      else if (fenceMatch[1].startsWith(fence)) fence = null;
      continue;
    }
    if (fence === null) {
      const heading = line.match(/^(#{1,6})\s+(.*)$/);
      if (heading) {
        const level = heading[1].length;
        if (fastLevel && level <= fastLevel) fastLevel = 0;
        if (FAST_CHECK_LABEL_RE.test(heading[2])) fastLevel = level;
        continue;
      }
      const labelled = FAST_CHECK_LABEL_RE.test(line) ? codeSpans(afterLabel(line)) : [];
      const spans = codeSpans(line);
      all.push(...spans);
      fast.push(...(labelled.length > 0 ? labelled : fastLevel ? spans : []));
      continue;
    }
    const trimmed = line.trim();
    if (!trimmed) continue;
    let cmd = trimmed;
    if (trimmed.startsWith("#")) {
      cmd = afterLabel(trimmed) || (trimmed.includes(":") ? trimmed.slice(trimmed.indexOf(":") + 1).trim() : "");
      if (!cmd) continue;
    }
    all.push(cmd);
    if (fastLevel || (trimmed.startsWith("#") && FAST_CHECK_LABEL_RE.test(trimmed))) fast.push(cmd);
  }
  const uniq = (xs) => [...new Set(xs)];
  return { fast: uniq(fast), all: uniq(all) };
}

/**
 * Makefile, `-C` use, and targets in `make` arguments. Options that take a value consume it
 * (`-f file`, `-ofile`, `--file=file`); `-j`/`-l` consume a following number.
 *
 * @param {string[]} args words after `make`
 * @returns {{ makefile: string | null, directory: boolean, targets: string[] }}
 */
function parseMakeArgs(args) {
  let makefile = null;
  let directory = false;
  const targets = [];
  for (let i = 0; i < args.length; i += 1) {
    const w = args[i];
    let option = null;
    let value = "";
    if (MAKE_VALUE_OPTIONS.has(w)) {
      option = w;
      value = args[i + 1] ?? "";
      i += 1;
    } else if (MAKE_NUMBER_OPTIONS.has(w)) {
      if (/^\d/.test(args[i + 1] ?? "")) i += 1;
      continue;
    } else if (w.startsWith("--") && w.includes("=")) {
      option = w.slice(0, w.indexOf("="));
      value = w.slice(w.indexOf("=") + 1);
    } else if (/^-[CEIWfo]./.test(w)) {
      option = w.slice(0, 2);
      value = w.slice(2);
    }
    if (option === null) {
      if (!w.startsWith("-") && !w.includes("=")) targets.push(w);
    } else if (["-f", "--file", "--makefile"].includes(option)) {
      makefile = value;
    } else if (["-C", "--directory"].includes(option)) {
      directory = true;
    }
  }
  return { makefile, directory, targets };
}

/**
 * `make` invocations in a command with their literal targets. `-f <file>` names the Makefile;
 * invocations with `-C`, a non-literal `-f`, or targets holding shell expansions are not checkable.
 *
 * @param {string} command
 * @returns {Array<{ makefile: string | null, target: string }>}
 */
function makeInvocations(command) {
  const out = [];
  for (const words of commandWords(String(command || ""))) {
    const at = words.indexOf("make");
    if (at === -1) continue;
    const { makefile, directory, targets } = parseMakeArgs(words.slice(at + 1));
    if (directory) continue;
    if (makefile !== null && (!MAKE_TARGET_RE.test(makefile) || path.isAbsolute(makefile) || makefile.split("/").includes(".."))) {
      continue;
    }
    for (const target of targets) if (MAKE_TARGET_RE.test(target)) out.push({ makefile, target });
  }
  return out;
}

/** `true` when `target` (resolved) stays inside `root`. */
function insideRoot(root, target) {
  const rel = path.relative(root, target);
  return rel === "" || (!rel.startsWith("..") && !path.isAbsolute(rel));
}

/**
 * Explicit and pattern rule targets declared in a Makefile and its literal `include` files, read as
 * text (nothing is expanded or run). `dynamic` is set when targets or includes use variables.
 *
 * @param {string} root workspace directory (make's working directory)
 * @param {string} makefile path relative to `root`
 */
function readMakeRules(root, makefile) {
  const explicit = new Set();
  const patterns = [];
  let dynamic = false;
  const seen = new Set();
  const visit = (rel, depth) => {
    const file = path.resolve(root, rel);
    if (seen.has(file) || depth > 8 || seen.size >= MAX_MAKEFILES) return;
    seen.add(file);
    let text;
    try {
      if (!insideRoot(fs.realpathSync(root), fs.realpathSync(file))) return;
      text = fs.readFileSync(file, "utf8");
    } catch {
      return;
    }
    let inDefine = false;
    for (const raw of text.replace(/\\\r?\n/g, " ").split(/\r?\n/)) {
      if (raw.startsWith("\t")) continue;
      const line = raw.replace(/(^|[^\\])#.*$/, "$1").trim();
      if (!line) continue;
      if (inDefine) {
        if (/^endef\b/.test(line)) inDefine = false;
        continue;
      }
      if (/^(?:override\s+|export\s+)?define\b/.test(line)) {
        inDefine = true;
        continue;
      }
      const inc = line.match(/^-?(?:include|sinclude)\s+(.+)$/);
      if (inc) {
        for (const word of inc[1].split(/\s+/)) {
          if (/[$*?[]/.test(word) || path.isAbsolute(word)) dynamic = true;
          else visit(word, depth + 1);
        }
        continue;
      }
      const colon = line.search(/:(?!:?=)/);
      if (colon <= 0) continue;
      const head = line.slice(0, colon);
      if (/[=]/.test(head) || /^(?:ifeq|ifneq|ifdef|ifndef|else|endif|export|unexport|override|vpath)\b/.test(head)) continue;
      const rest = line.slice(colon + 1).replace(/^:/, "");
      if (/^\s*[\w.-]+\s*[:+?!]?=/.test(rest)) continue;
      for (const name of head.trim().split(/\s+/)) {
        if (name.includes("$")) dynamic = true;
        else if (/^\.[A-Z_]+$/.test(name)) continue;
        else if (name.includes("%")) patterns.push(name);
        else explicit.add(name);
      }
    }
  };
  visit(makefile, 0);
  return { explicit, patterns, dynamic, files: seen.size };
}

/** `true` when `target` matches a `prefix%suffix` pattern with a non-empty stem. */
function matchesPattern(pattern, target) {
  const at = pattern.indexOf("%");
  const prefix = pattern.slice(0, at);
  const suffix = pattern.slice(at + 1);
  return target.length > prefix.length + suffix.length && target.startsWith(prefix) && target.endsWith(suffix);
}

/**
 * Check the Fast Chapter Check in `workflow.md` against `slowTargets` and confirm every
 * `make <target>` in the file names a rule in the workspace Makefile. Nothing is executed:
 * Makefiles are read as text.
 *
 * @param {string} text workflow.md contents
 * @param {{ cwd: string, slowTargets?: string[] }} options
 */
export function auditFastChapterCheck(text, { cwd, slowTargets = [...DEFAULT_SLOW_CHECK_TARGETS] }) {
  const { fast, all } = workflowCommands(text);
  const isSlow = slowTargetMatcher(slowTargets);
  /** @type {Array<{ command: string, target: string, pattern: string }>} */
  const slow = [];
  for (const command of fast) {
    for (const target of commandTargets(command)) {
      if (!isSlow(target) || slow.some((s) => s.target === target)) continue;
      const pattern = slowTargets.find((p) => slowTargetMatcher([p])(target)) || target;
      slow.push({ command, target, pattern });
    }
  }

  // Exact-case names: on case-insensitive filesystems `existsSync("makefile")` also finds `Makefile`.
  const entries = new Set(fs.existsSync(cwd) ? fs.readdirSync(cwd) : []);
  const defaultMakefile = DEFAULT_MAKEFILES.find((name) => entries.has(name)) || null;
  /** @type {Map<string, ReturnType<typeof readMakeRules>>} */
  const rulesByFile = new Map();
  const checked = new Set();
  /** @type {Array<{ command: string, target: string, detail: string }>} */
  const unresolved = [];
  for (const command of all) {
    for (const { makefile, target } of makeInvocations(command)) {
      const file = makefile || defaultMakefile;
      const key = `${file}\0${target}`;
      if (checked.has(key)) continue;
      checked.add(key);
      if (!file || !fs.existsSync(path.join(cwd, file))) {
        unresolved.push({ command, target, detail: file ? `${file} does not exist` : "no GNUmakefile, makefile, or Makefile in the workspace" });
        continue;
      }
      if (!rulesByFile.has(file)) rulesByFile.set(file, readMakeRules(cwd, file));
      const rules = /** @type {ReturnType<typeof readMakeRules>} */ (rulesByFile.get(file));
      if (rules.explicit.has(target) || rules.patterns.some((p) => matchesPattern(p, target))) continue;
      if (fs.existsSync(path.join(cwd, target))) continue;
      const note = rules.dynamic ? " (some targets or includes use variables and were not expanded)" : "";
      unresolved.push({ command, target, detail: `no rule for '${target}' in ${file}${note}` });
    }
  }

  return { commands: fast, slow, make: { makefile: defaultMakefile, checked: checked.size, unresolved } };
}
