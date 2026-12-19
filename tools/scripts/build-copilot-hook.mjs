/** Copilot camelCase payloads and decisions for the packaged POSIX/PowerShell hooks. */
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const scripts = new Map([
  ["userPromptSubmitted", "pre-invocation"],
  ["preToolUse", "pre-tool-guard"],
  ["postToolUse", "post-tool-telemetry"],
  ["agentStop", "stop-check"],
]);
const event = process.argv[2];
const script = scripts.get(event);
if (!script) throw new Error("Unknown Copilot hook");
const input = JSON.parse(readFileSync(0, "utf8"));
const args = typeof input.toolArgs === "string" ? JSON.parse(input.toolArgs) : input.toolArgs || {};
const names = new Map([
  ["bash", "Bash"], ["powershell", "PowerShell"], ["create", "Write"], ["edit", "Edit"],
  ["str_replace", "Edit"], ["str_replace_editor", "Edit"], ["apply_patch", "apply_patch"],
]);
const payload = {
  cwd: input.cwd || process.cwd(),
  session_id: input.sessionId,
  prompt: input.prompt,
  agentName: input.agentName,
  stop_hook_active: input.stop_hook_active,
  tool_name: names.get(input.toolName) || input.toolName,
  tool_input: { command: args.command, file_path: args.path || args.file_path || args.filePath },
};
const win = process.platform === "win32";
const file = fileURLToPath(new URL(`./${script}.${win ? "ps1" : "sh"}`, import.meta.url));
const shell = win ? ["-NoProfile", "-NonInteractive", "-File"] : [];
const raw = execFileSync(win ? "powershell.exe" : "sh", [...shell, file, "--harness", "vscode"], {
  input: JSON.stringify(payload), encoding: "utf8", timeout: 12000,
});
const result = JSON.parse(raw.trim() || "{}");
const { permissionDecision, permissionDecisionReason, additionalContext } = result.hookSpecificOutput || {};
const output = {};
if (event === "preToolUse" && ["deny", "ask"].includes(permissionDecision)) {
  Object.assign(output, { permissionDecision, permissionDecisionReason });
}
if (additionalContext) output.additionalContext = additionalContext;
if (event === "agentStop" && result.decision === "block") Object.assign(output, { decision: "block", reason: result.reason });
console.log(JSON.stringify(output));
