# Flow Research & Prototyping (`/flow:research`, `/flow:task`)

Run primary-source research across codebases, external SDK/protocol docs, or time-boxed throwaway prototypes in `.agents/scratch/<slug>/`.
Promote validated findings into `.agents/bundles/research/<topic>_<YYYYMMDD>.md` or `.agents/bundles/specs/<flow_id>/research/<topic>_<YYYYMMDD>.md`.

## 1. Parallel Read-Only Research Contract

<!-- research-fanout-contract: proportional-v1 -->
```yaml
subsystem_summary:
  when: more_than_two_source_files | at_least_two_modules
  count: one_per_subsystem_or_module_family
  payload: subsystem_summary
  model: inherit
researcher:
  when: at_least_two_independent_unknowns | current_external_evidence_required
  count: one_per_independent_unknown_or_source_domain
  model: inherit
exploratory_spike:
  scratch_dir: .agents/scratch/<slug>/
  tracked_writes: forbidden_in_scratch
  promotion: distill_findings_to_research_or_spec_and_delete_scratch
otherwise: direct_file_reads_for_one_or_two_files_in_single_module
```

1. **Small Direct Reads (`<= 2` Files in One Module)**: Read source files directly in the coordinator only when the question stays inside `1-2` files in one module.
2. **Parallel Subsystem Summaries (`> 2` Files or `>= 2` Modules)**:
   - Keep the coordinator under `< 25k` exploration tokens by dispatching parallel read-only `@researcher` workers (`1` per subsystem).
   - Each worker returns the subsystem summary schema from [`../../../agents/researcher.md`](../../../agents/researcher.md): `symbols` (`path/to/file::Symbol`), `exact_signatures`, `seams_and_dependency_categories`, `canonical_tests_and_fixtures`, `edge_cases_and_gotchas`, `affected_docs_and_okf_chapters`, and `open_design_forks`.
3. **Parallel Primary-Source `@researcher` Fan-Out**:
   - When investigating `>= 2` independent unknowns or external SDK/API primary sources (official docs, changelogs, migration guides, release notes), dispatch `@researcher` subagents (`model: inherit`).
   - Follow every claim back to the primary source that owns it—never rely on secondary blog summaries or unverified memory.
   - On Google Antigravity (`run_workflow` / `invoke_subagent`), dispatch with `type_name="self"` and `model="inherit"` pointing to `agents/researcher.md` (`schema=RESEARCH_RESULT_SCHEMA` when using `run_workflow` `parallel()`).
   - Run `git status --porcelain` after completion to confirm zero working-tree mutations.

## 2. Throwaway Prototyping & Ephemeral Spikes (`/flow:task`)

A prototype is **throwaway code that answers a design question** before locking a spec.
Never write prototype code into production files.

### Pick the Prototype Branch by Question

1. **"Does this state model, algorithm, or logic feel right?" (Logic / State Prototype)**:
   - Build a single self-contained script, benchmark, or interactive HTML file inside `.agents/scratch/<slug>/` with free-play state transitions and guided scenario walkthroughs.
2. **"What should this UI or CLI interaction look like?" (UI / Ergonomics Prototype)**:
   - Generate 2–3 distinct variations switchable via a parameter or toggle inside `.agents/scratch/<slug>/` so the user can compare ergonomics directly.

### Prototype Discipline Rules

- **Untracked Scratch Location Only**: All spike files live in `.agents/scratch/<slug>/` (`notes.md`, `findings.md`, and prototype scripts). `.agents/scratch/` is untracked and never committed to `main`.
- **Trivial to Run & In-Memory State**: Start from one command (or double-clicking an HTML file), keep state in memory, skip polish or abstractions, and print full state after every transition.
- **Explicit Resolution (`Promote`, `Keep Notes`, or `Discard`)**:
  - **Promote to Spec/PRD**: Fold the validated decision into `spec.md` (`/flow:spec` or `/flow:prd`), document rejected alternatives, and delete `.agents/scratch/<slug>/`.
  - **Keep Research Notes**: Distill empirical findings into an OKF Research document (`.agents/bundles/research/<topic>_<YYYYMMDD>.md`), delete `.agents/scratch/<slug>/`, and run `git checkout -- .`. Never move raw `findings.md` into `bundles/` as-is.
  - **Discard**: Delete `.agents/scratch/<slug>/` and restore a clean working tree.

## 3. Result Validation & OKF Research Schema

Every `@researcher` subagent returns the structured research payload defined in [`../../../agents/researcher.md`](../../../agents/researcher.md).
Before writing the research document, verify that:

- Every finding ID cites at least one concrete `path/to/file::Symbol` or primary-source URL.
- Confidence (`high`, `medium`, `low`) and limitations are stated explicitly.
- Contradictions between sources are preserved and resolved with evidence or surfaced for a user decision.

Write the validated research note to `.agents/bundles/research/<topic>_<YYYYMMDD>.md` (or `.agents/bundles/specs/<flow_id>/research/<topic>_<YYYYMMDD>.md` for a flow).
Pair every `sources:` entry with a matching `[^id]:` body footnote and use zero standalone `---` horizontal rules in the Markdown body:

```yaml
---
type: Research
research_id: "topic-slug-20261101"
title: "Primary-Source Audit: <Topic>"
description: "Single-sentence summary of the verified findings and architectural conclusion."
scope: architecture | domain | integration
status: stable
state: open                     # open | promoted
promoted_to: null               # <flow_id> once adopted by a spec
tags: [research, <domain>]
generated:
  by: flow/<version>
  at: 2026-11-01T00:00:00Z
verified:
  - by: agent:researcher
    at: 2026-11-01T00:00:00Z
sources:
  - id: primary-1
    resource: repo:src/module.py::SymbolName
    title: Primary source implementation
---
```

Include a concise `<= 40`-line `<!-- truth: start --> ... <!-- truth: end -->` truth block at the top of the body.
Cite every verified claim with `[^primary-1]` footnotes resolved at the bottom of the document.

## 4. Promotion & Knowledge Capture

- **Promotion into a Spec**: When `/flow:prd` or `/flow:spec` adopts a research note from `.agents/bundles/research/<topic>_<YYYYMMDD>.md`, move it into `.agents/bundles/specs/<flow_id>/research/<topic>_<YYYYMMDD>.md`. Set `state: promoted` and `promoted_to: <flow_id>`, update frontmatter-free `research/index.md` if present, and add its path to `research: [...]` in `spec.md`. `.agents/bundles/research/` holds un-promoted research only.
- **Capture into Knowledge**: When `/flow:implement` (chapter closeout), `/flow:learn`, or `/flow:archive` updates durable knowledge, fold verified facts from `specs/<flow_id>/research/*.md` into `.agents/bundles/knowledge/**` in present tense with `sources:` and `[^id]:` footnotes.
