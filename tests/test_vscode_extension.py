"""Tests for the editor-native multi-harness VS Code and Cursor extension."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tools.validate import REPO_ROOT

NODE_BIN = shutil.which("node")
EXT_DIR = REPO_ROOT / "vscode-extension"
EXT_ENTRY = EXT_DIR / "src" / "extension.mjs"


def _isolated_env(tmp_path: Path) -> dict[str, str]:
    """Environment that keeps Flow config and runtime state inside `tmp_path`."""
    return {**os.environ, "FLOW_CONFIG_DIR": str(tmp_path / "cfg"), "FLOW_RUNTIME_DIR": str(tmp_path / "rt")}


def _seed_workspace(tmp_path: Path) -> Path:
    """Create a multi-chapter Flow workspace for VS Code extension provider tests."""
    bundles = tmp_path / ".agents" / "bundles"
    ch_dir = bundles / "specs" / "studio-ui" / "chapters" / "ch01-core" / "tasks"
    ch_dir.mkdir(parents=True)
    (bundles / "knowledge" / "architecture").mkdir(parents=True)
    (tmp_path / ".agents" / "setup-state.json").write_text(
        json.dumps({"setup_status": "complete", "bundle_root": ".agents/bundles", "okf_version": "0.2"}),
        encoding="utf-8",
    )
    (bundles / "index.md").write_text('---\nokf_version: "0.2"\nbundle: demo\n---\n', encoding="utf-8")
    (bundles / "specs" / "studio-ui" / "spec.md").write_text(
        "---\n"
        "type: Spec\n"
        "flow_id: studio-ui\n"
        "title: Studio UI\n"
        "state: active\n"
        "has_chapters: true\n"
        "current_chapter: ch01-core\n"
        "---\n\n"
        "## 1. Objective\n\nBuild calm Studio UI.\n\n"
        "## 5. Implementation Plan\n\n"
        "- [~] [ch01-core](chapters/ch01-core/spec.md) — Core slice\n",
        encoding="utf-8",
    )
    (bundles / "specs" / "studio-ui" / "chapters" / "ch01-core" / "spec.md").write_text(
        "---\ntype: Spec\nchapter_id: ch01-core\nstate: active\n---\n\n"
        "## 5. Implementation Plan\n\n- [ ] [t01](tasks/t01-catalog.md) — Catalog\n",
        encoding="utf-8",
    )
    (ch_dir / "t01-catalog.md").write_text(
        "---\ntype: Task\nid: studio-ui:ch01:t01\ntitle: Catalog\nstate: pending\n---\n\nBody.\n",
        encoding="utf-8",
    )
    (bundles / "knowledge" / "architecture" / "catalog.md").write_text(
        "---\ntype: Architecture\ntitle: Bundle Graph\n"
        "description: Zero-Python note search.\nstatus: stable\n---\n\nBody.\n",
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n[project.scripts]\ndemo-cli = "demo:main"\n',
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    return tmp_path


def test_vscode_extension_manifest_declares_bundled_entry_and_editor_native_commands() -> None:
    """The manifest points at the bundled entry, activates on Flow workspaces only, and lists native commands."""
    pkg = json.loads((EXT_DIR / "package.json").read_text(encoding="utf-8"))
    root_pkg = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))
    assert pkg["name"] == "flow-studio"
    assert pkg["version"] == root_pkg["version"]
    assert pkg["main"] == "./extension.js"
    assert "type" not in pkg
    assert pkg["activationEvents"] == [
        "workspaceContains:.agents/setup-state.json",
        "workspaceContains:.agents/bundles/index.md",
    ]
    assert {"esbuild", "@vscode/vsce"} <= set(pkg["devDependencies"])

    contributes = pkg["contributes"]
    containers = contributes["viewsContainers"]["activitybar"]
    assert any(c["id"] == "flowStudio" for c in containers)

    views = contributes["views"]["flowStudio"]
    view_ids = {v["id"] for v in views}
    assert view_ids == {"flowSpecsTree", "flowWork", "flowReview"}
    assert pkg["capabilities"]["untrustedWorkspaces"]["supported"] is False

    cmd_ids = {c["command"] for c in contributes["commands"]}
    assert {
        "flow.openStudio",
        "flow.newSpec",
        "flow.syncSpecs",
        "flow.reviseSpec",
        "flow.searchDocs",
        "flow.dispatchTask",
        "flow.quickActions",
        "flow.addSpecComment",
        "flow.replySpecComment",
        "flow.resolveSpecComment",
        "flow.reopenSpecComment",
        "flow.runEntrypoint",
        "flow.selectTargetHarness",
    } <= cmd_ids
    assert "flow.searchCatalog" not in cmd_ids

    props = contributes["configuration"]["properties"]
    assert "flow.defaultHarness" in props
    assert "flow.executionMode" in props
    assert "flow.catalogDbPath" not in props
    assert set(props["flow.executionMode"]["enum"]) == {
        "direct-workspace",
        "worktree-isolated",
        "read-only",
    }


@pytest.mark.skipif(NODE_BIN is None, reason="node is required")
def test_vscode_extension_comment_controller_status_bar_codelens_and_csp_webview(tmp_path: Path) -> None:
    """Verify SpecCommentController, status bar, SpecsTreeProvider, CodeLenses, and CSP-hardened queued webview."""
    assert NODE_BIN is not None
    ws = _seed_workspace(tmp_path)
    ext_entry = EXT_ENTRY

    probe_js = """
import cp from "node:child_process";
import { syncBuiltinESMExports } from "node:module";
import { pathToFileURL } from "node:url";

const spawned = [];
for (const fn of ["spawnSync", "execFileSync", "spawn", "execFile"]) {
  const orig = cp[fn];
  cp[fn] = function (...a) { spawned.push(String(a[0])); return orig.apply(this, a); };
}
syncBuiltinESMExports();

const extUrl = pathToFileURL(process.argv[1]).href;
const wsPath = process.argv[2];
const watcherHandlers = [];

const registeredCommands = new Map();
const treeProviders = new Map();
const codeLensProviders = [];
const executedHostCommands = [];
let webviewMessageListener = null;
let capturedPanel = null;
const postedWebviewMessages = [];
const createdThreads = [];
const issues = [];
const statusBarItems = [];
let commentControllerRef = null;

const specFilePath = `${wsPath}/.agents/bundles/specs/studio-ui/spec.md`;
const specDocMock = {
  uri: { fsPath: specFilePath, scheme: "file", toString: () => `file://${specFilePath}` },
  lineCount: 14,
  lineAt: (i) => ({ text: `Spec line ${i + 1}` }),
  getText: () => [
    "---",
    "flow_id: studio-ui",
    "state: active",
    "current_chapter: ch01-core",
    "---",
    "# Studio UI",
    "## 5. Implementation Plan",
  ].join("\\n"),
};

const vscodeMock = {
  TreeItemCollapsibleState: { None: 0, Collapsed: 1, Expanded: 2 },
  StatusBarAlignment: { Left: 1, Right: 2 },
  CommentMode: { Editing: 0, Preview: 1 },
  CommentThreadCollapsibleState: { Collapsed: 0, Expanded: 1 },
  ThemeIcon: class ThemeIcon {
    constructor(id) { this.id = id; }
  },
  TreeItem: class TreeItem {
    constructor(label, collapsibleState = 0) {
      this.label = label;
      this.collapsibleState = collapsibleState;
    }
  },
  Range: class Range {
    constructor(sl, sc, el, ec) {
      this.start = { line: sl, character: sc };
      this.end = { line: el, character: ec };
    }
  },
  CodeLens: class CodeLens {
    constructor(range, command) {
      this.range = range;
      this.command = command;
    }
  },
  EventEmitter: class EventEmitter {
    constructor() {
      this.listeners = [];
      this.event = (fn) => { this.listeners.push(fn); return { dispose() {} }; };
    }
    fire(val) { for (const fn of this.listeners) fn(val); }
  },
  Uri: {
    file: (p) => ({ fsPath: p, scheme: "file", toString: () => `file://${p}` }),
  },
  ViewColumn: { One: 1, Beside: 2 },
  comments: {
    createCommentController: (id, label) => {
      commentControllerRef = {
        id,
        label,
        commentingRangeProvider: null,
        createCommentThread: (uri, range, comments) => {
          const thread = { uri, range, comments, disposed: false, dispose() { this.disposed = true; } };
          createdThreads.push(thread);
          return thread;
        },
        dispose() {},
      };
      return commentControllerRef;
    },
  },
  workspace: {
    workspaceFolders: [{ uri: { fsPath: wsPath } }],
    textDocuments: [specDocMock],
    getConfiguration: () => ({
      get: (key, defVal) => {
        if (key === "defaultHarness") return "copilot";
        if (key === "executionMode") return "direct-workspace";
        return defVal;
      },
      update: async () => {},
    }),
    createFileSystemWatcher: (glob) => ({
      glob,
      onDidChange: (fn) => { watcherHandlers.push(fn); return { dispose() {} }; },
      onDidCreate: (fn) => { watcherHandlers.push(fn); return { dispose() {} }; },
      onDidDelete: (fn) => { watcherHandlers.push(fn); return { dispose() {} }; },
      dispose() {},
    }),
    openTextDocument: async (uri) => ({ ...specDocMock, uri }),
  },
  window: {
    createStatusBarItem: () => {
      const item = {
        text: "", tooltip: "", command: "", shown: false,
        show() { this.shown = true; }, hide() { this.shown = false; }, dispose() {},
      };
      statusBarItems.push(item);
      return item;
    },
    registerTreeDataProvider: (id, provider) => {
      treeProviders.set(id, provider);
      return { dispose() {} };
    },
    createWebviewPanel: () => {
      capturedPanel = {
        webview: {
          html: "",
          cspSource: "https://test.vscode-cdn.net",
          asWebviewUri: (u) => u.toString(),
          onDidReceiveMessage: (fn) => { webviewMessageListener = fn; return { dispose() {} }; },
          postMessage: async (msg) => { postedWebviewMessages.push(msg); return true; },
        },
        onDidDispose: () => ({ dispose() {} }),
        reveal: () => {},
      };
      return capturedPanel;
    },
    showInformationMessage: async () => undefined,
    showWarningMessage: async () => undefined,
    showQuickPick: async (items) => items[0],
    showInputBox: async () => "Bundle Graph",
    showTextDocument: async () => {},
    createTerminal: () => ({ show() {}, sendText() {} }),
  },
  DiagnosticSeverity: { Error: 0, Warning: 1 },
  Diagnostic: class Diagnostic {
    constructor(range, message, severity) { Object.assign(this, {range, message, severity}); }
  },
  languages: {
    createDiagnosticCollection: () => ({
      clear: () => { issues.length = 0; },
      set: (uri, items) => issues.push(...items.map(item => ({file: uri.fsPath, code: item.code}))),
      dispose() {},
    }),
    registerCodeLensProvider: (_sel, provider) => {
      codeLensProviders.push(provider);
      return { dispose() {} };
    },
  },
  commands: {
    registerCommand: (id, fn) => {
      registeredCommands.set(id, fn);
      return { dispose() {} };
    },
    executeCommand: async (id, ...args) => {
      executedHostCommands.push({ id, args });
    },
  },
};

const mod = await import(extUrl);
const extUri = vscodeMock.Uri.file(process.argv[3]);
const context = { extensionPath: process.argv[3], extensionUri: extUri, subscriptions: [] };
await mod.activateWithVscode(context, vscodeMock);
const spawnsDuringActivation = spawned.length;
const statusBarTextAtActivation = statusBarItems[0]?.text || "";
await new Promise((r) => setTimeout(r, 20));
const spawnsAfterFirstPaint = spawned.length;

let treeRefreshes = 0;
treeProviders.get("flowSpecsTree").onDidChangeTreeData(() => { treeRefreshes += 1; });
for (let i = 0; i < 20; i += 1) watcherHandlers[i % watcherHandlers.length]();
await new Promise((r) => setTimeout(r, 450));
const refreshesAfterBurst = treeRefreshes;

const ranges = commentControllerRef.commentingRangeProvider.provideCommentingRanges(specDocMock);
const draftThread = {
  uri: specDocMock.uri,
  range: new vscodeMock.Range(5, 0, 5, 0),
  dispose() {},
};
await registeredCommands.get("flow.addSpecComment")({ thread: draftThread, text: "Clarify retry backoff." });
const openThread = createdThreads.find((t) => !t.disposed && t.flowMeta?.commentId);
await registeredCommands.get("flow.replySpecComment")({ thread: openThread, text: "Use exponential backoff." });

const lensesWithNotes = await codeLensProviders[0].provideCodeLenses(specDocMock);
await registeredCommands.get("flow.reviseSpec")({ flowId: "studio-ui", workspacePath: wsPath });

const reviewRows = await treeProviders.get("flowReview").getChildren();
const latestOpenThread = [...createdThreads].reverse().find((t) => !t.disposed && t.flowMeta?.commentId);
await registeredCommands.get("flow.resolveSpecComment")(latestOpenThread);
const resolvedThread = [...createdThreads].reverse().find((t) => !t.disposed && t.flowMeta?.commentId);

const specsTree = treeProviders.get("flowSpecsTree");
const rootSpecs = await specsTree.getChildren();
const childChapters = await specsTree.getChildren(rootSpecs[0]);
const activeRows = await treeProviders.get("flowWork").getChildren();
await registeredCommands.get("flow.dispatchTask")(activeRows[0]);
await registeredCommands.get("flow.validatePlan")();

await registeredCommands.get("flow.openStudio")({
  flowId: "studio-ui",
  relPath: ".agents/bundles/specs/studio-ui/spec.md",
});
const queuedBeforeReady = postedWebviewMessages.length;
await webviewMessageListener({ type: "ready" });
const navAfterReady = postedWebviewMessages.find((m) => m.type === "navigateTo");
const save = { type: "apiRequest", routePath: "/api/spec-save", payload: {
  workspacePath: wsPath, relPath: activeRows[0].relPath, raw: "edit", baseRaw: "base",
}};
vscodeMock.workspace.isTrusted = false;
await webviewMessageListener({...save, id: 21});
vscodeMock.workspace.isTrusted = true;
specDocMock.isDirty = true;
await webviewMessageListener({...save, id: 22});
specDocMock.isDirty = false;

await webviewMessageListener({
  type: "apiRequest",
  id: 42,
  routePath: "/api/bundle-snapshot",
  payload: { workspacePath: wsPath },
});

await mod.deactivate();

process.stdout.write(JSON.stringify({
  spawnsDuringActivation,
  spawnsAfterFirstPaint,
  statusBarTextAtActivation,
  refreshesAfterBurst,
  rangeCount: ranges.length,
  openThreadCount: latestOpenThread.comments.length,
  resolvedContextValue: resolvedThread.contextValue,
  lensTitles: lensesWithNotes.map((l) => l.command.title),
  statusBarText: statusBarItems[0]?.text || "",
  specLabels: rootSpecs.map((item) => item.label),
  chapterLabels: childChapters.map((item) => item.label),
  issues,
  taskId: activeRows[0].flowTask.id,
  workCommand: activeRows[0].command.command,
  reviewLabels: reviewRows.map(r => r.label),
  webviewHtml: capturedPanel ? capturedPanel.webview.html : "",
  queuedBeforeReady,
  navAfterReady,
  postedWebviewMessages,
  executedHostCommands,
}) + "\\n");
"""
    proc = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", probe_js, str(ext_entry), str(ws), str(EXT_DIR)],
        text=True,
        capture_output=True,
        cwd=str(REPO_ROOT),
        env=_isolated_env(tmp_path),
        check=True,
    )
    out = json.loads(proc.stdout)
    assert out["spawnsDuringActivation"] == 0
    assert out["spawnsAfterFirstPaint"] == 0
    assert out["statusBarTextAtActivation"] == ""
    assert out["refreshesAfterBurst"] == 1
    assert not (tmp_path / "cfg" / "studio-cache.sqlite").exists()
    assert any(
        issue["file"].endswith("t01-catalog.md") and issue["code"] == "VERIFICATION_MISSING" for issue in out["issues"]
    )
    assert out["taskId"] == "studio-ui:ch01:t01"
    assert out["workCommand"] == "flow.openStudio"
    assert out["reviewLabels"] == ["Clarify retry backoff."]
    errors = {m.get("id"): m.get("error") for m in out["postedWebviewMessages"]}
    assert "Trust this workspace" in errors[21]
    assert "unsaved Markdown" in errors[22]
    assert any(
        cmd["id"] == "workbench.action.chat.open" and out["taskId"] in cmd["args"][0]["query"]
        for cmd in out["executedHostCommands"]
    )
    assert out["rangeCount"] == 1
    assert out["openThreadCount"] == 2
    assert out["resolvedContextValue"] == "flowReviewResolved"
    assert any("Revise (1 open note)" in t for t in out["lensTitles"])
    assert any("Sync" in t for t in out["lensTitles"])
    assert "studio-ui" in out["statusBarText"]
    assert any("Studio UI" in lbl for lbl in out["specLabels"])
    assert any("ch01-core" in lbl for lbl in out["chapterLabels"])
    assert "Content-Security-Policy" in out["webviewHtml"]
    assert "nonce-" in out["webviewHtml"]
    assert "flow-vscode-theme-bridge" in out["webviewHtml"]
    assert out["queuedBeforeReady"] == 0
    assert out["navAfterReady"]["flowId"] == "studio-ui"
    api_resp = next(m for m in out["postedWebviewMessages"] if m.get("type") == "apiResponse" and m.get("id") == 42)
    assert api_resp["result"]["specs"][0]["flowId"] == "studio-ui"
    assert any(
        cmd["id"] == "workbench.action.chat.open"
        and "/flow:flow " in cmd["args"][0]["query"]
        and "studio-ui" in cmd["args"][0]["query"]
        for cmd in out["executedHostCommands"]
    )


@pytest.mark.skipif(NODE_BIN is None, reason="node is required")
def test_vscode_extension_follows_active_editor_workspace_and_syncs_webview(tmp_path: Path) -> None:
    """Verify VS Code extension tracks activeTextEditor across multi-root workspaces and syncs with the webview."""
    assert NODE_BIN is not None
    ws_alpha = _seed_workspace(tmp_path / "alpha")
    ws_beta = _seed_workspace(tmp_path / "beta")
    beta_spec = ws_beta / ".agents" / "bundles" / "specs" / "studio-ui" / "spec.md"
    beta_spec.write_text(
        beta_spec.read_text(encoding="utf-8")
        .replace("flow_id: studio-ui", "flow_id: beta-plan")
        .replace("title: Studio UI", "title: Beta Workspace Plan"),
        encoding="utf-8",
    )
    ext_entry = EXT_ENTRY

    probe_js = """
import { pathToFileURL } from "node:url";

const extUrl = pathToFileURL(process.argv[1]).href;
const wsAlpha = process.argv[2];
const wsBeta = process.argv[3];

const registeredCommands = new Map();
const treeProviders = new Map();
const postedWebviewMessages = [];
let activeEditorChangeHandler = null;
let webviewMessageListener = null;
let capturedPanel = null;

const vscodeMock = {
  TreeItemCollapsibleState: { None: 0, Collapsed: 1, Expanded: 2 },
  TreeItem: class TreeItem {
    constructor(label, collapsibleState = 0) {
      this.label = label;
      this.collapsibleState = collapsibleState;
    }
  },
  Range: class Range {
    constructor(sl, sc, el, ec) {
      this.start = { line: sl, character: sc };
      this.end = { line: el, character: ec };
    }
  },
  CodeLens: class CodeLens {
    constructor(range, command) {
      this.range = range;
      this.command = command;
    }
  },
  EventEmitter: class EventEmitter {
    constructor() {
      this.listeners = [];
      this.event = (fn) => { this.listeners.push(fn); return { dispose() {} }; };
    }
    fire(val) { for (const fn of this.listeners) fn(val); }
  },
  Uri: {
    file: (p) => ({ fsPath: p, scheme: "file", toString: () => `file://${p}` }),
  },
  ViewColumn: { One: 1 },
  workspace: {
    workspaceFolders: [
      { uri: { fsPath: wsAlpha } },
      { uri: { fsPath: wsBeta } },
    ],
    getWorkspaceFolder: (uri) => {
      if (!uri?.fsPath) return undefined;
      if (uri.fsPath.startsWith(wsBeta)) return { uri: { fsPath: wsBeta } };
      if (uri.fsPath.startsWith(wsAlpha)) return { uri: { fsPath: wsAlpha } };
      return undefined;
    },
    getConfiguration: () => ({
      get: (key, defVal) => defVal,
      update: async () => {},
    }),
    createFileSystemWatcher: () => ({
      onDidChange: () => ({ dispose() {} }),
      onDidCreate: () => ({ dispose() {} }),
      onDidDelete: () => ({ dispose() {} }),
      dispose() {},
    }),
    onDidChangeWorkspaceFolders: () => ({ dispose() {} }),
    openTextDocument: async (uri) => ({ uri }),
  },
  window: {
    activeTextEditor: { document: { uri: { fsPath: `${wsBeta}/pyproject.toml` } } },
    onDidChangeActiveTextEditor: (fn) => {
      activeEditorChangeHandler = fn;
      return { dispose() {} };
    },
    registerTreeDataProvider: (id, provider) => {
      treeProviders.set(id, provider);
      return { dispose() {} };
    },
    createWebviewPanel: () => {
      capturedPanel = {
        webview: {
          html: "",
          cspSource: "https://test.vscode-cdn.net",
          asWebviewUri: (u) => u.toString(),
          onDidReceiveMessage: (fn) => { webviewMessageListener = fn; return { dispose() {} }; },
          postMessage: async (msg) => { postedWebviewMessages.push(msg); return true; },
        },
        onDidDispose: () => ({ dispose() {} }),
        reveal: () => {},
      };
      return capturedPanel;
    },
    showInformationMessage: async () => undefined,
    showQuickPick: async (items) => items[0],
    showInputBox: async () => undefined,
    showTextDocument: async () => {},
    createTerminal: () => ({ show() {}, sendText() {} }),
  },
  languages: {
    registerCodeLensProvider: () => ({ dispose() {} }),
  },
  commands: {
    registerCommand: (id, fn) => {
      registeredCommands.set(id, fn);
      return { dispose() {} };
    },
    executeCommand: async () => {},
  },
  lm: {
    selectChatModels: async () => [
      {
        id: "gpt-5.4",
        vendor: "openai",
        family: "gpt-5",
        maxInputTokens: 200000,
        capabilities: { toolCalling: true, reasoning: true, efforts: ["medium", "high", "xhigh"] },
      },
      {
        id: "claude-opus-4-6",
        vendor: "anthropic",
        family: "claude",
        maxInputTokens: 200000,
        capabilities: { toolCalling: true, reasoning: true, efforts: ["high", "xhigh"] },
      },
    ],
    onDidChangeChatModels: () => ({ dispose() {} }),
  },
};

const mod = await import(extUrl);
const extUri = vscodeMock.Uri.file(process.argv[4]);
const context = { extensionPath: process.argv[4], extensionUri: extUri, subscriptions: [] };
await mod.activateWithVscode(context, vscodeMock);

const specsTree = treeProviders.get("flowSpecsTree");
const initialSpecs = await specsTree.getChildren();

await registeredCommands.get("flow.openStudio")();
await webviewMessageListener({ type: "ready" });
await webviewMessageListener({
  type: "apiRequest",
  id: 3,
  routePath: "/api/models-and-quota",
  payload: { workspacePath: wsBeta, harness: "vscode" },
});
await webviewMessageListener({
  type: "apiRequest",
  id: 1,
  routePath: "/api/studio-context",
  payload: {},
});

vscodeMock.window.activeTextEditor = { document: { uri: { fsPath: `${wsAlpha}/pyproject.toml` } } };
activeEditorChangeHandler(vscodeMock.window.activeTextEditor);
const specsAfterEditorSwitch = await specsTree.getChildren();

await webviewMessageListener({
  type: "apiRequest",
  id: 2,
  routePath: "/api/bundle-snapshot",
  payload: { workspacePath: wsBeta, registerWorkspace: true },
});
const specsAfterWebviewSwitch = await specsTree.getChildren();

await mod.deactivate();

process.stdout.write(JSON.stringify({
  initialSpecLabels: initialSpecs.map((i) => i.label),
  specsAfterEditorSwitch: specsAfterEditorSwitch.map((i) => i.label),
  specsAfterWebviewSwitch: specsAfterWebviewSwitch.map((i) => i.label),
  webviewHtml: capturedPanel ? capturedPanel.webview.html : "",
  postedWebviewMessages,
}) + "\\n");
"""
    proc = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", probe_js, str(ext_entry), str(ws_alpha), str(ws_beta), str(EXT_DIR)],
        text=True,
        capture_output=True,
        cwd=str(REPO_ROOT),
        env=_isolated_env(tmp_path),
        check=True,
    )
    out = json.loads(proc.stdout)
    assert any("Beta Workspace Plan" in lbl for lbl in out["initialSpecLabels"])
    assert any("Studio UI" in lbl for lbl in out["specsAfterEditorSwitch"])
    assert any("Beta Workspace Plan" in lbl for lbl in out["specsAfterWebviewSwitch"])
    assert json.dumps(str(ws_beta)) in out["webviewHtml"]
    ctx_resp = next(m for m in out["postedWebviewMessages"] if m.get("type") == "apiResponse" and m.get("id") == 1)
    assert ctx_resp["result"]["defaultWorkspace"] == str(ws_beta)
    assert str(ws_alpha) in ctx_resp["result"]["workspaces"]
    models_resp = next(m for m in out["postedWebviewMessages"] if m.get("type") == "apiResponse" and m.get("id") == 3)
    vs_candidates = models_resp["result"].get("dynamicByHarness", {}).get("vscode", {}).get("candidates", [])
    discovered_ids = {c["model"] for c in vs_candidates}
    assert "gpt-5.4" in discovered_ids
    assert not (ws_beta / ".github").exists()
    ws_events = [
        m["event"]
        for m in out["postedWebviewMessages"]
        if m.get("type") == "studioEvent" and m.get("event", {}).get("type") == "workspace.changed"
    ]
    assert any(ev["workspacePath"] == str(ws_alpha) for ev in ws_events)


def _fake_editor_cli(bin_dir: Path, name: str, log: Path, installed: str | None) -> None:
    """Write a stand-in editor CLI that logs its arguments and reports `installed` from --list-extensions."""
    listing = f"cofin.flow-studio@{installed}" if installed else "ms-python.python@2026.1.0"
    script = bin_dir / name
    script.write_text(
        "#!/bin/sh\n"
        f'echo "{name} $*" >> "{log}"\n'
        f'if [ "$1" = "--list-extensions" ]; then echo "{listing}"; fi\n'
        "exit 0\n",
        encoding="utf-8",
    )
    script.chmod(0o755)


@pytest.mark.skipif(NODE_BIN is None or os.name == "nt", reason="node and a POSIX shell are required")
def test_vscode_extension_installer_uses_editor_cli_install_extension(tmp_path: Path) -> None:
    """install.mjs installs the .vsix through each editor CLI on PATH and honours --update-only / --if-needed."""
    assert NODE_BIN is not None
    version = json.loads((EXT_DIR / "package.json").read_text(encoding="utf-8"))["version"]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "cli.log"
    _fake_editor_cli(bin_dir, "code", log, installed="0.0.1")
    _fake_editor_cli(bin_dir, "cursor", log, installed=None)
    _fake_editor_cli(bin_dir, "windsurf", log, installed=version)
    vsix = tmp_path / "flow-studio.vsix"
    vsix.write_bytes(b"PK")
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{Path(NODE_BIN).parent}"}

    node = NODE_BIN

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [node, str(EXT_DIR / "install.mjs"), *args], text=True, capture_output=True, env=env, check=True
        )

    plan = json.loads(run("--dry-run", "--update-only", "--if-needed").stdout)
    actions = {r["editor"]: r["action"] for r in plan["results"]}
    assert actions == {"vscode": "install", "windsurf": "up-to-date"}

    log.write_text("", encoding="utf-8")
    out = run("--vsix", str(vsix), "--update-only", "--if-needed")
    assert "vscode (" in out.stdout and ": installed" in out.stdout
    install_calls = [line for line in log.read_text(encoding="utf-8").splitlines() if "--install-extension" in line]
    assert install_calls == [f"code --install-extension {vsix} --force"]

    log.write_text("", encoding="utf-8")
    run("--vsix", str(vsix), "--target", "cursor")
    assert log.read_text(encoding="utf-8").splitlines() == [f"cursor --install-extension {vsix} --force"]


@pytest.mark.skipif(NODE_BIN is None or os.name == "nt", reason="node and a POSIX shell are required")
def test_vscode_extension_installer_runs_through_npm_bin_symlink(tmp_path: Path) -> None:
    """The installer runs when launched through a node_modules/.bin symlink, as npx does."""
    assert NODE_BIN is not None
    bin_dir = tmp_path / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True)
    bin_link = bin_dir / "flow-studio-vscode"
    bin_link.symlink_to(EXT_DIR / "install.mjs")
    cli_dir = tmp_path / "bin"
    cli_dir.mkdir()
    _fake_editor_cli(cli_dir, "code", tmp_path / "cli.log", installed=None)
    proc = subprocess.run(
        [NODE_BIN, str(bin_link), "--dry-run"],
        text=True,
        capture_output=True,
        cwd=str(tmp_path),
        env={**os.environ, "PATH": f"{cli_dir}{os.pathsep}{Path(NODE_BIN).parent}"},
        check=True,
    )
    expected = [{"editor": "vscode", "cli": str(cli_dir / "code"), "action": "install"}]
    assert json.loads(proc.stdout)["results"] == expected


@pytest.mark.skipif(
    NODE_BIN is None or not (EXT_DIR / "node_modules" / "esbuild").is_dir(),
    reason="node and vscode-extension dev dependencies (npm ci --prefix vscode-extension) required",
)
def test_vscode_extension_bundle_activates_through_require(tmp_path: Path) -> None:
    """The esbuild bundle loads through CommonJS `require("vscode")` and activates without spawning processes."""
    assert NODE_BIN is not None
    subprocess.run([NODE_BIN, str(EXT_DIR / "build.mjs")], cwd=str(REPO_ROOT), check=True, capture_output=True)
    bundle = EXT_DIR / "dist" / "pkg" / "extension.js"
    assert (EXT_DIR / "dist" / "pkg" / "web" / "index.html").is_file()
    ws = _seed_workspace(tmp_path / "ws")
    probe = """
const Module = require("node:module");
const cp = require("node:child_process");
let spawns = 0;
for (const fn of ["spawnSync", "execFileSync", "spawn", "execFile"]) {
  const orig = cp[fn];
  cp[fn] = function (...a) { spawns += 1; return orig.apply(this, a); };
}
const d = { dispose() {} };
const cmds = new Set();
const vscode = {
  EventEmitter: class { constructor() { this.event = () => d; } fire() {} },
  TreeItem: class {}, TreeItemCollapsibleState: { None: 0 }, StatusBarAlignment: { Left: 1 },
  Uri: { file: (p) => ({ fsPath: p }) },
  window: { createStatusBarItem: () => ({ show() {}, hide() {}, dispose() {} }), registerTreeDataProvider: () => d },
  languages: { registerCodeLensProvider: () => d },
  workspace: {
    workspaceFolders: [{ uri: { fsPath: process.argv[2] } }], textDocuments: [],
    createFileSystemWatcher: () => ({ onDidChange() {}, onDidCreate() {}, onDidDelete() {}, dispose() {} }),
  },
  commands: { registerCommand: (id) => { cmds.add(id); return d; } },
};
const load = Module._load;
Module._load = function (req, ...rest) { return req === "vscode" ? vscode : load.call(this, req, ...rest); };
const ext = require(process.argv[1]);
const ctx = { subscriptions: [] };
Promise.resolve(ext.activate(ctx)).then(() => new Promise((r) => setTimeout(r, 30))).then(async () => {
  for (const s of ctx.subscriptions) s.dispose?.();
  await ext.deactivate();
  process.stdout.write(JSON.stringify({ commands: cmds.size, spawns }) + "\\n");
});
"""
    proc = subprocess.run(
        [NODE_BIN, "-e", probe, str(bundle), str(ws)],
        text=True,
        capture_output=True,
        cwd=str(tmp_path),
        env=_isolated_env(tmp_path),
        check=True,
    )
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    manifest = json.loads((EXT_DIR / "package.json").read_text(encoding="utf-8"))
    assert out == {"commands": len(manifest["contributes"]["commands"]), "spawns": 0}


@pytest.mark.skipif(NODE_BIN is None, reason="node is required")
@pytest.mark.parametrize("flag", ("--help", "-h"))
def test_vscode_extension_installer_help_prints_usage_without_installing(tmp_path: Path, flag: str) -> None:
    """Verify --help prints usage and leaves the target extensions directory untouched."""
    assert NODE_BIN is not None
    ext_dir = tmp_path / "extensions"
    proc = subprocess.run(
        [NODE_BIN, str(EXT_DIR / "install.mjs"), flag],
        text=True,
        capture_output=True,
        cwd=str(tmp_path),
        check=True,
    )
    assert proc.stdout.startswith("Usage: flow-studio-vscode")
    assert "--target <name>" in proc.stdout
    assert "--update-only" in proc.stdout
    assert not ext_dir.exists()


@pytest.mark.skipif(NODE_BIN is None, reason="node is required")
def test_vscode_extension_installer_builds_locally_when_release_asset_is_missing(tmp_path: Path) -> None:
    """A 404 for the release checksum falls back to a local build; other download errors still fail."""
    assert NODE_BIN is not None
    version = "0.0.0-test"
    probe = f"""
import {{ AssetNotFoundError, resolveVsix }} from {json.dumps((EXT_DIR / "install.mjs").as_uri())};
const built = [];
const missing = await resolveVsix({{
  version: "{version}",
  fetchAsset: async (url) => {{ throw new AssetNotFoundError(url); }},
  buildLocal: (v) => {{ built.push(v); return "/built/flow-studio.vsix"; }},
}});
let offline = null;
try {{
  await resolveVsix({{
    version: "{version}",
    fetchAsset: async () => {{ throw new Error("network down"); }},
    buildLocal: () => {{ throw new Error("must not build"); }},
  }});
}} catch (err) {{
  offline = err.message;
}}
process.stdout.write(JSON.stringify({{ missing, built, offline }}) + "\\n");
"""
    proc = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", probe],
        text=True,
        capture_output=True,
        env={**os.environ, "XDG_CACHE_HOME": str(tmp_path / "cache"), "LOCALAPPDATA": str(tmp_path / "cache")},
        check=True,
    )
    out = json.loads(proc.stdout)
    assert out == {"missing": "/built/flow-studio.vsix", "built": [version], "offline": "network down"}


@pytest.mark.skipif(NODE_BIN is None or os.name == "nt", reason="node and a POSIX shell are required")
@pytest.mark.parametrize(("args", "expected"), ((("--target", "vscode"), 1), (("--update-only",), 0)))
def test_vscode_extension_installer_exits_nonzero_when_nothing_installs(
    tmp_path: Path, args: tuple[str, ...], expected: int
) -> None:
    """With no editor CLI on PATH the installer fails, except --update-only where nothing to update is success."""
    assert NODE_BIN is not None
    empty_bin = tmp_path / "bin"
    empty_bin.mkdir()
    proc = subprocess.run(
        [NODE_BIN, str(EXT_DIR / "install.mjs"), *args],
        text=True,
        capture_output=True,
        env={**os.environ, "PATH": str(empty_bin)},
        check=False,
    )
    assert proc.returncode == expected
