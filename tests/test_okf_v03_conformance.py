"""Tests for OKF v0.3 trust currency, symlink containment, fences, ContentHash, and `repo:` source URIs."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tools.validate import REPO_ROOT, _is_catalog_excluded, validate_okf_bundle
from workflows.flow_common import prefetch_seeds, source_ref_path

NODE_BIN = shutil.which("node")
OKF_URI = (REPO_ROOT / "sidecars" / "studio" / "knowledge" / "okf-v03.mjs").as_uri()
GRAPH_URI = (REPO_ROOT / "sidecars" / "studio" / "knowledge" / "bundle-graph.mjs").as_uri()
FLOW_OKF_MJS = REPO_ROOT / "bin" / "flow-okf.mjs"
FLOW_MJS = REPO_ROOT / "bin" / "flow.mjs"

pytestmark = pytest.mark.skipif(NODE_BIN is None, reason="node binary required")

# google/highwayhash highwayhash_test.cc kExpected128: key 0x0706..00, 0x0F0E..08, 0x1716..10, 0x1F1E..18 and
# input bytes 0, 1, ..., size-1 for size 0..64.
HIGHWAY_128_VECTORS = (
    ("0fed268f9d8ffec7", "33565e767f093e6f"), ("d6b0a8893681e7a8", "dc291df9eb9cdcb4"),
    ("3d15ad265a16da04", "78085638dc32e868"), ("0607621b295f0beb", "bfe69a0fd9cedd79"),
    ("26399eb46dace49e", "2e922ad039319208"), ("3250bdc386d12ed8", "193810906c63c23a"),
    ("6f476ab3cb896547", "7cde576f37ed1019"), ("2a401fca697171b4", "be1f03ff9f02796c"),
    ("a1e96d84280552e8", "695cf1c63bec0ac2"), ("142a2102f31e63b2", "1a85b98c5b5000cc"),
    ("51a1b70e26b6bc5b", "929e1f3b2da45559"), ("88990362059a415b", "bed21f22c47b7d13"),
    ("cd1f1f5f1caf9566", "a818ba8ce0f9c8d4"), ("a225564112fe6157", "b2e94c78b8ddb848"),
    ("bd492febd1cc0919", "cecd1dbc025641a2"), ("142237a52bc4af54", "e0796c0b6e26bcd7"),
    ("414460ffd5a401ad", "029ea3d5019f18c8"), ("c52a4b96c51c9962", "ecb878b1169b5ea0"),
    ("d940ca8f11fbeace", "f93a46d616f8d531"), ("8ac49d0ae5c0cbf5", "3ffdbf8df51d7c93"),
    ("ac6d279b852d00a8", "7dcd3a6ba5ebaa46"), ("f11621bd93f08a56", "3173c398163dd9d5"),
    ("0c4ce250f68cf89f", "b3123cda411898ed"), ("15ab97ed3d9a51ce", "7ce274479169080e"),
    ("cd001e198d4845b8", "d0d9d98bd8aa2d77"), ("34f3d617a0493d79", "7dd304f6397f7e16"),
    ("5cb56890a9f4c6b6", "130829166567304f"), ("30da6f8b245bd1c0", "6f828b7e3fd9748c"),
    ("e0580349204c12c0", "93f6da0cac5f441c"), ("f648731ba5073045", "5fb897114fb65976"),
    ("024f8354738a5206", "509a4918eb7e0991"), ("06e7b465e8a57c29", "52415e3a07f5d446"),
    ("1984df66c1434aaa", "16fc1958f9b3e4b9"), ("111678afe0c6c36c", "f958b59de5a2849d"),
    ("773fbc8440fb0490", "c96ed5d243658536"), ("91e3dc710bb6c941", "ea336a0bc1eeace9"),
    ("25cfe3815d7ad9d4", "f2e94f8c828fc59e"), ("b9fb38b83cc288f2", "7479c4c8f850ec04"),
    ("1d85d5c525982b8c", "6e26b1c16f48dbf4"), ("8a4e55bd6060bde7", "2134d599058b3fd0"),
    ("2a958ff994778f36", "e8052d1ae61d6423"), ("89233ae6be453233", "3acf9c87d7e8c0b9"),
    ("4458f5e27ea9c8d5", "418fb49bca2a5140"), ("090301837ed12a68", "1017f69633c861e6"),
    ("330dd84704d49590", "339df1ad3a4ba6e4"), ("569363a663f2c576", "363b3d95e3c95ef6"),
    ("acc8d08586b90737", "2ba0e8087d4e28e9"), ("39c27a27c86d9520", "8db620a45160932e"),
    ("8e6a4aeb671a072d", "6ed3561a10e47ee6"), ("0011d765b1bec74a", "d80e6e656ede842e"),
    ("2515d62b936ac64c", "ce088794d7088a7d"), ("91621552c16e23af", "264f0094eb23ccef"),
    ("1e21880d97263480", "d8654807d3a31086"), ("39d76aaf097f432d", "a517e1e09d074739"),
    ("0f17a4f337c65a14", "2f51215f69f976d4"), ("a0fb5cda12895e44", "568c3dc4d1f13cd1"),
    ("93c8fc00d89c46ce", "bad5da947e330e69"), ("817c07501d1a5694", "584d6ee72cbfac2b"),
    ("91d668af73f053bf", "f98e647683c1e0ed"), ("5281e1ef6b3ccf8b", "bc4cc3df166083d8"),
    ("aad61b6dbeaaeeb9", "ff969d000c16787b"), ("4325d84fc0475879", "14b919bd905f1c2d"),
    ("79a176d1aa6ba6d1", "f1f720c5a53a2b86"), ("74bd7018022f3ef0", "3aea94a8ad5f4bcb"),
    ("98bb1f7198d4c4f2", "e0bc0571de918fc8"),
)  # fmt: skip

CONCEPT = (
    "---\n"
    "type: Concept\n"
    "title: Auth Tokens\n"
    "description: Token lifetimes.\n"
    "tags: [auth, security]\n"
    "generated: { by: flow/0.38.0, at: 2026-08-11T10:00:00Z }\n"
    "verified:\n"
    "  - by: human:maintainer\n"
    "    at: 2026-08-11T12:00:00Z\n"
    "---\n\n"
    "# Auth Tokens\n\n"
    "Tokens expire after one hour.\n"
)

CONCEPT_REFORMATTED = (
    "---\r\n"
    "# reviewed layout\r\n"
    "description: 'Token lifetimes.'\r\n"
    "generated:\r\n"
    "  at: 2026-12-01T09:30:00Z\r\n"
    "  by: flow/0.39.0\r\n"
    "verified: { by: 'human:maintainer', at: '2026-08-11T12:00:00Z' }\r\n"
    "status: null\r\n"
    'title:   "Auth Tokens"\r\n'
    "tags:\r\n"
    "  - auth\r\n"
    "  - security\r\n"
    "type: Concept\r\n"
    "---\r\n"
    "# Auth Tokens\r\n\r\n"
    "Tokens expire after one hour.\r\n\r\n\r\n"
)


def _node(js: str, *, cwd: Path | None = None) -> Any:
    assert NODE_BIN is not None
    proc = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", js],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _okf_cli(*args: str) -> Any:
    assert NODE_BIN is not None
    proc = subprocess.run(
        [NODE_BIN, str(FLOW_OKF_MJS), *args, "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    return json.loads(proc.stdout)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    return path


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout.strip()


def _commit_all(root: Path, message: str) -> str:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)
    return _git(root, "rev-parse", "--short=7", "HEAD")


def _bundle_root(root: Path) -> Path:
    bundle = root / "bundle"
    _write(bundle / "index.md", '---\nokf_version: "0.3"\ntitle: Demo\ndescription: Demo bundle.\n---\n\n# Demo\n')
    return bundle


def test_highway_hash128_matches_reference_vectors() -> None:
    """HighwayHash-128 reproduces google/highwayhash's frozen 128-bit golden values for sizes 0..64."""
    js = (
        f"import {{ highwayHash128 }} from {json.dumps(OKF_URI)};"
        "const key = [0x0706050403020100n, 0x0F0E0D0C0B0A0908n, 0x1716151413121110n, 0x1F1E1D1C1B1A1918n];"
        "const out = [];"
        "for (let size = 0; size <= 64; size += 1) {"
        "  const data = Uint8Array.from({ length: size }, (_, i) => i);"
        "  out.push(highwayHash128(data, key).map((w) => w.toString(16).padStart(16, '0')));"
        "}"
        "process.stdout.write(JSON.stringify(out) + '\\n');"
    )
    assert [tuple(pair) for pair in _node(js)] == list(HIGHWAY_128_VECTORS)


def test_content_hash_ignores_layout_and_generated_but_tracks_facts(tmp_path: Path) -> None:
    """ContentHash is stable across YAML layout, quoting, key order, CRLF, and generated; facts change it."""
    variants = {
        "base": CONCEPT,
        "reformatted": CONCEPT_REFORMATTED,
        "title": CONCEPT.replace("title: Auth Tokens", "title: Auth Token Lifetimes"),
        "body": CONCEPT.replace("one hour", "two hours"),
        "tags": CONCEPT.replace("[auth, security]", "[auth]"),
        "quoted_number": CONCEPT.replace("tags: [auth, security]\n", "tags: [auth, security]\nx-rank: 1\n"),
        "string_number": CONCEPT.replace("tags: [auth, security]\n", 'tags: [auth, security]\nx-rank: "1"\n'),
    }
    js = (
        f"import {{ computeConceptContentHash }} from {json.dumps(OKF_URI)};"
        f"const variants = {json.dumps(variants)};"
        "const out = Object.fromEntries(Object.entries(variants).map(([k, v]) => [k, computeConceptContentHash(v)]));"
        "process.stdout.write(JSON.stringify(out) + '\\n');"
    )
    hashes = _node(js)
    assert all(len(h) == 32 and int(h, 16) >= 0 for h in hashes.values())
    assert hashes["reformatted"] == hashes["base"]
    for key in ("title", "body", "tags", "quoted_number"):
        assert hashes[key] != hashes["base"], key
    assert hashes["quoted_number"] != hashes["string_number"]

    first = _bundle_root(tmp_path / "a")
    second = _bundle_root(tmp_path / "b")
    _write(first / "knowledge" / "auth.md", CONCEPT)
    _write(second / "knowledge" / "auth.md", CONCEPT_REFORMATTED)
    edited = _bundle_root(tmp_path / "c")
    _write(edited / "knowledge" / "auth.md", variants["body"])
    js_bundle = (
        f"import {{ computeBundleContentHash, migrateOkfBundle }} from {json.dumps(OKF_URI)};"
        f"const dirs = {json.dumps([str(first), str(second), str(edited)])};"
        "const out = dirs.map((d) => computeBundleContentHash(d));"
        "migrateOkfBundle(dirs[1], { now: '2026-12-10T00:00:00Z' });"
        "out.push(computeBundleContentHash(dirs[1]));"
        "process.stdout.write(JSON.stringify(out) + '\\n');"
    )
    first_hash, second_hash, edited_hash, migrated_hash = _node(js_bundle)
    assert first_hash == second_hash == migrated_hash
    assert edited_hash != first_hash
    assert "content_hash" not in (second / "knowledge" / "auth.md").read_text(encoding="utf-8")


def test_preflight_plan_anchors_use_content_hash_for_markdown(tmp_path: Path) -> None:
    """PLAN_ANCHORS_STALE skips Markdown whose ContentHash is unchanged and flags factual edits."""
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "dev@example.com")
    _git(tmp_path, "config", "user.name", "Dev User")
    _git(tmp_path, "config", "commit.gpgsign", "false")
    _write(tmp_path / ".agents" / "setup-state.json", json.dumps({"bundle_root": ".agents/bundles"}))
    bundle = tmp_path / ".agents" / "bundles"
    _write(bundle / "index.md", '---\nokf_version: "0.3"\n---\n\n# Root\n')
    _write(tmp_path / "docs" / "auth.md", CONCEPT)
    _write(
        tmp_path / "src" / "core.py", "def run():\n    return 1\n\n\nclass Pool:\n    def reset(self):\n        pass\n"
    )
    plan = _commit_all(tmp_path, "docs: auth")
    _write(
        bundle / "specs" / "anchors" / "spec.md",
        "---\ntype: Spec\nflow_id: anchors\ntitle: Anchors\nstate: planned\nhas_chapters: false\n"
        f"plan_commit: {plan}\n---\n\n# Anchors\n\n## 5. Implementation Plan\n\n"
        "- [ ] t01 — Build (tasks/t01-build.md)\n",
    )
    reads = [
        "repo:docs/auth.md",
        "repo:src/core.py::run",
        "repo:src/core.py:1-2",
        "repo:src/core.py::Vanished",
        "repo:src/core.py::Pool::reset",
        "repo:src/core.py::Pool.gone",
        "repo:src/gone.py",
        "127.0.0.1:8080",
        "localhost:3000",
        "[::1]:9000/health",
    ]
    read_lines = "".join(f'  - "{r}"\n' for r in reads)
    _write(
        bundle / "specs" / "anchors" / "tasks" / "t01-build.md",
        "---\ntype: Task\nid: anchors:t01\ntitle: Build\nstate: pending\nworksheet_format: compact\n"
        f"verification_strategy: unit\nread_set:\n{read_lines}files: [src/new_mod.py]\ntests: []\n---\n\n"
        "## Objective & Scope Boundary\nBuild.\n## Bounded Read Manifest\nSee read_set.\n"
        "## Contracts & Edge Cases\nNone.\n## Test Matrix\nNone.\n## Verification\n`pytest -q`\n"
        "## Acceptance Criteria\nPasses.\n",
    )

    def preflight() -> list[dict[str, Any]]:
        assert NODE_BIN is not None
        proc = subprocess.run(
            [NODE_BIN, str(FLOW_MJS), "spec", "preflight", "anchors", "--root", str(tmp_path), "--json"],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        findings: list[dict[str, Any]] = json.loads(proc.stdout)["findings"]
        return findings

    findings = preflight()
    missing = [f["message"] for f in findings if f["code"] == "TARGET_PATH_MISSING"]
    assert len(missing) == 1 and "'src/gone.py'" in missing[0]
    symbols = [f["message"] for f in findings if f["code"] == "TARGET_SYMBOL_MISSING"]
    assert symbols == [
        "Symbol 'Vanished' is not defined in 'src/core.py'.",
        "Symbol 'Pool.gone' is not defined in 'src/core.py'.",
    ]
    assert not any(f["code"] == "PLAN_ANCHORS_STALE" for f in findings)

    _write(tmp_path / "docs" / "auth.md", CONCEPT_REFORMATTED)
    _commit_all(tmp_path, "docs: reformat and regenerate")
    assert not any(f["code"] == "PLAN_ANCHORS_STALE" for f in preflight())

    _write(tmp_path / "docs" / "auth.md", CONCEPT.replace("one hour", "two hours"))
    _commit_all(tmp_path, "docs: change lifetime")
    assert any(f["code"] == "PLAN_ANCHORS_STALE" and "docs/auth.md" in f["message"] for f in preflight())


def test_malformed_generated_at_is_unverified_and_trust_parity(tmp_path: Path) -> None:
    """Unparseable generated.at drops trust to unverified; flow okf validate and validate.py agree on I204/W127."""
    bundle = _bundle_root(tmp_path)
    _write(
        bundle / "knowledge" / "malformed.md",
        "---\ntype: Concept\ntitle: Malformed\ndescription: Bad stamp.\n"
        "generated: { by: flow/0.38.0, at: not-a-date }\n"
        "verified:\n  - by: human:maintainer\n    at: 2026-08-11T12:00:00Z\n---\n\n# Malformed\n",
    )
    _write(
        bundle / "knowledge" / "older.md",
        "---\ntype: Concept\ntitle: Older\ndescription: Re-generated.\n"
        "generated: { by: flow/0.38.0, at: 2026-09-01T00:00:00Z }\n"
        "verified:\n  - by: agent:checker\n    at: 2026-08-11T12:00:00Z\n---\n\n# Older\n",
    )
    _write(
        bundle / "knowledge" / "current.md",
        "---\ntype: Concept\ntitle: Current\ndescription: Fresh.\n"
        "generated: { by: flow/0.38.0, at: 2026-08-01T00:00:00Z }\n"
        "verified:\n  - by: human:maintainer\n    at: 2026-08-11T12:00:00Z\n---\n\n# Current\n",
    )
    _write(
        bundle / "specs" / "demo" / "notes.md",
        "---\ntype: Concept\ntitle: Open Notes\ndescription: In flight.\nstate: in_progress\n"
        "verified:\n  - by: human:maintainer\n    at: 2026-08-11T12:00:00Z\n---\n\n# Open Notes\n",
    )

    js = (
        f"import {{ evaluateTrust }} from {json.dumps(OKF_URI)};"
        "const meta = { generated: { by: 'flow/1', at: 'not-a-date' },"
        " verified: [{ by: 'human:x', at: '2026-08-11T12:00:00Z' }] };"
        "process.stdout.write(JSON.stringify(evaluateTrust(meta, { relToBundle: 'knowledge/a.md' })) + '\\n');"
    )
    trust = _node(js)
    assert trust["trust_tier"] == "unverified"
    assert trust["verified_before_change"] is True

    report = _okf_cli("validate", str(bundle))
    node_codes = {(f["path"], f["code"]) for f in report["findings"] if f["code"] in {"I204", "W127"}}
    assert node_codes == {
        ("knowledge/malformed.md", "I204"),
        ("knowledge/older.md", "I204"),
        ("specs/demo/notes.md", "W127"),
    }

    warnings: list[str] = []
    validate_okf_bundle(bundle, warnings_out=warnings)
    py_codes = {(w.split(": ", 1)[0], code) for w in warnings for code in ("I204", "W127") if f": {code} " in w}
    assert py_codes == node_codes


def test_symlinks_stay_inside_the_canonical_bundle_root(tmp_path: Path) -> None:
    """resolveOkfPath rejects symlinks leaving the bundle; the walk survives loops and symlinked roots."""
    bundle = _bundle_root(tmp_path)
    outside = _write(tmp_path / "outside" / "secret.md", "---\ntype: Concept\ntitle: Secret\n---\n\n# Secret\n")
    concept = _write(
        bundle / "knowledge" / "auth.md",
        "---\ntype: Concept\ntitle: Auth\ndescription: Auth.\n---\n\n# Auth\n\nSee [secret](escape.md).\n",
    )
    (bundle / "knowledge" / "escape.md").symlink_to(outside)
    (bundle / "knowledge" / "loop").symlink_to(bundle, target_is_directory=True)
    linked_root = tmp_path / "linked-bundle"
    linked_root.symlink_to(bundle, target_is_directory=True)

    js = (
        f"import {{ resolveOkfPath, validateOkfBundle }} from {json.dumps(OKF_URI)};"
        f"const bundle = {json.dumps(str(bundle))};"
        f"const concept = {json.dumps(str(concept))};"
        "const escape = resolveOkfPath(bundle, concept, 'escape.md');"
        "const direct = validateOkfBundle(bundle);"
        f"const linked = validateOkfBundle({json.dumps(str(linked_root))});"
        "process.stdout.write(JSON.stringify({ escape, direct, linked }) + '\\n');"
    )
    out = _node(js)
    assert out["escape"]["kind"] == "missing"
    assert out["direct"]["files_checked"] == 2
    assert out["linked"]["files_checked"] == 2
    assert any(f["code"] == "W115" and f["path"] == "knowledge/auth.md" for f in out["direct"]["findings"])


def test_nested_shorter_fence_does_not_close_longer_fence(tmp_path: Path) -> None:
    """A nested ``` inside a ```` block stays code for footnotes, links, and Computation fence counts."""
    bundle = _bundle_root(tmp_path)
    nested = "````markdown\n```python\nx = 1  # [^ghost] [dead](missing.md)\n```\n````\n"
    _write(
        bundle / "knowledge" / "fences.md",
        "---\ntype: Concept\ntitle: Fences\ndescription: Nested fences.\n"
        "sources:\n  - id: real\n    resource: https://example.com/spec\n---\n\n"
        f"# Fences\n\n{nested}\nA fact.[^real]\n",
    )
    _write(
        bundle / "computations" / "margin.md",
        "---\ntype: Attested Computation\ntitle: Margin\ndescription: Margin.\nruntime: python\n"
        "attester: { resource: https://example.com/attester }\n---\n\n"
        f"# Margin\n\n## Computation\n\n{nested}\n## Notes\n\nDone.\n",
    )
    report = _okf_cli("validate", str(bundle))
    codes = {(f["path"], f["code"]) for f in report["findings"]}
    assert not {c for c in codes if c[1] in {"W108", "W115", "W126", "W112"}}

    warnings: list[str] = []
    validate_okf_bundle(bundle, warnings_out=warnings)
    assert not any("W108" in w for w in warnings)


def test_validate_py_accepts_inline_footnotes_publish_flags_and_repo_sources(tmp_path: Path) -> None:
    """validate.py takes inline [^id] refs without definitions, both publish flags, and repo: sources."""
    project = tmp_path / "project"
    _write(project / "src" / "a.py", "class Foo:\n    pass\n")
    bundle = _bundle_root(project)
    _write(project / "bundle" / "knowledge" / "notes" / "local.md", "# Local\n")
    concept = _write(
        bundle / "knowledge" / "facts.md",
        "---\ntype: Concept\ntitle: Facts\ndescription: Facts.\n"
        "sources:\n"
        "  - id: code\n    resource: repo:src/a.py::Foo\n"
        "  - id: lines\n    resource: repo:./src/a.py:1-2\n"
        "  - id: local\n    resource: notes/local.md\n"
        "  - id: web\n    resource: https://example.com/doc\n"
        "---\n\n# Facts\n\nFoo exists.[^code] It is documented.[^web] Unknown.[^zz]\n",
    )

    warnings: list[str] = []
    errors = validate_okf_bundle(bundle, project_root=project, warnings_out=warnings)
    assert not [e for e in errors if "knowledge/facts.md" in e], errors
    w108 = [w for w in warnings if "W108" in w]
    assert w108 == ["knowledge/facts.md: W108 footnote [^zz] has no sources entry with that id"]

    concept.write_text(
        concept.read_text(encoding="utf-8").replace("repo:src/a.py::Foo", "repo:src/missing.py::Foo"),
        encoding="utf-8",
    )
    errors = validate_okf_bundle(bundle, project_root=project)
    assert any("cited source path 'src/missing.py' does not exist" in e for e in errors)

    md = bundle / "knowledge" / "facts.md"
    for fm, excluded in (
        ({"x-catalog-publish": False}, True),
        ({"catalog_publish": False}, True),
        ({"x-catalog-publish": "false"}, True),
        ({"x-catalog-publish": True}, False),
        ({}, False),
    ):
        assert _is_catalog_excluded(md, bundle, project, fm, []) is excluded, fm


def test_bundle_graph_resolves_repo_sources_against_workspace(tmp_path: Path) -> None:
    """BundleGraphLinter reports repo: sources that are missing, escape the workspace, or lack the symbol."""
    _write(tmp_path / "src" / "a.py", "def run():\n    return 1\n")
    bundle = tmp_path / ".agents" / "bundles"
    _write(
        bundle / "knowledge" / "runner.md",
        "---\ntype: Concept\ntitle: Runner\ndescription: Runner.\nresource: repo:src/a.py:1-2\n"
        "sources:\n"
        "  - id: ok\n    resource: repo:src/a.py::run\n"
        "  - id: gone\n    resource: repo:src/gone.py\n"
        "  - id: sym\n    resource: repo:src/a.py::Vanished\n"
        "  - id: esc\n    resource: repo:../../etc/passwd\n"
        "  - id: web\n    resource: https://example.com\n"
        "---\n\n# Runner\n",
    )
    js = (
        f"import {{ BundleGraph, BundleGraphLinter }} from {json.dumps(GRAPH_URI)};"
        f"const g = BundleGraph.load({json.dumps(str(bundle))}, {{ workspaceRoot: {json.dumps(str(tmp_path))} }});"
        "process.stdout.write(JSON.stringify(BundleGraphLinter.lint(g).missing_sources) + '\\n');"
    )
    missing = {(m["resource"], m["reason"]) for m in _node(js)}
    assert missing == {
        ("repo:src/gone.py", "missing_file"),
        ("repo:src/a.py::Vanished", "missing_symbol"),
        ("repo:../../etc/passwd", "outside_workspace"),
    }


def test_bundle_graph_checks_every_symbol_segment(tmp_path: Path) -> None:
    """`Type::method` equals `Type.method`, and the last segment must occur as a definition."""
    _write(
        tmp_path / "src" / "session" / "connection.rs",
        "pub struct Connection {}\n\nimpl Connection {\n    pub async fn reset_for_pool_return(&mut self) {}\n}\n",
    )
    _write(
        tmp_path / "src" / "a.py", "class Runner:\n    # mentioned only in prose\n    def run(self):\n        pass\n"
    )
    rs = "repo:src/session/connection.rs::Connection"
    refs = {
        f"{rs}::reset_for_pool_return": None,
        f"{rs}.reset_for_pool_return": None,
        rs: None,
        f"{rs}::anything": "missing_symbol",
        f"{rs}.anything": "missing_symbol",
        "repo:src/a.py::Runner.run": None,
        "repo:src/a.py::Runner.mentioned": "missing_symbol",
    }
    bundle = tmp_path / ".agents" / "bundles"
    sources = "".join(f"  - id: s{i}\n    resource: {ref}\n" for i, ref in enumerate(refs))
    _write(
        bundle / "knowledge" / "session.md",
        f"---\ntype: Concept\ntitle: Session\ndescription: Session.\nsources:\n{sources}---\n\n# Session\n",
    )
    js = (
        f"import {{ BundleGraph }} from {json.dumps(GRAPH_URI)};"
        f"const g = BundleGraph.load({json.dumps(str(bundle))});"
        "process.stdout.write(JSON.stringify(g.notes[0].repoSources) + '\\n');"
    )
    assert {r["resource"]: r["problem"] for r in _node(js)} == refs


@pytest.mark.parametrize(
    ("file", "text", "symbol", "defined"),
    [
        ("src/conn.rs", "impl Connection {\n    pub fn reset(&mut self) {}\n}\n", "Connection::reset", True),
        ("src/conn.rs", "impl Connection {}\n", "Connection::anything", False),
        ("src/a.py", "class Runner:\n    # mentioned\n    def run(self):\n        pass\n", "Runner.run", True),
        ("src/a.py", "class Runner:\n    # mentioned\n    def run(self):\n        pass\n", "Runner.mentioned", False),
        ("lib/foo.rb", "class Foo\n  def self.bar\n  end\nend\n", "Foo.bar", True),
        ("src/conf.js", 'export const Conf = {\n  "test": 1,\n};\n', "Conf.test", True),
        ("package.json", '{"scripts": {"test": "pytest"}}\n', "scripts.test", True),
        ("package.json", '{"scripts": {"lint": "ruff"}}\n', "scripts.test", False),
        ("pyproject.toml", "[tool.ruff]\nline-length = 120\n", "tool.ruff", True),
        ("pyproject.toml", "[tool.pytest.ini_options]\naddopts = '-q'\n", "tool.pytest.ini_options", True),
        ("docs/guide.md", "# Guide\n\n## Setup 1.2\n", "Setup 1.2", True),
    ],
)
def test_repo_symbol_defined_by_file_kind(file: str, text: str, symbol: str, defined: bool) -> None:
    """Source files need a definition of the last segment; data and doc files need only the segments."""
    js = (
        f"import {{ repoSymbolDefined }} from {json.dumps(OKF_URI)};"
        f"const ok = repoSymbolDefined({json.dumps(text)}, {json.dumps(symbol)}, {json.dumps(file)});"
        "process.stdout.write(JSON.stringify(ok) + '\\n');"
    )
    assert _node(js) is defined


def test_studio_catalog_indexes_underscore_root_and_checks_repo_sources(tmp_path: Path) -> None:
    """The Studio catalog finds `_agents/bundles` and reports missing `repo:` sources as drift."""
    _write(tmp_path / "src" / "a.py", "def run():\n    return 1\n")
    bundle = tmp_path / "_agents" / "bundles"
    _write(
        bundle / "knowledge" / "runner.md",
        "---\ntype: Concept\ntitle: Runner\ndescription: Runner.\n"
        "sources:\n"
        "  - id: ok\n    resource: repo:src/a.py::run\n"
        "  - id: gone\n    resource: repo:src/gone.py:1-3\n"
        "---\n\n# Runner\n",
    )
    catalog_uri = (REPO_ROOT / "sidecars" / "studio" / "knowledge" / "catalog.mjs").as_uri()
    js = (
        f"import {{ findWorkspaceBundleRoot }} from {json.dumps(OKF_URI)};"
        f"import {{ NodeBm25FallbackCatalog }} from {json.dumps(catalog_uri)};"
        "const cat = new NodeBm25FallbackCatalog();"
        f"cat.indexWorkspaces([{json.dumps(str(tmp_path))}]);"
        f"const root = findWorkspaceBundleRoot({json.dumps(str(tmp_path))});"
        "process.stdout.write(JSON.stringify({ root, drift: cat.drift() }) + '\\n');"
    )
    out = _node(js)
    assert out["root"] == str(bundle)
    missing = [m["target"] for m in out["drift"]["missing_sources"]]
    assert missing == ["repo:src/gone.py:1-3"]


def test_flow_common_source_ref_path_and_prefetch(tmp_path: Path) -> None:
    """flow_common strips repo:, ::Symbol, :start-end, #anchor, and ./ before touching the workspace."""
    assert source_ref_path("repo:src/a.py::Foo.bar") == "src/a.py"
    assert source_ref_path("repo:./src/a.py:10-20") == "src/a.py"
    assert source_ref_path("docs/guide.md#setup") == "docs/guide.md"
    assert source_ref_path("./.agents/bundles/index.md") == ".agents/bundles/index.md"

    _write(tmp_path / "src" / "a.py", "class Foo:\n    pass\n")
    calls: list[str] = []

    def call_tool(name: str, args: dict[str, Any]) -> str:
        calls.append(str(args["Path"]))
        return "class Foo:\n"

    seeds = prefetch_seeds(["repo:src/a.py::Foo", "repo:src/gone.py"], call_tool, workspace=tmp_path)
    assert [s["path"] for s in seeds] == ["repo:src/a.py::Foo"]
    assert calls == [str((tmp_path / "src" / "a.py").resolve())]


def test_flow_okf_targets_dot_underscore_and_configured_bundle_roots(tmp_path: Path) -> None:
    """flow-okf resolves a configured bundle_root, then .agents/bundles, then _agents/bundles."""
    dot = tmp_path / "dot"
    (dot / ".agents" / "bundles").mkdir(parents=True)
    under = tmp_path / "under"
    _write(under / "_agents" / "bundles" / "index.md", '---\nokf_version: "0.3"\ntitle: Under\n---\n\n# Under\n')
    configured = tmp_path / "configured"
    (configured / ".agents" / "bundles").mkdir(parents=True)
    (configured / "docs" / "kb").mkdir(parents=True)
    _write(configured / ".agents" / "setup-state.json", json.dumps({"bundle_root": "docs/kb"}))
    plain = tmp_path / "plain"
    plain.mkdir()

    flow_okf_uri = FLOW_OKF_MJS.as_uri()
    roots = [str(dot), str(under), str(configured), str(plain)]
    js = (
        f"import {{ resolveTargetBundleDir }} from {json.dumps(flow_okf_uri)};"
        f"process.stdout.write(JSON.stringify({json.dumps(roots)}.map((r) => resolveTargetBundleDir(r))) + '\\n');"
    )
    resolved = [os.path.realpath(p) for p in _node(js)]
    assert resolved == [
        os.path.realpath(dot / ".agents" / "bundles"),
        os.path.realpath(under / "_agents" / "bundles"),
        os.path.realpath(configured / "docs" / "kb"),
        os.path.realpath(plain),
    ]

    report = _okf_cli("validate", str(under))
    assert report["bundle"] == os.path.realpath(under / "_agents" / "bundles")
    assert report["errors"] == 0
