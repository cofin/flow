/** Generate a self-contained Agent Plugins 1.0 package for the shared Copilot runtime. */
import { cpSync, existsSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { parseFrontmatter } from "../../sidecars/studio/core/frontmatter.mjs";

const root = fileURLToPath(new URL("../../", import.meta.url));
const buildDir = path.join(root, "dist/flow-copilot");
const out = path.resolve(process.argv[2] || buildDir);
// Never overlay a previous release. Removed skills would still be discoverable.
if (out === buildDir) rmSync(buildDir, { recursive: true, force: true });
else if (existsSync(out) && readdirSync(out).length) throw new Error("Choose an empty package directory.");
const source = (name) => readFileSync(path.join(root, name), "utf8");
const writeJson = (name, data) => writeFileSync(path.join(out, name), JSON.stringify(data, null, 2) + "\n");
const schema = "https://agent-plugins.org/schemas/1.0.0";
const client = "com.github.copilot";
mkdirSync(path.join(out, client, "agents"), { recursive: true });
mkdirSync(path.join(out, client, "hooks"), { recursive: true });

const { name, description, author, version, homepage, repository, license } = JSON.parse(source("plugin.json"));
writeJson("plugin.json", { $schema: `${schema}/plugin.schema.json`, name, version, description, author, homepage, repository, license });
const { mcpServers } = JSON.parse(source("mcp_config.json"));
// Copilot ships without the native Antigravity sidecar.
delete mcpServers.studio.env.FLOW_STUDIO_SIDECAR;
for (const server of Object.values(mcpServers)) server.type = "stdio";
writeJson("mcp.json", { $schema: `${schema}/mcp.schema.json`, mcpServers });

// Keep relative references from skills, workflows, and the Studio MCP server intact.
for (const entry of [
  "skills", "templates", "workflows", "bin", "sidecars/studio", "hooks/lib",
  "package.json", "LICENSE", "README.md", "pyproject.toml", "uv.lock", "tools/__init__.py", "tools/validate.py",
  "tools/prose.py", "tools/okf", "tools/catalog", "tools/health",
]) {
  cpSync(path.join(root, entry), path.join(out, entry), {
    recursive: true,
    filter: (file) => !["__pycache__", ".DS_Store", "sidecar.json"].includes(path.basename(file)),
  });
}

for (const filename of readdirSync(path.join(root, "agents")).filter((f) => f.endsWith(".md"))) {
  const { data, body } = parseFrontmatter(source(`agents/${filename}`));
  if (!data.name || !data.description || filename !== data.name + ".md") throw new Error(`Invalid agent ${filename}`);
  const tools = ["read", "search"];
  if (data.readonly !== true) tools.push("edit", "execute");
  if (["researcher", "plan-generator", "prd-orchestrator"].includes(data.name)) tools.push("web");
  const header = ["---", `name: ${data.name}`, `description: ${JSON.stringify(data.description)}`,
    `tools: ${JSON.stringify(tools)}`, "user-invocable: false", "---"];
  const instructions = body.replaceAll("../templates/", "../../templates/").replaceAll("../skills/", "../../skills/");
  writeFileSync(path.join(out, client, "agents", data.name + ".agent.md"), header.join("\n") + "\n" + instructions);
}

// Resolve agent links against the generated discovery location.
const research = path.join(out, "skills/flow/references/research.md");
writeFileSync(research, readFileSync(research, "utf8")
  .replaceAll("../../../agents/researcher.md", "../../../com.github.copilot/agents/researcher.agent.md"));

const hooks = {};
const hookDir = "${PLUGIN_ROOT}/hooks";
for (const [event, script] of Object.entries({
  sessionStart: "session-start",
  userPromptSubmitted: "pre-invocation",
  preToolUse: "pre-tool-guard",
  postToolUse: "post-tool-telemetry",
  agentStop: "stop-check",
})) {
  for (const ext of ["sh", "ps1"]) {
    const file = `hooks/${script}.${ext}`;
    cpSync(path.join(root, file), path.join(out, file));
  }
  // Priming also works in a shell-only installation without the Node-based Studio server.
  const command = event === "sessionStart" ? {
    bash: `sh "${hookDir}/session-start.sh" --harness vscode | sed -e 's/^.*"additionalContext":/{"additionalContext":/' -e 's/}}$/}/'`,
    powershell: `$result = powershell.exe -NoProfile -File "${hookDir}/session-start.ps1" --harness vscode | ConvertFrom-Json; if ($result.hookSpecificOutput) { @{ additionalContext = $result.hookSpecificOutput.additionalContext } | ConvertTo-Json -Compress } else { '{}' }`,
  } : { command: `node "${hookDir}/copilot.mjs" ${event}` };
  hooks[event] = [{ type: "command", ...command, timeoutSec: 15 }];
}
cpSync(path.join(root, "tools/scripts/build-copilot-hook.mjs"), path.join(out, "hooks/copilot.mjs"));
writeJson(`${client}/hooks/hooks.json`, { version: 1, hooks });
console.log(`Built ${name} ${version} in ${out}`);
