/** Bundle the optional Claude mod inside a separately installable local marketplace. */
import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "../../vscode-extension/node_modules/esbuild/lib/main.js";

const root = fileURLToPath(new URL("../../", import.meta.url));
const src = path.join(root, "mods/claude-flow");
const output = path.join(root, "dist/flow-mod-marketplace");
const plugin = path.join(output, "flow-mod");
for (const sub of [".claude-plugin", "flow-mod/.claude-plugin", "flow-mod/hooks"]) {
  mkdirSync(path.join(output, sub), { recursive: true });
}
for (const file of [".claude-plugin/plugin.json", "hooks/hooks.json", "hooks/companion.mjs"]) {
  copyFileSync(path.join(src, file), path.join(plugin, file));
}
const { name, description, version, author } = JSON.parse(readFileSync(path.join(src, ".claude-plugin/plugin.json"), "utf8"));
const marketplace = {
  name: "flow-mod-marketplace",
  description,
  owner: author,
  plugins: [{ name, description, version, source: "./flow-mod" }],
};
writeFileSync(path.join(output, ".claude-plugin/marketplace.json"), JSON.stringify(marketplace, null, 2) + "\n");
const entry = path.join(plugin, "flow-helper.mjs");
await build({
  stdin: {
    resolveDir: src,
    contents: `
      import { readFileSync } from "node:fs";
      import { buildModSummary, register } from "./hooks/register.mjs";
      const { input } = JSON.parse(readFileSync(0, "utf8"));
      let routed = input;
      if (input) {
        let route;
        register((name, filter, handler) => { if (name === "tool.call") route = handler; });
        await route({}, { input }, (event) => { routed = event.input; });
      }
      console.log(JSON.stringify({ summary: buildModSummary(process.cwd()), input: routed }));
    `,
  },
  outfile: entry,
  bundle: true,
  format: "esm",
  platform: "node",
  target: "node20",
});
console.log(`Built ${name} ${version} in ${output}`);
