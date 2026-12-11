---
name: okf
description: "Use when creating, editing, validating, or structuring Open Knowledge Format (OKF v0.3) bundle files (.agents/bundles/), YAML frontmatter, Attested Computations, provenance footnotes, or catalog bundle trees. Don't use for drafting user READMEs or PR bodies (use flow-docs) or managing plugin manifests (use multi-harness-plugins)."
---

# Open Knowledge Format (OKF v0.3)

Author, validate, scan, migrate, and synchronize Open Knowledge Format (`OKF v0.3`) knowledge bundles (`.agents/bundles/`) compatible with local agent workflows and Google Cloud Knowledge Catalog (`okf-bundle` EntryType + `okf` AspectType).

## Materialization Contract

<!-- okf-materialization-contract: start -->
```yaml
okf_version: "0.3"
default_scaffold:
  - bundles/index.md
  - bundles/log.md
  - bundles/product/index.md
  - bundles/product/product.md
  - bundles/product/product-guidelines.md
  - bundles/product/tech-stack.md
  - bundles/knowledge/index.md
  - bundles/knowledge/workflow.md
provenance_contract:
  required_for: [architecture, data-model, domain, pattern, standard, testing, gotcha, research]
  sources_schema:
    - id: string
      resource: string
      title: string
  inline_citations: markdown_footnotes_matching_source_id
trust_and_generation:
  generated: { by: "<producer>/<version>", at: "YYYY-MM-DDTHH:MM:SSZ" }
  verified:
    - by: "<actor>"
      at: "YYYY-MM-DDTHH:MM:SSZ"
      commit: "<git_sha_optional>"
truth_block:
  markers: ["<!-- truth: start -->", "<!-- truth: end -->"]
  max_lines: 40
archive:
  resident_spec_directories: forbidden
  effect: knowledge_synthesis_log_prepend_and_completed_spec_removal
```
<!-- okf-materialization-contract: end -->

## Hierarchical Bundle Layout (`.agents/bundles/`)

```text
.agents/bundles/
├── index.md                        # Root bundle manifest (okf_version: "0.3", title, description, optional license)
├── log.md                          # Lifecycle audit log (newest ## YYYY-MM-DD date first; zero frontmatter)
├── product/                        # Curated product vision, tenets, and tech stack (Authority Rank 1)
│   ├── index.md
│   ├── product.md
│   ├── product-guidelines.md
│   └── tech-stack.md
├── knowledge/                      # Curated OKF v0.3 knowledge base (Authority Rank 1)
│   ├── index.md
│   ├── workflow.md                 # Canonical build, lint, typecheck, test, and release checks
│   ├── architecture/<area>.md      # Subsystem boundaries, dataflow, concurrency, IPC/RPC contracts
│   ├── patterns/<topic>.md         # Language/framework idioms, class layout, serialization conventions
│   ├── domains/<domain>.md         # Domain vocabulary, invariants, adapters, and business rules
│   ├── testing/<topic>.md          # Test cases, fixture patterns, and test boundary rules
│   ├── gotchas/<area>.md           # Non-obvious footguns, runtime traps, platform quirks
│   └── decisions/adr-NNN-<slug>.md # Architectural Decision Records (context, decision, rejected alternatives)
├── research/                       # Project-wide promoted primary-source research notes
│   ├── index.md
│   └── <topic>_<YYYYMMDD>.md
└── specs/                          # Active Flow Specifications & Chaptered Roadmaps
    ├── index.md                    # Frontmatter-free directory catalog
    └── <flow_id>/
        ├── spec.md                 # Root Full-Plan Roadmap OR Single-Chapter Spec (type: Spec)
        ├── learnings.md            # Implementation discoveries awaiting promotion to knowledge/
        ├── research/<topic>.md     # Spec-scoped primary-source research (type: Research)
        ├── tasks/<id>-<slug>.md    # Single-chapter task worksheets (1..N tasks; type: Task)
        └── chapters/               # Multi-chapter decomposition (2..N chapters, zero upper cap)
            ├── index.md            # Frontmatter-free chapter catalog
            └── ch01-<slug>/
                ├── spec.md         # Chapter specification (type: Spec)
                └── tasks/<id>-<slug>.md # Chapter task worksheets (1..N tasks; type: Task)
```

## Concept Frontmatter & Provenance Schema (`OKF v0.3` + Knowledge Catalog)

Every non-reserved `.md` file (`index.md` and `log.md` are reserved) begins with YAML 1.2 Core Schema frontmatter (unique keys required):

```yaml
---
type: Pattern                       # Required: non-empty concept type (Pattern, Architecture, Domain, Guide, Decision, Research, Spec, Task, Attested Computation, etc.)
title: Centralized JSON Serialization
description: Route all JSON encoding and decoding through msgspec serializer helpers.
status: stable                      # Document lifecycle only: draft | stable | deprecated (absent defaults to stable)
superseded_by: /knowledge/patterns/serialization-v2.md # Optional path/URI when status: deprecated
stale_after: 2027-01-01T00:00:00Z   # RFC 3339 date-time with offset (or YYYY-MM-DD = 00:00:00Z)
tags: [serialization, msgspec, json]
generated:
  by: flow/<version>
  at: 2026-11-01T00:00:00Z
verified:
  - by: agent:flow-learn
    at: 2026-11-01T00:05:00Z
sources:
  - id: serializer-mod
    resource: repo:src/core/serialization.py::encode_json
    title: Canonical msgspec JSON serializer module
---
```

### Spec vs. Curated Knowledge Trust & Authority Separation

- **Current-Only Trust Levels (§5.3)**: A `verified` event (list or bare `{ by, at }` mapping) counts only when `verified[].at >= generated.at` (or `generated` is absent). Older verifications remain as history (`I204`) while the concept reads as `unverified`. Current verifications yield `human-reviewed` (`human:<id>`) or `machine-confirmed` (any other actor). An unparseable `generated.at` leaves every verification non-current.
- **Content Changes**: Flow compares concepts by OKF ContentHash (HighwayFingerprint128 over the parsed frontmatter without `generated`, plus the body), so YAML reformatting and `generated` refreshes are not content changes. Never write a `content_hash:` key.
- **Scoped Authority Boundaries**:
  - `knowledge/**` & `product/**` (**Authority Rank 1**): Curated knowledge (`status: stable` default), eligible for `human-reviewed` trust and Google Cloud Knowledge Catalog export (`flow okf kc push`).
  - `research/**` (**Authority Rank 2**): Advisory research notes awaiting promotion.
  - `specs/**` (**Authority Rank 3**): Working specs and task worksheets (`status: draft` while open). Open working specs are capped at `machine-confirmed`, automated closeout stamps `agent:flow-closeout` (never spoofing `human:`), and `specs/**` is excluded from `flow okf kc push` unless `--include-specs`, `catalog.yaml` `include_specs: true`, or `.agents/setup-state.json` `knowledge_catalog.include_specs: true` opts in (in that order).

### Bounded `<!-- truth: start -->` Block & Footnote Citations

Place a bounded (`<= 40` lines) machine-checkable invariant block at the top of each knowledge chapter or project skill, and anchor body claims to `sources[].id` via standard Markdown footnotes (`[^serializer-mod]`):

```markdown
<!-- truth: start -->
- Route all JSON encoding/decoding through `encode_json` and `decode_json` in `src/core/serialization.py`[^serializer-mod].
- Never call `json.dumps` or `json.loads` directly in adapter or controller modules.
<!-- truth: end -->

[^serializer-mod]: `src/core/serialization.py::encode_json` - Canonical msgspec JSON serializer module.
```

## Workflow

1. **Scaffold or Inspect the Bundle Root (`.agents/bundles/` or `catalog.yaml` + `bundle/`)**:
   - Ensure root `index.md` declares `okf_version: "0.3"`, `title`, and `description` (plus optional SPDX `license`), preserving existing root frontmatter keys when regenerating `index.md`. Record lifecycle events under `## YYYY-MM-DD` headings (newest date first, zero frontmatter) in `log.md`.
2. **Author Evidence-Backed Concept Chapters**:
   - Place each concept in its domain directory (`product/`, `knowledge/{architecture,patterns,domains,testing,gotchas,decisions}/`, `research/`, or `specs/<flow_id>/`) with YAML 1.2 Core Schema frontmatter (`type`, `title`, `description`, `status`, `tags`, `generated`, `verified`, `sources`). Prefix bundle-root paths with `/` and resolve bare paths relative to the containing file (§6); cite workspace files as `repo:<path>`, optionally suffixed `::Symbol` or `:start-end` (`W116` and `I206` name the `repo:` form for workspace paths; `flow okf migrate` rewrites them).
   - Add a bounded `<= 40`-line `<!-- truth: start -->` block at the top of the body and cite claims with inline `[^id]` markers matching `sources[].id` (`[^id]:` body definitions are optional).
3. **Validate, Scan, Migrate, or Sync with Knowledge Catalog**:
   - Run `flow okf validate`, `flow okf scan` (with `--scope knowledge|spec`), `flow okf migrate` for AST-preserving v0.2 &rarr; v0.3 upgrades, or `flow okf kc <init|push|pull> [--dry-run]` for zero-dependency Google Cloud Knowledge Catalog synchronization (also available zero-install via `npx --yes --package github:cofin/flow flow-okf` or `uvx --from git+https://github.com/cofin/flow flow-okf`).

## Guardrails

- **State vs. Status Invariant**: Workflow state (`draft`, `planned`, `active`, `completed` on `Spec`; `pending`, `in_progress`, `completed`, `blocked`, `deferred` on `Task`) lives strictly in `state:`. Document maturity (`draft`, `stable`, `deprecated`) lives strictly in `status:`. Never mix them.
- **Reserved Files, Unique Keys, & Body Delimiters**: Root `bundles/index.md` carries `okf_version: "0.3"`, `title`, and `description`, whereas every subdirectory `index.md` and `log.md` carry **zero YAML frontmatter** (`E004`, `E006`). `learnings.md` and `planner-notes.md` also carry none and are not concepts; `planner-notes.md` keeps `## Files Written`, `## Task Summaries`, `## Root Spec Issues`, and `## Open Questions` (`W128`). Frontmatter keys must be unique (`E007`), scalar `tags` is treated as one tag (never comma-split; `W110`), and `.agents/bundles/**/*.md` bodies must never contain standalone `---` horizontal rules.
- **Knowledge Catalog Exclusions & Size Budget**: Set `catalog_publish: false` (or `x-catalog-publish: false`) in frontmatter, add globs to `catalog.yaml` (`exclude:`), or place a `.kc-no-export` marker file to omit private files/subtrees (`specs/**` is excluded by default). Push skips symlinks, refuses files containing credentials, and strips `[^id]` footnotes from exported overviews; pull refuses targets that resolve outside the bundle. Keep published overviews at or below `120,832` HTML-safe JSON-escaped bytes.
- **Current State Only**: Keep concept chapters, root `specs/<flow_id>/spec.md`, `chapters/index.md`, and `chapters/<ch_id>/spec.md` updated in place in present tense as chapters finish or change. Record chronological history in `log.md` and Git commits.
- **Single-Sentence Chapter Scope**: Whenever a knowledge chapter requires more than one crisp sentence in `description:` or exceeds `~200` lines, split it into focused nested chapters and link them from the parent `index.md`.

## Validation

Confirm `flow okf validate` and `flow catalog lint` pass on the bundle (`.agents/bundles/`, `_agents/bundles/`, or the configured `bundle_root`). Every concept has `type`, `title`, and `description`, every inline `[^id]` marker matches a `sources[].id` (`W108`), and every `repo:` source resolves in the workspace (`missing_sources`).

```bash
flow okf validate --json
flow okf scan --scope knowledge --json
flow catalog lint --json
```

## Output

Produce valid OKF v0.3 Markdown documents, `index.md` catalogs, and `log.md` audit entries.

## References

- [OKF v0.3 Specification Reference](references/spec.md)
- [Frontmatter and Tagging Guide](references/frontmatter-and-tagging.md)
- [Flow State Contract](../flow/references/state.md)
