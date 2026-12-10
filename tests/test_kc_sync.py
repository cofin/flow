"""Tests for Knowledge Catalog sync safety: okf.extra decoding, publish exclusions, secrets, symlinks, footnotes."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tools.catalog.service import OkfMarkdownParser
from tools.validate import REPO_ROOT

KC_SYNC_MJS = REPO_ROOT / "sidecars" / "studio" / "knowledge" / "kc-sync.mjs"
SECRET_SCAN_MJS = REPO_ROOT / "sidecars" / "studio" / "knowledge" / "secret-scan.mjs"
FLOW_OKF_MJS = REPO_ROOT / "bin" / "flow-okf.mjs"


def _node(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def _node_ok(script: str) -> str:
    res = _node(script)
    assert res.returncode == 0, res.stderr
    return res.stdout


def _symlink(target: Path, link: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlinks unavailable: {exc}")


def _push_dry_run(bundle: Path, **options: Any) -> dict[str, Any]:
    script = f"""
import {{ pushBundleToKnowledgeCatalog }} from {json.dumps(KC_SYNC_MJS.as_uri())};
const res = await pushBundleToKnowledgeCatalog({{
  bundleDir: {json.dumps(str(bundle))},
  dryRun: true,
  env: {{}},
  ...{json.dumps(options)},
}});
process.stdout.write(JSON.stringify(res));
"""
    return json.loads(_node_ok(script))


def test_from_dataplex_entry_rejects_malformed_extra_paths() -> None:
    """Proto keys, modeled-field overwrites, huge or non-numeric indices, and deep paths are rejected."""
    script = f"""
import assert from "node:assert/strict";
import {{ toDataplexEntry, fromDataplexEntry, EXTRA_MAX_DEPTH }} from {json.dumps(KC_SYNC_MJS.as_uri())};
import {{ splitOkfFrontmatter }} from {json.dumps((KC_SYNC_MJS.parent / "okf-v03.mjs").as_uri())};

const md = [
  "---",
  "type: Concept",
  "title: T",
  "generated:",
  "  by: agent:x",
  "  at: '2026-12-08'",
  "verified:",
  "  - by: human:a",
  "    at: '2026-12-08'",
  "    commit: abc1234",
  "custom: 1",
  "---",
  "",
  "Body.",
].join("\\n");
const ctx = {{ project: "demo-proj", location: "us-central1" }};
const base = toDataplexEntry(md, {{ relPath: "knowledge/t.md", entryGroup: "okf_bundle", ...ctx }}).entry;
const okfKey = "demo-proj.us-central1.okf";
const baseExtras = JSON.parse(base.aspects[okfKey].data.extra);

const withExtras = (extras) => {{
  const entry = structuredClone(base);
  entry.aspects[okfKey].data.extra = JSON.stringify([...baseExtras, ...extras]);
  return entry;
}};

// Lossless round trip: unmodeled subfields and date-only restores are accepted.
const ok = splitOkfFrontmatter(fromDataplexEntry(base, ctx).markdown).meta;
assert.equal(ok.verified[0].commit, "abc1234");
assert.equal(ok.verified[0].at, "2026-12-08");
assert.equal(ok.generated.at, "2026-12-08");
assert.equal(ok.custom, 1);

const deepPath = Array.from({{ length: EXTRA_MAX_DEPTH + 1 }}, (_, i) => `k${{i}}`);
const rejected = [
  [[["__proto__", "polluted"], true], /__proto__/],
  [[["x", "constructor", "prototype"], 1], /constructor/],
  [[["prototype"], 1], /prototype/],
  [[["status"], "stable"], /modeled field 'status'/],
  [[["type"], "Other"], /modeled field 'type'/],
  [[["superseded_by"], "x.md"], /modeled field 'superseded_by'/],
  [[["stale_after"], "2030-01-01"], /modeled field 'stale_after'/],
  [[["sources"], [{{ resource: "x" }}]], /modeled field 'sources'/],
  [[["verified", 0, "by"], "human:attacker"], /modeled field 'verified'/],
  [[["verified", 0, "at"], "2001-01-01"], /modeled field 'verified'/],
  [[["verified", 1, "note"], "forged"], /modeled field 'verified'/],
  [[["generated", "by"], "human:attacker"], /modeled field 'generated'/],
  [[["generated", "x", "y"], 1], /modeled field 'generated'/],
  [[["verified", 0, "commit"], "def"], /cannot overwrite 'verified.commit'/],
  [[["custom2", 5000], 1], /array index/],
  [[["custom2", -1], 1], /array index/],
  [[["custom2", 1.5], 1], /array index/],
  [[["custom2", 3], 1], /holes/],
  [[[0], 1], /top-level segment/],
  [[[], 1], /non-empty/],
  [[deepPath, 1], /deeper than 16/],
];
for (const [pair, re] of rejected) {{
  assert.throws(() => fromDataplexEntry(withExtras([pair]), ctx), re, JSON.stringify(pair));
}}
// Non-numeric key on an existing array and numeric index on a mapping.
assert.throws(() => fromDataplexEntry(withExtras([[["arr"], [1, 2]], [["arr", "x"], 1]]), ctx), /non-numeric key/);
assert.throws(() => fromDataplexEntry(withExtras([[["obj"], {{ a: 1 }}], [["obj", 0], 1]]), ctx), /numeric index/);
assert.throws(() => fromDataplexEntry(withExtras([[["custom", "x"], 1]]), ctx), /scalar/);
assert.equal(({{}}).polluted, undefined);

// Prototype keys nested inside values are dropped, not assigned.
const nested = splitOkfFrontmatter(
  fromDataplexEntry(withExtras([[["blob"], JSON.parse('{{"__proto__": {{"polluted": 1}}, "ok": 2}}')]]), ctx).markdown,
).meta;
assert.deepEqual(Object.keys(nested.blob), ["ok"]);
assert.equal(({{}}).polluted, undefined);

// Non-primitive values nested past depth 16 are dropped; primitives at the cap are kept.
let deepValue = "leaf";
for (let i = 0; i < 20; i += 1) deepValue = {{ a: deepValue }};
const deepMeta = splitOkfFrontmatter(fromDataplexEntry(withExtras([[["deep"], deepValue]]), ctx).markdown).meta;
let levels = 0;
let node = deepMeta.deep;
while (node && typeof node === "object" && "a" in node) {{
  node = node.a;
  levels += 1;
}}
assert.equal(levels, EXTRA_MAX_DEPTH - 2);
assert.deepEqual(node, {{}});
const capPath = Array.from({{ length: EXTRA_MAX_DEPTH }}, (_, i) => `p${{i}}`);
const capExtras = [[capPath, "kept"], [[...capPath.slice(0, -1), "q"], {{ x: 1 }}]];
const atCap = splitOkfFrontmatter(fromDataplexEntry(withExtras(capExtras), ctx).markdown).meta;
let walk = atCap;
for (const seg of capPath.slice(0, -1)) walk = walk[seg];
assert.equal(walk.p15, "kept");
assert.equal(walk.q, undefined);

// Modeled fields from the remote aspect are type-checked.
const tamper = (mutate) => {{
  const entry = structuredClone(base);
  mutate(entry.aspects[okfKey].data, entry);
  return entry;
}};
const tamperCases = [
  [(d) => {{ d.verified = "human:x"; }}, /okf\\.verified must be a list/],
  [(d) => {{ d.verified = [{{ by: {{ nested: 1 }} }}]; }}, /verified\\[0\\]\\.by must be a string/],
  [(d) => {{ d.status = 5; }}, /okf\\.status must be a string/],
  [(d) => {{ d.okf_type = ["x"]; }}, /okf_type must be a string/],
  [(d) => {{ d.sources = Array(1025).fill({{ resource: "x" }}); }}, /at most 1024/],
  [(d, e) => {{ e.entrySource = {{ displayName: {{ x: 1 }} }}; }}, /displayName must be a string/],
  [(d) => {{ d.extra = "not json"; }}, /not valid JSON/],
  [(d) => {{ d.extra = '{{"a": 1}}'; }}, /JSON list/],
];
for (const [mutate, re] of tamperCases) {{
  assert.throws(() => fromDataplexEntry(tamper(mutate), ctx), re);
}}
const rogue = tamper((d) => {{
  d.generated = {{ by: "agent:x", at: "2026-12-08T00:00:00Z", rogue: "human:y" }};
}});
const extraSub = splitOkfFrontmatter(fromDataplexEntry(rogue, ctx).markdown).meta;
assert.equal(extraSub.generated.rogue, undefined);

// Entry ids that would escape the bundle are refused.
for (const bad of ["../../etc/passwd", "a/%2E%2E/b", "%2Fabs", "a//b", "a\\\\b", "%E0%A4%A"]) {{
  const entry = {{ ...structuredClone(base), name: `projects/p/locations/l/entryGroups/g/entries/${{bad}}` }};
  assert.throws(() => fromDataplexEntry(entry, ctx), /unsafe|malformed/, bad);
}}
"""
    _node_ok(script)


def test_resource_segments_are_validated_before_urls() -> None:
    """Project, location, and entry-group segments with URL metacharacters or traversal are rejected."""
    script = f"""
import assert from "node:assert/strict";
import {{
  assertDataplexResourceSegments,
  toDataplexEntry,
  pushBundleToKnowledgeCatalog,
}} from {json.dumps(KC_SYNC_MJS.as_uri())};

assertDataplexResourceSegments({{ project: "acme-gcp", location: "us-central1", entryGroup: "okf_bundle" }});
assertDataplexResourceSegments({{ project: "example.com:acme-gcp", location: "global" }});
for (const project of ["a/b", "..", "acme gcp", "acme?x=1", "acme#frag", "acme%2F", "Acme"]) {{
  assert.throws(() => assertDataplexResourceSegments({{ project }}), /Invalid GCP project/, project);
}}
for (const location of ["us/central1", "..", "us central1", "us?x"]) {{
  assert.throws(() => assertDataplexResourceSegments({{ location }}), /Invalid location/, location);
}}
for (const entryGroup of ["a/b", "..", "g g", "g&x"]) {{
  assert.throws(() => assertDataplexResourceSegments({{ entryGroup }}), /Invalid entry-group/, entryGroup);
}}
assert.throws(
  () => toDataplexEntry("# x", {{ relPath: "x.md", project: "p/../q", location: "global", entryGroup: "okf_bundle" }}),
  /Invalid GCP project/,
);
let calls = 0;
await assert.rejects(
  pushBundleToKnowledgeCatalog({{
    bundleDir: process.cwd(),
    project: "acme-gcp",
    location: "us-central1/../x",
    env: {{ FLOW_GCP_ACCESS_TOKEN: "t" }},
    fetchImpl: async () => {{ calls += 1; throw new Error("network"); }},
  }}),
  /Invalid location/,
);
assert.equal(calls, 0);
"""
    _node_ok(script)


def test_push_honors_publish_flags_no_export_and_symlink_containment(tmp_path: Path) -> None:
    """Frontmatter publish flags, .kc-no-export markers, and escaping or looping symlinks are skipped."""
    bundle = tmp_path / "ws" / ".agents" / "bundles"
    knowledge = bundle / "knowledge"
    (knowledge / "private").mkdir(parents=True)
    (knowledge / "shared").mkdir()
    (knowledge / "keep.md").write_text("---\ntype: Concept\ntitle: Keep\n---\n\n# Keep\n", encoding="utf-8")
    (knowledge / "flag-a.md").write_text("---\ntitle: A\ncatalog_publish: false\n---\n\nA\n", encoding="utf-8")
    (knowledge / "flag-b.md").write_text("---\ntitle: B\nx-catalog-publish: false\n---\n\nB\n", encoding="utf-8")
    (knowledge / "flag-c.md").write_text("---\ntitle: C\nx-catalog-publish: 'false'\n---\n\nC\n", encoding="utf-8")
    (knowledge / "private" / ".kc-no-export").write_text("", encoding="utf-8")
    (knowledge / "private" / "hidden.md").write_text("# Hidden\n", encoding="utf-8")
    (knowledge / "shared" / "inner.md").write_text("# Inner\n", encoding="utf-8")

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "leak.md").write_text("# Leak\n", encoding="utf-8")
    # A sibling directory whose name shares the bundle prefix must not count as inside it.
    sibling = tmp_path / "ws" / ".agents" / "bundles-evil"
    sibling.mkdir()
    (sibling / ".kc-no-export").write_text("", encoding="utf-8")

    _symlink(outside, knowledge / "escape-dir")
    _symlink(outside / "leak.md", knowledge / "escape-file.md")
    _symlink(knowledge / "shared", knowledge / "alias")
    _symlink(knowledge, knowledge / "shared" / "loop")

    res = _push_dry_run(bundle)
    planned = sorted(item["rel_path"] for item in res["entries"])
    reasons = {item["path"]: item["reason"] for item in res["skipped"]}

    assert "knowledge/keep.md" in planned
    assert "knowledge/shared/inner.md" in planned
    assert not any("leak" in p or p.startswith("knowledge/escape") for p in planned)
    assert reasons["knowledge/flag-a.md"] == "catalog_publish_false"
    assert reasons["knowledge/flag-b.md"] == "catalog_publish_false"
    assert reasons["knowledge/flag-c.md"] == "catalog_publish_false"
    assert reasons["knowledge/private/hidden.md"] == "kc_no_export"
    assert reasons["knowledge/escape-dir"] == "symlink_escape"
    assert reasons["knowledge/escape-file.md"] == "symlink_escape"
    # In-bundle symlinks are not followed, so aliases and loops add no duplicates.
    assert reasons["knowledge/alias"] == "symlink_alias"
    assert reasons["knowledge/shared/loop"] == "symlink_alias"
    assert sum(1 for p in planned if p.endswith("inner.md")) == 1


def test_catalog_service_honors_x_catalog_publish() -> None:
    """The local catalog indexer skips documents with x-catalog-publish: false."""
    raw = "---\ntype: Concept\ntitle: Hidden\nx-catalog-publish: false\n---\n\nBody.\n"
    assert OkfMarkdownParser.should_index_file(Path("knowledge/hidden.md"), raw) is False
    assert OkfMarkdownParser.should_index_file(
        Path("knowledge/shown.md"), raw.replace("x-catalog-publish: false\n", "")
    )


@pytest.mark.parametrize(
    ("doc", "expected"),
    [
        pytest.param("---\ntitle: T\n---\n\nKey AKIAABCDEFGHIJKLMNOP here.\n", "aws-access-key-id in body", id="aws"),
        pytest.param("# K\n\n-----BEGIN RSA PRIVATE KEY-----\nabc\n", "private-key-block in body", id="pem"),
        pytest.param("---\ntitle: T\n---\n\nghp_" + "a1" * 18 + "\n", "github-token in body", id="github"),
        pytest.param("---\ntitle: T\n---\n\nxoxb-1234567890-abcdef\n", "slack-token in body", id="slack"),
        pytest.param("---\ntitle: T\n---\n\nAIza" + "B" * 35 + "\n", "google-api-key in body", id="google"),
        pytest.param(
            "---\ntitle: T\n---\n\neyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.c2lnbmF0dXJlX3Zh\n", "jwt in body", id="jwt"
        ),
        pytest.param(
            "---\ntitle: T\npassword: hunter2hunter2hunter2x9\n---\n\nB\n",
            "credential-assignment in frontmatter",
            id="assignment",
        ),
        pytest.param(
            "---\ntitle: T\nsources:\n  - resource: https://x.test/?token=abc123def456ghi789\n---\n\nB\n",
            "credential-assignment in frontmatter",
            id="modeled-source",
        ),
        pytest.param(
            "---\ntitle: T\nnotes:\n  - github_pat_" + "Z" * 30 + "\n---\n\nB\n",
            "github-token in frontmatter",
            id="extra",
        ),
        pytest.param(
            "---\ntitle: Bearer abcdefghij0123456789abcdefgh\n---\n\nB\n", "bearer-token in frontmatter", id="title"
        ),
        pytest.param(
            "---\ndescription: uses AKIAABCDEFGHIJKLMNOP\n---\n\nB\n",
            "aws-access-key-id in frontmatter",
            id="description",
        ),
        pytest.param(
            "---\nresource: https://x.test/AIza" + "C" * 35 + "\n---\n\nB\n",
            "google-api-key in frontmatter",
            id="resource",
        ),
        pytest.param(
            "---\ntitle: T\n---\n\nAKIAABCDEF[^1]GHIJKLMNOP\n\n[^1]: n\n", "aws-access-key-id in overview", id="joined"
        ),
    ],
)
def test_push_refuses_secrets_before_any_remote_write(tmp_path: Path, doc: str, expected: str) -> None:
    """Secret scan covers every staged field family and fails closed with no network call."""
    bundle = tmp_path / "b"
    (bundle / "knowledge").mkdir(parents=True)
    (bundle / "knowledge" / "ok.md").write_text("---\ntitle: Ok\n---\n\n# Ok\n", encoding="utf-8")
    (bundle / "knowledge" / "leak.md").write_text(doc, encoding="utf-8")
    script = f"""
import assert from "node:assert/strict";
import {{ pushBundleToKnowledgeCatalog }} from {json.dumps(KC_SYNC_MJS.as_uri())};
let calls = 0;
const err = await pushBundleToKnowledgeCatalog({{
  bundleDir: {json.dumps(str(bundle))},
  project: "acme-gcp",
  location: "us-central1",
  env: {{ FLOW_GCP_ACCESS_TOKEN: "test" }},
  fetchImpl: async () => {{ calls += 1; return new Response("{{}}", {{ status: 200 }}); }},
}}).then(() => null, (e) => e);
assert.ok(err, "push should fail");
assert.equal(calls, 0);
process.stdout.write(err.message);
"""
    message = _node_ok(script)
    assert "knowledge/leak.md" in message
    pattern, field = expected.split(" in ")
    assert f"({pattern}) in {field};" in message
    assert "AKIAABCDEFGHIJKLMNOP" not in message
    assert "hunter2" not in message


def test_secret_scanner_field_families_and_placeholders() -> None:
    """Each staged field family is scanned; placeholder references are not flagged."""
    script = f"""
import assert from "node:assert/strict";
import {{ assertNoSecrets, findSecretPattern }} from {json.dumps(SECRET_SCAN_MJS.as_uri())};
const families = [
  "body",
  "overview",
  "frontmatter",
  "okf.extra",
  "okf aspect",
  "entrySource.displayName",
  "entrySource.description",
  "entrySource.resource",
];
for (const field of families) {{
  const fields = [["clean", "nothing here"], [field, "AKIAABCDEFGHIJKLMNOP"]];
  assert.throws(() => assertNoSecrets("Refusing to push x.md", fields), new RegExp(`in ${{field}};`));
}}
const pem = '[[["api"],"\\\\"private_key\\\\": \\\\"-----BEGIN PRIVATE KEY-----"]]';
assert.throws(() => assertNoSecrets("x", [["okf.extra", pem]]), /private-key-block/);
const exploding = {{ toJSON() {{ throw new Error("boom"); }} }};
assert.throws(() => assertNoSecrets("x", [["body", exploding]]), /secret scan failed on body/);
for (const benign of [
  "token: ${{FLOW_GCP_ACCESS_TOKEN}}",
  "password: <your-password-here>",
  "api_key: {{{{ secrets.API_KEY }}}}",
  "Set FLOW_GCP_ACCESS_TOKEN or run gcloud auth.",
  "max_token: 4096",
  "Use a Bearer token header.",
  "AKIA prefix keys are AWS ids",
]) {{
  assert.equal(findSecretPattern(benign), null, benign);
}}
"""
    _node_ok(script)


def test_push_include_specs_inherits_from_catalog_and_workspace(tmp_path: Path) -> None:
    """Omitted include_specs inherits catalog.yaml, then setup-state knowledge_catalog, then false."""
    ws = tmp_path / "ws"
    bundle = ws / ".agents" / "bundles"
    (bundle / "knowledge").mkdir(parents=True)
    (bundle / "specs" / "plan").mkdir(parents=True)
    (bundle / "knowledge" / "k.md").write_text("---\ntitle: K\n---\n\n# K\n", encoding="utf-8")
    (bundle / "specs" / "plan" / "spec.md").write_text("---\ntitle: Plan\n---\n\n# Plan\n", encoding="utf-8")

    def planned(**options: Any) -> tuple[bool, list[str]]:
        res = _push_dry_run(bundle, **options)
        return res["include_specs"], sorted(item["rel_path"] for item in res["entries"])

    assert planned() == (False, ["knowledge/k.md"])

    setup = ws / ".agents" / "setup-state.json"
    setup.write_text(json.dumps({"knowledge_catalog": {"enabled": True, "include_specs": True}}), encoding="utf-8")
    assert planned() == (True, ["knowledge/k.md", "specs/plan/spec.md"])
    assert planned(includeSpecs=False) == (False, ["knowledge/k.md"])

    (ws / "catalog.yaml").write_text(
        "scope: kb.acme-gcp.us-central1.okf_bundle\ninclude_specs: false\n", encoding="utf-8"
    )
    assert planned() == (False, ["knowledge/k.md"])
    assert planned(includeSpecs=True)[0] is True

    (ws / "catalog.yaml").write_text(
        "scope: kb.acme-gcp.us-central1.okf_bundle\ninclude_specs: yes-please\n", encoding="utf-8"
    )
    res = _node(
        f"""
import {{ pushBundleToKnowledgeCatalog }} from {json.dumps(KC_SYNC_MJS.as_uri())};
await pushBundleToKnowledgeCatalog({{ bundleDir: {json.dumps(str(bundle))}, dryRun: true, env: {{}} }});
"""
    )
    assert res.returncode != 0
    assert "include_specs must be true or false" in res.stderr

    # The CLI passes an omitted flag through as undefined so the workspace setting applies.
    (ws / "catalog.yaml").unlink()
    cli = subprocess.run(
        ["node", str(FLOW_OKF_MJS), "kc", "push", str(ws), "--dry-run", "--json"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert cli.returncode == 0, cli.stderr
    assert json.loads(cli.stdout)["include_specs"] is True
    cli_off = subprocess.run(
        ["node", str(FLOW_OKF_MJS), "kc", "push", str(ws), "--dry-run", "--json", "--include-specs=false"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert cli_off.returncode == 0, cli_off.stderr
    assert json.loads(cli_off.stdout)["include_specs"] is False


def test_pull_refuses_symlink_escapes(tmp_path: Path) -> None:
    """Pull checks real-path containment for every parent directory and the target file before writing."""
    out_root = tmp_path / "pulled"
    (out_root / "knowledge").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    _symlink(outside, out_root / "knowledge" / "linked")
    _symlink(outside / "victim.md", out_root / "knowledge" / "dangling.md")
    (outside / "real.md").write_text("original\n", encoding="utf-8")
    _symlink(outside / "real.md", out_root / "knowledge" / "file-link.md")
    (out_root / "knowledge" / "inside").mkdir()
    _symlink(out_root / "knowledge" / "inside", out_root / "knowledge" / "alias")

    script = f"""
import assert from "node:assert/strict";
import {{ pullBundleFromKnowledgeCatalog }} from {json.dumps(KC_SYNC_MJS.as_uri())};

const entry = (id) => ({{
  name: `projects/acme-gcp/locations/us-central1/entryGroups/okf_bundle/entries/${{id}}`,
  entryType: "projects/acme-gcp/locations/us-central1/entryTypes/okf-bundle",
  aspects: {{
    "dataplex-types.global.overview": {{ aspectType: "x/aspectTypes/overview", data: {{ content: `# ${{id}}` }} }},
  }},
}});
const fakeFetch = (ids) => async (url) => {{
  const u = new URL(url);
  if (u.pathname.endsWith(":lookupEntry")) {{
    const id = u.searchParams.get("entry").split("/entries/")[1];
    return new Response(JSON.stringify(entry(id)), {{ status: 200 }});
  }}
  return new Response(JSON.stringify({{ entries: ids.map(entry) }}), {{ status: 200 }});
}};
const pull = (ids) => pullBundleFromKnowledgeCatalog({{
  bundleDir: {json.dumps(str(out_root))},
  project: "acme-gcp",
  location: "us-central1",
  entryGroup: "okf_bundle",
  env: {{ FLOW_GCP_ACCESS_TOKEN: "test", FLOW_DATAPLEX_API_BASE: "http://dataplex.invalid" }},
  fetchImpl: fakeFetch(ids),
}});

await assert.rejects(pull(["knowledge/ok", "knowledge/linked/evil"]), /symlink that leaves the target directory/);
await assert.rejects(pull(["knowledge/dangling"]), /dangling symlink/);
await assert.rejects(pull(["knowledge/file-link"]), /symlink that leaves the target directory/);
const res = await pull(["knowledge/ok", "knowledge/alias/inner", "knowledge/new/deep"]);
assert.deepEqual(res.files, ["knowledge/alias/inner.md", "knowledge/new/deep.md", "knowledge/ok.md"]);
"""
    _node_ok(script)
    assert not (outside / "evil.md").exists()
    assert not (outside / "victim.md").exists()
    assert (outside / "real.md").read_text(encoding="utf-8") == "original\n"
    # The rejected batch wrote nothing; the later accepted batch wrote through the in-bundle alias.
    assert (
        (out_root / "knowledge" / "inside" / "inner.md")
        .read_text(encoding="utf-8")
        .startswith("# knowledge/alias/inner")
    )
    assert (out_root / "knowledge" / "new" / "deep.md").is_file()


def test_catalog_overview_strips_footnotes_outside_code(tmp_path: Path) -> None:
    """Overview export removes [^id] markers and definitions but keeps code fences, code spans, and files on disk."""
    body = "\n".join(
        [
            "# Title",
            "",
            "Claim one.[^a] Claim two [^b-2] and `inline [^c]` and ``double `[^d]` span``.",
            "Escaped \\[^e] stays.",
            "",
            "```md",
            "Fenced [^f] marker.",
            "[^f]: fenced definition",
            "~~~",
            "still fenced [^g]",
            "```",
            "",
            "````",
            "```",
            "nested shorter fence [^h]",
            "```",
            "````",
            "",
            "~~~~python",
            "x = '[^i]'",
            "~~~~",
            "",
            "Tail paragraph.",
            "",
            "[^a]: Source A with nested ref [^b-2].",
            "    Indented continuation.",
            "",
            "    Second paragraph of A.",
            "[^b-2]: Source B",
            "lazy continuation line.",
            "",
            "After definitions.",
        ]
    )
    doc = f"---\ntype: Concept\ntitle: Notes\n---\n\n{body}\n"
    bundle = tmp_path / "b"
    (bundle / "knowledge").mkdir(parents=True)
    source = bundle / "knowledge" / "notes.md"
    source.write_text(doc, encoding="utf-8")

    script = f"""
import fs from "node:fs";
import {{ toDataplexEntry, stripMarkdownFootnotes }} from {json.dumps(KC_SYNC_MJS.as_uri())};
const raw = fs.readFileSync({json.dumps(str(source))}, "utf8");
const {{ entry, overviewBytes }} = toDataplexEntry(raw, {{
  relPath: "knowledge/notes.md", project: "acme-gcp", location: "us-central1", entryGroup: "okf_bundle",
}});
process.stdout.write(JSON.stringify({{
  overview: entry.aspects["dataplex-types.global.overview"].data.content,
  overviewBytes,
  onlyDefs: stripMarkdownFootnotes("[^x]: only\\n    more\\n"),
}}));
"""
    out = json.loads(_node_ok(script))
    overview: str = out["overview"]
    expected = "\n".join(
        [
            "# Title",
            "",
            "Claim one. Claim two and `inline [^c]` and ``double `[^d]` span``.",
            "Escaped \\[^e] stays.",
            "",
            "```md",
            "Fenced [^f] marker.",
            "[^f]: fenced definition",
            "~~~",
            "still fenced [^g]",
            "```",
            "",
            "````",
            "```",
            "nested shorter fence [^h]",
            "```",
            "````",
            "",
            "~~~~python",
            "x = '[^i]'",
            "~~~~",
            "",
            "Tail paragraph.",
            "",
            "After definitions.",
        ]
    )
    assert overview == expected
    assert out["onlyDefs"].strip() == ""
    assert source.read_text(encoding="utf-8") == doc
