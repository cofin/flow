/** Claude hooks modules use the host API. Only the packaged helper needs Node. */
let summary = { line: "Flow" };
async function refresh($, input) {
  try {
    const env = await $.process.hookEnv();
    const helper = env.CLAUDE_PLUGIN_ROOT + "/flow-helper.mjs";
    const result = await $.process.run(["node", helper], {
      env, stdin: JSON.stringify({ input }), timeoutMs: 5000,
    });
    if (result.exitCode !== 0 || result.isStdoutTruncated) return input;
    const data = JSON.parse(result.stdout);
    summary = data.summary;
    $.ui.invalidate("ui.render");
    return data.input ?? input;
  } catch {
    return input;
  }
}

export function register(on) {
  on("session.start", async ($, e, next) => {
    await refresh($);
    return next(e);
  });
  on("tool.call", { tool: "Agent" }, async ($, e, next) => {
    const input = await refresh($, e.input);
    const result = await next({ ...e, input });
    await refresh($);
    return result;
  });
  on("ui.render", { component: "AbovePrompt" }, ($, e, next) => {
    const { Box, Text } = $.ui.resolve(e);
    return Box({ flexDirection: "column" }, next(e), Text({ dimColor: !summary.hasSpec }, summary.line));
  });
  on("command.run", { command: "flow-pane" }, async ($) => {
    await refresh($);
    await $.ui.open({ id: "flow", title: "Flow Studio" });
    return { text: summary.line };
  });
  on("ui.render", { component: "Pane" }, ($, e, next) => {
    if (e.requestId !== "flow") return next(e);
    const { Box, Text } = $.ui.resolve(e);
    return Box({ flexDirection: "column" }, Text({ bold: true }, summary.line),
      ...(summary.nextTasks || []).map((task) => Text({}, task.id + "  " + task.title)));
  });
}
