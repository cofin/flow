#!/usr/bin/env node
/**
 * Standalone loopback HTTP + SSE + A2A v1 server (`npx --yes --package github:cofin/flow flow-studio`).
 *
 * Every request must name the loopback origin in `Host`. `POST /api/*` and `POST /a2a` also need a same-origin
 * (or absent) `Origin`, `Content-Type: application/json`, and the per-launch session token in
 * `X-Flow-Studio-Token`; the dashboard page carries the token in `<meta name="flow-studio-token">`.
 */

import { spawn } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { StudioApiService, StudioBusyError, StudioRequestError } from "./router.mjs";

const STUDIO_DIR = path.dirname(fileURLToPath(import.meta.url));
const WEB_DIR = path.join(STUDIO_DIR, "web");
const PLUGIN_ROOT = path.resolve(STUDIO_DIR, "..", "..");

const STATIC_FILES = new Map([
  ["/", { file: "index.html", type: "text/html; charset=utf-8" }],
  ["/dashboard", { file: "index.html", type: "text/html; charset=utf-8" }],
  ["/styles.css", { file: "styles.css", type: "text/css; charset=utf-8" }],
  ["/host-bridge.js", { file: "host-bridge.js", type: "application/javascript; charset=utf-8" }],
  ["/app.js", { file: "app.js", type: "application/javascript; charset=utf-8" }],
  ["/logo.svg", { file: "logo.svg", type: "image/svg+xml" }],
  ["/favicon.svg", { file: "favicon.svg", type: "image/svg+xml" }],
  ["/favicon.ico", { file: "favicon.ico", type: "image/x-icon", binary: true }],
]);

const TOKEN_HEADER = "x-flow-studio-token";
const sessionToken = String(process.env.FLOW_STUDIO_TOKEN || "").trim() || crypto.randomBytes(32).toString("base64url");
const sessionTokenBytes = Buffer.from(sessionToken, "utf8");

const argv = process.argv.slice(2);
const portArgIdx = argv.indexOf("--port");
const requestedPort =
  portArgIdx >= 0 && argv[portArgIdx + 1]
    ? Number(argv[portArgIdx + 1])
    : Number(process.env.FLOW_STUDIO_PORT || 4319);
const wsArgIdx = argv.indexOf("--workspace");
const defaultWorkspace =
  wsArgIdx >= 0 && argv[wsArgIdx + 1]
    ? path.resolve(argv[wsArgIdx + 1])
    : path.resolve(process.env.FLOW_STUDIO_DEFAULT_WORKSPACE || process.cwd());

let boundPort = requestedPort;
const sseClients = new Set();
const service = new StudioApiService({
  env: { ...process.env, FLOW_STUDIO_DEFAULT_WORKSPACE: defaultWorkspace },
  pluginRoot: PLUGIN_ROOT,
  onEvent: (event) => broadcastSse(event),
});

const agentsDir = path.join(defaultWorkspace, ".agents");
let fsWatchTimer = null;
if (fs.existsSync(agentsDir)) {
  try {
    fs.watch(agentsDir, { recursive: true }, () => {
      if (fsWatchTimer) clearTimeout(fsWatchTimer);
      fsWatchTimer = setTimeout(() => {
        service.indexedWorkspaces.delete(defaultWorkspace);
        broadcastSse({ type: "bundle.changed", workspacePath: defaultWorkspace });
      }, 250);
    });
  } catch {
    // Recursive fs.watch is best-effort.
  }
}

function broadcastSse(payload) {
  const frame = `data: ${JSON.stringify(payload)}\n\n`;
  for (const res of sseClients) {
    try {
      res.write(frame);
    } catch {
      sseClients.delete(res);
    }
  }
}

function readJsonBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    req.on("data", (chunk) => {
      total += chunk.length;
      if (total > 4 * 1024 * 1024) {
        reject(new StudioRequestError("Request payload exceeds 4 MiB limit"));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => {
      const raw = Buffer.concat(chunks).toString("utf8").trim();
      if (!raw) {
        resolve({});
        return;
      }
      try {
        resolve(JSON.parse(raw));
      } catch {
        reject(new StudioRequestError("Malformed JSON request body"));
      }
    });
    req.on("error", reject);
  });
}

function sendJson(res, status, payload) {
  res.writeHead(status, { "Content-Type": "application/json; charset=utf-8" });
  res.end(JSON.stringify(payload));
}

function isLoopbackHost(hostHeader) {
  const host = String(hostHeader || "").toLowerCase();
  return host === `127.0.0.1:${boundPort}` || host === `localhost:${boundPort}` || host === `[::1]:${boundPort}`;
}

function hasSessionToken(req) {
  const presented = Buffer.from(String(req.headers[TOKEN_HEADER] || ""), "utf8");
  return presented.length === sessionTokenBytes.length && crypto.timingSafeEqual(presented, sessionTokenBytes);
}

/**
 * Return `[status, message]` when the request must be refused, or null when it may proceed.
 *
 * @param {http.IncomingMessage} req
 * @param {string} pathname
 * @returns {[number, string] | null}
 */
function refusal(req, pathname) {
  if (!isLoopbackHost(req.headers.host)) return [403, "Host header must name this loopback server"];
  const fetchSite = String(req.headers["sec-fetch-site"] || "");
  if (pathname.startsWith("/api/") && fetchSite && fetchSite !== "same-origin" && fetchSite !== "none") {
    return [403, "Cross-site requests are not allowed"];
  }
  if (req.method !== "POST") return null;
  const origin = req.headers.origin;
  if (origin !== undefined && origin !== `http://${String(req.headers.host).toLowerCase()}`) {
    return [403, "Origin must be this loopback server"];
  }
  const mediaType = String(req.headers["content-type"] || "").split(";")[0].trim().toLowerCase();
  if (mediaType !== "application/json") return [415, "Content-Type must be application/json"];
  if (!hasSessionToken(req)) return [401, `Missing or invalid ${TOKEN_HEADER} session token`];
  return null;
}

function renderIndexHtml() {
  return fs
    .readFileSync(path.join(WEB_DIR, "index.html"), "utf8")
    .replace("<head>", `<head>\n  <meta name="flow-studio-token" content="${sessionToken}">`);
}

const server = http.createServer(async (req, res) => {
  res.setHeader("Referrer-Policy", "no-referrer");
  res.setHeader("X-Content-Type-Options", "nosniff");
  res.setHeader("Cache-Control", "no-store");

  const urlObj = new URL(req.url || "/", `http://127.0.0.1:${boundPort}`);
  const pathname = urlObj.pathname;
  const refused = refusal(req, pathname);
  if (refused) {
    req.resume();
    sendJson(res, refused[0], { error: refused[1] });
    return;
  }

  if (req.method === "GET" && pathname === "/preload.js") {
    res.writeHead(200, { "Content-Type": "application/javascript; charset=utf-8" });
    res.end("window.__FLOW_STANDALONE__ = true;\n");
    return;
  }

  if (req.method === "GET" && pathname === "/api/events") {
    res.writeHead(200, { "Content-Type": "text/event-stream; charset=utf-8", Connection: "keep-alive" });
    res.write(": connected\n\n");
    sseClients.add(res);
    req.on("close", () => sseClients.delete(res));
    return;
  }

  if (req.method === "GET" && pathname === "/.well-known/agent-card.json") {
    res.writeHead(200, { "Content-Type": "application/json; charset=utf-8" });
    res.end(JSON.stringify(service.a2a.buildAgentCard(`http://127.0.0.1:${boundPort}`)));
    return;
  }

  if (req.method === "GET" && pathname === "/api/workspace-asset") {
    try {
      const ws = service.resolveWorkspace({ workspacePath: urlObj.searchParams.get("workspacePath") || undefined });
      const relPath = urlObj.searchParams.get("relPath") || "";
      const asset = service.readWorkspaceAssetBytes(ws, relPath);
      res.writeHead(200, { "Content-Type": asset.mimeType, "Content-Length": String(asset.bytes.length) });
      res.end(asset.bytes);
    } catch (err) {
      const status = err instanceof StudioRequestError ? 400 : 404;
      res.writeHead(status, { "Content-Type": "application/json; charset=utf-8" });
      res.end(JSON.stringify({ error: err instanceof Error ? err.message : "Asset unavailable" }));
    }
    return;
  }

  if (req.method === "GET" && STATIC_FILES.has(pathname)) {
    const asset = STATIC_FILES.get(pathname);
    const fullPath = path.join(WEB_DIR, asset.file);
    if (pathname === "/" || pathname === "/dashboard") {
      res.setHeader(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; " +
          "img-src 'self' data: blob:; media-src 'self' data: blob:; " +
          "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'",
      );
    }
    res.writeHead(200, { "Content-Type": asset.type });
    if (asset.file === "index.html") res.end(renderIndexHtml());
    else res.end(asset.binary ? fs.readFileSync(fullPath) : fs.readFileSync(fullPath, "utf8"));
    return;
  }

  if (req.method === "POST" && pathname === "/a2a") {
    try {
      const body = await readJsonBody(req);
      const rpcRes = await service.a2a.handleJsonRpc(body);
      res.writeHead(200, { "Content-Type": "application/json; charset=utf-8" });
      res.end(JSON.stringify(rpcRes));
    } catch (err) {
      res.writeHead(400, { "Content-Type": "application/json; charset=utf-8" });
      res.end(JSON.stringify({ error: err instanceof Error ? err.message : "Bad A2A request" }));
    }
    return;
  }

  if (req.method === "POST" && pathname.startsWith("/api/")) {
    try {
      const body = await readJsonBody(req);
      const result = await service.handleApi(pathname, body);
      res.writeHead(200, { "Content-Type": "application/json; charset=utf-8" });
      res.end(JSON.stringify(result));
    } catch (err) {
      const status = err instanceof StudioRequestError ? 400 : err instanceof StudioBusyError ? 503 : 500;
      if (status === 503) res.setHeader("Retry-After", "2");
      sendJson(res, status, { error: err instanceof Error ? err.message : "Studio error" });
    }
    return;
  }

  res.writeHead(404, { "Content-Type": "application/json; charset=utf-8" });
  res.end(JSON.stringify({ error: "Not found" }));
});

server.listen(requestedPort, "127.0.0.1", () => {
  const address = server.address();
  if (address && typeof address === "object") boundPort = address.port;
  const url = `http://127.0.0.1:${boundPort}/dashboard`;
  process.stdout.write(`Flow Studio running at ${url} (workspace: ${defaultWorkspace})\n`);
  const shouldOpen = argv.includes("--open") && !argv.includes("--no-open");
  if (shouldOpen) {
    const opener = process.platform === "darwin" ? "open" : process.platform === "win32" ? "cmd" : "xdg-open";
    const openArgs = process.platform === "win32" ? ["/c", "start", "", url] : [url];
    try {
      spawn(opener, openArgs, { detached: true, stdio: "ignore" }).unref();
    } catch {
      // Ignore headless browser open failures.
    }
  }
});

for (const sig of ["SIGINT", "SIGTERM"]) {
  process.on(sig, () => {
    service.close();
    server.close(() => process.exit(0));
  });
}
