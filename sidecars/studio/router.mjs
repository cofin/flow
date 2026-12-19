/**
 * Unified backend API service shared across Antigravity `SidecarApp`, standalone loopback HTTP/SSE server,
 * and VS Code / Cursor Webview (`vscode-extension/extension.mjs`).
 */

import { isDeepStrictEqual } from "node:util";
import { FrontmatterCodec } from "./core/frontmatter.mjs";
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { A2AFacade } from "./a2a.mjs";
import { ActivityMonitor } from "./activity-monitor.mjs";
import { AntigravityBridge } from "./bridges/antigravity.mjs";
import { CrossHarnessRunner } from "./bridges/cli.mjs";
import { buildEntrypointCommand, detectWorkspacePython } from "./bridges/python.mjs";
import { resolveContainedPath } from "./core/containment.mjs";
import { writeTextAtomic, isInternalSidecarPath, sha1Hex, uriToWorkspacePath } from "./core/fs-io.mjs";
import { readCurrentBranch } from "./core/worktree.mjs";
import { CatalogBridge, DEFAULT_PLUGIN_ROOT } from "./knowledge/catalog.mjs";
import {
  initKnowledgeCatalog,
  pullBundleFromKnowledgeCatalog,
  pushBundleToKnowledgeCatalog,
} from "./knowledge/kc-sync.mjs";
import { splitOkfFrontmatter, migrateOkfBundle, scanOkfBundle, validateOkfBundle } from "./knowledge/okf-v03.mjs";
import { DynamicModelCatalog } from "./models/inventory.mjs";
import { AdaptiveModelRouter, DecisionEngine } from "./models/routing.mjs";
import { BundleSnapshotBuilder } from "./snapshot.mjs";
import { WorkspaceBundleMigrator } from "./spec/bundle-migrator.mjs";
import { SpecFeedbackStore } from "./spec/feedback.mjs";
import {
  GitBranchSpecScanner,
  OrphanSpecBranchSync,
  RemoteRepoSpecClient,
  SpecBranchPuller,
  SpecPrPublisher,
} from "./spec/git-spec-branch.mjs";
import { ReviewRoster } from "./spec/review-roster.mjs";
import { SpecEngine, executionGraph } from "./spec/spec-engine.mjs";
import { TaskPlanner } from "./spec/task-planner.mjs";
import { WorkspaceSync } from "./spec/workspace-sync.mjs";
import { WorkspacePermissionAdvisor, WorkspaceRegistry } from "./workspaces.mjs";

const MAX_WORKSPACE_ASSET_BYTES = 32 * 1024 * 1024;
const ASSET_MIME_MAP = new Map([
  [".png", "image/png"],
  [".jpg", "image/jpeg"],
  [".jpeg", "image/jpeg"],
  [".gif", "image/gif"],
  [".webp", "image/webp"],
  [".svg", "image/svg+xml"],
  [".ico", "image/x-icon"],
  [".mp4", "video/mp4"],
  [".webm", "video/webm"],
  [".mov", "video/quicktime"],
  [".pdf", "application/pdf"],
  [".json", "application/json; charset=utf-8"],
  [".txt", "text/plain; charset=utf-8"],
  [".md", "text/markdown; charset=utf-8"],
]);

const READ_DEADLINE_MS = 20_000;

export class StudioRequestError extends Error {}

/** A shared read did not settle within its deadline; the computation keeps running for the next request. */
export class StudioBusyError extends Error {
  constructor() {
    super("Flow Studio is still computing this view; retry shortly.");
  }
}

export class StudioApiService {
  /**
   * @param {{ env?: NodeJS.ProcessEnv, pluginRoot?: string, onEvent?: (event: any) => void, readDeadlineMs?: number }} [options]
   */
  constructor(options = {}) {
    this.env = options.env || process.env;
    this.readDeadlineMs = Number(options.readDeadlineMs) > 0 ? Number(options.readDeadlineMs) : READ_DEADLINE_MS;
    /** @type {Map<string, Promise<any>>} */
    this.inflightReads = new Map();
    this.pluginRoot = path.resolve(options.pluginRoot || DEFAULT_PLUGIN_ROOT);
    this.onEvent = options.onEvent || (() => {});

    const explicitEnvDefault = this.env.FLOW_STUDIO_DEFAULT_WORKSPACE
      ? path.resolve(this.env.FLOW_STUDIO_DEFAULT_WORKSPACE)
      : null;
    /** A host-supplied default (standalone `--workspace`, VS Code folder) outranks discovered workspaces. */
    this.explicitDefaultWorkspace = explicitEnvDefault && fs.existsSync(explicitEnvDefault) ? explicitEnvDefault : null;
    const cwdCandidate = process.cwd() ? path.resolve(process.cwd()) : null;
    this.workspaceRegistry = new WorkspaceRegistry(explicitEnvDefault || cwdCandidate, {
      env: this.env,
      explicitDefault: Boolean(explicitEnvDefault),
    });
    const safeCwd =
      cwdCandidate && !isInternalSidecarPath(cwdCandidate) ? cwdCandidate : null;
    this.defaultWorkspace =
      explicitEnvDefault || safeCwd || this.workspaceRegistry.getLastActiveWorkspace() || this.pluginRoot;

    this.catalog = new CatalogBridge({
      pluginRoot: this.pluginRoot,
      workspaceRoot: this.defaultWorkspace,
      env: this.env,
      dbPath: this.env.FLOW_CATALOG_DB,
      embedder: this.env.FLOW_CATALOG_EMBEDDER,
    });
    this.coordinator = new AntigravityBridge(this.env);
    this.harnessRunner = new CrossHarnessRunner({
      defaultWorkspace: this.defaultWorkspace,
      env: this.env,
      onEvent: (evt) => this.onEvent(evt),
    });
    this.a2a = new A2AFacade(this.harnessRunner);
    this.activityMonitor = new ActivityMonitor({
      env: this.env,
      antigravityBridge: this.coordinator,
      codexBridge: this.harnessRunner.codexBridge,
      cliRunner: this.harnessRunner,
    });
    /** @type {Set<string>} */
    this.indexedWorkspaces = new Set();
  }

  /**
   * Read a confined binary/text workspace asset after canonical realpath + size validation.
   *
   * @param {string} ws
   * @param {string} relPath
   */
  readWorkspaceAssetBytes(ws, relPath) {
    const clean = String(relPath || "").replace(/\\/g, "/").replace(/^\/+/, "").trim();
    if (!clean || clean.split("/").includes("..")) {
      throw new StudioRequestError("Invalid workspace asset path");
    }
    const realRoot = fs.realpathSync(ws);
    const candidate = path.resolve(realRoot, clean);
    if (!fs.existsSync(candidate)) {
      throw new StudioRequestError(`Workspace asset not found: ${clean}`);
    }
    const realTarget = fs.realpathSync(candidate);
    if (realTarget !== realRoot && !realTarget.startsWith(`${realRoot}${path.sep}`)) {
      throw new StudioRequestError("Workspace asset path escapes workspace root");
    }
    const stat = fs.statSync(realTarget);
    if (!stat.isFile()) {
      throw new StudioRequestError(`Workspace asset is not a file: ${clean}`);
    }
    if (stat.size > MAX_WORKSPACE_ASSET_BYTES) {
      throw new StudioRequestError(`Workspace asset exceeds 32 MiB limit (${stat.size} bytes)`);
    }
    const ext = path.extname(realTarget).toLowerCase();
    const mimeType = ASSET_MIME_MAP.get(ext) || "application/octet-stream";
    return {
      relPath: clean,
      mimeType,
      sizeBytes: stat.size,
      bytes: fs.readFileSync(realTarget),
    };
  }

  /**
   * Ingest live VS Code / Copilot chat model metadata into the shared catalog.
   *
   * @param {any[]} chatModels
   * @returns {Promise<any[]>}
   */
  async ingestVsCodeChatModels(chatModels) {
    this.harnessRunner.modelCatalog.ingestVsCodeChatModels(chatModels);
    return this.harnessRunner.modelCatalog.discoverHarnessCatalog({ harness: "vscode" });
  }

  /**
   * @param {Record<string, any>} data
   */
  resolveWorkspace(data = {}) {
    if (typeof data.workspaceUri === "string" && data.workspaceUri.trim()) {
      if (!data.workspaceUri.startsWith("file:")) {
        throw new StudioRequestError("workspaceUri must start with file://");
      }
      try {
        return path.resolve(fileURLToPath(data.workspaceUri));
      } catch {
        throw new StudioRequestError("Invalid file:// workspaceUri");
      }
    }
    if (typeof data.workspacePath === "string" && data.workspacePath.trim()) {
      return path.resolve(data.workspacePath.trim());
    }
    if (Array.isArray(data.activeWorkspaceUris) && data.activeWorkspaceUris.length > 0) {
      for (const raw of data.activeWorkspaceUris) {
        const candidate = uriToWorkspacePath(raw);
        if (candidate && fs.existsSync(candidate)) return candidate;
      }
    }
    return this.explicitDefaultWorkspace || this.workspaceRegistry.getLastActiveWorkspace() || this.defaultWorkspace;
  }

  /**
   * Handle a named API route and return a JSON-serializable response.
   *
   * @param {string} routePath
   * @param {Record<string, any>} [data]
   */
  async handleApi(routePath, data = {}) {
    if (routePath === "/api/studio-context") {
      const hasExplicitWs =
        (typeof data.workspaceUri === "string" && data.workspaceUri.trim()) ||
        (typeof data.workspacePath === "string" && data.workspacePath.trim());
      const explicitWs = hasExplicitWs ? this.resolveWorkspace(data) : null;
      const activeFromClient = Array.isArray(data.activeWorkspaceUris)
        ? this.workspaceRegistry.recordActiveWorkspaces(data.activeWorkspaceUris)
        : [];
      if (explicitWs && fs.existsSync(explicitWs)) {
        this.workspaceRegistry.addWorkspace(explicitWs, { setActive: true });
      }
      if (this.coordinator.available) {
        const discovered = await this.coordinator.discoverWorkspaces({ conversationId: data.conversationId });
        for (const dWs of discovered.workspaces) {
          if (fs.existsSync(dWs)) this.workspaceRegistry.addWorkspace(dWs, { setActive: false });
        }
        if (
          !explicitWs &&
          activeFromClient.length === 0 &&
          !this.explicitDefaultWorkspace &&
          discovered.activeWorkspace &&
          fs.existsSync(discovered.activeWorkspace)
        ) {
          this.workspaceRegistry.addWorkspace(discovered.activeWorkspace, { setActive: true });
        }
      }

      const ws =
        explicitWs ||
        activeFromClient[0] ||
        this.explicitDefaultWorkspace ||
        this.workspaceRegistry.getLastActiveWorkspace() ||
        this.defaultWorkspace;
      const workspaces = this.workspaceRegistry.listWorkspaces();
      if (ws && !workspaces.includes(ws)) workspaces.unshift(ws);

      return {
        defaultWorkspace: ws,
        activeWorkspace: ws,
        activeWorkspaces: activeFromClient.length > 0 ? activeFromClient : [ws],
        workspaces,
        pinnedWorkspaces: this.workspaceRegistry.listPinnedWorkspaces(),
        antigravityConnected: this.coordinator.available,
        harnesses: this.harnessRunner.detectHarnesses(),
        python: detectWorkspacePython(ws),
      };
    }

    if (routePath === "/api/pin-workspace") {
      const ws = this.resolveWorkspace(data);
      const pinned = this.workspaceRegistry.setPinned(ws, data.pinned !== false);
      return { pinnedWorkspaces: pinned, workspaces: this.workspaceRegistry.listWorkspaces() };
    }

    if (routePath === "/api/bundle-snapshot") {
      if (data.remoteRepo || data.repoLocator) {
        const remote = String(data.remoteRepo || data.repoLocator);
        const wsHint = data.workspacePath ? this.resolveWorkspace(data) : this.defaultWorkspace;
        const client = new RemoteRepoSpecClient(remote, { workspacePath: wsHint, env: this.env });
        const remoteSpecs = await client.listSpecs();
        return {
          generatedAt: new Date().toISOString(),
          workspaceId: `remote:${client.locator.host}/${client.locator.slug}`,
          repoName: client.locator.slug,
          workspaceRoot: wsHint,
          remoteRepo: `${client.locator.host}/${client.locator.slug}`,
          bundleInitialized: true,
          specs: remoteSpecs,
          knowledge: [],
          live: {},
          liveEtag: "",
          otherBranchSpecs: remoteSpecs.filter((s) => !s.on_current_branch),
          counts: {
            specs: remoteSpecs.length,
            activeSpecs: remoteSpecs.filter((s) => s.state === "active" || s.state === "in_progress").length,
            degradedSpecs: 0,
            knowledge: 0,
            unresolvedComments: 0,
          },
          contentEtag: sha1Hex(JSON.stringify(remoteSpecs)),
        };
      }
      const ws = this.resolveWorkspace(data);
      if (data.registerWorkspace && fs.existsSync(ws)) {
        this.workspaceRegistry.addWorkspace(ws, { setActive: data.setActive !== false });
      }
      const includeArchived = Boolean(data.includeArchived);
      const snapshot = await this.#singleFlight(`bundle-snapshot\n${ws}\n${includeArchived}`, () => {
        const snap = BundleSnapshotBuilder.build(ws);
        const scanner = new GitBranchSpecScanner(ws, { env: this.env });
        const localIds = new Set(snap.specs.map((s) => s.flowId));
        const otherBranchSpecs = scanner
          .readConfiguredBranch({ includeArchived })
          .filter((s) => !localIds.has(s.flow_id));
        const contentEtag = sha1Hex(
          JSON.stringify({ specs: snap.specs, otherBranchSpecs, knowledge: snap.knowledge, counts: snap.counts, live: snap.liveEtag }),
        );
        return { ...snap, currentBranch: readCurrentBranch(ws), specBranch: scanner.specBranch, otherBranchSpecs, contentEtag };
      });
      if (data.etag && data.etag === snapshot.contentEtag) {
        return { unchanged: true, contentEtag: snapshot.contentEtag };
      }
      return snapshot;
    }

    if (routePath === "/api/portfolio-snapshot") {
      const workspaces = this.workspaceRegistry.listWorkspaces();
      return this.#singleFlight(`portfolio-snapshot\n${workspaces.join("\n")}`, () => ({
        generatedAt: new Date().toISOString(),
        workspaces: workspaces.map((ws) => BundleSnapshotBuilder.build(ws)),
      }));
    }

    if (routePath === "/api/spec-save") {
      const ws = this.resolveWorkspace(data);
      const engine = new SpecEngine({ workspacePath: ws, env: this.env });
      const { relPath, raw, baseRaw } = data;
      if (data.repoLocator || (data.gitRef && !engine.isWorkingTreeRef(data.gitRef)) ||
          typeof raw !== "string" || typeof baseRaw !== "string" || typeof relPath !== "string") {
        throw new StudioRequestError("Select a working-tree specification before editing.");
      }
      const relative = path.relative(engine.specsDir, path.resolve(engine.effectiveRoot, relPath)).split(path.sep).join("/");
      if (!/^[\w-][\w.-]*\/(?:chapters\/[\w-][\w.-]*\/)?(?:spec|tasks\/[\w-][\w.-]*)\.md$/.test(relative)) {
        throw new StudioRequestError("Only specification and task documents are editable.");
      }
      const file = path.join(engine.specsDir, relative);
      const rootFile = path.join(engine.specsDir, relative.split("/")[0], "spec.md");
      const owner = relative.includes("/tasks/") ? path.resolve(file, "../../spec.md") : file;
      const targets = [...new Set([rootFile, owner, file])];
      for (const target of targets) {
        if (this.#containedPath(ws, target, "Spec") !== path.resolve(fs.realpathSync(engine.effectiveRoot), path.relative(engine.effectiveRoot, target))) {
          throw new StudioRequestError("Cannot edit a symlinked document.");
        }
      }
      return engine.withLock(() => {
        const current = fs.readFileSync(file, "utf8");
        if (current !== baseRaw) throw new StudioRequestError("This document changed on disk. Compare your draft with the latest version before saving.");
        if (current === raw) return engine.readDocument(relPath);
        const next = splitOkfFrontmatter(raw);
        const before = splitOkfFrontmatter(current);
        if (next.state !== "ok" || before.state !== "ok" || !next.body.trim()) {
          throw new StudioRequestError("Expected valid YAML metadata and a nonempty Markdown document.");
        }
        for (const key of new Set([...Object.keys(before.meta), ...Object.keys(next.meta)])) {
          if (!["title", "description", "tags", "sources", "priority", "depends_on", "depends_on_chapters"].includes(key)
              && !isDeepStrictEqual(before.meta[key], next.meta[key])) {
            throw new StudioRequestError("Use Flow operations to change " + key);
          }
        }
        const spec = engine.readSpec(relative.split("/")[0]);
        const items = spec.has_chapters ? spec.chapters.flatMap(ch => [ch, ...ch.tasks]) : spec.tasks;
        if (items.some(item => item.claimed_by || item.state === "in_progress")) {
          throw new StudioRequestError("Pause active workers before revising the plan.");
        }
        for (const field of ["depends_on", "depends_on_chapters"]) {
          if (isDeepStrictEqual(before.meta[field], next.meta[field])) continue;
          const node = items.find(item => item.rel_path === relPath);
          const deps = next.meta[field] ?? [];
          if (!node || !(field in node) || !Array.isArray(deps) || deps.some(id => typeof id !== "string" || !id.trim())) {
            throw new StudioRequestError("Expected a list of dependency IDs on a task or chapter.");
          }
          node[field] = deps;
          const invalid = executionGraph(spec).summary.findings[0];
          if (invalid) throw new StudioRequestError(invalid.message);
        }
        const edits = targets.map((target) => {
          const text = target === file ? raw : fs.readFileSync(target, "utf8");
          const parsed = splitOkfFrontmatter(text);
          if (parsed.state !== "ok" || parsed.meta.claimed_by || parsed.meta.state === "in_progress") {
            throw new StudioRequestError("Cannot revise a claimed or invalid document.");
          }
          const draft = FrontmatterCodec.updateKeys(text, {
            status: "draft", plan_commit: null,
            ...(target === owner || target === rootFile ? { last_reviewed_commit: null,
              ...(target === rootFile ? { state: "draft" } : ["completed", "closed"].includes(parsed.meta.state) ? { state: "planned" } : {}) } : {}),
          });
          if (splitOkfFrontmatter(draft).state !== "ok") throw new StudioRequestError("Invalid draft metadata.");
          return [target, draft];
        });
        for (const [target, draft] of edits) writeTextAtomic(target, draft);
        this.onEvent({ type: "spec.changed", workspacePath: ws, relPath });
        return engine.readDocument(relPath);
      });
    }

    if (routePath === "/api/spec-document") {
      const ws = this.resolveWorkspace(data);
      if (!data.relPath) throw new StudioRequestError("relPath is required");
      if (data.repoLocator) {
        const client = new RemoteRepoSpecClient(String(data.repoLocator), { workspacePath: ws, env: this.env });
        return client.readDocument(String(data.relPath), { gitRef: data.gitRef || null });
      }
      const engine = new SpecEngine({ workspacePath: ws, env: this.env });
      const cleanRef = data.gitRef ? String(data.gitRef).trim() : null;
      if (cleanRef && !engine.isWorkingTreeRef(cleanRef)) {
        const doc = await new GitBranchSpecScanner(ws, { env: this.env }).readDocumentFromRef(
          String(data.relPath),
          cleanRef,
        );
        if (!doc) throw new StudioRequestError(`Document '${data.relPath}' not found at ref '${cleanRef}'`);
        return doc;
      }
      try {
        return engine.readDocument(String(data.relPath));
      } catch (diskErr) {
        if (cleanRef) {
          const doc = await new GitBranchSpecScanner(ws, { env: this.env }).readDocumentFromRef(
            String(data.relPath),
            cleanRef,
          );
          if (doc) return doc;
        }
        throw diskErr;
      }
    }

    if (routePath === "/api/spec-dag") {
      const ws = this.resolveWorkspace(data);
      if (!data.flowId) throw new StudioRequestError("flowId is required");
      if (data.repoLocator) {
        const client = new RemoteRepoSpecClient(String(data.repoLocator), { workspacePath: ws, env: this.env });
        const review = await client.getSpecReview(String(data.flowId), { gitRef: data.gitRef || null });
        return { ...review.dag, steps: [], inline_fast_path_eligible: false };
      }
      const engine = new SpecEngine({ workspacePath: ws, env: this.env });
      const cleanRef = data.gitRef ? String(data.gitRef).trim() : null;
      if (cleanRef && !engine.isWorkingTreeRef(cleanRef)) {
        const refResult = await new GitBranchSpecScanner(ws, { env: this.env }).buildDagFromRef(
          String(data.flowId),
          cleanRef,
        );
        const unwrappedDag = refResult?.dag || refResult;
        if (!unwrappedDag) throw new StudioRequestError(`Spec '${data.flowId}' not found at ref '${cleanRef}'`);
        return { ...unwrappedDag, steps: [], inline_fast_path_eligible: false };
      }
      const dag = engine.buildDag(String(data.flowId));
      const plan = new TaskPlanner(ws).plan({ flowId: String(data.flowId), chapterId: data.chapterId || null });
      return { ...dag, utilization: plan.utilization, blocked: plan.blocked, critical_path: plan.critical_path, forecast: plan.forecast, steps: plan.steps, inline_fast_path_eligible: plan.inline_fast_path_eligible };
    }

    if (routePath === "/api/spec-review") {
      const ws = this.resolveWorkspace(data);
      if (!data.flowId) throw new StudioRequestError("flowId is required");
      const engine = new SpecEngine({ workspacePath: ws, env: this.env });
      let localSnapshot = null;
      try {
        localSnapshot = engine.getSpecReview(String(data.flowId));
      } catch {
        localSnapshot = null;
      }
      if (data.repoLocator) {
        try {
          const client = new RemoteRepoSpecClient(String(data.repoLocator), { workspacePath: ws, env: this.env });
          return await client.getSpecReview(String(data.flowId), { gitRef: data.gitRef || null });
        } catch (err) {
          if (localSnapshot) {
            return {
              ...localSnapshot,
              ok: true,
              source: "local",
              syncWarning: err instanceof Error ? err.message : "Remote review sync unavailable; showing local review.",
            };
          }
          throw err;
        }
      }
      const cleanRef = data.gitRef ? String(data.gitRef).trim() : null;
      if (cleanRef && !engine.isWorkingTreeRef(cleanRef)) {
        try {
          const scanner = new GitBranchSpecScanner(ws, { env: this.env });
          const refResult = await scanner.buildDagFromRef(String(data.flowId), cleanRef);
          const dag = refResult?.dag || refResult;
          const specDoc = await scanner.readDocumentFromRef(
            `${engine.bundleRel}/specs/${String(data.flowId)}/spec.md`,
            cleanRef,
          );
          if (!dag || !specDoc) {
            throw new StudioRequestError(`Spec '${data.flowId}' not found at ref '${cleanRef}'`);
          }
          const comments = new SpecFeedbackStore(ws, { env: this.env }).listForFlow(String(data.flowId), {
            extraComments: specDoc.comments || [],
          });
          return {
            ok: true,
            flowId: String(data.flowId),
            title: specDoc.title,
            planRevision: Number(specDoc.frontmatter?.plan_revision || 1),
            reviewState: "in_review",
            specMarkdown: specDoc.raw,
            dag,
            comments,
            revisePromptMarkdown: new SpecFeedbackStore(ws, { env: this.env }).buildRevisePrompt(
              String(data.flowId),
              String(data.flowId),
              comments,
            ),
          };
        } catch (err) {
          if (localSnapshot) {
            return {
              ...localSnapshot,
              ok: true,
              source: "local",
              syncWarning: err instanceof Error ? err.message : "Branch review read failed; showing local review.",
            };
          }
          throw err;
        }
      }
      return localSnapshot || engine.getSpecReview(String(data.flowId));
    }

    if (routePath === "/api/review-comments") {
      const ws = this.resolveWorkspace(data);
      const store = new SpecFeedbackStore(ws, {
        env: this.env,
        repoLocator: data.repoLocator ? String(data.repoLocator) : null,
      });
      const action = String(data.action || "list");
      const relPath = String(data.relPath || "");
      const flowId = data.flowId ? String(data.flowId) : store.inferFlowId(relPath);
      if (!relPath && !flowId) throw new StudioRequestError("relPath or flowId is required");

      if (action === "add") {
        const comment = store.add({
          relPath: relPath || undefined,
          flowId: flowId || undefined,
          chapterId: data.chapterId || undefined,
          taskId: data.taskId || undefined,
          startLine: Number(data.startLine) || 1,
          endLine: Number(data.endLine) || Number(data.startLine) || 1,
          quote: data.quote,
          quotedText: data.quote,
          commentKind: data.commentKind || "feedback",
          body: String(data.body || ""),
          author: data.author,
          authorEmail: data.authorEmail,
          authorName: data.authorName,
          gitBranch: data.gitBranch,
          commitSha: data.commitSha,
          parentCommentId: data.parentCommentId,
        });
        const list = relPath ? store.list(relPath) : store.listForFlow(flowId);
        this.onEvent({ type: "feedback.changed", workspacePath: ws, flowId, relPath });
        return { comment, comments: list, revisePrompt: store.buildRevisePrompt(relPath || flowId, flowId) };
      }
      if (action === "reply") {
        const comment = store.replyToComment(relPath || flowId, String(data.parentCommentId || data.commentId || ""), {
          relPath: relPath || undefined,
          body: String(data.body || ""),
          commentKind: data.commentKind || "feedback",
          author: data.author,
          authorEmail: data.authorEmail,
          authorName: data.authorName,
          gitBranch: data.gitBranch,
          commitSha: data.commitSha,
        });
        const list = relPath ? store.list(relPath) : store.listForFlow(flowId);
        this.onEvent({ type: "feedback.changed", workspacePath: ws, flowId, relPath });
        return { comment, comments: list, revisePrompt: store.buildRevisePrompt(relPath || flowId, flowId) };
      }
      if (action === "resolve" || action === "update" || action === "edit") {
        const comment = store.setResolvedOrUpdate(relPath || flowId, String(data.commentId || ""), {
          ...(data.resolved !== undefined ? { resolved: data.resolved !== false } : {}),
          ...(data.state !== undefined ? { state: data.state } : {}),
          ...(data.body !== undefined ? { body: data.body } : {}),
          ...(data.toggleUpvote !== undefined ? { toggleUpvote: Boolean(data.toggleUpvote) } : {}),
        });
        const list = relPath ? store.list(relPath) : store.listForFlow(flowId);
        this.onEvent({ type: "feedback.changed", workspacePath: ws, flowId, relPath });
        return { comment, comments: list, revisePrompt: store.buildRevisePrompt(relPath || flowId, flowId) };
      }
      const list = relPath ? store.list(relPath) : store.listForFlow(flowId);
      return { comments: list, revisePrompt: store.buildRevisePrompt(relPath || flowId, flowId) };
    }

    if (routePath === "/api/sync") {
      const ws = this.resolveWorkspace(data);
      const result = await new WorkspaceSync(ws, { env: this.env }).run({
        flowId: data.flowId || null,
        chapterId: data.chapterId || null,
        dryRun: Boolean(data.dryRun),
        local: Boolean(data.local),
        syncBranch: Boolean(data.syncBranch),
        pushBranch: Boolean(data.pushBranch),
      });
      this.indexedWorkspaces.delete(ws);
      this.onEvent({ type: "bundle.changed", workspacePath: ws, flowId: data.flowId || null });
      return result;
    }

    if (routePath === "/api/spec-branches") {
      const ws = this.resolveWorkspace(data);
      const localSpecs = new SpecEngine({ workspacePath: ws, env: this.env }).listSpecs({
        includeArchived: Boolean(data.includeArchived),
      });
      const specs = await new GitBranchSpecScanner(ws, { env: this.env }).listAllBranchSpecs({
        localSpecs,
        includeArchived: Boolean(data.includeArchived),
      });
      return { specs };
    }

    if (routePath === "/api/spec-pull") {
      const ws = this.resolveWorkspace(data);
      if (!data.flowId || !data.fromRef) {
        throw new StudioRequestError("flowId and fromRef are required");
      }
      const result = await new SpecBranchPuller(ws, { env: this.env }).pullSpec(String(data.flowId), {
        fromRef: String(data.fromRef),
        force: Boolean(data.force),
        dryRun: Boolean(data.dryRun),
      });
      this.indexedWorkspaces.delete(ws);
      this.onEvent({ type: "bundle.changed", workspacePath: ws, flowId: String(data.flowId) });
      return result;
    }

    if (routePath === "/api/spec-pr") {
      const ws = this.resolveWorkspace(data);
      if (!data.flowId) throw new StudioRequestError("flowId is required");
      const publisher = new SpecPrPublisher(ws, { env: this.env });
      if (data.action === "comments") {
        return publisher.syncPullRequestComments(String(data.flowId), {
          prNumber: data.prNumber ? Number(data.prNumber) : null,
          branch: data.branch || null,
        });
      }
      if (data.action === "review") {
        return publisher.publishPullRequestReview(String(data.flowId), {
          prNumber: data.prNumber ? Number(data.prNumber) : null,
          branch: data.branch || null,
          event: String(data.event || "COMMENT"),
          commentIds: Array.isArray(data.commentIds) ? data.commentIds.map(String) : null,
          confirmForeignPr: Boolean(data.confirmForeignPr),
        });
      }
      return publisher.publishSpecToPr(String(data.flowId), {
        branch: data.branch || null,
        base: data.base || null,
        draft: Boolean(data.draft),
        title: data.title || null,
        push: Boolean(data.push),
      });
    }

    if (routePath === "/api/spec-share-branch") {
      const ws = this.resolveWorkspace(data);
      return new OrphanSpecBranchSync(ws, { env: this.env, specBranch: data.specBranch }).sync({
        flowId: data.flowId || null,
        push: Boolean(data.push),
        localOnly: Boolean(data.localOnly),
      });
    }

    if (routePath === "/api/remote-repo-specs") {
      if (!data.repo && !data.repoLocator) {
        throw new StudioRequestError("repo or repoLocator is required");
      }
      const wsHint = data.workspacePath ? this.resolveWorkspace(data) : this.defaultWorkspace;
      const client = new RemoteRepoSpecClient(String(data.repo || data.repoLocator), {
        workspacePath: wsHint,
        env: this.env,
        specBranch: data.specBranch,
      });
      return {
        locator: client.locator,
        specs: await client.listSpecs(),
      };
    }

    if (routePath === "/api/workspace-setup") {
      const ws = this.resolveWorkspace(data);
      const migrator = new WorkspaceBundleMigrator(ws, { env: this.env });
      const action = String(data.action || "audit");
      if (action === "compact") {
        if (!data.flowId) throw new StudioRequestError("flowId is required for compact");
        return migrator.compactSpec(String(data.flowId), { dryRun: Boolean(data.dryRun) });
      }
      if (action === "apply" || action === "migrate") {
        const res = migrator.apply({
          migrateSpecs: action === "migrate" || Boolean(data.migrateSpecs),
          compactSpecs: Boolean(data.compactSpecs),
          policy: data.policy || null,
          dryRun: Boolean(data.dryRun),
        });
        this.indexedWorkspaces.delete(ws);
        this.onEvent({ type: "bundle.changed", workspacePath: ws });
        return res;
      }
      return migrator.audit();
    }

    if (routePath === "/api/workspace-asset") {
      const ws = this.resolveWorkspace(data);
      if (!data.relPath) throw new StudioRequestError("relPath is required");
      const asset = this.readWorkspaceAssetBytes(ws, String(data.relPath));
      return {
        relPath: asset.relPath,
        mimeType: asset.mimeType,
        sizeBytes: asset.sizeBytes,
        dataBase64: asset.bytes.toString("base64"),
      };
    }

    if (routePath === "/api/create-spec") {
      const ws = this.resolveWorkspace(data);
      const created = new SpecEngine(ws).scaffold({
        flowId: String(data.flowId || ""),
        title: String(data.title || ""),
        kind: data.kind === "PRD" ? "PRD" : "Spec",
        problem: data.problem,
        goals: data.goals,
        parentPrd: data.parentPrd,
        hasChapters: Boolean(data.hasChapters),
      });
      this.indexedWorkspaces.delete(ws);
      this.onEvent({ type: "spec.created", workspacePath: ws, spec: created });
      return created;
    }

    if (routePath === "/api/import-plan") {
      const ws = this.resolveWorkspace(data);
      return new SpecEngine(ws).importPlan({
        markdownText: String(data.markdownText || ""),
        sourcePath: data.sourcePath || null,
        flowId: data.flowId || null,
        title: data.title || null,
      });
    }

    if (routePath === "/api/catalog-index") {
      const ws = this.resolveWorkspace(data);
      const targets =
        Array.isArray(data.workspaces) && data.workspaces.length > 0 ? data.workspaces.map((p) => path.resolve(String(p))) : [ws];
      const stats = await this.catalog.index(targets);
      for (const t of targets) this.indexedWorkspaces.add(t);
      return stats;
    }

    if (routePath === "/api/catalog-search") {
      const ws = this.resolveWorkspace(data);
      if (data.mode === "federated") {
        const fedBridge = new CatalogBridge({ pluginRoot: this.pluginRoot, workspaceRoot: ws });
        const hits = await fedBridge.federatedSearch({
          query: String(data.query || ""),
          planes: Array.isArray(data.planes) ? data.planes : ["local", "siblings"],
          limit: Number(data.limit) || 20,
        });
        fedBridge.close();
        return { hits, status: { mode: "federated" } };
      }
      await this.#ensureWorkspaceIndexed(ws);
      const hits = await this.catalog.search({
        query: String(data.query || ""),
        mode: String(data.mode || "hybrid"),
        workspace_id: data.workspaceId || null,
        concept_type: data.conceptType || null,
        trust_tier: data.trustTier || null,
        limit: Number(data.limit) || 20,
      });
      const status = await this.catalog.status();
      return { hits, status };
    }

    if (routePath === "/api/catalog-provenance") {
      const ws = this.resolveWorkspace(data);
      await this.#ensureWorkspaceIndexed(ws);
      return { hits: await this.catalog.provenance({ file_path: String(data.filePath || ""), workspace_id: data.workspaceId || null, limit: Number(data.limit) || 20 }) };
    }

    if (routePath === "/api/catalog-entry") {
      const ws = this.resolveWorkspace(data);
      await this.#ensureWorkspaceIndexed(ws);
      return { detail: await this.catalog.entry(String(data.entryId || "")) };
    }

    if (routePath === "/api/catalog-drift") {
      const ws = this.resolveWorkspace(data);
      await this.#ensureWorkspaceIndexed(ws);
      return { report: await this.catalog.drift(data.workspaceId || null), facets: await this.catalog.facets() };
    }

    if (routePath === "/api/catalog-status") {
      return { status: await this.catalog.status(), facets: await this.catalog.facets() };
    }

    if (routePath === "/api/okf-validate") {
      const ws = this.resolveWorkspace(data);
      const bundleDir = this.#bundleDir(ws, data);
      return validateOkfBundle(bundleDir, {
        strict: Boolean(data.strict),
        now: data.now,
      });
    }

    if (routePath === "/api/okf-scan") {
      const ws = this.resolveWorkspace(data);
      const bundleDir = this.#bundleDir(ws, data);
      return scanOkfBundle(bundleDir, {
        scope: data.scope || null,
        type: data.type || null,
        tag: data.tag || null,
        grep: data.grep || null,
        current: Boolean(data.current),
        stale: Boolean(data.stale),
        deprecated: Boolean(data.deprecated),
        unverified: Boolean(data.unverified),
        now: data.now,
      });
    }

    if (routePath === "/api/okf-migrate") {
      const ws = this.resolveWorkspace(data);
      const bundleDir = this.#bundleDir(ws, data);
      const res = migrateOkfBundle(bundleDir, {
        dryRun: Boolean(data.dryRun),
        defaultOffset: data.offset ? String(data.offset) : "Z",
        now: data.now,
      });
      if (!data.dryRun && res.updated_files.length > 0) {
        this.indexedWorkspaces.delete(ws);
        this.onEvent({ type: "bundle.changed", workspacePath: ws });
      }
      return res;
    }

    if (routePath === "/api/okf-kc") {
      const ws = this.resolveWorkspace(data);
      const bundleDir = this.#bundleDir(ws, data);
      const action = String(data.action || "push").toLowerCase();
      const common = {
        bundleDir,
        catalogYamlPath: data.manifestPath ? this.#containedPath(ws, data.manifestPath, "manifestPath") : null,
        project: data.project ? String(data.project) : null,
        location: data.location ? String(data.location) : null,
        entryGroup: data.entryGroup ? String(data.entryGroup) : undefined,
        dryRun: data.dryRun !== undefined ? Boolean(data.dryRun) : true,
        env: this.env,
      };
      if (action === "init") {
        return initKnowledgeCatalog(common);
      }
      if (action === "pull") {
        const res = await pullBundleFromKnowledgeCatalog(common);
        if (!common.dryRun && res.files.length > 0) {
          this.indexedWorkspaces.delete(ws);
          this.onEvent({ type: "bundle.changed", workspacePath: ws });
        }
        return res;
      }
      return pushBundleToKnowledgeCatalog({
        ...common,
        includeSpecs: data.includeSpecs === undefined || data.includeSpecs === null ? undefined : Boolean(data.includeSpecs),
      });
    }

    if (routePath === "/api/start-workspace-conversation") {
      const ws = this.resolveWorkspace(data);
      return this.coordinator.startWorkspaceConversation({
        workspacePath: ws,
        message: String(data.message || ""),
        title: data.title ? String(data.title) : undefined,
        preferredModel: data.preferredModel ? String(data.preferredModel) : undefined,
      });
    }

    if (routePath === "/api/models-and-quota") {
      const ws = this.resolveWorkspace(data);
      const agyData = await this.coordinator.getModelsAndQuota();
      const dynamicCatalog = this.harnessRunner.modelCatalog;
      dynamicCatalog.projectRoot = ws;
      const harnessIds = ["agy", "claude", "codex", "opencode", "cursor-agent", "vscode"];
      /** @type {Record<string, any>} */
      const byHarness = {};
      const router = new AdaptiveModelRouter();
      const engine = new DecisionEngine();

      for (const hid of harnessIds) {
        const candidates = await dynamicCatalog.discoverHarnessCatalog({
          harness: hid,
          antigravityCatalog: hid === "agy" ? agyData : null,
        });
        byHarness[hid] = {
          candidateCount: candidates.length,
          candidates: candidates.slice(0, 12),
          recommendations: {
            strong: router.select(candidates, { taskKind: "planning", risk: "high" }),
            standard: router.select(candidates, { taskKind: "implementation", risk: "normal" }),
            light: router.select(candidates, { taskKind: "sync", risk: "low" }),
          },
        };
      }
      return {
        ...agyData,
        decisionProvider: engine.provider,
        dynamicByHarness: byHarness,
      };
    }

    if (routePath === "/api/review-plan") {
      return ReviewRoster.planForHarness(this.resolveWorkspace(data), {
        catalog: this.harnessRunner.modelCatalog,
        harness: data.harness,
        env: this.env,
        range: String(data.range || "HEAD~1..HEAD"),
        specPath: data.specPath || null,
        mode: String(data.mode || "auto"),
        authorVendor: data.authorVendor || null,
      });
    }

    if (routePath === "/api/trajectories") {
      return this.coordinator.listTrajectories(this.resolveWorkspace(data));
    }

    if (routePath === "/api/activity") {
      return this.activityMonitor.snapshot(this.resolveWorkspace(data));
    }

    if (routePath === "/api/permissions") {
      const advisor = new WorkspacePermissionAdvisor(this.resolveWorkspace(data));
      if (data.action === "apply") {
        return advisor.apply({
          allowGrants: Array.isArray(data.allowGrants) ? data.allowGrants : [],
          denyGrants: Array.isArray(data.denyGrants) ? data.denyGrants : [],
          enableHook: Boolean(data.enableHook),
        });
      }
      return advisor.inspect();
    }

    if (routePath === "/api/harnesses") {
      const ws = this.resolveWorkspace(data);
      return {
        harnesses: this.harnessRunner.detectHarnesses(),
        writerGuard: this.harnessRunner.checkActiveWriter(ws),
        runs: this.harnessRunner.listRuns(),
      };
    }

    if (routePath === "/api/harness-dispatch") {
      const ws = this.resolveWorkspace(data);
      return this.harnessRunner.dispatch({
        workspacePath: ws,
        harness: String(data.harness || ""),
        executionMode: data.executionMode || "direct-workspace",
        prompt: String(data.prompt || ""),
        model: data.model ? String(data.model) : undefined,
        effort: data.effort ? String(data.effort) : undefined,
        allowConcurrentWrite: data.allowConcurrentWrite !== false,
        wait: Boolean(data.wait),
      });
    }

    if (routePath === "/api/harness-delegate") {
      const ws = this.resolveWorkspace(data);
      return this.harnessRunner.delegate({
        workspacePath: ws,
        harness: data.harness || null,
        taskKind: String(data.taskKind || "semantic_validation"),
        prompt: String(data.prompt || ""),
        authorVendor: data.authorVendor || null,
        useAppServer: Boolean(data.useAppServer),
        quotaConfirmed: data.quotaConfirmed === true,
      });
    }

    if (routePath === "/api/harness-runs") {
      if (data.cancelRunId) return { run: this.harnessRunner.cancelRun(String(data.cancelRunId)) };
      if (data.runId) return { run: this.harnessRunner.getRun(String(data.runId)) };
      return { runs: this.harnessRunner.listRuns() };
    }

    if (routePath === "/api/run-entrypoint") {
      const ws = this.resolveWorkspace(data);
      const entrypoint = String(data.entrypoint || "").trim();
      if (!entrypoint) throw new StudioRequestError("entrypoint is required");
      const extraArgs = Array.isArray(data.args) ? data.args.map(String) : [];
      const cmd = buildEntrypointCommand(ws, entrypoint, extraArgs);
      const output = await runCommandCapture(cmd.command, cmd.args, cmd.cwd);
      return { ...cmd, ...output };
    }

    throw new StudioRequestError(`Unknown API route: ${routePath}`);
  }

  close() {
    this.catalog.close();
    this.harnessRunner.codexBridge?.close();
  }

  async #ensureWorkspaceIndexed(ws) {
    if (this.indexedWorkspaces.has(ws)) return;
    if (!fs.existsSync(path.join(ws, ".agents", "bundles"))) return;
    await this.#singleFlight(`catalog-index\n${ws}`, async () => {
      await this.catalog.index([ws]);
      this.indexedWorkspaces.add(ws);
    });
  }

  /**
   * Share one in-flight computation per key between concurrent callers. Callers reject with
   * `StudioBusyError` once the deadline passes; the entry clears on settle or deadline.
   *
   * @template T
   * @param {string} key
   * @param {() => T | Promise<T>} compute
   * @returns {Promise<T>}
   */
  #singleFlight(key, compute) {
    const existing = this.inflightReads.get(key);
    if (existing) return existing;
    /** @type {NodeJS.Timeout | undefined} */
    let timer;
    const deadline = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new StudioBusyError()), this.readDeadlineMs);
    });
    const work = Promise.resolve().then(compute);
    work.catch(() => {});
    /** @type {Promise<T>} */
    const shared = Promise.race([work, deadline]).finally(() => {
      clearTimeout(timer);
      if (this.inflightReads.get(key) === shared) this.inflightReads.delete(key);
    });
    this.inflightReads.set(key, shared);
    return shared;
  }

  /**
   * @param {string} ws
   * @param {Record<string, any>} data
   */
  #bundleDir(ws, data) {
    if (!data.bundleDir) return new SpecEngine({ workspacePath: ws, env: this.env }).bundleDir;
    return this.#containedPath(ws, data.bundleDir, "bundleDir");
  }

  /**
   * @param {string} ws
   * @param {unknown} value
   * @param {string} label
   */
  #containedPath(ws, value, label) {
    const resolved = resolveContainedPath(ws, String(value), { env: this.env });
    if (!resolved) {
      throw new StudioRequestError(`${label} must stay inside the workspace or one of its linked worktrees`);
    }
    return resolved;
  }
}

function runCommandCapture(command, args, cwd) {
  return new Promise((resolve) => {
    const child = spawn(command, args, { cwd, env: { ...process.env } });
    let stdout = "";
    let stderr = "";
    const timer = setTimeout(() => child.kill("SIGTERM"), 20000);
    child.stdout.on("data", (c) => {
      stdout = (stdout + c.toString("utf8")).slice(-32000);
    });
    child.stderr.on("data", (c) => {
      stderr = (stderr + c.toString("utf8")).slice(-32000);
    });
    child.on("close", (code) => {
      clearTimeout(timer);
      resolve({ exitCode: code ?? 0, stdout, stderr });
    });
    child.on("error", (err) => {
      clearTimeout(timer);
      resolve({ exitCode: 1, stdout, stderr: err.message });
    });
  });
}
