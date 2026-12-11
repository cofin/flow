# Open Knowledge Format (OKF) Specification Reference

> Version 0.3

OKF is an open, human- and agent-friendly format for representing knowledge: the metadata, context, and curated insight that surrounds data, code, and systems.

## Contents

- [Terminology](#1-terminology)
- [Bundle Structure & Reserved Files](#2-bundle-structure--reserved-files)
- [Concept Documents](#3-concept-documents)
- [Progressive Disclosure](#4-progressive-disclosure-indexmd)
- [History & Change Tracking](#5-history--change-tracking-logmd)
- [Attested Computations](#6-attested-computations)
- [Conformance Checklist](#7-conformance-checklist)

---

## 1. Terminology

- **Knowledge Bundle** (or **bundle**): A self-contained, hierarchical collection of knowledge documents. The unit of distribution.
- **Concept**: A single unit of knowledge within a bundle, represented as one markdown document.
- **Concept ID**: The path of the concept's file within the bundle, with the `.md` suffix removed.
- **Frontmatter**: A YAML metadata block delimited by `---` on its own line at the start and end.
- **Body**: Everything in the file after the frontmatter.
- **Link**: Standard markdown link to another concept (`[label](path/to/concept.md)`).
- **Source**: A material a concept derives from, recorded in `sources`.
- **Provenance**: The set of sources a concept derives from.
- **Credibility signal**: Objective facts (`author`, `usage_count`, `last_modified`) on a source.
- **Actor**: String identifying who/what acted (`<producer>/<version>`, `human:<id>`, `process:<id>`).
- **Trust level**: Level inferred from verification (`unverified`, `machine-confirmed`, `human-reviewed`).
- **Attested Computation**: A concept (`type: Attested Computation`) with a sanctioned execution contract.

---

## 2. Bundle Structure & Reserved Files

A bundle is a directory tree of markdown files.

```text
path/to/bundle/
  index.md                      # Optional root/directory listing (carries okf_version at root)
  log.md                        # Optional chronological change history
  <concept>.md                  # Concept document at root
  <subdirectory>/               # Subdirectories organize concepts into groups
    index.md                    # Subdirectory index
    <concept>.md
```

### Reserved Filenames

| Filename | Purpose |
| --- | --- |
| `index.md` | Directory listing for progressive disclosure. Bundle root index carries `okf_version: "0.3"`, `title`, `description`, and optional SPDX `license`; nested `index.md` files have no frontmatter (`E004`). |
| `log.md` | Chronological update history grouped under `## YYYY-MM-DD` headings (`E005`, newest first `W118`), with zero frontmatter (`E006`). |
| `learnings.md` | Running notes with no frontmatter. |
| `planner-notes.md` | Planner hand-off with no frontmatter and the headings `## Files Written`, `## Task Summaries`, `## Root Spec Issues`, `## Open Questions` (`W128`). |

All other `.md` files with frontmatter and a non-empty `type:` are concept documents (other files without frontmatter or `type` are skipped with `W120`); dot-paths and symlinks leaving the bundle root are excluded (§3.2).

---

## 3. Concept Documents

Every concept document is a UTF-8 markdown file with:

1. **YAML Frontmatter block** delimited by `---`.
2. **Markdown Body** containing structured headings, tables, and prose.

### 3.1 Frontmatter Schema

```yaml
---
type: <Type name>                  # REQUIRED: non-empty string
title: <Optional display name>     # Optional string
description: <Optional summary>    # Optional single sentence
resource: <Optional canonical URI> # Optional URI string
tags: [<tag>, <tag>, ...]          # Optional list of strings
# ... trust, lifecycle, provenance, computation families
# ... other producer-defined key/value pairs
---
```

#### Field Rules

- **`type` (required)**: Short string identifying the kind of concept (`BigQuery Table`, `API Endpoint`, `Metric`, `Playbook`, `Guide`, `Pattern`, `Spec`, `Task`, `Attested Computation`, etc.). Producers use descriptive names; consumers must tolerate unknown types.
- **`title`**: Human-readable display name. Defaults to filename stem if omitted.
- **`description`**: One-line summary used for search previews and indexes.
- **`resource`**: Canonical URI or bundle path identifying the underlying asset. Under OKF v0.3 §6, path fields (`resource`, `sources[].resource`, `computation`, `executor.resource`, `attester.resource`, `superseded_by`) with a leading `/` resolve from the bundle root. Bare paths resolve relative to the containing file's directory, while paths escaping the bundle root are external.
- **`tags`**: YAML list of lowercase hyphenated strings (`W110`). Per §11.2, a scalar `tags` string is treated as a single tag and is never split on commas.
- **`status`**: OKF document lifecycle only (`draft`, `stable`, `deprecated`; absent defaults to `stable`). Unknown status values count as not current (`W105`). Never store workflow state in `status:`.
- **`superseded_by`**: Path or URI to the replacement concept when `status: deprecated` (`W123` if `status` is not `deprecated`).
- **`stale_after`**: RFC 3339 `date-time` with explicit UTC offset (`YYYY-MM-DDTHH:MM:SSZ` or `±HH:MM`) or `full-date` (`YYYY-MM-DD`, interpreted as `00:00:00Z`; exported to Dataplex Knowledge Catalog as `T00:00:00Z`). Malformed `stale_after` counts as stale (`W101`); `now >= stale_after` is stale (`I201`).
- **YAML 1.2 Core Schema & Extension Keys**: Frontmatter parses under YAML 1.2 Core Schema (keeping timestamps as strings) and forbids duplicate keys (`E007`). Custom producer fields should use `x-*` prefixes (`I203`).

### 3.2 Provenance, Trust & Lifecycle Families

#### Provenance (`sources`)

```yaml
sources:
  - id: ga4-schema
    resource: https://developers.google.com/analytics/bigquery/export-schema
    title: GA4 BigQuery Export schema
    author: team:ga4-docs
    usage_count: 5000
    last_modified: 2026-05-30
usage_window: { from: 2026-06-01, to: 2026-06-30 }
```

- `resource`: required within each source entry.
- `id`, `title`, `author`, `usage_count`, `last_modified`: Optional signals.

#### Verification & Current-Only Trust (§5.3)

```yaml
generated:
  by: flow/0.38.0
  at: 2026-08-11T10:00:00Z
verified:
  - by: human:maintainer
    at: 2026-08-11T12:00:00Z
```

`verified` accepts either a list of `{ by, at }` mappings or a bare `{ by, at }` mapping. Under OKF v0.3 §5.3, an event counts as **current** only when `verified[].at >= generated.at` (or `generated` is absent); older verifications remain as history (`I204`) and leave the concept `unverified`:

- **Unverified**: No current `verified` event.
- **Machine-confirmed**: Current `verified` event(s) exist and none start with `human:`.
- **Human-reviewed**: At least one current `verified` event has `by` starting with `human:`.

In Flow bundles, curated `knowledge/**` and `product/**` hold Authority Rank 1, `research/**` holds Authority Rank 2, and working `specs/**` hold Authority Rank 3. Open working specs are capped at `machine-confirmed` and excluded from Knowledge Catalog pushes by default.

---

## 4. Progressive Disclosure (`index.md`)

Index files provide directory summaries so agents can explore bundles efficiently:

- Root `index.md` declares `okf_version: "0.3"`, `title`, `description`, and optional SPDX `license` (producers regenerating `index.md` preserve existing root frontmatter keys).
- Subdirectory `index.md` files (`product/index.md`, `knowledge/index.md`, `specs/index.md`, `specs/<flow_id>/chapters/index.md`) and `log.md` must omit YAML frontmatter (`# <Title>` followed by `* [Title](link.md) — <summary>`).
- Concept and reserved Markdown bodies must avoid standalone `---` horizontal rules outside fenced code blocks so strict YAML frontmatter splitters never misparse body sections.
- Lists child concepts with `title`, `description`, `type`, and `tags` and summarizes subdirectories.

---

## 5. History & Change Tracking (`log.md`)

The bundle changelog records updates grouped by ISO-8601 dates (newest first):

```markdown
# Changelog

## 2026-08-15
- `human:maintainer`: Added orders table documentation with freshness SLA.
- `agent:flow-planner/1.0`: Created implementation plan for user-auth.
```

---

## 6. Attested Computations

Concepts with `type: Attested Computation` declare a sanctioned execution contract at the top level (§10):

```yaml
---
type: Attested Computation
title: Fiscal Revenue
runtime: bigquery
parameters:
  - name: year
    type: INT64
    required: true
computation: /knowledge/queries/fiscal_revenue.sql
executor:
  resource: /knowledge/scripts/run_bigquery.py
  receipt: [job_id, query_sha256]
attester:
  resource: /knowledge/scripts/verify_receipt.py
---
```

Either set top-level `computation:` to a bundle path or place **exactly one** fenced code block inside a `# Computation` (or `## Computation`) section (`W112`, `W126`). Without `attester`, outputs cannot be presented as attested (`I205`).

---

## 7. Conformance Checklist

A bundle is fully conformant with OKF v0.3 when:

1. Root `index.md` exists and carries `okf_version: "0.3"`, `title`, and `description`.
2. Every frontmatter block parses as a YAML 1.2 Core Schema mapping (`E002`) with unique keys (`E007`).
3. Nested `index.md` (`E004`) and `log.md` (`E006`) carry no frontmatter, and `log.md` uses `## YYYY-MM-DD` headings (`E005`).
4. Every concept document declares a non-empty string `type:`.
5. Bundle-root path fields begin with `/` and relative links/paths resolve inside the bundle root.
6. Workflow state is stored in `state:`, never in `status:`.
