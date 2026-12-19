/**
 * Editor-native Flow extension for VS Code, Cursor, Windsurf, and Positron.
 *
 * Specs are read from the working tree; activation registers views and commands only. The Studio
 * service (workspace registry, harness dispatch, search) starts the first time a command needs it.
 */

import crypto from "node:crypto";
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { buildEntrypointCommand, detectWorkspacePython } from "../../sidecars/studio/bridges/python.mjs";
import { resolveContainedPath } from "../../sidecars/studio/core/containment.mjs";
import { toPosixRelative } from "../../sidecars/studio/core/fs-io.mjs";
import { adaptPromptForHarness, formatFlowOperationPrompt } from "../../sidecars/studio/core/harness-skills.mjs";
import { validateOkfBundle } from "../../sidecars/studio/knowledge/okf-v03.mjs";
import { StudioApiService } from "../../sidecars/studio/router.mjs";
import { BundleSnapshotBuilder } from "../../sidecars/studio/snapshot.mjs";
import { SpecEngine, taskRefPath } from "../../sidecars/studio/spec/spec-engine.mjs";
import { SpecFeedbackStore } from "../../sidecars/studio/spec/feedback.mjs";

const EXT_DIR = path.dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = path.resolve(EXT_DIR, "..", "..");
/** Bundled builds ship the Studio web assets in `dist/web`; source runs read them from the plugin tree. */
const STUDIO_WEB_DIR = fs.existsSync(path.join(EXT_DIR, "web", "index.html"))
  ? path.join(EXT_DIR, "web")
  : path.join(PLUGIN_ROOT, "sidecars", "studio", "web");

function isReviewable(vscode, document) {
  if (!document?.uri?.fsPath?.endsWith(".md")) return false;
  const ws = resolveUriWorkspaceRoot(vscode, document.uri);
  if (!ws) return false;
  const relative = toPosixRelative(ws, document.uri.fsPath);
  const prefix = getCachedSnapshot(ws).bundleRoot + "/";
  return relative.startsWith(prefix) && /^(specs|knowledge|research)\//.test(relative.slice(prefix.length));
}
const REFRESH_DEBOUNCE_MS = 300;

/** @type {StudioApiService | null} */
let activeApiService = null;

/**
 * Start the Studio service on first use.
 *
 * @param {string} workspacePath
 * @returns {StudioApiService}
 */
function getApiService(workspacePath) {
  if (!activeApiService) {
    activeApiService = new StudioApiService({
      pluginRoot: PLUGIN_ROOT,
      env: { ...process.env, FLOW_STUDIO_DEFAULT_WORKSPACE: workspacePath },
      onEvent: (event) => postToWebview({ type: "studioEvent", event }),
    });
  }
  return activeApiService;
}
/** @type {any} */
let activePanel = null;
/** @type {boolean} */
let webviewReady = false;
/** @type {any[]} */
let pendingWebviewMessages = [];
/** @type {string | null} */
let selectedWorkspaceRoot = null;
/** @type {Map<string, any>} */
const snapshotCache = new Map();

function listVscodeWorkspacePaths(vscode) {
  const folders = vscode.workspace?.workspaceFolders;
  if (!Array.isArray(folders)) return [];
  return folders
    .map((f) => (f?.uri?.fsPath ? path.resolve(f.uri.fsPath) : null))
    .filter(Boolean);
}

function resolveUriWorkspaceRoot(vscode, uri) {
  if (!uri?.fsPath) return null;
  if (typeof vscode.workspace?.getWorkspaceFolder === "function") {
    const matched = vscode.workspace.getWorkspaceFolder(uri);
    if (matched?.uri?.fsPath) {
      return path.resolve(matched.uri.fsPath);
    }
  }
  const target = path.resolve(uri.fsPath).replace(/\\/g, "/");
  for (const folderPath of listVscodeWorkspacePaths(vscode)) {
    const normFolder = folderPath.replace(/\\/g, "/").replace(/\/+$/, "");
    if (target === normFolder || target.startsWith(`${normFolder}/`)) {
      return folderPath;
    }
  }
  return null;
}

function resolveActiveEditorWorkspaceRoot(vscode) {
  const activeUri = vscode.window?.activeTextEditor?.document?.uri;
  return resolveUriWorkspaceRoot(vscode, activeUri);
}

function resolveWorkspaceRoot(vscode) {
  if (selectedWorkspaceRoot && fs.existsSync(selectedWorkspaceRoot)) {
    return selectedWorkspaceRoot;
  }
  const editorWs = resolveActiveEditorWorkspaceRoot(vscode);
  if (editorWs) {
    return editorWs;
  }
  const folders = listVscodeWorkspacePaths(vscode);
  if (folders.length > 0) {
    return folders[0];
  }
  return process.cwd();
}

function getCachedSnapshot(ws) {
  const key = path.resolve(ws);
  if (!snapshotCache.has(key)) {
    snapshotCache.set(key, BundleSnapshotBuilder.build(key, { knowledge: false }));
  }
  return snapshotCache.get(key);
}

function invalidateSnapshots(ws = null) {
  if (ws) {
    snapshotCache.delete(path.resolve(ws));
  } else {
    snapshotCache.clear();
  }
}

function makeIcon(vscode, id) {
  if (typeof vscode.ThemeIcon === "function") {
    return new vscode.ThemeIcon(id);
  }
  return undefined;
}

function iconForState(vscode, state) {
  const norm = String(state || "").toLowerCase();
  if (norm === "completed" || norm === "closed") return makeIcon(vscode, "pass-filled");
  if (norm === "active" || norm === "in_progress") return makeIcon(vscode, "sync");
  if (norm === "blocked") return makeIcon(vscode, "warning");
  if (norm === "deferred" || norm === "skipped") return makeIcon(vscode, "circle-slash");
  return makeIcon(vscode, "circle-outline");
}

function postToWebview(msg) {
  if (!activePanel?.webview) return;
  if (!webviewReady) {
    pendingWebviewMessages.push(msg);
    return;
  }
  void activePanel.webview.postMessage(msg);
}

function flushWebviewQueue() {
  if (!activePanel?.webview || !webviewReady) return;
  const queued = pendingWebviewMessages;
  pendingWebviewMessages = [];
  for (const msg of queued) {
    void activePanel.webview.postMessage(msg);
  }
}

class SpecsTreeProvider {
  constructor(vscode, view) {
    this.vscode = vscode;
    this.view = view;
    this.emitter = new vscode.EventEmitter();
    this.onDidChangeTreeData = this.emitter.event;
  }

  refresh() {
    this.emitter.fire(undefined);
  }

  getTreeItem(element) {
    return element;
  }

  getChildren(parent) {
    const vscode = this.vscode;
    const workspacePath = parent?.workspacePath || resolveWorkspaceRoot(vscode);
    const snap = getCachedSnapshot(workspacePath);
    if (!snap.bundleInitialized) return [];
    const active = snap.specs.find((s) => s.flowId === snap.activeFlowId) || snap.specs[0];
    const { None, Expanded, Collapsed } = vscode.TreeItemCollapsibleState;

    function row(kind, flowId, data, expandable = false) {
      const task = kind === "flowTask";
      const label = task ? `${data.shortId} · ${data.title}` : data.title;
      const item = new vscode.TreeItem(label, expandable ? (data === active ? Expanded : Collapsed) : None);
      const target = { flowId, workspacePath, relPath: data.relPath };
      Object.assign(item, target, { [kind]: data, contextValue: kind });
      item.iconPath = iconForState(vscode, data.state);
      item.description = task ? data.state : `${data.completedTasks}/${data.totalTasks} · ${data.state}`;
      if (data.unresolvedComments) item.description += ` · ${data.unresolvedComments} notes`;
      item.tooltip = [label, data.relPath, data.claimedBy].filter(Boolean).join("\n");
      item.command = { command: "flow.openStudio", title: "Read in Studio", arguments: [target] };
      return item;
    }

    if (this.view === "flowReview") {
      const store = new SpecFeedbackStore(workspacePath);
      return snap.specs.flatMap((spec) => store.listForFlow(spec.flowId)
        .filter((note) => !note.parentCommentId && !note.resolved)
        .map((note) => {
          const item = new vscode.TreeItem(note.body.split("\n")[0], None);
          item.description = spec.title;
          item.tooltip = note.body;
          item.iconPath = makeIcon(vscode, "comment-discussion");
          const target = { workspacePath, relPath: note.relPath || spec.relPath, line: note.startLine };
          item.command = { command: "flow.openSource", title: "Open Note", arguments: [target] };
          return item;
        }));
    }

    if (this.view === "flowWork") {
      if (!active) return [];
      const { next_runnable: next } = new SpecEngine(workspacePath).status(active.flowId);
      const ready = new Set(next?.ready_tasks.map((t) => t.id));
      return (active.chapters.length ? active.chapters.flatMap((ch) => ch.tasks) : active.tasks)
        .filter((task) => ready.has(task.id) || ["in_progress", "blocked"].includes(task.state))
        .map((task) => {
          const item = row("flowTask", active.flowId, task);
          if (ready.has(task.id)) item.description = "ready";
          return item;
        });
    }

    if (!parent) return snap.specs.map((s) => row("flowSpec", s.flowId, s, s.chapters.length || s.tasks.length));
    if (parent.flowSpec?.chapters.length) {
      return parent.flowSpec.chapters.map((ch) => row("flowChapter", parent.flowId, ch, ch.tasks.length));
    }
    return (parent.flowChapter || parent.flowSpec)?.tasks.map((task) => row("flowTask", parent.flowId, task)) || [];
  }
}

function requireSavedSpec(vscode, workspacePath, relPath) {
  if (vscode.workspace.isTrusted === false) throw new Error("Trust this workspace before saving a specification.");
  if (!listVscodeWorkspacePaths(vscode).includes(workspacePath)) throw new Error("Open this workspace before saving.");
  const engine = new SpecEngine(workspacePath);
  const file = path.resolve(engine.effectiveRoot, relPath);
  const relative = path.relative(engine.specsDir, file);
  const flow = relative.split(path.sep)[0];
  if (!flow || relative.startsWith("..") || path.isAbsolute(relative)) throw new Error("Invalid specification path.");
  const targets = [file, path.join(engine.specsDir, flow, "spec.md")];
  if (path.basename(path.dirname(file)) === "tasks") targets.push(path.resolve(file, "../../spec.md"));
  const canonical = new Set(targets.map((target) => fs.realpathSync(target)));
  for (const doc of vscode.workspace.textDocuments || []) {
    if (doc.isDirty && doc.uri.scheme === "file" && fs.existsSync(doc.uri.fsPath)
        && canonical.has(fs.realpathSync(doc.uri.fsPath))) {
      throw new Error(`Save or discard unsaved Markdown edits in ${doc.uri.fsPath} before saving in Studio.`);
    }
  }
}

class SpecCodeLensProvider {
  constructor(vscode) {
    this.vscode = vscode;
    this.emitter = new vscode.EventEmitter();
    this.onDidChangeCodeLenses = this.emitter.event;
  }

  refresh() {
    this.emitter.fire(undefined);
  }

  async provideCodeLenses(document) {
    const fsPath = String(document?.uri?.fsPath || "").replace(/\\/g, "/");
    if (!fsPath.includes("/specs/") || !/\/(spec|tasks\/[^/]+)\.md$/.test(fsPath)) {
      return [];
    }
    const docWorkspace = resolveUriWorkspaceRoot(this.vscode, document.uri) || resolveWorkspaceRoot(this.vscode);
    const relPath = docWorkspace ? toPosixRelative(docWorkspace, document.uri.fsPath) : "";
    if (!relPath.startsWith(getCachedSnapshot(docWorkspace).bundleRoot + "/specs/")) return [];
    const text = typeof document.getText === "function" ? document.getText() : "";
    const flowId =
      text.match(/^flow_id:\s*["']?([^#"'\r\n]+)["']?/m)?.[1]?.trim() ||
      relPath.match(/specs\/([^/]+)/)?.[1] ||
      "spec";
    const curChapter = text.match(/^chapter_id:\s*["']?([^#"'\r\n]+)["']?/m)?.[1]?.trim() || "";
    const topRange = new this.vscode.Range(0, 0, 0, 0);

    const taskId = relPath.includes("/tasks/") && text.match(/^id:\s*["']?([^#"'\r\n]+)/m)?.[1]?.trim();
    const implCmd = taskId ? formatFlowOperationPrompt("implement", { target: `${flowId} ${taskId}` }) :
      curChapter && curChapter !== "null"
        ? formatFlowOperationPrompt("implement", { target: `${flowId} ${curChapter}` })
        : formatFlowOperationPrompt("implement", { target: flowId });

    let openNoteCount = 0;
    try {
      const store = new SpecFeedbackStore(docWorkspace);
      const comments = store.listForFlow(flowId);
      openNoteCount = comments.filter(
        (c) => !c.parentCommentId && !c.resolved && c.state !== "addressed",
      ).length;
    } catch {
      openNoteCount = 0;
    }

    const lenses = [
      new this.vscode.CodeLens(topRange, {
        title: taskId ? "Implement Task" : curChapter && curChapter !== "null" ? `Implement ${curChapter}` : "Implement All Ready",
        command: "flow.dispatchTask",
        arguments: [{ prompt: implCmd, workspacePath: docWorkspace }],
      }),
      new this.vscode.CodeLens(topRange, {
        title: "Review Flow",
        command: "flow.dispatchTask",
        arguments: [{ prompt: formatFlowOperationPrompt("review", { target: flowId }), workspacePath: docWorkspace }],
      }),
      new this.vscode.CodeLens(topRange, {
        title: "Sync",
        command: "flow.syncSpecs",
        arguments: [{ flowId, workspacePath: docWorkspace }],
      }),
    ];

    if (openNoteCount > 0) {
      lenses.push(
        new this.vscode.CodeLens(topRange, {
          title: `Revise (${openNoteCount} open note${openNoteCount === 1 ? "" : "s"})`,
          command: "flow.reviseSpec",
          arguments: [{ flowId, relPath, workspacePath: docWorkspace }],
        }),
      );
    }

    lenses.push(
      new this.vscode.CodeLens(topRange, {
        title: "Open in Flow Studio",
        command: "flow.openStudio",
        arguments: [{ flowId, relPath, workspacePath: docWorkspace }],
      }),
    );

    return lenses;
  }
}

/**
 * Native VS Code inline spec review controller backed by `SpecFeedbackStore`.
 */
class SpecCommentController {
  constructor(vscode, onChanged) {
    this.vscode = vscode;
    this.onChanged = onChanged || (() => {});
    /** @type {Map<string, any[]>} */
    this.threadsByDoc = new Map();
    this.controller = null;

    if (typeof vscode.comments?.createCommentController !== "function") {
      return;
    }

    this.controller = vscode.comments.createCommentController("flowSpecReview", "Flow Spec Review");
    this.controller.commentingRangeProvider = {
      provideCommentingRanges: (document) => {
        if (!isReviewable(vscode, document)) return [];
        const lastLine = Math.max(0, Number(document.lineCount || 1) - 1);
        return [new vscode.Range(0, 0, lastLine, 0)];
      },
    };
  }

  dispose() {
    for (const threads of this.threadsByDoc.values()) {
      for (const t of threads) {
        try {
          t.dispose?.();
        } catch {
          // Ignore disposal failures.
        }
      }
    }
    this.threadsByDoc.clear();
    this.controller?.dispose?.();
  }

  refreshOpenDocuments() {
    if (!this.controller) return;
    const docs = Array.isArray(this.vscode.workspace?.textDocuments)
      ? this.vscode.workspace.textDocuments
      : [];
    for (const doc of docs) {
      this.refreshDocument(doc);
    }
  }

  refreshDocument(document) {
    if (!this.controller || !document?.uri?.fsPath) return;
    const fsPath = String(document.uri.fsPath).replace(/\\/g, "/");
    if (!isReviewable(this.vscode, document)) return;

    const ws = resolveUriWorkspaceRoot(this.vscode, document.uri) || resolveWorkspaceRoot(this.vscode);
    const relPath = toPosixRelative(ws, document.uri.fsPath);
    const docKey = document.uri.toString ? document.uri.toString() : fsPath;

    const existing = this.threadsByDoc.get(docKey) || [];
    for (const t of existing) {
      try {
        t.dispose?.();
      } catch {
        // Ignore stale thread dispose errors.
      }
    }

    const store = new SpecFeedbackStore(ws);
    const comments = store.list(relPath);
    const repliesByParent = new Map();
    const roots = [];
    for (const c of comments) {
      if (c.parentCommentId) {
        const arr = repliesByParent.get(c.parentCommentId) || [];
        arr.push(c);
        repliesByParent.set(c.parentCommentId, arr);
      } else {
        roots.push(c);
      }
    }

    const createdThreads = [];
    for (const root of roots) {
      const startIdx = Math.max(0, Number(root.startLine || 1) - 1);
      const endIdx = Math.max(startIdx, Number(root.endLine || root.startLine || 1) - 1);
      const range = new this.vscode.Range(startIdx, 0, endIdx, 0);
      const items = [root, ...(repliesByParent.get(root.id) || [])].map((entry) => ({
        body: entry.body,
        mode: this.vscode.CommentMode?.Preview ?? 1,
        author: { name: `${entry.authorName || "reviewer"} (${entry.commentKind || "feedback"})` },
        contextValue: entry.resolved ? "flowReviewResolved" : "flowReviewOpen",
        flowCommentId: entry.id,
      }));
      const thread = this.controller.createCommentThread(document.uri, range, items);
      const resolved = Boolean(root.resolved || root.state === "addressed");
      thread.collapsibleState = resolved
        ? (this.vscode.CommentThreadCollapsibleState?.Collapsed ?? 0)
        : (this.vscode.CommentThreadCollapsibleState?.Expanded ?? 1);
      thread.label = resolved ? `Flow Review · Addressed (L${root.startLine})` : `Flow Review · ${root.commentKind || "feedback"} (L${root.startLine})`;
      thread.contextValue = resolved ? "flowReviewResolved" : "flowReviewOpen";
      thread.flowMeta = { workspacePath: ws, relPath, flowId: store.inferFlowId(relPath), commentId: root.id };
      createdThreads.push(thread);
    }
    this.threadsByDoc.set(docKey, createdThreads);
  }

  async addCommentFromReply(reply) {
    const thread = reply?.thread;
    const text = String(reply?.text || "").trim();
    if (!thread?.uri?.fsPath || !text) return;
    const ws = resolveUriWorkspaceRoot(this.vscode, thread.uri) || resolveWorkspaceRoot(this.vscode);
    const relPath = toPosixRelative(ws, thread.uri.fsPath);
    const store = new SpecFeedbackStore(ws);

    if (thread.flowMeta?.commentId) {
      store.replyToComment(relPath, thread.flowMeta.commentId, { body: text, commentKind: "feedback" });
    } else {
      const startLine = Number(thread.range?.start?.line ?? 0) + 1;
      const endLine = Number(thread.range?.end?.line ?? startLine - 1) + 1;
      let quote = "";
      try {
        const doc = await this.vscode.workspace.openTextDocument(thread.uri);
        if (typeof doc?.lineAt === "function") {
          quote = String(doc.lineAt(Math.max(0, startLine - 1))?.text || "").trim();
        }
      } catch {
        quote = "";
      }
      store.add({
        relPath,
        startLine,
        endLine,
        quote: quote || undefined,
        commentKind: "feedback",
        body: text,
      });
      thread.dispose?.();
    }

    const doc = await this.vscode.workspace.openTextDocument(thread.uri);
    this.refreshDocument(doc);
    this.onChanged(ws);
  }

  async setThreadResolved(thread, resolved) {
    if (!thread?.flowMeta?.commentId) return;
    const { workspacePath, relPath, commentId } = thread.flowMeta;
    const store = new SpecFeedbackStore(workspacePath);
    store.setResolvedOrUpdate(relPath, commentId, { resolved: Boolean(resolved) });
    const doc = await this.vscode.workspace.openTextDocument(thread.uri);
    this.refreshDocument(doc);
    this.onChanged(workspacePath);
  }
}

function buildWebviewHtml(vscode, webview, initialWorkspace = "") {
  const nonce = crypto.randomBytes(16).toString("base64");
  const stylesUri = webview.asWebviewUri(vscode.Uri.file(path.join(STUDIO_WEB_DIR, "styles.css")));
  const bridgeUri = webview.asWebviewUri(vscode.Uri.file(path.join(STUDIO_WEB_DIR, "host-bridge.js")));
  const appUri = webview.asWebviewUri(vscode.Uri.file(path.join(STUDIO_WEB_DIR, "app.js")));
  const logoUri = webview.asWebviewUri(vscode.Uri.file(path.join(STUDIO_WEB_DIR, "logo.svg")));
  const faviconUri = webview.asWebviewUri(vscode.Uri.file(path.join(STUDIO_WEB_DIR, "favicon.svg")));
  const cspSource = webview.cspSource || "vscode-webview:";
  const cspMeta = `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src ${cspSource} 'unsafe-inline'; script-src 'nonce-${nonce}'; img-src ${cspSource} data: blob:; media-src ${cspSource} data: blob:; font-src ${cspSource} data:;">`;
  const themeBridgeStyle = `<style id="flow-vscode-theme-bridge">
:root,
:root[data-theme="dark"],
:root[data-theme="light"],
body.vscode-light,
body.vscode-dark,
body.vscode-high-contrast,
body.vscode-high-contrast-light {
  --flow-bg: var(--vscode-editor-background, var(--background));
  --flow-fg: var(--vscode-editor-foreground, var(--foreground));
  --flow-surface: var(--vscode-editorWidget-background, var(--vscode-sideBar-background, var(--card)));
  --flow-surface-subtle: var(--vscode-input-background, var(--vscode-list-hoverBackground, var(--muted)));
  --flow-muted-fg: var(--vscode-descriptionForeground, var(--vscode-editorLineNumber-foreground, var(--muted-foreground)));
  --flow-line: var(--vscode-panel-border, var(--vscode-widget-border, var(--vscode-editorWidget-border, var(--border))));
  --flow-primary: var(--vscode-button-background, var(--primary));
  --flow-primary-fg: var(--vscode-button-foreground, var(--primary-foreground));
  --flow-primary-hover: var(--vscode-button-hoverBackground, color-mix(in srgb, var(--flow-primary) 88%, var(--flow-fg)));
  --flow-highlight: var(--vscode-focusBorder, var(--vscode-button-background, var(--ring)));
  --flow-accent-soft: var(--vscode-list-activeSelectionBackground, color-mix(in srgb, var(--flow-highlight) 14%, transparent));
  --flow-accent-text: var(--vscode-textLink-foreground, var(--vscode-editor-foreground));
  --flow-ok: var(--vscode-testing-iconPassed, #22c55e);
  --flow-ok-soft: color-mix(in srgb, var(--flow-ok) 14%, transparent);
  --flow-warn: var(--vscode-editorWarning-foreground, #d97706);
  --flow-warn-soft: color-mix(in srgb, var(--flow-warn) 14%, transparent);
  --flow-danger: var(--vscode-errorForeground, #ef4444);
  --flow-danger-soft: color-mix(in srgb, var(--flow-danger) 14%, transparent);
  --font-sans: var(--vscode-font-family, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif);
  --font-mono: var(--vscode-editor-font-family, ui-monospace, SFMono-Regular, Menlo, Consolas, monospace);
}
</style>`;
  const rawHtml = fs.readFileSync(path.join(STUDIO_WEB_DIR, "index.html"), "utf8");
  const initScript = `<script nonce="${nonce}">window.__FLOW_LOGO_URI__ = ${JSON.stringify(String(logoUri))}; window.__FLOW_INITIAL_WORKSPACE__ = ${JSON.stringify(initialWorkspace || "")};</script>`;
  return rawHtml
    .replace("<head>", `<head>\n  ${cspMeta}`)
    .replace('<script src="/preload.js"></script>', initScript)
    .replace('href="/favicon.svg"', `href="${faviconUri}"`)
    .replace('<link rel="shortcut icon" href="/favicon.ico">', "")
    .replace('href="/styles.css"', `href="${stylesUri}"`)
    .replace("</head>", `${themeBridgeStyle}\n</head>`)
    .replace('<script src="/host-bridge.js"></script>', `<script nonce="${nonce}" src="${bridgeUri}"></script>`)
    .replace('<script src="/app.js"></script>', `<script nonce="${nonce}" src="${appUri}"></script>`);
}

async function routePromptToHostHarness(vscode, workspacePath, prompt, overrideMode) {
  const cfg = vscode.workspace.getConfiguration("flow");
  const defaultHarness = cfg.get("defaultHarness", "copilot");
  const executionMode = overrideMode || cfg.get("executionMode", "direct-workspace");
  const adaptedPrompt = adaptPromptForHarness(prompt, defaultHarness);

  if (defaultHarness === "copilot" || defaultHarness === "cursor") {
    await vscode.commands.executeCommand("workbench.action.chat.open", { query: adaptedPrompt });
    return;
  }

  await getApiService(workspacePath).handleApi("/api/harness-dispatch", {
    workspacePath,
    harness: defaultHarness,
    executionMode,
    prompt: adaptedPrompt,
  });
}

/**
 * Core activation routine accepting an injected `vscode` module (for testability and runtime use).
 *
 * @param {any} context
 * @param {any} vscode
 */
export async function activateWithVscode(context, vscode) {
  selectedWorkspaceRoot =
    resolveActiveEditorWorkspaceRoot(vscode) || listVscodeWorkspacePaths(vscode)[0] || process.cwd();

  /** Feed live editor chat models to the Studio model view when it asks for them. */
  const syncVsCodeModels = async (service) => {
    if (typeof vscode.lm?.selectChatModels !== "function") return;
    try {
      const models = await vscode.lm.selectChatModels({});
      if (Array.isArray(models) && models.length > 0) await service.ingestVsCodeChatModels(models);
    } catch {
      // Language-model providers are optional.
    }
  };

  const trees = ["flowSpecsTree", "flowWork", "flowReview"].map((id) => new SpecsTreeProvider(vscode, id));
  const diagnostics = vscode.languages.createDiagnosticCollection?.("Flow");
  if (diagnostics) context.subscriptions.push(diagnostics);
  const validatePlan = (ws, flowId, checkLinks = false) => {
    if (!flowId || !diagnostics) return;
    diagnostics.clear();
    const engine = new SpecEngine(ws);
    const { findings } = engine.preflight(flowId);
    if (checkLinks) {
      const report = validateOkfBundle(engine.bundleDir, { workspaceRoot: ws });
      for (const issue of report.findings) {
        if (issue.path.startsWith(`specs/${flowId}/`) && issue.level !== "info") {
          findings.push({ ...issue, path: path.join(engine.bundleRel, issue.path), severity: issue.level });
        }
      }
    }
    const byPath = new Map();
    for (const issue of findings) {
      const items = byPath.get(issue.path) || [];
      const level = issue.severity === "error" ? vscode.DiagnosticSeverity.Error : vscode.DiagnosticSeverity.Warning;
      const line = Math.max(0, (issue.line || 1) - 1);
      const diagnostic = new vscode.Diagnostic(new vscode.Range(line, 0, line, 3), issue.message, level);
      diagnostic.source = "Flow";
      diagnostic.code = issue.code;
      items.push(diagnostic);
      byPath.set(issue.path, items);
    }
    for (const [file, items] of byPath) diagnostics.set(vscode.Uri.file(path.join(ws, file)), items);
    return findings.length;
  };
  const codeLensProvider = new SpecCodeLensProvider(vscode);

  const statusBarItem =
    typeof vscode.window?.createStatusBarItem === "function"
      ? vscode.window.createStatusBarItem(vscode.StatusBarAlignment?.Left ?? 1, 50)
      : null;
  if (statusBarItem) {
    statusBarItem.command = "flow.quickActions";
    context.subscriptions.push(statusBarItem);
  }

  const refreshStatusBar = () => {
    if (!statusBarItem) return;
    const ws = resolveWorkspaceRoot(vscode);
    const snap = getCachedSnapshot(ws);
    void vscode.commands.executeCommand?.("setContext", "flow.initialized", snap.bundleInitialized);
    if (!snap.bundleInitialized) {
      statusBarItem.hide?.();
      return;
    }
    const active = snap.specs.find((s) => s.flowId === snap.activeFlowId) || snap.specs[0] || null;
    if (!active) {
      statusBarItem.text = "$(checklist) Flow";
      statusBarItem.tooltip = "Flow initialized — click for quick actions";
    } else {
      const notesBadge = snap.counts.unresolvedComments > 0 ? ` · $(comment) ${snap.counts.unresolvedComments}` : "";
      statusBarItem.text = `$(checklist) ${active.flowId} ${active.completedTasks}/${active.totalTasks}${notesBadge}`;
      statusBarItem.tooltip = `${active.title} (${active.state}) — click for Flow actions`;
    }
    statusBarItem.show?.();
  };

  const refreshAllViews = (ws = null) => {
    invalidateSnapshots(ws);
    for (const tree of trees) tree.refresh();
    codeLensProvider.refresh();
    refreshStatusBar();
  };

  /** @type {ReturnType<typeof setTimeout> | null} */
  let refreshTimer = null;
  /** Coalesce bursts of spec file events (an agent writing many worksheets) into one refresh. */
  const scheduleRefresh = () => {
    if (refreshTimer) clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => {
      refreshTimer = null;
      refreshAllViews();
      commentController.refreshOpenDocuments();
      postToWebview({ type: "studioEvent", event: { type: "bundle.changed" } });
    }, REFRESH_DEBOUNCE_MS);
  };
  context.subscriptions.push({ dispose: () => refreshTimer && clearTimeout(refreshTimer) });

  const commentController = new SpecCommentController(vscode, (ws) => {
    refreshAllViews(ws);
    postToWebview({ type: "studioEvent", event: { type: "bundle.changed", workspacePath: ws } });
  });
  context.subscriptions.push(commentController);

  const syncActiveWorkspace = (nextWorkspacePath, notifyWebview = true) => {
    if (!nextWorkspacePath) return;
    const resolved = path.resolve(nextWorkspacePath);
    if (!fs.existsSync(resolved)) return;
    const changed = resolved !== selectedWorkspaceRoot;
    selectedWorkspaceRoot = resolved;
    if (changed) {
      refreshAllViews(resolved);
    }
    if (notifyWebview && activePanel?.webview) {
      const allFolders = listVscodeWorkspacePaths(vscode);
      const orderedUris = [resolved, ...allFolders.filter((w) => w !== resolved)];
      postToWebview({
        type: "studioEvent",
        event: {
          type: "workspace.changed",
          workspacePath: resolved,
          uris: orderedUris,
        },
      });
    }
  };

  context.subscriptions.push(
    ...trees.map((tree) => vscode.window.registerTreeDataProvider(tree.view, tree)),
    vscode.languages.registerCodeLensProvider({ language: "markdown", scheme: "file" }, codeLensProvider),
  );

  if (typeof vscode.workspace?.onDidOpenTextDocument === "function") {
    context.subscriptions.push(
      vscode.workspace.onDidOpenTextDocument((doc) => commentController.refreshDocument(doc)),
    );
  }
  if (typeof vscode.workspace?.onDidSaveTextDocument === "function") {
    context.subscriptions.push(
      vscode.workspace.onDidSaveTextDocument((doc) => {
        commentController.refreshDocument(doc);
        const ws = resolveUriWorkspaceRoot(vscode, doc.uri);
        if (!ws || doc.languageId !== "markdown") return;
        const rel = toPosixRelative(ws, doc.uri.fsPath);
        const spec = getCachedSnapshot(ws).specs.find((s) => rel.startsWith(path.posix.dirname(s.relPath) + "/"));
        if (spec) validatePlan(ws, spec.flowId);
      }),
    );
  }

  if (typeof vscode.window?.onDidChangeActiveTextEditor === "function") {
    context.subscriptions.push(
      vscode.window.onDidChangeActiveTextEditor((editor) => {
        if (editor?.document) {
          commentController.refreshDocument(editor.document);
        }
        const nextWs = resolveUriWorkspaceRoot(vscode, editor?.document?.uri);
        if (nextWs && nextWs !== selectedWorkspaceRoot) {
          syncActiveWorkspace(nextWs, true);
        }
      }),
    );
  }

  if (typeof vscode.workspace?.onDidChangeWorkspaceFolders === "function") {
    context.subscriptions.push(
      vscode.workspace.onDidChangeWorkspaceFolders(() => {
        const folders = listVscodeWorkspacePaths(vscode);
        const nextWs =
          (selectedWorkspaceRoot && folders.includes(selectedWorkspaceRoot)
            ? selectedWorkspaceRoot
            : null) ||
          resolveActiveEditorWorkspaceRoot(vscode) ||
          folders[0];
        if (nextWs) {
          syncActiveWorkspace(nextWs, true);
        } else {
          refreshAllViews();
        }
      }),
    );
  }

  const watcher = vscode.workspace.createFileSystemWatcher("**/.agents/**/{*.md,setup-state.json}");
  watcher.onDidChange(scheduleRefresh);
  watcher.onDidCreate(scheduleRefresh);
  watcher.onDidDelete(scheduleRefresh);
  context.subscriptions.push(watcher);

  // First paint runs after activation returns so the editor never waits on spec parsing.
  const initialPaint = setTimeout(() => {
    refreshStatusBar();
    commentController.refreshOpenDocuments();
  }, 0);
  context.subscriptions.push({ dispose: () => clearTimeout(initialPaint) });

  const ensureStudioPanel = (targetWs) => {
    if (targetWs) {
      syncActiveWorkspace(targetWs, Boolean(activePanel));
    }
    if (activePanel) {
      activePanel.reveal(vscode.ViewColumn.One);
      return activePanel;
    }
    webviewReady = false;
    pendingWebviewMessages = [];
    const panel = vscode.window.createWebviewPanel(
      "flowStudio",
      "Flow Studio",
      vscode.ViewColumn.One,
      {
        enableScripts: true,
        retainContextWhenHidden: true,
        localResourceRoots: [vscode.Uri.file(STUDIO_WEB_DIR)],
      },
    );
    const extLogoPath = fs.existsSync(path.join(EXT_DIR, "..", "logo.svg"))
      ? path.join(EXT_DIR, "..", "logo.svg")
      : path.join(STUDIO_WEB_DIR, "logo.svg");
    panel.iconPath = vscode.Uri.file(extLogoPath);
    activePanel = panel;
    panel.onDidDispose(() => {
      activePanel = null;
      webviewReady = false;
      pendingWebviewMessages = [];
    });
    const service = getApiService(resolveWorkspaceRoot(vscode));
    panel.webview.onDidReceiveMessage(async (msg) => {
      if (!msg || typeof msg !== "object") return;
      if (msg.type === "ready") {
        webviewReady = true;
        flushWebviewQueue();
        return;
      }
      if (msg.type === "apiRequest") {
        try {
          const reqPayload = { ...(msg.payload || {}) };
          const currentWs = resolveWorkspaceRoot(vscode);
          const allFolders = listVscodeWorkspacePaths(vscode);
          if (!reqPayload.activeWorkspaceUris && currentWs) {
            reqPayload.activeWorkspaceUris = [
              currentWs,
              ...allFolders.filter((w) => w !== currentWs),
            ];
          }
          if (
            msg.routePath === "/api/bundle-snapshot" &&
            typeof reqPayload.workspacePath === "string" &&
            reqPayload.workspacePath.trim()
          ) {
            syncActiveWorkspace(reqPayload.workspacePath.trim(), false);
          }
          if (msg.routePath === "/api/spec-save") {
            requireSavedSpec(vscode, service.resolveWorkspace(reqPayload), reqPayload.relPath);
          }
          if (msg.routePath === "/api/models-and-quota") await syncVsCodeModels(service);
          const result = await service.handleApi(msg.routePath, reqPayload);
          if (["/api/review-comments", "/api/sync", "/api/spec-save"].includes(msg.routePath)) {
            refreshAllViews();
            commentController.refreshOpenDocuments();
          }
          await panel.webview.postMessage({ type: "apiResponse", id: msg.id, result });
        } catch (err) {
          await panel.webview.postMessage({
            type: "apiResponse",
            id: msg.id,
            error: err instanceof Error ? err.message : String(err),
          });
        }
        return;
      }
      if (msg.type === "dispatchPrompt") {
        const targetDispatchWs = msg.workspacePath || resolveWorkspaceRoot(vscode);
        if (targetDispatchWs) {
          syncActiveWorkspace(targetDispatchWs, false);
        }
        await routePromptToHostHarness(
          vscode,
          targetDispatchWs,
          String(msg.message || ""),
          msg.executionMode,
        );
        return;
      }
      if (msg.type === "openFile" && msg.absPath) {
        const uri = vscode.Uri.file(msg.absPath);
        const workspacePath = resolveUriWorkspaceRoot(vscode, uri);
        if (workspacePath) {
          await vscode.commands.executeCommand("flow.openSource", {
            workspacePath, relPath: toPosixRelative(workspacePath, msg.absPath), line: msg.line,
          });
        }
      }
    });
    panel.webview.html = buildWebviewHtml(vscode, panel.webview, resolveWorkspaceRoot(vscode));
    return panel;
  };

  context.subscriptions.push(
    vscode.commands.registerCommand("flow.setup", () =>
      routePromptToHostHarness(vscode, resolveWorkspaceRoot(vscode), formatFlowOperationPrompt("setup"))),
    vscode.commands.registerCommand("flow.openSource", async (arg) => {
      if (!arg?.workspacePath || !arg?.relPath) return;
      const target = resolveContainedPath(arg.workspacePath, arg.relPath);
      if (!target) throw new Error("Document lies outside this workspace.");
      const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(target));
      const line = Math.max(0, (arg.line || 1) - 1);
      await vscode.window.showTextDocument(doc, { selection: new vscode.Range(line, 0, line, 0) });
    }),
    vscode.commands.registerCommand("flow.showGraph", (arg) =>
      vscode.commands.executeCommand("flow.openStudio", { ...arg, subView: "dag" })),
    vscode.commands.registerCommand("flow.openOwned", async (arg) => {
      if (!arg?.flowTask) return;
      const engine = new SpecEngine(arg.workspacePath);
      const spec = engine.readSpec(arg.flowId);
      const task = [...spec.tasks, ...spec.chapters.flatMap((ch) => ch.tasks)].find((t) => t.id === arg.flowTask.id);
      if (!task) throw new Error("Task no longer exists.");
      const paths = [...new Set([...task.files, ...task.tests].map(taskRefPath))];
      const choices = paths.filter((file) => fs.existsSync(resolveContainedPath(arg.workspacePath, file) || ""));
      if (!choices.length) return vscode.window.showInformationMessage("No owned files exist yet.");
      const relPath = choices.length === 1 ? choices[0] : await vscode.window.showQuickPick(choices);
      if (relPath) await vscode.commands.executeCommand("flow.openSource", { workspacePath: arg.workspacePath, relPath });
    }),
    vscode.commands.registerCommand("flow.verifyTask", async (arg) => {
      if (!arg?.flowTask) return;
      const prompt = formatFlowOperationPrompt("review", {
        target: arg.flowTask.id,
        body: `Run the verification in ${arg.relPath}. Report results without modifying source or task state.`,
      });
      await routePromptToHostHarness(vscode, arg.workspacePath, prompt, "read-only");
    }),
    vscode.commands.registerCommand("flow.diff", async (arg) => {
      if (!arg?.workspacePath || !arg.relPath) return;
      const target = resolveContainedPath(arg.workspacePath, arg.relPath);
      if (!target) throw new Error("Document lies outside this workspace.");
      const git = await vscode.extensions.getExtension("vscode.git")?.activate();
      const api = git?.getAPI(1);
      const uri = vscode.Uri.file(target);
      const repo = api?.getRepository(uri);
      if (!repo || !(await repo.show("HEAD", target).catch(() => null))) {
        return vscode.window.showInformationMessage("This specification has no version in HEAD.");
      }
      await vscode.commands.executeCommand("vscode.diff", api.toGitUri(uri, "HEAD"), uri, `${path.basename(target)} · HEAD ↔ Working Tree`);
    }),
    vscode.commands.registerCommand("flow.validatePlan", async () => {
      const ws = resolveWorkspaceRoot(vscode);
      const snap = getCachedSnapshot(ws);
      const active = snap.activeFlowId || snap.specs[0]?.flowId;
      if (!active) return vscode.window.showInformationMessage("Open a specification first.");
      if (validatePlan(ws, active, true)) return vscode.commands.executeCommand("workbench.actions.view.problems");
      return vscode.window.showInformationMessage(`${active} passed Flow preflight.`);
    }),
    vscode.commands.registerCommand("flow.openStudio", async (arg) => {
      const spec = arg?.flowSpec || null;
      const targetWs =
        arg?.workspacePath ||
        resolveActiveEditorWorkspaceRoot(vscode) ||
        resolveWorkspaceRoot(vscode);
      ensureStudioPanel(targetWs);
      const flowId = arg?.flowId || spec?.flowId || null;
      const relPath = arg?.relPath || spec?.relPath || null;
      if (flowId || relPath || arg?.tab) {
        postToWebview({
          type: "navigateTo",
          workspacePath: targetWs,
          flowId,
          relPath,
          tab: arg?.tab || "review",
          subView: arg?.subView || "document",
        });
      }
    }),

    vscode.commands.registerCommand("flow.newSpec", async () => {
      ensureStudioPanel(resolveWorkspaceRoot(vscode));
      postToWebview({ type: "openNewSpec" });
    }),

    vscode.commands.registerCommand("flow.studioHome", async () => {
      ensureStudioPanel(resolveWorkspaceRoot(vscode));
      postToWebview({ type: "navigateHome" });
    }),

    vscode.commands.registerCommand("flow.syncSpecs", async (arg) => {
      const ws = arg?.workspacePath || resolveWorkspaceRoot(vscode);
      const res = await getApiService(ws).handleApi("/api/sync", {
        workspacePath: ws,
        flowId: arg?.flowId || arg?.flowSpec?.flowId || null,
      });
      refreshAllViews(ws);
      const changed = (res.specs || []).reduce((acc, s) => acc + (s.updated_files?.length || 0), 0);
      await vscode.window.showInformationMessage(
        changed > 0 ? `Flow synced ${changed} spec file(s).` : "All Flow spec checklists are in sync.",
      );
    }),

    vscode.commands.registerCommand("flow.reviseSpec", async (arg) => {
      const meta = arg?.flowMeta || arg || {};
      const ws = meta.workspacePath || resolveWorkspaceRoot(vscode);
      const snap = getCachedSnapshot(ws);
      const flowId = meta.flowId || snap.activeFlowId || snap.specs[0]?.flowId;
      if (!flowId) {
        await vscode.window.showInformationMessage("No active Flow spec found in this workspace.");
        return;
      }
      const store = new SpecFeedbackStore(ws);
      const relPath = meta.relPath || `.agents/bundles/specs/${flowId}/spec.md`;
      const prompt = store.buildRevisePrompt(relPath, flowId);
      await routePromptToHostHarness(vscode, ws, prompt);
    }),

    vscode.commands.registerCommand("flow.searchDocs", async () => {
      const query = await vscode.window.showInputBox({
        prompt: "Search local Flow specs and bundle notes (instant BM25)",
      });
      if (!query) return;
      const ws = resolveWorkspaceRoot(vscode);
      const res = await getApiService(ws).handleApi("/api/catalog-search", {
        workspacePath: ws,
        query,
        mode: "bm25",
      });
      const hits = res.hits || [];
      if (hits.length === 0) {
        await vscode.window.showInformationMessage(`No bundle notes matched "${query}".`);
        return;
      }
      const picked = await vscode.window.showQuickPick(
        hits.map((h) => ({
          label: h.title,
          description: `${h.concept_type} · ${h.rel_path}`,
          detail: h.description || h.snippet,
          hit: h,
        })),
      );
      if (picked?.hit) {
        const abs = path.join(picked.hit.workspace_root || ws, picked.hit.rel_path);
        const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(abs));
        await vscode.window.showTextDocument(doc);
      }
    }),

    vscode.commands.registerCommand("flow.dispatchTask", async (arg) => {
      let prompt = arg?.prompt || "";
      if (!prompt && arg?.flowTask) {
        prompt = formatFlowOperationPrompt("implement", { target: `${arg.flowId} ${arg.flowTask.id}` });
      } else if (!prompt && arg?.flowChapter && arg?.flowId) {
        prompt = formatFlowOperationPrompt("implement", {
          target: `${arg.flowId} ${arg.flowChapter.chapterId}`,
        });
      } else if (!prompt && arg?.flowSpec?.recommendedAction?.command) {
        prompt = arg.flowSpec.recommendedAction.command;
      }
      if (!prompt) {
        prompt = await vscode.window.showInputBox({ prompt: "Enter Flow command or prompt to dispatch" });
      }
      if (!prompt) return;
      const targetWs = arg?.workspacePath || resolveWorkspaceRoot(vscode);
      if (targetWs) {
        syncActiveWorkspace(targetWs, true);
      }
      await routePromptToHostHarness(vscode, targetWs, prompt);
    }),

    vscode.commands.registerCommand("flow.quickActions", async () => {
      const ws = resolveWorkspaceRoot(vscode);
      const snap = getCachedSnapshot(ws);
      const active = snap.specs.find((s) => s.flowId === snap.activeFlowId) || snap.specs[0] || null;
      const reviewPrompt = active ? formatFlowOperationPrompt("review", { target: active.flowId }) : "";
      const items = [
        { label: "$(sync) Sync Spec Checklists", action: "sync" },
        ...(active?.recommendedAction
          ? [{ label: `$(play) ${active.recommendedAction.label}`, description: active.recommendedAction.command, action: "recommended" }]
          : []),
        ...(active ? [{ label: `$(checklist) Review ${active.flowId}`, description: reviewPrompt, action: "review" }] : []),
        ...(active && snap.counts.unresolvedComments > 0
          ? [{ label: `$(comment-discussion) Send ${snap.counts.unresolvedComments} Note(s) to Agent`, action: "revise" }]
          : []),
        { label: "$(search) Search Bundle Notes & Specs", action: "search" },
        { label: "$(layout-panel) Open Flow Studio", action: "studio" },
      ];
      const picked = await vscode.window.showQuickPick(items, { placeHolder: "Flow actions for active workspace" });
      if (!picked) return;
      if (picked.action === "sync") await vscode.commands.executeCommand("flow.syncSpecs", { workspacePath: ws });
      else if (picked.action === "recommended") {
        await vscode.commands.executeCommand("flow.dispatchTask", {
          prompt: active.recommendedAction.command,
          workspacePath: ws,
        });
      } else if (picked.action === "review") {
        await vscode.commands.executeCommand("flow.dispatchTask", {
          prompt: reviewPrompt,
          workspacePath: ws,
        });
      } else if (picked.action === "revise") {
        await vscode.commands.executeCommand("flow.reviseSpec", { flowId: active.flowId, workspacePath: ws });
      } else if (picked.action === "search") {
        await vscode.commands.executeCommand("flow.searchDocs");
      } else if (picked.action === "studio") {
        await vscode.commands.executeCommand("flow.openStudio", { workspacePath: ws });
      }
    }),

    vscode.commands.registerCommand("flow.addSpecComment", async (reply) => {
      await commentController.addCommentFromReply(reply);
    }),

    vscode.commands.registerCommand("flow.replySpecComment", async (reply) => {
      await commentController.addCommentFromReply(reply);
    }),

    vscode.commands.registerCommand("flow.resolveSpecComment", async (thread) => {
      await commentController.setThreadResolved(thread, true);
    }),

    vscode.commands.registerCommand("flow.reopenSpecComment", async (thread) => {
      await commentController.setThreadResolved(thread, false);
    }),

    vscode.commands.registerCommand("flow.runEntrypoint", async () => {
      const ws = resolveWorkspaceRoot(vscode);
      const py = detectWorkspacePython(ws);
      const scripts = Object.keys(py.entrypointTargets || {});
      if (scripts.length === 0) {
        await vscode.window.showInformationMessage(
          `Detected Python runner: ${py.manager} (no [project.scripts] declared).`,
        );
        return;
      }
      const picked = await vscode.window.showQuickPick(
        scripts.map((s) => ({ label: s, description: `Run via ${py.manager}` })),
      );
      if (!picked) return;
      const spec = buildEntrypointCommand(ws, picked.label, ["--help"]);
      const term = vscode.window.createTerminal({ name: `Flow: ${picked.label}`, cwd: spec.cwd });
      term.show();
      term.sendText([spec.command, ...spec.args].join(" "));
    }),

    vscode.commands.registerCommand("flow.selectTargetHarness", async () => {
      const choices = ["copilot", "cursor", "claude", "codex", "opencode", "agy"];
      const picked = await vscode.window.showQuickPick(choices.map((c) => ({ label: c })));
      if (picked) {
        await vscode.workspace.getConfiguration("flow").update("defaultHarness", picked.label, true);
      }
    }),
  );
}

export async function activate(context) {
  // `require` goes through the extension host's module hook, which serves the `vscode` API.
  const vscode = createRequire(import.meta.url)("vscode");
  return activateWithVscode(context, vscode);
}

export async function deactivate() {
  if (activeApiService) {
    activeApiService.close();
    activeApiService = null;
  }
  activePanel = null;
  webviewReady = false;
  pendingWebviewMessages = [];
  selectedWorkspaceRoot = null;
  snapshotCache.clear();
}
