/**
 * Multi-host runtime bridge for Flow Studio.
 *
 * Adapts API requests, agent prompt dispatch, context attachment, file opening, and live events across:
 *   1. VS Code / Cursor Webview (`acquireVsCodeApi()`)
 *   2. Google Antigravity MCP App (`window.__FLOW_MCP_APP__` + `@modelcontextprotocol/ext-apps`)
 *   3. Google Antigravity Sidecar (`window.sidecar` + `/preload.js`, Desktop App & Antigravity Web Hub)
 *   4. Standalone Loopback Server (`npx --yes --package github:cofin/flow flow-studio` HTTP + SSE)
 */
(function initFlowHostBridge() {
  const sdk = window.__FLOW_MCP_APP__ && window.__MCP_EXT_APPS__;
  const app = sdk ? new sdk.App({ name: "Flow Studio", version: "1" }, {}) : null;
  let connected;
  let calls = 0;
  const queue = [];
  async function studioRequest(route, data) {
    await connected;
    if (calls >= 4) await new Promise(resolve => queue.push(resolve));
    else calls++;
    try {
      const result = await app.callServerTool({ name: "flow_studio_api", arguments: { route, data } });
      if (result.isError) throw new Error(result.content?.[0]?.text || "Studio request failed");
      return result.structuredContent.value;
    } finally {
      if (queue.length) queue.shift()();
      else calls--;
    }
  }
  const vscodeApi = typeof window.acquireVsCodeApi === "function" ? window.acquireVsCodeApi() : null;
  const isSidecar = Boolean(window.sidecar && !vscodeApi && !window.__FLOW_STANDALONE__);
  const hostKind = app ? "mcp" : vscodeApi ? "vscode" : isSidecar ? "antigravity" : "standalone";
  const READ_TIMEOUT_MS = 15_000;

  const READ_API_ROUTES = new Set([
    "/api/studio-context",
    "/api/bundle-snapshot",
    "/api/portfolio-snapshot",
    "/api/spec-document",
    "/api/spec-dag",
    "/api/spec-review",
    "/api/review-comments",
    "/api/spec-branches",
    "/api/remote-repo-specs",
    "/api/catalog-search",
    "/api/catalog-provenance",
    "/api/catalog-entry",
    "/api/catalog-drift",
    "/api/catalog-status",
    "/api/models-and-quota",
    "/api/review-plan",
    "/api/trajectories",
    "/api/activity",
    "/api/permissions",
    "/api/harnesses",
    "/api/harness-runs",
  ]);

  const urlParams = new URLSearchParams(window.location.search);
  const urlToken = urlParams.get("token") || "";
  const standaloneToken =
    window.document?.querySelector?.('meta[name="flow-studio-token"]')?.getAttribute("content") || "";
  const trustedHostOrigins = resolveTrustedHostOrigins();
  let reqSeq = 1;
  /** @type {Map<number, { resolve: Function, reject: Function }>} */
  const pendingVsCode = new Map();
  /** @type {Set<(evt: any) => void>} */
  const listeners = new Set();
  /** @type {string[]} */
  let activeWorkspaceUris =
    typeof window.__FLOW_INITIAL_WORKSPACE__ === "string" && window.__FLOW_INITIAL_WORKSPACE__.trim()
      ? [window.__FLOW_INITIAL_WORKSPACE__.trim()]
      : [];

  const capabilities = {
    canSendMessage: Boolean(vscodeApi || isSidecar),
    canUpdateContext: false,
    canOpenFile: Boolean(vscodeApi || (isSidecar && typeof window.sidecar?.ui?.toggleAuxPane === "function")),
    canOpenExternal: !vscodeApi,
    canWrite: true,
    pushesSnapshots: Boolean(vscodeApi),
  };

  /**
   * Origins allowed to message this page: its own origin, plus the embedding frame's origin when framed
   * (`location.ancestorOrigins`, else `document.referrer`).
   *
   * @returns {Set<string>}
   */
  function resolveTrustedHostOrigins() {
    /** @type {Set<string>} */
    const origins = new Set();
    const addOrigin = (value) => {
      const origin = String(value || "");
      if (origin && origin !== "null") origins.add(origin);
    };
    addOrigin(window.location?.origin);
    if (window.parent && window.parent !== window) {
      const ancestors = window.location?.ancestorOrigins;
      if (ancestors && ancestors.length > 0) {
        addOrigin(ancestors[0]);
      } else if (window.document?.referrer) {
        try {
          addOrigin(new URL(window.document.referrer).origin);
        } catch {
          // Unparseable referrer adds no origin.
        }
      }
    }
    return origins;
  }

  /**
   * Accept a `message` event only from the embedding host: `window.parent` when framed (the page itself
   * otherwise), at a pinned host origin. VS Code webviews accept any `vscode-webview://` host origin.
   *
   * @param {MessageEvent} event
   */
  function isTrustedHostMessage(event) {
    if (!event || typeof event !== "object") return false;
    const framed = Boolean(window.parent) && window.parent !== window;
    if (event.source !== (framed ? window.parent : window)) return false;
    const origin = String(event.origin || "");
    if (trustedHostOrigins.has(origin)) return true;
    return Boolean(vscodeApi) && framed && origin.startsWith("vscode-webview://");
  }

  /**
   * Normalize a `file://` URI or filesystem path for comparison.
   *
   * @param {string | null | undefined} uriOrPath
   */
  function normalizeWorkspaceRef(uriOrPath) {
    const raw = String(uriOrPath || "").trim();
    if (!raw) return "";
    let cleaned = raw;
    if (cleaned.startsWith("file://")) {
      try {
        cleaned = decodeURIComponent(new URL(cleaned).pathname);
      } catch {
        cleaned = decodeURIComponent(cleaned.replace(/^file:\/\//i, ""));
      }
    }
    cleaned = cleaned
      .replace(/\\/g, "/")
      .replace(/^\/+([A-Za-z]:\/)/, "$1")
      .replace(/\/+$/, "");
    if (/^[A-Za-z]:\//.test(cleaned)) {
      cleaned = cleaned[0].toLowerCase() + cleaned.slice(1);
    }
    return cleaned;
  }

  /**
   * Return true if `workspacePath` matches one of the host's currently active workspace URIs.
   *
   * @param {string | null | undefined} workspacePath
   */
  function isWorkspaceMatchingActiveChat(workspacePath) {
    const target = normalizeWorkspaceRef(workspacePath);
    if (!target || activeWorkspaceUris.length === 0) return false;
    return activeWorkspaceUris.some((u) => {
      const candidate = normalizeWorkspaceRef(u);
      return Boolean(candidate) && (candidate === target || target.startsWith(`${candidate}/`));
    });
  }

  function isReadApiRequest(routePath, payload) {
    if (!READ_API_ROUTES.has(routePath)) return false;
    if (routePath === "/api/review-comments") {
      const action = String(payload?.action || "list").toLowerCase();
      return action === "list";
    }
    return true;
  }

  if (vscodeApi) {
    window.addEventListener("message", (event) => {
      if (!isTrustedHostMessage(event)) return;
      const msg = event.data;
      if (!msg || typeof msg !== "object") return;
      if (msg.type === "apiResponse" && pendingVsCode.has(msg.id)) {
        const entry = pendingVsCode.get(msg.id);
        pendingVsCode.delete(msg.id);
        if (msg.error) entry.reject(new Error(msg.error));
        else entry.resolve(msg.result);
        return;
      }
      if (msg.type === "studioEvent") {
        if (msg.event?.type === "workspace.changed") {
          if (Array.isArray(msg.event.uris) && msg.event.uris.length > 0) {
            activeWorkspaceUris = msg.event.uris.filter(Boolean).map(String);
          } else if (
            typeof msg.event.workspacePath === "string" &&
            msg.event.workspacePath.trim()
          ) {
            activeWorkspaceUris = [msg.event.workspacePath.trim()];
          }
        }
        for (const fn of listeners) fn(msg.event);
      }
    });
  } else if (
    !app && !isSidecar &&
    urlParams.get("sse") !== "0" &&
    typeof window.EventSource === "function"
  ) {
    try {
      const es = new EventSource("/api/events");
      es.onmessage = (evt) => {
        try {
          const parsed = JSON.parse(evt.data);
          for (const fn of listeners) fn(parsed);
        } catch {
          // Ignore malformed SSE frames.
        }
      };
    } catch {
      // EventSource is optional in headless tests.
    }
  }

  if (isSidecar && typeof window.sidecar?.onWorkspaceChange === "function") {
    window.sidecar.onWorkspaceChange((uris) => {
      if (Array.isArray(uris)) {
        activeWorkspaceUris = uris.filter(Boolean).map(String);
      }
      for (const fn of listeners) {
        fn({ type: "workspace.changed", uris: activeWorkspaceUris });
      }
    });
  }

  /**
   * Call a Studio backend JSON route.
   *
   * @param {string} routePath
   * @param {Record<string, any>} [payload]
   */
  async function api(routePath, payload = {}) {
    if (app) return studioRequest(routePath, payload);
    const enrichedPayload = { ...payload };
    const convId =
      enrichedPayload.conversationId ||
      window.sidecar?.conversationId ||
      urlParams.get("conversationId") ||
      "";
    if (convId && !enrichedPayload.conversationId) {
      enrichedPayload.conversationId = convId;
    }
    if (activeWorkspaceUris.length > 0 && !enrichedPayload.activeWorkspaceUris) {
      enrichedPayload.activeWorkspaceUris = activeWorkspaceUris;
    }

    if (vscodeApi) {
      return new Promise((resolve, reject) => {
        const id = reqSeq++;
        pendingVsCode.set(id, { resolve, reject });
        vscodeApi.postMessage({ type: "apiRequest", id, routePath, payload: enrichedPayload });
      });
    }

    if (isSidecar) {
      if (isReadApiRequest(routePath, enrichedPayload)) {
        const serialized = JSON.stringify(enrichedPayload);
        const encoded = encodeURIComponent(serialized);
        const getUrl = `${routePath}?payload=${encoded}`;
        if (getUrl.length < 7500) {
          const controller = new AbortController();
          const timer = setTimeout(() => controller.abort(), READ_TIMEOUT_MS);
          let resp;
          try {
            resp = await fetch(getUrl, { method: "GET", signal: controller.signal });
          } catch (err) {
            if (controller.signal.aborted) throw new Error("Flow Studio did not answer in time; retrying.");
            throw err;
          } finally {
            clearTimeout(timer);
          }
          const data = await resp.json().catch(() => ({}));
          if (!resp.ok) {
            throw new Error(data.error || `Request failed (${resp.status})`);
          }
          return data;
        }
      }

      /** @type {Record<string, string>} */
      const headers = { "Content-Type": "application/json" };
      const sidecarToken = window.sidecar?.token || window.sidecar?.uiToken || urlToken;
      if (sidecarToken) {
        headers["X-Sidecar-Token"] = sidecarToken;
      }
      const fetchFn =
        typeof window.sidecar?.fetch === "function" ? window.sidecar.fetch.bind(window.sidecar) : fetch;
      const resp = await fetchFn(routePath, {
        method: "POST",
        headers,
        body: JSON.stringify(enrichedPayload),
      });
      const data = await resp.json().catch(() => ({}));
      if (resp.status === 401) {
        capabilities.canWrite = false;
        throw new Error(
          "This pane can read but not write: the host did not grant it a session token. Ask the agent in chat, or use Antigravity Desktop.",
        );
      }
      if (!resp.ok) {
        throw new Error(data.error || `Request failed (${resp.status})`);
      }
      return data;
    }

    const resp = await fetch(routePath, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Flow-Studio-Token": standaloneToken },
      body: JSON.stringify(enrichedPayload),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.error || `Request failed (${resp.status})`);
    }
    return data;
  }

  /**
   * Dispatch a Flow slash command or prompt to the active host or selected harness.
   *
   * @param {{
   *   workspacePath: string,
   *   message: string,
   *   title?: string,
   *   targetHarness?: string,
   *   executionMode?: string,
   *   startNew?: boolean
   * }} options
   */
  async function dispatchPrompt(options) {
    const message = String(options.message || "").trim();
    if (!message) return { sent: false, reason: "Empty command" };

    if (app && capabilities.canSendMessage) {
      await app.sendMessage({ role: "user", content: [{ type: "text", text: message }] });
      return { sent: true, mode: "mcp" };
    }
    if (options.targetHarness && options.targetHarness !== "host") {
      const run = await api("/api/harness-dispatch", {
        workspacePath: options.workspacePath,
        harness: options.targetHarness,
        executionMode: options.executionMode || "direct-workspace",
        prompt: message,
      });
      return { sent: true, mode: "cross-harness", run };
    }

    if (vscodeApi) {
      vscodeApi.postMessage({
        type: "dispatchPrompt",
        workspacePath: options.workspacePath,
        message,
        title: options.title || "Flow",
        executionMode: options.executionMode || "direct-workspace",
      });
      return { sent: true, mode: "vscode" };
    }

    if (isSidecar) {
      const matchesActiveChat =
        activeWorkspaceUris.length === 0 || isWorkspaceMatchingActiveChat(options.workspacePath);
      if (
        window.sidecar?.conversationId &&
        typeof window.sidecar?.agent?.sendMessage === "function" &&
        !options.startNew &&
        matchesActiveChat
      ) {
        try {
          await window.sidecar.agent.sendMessage(message, window.sidecar.conversationId);
          return { sent: true, mode: "active-conversation" };
        } catch {
          // Fall through to workspace conversation / clipboard fallback if token auth is unavailable.
        }
      }
      const res = await api("/api/start-workspace-conversation", {
        workspacePath: options.workspacePath,
        message,
        title: options.title || message.slice(0, 60),
      }).catch(() => ({ workspace_bound: false }));
      if (res?.workspace_bound && res?.conversation_id) {
        if (typeof window.sidecar?.ui?.toggleConversation === "function") {
          window.sidecar.ui.toggleConversation(res.conversation_id);
        }
        return { sent: true, mode: "workspace-cascade", conversationId: res.conversation_id };
      }
      await copyText(message);
      return {
        sent: false,
        copied: true,
        reason: res?.error || "Copied command to clipboard.",
      };
    }

    await copyText(message);
    return { sent: false, copied: true, mode: "clipboard" };
  }

  /**
   * Copy text context for the user's next message.
   *
   * @param {string} text
   */
  async function attachContext(text) {
    const clean = String(text || "").trim();
    if (!clean) return { attached: false };
    if (app && capabilities.canUpdateContext) {
      await app.updateModelContext({ content: [{ type: "text", text: clean }] });
      return { attached: true };
    }
    await copyText(clean);
    return { attached: false, copied: true };
  }

  /**
   * Open a workspace file in the host editor or auxiliary pane.
   *
   * @param {string} workspacePath
   * @param {string} relPath
   * @param {number} [line]
   */
  async function openFile(workspacePath, relPath, line = 1) {
    const normalizedWs = String(workspacePath || "").replace(/\/+$/, "");
    const absPath = `${normalizedWs}/${String(relPath || "").replace(/^\/+/, "")}`;
    if (vscodeApi) {
      vscodeApi.postMessage({ type: "openFile", absPath, relPath, line });
      return true;
    }
    if (isSidecar && typeof window.sidecar?.ui?.toggleAuxPane === "function") {
      window.sidecar.ui.toggleAuxPane({
        tabType: "fileView",
        uri: `file://${absPath}`,
      });
      return true;
    }
    return false;
  }

  /**
   * Open the full Studio dashboard view, preserving the selected workspace.
   *
   * @param {string} [workspacePath]
   */
  function openFullStudio(workspacePath) {
    const wsQuery =
      typeof workspacePath === "string" && workspacePath.trim()
        ? `?workspace=${encodeURIComponent(workspacePath.trim())}`
        : "";
    if (isSidecar && typeof window.sidecar?.ui?.toggleAuxPane === "function") {
      window.sidecar.ui.toggleAuxPane({
        tabType: "sidecarView",
        uri: `sidecar://flow/studio/dashboard${wsQuery}`,
      });
      return;
    }
    window.location.href = `/dashboard${wsQuery}`;
  }

  /**
   * @param {string} text
   */
  async function copyText(text) {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
    }
  }

  /**
   * Notify host (VS Code webview) that the Studio UI is mounted and ready for queued navigation messages.
   */
  function signalReady() {
    if (vscodeApi) {
      vscodeApi.postMessage({ type: "ready" });
    }
  }

  /**
   * Resolve initial workspace URIs from URL parameters, the Antigravity sidecar, or VS Code globals, using a bounded timeout so Sidebar views never hang before a chat opens.
   *
   * @param {number} [timeoutMs]
   * @returns {Promise<string[]>}
   */
  async function getInitialWorkspaceUris(timeoutMs = 350) {
    const explicitUri = urlParams.get("workspaceUri") || "";
    const explicitWs = urlParams.get("workspace") || "";
    if (explicitUri.trim()) {
      return [explicitUri.trim()];
    }
    if (explicitWs.trim()) {
      return [explicitWs.trim()];
    }
    if (isSidecar && typeof window.sidecar?.getWorkspaceUris === "function") {
      try {
        const result = await Promise.race([
          Promise.resolve(window.sidecar.getWorkspaceUris()),
          new Promise((resolve) => setTimeout(() => resolve(null), timeoutMs)),
        ]);
        if (Array.isArray(result) && result.length > 0) {
          activeWorkspaceUris = result.filter(Boolean).map(String);
          return activeWorkspaceUris;
        }
      } catch {
        // Ignore host workspace lookup failure and fall back to backend context.
      }
    }
    if (activeWorkspaceUris.length > 0) {
      return activeWorkspaceUris;
    }
    return [];
  }

  /**
   * Resolve the primary initial workspace URI or path.
   *
   * @param {number} [timeoutMs]
   * @returns {Promise<string | null>}
   */
  async function getInitialWorkspaceUri(timeoutMs = 350) {
    const uris = await getInitialWorkspaceUris(timeoutMs);
    return uris.length > 0 ? uris[0] : null;
  }

  if (app) {
    const applyContext = ctx => {
      if (ctx?.theme) sdk.applyDocumentTheme(ctx.theme);
      if (ctx?.styles?.variables) sdk.applyHostStyleVariables(ctx.styles.variables);
    };
    app.onhostcontextchanged = applyContext;
    connected = app.connect().then(() => {
      applyContext(app.getHostContext());
      const caps = app.getHostCapabilities() || {};
      capabilities.canSendMessage = Boolean(caps.message);
      capabilities.canUpdateContext = Boolean(caps.updateModelContext);
    });
  }
  window.flowHost = {
    kind: hostKind,
    isCompanionView:
      window.location.pathname === "/" &&
      urlParams.get("view") !== "dashboard" &&
      hostKind === "antigravity",
    capabilities,
    api,
    dispatchPrompt,
    attachContext,
    openFile,
    openFullStudio,
    openStudioPanel: openFullStudio,
    copyText,
    signalReady,
    onEvent(fn) {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    getInitialWorkspaceUris,
    getInitialWorkspaceUri,
    getActiveWorkspaceUris() {
      return [...activeWorkspaceUris];
    },
    isTrustedHostMessage,
    isWorkspaceMatchingActiveChat,
  };
})();
