"""Tests for OKF v0.3 conformance, Spec vs. Knowledge trust, Dataplex KC sync, and Vertebra catalog."""

from __future__ import annotations

import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from tools.catalog.embedder import resolve_embedding_provider
from tools.catalog.service import CatalogService
from tools.okf.cli import main as flow_okf_py_main
from tools.validate import REPO_ROOT

FLOW_OKF_MJS = REPO_ROOT / "bin" / "flow-okf.mjs"
KC_SYNC_MJS = REPO_ROOT / "sidecars" / "studio" / "knowledge" / "kc-sync.mjs"
SPEC_CLOSEOUT_MJS = REPO_ROOT / "sidecars" / "studio" / "spec" / "spec-closeout.mjs"


def _run_okf_cli(*args: str, env_overrides: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    import os

    env = dict(os.environ)
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        ["node", str(FLOW_OKF_MJS), *args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def test_okf_v03_conformance_errors_warnings_and_infos(tmp_path: Path) -> None:
    """Verify OKF v0.3 E002/E004/E005/E007, W110/W118/W119/W127, and I203/I204 diagnostics."""
    res_bad = _run_okf_cli("validate", str(tmp_path / "does-not-exist"), "--json")
    assert res_bad.returncode == 2

    empty_bundle = tmp_path / "missing-index"
    empty_bundle.mkdir()
    res_w125 = _run_okf_cli("validate", str(empty_bundle), "--strict", "--json")
    assert res_w125.returncode == 1
    assert any(d["code"] == "W125" for d in json.loads(res_w125.stdout)["findings"])

    bundle = tmp_path / "bundle"
    (bundle / "knowledge").mkdir(parents=True)
    (bundle / "specs" / "demo").mkdir(parents=True)
    (bundle / "index.md").write_text(
        '---\nokf_version: "0.3"\ntitle: Demo\ndescription: Demo bundle.\n---\n\n# Demo\n',
        encoding="utf-8",
    )
    (bundle / "knowledge" / "index.md").write_text(
        "---\ntitle: Bad Nested Index\n---\n\n# Knowledge\n",
        encoding="utf-8",
    )
    (bundle / "log.md").write_text(
        "# Log\n\n## 2026-12-08 — Bad Heading Suffix\n\nEntry.\n",
        encoding="utf-8",
    )
    (bundle / "knowledge" / "auth.md").write_text(
        "---\n"
        "type: Concept\n"
        "title: Auth Tokens\n"
        "description: Token lifetimes.\n"
        "status: deprecated\n"
        "superseded_by: knowledge/old.md\n"
        "tags: auth, security\n"
        "custom_owner_note: legacy\n"
        "---\n\n"
        "# Auth Tokens\n",
        encoding="utf-8",
    )
    (bundle / "knowledge" / "old.md").write_text(
        "---\n"
        "type: Concept\n"
        "title: Regenerated Concept\n"
        "description: Generated after verification.\n"
        "status: stable\n"
        "tags: [auth]\n"
        "generated:\n"
        "  by: agent:claude\n"
        "  at: '2026-12-08T12:00:00Z'\n"
        "verified:\n"
        "  by: human:alice\n"
        "  at: '2026-12-01T00:00:00Z'\n"
        "---\n\n"
        "# Regenerated Concept\n",
        encoding="utf-8",
    )
    (bundle / "specs" / "demo" / "spec.md").write_text(
        "---\n"
        "type: Spec\n"
        "title: Open Spec\n"
        "status: draft\n"
        "state: active\n"
        "verified:\n"
        "  - by: human:alice\n"
        "    at: '2026-12-08T00:00:00Z'\n"
        "---\n\n"
        "# Open Spec\n",
        encoding="utf-8",
    )
    (bundle / "knowledge" / "dup.md").write_text(
        "---\ntype: Concept\ntitle: First\ntitle: Duplicate\n---\n\n# First\n",
        encoding="utf-8",
    )
    (bundle / "knowledge" / "nonmap.md").write_text(
        "---\n- item1\n- item2\n---\n\n# NonMap\n",
        encoding="utf-8",
    )

    res = _run_okf_cli("validate", str(bundle), "--json")
    assert res.returncode == 1
    codes = {d["code"] for d in json.loads(res.stdout)["findings"]}
    assert {"E002", "E004", "E005", "E007", "W110", "W116", "W127", "I203", "I204"}.issubset(codes)

    # On an okf_version: "0.2" bundle, v0.2 root-relative fallback emits W119
    (bundle / "index.md").write_text(
        '---\nokf_version: "0.2"\ntitle: Demo\ndescription: Demo bundle.\n---\n\n# Demo\n',
        encoding="utf-8",
    )
    res_v02 = _run_okf_cli("validate", str(bundle), "--json")
    assert "W119" in {d["code"] for d in json.loads(res_v02.stdout)["findings"]}


def test_okf_v03_spec_vs_knowledge_trust_separation_and_closeout(tmp_path: Path) -> None:
    """Verify Spec vs. Curated Knowledge trust separation in scan, closeout, and Python wrapper."""
    ws = tmp_path / "repo"
    bundle = ws / ".agents" / "bundles"
    (bundle / "knowledge").mkdir(parents=True)
    (bundle / "specs" / "auth-flow" / "tasks").mkdir(parents=True)
    (ws / ".agents" / "setup-state.json").write_text(
        '{"setup_status": "complete", "bundle_root": ".agents/bundles", "okf_version": "0.3"}\n',
        encoding="utf-8",
    )
    (bundle / "index.md").write_text(
        '---\nokf_version: "0.3"\nbundle: repo\n---\n\n# Index\n\n'
        "- [Auth](/knowledge/auth.md)\n"
        "- [Spec](/specs/auth-flow/spec.md)\n",
        encoding="utf-8",
    )
    (bundle / "knowledge" / "auth.md").write_text(
        "---\n"
        "type: Concept\n"
        "title: Auth Invariant\n"
        "description: Curated human-reviewed invariant.\n"
        "status: stable\n"
        "verified:\n"
        "  - by: human:cofin\n"
        "    at: '2026-12-08'\n"
        "---\n\n# Auth Invariant\n",
        encoding="utf-8",
    )
    (bundle / "specs" / "auth-flow" / "spec.md").write_text(
        "---\n"
        "type: Spec\n"
        "flow_id: auth-flow\n"
        "title: Auth Flow Spec\n"
        "description: Execution plan.\n"
        "status: stable\n"
        "state: active\n"
        "verified:\n"
        "  - by: human:cofin\n"
        "    at: '2026-12-08'\n"
        "---\n\n# Auth Flow Spec\n\n- [x] T1: Done (`tasks/01-done.md`)\n",
        encoding="utf-8",
    )
    (bundle / "specs" / "auth-flow" / "tasks" / "01-done.md").write_text(
        "---\ntype: Task\nid: T1\ntitle: Done\nstate: completed\n---\n\n# T1\n",
        encoding="utf-8",
    )

    scan_all = _run_okf_cli("scan", str(bundle), "--json")
    assert scan_all.returncode == 0
    scan_data = json.loads(scan_all.stdout)
    assert scan_data["summary"]["trust_by_scope"]["knowledge"]["human-reviewed"] == 1
    # Open active specs are capped at machine-confirmed even if verified by human:*
    assert scan_data["summary"]["trust_by_scope"]["spec"]["human-reviewed"] == 0
    assert scan_data["summary"]["trust_by_scope"]["spec"]["machine-confirmed"] >= 1

    kb_only = _run_okf_cli("scan", str(bundle), "--scope", "knowledge", "--json")
    assert kb_only.returncode == 0
    kb_concepts = json.loads(kb_only.stdout)["concepts"]
    assert all(c["scope"] != "spec" for c in kb_concepts)
    assert kb_concepts[0]["authority_rank"] == 1
    assert kb_concepts[0]["scoped_trust"] == "knowledge:human-reviewed"

    # Closeout defaults to machine-confirmed agent:flow-closeout and strict ## YYYY-MM-DD log heading
    script = (
        f"import {{ SpecCloseout }} from {json.dumps(SPEC_CLOSEOUT_MJS.as_uri())};\n"
        f"const res = new SpecCloseout({json.dumps(str(ws))}).run('auth-flow', {{ apply: true, keep: true }});\n"
        "process.stdout.write(JSON.stringify(res));\n"
    )
    close_proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    close_res = json.loads(close_proc.stdout)
    assert close_res["ok"] is True
    closed_spec = (bundle / "specs" / "auth-flow" / "spec.md").read_text(encoding="utf-8")
    assert "agent:flow-closeout" in closed_spec
    log_text = (bundle / "log.md").read_text(encoding="utf-8")
    assert any(line.startswith("## 20") and "—" not in line for line in log_text.splitlines())

    # Python CLI wrapper (`flow-okf validate <bundle>`)
    assert flow_okf_py_main(["validate", str(bundle)]) == 0


def test_okf_cli_flag_values_are_not_help_and_accept_equals_form(tmp_path: Path) -> None:
    """Verify `--grep -h` searches for `-h`, `--flag=value` parses, and `--` ends flags."""
    (tmp_path / "knowledge").mkdir()
    (tmp_path / "index.md").write_text('---\nokf_version: "0.3"\ntitle: Demo\n---\n\n# Demo\n', encoding="utf-8")
    for name, body in (("flags", "Pass -h for help."), ("other", "Nothing here.")):
        (tmp_path / "knowledge" / f"{name}.md").write_text(
            f"---\ntype: Guide\ntitle: {name}\ndescription: {name}\n---\n\n{body}\n", encoding="utf-8"
        )

    for grep_args in (("--grep", "-h"), ("--grep=-h",)):
        res = _run_okf_cli("scan", str(tmp_path), *grep_args, "--json")
        assert res.returncode == 0, res.stderr
        assert json.loads(res.stdout)["summary"]["selected"] == 1

    res_strict = _run_okf_cli("validate", "--strict=false", "--json", "--", str(tmp_path))
    assert res_strict.returncode == 0, res_strict.stderr
    assert json.loads(res_strict.stdout)["bundle"] == str(tmp_path)
    assert _run_okf_cli("scan", "-h").stdout.startswith("flow-okf")


def test_okf_v03_ast_migrate_preserves_comments(tmp_path: Path) -> None:
    """Verify AST-preserving migration upgrades 0.2 -> 0.3, scalar tags, and log headings without losing comments."""
    bundle = tmp_path / "legacy-bundle"
    (bundle / "knowledge").mkdir(parents=True)
    (bundle / "index.md").write_text(
        "---\n"
        "# Keep root comment\n"
        'okf_version: "0.2"\n'
        "bundle: legacy\n"
        "---\n\n# Legacy\n\n- [Guide](/knowledge/guide.md)\n",
        encoding="utf-8",
    )
    (bundle / "log.md").write_text(
        "# Log\n\n## 2026-11-01 — Initial Setup\n\nBootstrapped.\n",
        encoding="utf-8",
    )
    (bundle / "knowledge" / "guide.md").write_text(
        "---\n"
        "# Author comment preserved\n"
        "type: Guide\n"
        "title: Deployment Guide\n"
        "description: Rollout steps.\n"
        "status: stable\n"
        "tags: deploy, release\n"
        "---\n\n# Deployment Guide\n",
        encoding="utf-8",
    )

    mig = _run_okf_cli("migrate", str(bundle), "--json")
    assert mig.returncode == 0
    assert "# Keep root comment" in (bundle / "index.md").read_text(encoding="utf-8")
    assert 'okf_version: "0.3"' in (bundle / "index.md").read_text(encoding="utf-8")
    guide_after = (bundle / "knowledge" / "guide.md").read_text(encoding="utf-8")
    assert "# Author comment preserved" in guide_after
    assert "- deploy" in guide_after
    log_after = (bundle / "log.md").read_text(encoding="utf-8")
    assert "## 2026-11-01\n\n### Initial Setup" in log_after
    assert _run_okf_cli("validate", str(bundle)).returncode == 0


def test_okf_validate_skips_frontmatter_free_names_and_checks_planner_notes(tmp_path: Path) -> None:
    """Frontmatter-free names never raise W120; planner-notes.md missing a required heading raises W128."""
    bundle = tmp_path / "bundle"
    chapter = bundle / "specs" / "demo" / "chapters" / "ch01-core"
    chapter.mkdir(parents=True)
    (bundle / "knowledge").mkdir()
    (bundle / "index.md").write_text(
        '---\nokf_version: "0.3"\ntitle: Demo\ndescription: Demo bundle.\n---\n\n# Demo\n',
        encoding="utf-8",
    )
    complete = (
        "# Planner Notes\n\n## Files Written\n\n## Task Summaries\n\n## Root Spec Issues\n\nNone\n\n## Open Questions\n"
    )
    (bundle / "specs" / "demo" / "planner-notes.md").write_text(complete, encoding="utf-8")
    (chapter / "planner-notes.md").write_text(
        "# Planner Notes\n\n## Files Written\n\n```md\n## Open Questions\n```\n\n## Task Summaries\n",
        encoding="utf-8",
    )
    (bundle / "specs" / "demo" / "learnings.md").write_text("# Learnings\n\n- Found a seam.\n", encoding="utf-8")
    (bundle / "knowledge" / "stray.md").write_text("# Stray\n", encoding="utf-8")

    res = _run_okf_cli("validate", str(bundle), "--json")
    findings = json.loads(res.stdout)["findings"]
    assert [f["path"] for f in findings if f["code"] == "W120"] == ["knowledge/stray.md"]
    w128 = [(f["path"], f["message"]) for f in findings if f["code"] == "W128"]
    assert w128 == [
        (
            "specs/demo/chapters/ch01-core/planner-notes.md",
            "planner-notes.md needs the headings ## Root Spec Issues, ## Open Questions",
        )
    ]


def test_okf_migrate_rewrites_workspace_paths_to_repo_uris(tmp_path: Path) -> None:
    """Migrate turns workspace paths into repo: URIs, lists unresolvable paths, and fixes legacy Flow actors."""
    (tmp_path / "src" / "app").mkdir(parents=True)
    (tmp_path / "src" / "app" / "service.py").write_text(
        "class Handler:\n    def run(self):\n        return 1\n", encoding="utf-8"
    )
    bundle = tmp_path / ".agents" / "bundles"
    (bundle / "knowledge").mkdir(parents=True)
    (bundle / "index.md").write_text(
        '---\nokf_version: "0.2"\ntitle: Demo\ndescription: Demo bundle.\n---\n\n# Demo\n',
        encoding="utf-8",
    )
    (bundle / "knowledge" / "notes.md").write_text(
        "---\ntype: Concept\ntitle: Notes\ndescription: Notes.\n---\n\n# Notes\n", encoding="utf-8"
    )
    guide = bundle / "knowledge" / "guide.md"
    guide.write_text(
        "---\n"
        "type: Guide\n"
        "title: Guide\n"
        "description: Service guide.\n"
        "resource: src/app/service.py\n"
        "generated:\n"
        "  by: flow-setup\n"
        "  at: 2026-11-01T00:00:00Z\n"
        "sources:\n"
        "  - id: handler\n    resource: src/app/service.py::Handler\n"
        "  - id: lines\n    resource: src/app/service.py:1-2\n"
        "  - id: up\n    resource: ../../../src/app/service.py::Handler.run\n"
        "  - id: gone\n    resource: src/nowhere.py\n"
        "  - id: local\n    resource: notes.md\n"
        "---\n\n# Guide\n",
        encoding="utf-8",
    )

    before = json.loads(_run_okf_cli("validate", str(bundle), "--json").stdout)["findings"]
    w116 = {f["message"] for f in before if f["code"] == "W116"}
    assert (
        'sources[0].resource "src/app/service.py::Handler" does not resolve to a file in the bundle (section 6.2); '
        "it names a workspace file, so write it as repo:src/app/service.py::Handler"
    ) in w116
    assert any(m.startswith('sources[3].resource "src/nowhere.py"') and m.endswith("(section 6.2)") for m in w116)
    assert [f["message"] for f in before if f["code"] == "I206"] == [
        'sources[2].resource "../../../src/app/service.py::Handler.run" names a workspace file outside the bundle, '
        "so no check follows it; write it as repo:src/app/service.py::Handler.run (section 6)"
    ]
    assert "W103" in {f["code"] for f in before}

    mig = _run_okf_cli("migrate", str(bundle), "--json")
    assert mig.returncode == 0, mig.stderr
    report = json.loads(mig.stdout)
    rewrites = {(c["field"], c["to"]) for c in report["changes"] if c["action"] == "rewrote_workspace_path_to_repo_uri"}
    assert rewrites == {
        ("resource", "repo:src/app/service.py"),
        ("sources[0].resource", "repo:src/app/service.py::Handler"),
        ("sources[1].resource", "repo:src/app/service.py:1-2"),
        ("sources[2].resource", "repo:src/app/service.py::Handler.run"),
    }
    assert {
        "path": "knowledge/guide.md",
        "action": "normalized_legacy_actor",
        "field": "generated.by",
        "from": "flow-setup",
        "to": "agent:flow-setup",
    } in report["changes"]
    assert report["unresolved_paths"] == [
        {"path": "knowledge/guide.md", "field": "sources[3].resource", "value": "src/nowhere.py"}
    ]
    text = guide.read_text(encoding="utf-8")
    assert "by: agent:flow-setup" in text
    assert "resource: notes.md" in text

    text_out = _run_okf_cli("migrate", str(bundle), "--dry-run").stdout
    assert 'unresolved: knowledge/guide.md sources[3].resource "src/nowhere.py"' in text_out

    after = json.loads(_run_okf_cli("validate", str(bundle), "--json").stdout)["findings"]
    assert [f["message"] for f in after if f["code"] == "W116"] == [
        'sources[3].resource "src/nowhere.py" does not resolve to a file in the bundle (section 6.2)'
    ]
    assert not {"W103", "I206"} & {f["code"] for f in after}


def test_kc_sync_dataplex_roundtrip_budget_and_mock_http(tmp_path: Path) -> None:
    """Verify Dataplex lossless 14-field round-trip, 120,832-byte budget, specs exclusion, and HTTP init/push/pull."""
    roundtrip_script = f"""
import assert from "node:assert/strict";
import {{ toDataplexEntry, fromDataplexEntry, OVERVIEW_MAX_BYTES }} from {json.dumps(KC_SYNC_MJS.as_uri())};

const rawMd = [
  "---",
  "type: Decision",
  "title: ADR-010 Dataplex Sync",
  "description: Pure JS Dataplex connector.",
  "status: deprecated",
  "superseded_by: knowledge/decisions/adr-011.md",
  "tags:",
  "  - gcp",
  "  - okf",
  "aliases:",
  "  - Dataplex Connector",
  "owners:",
  "  - team:platform",
  "depends_on:",
  "  - knowledge/core.md",
  "generated:",
  "  by: agent:claude",
  "  at: '2026-12-08'",
  "verified:",
  "  - by: human:cofin",
  "    at: '2026-12-08'",
  "    commit: abc1234",
  "sources:",
  "  - id: s1",
  "    resource: sidecars/studio/knowledge/kc-sync.mjs",
  "    title: KC Sync",
  "extra:",
  "  team_tier: core",
  "---",
  "",
  "# ADR-010 Dataplex Sync",
  "",
  "Body content with <angle> & symbols.",
  "",
].join("\\n");

const entryObj = toDataplexEntry(rawMd, {{
  relPath: "knowledge/decisions/adr-010.md",
  project: "demo-proj",
  location: "us-central1",
  entryGroup: "okf_bundle",
}});

const reconstructed = fromDataplexEntry(entryObj.entry, {{ project: "demo-proj", location: "us-central1" }});
assert.equal(reconstructed.relPath, "knowledge/decisions/adr-010.md");
assert.match(reconstructed.markdown, /superseded_by: knowledge\\/decisions\\/adr-011\\.md/);
assert.match(reconstructed.markdown, /human:cofin/);
assert.match(reconstructed.markdown, /team_tier: core/);
assert.match(reconstructed.markdown, /Body content with <angle> & symbols\\./);

// Oversized body > 120,832 HTML-safe JSON bytes must throw
const hugeMd = "---\\ntitle: Huge\\n---\\n\\n" + "<".repeat(30000);
assert.throws(() => toDataplexEntry(hugeMd, {{
  relPath: "knowledge/huge.md",
  project: "demo-proj",
  location: "us-central1",
  entryGroup: "okf_bundle",
}}), /120[_,]?832|overview/i);
"""
    subprocess.run(["node", "--input-type=module", "-e", roundtrip_script], check=True)

    # Spin up local mock Dataplex HTTP server to verify init, push (excluding specs/**), and pull
    stored_entries: dict[str, dict[str, Any]] = {}
    recorded_calls: list[tuple[str, str]] = []

    class MockDataplexHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            _ = (format, args)

        def _send_json(self, code: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            path_only = self.path.split("?", 1)[0]
            recorded_calls.append(("GET", path_only))
            if path_only.endswith(":lookupEntry"):
                from urllib.parse import parse_qs, urlparse

                qs_map = parse_qs(urlparse(self.path).query)
                full_entry = qs_map.get("entry", [""])[0]
                eid = full_entry.split("/entries/", 1)[1] if "/entries/" in full_entry else full_entry
                if eid in stored_entries:
                    self._send_json(200, stored_entries[eid])
                else:
                    self._send_json(404, {"error": {"code": 404, "message": "not found"}})
                return
            if "/entries/" in path_only:
                from urllib.parse import unquote

                entry_id = unquote(path_only.split("/entries/", 1)[1])
                if entry_id in stored_entries:
                    self._send_json(200, stored_entries[entry_id])
                else:
                    self._send_json(404, {"error": {"code": 404, "message": "not found"}})
                return
            if path_only.endswith("/entries"):
                self._send_json(200, {"entries": list(stored_entries.values())})
                return
            if "/entryGroups/" in path_only or "/entryTypes/" in path_only or "/aspectTypes/" in path_only:
                self._send_json(404, {"error": {"code": 404, "message": "missing"}})
                return
            self._send_json(200, {"done": True})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            path_only = self.path.split("?", 1)[0]
            recorded_calls.append(("POST", self.path))
            if path_only.endswith("/entries"):
                qs = self.path.split("entryId=", 1)[1].split("&", 1)[0]
                from urllib.parse import unquote

                eid = unquote(qs)
                stored_entries[eid] = body
                self._send_json(200, body)
                return
            self._send_json(200, {"done": True, "response": body})

        def do_PATCH(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            path_only = self.path.split("?", 1)[0]
            recorded_calls.append(("PATCH", path_only))
            if "/entries/" in path_only:
                from urllib.parse import unquote

                eid = unquote(path_only.split("/entries/", 1)[1])
                stored_entries[eid] = body
            self._send_json(200, body)

    server = HTTPServer(("127.0.0.1", 0), MockDataplexHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        ws = tmp_path / "kc-ws"
        bundle = ws / ".agents" / "bundles"
        (bundle / "knowledge").mkdir(parents=True)
        (bundle / "specs" / "private-plan").mkdir(parents=True)
        (bundle / "index.md").write_text('---\nokf_version: "0.3"\nbundle: kc\n---\n\n# KC\n', encoding="utf-8")
        (bundle / "knowledge" / "tenancy.md").write_text(
            "---\ntype: Concept\ntitle: Tenancy\ndescription: Tenant isolation.\nstatus: stable\n---\n\n# Tenancy\n",
            encoding="utf-8",
        )
        (bundle / "specs" / "private-plan" / "spec.md").write_text(
            "---\ntype: Spec\ntitle: Draft Plan\nstatus: draft\n---\n\n# Draft Plan\n",
            encoding="utf-8",
        )

        mock_env = {
            "FLOW_DATAPLEX_API_BASE": f"http://127.0.0.1:{port}/v1",
            "FLOW_GCP_ACCESS_TOKEN": "test-bearer-token",
        }

        init_res = _run_okf_cli(
            "kc",
            "init",
            str(ws),
            "--project",
            "acme-gcp",
            "--location",
            "us-central1",
            "--entry-group",
            "okf_bundle",
            "--json",
            env_overrides=mock_env,
        )
        assert init_res.returncode == 0
        assert (bundle / "catalog.yaml").is_file() or (ws / "catalog.yaml").is_file()

        dry_res = _run_okf_cli("kc", "push", str(ws), "--dry-run", "--json")
        assert dry_res.returncode == 0
        dry_payload = json.loads(dry_res.stdout)
        pushed_paths = [item["rel_path"] for item in dry_payload["entries"]]
        assert "knowledge/tenancy.md" in pushed_paths
        assert not any(p.startswith("specs/") for p in pushed_paths)

        push_res = _run_okf_cli("kc", "push", str(ws), "--json", env_overrides=mock_env)
        assert push_res.returncode == 0
        assert "knowledge-tenancy" in stored_entries or any("tenancy" in k for k in stored_entries)

        pull_ws = tmp_path / "kc-pulled"
        (pull_ws / ".agents" / "bundles").mkdir(parents=True)
        (pull_ws / "catalog.yaml").write_text(
            (bundle / "catalog.yaml").read_text(encoding="utf-8")
            if (bundle / "catalog.yaml").is_file()
            else (ws / "catalog.yaml").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        pull_res = _run_okf_cli("kc", "pull", str(pull_ws), "--json", env_overrides=mock_env)
        assert pull_res.returncode == 0
        pulled_file = pull_ws / ".agents" / "bundles" / "knowledge" / "tenancy.md"
        assert pulled_file.is_file()
        assert "Tenant isolation." in pulled_file.read_text(encoding="utf-8")
    finally:
        server.shutdown()
        server.server_close()


def test_vertebra_static_embedder_sqlite_catalog_and_snapshot_storage(tmp_path: Path) -> None:
    """Verify Vertebra StaticEmbedder, SQLite backend, OKF v0.3 trust/authority, and ObjectStoreBackend snapshots."""
    ws = tmp_path / "vtb-ws"
    bundle = ws / ".agents" / "bundles"
    (bundle / "knowledge").mkdir(parents=True)
    (bundle / "specs" / "demo").mkdir(parents=True)
    (bundle / "index.md").write_text('---\nokf_version: "0.3"\nbundle: vtb\n---\n\n# VTB\n', encoding="utf-8")
    (bundle / "knowledge" / "cache.md").write_text(
        "---\n"
        "type: Concept\n"
        "title: Shared Vector Cache\n"
        "description: Seqlock vector arena.\n"
        "status: stable\n"
        "tags: [vector, cache]\n"
        "verified:\n"
        "  - by: human:cofin\n"
        "    at: '2026-12-08'\n"
        "---\n\n"
        "<!-- truth: start -->\n- Seqlock cache avoids duplicate embedding calls.\n<!-- truth: end -->\n",
        encoding="utf-8",
    )
    (bundle / "knowledge" / "legacy.md").write_text(
        "---\n"
        "type: Concept\n"
        "title: Deprecated Vector Cache\n"
        "description: Old seqlock vector arena.\n"
        "status: deprecated\n"
        "tags: scalar, ignored\n"
        "verified:\n"
        "  - by: human:cofin\n"
        "    at: '2026-01-01'\n"
        "---\n\n# Deprecated Vector Cache\n",
        encoding="utf-8",
    )
    (bundle / "specs" / "demo" / "spec.md").write_text(
        "---\n"
        "type: Spec\n"
        "title: Vector Cache Spec\n"
        "description: Seqlock vector arena spec.\n"
        "status: draft\n"
        "state: active\n"
        "verified:\n"
        "  - by: agent:flow-closeout\n"
        "    at: '2026-12-08'\n"
        "---\n\n# Vector Cache Spec\n",
        encoding="utf-8",
    )

    embedder = resolve_embedding_provider("static", dimensions=64)
    assert embedder.enabled is True
    assert embedder.dimensions == 64

    sqlite_db = tmp_path / "catalog.sqlite"
    service = CatalogService(db_path=sqlite_db, embedder=embedder)
    assert service.backend == "sqlite"

    stats = service.index_workspaces([ws])
    assert stats.backend == "sqlite"
    assert stats.entries_indexed == 3
    assert stats.embeddings_computed == 3

    hits = service.search("seqlock vector arena", mode="hybrid", scope="knowledge")
    assert len(hits) >= 1
    assert all(h.scope == "knowledge" for h in hits)
    cache_hit = next(h for h in hits if h.concept_id == "knowledge/cache")
    assert cache_hit.trust_tier == "human-reviewed"
    assert cache_hit.authority_rank == 1

    # OKF v0.3 current-only trust (§5.3) + §11.2 scalar tags treated as single tag, never comma-split
    legacy_detail = service.get_entry_detail(f"{cache_hit.workspace_id}:knowledge/legacy")
    assert legacy_detail is not None
    assert legacy_detail.entry.trust_tier == "unverified"
    assert legacy_detail.entry.tags == ("scalar, ignored",)

    # Snapshot export & import via local file URI + Vertebra ObjectStoreBackend("memory://")
    snap_file = tmp_path / "snapshots" / "catalog-backup.sqlite"
    exported = service.export_snapshot(snap_file)
    assert Path(exported).is_file()

    restored_db = tmp_path / "restored.sqlite"
    restored_service = CatalogService(db_path=restored_db, embedder=embedder)
    restored_service.import_snapshot(snap_file.as_uri())
    assert restored_service.get_status().entry_count == 3

    from vertebra.extensions.sqlspec.storage import ObjectStoreBackend

    mem_store = ObjectStoreBackend("memory://")
    try:
        service.export_snapshot("snapshots/catalog.sqlite", store=mem_store)
        mem_restored = CatalogService(db_path=tmp_path / "mem-restored.sqlite", embedder=embedder)
        mem_restored.import_snapshot("snapshots/catalog.sqlite", store=mem_store)
        assert mem_restored.get_status().entry_count == 3
    finally:
        mem_store.close()
