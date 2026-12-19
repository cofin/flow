"""Public-seam tests for Studio path containment, loopback request checks, host message trust, and read coalescing."""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from tools.validate import REPO_ROOT

NODE_BIN = shutil.which("node")
STUDIO_DIR = REPO_ROOT / "sidecars" / "studio"
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def _isolated_env(tmp_path: Path) -> dict[str, str]:
    """Environment that keeps Studio config, runtime state, and catalog files inside ``tmp_path``."""
    return {
        **os.environ,
        **GIT_ENV,
        "ANTIGRAVITY_LS_ADDRESS": "",
        "FLOW_CONFIG_DIR": str(tmp_path / "cfg"),
        "FLOW_RUNTIME_DIR": str(tmp_path / "rt"),
        "FLOW_WORKSPACES_CONFIG": str(tmp_path / "cfg" / "workspaces.json"),
        "FLOW_CATALOG_DB": str(tmp_path / "cfg" / "catalog.duckdb"),
        "FLOW_CATALOG_EMBEDDER": "deterministic",
    }


def _seed_bundle(root: Path) -> None:
    """Write a minimal OKF bundle with one spec under ``root/.agents/bundles``."""
    spec_dir = root / ".agents" / "bundles" / "specs" / "demo"
    spec_dir.mkdir(parents=True)
    (root / ".agents" / "bundles" / "index.md").write_text("# Bundle\n", encoding="utf-8")
    (spec_dir / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: demo\ntitle: Demo\nstate: active\n---\n\n# Demo\n",
        encoding="utf-8",
    )


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-C", str(cwd), *args],
        env={**os.environ, **GIT_ENV},
        capture_output=True,
        check=True,
    )


def _run_node(script: str, *args: str, env: dict[str, str]) -> dict[str, Any]:
    assert NODE_BIN is not None
    proc = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", script, *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    parsed: dict[str, Any] = json.loads(proc.stdout.strip().splitlines()[-1])
    return parsed


_CONTAINMENT_JS = """
import { pathToFileURL } from "node:url";
const [studioDir, ws, worktree, outside] = process.argv.slice(1);
const load = (rel) => import(pathToFileURL(`${studioDir}/${rel}`).href);
const { resolveContainedPath } = await load("core/containment.mjs");
const { StudioApiService } = await load("router.mjs");
const { handleMcpRequest } = await load("mcp-server.mjs");

const resolved = {};
for (const rel of [".", ".agents/bundles", "inner-link", "new/output", `${worktree}/.agents/bundles`,
  "../outside/bundles", outside, "escape", "escape/new/output", "dangling/child"]) {
  resolved[rel] = resolveContainedPath(ws, rel);
}

const svc = new StudioApiService({ env: process.env });
const route = async (path, data) => {
  try {
    await svc.handleApi(path, { workspacePath: ws, ...data });
    return "ok";
  } catch (err) {
    return `${err.constructor.name}: ${err.message}`;
  }
};
const routes = {
  validateRoot: await route("/api/okf-validate", { bundleDir: "." }),
  scanWorktree: await route("/api/okf-scan", { bundleDir: `${worktree}/.agents/bundles` }),
  scanEscape: await route("/api/okf-scan", { bundleDir: "escape" }),
  migrateParent: await route("/api/okf-migrate", { bundleDir: "../outside/bundles", dryRun: true }),
  kcManifestEscape: await route("/api/okf-kc", { action: "init", manifestPath: `${outside}/catalog.yaml` }),
};
svc.close();

const mcp = async (bundleDir) => {
  const res = await handleMcpRequest({
    jsonrpc: "2.0",
    id: 1,
    method: "tools/call",
    params: { name: "flow_okf", arguments: { workspace: ws, action: "scan", bundle_dir: bundleDir } },
  });
  return res.error ? { code: res.error.code, message: res.error.message } : { ok: true };
};
const mcpResults = { root: await mcp("."), escape: await mcp("escape"), parent: await mcp("../outside/bundles") };
process.stdout.write(JSON.stringify({ resolved, routes, mcp: mcpResults }) + "\\n");
"""


@pytest.mark.skipif(NODE_BIN is None or shutil.which("git") is None, reason="node and git required")
def test_okf_paths_stay_inside_workspace_and_linked_worktrees(tmp_path: Path) -> None:
    """`/api/okf-*` and MCP `flow_okf` accept the workspace, `.`, and linked worktrees, and reject escapes."""
    ws = tmp_path / "repo"
    ws.mkdir()
    _seed_bundle(ws)
    _git(ws, "init", "-q")
    _git(ws, "add", "-A")
    _git(ws, "commit", "-q", "-m", "init")
    worktree = tmp_path / "repo-wt"
    _git(ws, "worktree", "add", "-q", str(worktree))
    outside = tmp_path / "outside"
    _seed_bundle(outside)
    (outside / "bundles").symlink_to(outside / ".agents" / "bundles")
    (ws / "escape").symlink_to(outside)
    (ws / "inner-link").symlink_to(ws / ".agents" / "bundles")
    (ws / "dangling").symlink_to(tmp_path / "missing")

    out = _run_node(_CONTAINMENT_JS, str(STUDIO_DIR), str(ws), str(worktree), str(outside), env=_isolated_env(tmp_path))

    real_ws = ws.resolve()
    resolved = out["resolved"]
    assert resolved["."] == str(real_ws)
    assert resolved[".agents/bundles"] == str(real_ws / ".agents" / "bundles")
    assert resolved["inner-link"] == str(real_ws / ".agents" / "bundles")
    assert resolved["new/output"] == str(real_ws / "new" / "output")
    assert resolved[f"{worktree}/.agents/bundles"] == str(worktree.resolve() / ".agents" / "bundles")
    for escaping in ("../outside/bundles", str(outside), "escape", "escape/new/output", "dangling/child"):
        assert resolved[escaping] is None, escaping

    routes = out["routes"]
    assert routes["validateRoot"] == "ok"
    assert routes["scanWorktree"] == "ok"
    for key, label in (
        ("scanEscape", "bundleDir"),
        ("migrateParent", "bundleDir"),
        ("kcManifestEscape", "manifestPath"),
    ):
        assert (
            routes[key] == f"StudioRequestError: {label} must stay inside the workspace or one of its linked worktrees"
        )

    assert out["mcp"]["root"] == {"ok": True}
    for key in ("escape", "parent"):
        assert out["mcp"][key]["code"] == -32602
        assert "bundle_dir must stay inside the workspace" in out["mcp"][key]["message"]


def _request(
    port: int, method: str, path: str, *, body: str | None = None, headers: dict[str, str] | None = None
) -> tuple[int, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, resp.read().decode("utf-8")
    finally:
        conn.close()


@pytest.mark.skipif(NODE_BIN is None, reason="node binary required")
def test_standalone_server_rejects_foreign_hosts_origins_content_types_and_tokens(tmp_path: Path) -> None:
    """`POST /api/*` and `POST /a2a` need a loopback Host, same-origin Origin, JSON body, and the session token."""
    assert NODE_BIN is not None
    ws = tmp_path / "ws"
    _seed_bundle(ws)
    env = {**_isolated_env(tmp_path), "FLOW_STUDIO_DEFAULT_WORKSPACE": str(ws)}
    env.pop("FLOW_STUDIO_TOKEN", None)
    proc = subprocess.Popen(
        [NODE_BIN, str(STUDIO_DIR / "server.mjs"), "--port", "0", "--no-open"],
        cwd=str(tmp_path),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        banner = proc.stdout.readline()
        port_match = re.search(r"http://127\.0\.0\.1:(\d+)/dashboard", banner)
        assert port_match is not None, banner
        port = int(port_match.group(1))
        loopback = f"127.0.0.1:{port}"

        status, html = _request(port, "GET", "/dashboard")
        assert status == 200
        token_match = re.search(r'<meta name="flow-studio-token" content="([^"]+)">', html)
        assert token_match is not None
        token = token_match.group(1)
        assert len(token) >= 32

        assert _request(port, "GET", "/dashboard", headers={"Host": f"rebind.example:{port}"})[0] == 403
        assert _request(port, "GET", "/api/events", headers={"Host": f"rebind.example:{port}"})[0] == 403
        cross_site = {"Sec-Fetch-Site": "cross-site"}
        assert _request(port, "GET", "/api/workspace-asset?relPath=x", headers=cross_site)[0] == 403

        body = json.dumps({"workspacePath": str(ws)})
        valid = {"Content-Type": "application/json", "X-Flow-Studio-Token": token}

        def post(path: str, **overrides: str | None) -> int:
            headers = {**valid, **{k: v for k, v in overrides.items() if v is not None}}
            for k in [k for k, v in overrides.items() if v is None]:
                headers.pop(k, None)
            return _request(port, "POST", path, body=body, headers=headers)[0]

        for path in ("/api/bundle-snapshot", "/a2a"):
            assert post(path) == 200, path
            assert post(path, Origin=f"http://{loopback}") == 200, path
            assert post(path, Host=f"localhost:{port}", Origin=f"http://localhost:{port}") == 200, path
            assert post(path, **{"Content-Type": "application/json; charset=utf-8"}) == 200, path
            assert post(path, Host=f"rebind.example:{port}") == 403, path
            assert post(path, Host=f"127.0.0.1:{port + 1}") == 403, path
            assert post(path, Origin="https://evil.example") == 403, path
            assert post(path, Origin=f"http://localhost:{port}") == 403, path
            assert post(path, Origin="null") == 403, path
            assert post(path, **{"Content-Type": "text/plain"}) == 415, path
            assert post(path, **{"Content-Type": "application/x-www-form-urlencoded"}) == 415, path
            assert post(path, **{"Content-Type": None}) == 415, path
            assert post(path, **{"X-Flow-Studio-Token": None}) == 401, path
            assert post(path, **{"X-Flow-Studio-Token": token[:-1] + ("A" if token[-1] != "A" else "B")}) == 401, path

        status, snap_raw = _request(port, "POST", "/api/bundle-snapshot", body=body, headers=valid)
        assert status == 200
        assert json.loads(snap_raw)["specs"][0]["flowId"] == "demo"
    finally:
        proc.terminate()
        proc.wait(timeout=5)


_SINGLE_FLIGHT_JS = """
import { pathToFileURL } from "node:url";
const [studioDir, ws] = process.argv.slice(1);
const { StudioApiService } = await import(pathToFileURL(`${studioDir}/router.mjs`).href);
const { BundleSnapshotBuilder } = await import(pathToFileURL(`${studioDir}/snapshot.mjs`).href);

let builds = 0;
const originalBuild = BundleSnapshotBuilder.build;
BundleSnapshotBuilder.build = (target) => {
  builds += 1;
  return originalBuild.call(BundleSnapshotBuilder, target);
};

const svc = new StudioApiService({ env: process.env, readDeadlineMs: 150 });
const [first, second] = await Promise.all([
  svc.handleApi("/api/bundle-snapshot", { workspacePath: ws }),
  svc.handleApi("/api/bundle-snapshot", { workspacePath: ws, etag: "stale" }),
]);
const concurrentBuilds = builds;
const unchanged = await svc.handleApi("/api/bundle-snapshot", { workspacePath: ws, etag: first.contentEtag });
const sequentialBuilds = builds;

let indexCalls = 0;
svc.catalog.index = () => {
  indexCalls += 1;
  return new Promise(() => {});
};
const t0 = Date.now();
const settled = await Promise.allSettled([
  svc.handleApi("/api/catalog-search", { workspacePath: ws, query: "demo" }),
  svc.handleApi("/api/catalog-search", { workspacePath: ws, query: "other" }),
]);
const waited = Date.now() - t0;
const callsDuringStall = indexCalls;
const inflightAfterDeadline = svc.inflightReads.size;
await Promise.allSettled([svc.handleApi("/api/catalog-search", { workspacePath: ws, query: "demo" })]);
process.stdout.write(JSON.stringify({
  concurrentBuilds,
  sequentialBuilds,
  sameSnapshot: first.contentEtag === second.contentEtag && !second.unchanged,
  unchanged: unchanged.unchanged === true,
  rejections: settled.map((s) => s.status === "rejected" ? s.reason.constructor.name : s.status),
  waited,
  callsDuringStall,
  inflightAfterDeadline,
  callsAfterRetry: indexCalls,
}) + "\\n");
process.exit(0);
"""


@pytest.mark.skipif(NODE_BIN is None, reason="node binary required")
def test_router_single_flight_coalesces_reads_and_bounds_waiters(tmp_path: Path) -> None:
    """Concurrent snapshot and index reads for one workspace share one scan; stalled scans release waiters."""
    ws = tmp_path / "ws"
    _seed_bundle(ws)
    out = _run_node(_SINGLE_FLIGHT_JS, str(STUDIO_DIR), str(ws), env=_isolated_env(tmp_path))

    assert out["concurrentBuilds"] == 1
    assert out["sequentialBuilds"] == 2
    assert out["sameSnapshot"] is True
    assert out["unchanged"] is True
    assert out["rejections"] == ["StudioBusyError", "StudioBusyError"]
    assert out["waited"] < 5000
    assert out["callsDuringStall"] == 1
    assert out["inflightAfterDeadline"] == 0
    assert out["callsAfterRetry"] == 2


_HOST_MESSAGE_JS = """
import fs from "node:fs";
import vm from "node:vm";
const bridgeSrc = fs.readFileSync(process.argv[1], "utf8");

function loadBridge({ framed, ancestorOrigins = null, referrer = "", vscode = false }) {
  const listeners = [];
  const posted = [];
  const fetchCalls = [];
  const parent = { name: "host-frame" };
  const window = {
    location: { pathname: "/dashboard", search: "", origin: "http://127.0.0.1:4319", ancestorOrigins },
    document: {
      referrer,
      querySelector: (sel) => (sel === 'meta[name="flow-studio-token"]' ? { getAttribute: () => "tok-123" } : null),
    },
    addEventListener: (type, fn) => { if (type === "message") listeners.push(fn); },
    __FLOW_STANDALONE__: !vscode,
  };
  window.parent = framed ? parent : window;
  if (vscode) {
    window.acquireVsCodeApi = () => ({ postMessage: (msg) => posted.push(msg) });
  }
  const sandbox = {
    URL,
    URLSearchParams,
    setTimeout,
    clearTimeout,
    fetch: async (url, init = {}) => {
      fetchCalls.push({ url: String(url), headers: init.headers || {} });
      return { ok: true, status: 200, async json() { return { ok: true }; } };
    },
    window,
  };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(bridgeSrc, sandbox);
  return { host: window.flowHost, window, parent, listeners, posted, fetchCalls };
}

const other = { name: "other-frame" };
const hub = loadBridge({ framed: true, ancestorOrigins: ["https://hub.example"] });
const trusted = (ctx, source, origin) => ctx.host.isTrustedHostMessage({ source, origin, data: {} });
const framed = {
  parentHub: trusted(hub, hub.parent, "https://hub.example"),
  parentSelf: trusted(hub, hub.parent, "http://127.0.0.1:4319"),
  otherSourceHub: trusted(hub, other, "https://hub.example"),
  selfSourceSelf: trusted(hub, hub.window, "http://127.0.0.1:4319"),
  parentForeign: trusted(hub, hub.parent, "https://evil.example"),
  parentNull: trusted(hub, hub.parent, "null"),
  noEvent: hub.host.isTrustedHostMessage(null),
};
const viaReferrer = loadBridge({ framed: true, referrer: "https://desk.example/app/page" });
const referrer = {
  parentReferrer: trusted(viaReferrer, viaReferrer.parent, "https://desk.example"),
  parentForeign: trusted(viaReferrer, viaReferrer.parent, "https://evil.example"),
};
const top = loadBridge({ framed: false });
const unframed = {
  selfSelf: trusted(top, top.window, "http://127.0.0.1:4319"),
  otherSelf: trusted(top, other, "http://127.0.0.1:4319"),
  selfForeign: trusted(top, top.window, "https://evil.example"),
};
await top.host.api("/api/create-spec", { flowId: "x" });

const vs = loadBridge({ framed: true, vscode: true });
const pending = vs.host.api("/api/bundle-snapshot", {});
const reqId = vs.posted[0].id;
let settledValue = null;
pending.then((v) => { settledValue = v; });
const deliver = (source, origin, result) => {
  for (const fn of vs.listeners) fn({ source, origin, data: { type: "apiResponse", id: reqId, result } });
};
deliver(other, "vscode-webview://abc", { spoofed: true });
deliver(vs.parent, "https://evil.example", { spoofed: true });
await new Promise((r) => setTimeout(r, 10));
const beforeTrusted = settledValue;
deliver(vs.parent, "vscode-webview://abc", { genuine: true });
await new Promise((r) => setTimeout(r, 10));
process.stdout.write(JSON.stringify({
  framed,
  referrer,
  unframed,
  standaloneHeaders: top.fetchCalls[0].headers,
  vscode: { beforeTrusted, afterTrusted: settledValue },
}) + "\\n");
"""


@pytest.mark.skipif(NODE_BIN is None, reason="node binary required")
def test_web_ui_accepts_messages_only_from_host_frame_and_sends_session_token() -> None:
    """Host messages must come from `window.parent` at the pinned host origin; standalone POSTs carry the token."""
    out = _run_node(_HOST_MESSAGE_JS, str(STUDIO_DIR / "web" / "host-bridge.js"), env=dict(os.environ))

    assert out["framed"] == {
        "parentHub": True,
        "parentSelf": True,
        "otherSourceHub": False,
        "selfSourceSelf": False,
        "parentForeign": False,
        "parentNull": False,
        "noEvent": False,
    }
    assert out["referrer"] == {"parentReferrer": True, "parentForeign": False}
    assert out["unframed"] == {"selfSelf": True, "otherSelf": False, "selfForeign": False}
    assert out["standaloneHeaders"] == {"Content-Type": "application/json", "X-Flow-Studio-Token": "tok-123"}
    assert out["vscode"] == {"beforeTrusted": None, "afterTrusted": {"genuine": True}}

    app_src = (STUDIO_DIR / "web" / "app.js").read_text(encoding="utf-8")
    handler_guard = (
        'window.addEventListener("message", async (event) => {\n    if (!host.isTrustedHostMessage(event)) return;\n'
    )
    assert handler_guard in app_src


def test_studio_sidecar_runs_sandboxed_with_explicit_grants() -> None:
    """The Antigravity sidecar declares explicit sandbox paths and HTTP hosts instead of disabling the sandbox."""
    manifest = json.loads((STUDIO_DIR / "sidecar.json").read_text(encoding="utf-8"))
    sandbox = manifest["sandbox"]
    assert "disable_sandbox" not in sandbox
    assert "allow_unrestricted_network" not in sandbox
    assert isinstance(sandbox["read_only_paths"], list)
    assert all(PurePosixPath(p).is_absolute() for p in sandbox["read_write_paths"])
    assert {"127.0.0.1", "localhost", "dataplex.googleapis.com"} <= set(sandbox["allowed_http_hosts"])
    assert all("*" not in host and "/" not in host for host in sandbox["allowed_http_hosts"])


@pytest.mark.skipif(NODE_BIN is None, reason="requires Node")
def test_studio_mcp_edit_recovery_and_containment(tmp_path: Path) -> None:
    """Exercise negotiated views, draft recovery and guarded saves through the real Studio service."""
    assert NODE_BIN
    root = tmp_path / ".agents/bundles/specs/demo"
    (root / "tasks").mkdir(parents=True)
    (root / "spec.md").write_text("---\ntype: Spec\nflow_id: demo\nstate: planned\nstatus: stable\n---\n# Demo\n")
    raw = "---\ntype: Task\nid: demo:t01\nstate: pending\nstatus: stable\nx-test: keep\ndepends_on: []\n---\n# Work\n"
    task = root / "tasks/t01-work.md"
    task.write_text(raw, encoding="utf-8", newline="\n")
    script = """
import assert from "node:assert/strict";
import { createMcpSession } from "./sidecars/studio/mcp-server.mjs";
const ws = process.argv[1];
const session = createMcpSession({ defaultWorkspace: ws });
const send = (method, params) => session.handle({jsonrpc:"2.0", id:1, method, params});
await send("initialize", {capabilities:{extensions:{
  "io.modelcontextprotocol/ui":{}, "com.google.antigravity/ui":{entrypoints:["aux_pane","global"]},
}}});
const studio = (await send("tools/list")).result.tools.find(t => t.name === "flow_studio");
assert.equal(studio._meta["com.google.antigravity/ui"].entrypoints.length, 2);
const html = (await send("resources/read", {uri:studio._meta.ui.resourceUri})).result.contents[0].text;
assert.ok(html.includes("flow_studio_api") && !html.includes("<script src="));
const relPath = ".agents/bundles/specs/demo/tasks/t01-work.md";
const api = (route, data={}) => send("tools/call", {name:"flow_studio_api",arguments:{route,data:{relPath,...data}}});
const doc = await api("/api/spec-document");
assert.ifError(doc.error);
const baseRaw = doc.result.structuredContent.value.raw;
const draft = {baseRaw,raw:baseRaw.replace("# Work","# Revised")};
assert.ifError((await api("/api/spec-draft",{draft})).error);
assert.deepEqual((await api("/api/spec-draft")).result.structuredContent.value.draft,draft);
assert.ifError((await api("/api/spec-draft",{draft:null})).error);
assert.equal((await api("/api/spec-draft")).result.structuredContent.value.draft,null);
assert.ok((await api("/api/run-entrypoint")).error);
assert.ok((await api("/api/spec-save",{...draft,relPath:"../other.md"})).error);
assert.ok((await api("/api/spec-save",{...draft,gitRef:"HEAD~1"})).error);
assert.ok((await api("/api/spec-save",{baseRaw,raw:baseRaw.replace("pending","completed")})).error);
assert.match((await api("/api/spec-save",{baseRaw,raw:baseRaw.replace("[]","[demo:t01]")})).error.message,/cycle/i);
const saved = await api("/api/spec-save",draft);
assert.ifError(saved.error);
assert.equal(saved.result.structuredContent.value.frontmatter.status,"draft");
const plan = await send("tools/call", {name:"flow_tasks",arguments:{flow_id:"demo"}});
assert.deepEqual(plan.result.structuredContent.ready_tasks,[]);
assert.match((await api("/api/spec-save",draft)).error.message,/changed on disk/);
session.close();
"""
    subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", script, str(tmp_path)],
        cwd=REPO_ROOT,
        env=_isolated_env(tmp_path),
        check=True,
    )
    assert "x-test: keep" in task.read_text()
    assert "# Revised" in task.read_text()
    assert "status: draft" in (root / "spec.md").read_text()
