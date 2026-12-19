"""Tests for OKF v0.2 bundle validation, chaptered blueprints, and Flow lifecycle reference integrity."""

from __future__ import annotations

import ast
import asyncio
import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tools.validate import (
    COMPACT_TASK_HEADINGS,
    REPO_ROOT,
    REQUIRED_TASK_HEADINGS,
    is_link_or_junction,
    validate_okf_bundle,
)
from workflows.flow_common import (
    SIMPLIFY_SCHEMA,
    WorkerPool,
    resolve_workspace_commands,
    run_parallel_bounded,
)

NODE_BIN = shutil.which("node")
FLOW_CLI = REPO_ROOT / "sidecars" / "studio" / "flow-cli.mjs"


def _run_flow_cli(*cli_args: str, cwd: Path | None = None) -> dict[str, Any]:
    """Run sidecars/studio/flow-cli.mjs and return decoded JSON."""
    assert NODE_BIN is not None
    proc = subprocess.run(
        [NODE_BIN, str(FLOW_CLI), *cli_args],
        cwd=str(cwd or REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(proc.stdout)


SIX_CHAPTER_IDS: tuple[str, ...] = (
    "ch01-tokens",
    "ch02-middleware",
    "ch03-sessions",
    "ch04-audit",
    "ch05-benchmarks",
    "ch06-docs-and-okf",
)

FORBIDDEN_DOCS_LOCKIN_TERMS: tuple[str, ...] = (
    "zensical",
    "mkdocstrings",
    "griffe",
    "shibuya",
)

FORBIDDEN_EXTERNAL_AND_PROJECT_TERMS: tuple[str, ...] = (
    "elephant",
    "goldfish",
    "conductor",
    "heilmeier",
    "fowler",
    "pocock",
    "docgen",
    "grilling",
    "tracer-bullet",
    "writing-for-agents",
    "tools/validate.py",
    "make validate",
    "make release",
    "bump-my-version",
    "single-file-validator",
    "flow-session-start",
    "v0.24",
    "v0.25",
    "zensical",
    "mkdocstrings",
)


def _render_task_blueprint(
    *,
    task_id: str,
    chapter_id: str,
    state: str = "pending",
    commit: str = "null",
    read_set: list[str] | None = None,
    estimated_loc: int = 120,
    omit_heading: str | None = None,
) -> str:
    """Render an OKF v0.2 Task worksheet with all required 8-section blueprint headings."""
    reads = read_set if read_set is not None else ["src/auth/tokens.py", "tests/auth/test_tokens.py"]
    reads_yaml = "\n".join(f"  - {entry}" for entry in reads)
    sections = [
        ("Objective & Scope Boundary", "Deliver the vertical slice within bounded scope[^task-src]."),
        ("Bounded Read Manifest", "- `src/auth/tokens.py::TokenSigner`"),
        ("Symbol & Signature Contracts", "```python\ndef verify_token(raw: str) -> Principal: ...\n```"),
        ("Edge Cases & Error Semantics", "| Case | Behavior |\n| --- | --- |\n| Empty token | Raise `AuthError` |"),
        (
            "Public-Seam Test Blueprint",
            "| Case | Input | Expected |\n| --- | --- | --- |\n| Expired | `tok_exp` | `AuthError` |",
        ),
        ("Verification", "```bash\nuv run pytest tests/auth/test_tokens.py\n```"),
        ("Acceptance Criteria", "- [ ] Verifies token signatures via public seam."),
        ("Notes & Discoveries", "- [2026-11-06 12:00] Initial vertical-slice blueprint."),
    ]
    body_blocks = [f"## {heading}\n\n{content}" for heading, content in sections if f"## {heading}" != omit_heading]
    body_joined = "\n\n".join(body_blocks)
    return (
        "---\n"
        "type: Task\n"
        f"id: {task_id}\n"
        f"chapter_id: {chapter_id}\n"
        f"title: Execute {task_id}\n"
        f"description: Vertical slice blueprint for {task_id}.\n"
        "status: stable\n"
        f"state: {state}\n"
        "priority: P1\n"
        "verification_strategy: behavior_tdd\n"
        "read_set:\n"
        f"{reads_yaml}\n"
        f"estimated_loc: {estimated_loc}\n"
        f"commit: {commit}\n"
        "sources:\n"
        "  - id: task-src\n"
        "    resource: src/auth/tokens.py::TokenSigner\n"
        "    title: Token signer seam\n"
        "tags: [feature, auth, tdd]\n"
        "---\n\n"
        f"{body_joined}\n\n"
        "[^task-src]: `src/auth/tokens.py::TokenSigner` — Token signer seam.\n"
    )


def _seed_valid_multichapter_bundle(tmp_path: Path) -> Path:
    """Create a valid 6-chapter OKF v0.2 bundle in ``tmp_path`` and return ``bundle_dir``."""
    bundle_dir = tmp_path / ".agents" / "bundles"
    knowledge_dir = bundle_dir / "knowledge" / "patterns"
    flow_dir = bundle_dir / "specs" / "auth-refactor"
    chapters_dir = flow_dir / "chapters"
    knowledge_dir.mkdir(parents=True)
    chapters_dir.mkdir(parents=True)

    (bundle_dir / "index.md").write_text(
        '---\nokf_version: "0.2"\nbundle: sample-repo\n---\n\n# Sample Bundle\n\n'
        "* [Serialization](knowledge/patterns/index.md)\n"
        "* [Auth Refactor](specs/auth-refactor/spec.md)\n",
        encoding="utf-8",
    )
    (bundle_dir / "log.md").write_text("## 2026-11-06 — Setup\n\nInitialized bundle.\n", encoding="utf-8")
    (knowledge_dir / "index.md").write_text(
        "# Patterns\n\n* [Serialization](serialization.md) — Centralized msgspec JSON helpers.\n",
        encoding="utf-8",
    )
    (knowledge_dir / "serialization.md").write_text(
        "---\n"
        "type: Pattern\n"
        "title: Serialization\n"
        "description: Centralized msgspec JSON helpers.\n"
        "status: stable\n"
        "tags: [serialization, json]\n"
        "sources:\n"
        "  - id: ser-1\n"
        "    resource: src/ser.py::encode_json\n"
        "    title: Serializer\n"
        "---\n\n"
        "<!-- truth: start -->\n"
        "- Use `encode_json`[^ser-1].\n"
        "<!-- truth: end -->\n\n"
        "```yaml\n"
        "---\n"
        "example_frontmatter_in_fence: allowed\n"
        "---\n"
        "```\n\n"
        "[^ser-1]: `src/ser.py::encode_json` — Serializer.\n",
        encoding="utf-8",
    )

    index_lines = ["# Chapters: Auth Refactor", ""]
    checklist_lines: list[str] = []
    for idx, ch_id in enumerate(SIX_CHAPTER_IDS, start=1):
        ch_dir = chapters_dir / ch_id
        tasks_dir = ch_dir / "tasks"
        tasks_dir.mkdir(parents=True)
        is_done = ch_id == "ch01-tokens"
        is_empirical = ch_id == "ch05-benchmarks"
        ch_state = "completed" if is_done else ("active" if ch_id == "ch02-middleware" else "planned")
        planning_status = "empirical_dependent" if is_empirical else "complete"
        replan_line = (
            'replan_trigger: "Latency p99 baseline from ch04-audit"' if is_empirical else "replan_trigger: null"
        )
        deps_line = "depends_on_chapters: [ch04-audit]" if is_empirical else "depends_on_chapters: []"
        rev_line = "last_reviewed_commit: 1111111" if is_done else "last_reviewed_commit: null"
        task_state = "completed" if is_done else "pending"
        task_commit = "1111111" if is_done else "null"
        task_mark = "[x] [1111111]" if is_done else "[ ]"
        task_filename = f"t0{idx}-slice.md"

        (ch_dir / "spec.md").write_text(
            "---\n"
            "type: Spec\n"
            f"parent_flow: auth-refactor\n"
            f"chapter_id: {ch_id}\n"
            f"title: Chapter {ch_id}\n"
            f"description: Scoped blueprint for {ch_id}.\n"
            "status: stable\n"
            f"state: {ch_state}\n"
            f"planning_status: {planning_status}\n"
            f"{deps_line}\n"
            f"{replan_line}\n"
            f"{rev_line}\n"
            "sources:\n"
            "  - id: ch-src\n"
            "    resource: src/auth/tokens.py::TokenSigner\n"
            "    title: Token signer\n"
            "tags: [feature, auth]\n"
            "---\n\n"
            "<!-- truth: start -->\n"
            f"- Chapter `{ch_id}` preserves public seam invariants[^ch-src].\n"
            "<!-- truth: end -->\n\n"
            "## 1. Specification, Context & Provenance\n\nScoped context.\n\n"
            "## 2. Requirements, Concrete Contracts & Architecture\n\nContracts.\n\n"
            "## 3. Documentation & OKF Knowledge Plan\n\n"
            "- [0/1 files documented] [Serialization](../../../../knowledge/patterns/serialization.md)\n\n"
            "## 4. Requirement-to-Task Traceability Matrix\n\n| Req | Task |\n| --- | --- |\n| R1 | t01 |\n\n"
            f"## 5. Implementation Plan\n\n- {task_mark} [t0{idx}](tasks/{task_filename}) — Deliver slice\n\n"
            "## 6. Current State & Remaining Plan Snapshot\n\nPresent-tense chapter snapshot.\n\n"
            "[^ch-src]: `src/auth/tokens.py::TokenSigner` — Token signer.\n",
            encoding="utf-8",
        )
        (tasks_dir / task_filename).write_text(
            _render_task_blueprint(
                task_id=f"auth-refactor:{ch_id}:t0{idx}",
                chapter_id=ch_id,
                state=task_state,
                commit=task_commit,
            ),
            encoding="utf-8",
        )
        index_lines.append(f"* [{ch_id}]({ch_id}/spec.md) — [{ch_state}] Present-tense scope for {ch_id}.")
        if is_done:
            checklist_lines.append(f"- [x] [1111111] [{ch_id}](chapters/{ch_id}/spec.md) — Completed chapter")
        elif is_empirical:
            checklist_lines.append(
                f"- [ ] [{ch_id}](chapters/{ch_id}/spec.md) — Benchmarks [empirical_dependent: ch04-audit p99]"
            )
        else:
            checklist_lines.append(f"- [ ] [{ch_id}](chapters/{ch_id}/spec.md) — Remaining chapter")

    (chapters_dir / "index.md").write_text("\n".join(index_lines) + "\n", encoding="utf-8")
    chapters_yaml = ", ".join(SIX_CHAPTER_IDS)
    checklist_block = "\n".join(checklist_lines)
    (flow_dir / "spec.md").write_text(
        "---\n"
        "type: Spec\n"
        "flow_id: auth-refactor\n"
        "title: Auth Refactor\n"
        "description: Multi-chapter authentication architecture upgrade.\n"
        "status: stable\n"
        "state: active\n"
        "has_chapters: true\n"
        f"chapters: [{chapters_yaml}]\n"
        "current_chapter: ch02-middleware\n"
        "current_task: auth-refactor:ch02-middleware:t02\n"
        "last_reviewed_chapter: ch01-tokens\n"
        "last_reviewed_commit: 1111111\n"
        "sources:\n"
        "  - id: root-src\n"
        "    resource: src/auth/tokens.py::TokenSigner\n"
        "    title: Root seam\n"
        "tags: [feature, auth]\n"
        "---\n\n"
        "<!-- truth: start -->\n"
        "- Full roadmap across 6 chapters with zero scope truncation[^root-src].\n"
        "<!-- truth: end -->\n\n"
        "## 1. Specification, Context & Provenance\n\nSee [chapter catalog](chapters/index.md).\n\n"
        "## 2. Requirements, Concrete Contracts & Architecture\n\nCross-chapter contracts.\n\n"
        "## 3. Documentation & OKF Knowledge Plan\n\n- [1/2 files documented]\n\n"
        "## 4. Requirement-to-Task Traceability Matrix\n\n| Req | Chapter |\n| --- | --- |\n| R1 | ch01-tokens |\n\n"
        f"## 5. Implementation Plan\n\n{checklist_block}\n\n"
        "## 6. Current State & Remaining Plan Snapshot\n\nChapter 1 verified at `1111111`; chapters 2–6 remain.\n\n"
        "[^root-src]: `src/auth/tokens.py::TokenSigner` — Root seam.\n",
        encoding="utf-8",
    )
    return bundle_dir


def _mutate_source_without_resource(bundle_dir: Path) -> None:
    """Write a knowledge chapter whose sources entry has no resource."""
    (bundle_dir / "knowledge" / "patterns" / "serialization.md").write_text(
        "---\n"
        "type: Pattern\n"
        "title: Serialization\n"
        "description: Centralized msgspec JSON helpers.\n"
        "sources:\n"
        "  - id: missing-res\n"
        "    title: Serializer notes\n"
        "---\n\nBody citing the serializer.[^missing-res]\n",
        encoding="utf-8",
    )


def _mutate_subdir_index_frontmatter(bundle_dir: Path) -> None:
    """Inject forbidden YAML frontmatter into a subdirectory index.md file."""
    ch_index = bundle_dir / "specs" / "auth-refactor" / "chapters" / "index.md"
    ch_index.write_text("---\ntitle: Invalid\n---\n\n" + ch_index.read_text(encoding="utf-8"), encoding="utf-8")


def _mutate_log_frontmatter(bundle_dir: Path) -> None:
    """Inject forbidden YAML frontmatter into log.md."""
    log_path = bundle_dir / "log.md"
    log_path.write_text("---\ntitle: Log\n---\n\n" + log_path.read_text(encoding="utf-8"), encoding="utf-8")


def _mutate_body_hr(bundle_dir: Path) -> None:
    """Append a standalone --- horizontal rule outside code fences in spec.md."""
    spec_path = bundle_dir / "specs" / "auth-refactor" / "spec.md"
    spec_path.write_text(spec_path.read_text(encoding="utf-8") + "\n---\n\nTrailing text.\n", encoding="utf-8")


def _mutate_revision_history_heading(bundle_dir: Path) -> None:
    """Append a forbidden ## Revision History section to a living spec.md."""
    spec_path = bundle_dir / "specs" / "auth-refactor" / "spec.md"
    spec_path.write_text(spec_path.read_text(encoding="utf-8") + "\n## Revision History\n\nOld.\n", encoding="utf-8")


def _mutate_struck_checklist(bundle_dir: Path) -> None:
    """Add a struck-through obsolete checklist item instead of rewriting in place."""
    spec_path = bundle_dir / "specs" / "auth-refactor" / "spec.md"
    spec_path.write_text(spec_path.read_text(encoding="utf-8") + "\n- [ ] ~~Obsolete item~~\n", encoding="utf-8")


def _mutate_invalid_okf_status(bundle_dir: Path) -> None:
    """Place workflow state 'active' inside OKF document maturity key 'status'."""
    target = bundle_dir / "knowledge" / "patterns" / "serialization.md"
    target.write_text(target.read_text(encoding="utf-8").replace("status: stable", "status: active"), encoding="utf-8")


def _mutate_state_word_in_tags(bundle_dir: Path) -> None:
    """Add a forbidden workflow state word into tags."""
    target = bundle_dir / "knowledge" / "patterns" / "serialization.md"
    target.write_text(
        target.read_text(encoding="utf-8").replace("tags: [serialization, json]", "tags: [serialization, completed]"),
        encoding="utf-8",
    )


def _mutate_oversized_truth_block(bundle_dir: Path) -> None:
    """Expand a truth block past the 40-line cap."""
    target = bundle_dir / "knowledge" / "patterns" / "serialization.md"
    forty_one_lines = "\n".join(f"- Invariant {i}[^ser-1]." for i in range(41))
    target.write_text(
        target.read_text(encoding="utf-8").replace("- Use `encode_json`[^ser-1].", forty_one_lines),
        encoding="utf-8",
    )


def _mutate_broken_relative_link(bundle_dir: Path) -> None:
    """Insert a broken relative Markdown link inside a bundle spec."""
    spec_path = bundle_dir / "specs" / "auth-refactor" / "spec.md"
    spec_path.write_text(
        spec_path.read_text(encoding="utf-8") + "\nSee [missing](chapters/ch99-missing/spec.md).\n",
        encoding="utf-8",
    )


def _mutate_completed_prd_with_open_child_spec(bundle_dir: Path) -> None:
    """Create an open child flow referencing parent_prd while marking the parent PRD completed."""
    child_dir = bundle_dir / "specs" / "child-slice"
    child_tasks = child_dir / "tasks"
    child_tasks.mkdir(parents=True)
    (child_dir / "spec.md").write_text(
        "---\n"
        "type: Spec\n"
        "flow_id: child-slice\n"
        "parent_prd: auth-refactor\n"
        "title: Child Slice\n"
        "description: Child flow belonging to auth-refactor PRD.\n"
        "status: stable\n"
        "state: active\n"
        "has_chapters: false\n"
        "sources:\n"
        "  - id: c-src\n"
        "    resource: src/auth/tokens.py::TokenSigner\n"
        "    title: Token signer\n"
        "tags: [feature, auth]\n"
        "---\n\n"
        "<!-- truth: start -->\n"
        "- Child spec invariant[^c-src].\n"
        "<!-- truth: end -->\n\n"
        "## 1. Specification, Context & Provenance\n\nChild spec.\n\n"
        "## 2. Requirements, Concrete Contracts & Architecture\n\nContract.\n\n"
        "## 3. Documentation & OKF Knowledge Plan\n\n- [0/1 files documented]\n\n"
        "## 4. Requirement-to-Task Traceability Matrix\n\n| R1 | t01 |\n\n"
        "## 5. Implementation Plan\n\n- [ ] [t01](tasks/t01-child.md) — Deliver child\n\n"
        "## 6. Current State & Remaining Plan Snapshot\n\nActive child task.\n\n"
        "[^c-src]: `src/auth/tokens.py::TokenSigner`\n",
        encoding="utf-8",
    )
    (child_tasks / "t01-child.md").write_text(
        _render_task_blueprint(task_id="child-slice:t01", chapter_id="null"),
        encoding="utf-8",
    )
    root_spec = bundle_dir / "specs" / "auth-refactor" / "spec.md"
    root_spec.write_text(
        root_spec.read_text(encoding="utf-8").replace("state: active", "state: completed", 1),
        encoding="utf-8",
    )


def _mutate_missing_task_heading(bundle_dir: Path) -> None:
    """Omit one of the 8 required Task blueprint headings."""
    task_path = bundle_dir / "specs" / "auth-refactor" / "chapters" / "ch02-middleware" / "tasks" / "t02-slice.md"
    task_path.write_text(
        _render_task_blueprint(
            task_id="auth-refactor:ch02-middleware:t02",
            chapter_id="ch02-middleware",
            omit_heading="## Edge Cases & Error Semantics",
        ),
        encoding="utf-8",
    )


def _mutate_invalid_read_set_type(bundle_dir: Path) -> None:
    """Set read_set to a non-list scalar to trigger type validation."""
    task_path = bundle_dir / "specs" / "auth-refactor" / "chapters" / "ch02-middleware" / "tasks" / "t02-slice.md"
    task_path.write_text(
        task_path.read_text(encoding="utf-8").replace(
            "read_set:\n  - src/auth/tokens.py\n  - tests/auth/test_tokens.py",
            "read_set: src/auth/tokens.py",
        ),
        encoding="utf-8",
    )


def _mutate_negative_estimated_loc(bundle_dir: Path) -> None:
    """Set a negative estimated_loc on a task worksheet."""
    task_path = bundle_dir / "specs" / "auth-refactor" / "chapters" / "ch02-middleware" / "tasks" / "t02-slice.md"
    task_path.write_text(
        _render_task_blueprint(
            task_id="auth-refactor:ch02-middleware:t02",
            chapter_id="ch02-middleware",
            estimated_loc=-10,
        ),
        encoding="utf-8",
    )


def _mutate_chapter_missing_from_index(bundle_dir: Path) -> None:
    """Remove ch03-sessions from chapters/index.md while leaving it on disk."""
    ch_index = bundle_dir / "specs" / "auth-refactor" / "chapters" / "index.md"
    filtered = [ln for ln in ch_index.read_text(encoding="utf-8").splitlines() if "ch03-sessions" not in ln]
    ch_index.write_text("\n".join(filtered) + "\n", encoding="utf-8")


def _mutate_chapter_missing_from_root_spec(bundle_dir: Path) -> None:
    """Remove ch03-sessions from the root spec.md body roadmap while leaving it on disk."""
    spec_path = bundle_dir / "specs" / "auth-refactor" / "spec.md"
    filtered = [ln for ln in spec_path.read_text(encoding="utf-8").splitlines() if "- [ ] [ch03-sessions]" not in ln]
    spec_path.write_text("\n".join(filtered) + "\n", encoding="utf-8")


def _mutate_completed_chapter_without_review_sha(bundle_dir: Path) -> None:
    """Clear last_reviewed_commit on a completed chapter spec."""
    ch_spec = bundle_dir / "specs" / "auth-refactor" / "chapters" / "ch01-tokens" / "spec.md"
    ch_spec.write_text(
        ch_spec.read_text(encoding="utf-8").replace("last_reviewed_commit: 1111111", "last_reviewed_commit: null"),
        encoding="utf-8",
    )


def _mutate_completed_chapter_unmarked_in_root(bundle_dir: Path) -> None:
    """Leave completed chapter ch01-tokens unchecked [ ] in root spec.md."""
    spec_path = bundle_dir / "specs" / "auth-refactor" / "spec.md"
    spec_path.write_text(
        spec_path.read_text(encoding="utf-8").replace("- [x] [1111111] [ch01-tokens]", "- [ ] [ch01-tokens]"),
        encoding="utf-8",
    )


def _mutate_current_chapter_stuck_on_completed(bundle_dir: Path) -> None:
    """Point current_chapter at already-completed ch01-tokens while ch02..ch06 remain open."""
    spec_path = bundle_dir / "specs" / "auth-refactor" / "spec.md"
    spec_path.write_text(
        spec_path.read_text(encoding="utf-8").replace(
            "current_chapter: ch02-middleware", "current_chapter: ch01-tokens"
        ),
        encoding="utf-8",
    )


def _mutate_empirical_chapter_missing_trigger(bundle_dir: Path) -> None:
    """Clear replan_trigger on an empirical_dependent chapter."""
    ch_spec = bundle_dir / "specs" / "auth-refactor" / "chapters" / "ch05-benchmarks" / "spec.md"
    ch_spec.write_text(
        ch_spec.read_text(encoding="utf-8").replace(
            'replan_trigger: "Latency p99 baseline from ch04-audit"', "replan_trigger: null"
        ),
        encoding="utf-8",
    )


def _mutate_empirical_chapter_missing_deps(bundle_dir: Path) -> None:
    """Clear depends_on_chapters on an empirical_dependent chapter."""
    ch_spec = bundle_dir / "specs" / "auth-refactor" / "chapters" / "ch05-benchmarks" / "spec.md"
    ch_spec.write_text(
        ch_spec.read_text(encoding="utf-8").replace("depends_on_chapters: [ch04-audit]", "depends_on_chapters: []"),
        encoding="utf-8",
    )


def _mutate_task_checklist_marker_drift(bundle_dir: Path) -> None:
    """Mark task worksheet completed while leaving its owning chapter checklist unchecked [ ]."""
    task_path = bundle_dir / "specs" / "auth-refactor" / "chapters" / "ch02-middleware" / "tasks" / "t02-slice.md"
    task_path.write_text(
        _render_task_blueprint(
            task_id="auth-refactor:ch02-middleware:t02",
            chapter_id="ch02-middleware",
            state="completed",
            commit="2222222",
        ),
        encoding="utf-8",
    )


def _mutate_mixed_root_tasks_and_chapters(bundle_dir: Path) -> None:
    """Add a root specs/<flow_id>/tasks/*.md worksheet alongside chapters/."""
    root_tasks = bundle_dir / "specs" / "auth-refactor" / "tasks"
    root_tasks.mkdir(parents=True)
    (root_tasks / "t99-mixed.md").write_text(
        _render_task_blueprint(task_id="auth-refactor:t99", chapter_id="root"),
        encoding="utf-8",
    )


def _mutate_degraded_without_reason(bundle_dir: Path) -> None:
    """Set planning_quality: degraded on root spec.md without planning_degraded_reason."""
    spec_path = bundle_dir / "specs" / "auth-refactor" / "spec.md"
    spec_path.write_text(
        spec_path.read_text(encoding="utf-8").replace(
            "state: active",
            "state: active\nplanning_quality: degraded",
        ),
        encoding="utf-8",
    )


def _mutate_completed_root_with_open_chapters(bundle_dir: Path) -> None:
    """Mark root spec.md completed while chapters ch02..ch06 remain planned/active."""
    spec_path = bundle_dir / "specs" / "auth-refactor" / "spec.md"
    spec_path.write_text(
        spec_path.read_text(encoding="utf-8").replace("state: active", "state: completed"),
        encoding="utf-8",
    )


def _mutate_completed_chapter_with_open_task(bundle_dir: Path) -> None:
    """Mark ch02-middleware completed while its task t02-slice.md remains pending."""
    ch_spec = bundle_dir / "specs" / "auth-refactor" / "chapters" / "ch02-middleware" / "spec.md"
    ch_spec.write_text(
        ch_spec.read_text(encoding="utf-8")
        .replace("state: active", "state: completed")
        .replace("last_reviewed_commit: null", "last_reviewed_commit: 2222222"),
        encoding="utf-8",
    )


def _mutate_unauthorized_deferred_task(bundle_dir: Path) -> None:
    """Mark task t02-slice.md deferred without deferred_by: user."""
    ch_spec = bundle_dir / "specs" / "auth-refactor" / "chapters" / "ch02-middleware" / "spec.md"
    ch_spec.write_text(
        ch_spec.read_text(encoding="utf-8").replace("- [ ] [t02]", "- [-] [t02]"),
        encoding="utf-8",
    )
    task_path = bundle_dir / "specs" / "auth-refactor" / "chapters" / "ch02-middleware" / "tasks" / "t02-slice.md"
    task_path.write_text(
        _render_task_blueprint(
            task_id="auth-refactor:ch02-middleware:t02",
            chapter_id="ch02-middleware",
            state="deferred",
        ),
        encoding="utf-8",
    )


def _mutate_unauthorized_deferred_chapter(bundle_dir: Path) -> None:
    """Mark chapter ch03-sessions skipped without deferred_by: user."""
    ch_spec = bundle_dir / "specs" / "auth-refactor" / "chapters" / "ch03-sessions" / "spec.md"
    ch_spec.write_text(
        ch_spec.read_text(encoding="utf-8").replace("state: planned", "state: skipped"),
        encoding="utf-8",
    )


BUNDLE_REJECTION_CASES: tuple[tuple[str, Callable[[Path], None], str], ...] = (
    ("source-without-resource", _mutate_source_without_resource, "sources[0] must declare 'resource'"),
    ("subdir-index-frontmatter", _mutate_subdir_index_frontmatter, "index.md must not contain YAML frontmatter"),
    ("log-frontmatter", _mutate_log_frontmatter, "log.md: log.md must not contain YAML frontmatter"),
    ("body-hr", _mutate_body_hr, "standalone '---' horizontal rule forbidden in bundle Markdown body"),
    (
        "revision-history-heading",
        _mutate_revision_history_heading,
        "historical revision/changelog heading forbidden in present-tense bundle file",
    ),
    ("struck-checklist", _mutate_struck_checklist, "struck-through checklist item forbidden"),
    ("invalid-okf-status", _mutate_invalid_okf_status, "invalid OKF status 'active'"),
    ("state-word-in-tags", _mutate_state_word_in_tags, "tag 'completed' encodes lifecycle state/status"),
    ("oversized-truth-block", _mutate_oversized_truth_block, "truth block has 41 lines (exceeds 40-line limit)"),
    ("broken-relative-link", _mutate_broken_relative_link, "broken relative link 'chapters/ch99-missing/spec.md'"),
    (
        "completed-prd-with-open-child-spec",
        _mutate_completed_prd_with_open_child_spec,
        "PRD cannot be marked 'completed' while child specs remain open",
    ),
    (
        "missing-task-heading",
        _mutate_missing_task_heading,
        "missing required Task blueprint heading '## Edge Cases & Error Semantics'",
    ),
    ("invalid-read-set-type", _mutate_invalid_read_set_type, "read_set must be a list of file paths"),
    ("negative-estimated-loc", _mutate_negative_estimated_loc, "estimated_loc -10 must be non-negative"),
    (
        "chapter-missing-from-index",
        _mutate_chapter_missing_from_index,
        "chapters/index.md: missing entry for chapter 'ch03-sessions'",
    ),
    (
        "chapter-missing-from-root-spec",
        _mutate_chapter_missing_from_root_spec,
        "spec.md: full-plan body/checklist missing chapter 'ch03-sessions'",
    ),
    (
        "completed-chapter-without-review-sha",
        _mutate_completed_chapter_without_review_sha,
        "state is 'completed' without valid hex last_reviewed_commit",
    ),
    (
        "completed-chapter-unmarked-in-root",
        _mutate_completed_chapter_unmarked_in_root,
        "completed chapter 'ch01-tokens' must be marked [x] in checklist",
    ),
    (
        "current-chapter-stuck-on-completed",
        _mutate_current_chapter_stuck_on_completed,
        "current_chapter 'ch01-tokens' must reference an open chapter",
    ),
    (
        "empirical-chapter-missing-trigger",
        _mutate_empirical_chapter_missing_trigger,
        "empirical_dependent chapter requires non-empty replan_trigger",
    ),
    (
        "empirical-chapter-missing-deps",
        _mutate_empirical_chapter_missing_deps,
        "empirical_dependent chapter requires non-empty depends_on_chapters",
    ),
    (
        "task-checklist-marker-drift",
        _mutate_task_checklist_marker_drift,
        "has checklist marker [ ] but worksheet state 'completed' requires [x]",
    ),
    (
        "mixed-root-tasks-and-chapters",
        _mutate_mixed_root_tasks_and_chapters,
        "multi-chapter spec must not mix root tasks/*.md with chapters/",
    ),
    (
        "degraded-without-reason",
        _mutate_degraded_without_reason,
        "planning_quality is 'degraded' without non-empty planning_degraded_reason",
    ),
    (
        "completed-root-with-open-chapters",
        _mutate_completed_root_with_open_chapters,
        "cannot skip chapters",
    ),
    (
        "completed-chapter-with-open-task",
        _mutate_completed_chapter_with_open_task,
        "chapter is marked 'completed' while tasks remain open",
    ),
    (
        "unauthorized-deferred-task",
        _mutate_unauthorized_deferred_task,
        "without user authorization",
    ),
    (
        "unauthorized-deferred-chapter",
        _mutate_unauthorized_deferred_chapter,
        "without user authorization",
    ),
)


def test_validate_okf_bundle_accepts_valid_multichapter_bundle(tmp_path: Path) -> None:
    """Verify OKF v0.2 validation accepts a 6-chapter bundle, fenced YAML examples, and empirical dependencies."""
    bundle_dir = _seed_valid_multichapter_bundle(tmp_path)
    assert validate_okf_bundle(bundle_dir) == []


@pytest.mark.parametrize(
    ("case_id", "mutator", "expected_substring"),
    BUNDLE_REJECTION_CASES,
    ids=[case[0] for case in BUNDLE_REJECTION_CASES],
)
def test_validate_okf_bundle_rejects_structural_and_sync_violations(
    tmp_path: Path,
    case_id: str,
    mutator: Callable[[Path], None],
    expected_substring: str,
) -> None:
    """Verify validate_okf_bundle flags OKF v0.2, task blueprint, living-doc, and chapter-sync violations."""
    bundle_dir = _seed_valid_multichapter_bundle(tmp_path)
    mutator(bundle_dir)
    errors = validate_okf_bundle(bundle_dir)
    assert any(expected_substring in err for err in errors), f"[{case_id}] expected {expected_substring!r} in {errors}"


def test_state_contract_and_lifecycle_references_stay_lean() -> None:
    """Verify that skills/flow/references/state.md stays compact and documents all chaptered and task schemas."""
    refs_dir = REPO_ROOT / "skills" / "flow" / "references"
    expected_refs = {
        "archive.md",
        "cleanup.md",
        "discipline.md",
        "finish.md",
        "implement.md",
        "interaction.md",
        "learn.md",
        "orchestration.md",
        "peer-change-review.md",
        "prd.md",
        "research.md",
        "revert.md",
        "review.md",
        "revise.md",
        "setup.md",
        "spec.md",
        "state.md",
        "status.md",
        "studio.md",
        "validate.md",
        "vocabulary.md",
    }
    found_refs = {p.name for p in refs_dir.glob("*.md")}
    assert found_refs == expected_refs

    state_path = refs_dir / "state.md"
    assert state_path.stat().st_size < 12000
    state_text = state_path.read_text(encoding="utf-8")
    assert "has_chapters" in state_text
    assert "planning_status" in state_text
    assert "last_reviewed_commit" in state_text
    assert "Documentation & OKF Knowledge Plan" in state_text
    assert "Current State & Remaining Plan Snapshot" in state_text
    missing_headings = [heading for heading in REQUIRED_TASK_HEADINGS if heading not in state_text]
    assert missing_headings == []


def test_flow_docs_reference_inventory() -> None:
    """Verify flow-docs maintains its three tool-agnostic reference chapters."""
    docs_refs_dir = REPO_ROOT / "skills" / "flow" / "guides" / "flow-docs"
    found_docs_refs = {p.name for p in docs_refs_dir.glob("*.md")}
    assert found_docs_refs == {
        "agent-context.md",
        "prose-and-documentation.md",
        "prs-commits-and-changelogs.md",
    }


@pytest.mark.parametrize("forbidden_lockin", FORBIDDEN_DOCS_LOCKIN_TERMS)
def test_flow_docs_remains_tool_agnostic(forbidden_lockin: str) -> None:
    """Verify skills/flow-docs contains no documentation-generator lock-in terms."""
    offenders = [
        doc_file.relative_to(REPO_ROOT).as_posix()
        for doc_file in (REPO_ROOT / "skills" / "flow" / "guides" / "flow-docs").rglob("*.md")
        if forbidden_lockin in doc_file.read_text(encoding="utf-8").lower()
    ]
    assert offenders == []


@pytest.mark.parametrize(
    ("rel_path", "expected_phrase"),
    (
        ("skills/flow/references/spec.md", 'type_name="self"'),
        ("skills/flow/references/prd.md", "chapters/index.md"),
        ("skills/flow/references/implement.md", "last_reviewed_commit"),
        ("skills/flow/references/vocabulary.md", "stealth mode"),
        ("rules/flow-antigravity.md", 'type_name="self"'),
        ("rules/flow-antigravity.md", "chapters/index.md"),
    ),
)
def test_lifecycle_references_encode_chaptered_planning_and_sync_contracts(
    rel_path: str,
    expected_phrase: str,
) -> None:
    """Verify core Flow references and rules encode key tool-read contracts."""
    content = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
    assert expected_phrase in content


@pytest.mark.parametrize("forbidden_term", FORBIDDEN_EXTERNAL_AND_PROJECT_TERMS)
def test_shipped_files_omit_forbidden_external_and_project_terms(forbidden_term: str) -> None:
    """Verify shipped Markdown and TOML files omit external source names and internal maintenance commands."""
    shipped_paths = (
        *REPO_ROOT.glob("skills/**/*.md"),
        *REPO_ROOT.glob("agents/*.md"),
        *REPO_ROOT.glob(".codex/agents/*.toml"),
        *REPO_ROOT.glob("rules/*.md"),
        *REPO_ROOT.glob(".agents/rules/*.md"),
        *REPO_ROOT.glob("templates/**/*.md"),
        REPO_ROOT / "CONTRIBUTING.md",
        REPO_ROOT / "README.md",
    )
    offenders = [
        path.relative_to(REPO_ROOT).as_posix()
        for path in shipped_paths
        if forbidden_term in path.read_text(encoding="utf-8").lower()
    ]
    assert offenders == []


def test_validate_okf_bundle_accepts_compact_worksheet_and_user_deferral(tmp_path: Path) -> None:
    """Verify validate_okf_bundle accepts compact 6-heading task worksheets and user-authorized deferrals."""
    bundle_dir = _seed_valid_multichapter_bundle(tmp_path)
    compact_sections = "\n\n".join(f"{heading}\n\nPopulated[^t-src]." for heading in COMPACT_TASK_HEADINGS)
    task_path = bundle_dir / "specs" / "auth-refactor" / "chapters" / "ch02-middleware" / "tasks" / "t02-slice.md"
    task_path.write_text(
        "---\n"
        "type: Task\n"
        "id: auth-refactor:ch02-middleware:t02\n"
        "chapter_id: ch02-middleware\n"
        "title: Compact slice\n"
        "description: Small compact blueprint.\n"
        "status: stable\n"
        "state: deferred\n"
        "deferred_by: user\n"
        'deferred_reason: "Moved to follow-up release per user decision."\n'
        "worksheet_format: compact\n"
        "verification_strategy: behavior_tdd\n"
        "read_set: [src/auth/tokens.py]\n"
        "estimated_loc: 45\n"
        "sources:\n"
        "  - id: t-src\n"
        "    resource: src/auth/tokens.py::TokenSigner\n"
        "tags: [feature, auth]\n"
        "---\n\n"
        f"{compact_sections}\n\n"
        "[^t-src]: `src/auth/tokens.py::TokenSigner` — Signer.\n",
        encoding="utf-8",
    )
    ch_spec = bundle_dir / "specs" / "auth-refactor" / "chapters" / "ch02-middleware" / "spec.md"
    ch_spec.write_text(
        ch_spec.read_text(encoding="utf-8").replace("- [ ] [t02]", "- [-] [t02]"),
        encoding="utf-8",
    )
    assert validate_okf_bundle(bundle_dir) == []


def test_validate_okf_bundle_verifies_git_commit_file_ownership(tmp_path: Path) -> None:
    """Verify validate_okf_bundle rejects completed tasks whose Git commit touched zero declared files."""
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Flow Test",
        "GIT_AUTHOR_EMAIL": "flow@example.com",
        "GIT_COMMITTER_NAME": "Flow Test",
        "GIT_COMMITTER_EMAIL": "flow@example.com",
    }
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, env=git_env, check=True)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=tmp_path, env=git_env, check=True)
    (tmp_path / "src" / "auth").mkdir(parents=True)
    (tmp_path / "src" / "auth" / "tokens.py").write_text("class TokenSigner:\n    pass\n", encoding="utf-8")
    subprocess.run(["git", "add", "src/auth/tokens.py"], cwd=tmp_path, env=git_env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "feat: tokens"], cwd=tmp_path, env=git_env, check=True)
    good_sha = subprocess.run(
        ["git", "rev-parse", "--short=7", "HEAD"], cwd=tmp_path, env=git_env, check=True, capture_output=True, text=True
    ).stdout.strip()

    (tmp_path / "README.md").write_text("# Unrelated\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=tmp_path, env=git_env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "docs: readme"], cwd=tmp_path, env=git_env, check=True)
    unrelated_sha = subprocess.run(
        ["git", "rev-parse", "--short=7", "HEAD"], cwd=tmp_path, env=git_env, check=True, capture_output=True, text=True
    ).stdout.strip()

    bundle_dir = _seed_valid_multichapter_bundle(tmp_path)
    t1_path = bundle_dir / "specs" / "auth-refactor" / "chapters" / "ch01-tokens" / "tasks" / "t01-slice.md"
    ch1_spec = bundle_dir / "specs" / "auth-refactor" / "chapters" / "ch01-tokens" / "spec.md"
    root_spec = bundle_dir / "specs" / "auth-refactor" / "spec.md"

    ch1_spec.write_text(
        ch1_spec.read_text(encoding="utf-8").replace("1111111", good_sha),
        encoding="utf-8",
    )
    root_spec.write_text(
        root_spec.read_text(encoding="utf-8").replace("1111111", good_sha),
        encoding="utf-8",
    )
    t1_path.write_text(
        t1_path.read_text(encoding="utf-8").replace(
            "commit: 1111111", f"commit: {good_sha}\nfiles: [src/auth/tokens.py]"
        ),
        encoding="utf-8",
    )
    assert validate_okf_bundle(bundle_dir, flow_id="auth-refactor", project_root=tmp_path) == []

    ch1_spec.write_text(
        ch1_spec.read_text(encoding="utf-8").replace(f"[{good_sha}]", f"[{unrelated_sha}]"),
        encoding="utf-8",
    )
    t1_path.write_text(
        t1_path.read_text(encoding="utf-8").replace(f"commit: {good_sha}", f"commit: {unrelated_sha}"),
        encoding="utf-8",
    )
    ownership_errors = validate_okf_bundle(bundle_dir, flow_id="auth-refactor", project_root=tmp_path)
    assert any("modified none of the task's declared files/tests" in err for err in ownership_errors)


@pytest.mark.skipif(NODE_BIN is None, reason="node binary required")
@pytest.mark.parametrize("ignore_policy", ("shared", "local-only"))
def test_worktree_env_routing_symlinking_and_fallback_sync(tmp_path: Path, ignore_policy: str) -> None:
    """Verify flow-cli worktree routes shared vs local-only Git worktrees and symlinks .venv and .agents."""
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Flow Test",
        "GIT_AUTHOR_EMAIL": "flow@example.com",
        "GIT_COMMITTER_NAME": "Flow Test",
        "GIT_COMMITTER_EMAIL": "flow@example.com",
    }
    main_repo = tmp_path / "main-repo"
    wt_repo = tmp_path / "wt-feature"
    main_repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=main_repo, env=git_env, check=True)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=main_repo, env=git_env, check=True)
    (main_repo / "app.py").write_text("X = 1\n", encoding="utf-8")
    (main_repo / ".venv" / "bin").mkdir(parents=True)
    (main_repo / "uv.toml").write_text('[[index]]\nurl = "https://pypi.org/simple"\n', encoding="utf-8")

    setup_payload = {
        "setup_status": "complete",
        "bundle_root": ".agents/bundles",
        "okf_version": "0.2",
        "workflow_preferences": {"ignore_policy": ignore_policy},
    }
    (main_repo / ".agents" / "bundles").mkdir(parents=True)
    (main_repo / ".agents" / "setup-state.json").write_text(json.dumps(setup_payload), encoding="utf-8")
    (main_repo / ".agents" / "bundles" / "index.md").write_text(
        '---\nokf_version: "0.2"\nbundle: demo\n---\n\n# Demo\n',
        encoding="utf-8",
    )
    (main_repo / ".agents" / "bundles" / "log.md").write_text("# Log\n\n- 2026-11-01 init\n", encoding="utf-8")

    if ignore_policy == "shared":
        subprocess.run(["git", "add", "app.py", ".agents"], cwd=main_repo, env=git_env, check=True)
    else:
        exclude = main_repo / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text(".agents/\n", encoding="utf-8")
        subprocess.run(["git", "add", "app.py"], cwd=main_repo, env=git_env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "chore: seed"], cwd=main_repo, env=git_env, check=True)
    subprocess.run(
        ["git", "worktree", "add", "-q", "-b", "feat/wt", str(wt_repo)], cwd=main_repo, env=git_env, check=True
    )

    inspected = _run_flow_cli("worktree", "inspect", "--ws", str(wt_repo))
    assert inspected["is_linked_worktree"] is True
    assert inspected["ignore_policy"] == ignore_policy

    bootstrapped = _run_flow_cli("worktree", "bootstrap", "--ws", str(wt_repo))
    assert is_link_or_junction(wt_repo / ".venv")
    assert is_link_or_junction(wt_repo / "uv.toml")

    if ignore_policy == "shared":
        assert bootstrapped["routing_mode"] == "shared"
        assert Path(bootstrapped["target_agents_dir"] or "") == (wt_repo / ".agents").resolve()
        assert not is_link_or_junction(wt_repo / ".agents")
    else:
        assert bootstrapped["routing_mode"] == "symlink"
        assert Path(bootstrapped["target_agents_dir"] or "") == (main_repo / ".agents").resolve()
        assert is_link_or_junction(wt_repo / ".agents")
        assert (wt_repo / ".agents").resolve() == (main_repo / ".agents").resolve()

        (wt_repo / ".agents").unlink()
        seeded = _run_flow_cli("worktree", "sync-from-main", "--ws", str(wt_repo))
        assert seeded["ok"] is True
        assert (wt_repo / ".agents" / "bundles" / "index.md").is_file()
        fallback_spec = wt_repo / ".agents" / "bundles" / "specs" / "wt-flow"
        fallback_spec.mkdir(parents=True)
        (fallback_spec / "spec.md").write_text("---\ntype: Spec\n---\n", encoding="utf-8")
        (wt_repo / ".agents" / "bundles" / "log.md").write_text("# Log\n\n- 2026-11-12 wt entry\n", encoding="utf-8")
        synced = _run_flow_cli("worktree", "sync-to-main", "--ws", str(wt_repo))
        assert synced["ok"] is True
        assert (main_repo / ".agents" / "bundles" / "specs" / "wt-flow" / "spec.md").is_file()
        assert "2026-11-12 wt entry" in (main_repo / ".agents" / "bundles" / "log.md").read_text(encoding="utf-8")


def test_flow_spec_planning_workflow_quota_fallback_and_disk_idle_recovery(tmp_path: Path) -> None:
    """Verify flow-spec-planning recovers stalled planners from disk and stamps planning_quality: degraded on 429."""
    bundle_dir = _seed_valid_multichapter_bundle(tmp_path)
    (tmp_path / "src" / "auth").mkdir(parents=True)
    (tmp_path / "src" / "auth" / "tokens.py").write_text("class TokenSigner:\n    pass\n", encoding="utf-8")

    flow_dir = bundle_dir / "specs" / "mini-flow"
    ch_dir = flow_dir / "chapters" / "ch01-core"
    (ch_dir / "tasks").mkdir(parents=True)
    (flow_dir / "chapters" / "index.md").write_text(
        "# Chapters\n\n* [ch01-core](ch01-core/spec.md)\n", encoding="utf-8"
    )
    (flow_dir / "spec.md").write_text(
        "---\n"
        "type: Spec\n"
        "flow_id: mini-flow\n"
        "title: Mini Flow\n"
        "description: Small multi-chapter test flow.\n"
        "status: draft\n"
        "state: planned\n"
        "has_chapters: true\n"
        "chapters: [ch01-core]\n"
        "current_chapter: ch01-core\n"
        "sources:\n"
        "  - id: s1\n"
        "    resource: src/auth/tokens.py::TokenSigner\n"
        "    title: Signer\n"
        "tags: [feature, auth]\n"
        "---\n\n"
        "<!-- truth: start -->\n"
        "- Preserves TokenSigner seam[^s1].\n"
        "<!-- truth: end -->\n\n"
        "## 1. Specification, Context & Provenance\n\nContext.\n\n"
        "## 2. Requirements, Concrete Contracts & Architecture\n\nContracts.\n\n"
        "## 3. Documentation & OKF Knowledge Plan\n\n- [0/1 files documented]\n\n"
        "## 4. Requirement-to-Task Traceability Matrix\n\n| Req | Ch |\n| --- | --- |\n| R1 | ch01-core |\n\n"
        "## 5. Implementation Plan\n\n- [ ] [ch01-core](chapters/ch01-core/spec.md) — Core slice\n\n"
        "## 6. Current State & Remaining Plan Snapshot\n\nPlanned.\n\n"
        "[^s1]: `src/auth/tokens.py::TokenSigner` — Signer.\n",
        encoding="utf-8",
    )

    script_path = REPO_ROOT / "workflows" / "flow-spec-planning" / "workflow.py"
    source = script_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(script_path))
    code_obj = compile(tree, str(script_path), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)

    class FakeBudgetExceededError(Exception):
        pass

    printed_lines: list[str] = []
    call_models: list[str] = []

    async def fake_agent(
        prompt: str,
        *,
        schema: dict[str, Any],
        role: str = "",
        type_name: str = "self",
        workspace: str = "inherit",
        model: str = "inherit",
    ) -> dict[str, Any]:
        assert type_name == "self"
        assert schema
        call_models.append(model)
        if "Planner" in role and model != "flash":
            raise RuntimeError("429 RESOURCE_EXHAUSTED: primary model quota exceeded")
        if "Planner" in role:
            (ch_dir / "spec.md").write_text(
                "---\n"
                "type: Spec\n"
                "parent_flow: mini-flow\n"
                "chapter_id: ch01-core\n"
                "title: Chapter ch01-core\n"
                "description: Scoped blueprint.\n"
                "status: draft\n"
                "state: planned\n"
                "planning_status: complete\n"
                "depends_on_chapters: []\n"
                "replan_trigger: null\n"
                "last_reviewed_commit: null\n"
                "sources:\n"
                "  - id: cs1\n"
                "    resource: src/auth/tokens.py::TokenSigner\n"
                "    title: Signer\n"
                "tags: [feature, auth]\n"
                "---\n\n"
                "<!-- truth: start -->\n"
                "- Scoped invariant[^cs1].\n"
                "<!-- truth: end -->\n\n"
                "## 1. Specification, Context & Provenance\n\nCtx.\n\n"
                "## 2. Requirements, Concrete Contracts & Architecture\n\nContracts.\n\n"
                "## 3. Documentation & OKF Knowledge Plan\n\n- [0/1 files documented]\n\n"
                "## 4. Requirement-to-Task Traceability Matrix\n\n| Req | Task |\n| --- | --- |\n| R1 | t01 |\n\n"
                "## 5. Implementation Plan\n\n- [ ] [t01](tasks/t01-core.md) — Core task\n\n"
                "## 6. Current State & Remaining Plan Snapshot\n\nPlanned.\n\n"
                "[^cs1]: `src/auth/tokens.py::TokenSigner` — Signer.\n",
                encoding="utf-8",
            )
            (ch_dir / "tasks" / "t01-core.md").write_text(
                _render_task_blueprint(task_id="mini-flow:ch01-core:t01", chapter_id="ch01-core"),
                encoding="utf-8",
            )
            (ch_dir / "planner-notes.md").write_text(
                "# Planner Notes\n\n## Task Summaries\n\n- t01: Deliver core slice\n\n## Root Spec Issues\n\n- None\n",
                encoding="utf-8",
            )
            old_ts = 1700000000.0
            for written in (ch_dir / "spec.md", ch_dir / "tasks" / "t01-core.md", ch_dir / "planner-notes.md"):
                os.utime(written, (old_ts, old_ts))
            await asyncio.sleep(60)
        return {"verdict": "APPROVED", "findings": []}

    async def fake_with_budget(coro: Any, **_kwargs: Any) -> Any:
        return await coro

    async def fake_parallel(items: list[Any], fn: Callable[[Any], Any]) -> list[Any]:
        return list(await asyncio.gather(*(fn(item) for item in items)))

    ns: dict[str, Any] = {
        "__builtins__": __builtins__,
        "__file__": str(script_path),
        "args": {
            "flow_id": "mini-flow",
            "chapters": [{"id": "ch01-core", "brief": "Implement core slice", "read_files": ["src/auth/tokens.py"]}],
            "bundle_root": str(bundle_dir),
            "plugin_root": str(REPO_ROOT),
            "disk_idle_grace_seconds": 1,
            "allow_model_fallback": True,
            "planner_timeout_seconds": 30,
            "review": "single",
        },
        "agent": fake_agent,
        "with_budget": fake_with_budget,
        "BudgetExceeded": FakeBudgetExceededError,
        "parallel": fake_parallel,
        "phase": lambda _name: None,
        "log": lambda _msg: None,
        "tokens_used": lambda: 1234,
        "print": lambda text: printed_lines.append(str(text)),
    }

    async def _drive() -> None:
        coro = eval(code_obj, ns, ns)
        if asyncio.iscoroutine(coro):
            await coro

    asyncio.run(_drive())
    assert printed_lines
    report = json.loads(printed_lines[-1])
    assert report["all_chapters_complete"] is True
    assert report["okf_validation_errors"] == []
    assert report["planning_quality"] == "degraded"
    assert report["planning_warning"] is not None
    assert report["chapters"][0]["completed_from_disk"] is True
    assert report["chapters"][0]["task_summaries"] == ["t01: Deliver core slice"]
    assert "flash" in call_models

    stamped_root = (flow_dir / "spec.md").read_text(encoding="utf-8")
    assert "planning_quality: degraded" in stamped_root
    assert "planning_degraded_reason:" in stamped_root


@pytest.mark.parametrize(
    ("case_id", "sha_tracking", "expect_valid"),
    (
        ("gitignored-declared-file", "strict", True),
        ("advisory-missing-commit", "advisory", True),
        ("off-unmatched-files", "off", True),
    ),
)
def test_validate_okf_bundle_respects_gitignore_and_sha_tracking_modes(
    tmp_path: Path,
    case_id: str,
    sha_tracking: str,
    expect_valid: bool,
) -> None:
    """Verify validate_okf_bundle excludes gitignored declared paths and respects sha_tracking modes."""
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Flow Test",
        "GIT_AUTHOR_EMAIL": "flow@example.com",
        "GIT_COMMITTER_NAME": "Flow Test",
        "GIT_COMMITTER_EMAIL": "flow@example.com",
    }
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, env=git_env, check=True)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=tmp_path, env=git_env, check=True)
    (tmp_path / "src" / "auth").mkdir(parents=True)
    (tmp_path / "src" / "auth" / "tokens.py").write_text("class TokenSigner: pass\n", encoding="utf-8")
    (tmp_path / "src" / "ser.py").write_text("def encode_json(x): return x\n", encoding="utf-8")
    (tmp_path / "src" / "app.py").write_text("X = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "src/app.py"], cwd=tmp_path, env=git_env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "feat: init"], cwd=tmp_path, env=git_env, check=True)
    head_sha = subprocess.run(
        ["git", "rev-parse", "--short=7", "HEAD"], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout.strip()

    if case_id == "gitignored-declared-file":
        (tmp_path / ".gitignore").write_text(".agents/\n", encoding="utf-8")

    bundle_dir = _seed_valid_multichapter_bundle(tmp_path)
    (tmp_path / ".agents" / "setup-state.json").write_text(
        json.dumps(
            {
                "setup_status": "complete",
                "bundle_root": ".agents/bundles",
                "okf_version": "0.2",
                "workflow_preferences": {"sha_tracking": sha_tracking},
            }
        ),
        encoding="utf-8",
    )

    flow_dir = bundle_dir / "specs" / "auth-refactor"
    ch_spec = flow_dir / "chapters" / "ch01-tokens" / "spec.md"
    task_file = flow_dir / "chapters" / "ch01-tokens" / "tasks" / "t01-slice.md"

    commit_sha = "deadbeef" if case_id == "advisory-missing-commit" else head_sha
    ch_spec.write_text(
        ch_spec.read_text(encoding="utf-8").replace("1111111", commit_sha),
        encoding="utf-8",
    )
    if case_id == "gitignored-declared-file":
        files_yaml = "[.agents/bundles/knowledge/patterns/serialization.md]"
    elif case_id == "off-unmatched-files":
        files_yaml = "[src/missing.py]"
    else:
        files_yaml = "[src/app.py]"
    task_text = (
        task_file.read_text(encoding="utf-8")
        .replace("1111111", commit_sha)
        .replace("files: [src/auth/tokens.py]", f"files: {files_yaml}")
    )
    task_file.write_text(task_text, encoding="utf-8")

    errors = validate_okf_bundle(bundle_dir, flow_id="auth-refactor", project_root=tmp_path)
    if expect_valid:
        assert errors == []
    else:
        assert errors


def test_validate_okf_bundle_preserves_leading_zero_all_digit_commit_sha(tmp_path: Path) -> None:
    """Verify leading-zero all-digit short commit SHAs (for example 0123456) are not truncated to 6-digit ints."""
    bundle_dir = _seed_valid_multichapter_bundle(tmp_path)
    flow_dir = bundle_dir / "specs" / "auth-refactor"
    ch_spec = flow_dir / "chapters" / "ch01-tokens" / "spec.md"
    task_file = flow_dir / "chapters" / "ch01-tokens" / "tasks" / "t01-slice.md"

    ch_spec.write_text(ch_spec.read_text(encoding="utf-8").replace("1111111", "0123456"), encoding="utf-8")
    task_file.write_text(task_file.read_text(encoding="utf-8").replace("1111111", "0123456"), encoding="utf-8")

    assert validate_okf_bundle(bundle_dir, flow_id="auth-refactor") == []


@pytest.mark.skipif(NODE_BIN is None, reason="node binary required")
def test_bootstrap_worktree_links_python_version_from_main_checkout(tmp_path: Path) -> None:
    """Verify flow-cli worktree bootstrap links .python-version alongside .venv into linked Git worktrees."""
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Flow Test",
        "GIT_AUTHOR_EMAIL": "flow@example.com",
        "GIT_COMMITTER_NAME": "Flow Test",
        "GIT_COMMITTER_EMAIL": "flow@example.com",
    }
    main_repo = tmp_path / "main"
    wt_repo = tmp_path / "wt"
    main_repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=main_repo, env=git_env, check=True)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=main_repo, env=git_env, check=True)
    (main_repo / "app.py").write_text("X = 1\n", encoding="utf-8")
    (main_repo / ".python-version").write_text("3.14+gil\n", encoding="utf-8")
    (main_repo / ".venv" / "bin").mkdir(parents=True)
    subprocess.run(["git", "add", "app.py"], cwd=main_repo, env=git_env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "chore: init"], cwd=main_repo, env=git_env, check=True)
    subprocess.run(
        ["git", "worktree", "add", "-q", "-b", "feat/wt", str(wt_repo)],
        cwd=main_repo,
        env=git_env,
        check=True,
    )

    _run_flow_cli("worktree", "bootstrap", "--ws", str(wt_repo))
    assert is_link_or_junction(wt_repo / ".python-version")
    assert (wt_repo / ".python-version").read_text(encoding="utf-8") == "3.14+gil\n"


def test_validate_okf_bundle_checks_knowledge_catalog_schema_stale_after_and_byte_budget(tmp_path: Path) -> None:
    """Verify validate_okf_bundle validates knowledge_catalog state, UTC stale_after, and byte budget."""
    bundle = tmp_path / "bundle"
    (bundle / "documents").mkdir(parents=True)
    (tmp_path / ".agents").mkdir(parents=True)
    (tmp_path / ".agents" / "setup-state.json").write_text(
        json.dumps(
            {
                "setup_status": "complete",
                "bundle_root": "bundle",
                "okf_version": "0.2",
                "knowledge_catalog": {
                    "enabled": True,
                    "project_id": "demo-project-01",
                    "location": "us-central1",
                    "entry_group": "flow-context",
                    "content_layout": "okf",
                    "last_synced_sha256": "abc123",
                },
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "catalog.yaml").write_text(
        "scope: kb.demo-project-01.us-central1.flow-context\nlayout: okf\n",
        encoding="utf-8",
    )
    (bundle / "index.md").write_text("---\nokf_version: '0.2'\n---\n\n# Root\n", encoding="utf-8")
    (bundle / "documents" / "good.md").write_text(
        "---\n"
        "type: Knowledge\n"
        "title: Good Doc\n"
        "description: Valid UTC offset timestamp.\n"
        "stale_after: '2026-12-31T23:59:59Z'\n"
        "---\n\n# Good\n\nSafe body.\n",
        encoding="utf-8",
    )
    assert validate_okf_bundle(bundle, project_root=tmp_path) == []

    (bundle / "documents" / "bad_stale.md").write_text(
        "---\n"
        "type: Knowledge\n"
        "title: Bad Stale\n"
        "description: Bare date without UTC offset.\n"
        "stale_after: '2026-12-31'\n"
        "---\n\n# Bad Stale\n",
        encoding="utf-8",
    )
    (bundle / "documents" / "big.md").write_text(
        "---\n"
        "type: Knowledge\n"
        "title: Too Big\n"
        "description: Exceeds escaped limit.\n"
        "---\n\n## Section One\n\n" + ("<" * 21_000) + "\n",
        encoding="utf-8",
    )
    errs = validate_okf_bundle(bundle, project_root=tmp_path)
    assert any("stale_after" in err and "UTC offset" in err for err in errs)
    assert any("120832" in err and "Section One" in err for err in errs)


def test_validate_okf_bundle_allows_uncapped_tasks_read_set_loc_and_compact_format(tmp_path: Path) -> None:
    """Verify chapters allow >4 tasks, >6 read_set, >250 LOC, compact format, and Flash workflow defaults."""
    bundle_dir = _seed_valid_multichapter_bundle(tmp_path)
    ch_dir = bundle_dir / "specs" / "auth-refactor" / "chapters" / "ch02-middleware"
    tasks_dir = ch_dir / "tasks"
    compact_sections = "\n\n".join(f"{heading}\n\nPopulated[^t-src]." for heading in COMPACT_TASK_HEADINGS)
    extra_lines: list[str] = []
    for num in range(3, 9):
        fname = f"t0{num}-extra.md"
        if num == 3:
            reads = "\n".join(f"  - src/mod_{idx}.py" for idx in range(10))
            (tasks_dir / fname).write_text(
                "---\n"
                "type: Task\n"
                "id: auth-refactor:ch02-middleware:t03\n"
                "chapter_id: ch02-middleware\n"
                "title: Compact multi-file slice\n"
                "description: Larger slice using compact worksheet.\n"
                "status: stable\n"
                "state: pending\n"
                "worksheet_format: compact\n"
                "verification_strategy: behavior_tdd\n"
                f"read_set:\n{reads}\n"
                "estimated_loc: 450\n"
                "sources:\n"
                "  - id: t-src\n"
                "    resource: src/auth/tokens.py::TokenSigner\n"
                "tags: [feature, auth]\n"
                "---\n\n"
                f"{compact_sections}\n\n"
                "[^t-src]: `src/auth/tokens.py::TokenSigner` — Signer.\n",
                encoding="utf-8",
            )
        else:
            (tasks_dir / fname).write_text(
                _render_task_blueprint(
                    task_id=f"auth-refactor:ch02-middleware:t0{num}",
                    chapter_id="ch02-middleware",
                    read_set=[f"src/mod_{idx}.py" for idx in range(8)],
                    estimated_loc=420,
                ),
                encoding="utf-8",
            )
        extra_lines.append(f"- [ ] [t0{num}](tasks/{fname}) — Extra slice")
    ch_spec = ch_dir / "spec.md"
    ch_spec.write_text(
        ch_spec.read_text(encoding="utf-8").replace(
            "## 6. Current State & Remaining Plan Snapshot",
            "\n".join(extra_lines) + "\n\n## 6. Current State & Remaining Plan Snapshot",
        ),
        encoding="utf-8",
    )
    assert validate_okf_bundle(bundle_dir) == []

    ch_pipe = (REPO_ROOT / "workflows" / "flow-chapter-pipeline" / "workflow.py").read_text(encoding="utf-8")
    dual_rev = (REPO_ROOT / "workflows" / "flow-dual-review" / "workflow.py").read_text(encoding="utf-8")
    spec_plan = (REPO_ROOT / "workflows" / "flow-spec-planning" / "workflow.py").read_text(encoding="utf-8")
    assert "resolve_dynamic_route" in ch_pipe
    assert "fallback_model" in ch_pipe
    assert "resolve_dynamic_route" in dual_rev
    assert "fallback_model" in dual_rev
    assert "len(chapters) <= 1" in spec_plan


def test_flow_chapter_pipeline_workflow_executes_bounded_batches_and_lease(tmp_path: Path, monkeypatch: Any) -> None:
    """Verify flow-chapter-pipeline acquires runtime leases cleanly, defaults to dynamic flash, and chunks batches."""
    monkeypatch.setenv("FLOW_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.chdir(tmp_path)
    bundle_dir = _seed_valid_multichapter_bundle(tmp_path)
    script_path = REPO_ROOT / "workflows" / "flow-chapter-pipeline" / "workflow.py"
    source = script_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(script_path))
    code_obj = compile(tree, str(script_path), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)

    exec_models: list[str] = []
    rev_models: list[str] = []
    printed: list[str] = []

    async def fake_agent(
        prompt: str,
        *,
        schema: dict[str, Any],
        role: str = "",
        type_name: str = "self",
        workspace: str = "inherit",
        model: str = "inherit",
    ) -> dict[str, Any]:
        assert type_name == "self"
        assert schema
        if "Batch " in role:
            exec_models.append(model)
            return {
                "status": "completed",
                "code_commit": "abc1234",
                "commit_deferred_to_coordinator": False,
                "files_modified": ["src/app.py"],
                "tests_verified": ["tests/test_app.py"],
                "verification_evidence": "pytest 1 passed",
            }
        rev_models.append(model)
        if schema == SIMPLIFY_SCHEMA:
            return {
                "target": "HEAD~1..HEAD",
                "goal_preserved": "Execute bounded chapter batch.",
                "verdict": "already_minimal",
                "estimated_net_lines_cut": 0,
                "suppressed": [],
                "cuts": [],
                "kept": ["src/app.py: core handler"],
            }
        return {"verdict": "PASS", "findings": []}

    async def fake_with_budget(coro: Any, **_kwargs: Any) -> Any:
        return await coro

    async def fake_parallel(items: list[Any], fn: Callable[[Any], Any]) -> list[Any]:
        return list(await asyncio.gather(*(fn(item) for item in items)))

    ns: dict[str, Any] = {
        "__builtins__": __builtins__,
        "__file__": str(script_path),
        "args": {
            "flow_id": "auth-refactor",
            "chapter_id": "ch02-middleware",
            "tasks": [f"tasks/t0{i}-slice.md" for i in range(1, 8)],
            "execution_mode": "chapter_batch",
            "tasks_per_worker": 5,
            "executor_model": "flash",
            "reviewer_model": "flash",
            "bundle_root": str(bundle_dir),
            "plugin_root": str(REPO_ROOT),
        },
        "agent": fake_agent,
        "with_budget": fake_with_budget,
        "parallel": fake_parallel,
        "pipeline": fake_parallel,
        "phase": lambda _name: None,
        "log": lambda _msg: None,
        "tokens_used": lambda: 500,
        "print": lambda text: printed.append(str(text)),
    }

    async def _drive() -> None:
        coro = eval(code_obj, ns, ns)
        if asyncio.iscoroutine(coro):
            await coro

    asyncio.run(_drive())
    summary = json.loads(printed[-1])
    assert len(summary["executions"]) == 2
    assert len(summary["executions"][0]["tasks"]) == 5
    assert len(summary["executions"][1]["tasks"]) == 2
    assert exec_models == ["flash", "flash"]
    assert rev_models == ["flash", "flash", "flash"]
    assert [r["reviewer"] for r in summary["reviews"]] == ["conformance", "quality", "simplify"]
    assert list((tmp_path / "runtime").rglob("*.lease")) == []


@pytest.mark.skipif(NODE_BIN is None, reason="node binary required")
def test_task_planner_builds_separate_file_briefs_within_token_cap(tmp_path: Path) -> None:
    """Verify flow-cli tasks plan produces separate-file steps and <4k-token briefs."""
    bundle_dir = _seed_valid_multichapter_bundle(tmp_path)
    (tmp_path / "src" / "auth").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src" / "auth" / "tokens.py").write_text(
        "class TokenService:\n    def verify(self, tok: str) -> bool:\n        return bool(tok)\n",
        encoding="utf-8",
    )
    ch2_tasks = bundle_dir / "specs" / "auth-refactor" / "chapters" / "ch02-middleware" / "tasks"
    (ch2_tasks / "t02-slice.md").write_text(
        (ch2_tasks / "t02-slice.md")
        .read_text(encoding="utf-8")
        .replace("read_set: [src/app.py]", "read_set: [src/auth/tokens.py::TokenService]"),
        encoding="utf-8",
    )
    t3 = bundle_dir / "specs" / "auth-refactor" / "chapters" / "ch03-sessions" / "tasks" / "t03-slice.md"
    t3.write_text(
        t3.read_text(encoding="utf-8").replace("depends_on: []", "depends_on: [auth-refactor:ch02-middleware:t02]"),
        encoding="utf-8",
    )

    planned = _run_flow_cli("tasks", "plan", "--flow", "auth-refactor", "--briefs", "--ws", str(tmp_path))
    assert planned["ready_task_count"] >= 1
    assert planned["steps"]
    for step in planned["steps"]:
        assert len(step["tasks"]) <= 4
        for task_group in step["tasks"]:
            brief = task_group["brief"]
            assert brief["approx_tokens"] <= 4000
    assert validate_okf_bundle(bundle_dir) == []


@pytest.mark.parametrize(
    ("files", "expected_snippet"),
    [
        ({"Makefile": "lint:\n\techo ok\ntest:\n\techo ok\n"}, "make test"),
        ({"pyproject.toml": "[tool.ruff]\n[tool.pytest.ini_options]\n"}, "pytest"),
        ({"package.json": json.dumps({"scripts": {"lint": "eslint .", "test": "vitest run"}})}, "npm run test"),
        ({"Cargo.toml": '[package]\nname = "demo"\n'}, "cargo test"),
        ({"go.mod": "module example.com/demo\n"}, "go test ./..."),
        (
            {
                ".agents/setup-state.json": json.dumps(
                    {"workflow_preferences": {"commands": {"lint": "custom-lint", "test": "custom-test"}}}
                )
            },
            "custom-test",
        ),
    ],
)
def test_flow_common_resolve_workspace_commands(
    tmp_path: Path,
    files: dict[str, str],
    expected_snippet: str,
) -> None:
    """Verify resolve_workspace_commands discovers lint and test commands across ecosystems cleanly."""
    for rel_path, content in files.items():
        target = tmp_path / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    task_md = tmp_path / "task.md"
    task_md.write_text("## Verification\n```bash\ncustom-task-check\n```\n", encoding="utf-8")

    resolved = resolve_workspace_commands(tmp_path, [{"path": "task.md"}])
    assert "custom-task-check" in resolved["task_verification"]
    assert any(expected_snippet in cmd for cmd in resolved["recommended"]), resolved


def test_flow_common_run_parallel_bounded_caps_concurrency_and_isolates_errors() -> None:
    """Verify run_parallel_bounded limits active coroutines and returns per-item exceptions cleanly."""
    active = 0
    peak = 0

    async def _worker(idx: int) -> str:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        active -= 1
        if idx == 2:
            raise RuntimeError("boom-2")
        return f"ok-{idx}"

    async def _drive() -> list[Any]:
        return await run_parallel_bounded([0, 1, 2, 3, 4], _worker, max_concurrency=2, return_exceptions=True)

    results = asyncio.run(_drive())
    assert peak <= 2
    assert results[0] == "ok-0"
    assert results[1] == "ok-1"
    assert isinstance(results[2], RuntimeError)
    assert results[3] == "ok-3"
    assert results[4] == "ok-4"


@pytest.mark.skipif(NODE_BIN is None, reason="node binary required")
def test_work_conserving_slot_scheduler_cross_chapter_backfill_and_isolation(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Verify ExecutionSlotScheduler backfills idle slots across chapters and isolates worker crashes."""
    monkeypatch.setenv("FLOW_RUNTIME_DIR", str(tmp_path / "rt"))
    ws = tmp_path / "sched-ws"
    ch1 = ws / ".agents" / "bundles" / "specs" / "sched" / "chapters" / "ch01-alpha" / "tasks"
    ch2 = ws / ".agents" / "bundles" / "specs" / "sched" / "chapters" / "ch02-beta" / "tasks"
    ch3 = ws / ".agents" / "bundles" / "specs" / "sched" / "chapters" / "ch03-other" / "tasks"
    for folder in (ch1, ch2, ch3):
        folder.mkdir(parents=True)
    (ws / "src").mkdir()
    for fname in ("s1.py", "s2.py", "s3.py", "s4.py"):
        (ws / "src" / fname).write_text("X = 1\n", encoding="utf-8")
    (ws / ".agents" / "setup-state.json").write_text(
        '{"setup_status":"complete","bundle_root":".agents/bundles","okf_version":"0.2"}\n',
        encoding="utf-8",
    )
    (ws / ".agents" / "bundles" / "index.md").write_text("---\nokf_version: '0.2'\n---\n\n# Index\n", encoding="utf-8")
    (ws / ".agents" / "bundles" / "specs" / "sched" / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: sched\ntitle: Sched\nstate: active\nhas_chapters: true\n"
        "current_chapter: ch01-alpha\nchapters: [ch01-alpha, ch02-beta, ch03-other]\n---\n\n"
        "- [ ] ch01-alpha\n- [ ] ch02-beta\n- [ ] ch03-other\n",
        encoding="utf-8",
    )
    (ws / ".agents" / "bundles" / "specs" / "sched" / "chapters" / "ch01-alpha" / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: sched\nchapter_id: ch01-alpha\nstate: active\nplanning_status: complete\n---\n\n"
        "- [ ] t01\n- [ ] t02\n",
        encoding="utf-8",
    )
    (ws / ".agents" / "bundles" / "specs" / "sched" / "chapters" / "ch02-beta" / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: sched\nchapter_id: ch02-beta\nstate: pending\nplanning_status: complete\n---\n\n"
        "- [ ] t01\n",
        encoding="utf-8",
    )
    (ws / ".agents" / "bundles" / "specs" / "sched" / "chapters" / "ch03-other" / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: sched\nchapter_id: ch03-other\nstate: active\nplanning_status: complete\n---\n\n"
        "- [-] t01\n",
        encoding="utf-8",
    )
    (ch1 / "t01-slow.md").write_text(
        "---\ntype: Task\nid: sched:ch01-alpha:t01\ntitle: Slow ch1\nstate: pending\n"
        "files: [src/s1.py]\ntests: [tests/test_s1.py]\ndepends_on: []\nestimated_loc: 150\n---\n\nWork.\n",
        encoding="utf-8",
    )
    (ch1 / "t02-crash.md").write_text(
        "---\ntype: Task\nid: sched:ch01-alpha:t02\ntitle: Crash ch1\nstate: pending\n"
        "files: [src/s2.py]\ntests: [tests/test_s2.py]\ndepends_on: []\nestimated_loc: 150\n---\n\nWork.\n",
        encoding="utf-8",
    )
    (ch2 / "t01-fast.md").write_text(
        "---\ntype: Task\nid: sched:ch02-beta:t01\ntitle: Fast ch2\nstate: pending\n"
        "files: [src/s3.py]\ntests: [tests/test_s3.py]\ndepends_on: []\nestimated_loc: 150\n---\n\nWork.\n",
        encoding="utf-8",
    )
    (ch3 / "t01-sibling.md").write_text(
        "---\ntype: Task\nid: sched:ch03-other:t01\ntitle: Sibling\nstate: in_progress\n"
        "claimed_by: ext-worker\nclaimed_at: 2020-01-01T00:00:00.000Z\n"
        "files: [src/s4.py]\ntests: [tests/test_s4.py]\ndepends_on: []\nestimated_loc: 150\n---\n\nWork.\n",
        encoding="utf-8",
    )

    events: list[tuple[str, str, int]] = []
    slow_done = False

    async def _run_group(group: dict[str, Any], worker_id: int) -> dict[str, Any]:
        nonlocal slow_done
        tids = list(group.get("task_ids") or [])
        tid = tids[0]
        events.append(("start", tid, worker_id))
        if tid == "sched:ch01-alpha:t01":
            await asyncio.sleep(0.8)
            slow_done = True
        elif tid == "sched:ch01-alpha:t02":
            await asyncio.sleep(0.01)
            events.append(("crash", tid, worker_id))
            raise RuntimeError("worker transient error")
        else:
            events.append(("ch02_while_ch01_slow", str(not slow_done), worker_id))
            await asyncio.sleep(0.01)
        events.append(("done", tid, worker_id))
        return {
            "status": "completed",
            "commit_deferred_to_coordinator": True,
        }

    pool = WorkerPool(
        plugin_root=REPO_ROOT,
        flow_id="sched",
        workspace=ws,
        workers=2,
        all_ready_chapters=True,
    )
    summary = asyncio.run(pool.run(_run_group))
    assert ("ch02_while_ch01_slow", "True", 1) in events or ("ch02_while_ch01_slow", "True", 0) in events
    assert summary["failed_tasks"] == ["sched:ch01-alpha:t02"]
    assert "sched:ch02-beta:t01" in summary["dispatched_tasks"]

    assert "state: blocked" in (ch1 / "t02-crash.md").read_text(encoding="utf-8")
    assert "state: completed" in (ch1 / "t01-slow.md").read_text(encoding="utf-8")
    assert "state: completed" in (ch2 / "t01-fast.md").read_text(encoding="utf-8")
    ch3_text = (ch3 / "t01-sibling.md").read_text(encoding="utf-8")
    assert "state: in_progress" in ch3_text
    assert "claimed_by: ext-worker" in ch3_text


def test_flow_dual_review_and_spec_planning_crash_isolation_and_quota_fallback(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Verify dual-review quota fallback + seat isolation and per-chapter planner isolation."""
    monkeypatch.setenv("FLOW_RUNTIME_DIR", str(tmp_path / "rt"))
    ws = _seed_valid_multichapter_bundle(tmp_path).parent.parent
    monkeypatch.chdir(ws)

    rev_script = REPO_ROOT / "workflows" / "flow-dual-review" / "workflow.py"
    rev_tree = ast.parse(rev_script.read_text(encoding="utf-8"), str(rev_script))
    rev_code = compile(rev_tree, str(rev_script), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    rev_printed: list[str] = []
    seat_calls: list[tuple[str, str]] = []

    async def rev_agent(
        prompt: str,
        *,
        schema: dict[str, Any],
        role: str = "",
        type_name: str = "self",
        workspace: str = "inherit",
        model: str = "inherit",
    ) -> dict[str, Any]:
        seat_calls.append((role, model))
        low_role = role.lower()
        if ("conformance" in low_role or "correctness" in low_role or "code" in low_role) and model != "flash":
            raise RuntimeError("HTTP 429 rate_limit exhausted")
        if "quality" in low_role or "debloat" in low_role:
            raise RuntimeError("quality reviewer internal crash")
        if schema == SIMPLIFY_SCHEMA:
            return {
                "target": "HEAD~1..HEAD",
                "goal_preserved": "Verify review quota fallback.",
                "verdict": "already_minimal",
                "estimated_net_lines_cut": 0,
                "suppressed": [],
                "cuts": [],
                "kept": ["workflows/flow-dual-review/workflow.py"],
            }
        return {"verdict": "PASS", "findings": []}

    async def fake_with_budget(coro: Any, **_kwargs: Any) -> Any:
        return await coro

    async def fake_parallel(items: list[Any], fn: Callable[[Any], Any]) -> list[Any]:
        return list(await asyncio.gather(*(fn(item) for item in items)))

    rev_ns: dict[str, Any] = {
        "__builtins__": __builtins__,
        "__file__": str(rev_script),
        "args": {
            "git_range": "HEAD~1..HEAD",
            "review_mode": "dual",
            "reviewer_model": "pro",
            "fallback_model": "flash",
            "allow_model_fallback": True,
            "max_concurrency": 2,
            "plugin_root": str(REPO_ROOT),
        },
        "agent": rev_agent,
        "with_budget": fake_with_budget,
        "parallel": fake_parallel,
        "phase": lambda _n: None,
        "log": lambda _m: None,
        "tokens_used": lambda: 100,
        "print": lambda t: rev_printed.append(str(t)),
    }

    async def _drive_rev() -> None:
        coro = eval(rev_code, rev_ns, rev_ns)
        if asyncio.iscoroutine(coro):
            await coro

    asyncio.run(_drive_rev())
    rev_out = json.loads(rev_printed[-1])
    assert rev_out["quota_degraded"] is True
    assert len(rev_out["reports"]) == 3
    assert {r["reviewer"] for r in rev_out["reports"]} == {"conformance", "quality", "simplify"}
    assert any(
        r["reviewer"] == "conformance" and r["verdict"] == "PASS" and r["model_used"] == "flash"
        for r in rev_out["reports"]
    )
    assert any(
        r["reviewer"] == "quality" and r["verdict"] == "NEEDS_WORK" and r["findings"] for r in rev_out["reports"]
    )
    assert any(r["reviewer"] == "simplify" and r["verdict"] == "already_minimal" for r in rev_out["reports"])

    plan_script = REPO_ROOT / "workflows" / "flow-spec-planning" / "workflow.py"
    plan_tree = ast.parse(plan_script.read_text(encoding="utf-8"), str(plan_script))
    plan_code = compile(plan_tree, str(plan_script), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    plan_printed: list[str] = []

    async def plan_agent(
        prompt: str,
        *,
        schema: dict[str, Any],
        role: str = "",
        type_name: str = "self",
        workspace: str = "inherit",
        model: str = "inherit",
    ) -> dict[str, Any]:
        if "ch03-sessions" in role:
            raise RuntimeError("planner ch03 crash")
        return {"files_written": [], "task_summaries": ["ok"], "root_spec_issues": []}

    plan_ns: dict[str, Any] = {
        "__builtins__": __builtins__,
        "__file__": str(plan_script),
        "args": {
            "flow_id": "auth-refactor",
            "chapters": [
                {"id": "ch02-middleware", "title": "Middleware", "brief": "Auth"},
                {"id": "ch03-sessions", "title": "Sessions", "brief": "Sessions"},
            ],
            "planner_mode": "per_chapter",
            "mode": "plan_only",
            "planner_model": "pro",
            "max_concurrency": 2,
            "plugin_root": str(REPO_ROOT),
        },
        "agent": plan_agent,
        "with_budget": fake_with_budget,
        "parallel": fake_parallel,
        "phase": lambda _n: None,
        "log": lambda _m: None,
        "tokens_used": lambda: 100,
        "print": lambda t: plan_printed.append(str(t)),
    }

    async def _drive_plan() -> None:
        coro = eval(plan_code, plan_ns, plan_ns)
        if asyncio.iscoroutine(coro):
            await coro

    asyncio.run(_drive_plan())
    plan_out = json.loads(plan_printed[-1])
    by_ch = {c["chapter_id"]: c for c in plan_out["chapters"]}
    assert by_ch["ch02-middleware"]["degraded_reason"] is None
    assert "planner failed" in (by_ch["ch03-sessions"]["degraded_reason"] or "")


@pytest.mark.skipif(NODE_BIN is None, reason="node binary required")
def test_bundle_graph_linter_and_tristate_claim_corrector(tmp_path: Path) -> None:
    """Verify BundleGraphLinter duplicate detection and ClaimConflictError enforcement."""
    assert NODE_BIN is not None
    bundle = tmp_path / ".agents" / "bundles"
    (bundle / "knowledge" / "domains").mkdir(parents=True)
    (bundle / "knowledge" / "patterns").mkdir(parents=True)
    (bundle / "index.md").write_text("---\nokf_version: '0.2'\n---\n\n# Root\n", encoding="utf-8")
    shared_claim = "The payment gateway retries failed webhooks every 30 seconds up to five times."
    (bundle / "knowledge" / "domains" / "payments.md").write_text(
        f"---\ntype: Domain\ntitle: Payments\n---\n\n<!-- truth: start -->\n{shared_claim}\n<!-- truth: end -->\n",
        encoding="utf-8",
    )
    (bundle / "knowledge" / "patterns" / "webhooks.md").write_text(
        f"---\ntype: Pattern\ntitle: Payments\n---\n\n{shared_claim}\n\nSee [[MissingConcept]] for details.\n",
        encoding="utf-8",
    )

    graph_uri = (REPO_ROOT / "sidecars" / "studio" / "knowledge" / "bundle-graph.mjs").as_uri()
    bundle_json = json.dumps(str(bundle))
    root_json = json.dumps(str(tmp_path))
    claim_json = json.dumps(shared_claim)
    payments_json = json.dumps(str(bundle / "knowledge" / "domains" / "payments.md"))
    js = (
        "import fs from 'node:fs';"
        "import { BundleGraph, BundleGraphLinter, TriStateClaimCorrector, ClaimConflictError }"
        f" from {json.dumps(graph_uri)};"
        f"const paymentsPath = {payments_json};"
        f"const graph = BundleGraph.load({bundle_json}, {{ workspaceRoot: {root_json} }});"
        "const lint = BundleGraphLinter.lint(graph);"
        f"const stalePlan = TriStateClaimCorrector.plan(graph, {{ claim: {claim_json},"
        " replacement: 'Webhooks retry every 45 seconds.', canonicalPath: 'knowledge/domains/payments.md' });"
        "const originalPayments = fs.readFileSync(paymentsPath, 'utf8');"
        "fs.writeFileSync(paymentsPath, originalPayments + '\\n<!-- concurrent edit -->\\n', 'utf8');"
        "let threwConflict = false;"
        "try { TriStateClaimCorrector.apply(stalePlan, { dryRun: false }); }"
        " catch (e) { threwConflict = e instanceof ClaimConflictError; }"
        "fs.writeFileSync(paymentsPath, originalPayments, 'utf8');"
        f"const freshGraph = BundleGraph.load({bundle_json}, {{ workspaceRoot: {root_json} }});"
        f"const plan = TriStateClaimCorrector.plan(freshGraph, {{ claim: {claim_json},"
        " replacement: 'Webhooks retry every 60 seconds.', canonicalPath: 'knowledge/domains/payments.md' });"
        "const applied = TriStateClaimCorrector.apply(plan, { dryRun: false });"
        "process.stdout.write(JSON.stringify({ lint, threwConflict, applied }) + '\\n');"
    )
    proc = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", js],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["lint"]["wanted_concepts"]
    assert out["lint"]["duplicate_candidates"]
    assert out["threwConflict"] is True
    assert len(out["applied"]["written_files"]) == 2
    assert "60 seconds" in (bundle / "knowledge" / "domains" / "payments.md").read_text(encoding="utf-8")


@pytest.mark.skipif(NODE_BIN is None, reason="node binary required")
def test_workspace_sync_bundle_migrator_and_closeout(tmp_path: Path) -> None:
    """Verify WorkspaceSync commit-message closeout, WorkspaceBundleMigrator, and SpecCloseout archive."""
    assert NODE_BIN is not None
    git_kw: dict[str, Any] = {"cwd": tmp_path, "check": True, "capture_output": True, "text": True, "encoding": "utf-8"}
    subprocess.run(["git", "init"], **git_kw)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], **git_kw)
    subprocess.run(["git", "config", "user.name", "Dev User"], **git_kw)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], **git_kw)

    bundle = tmp_path / ".agents" / "bundles"
    spec_dir = bundle / "specs" / "demo-flow"
    (spec_dir / "tasks").mkdir(parents=True)
    setup_payload = {
        "setup_status": "complete",
        "bundle_root": ".agents/bundles",
        "workflow_preferences": {"ignore_policy": "shared"},
    }
    (tmp_path / ".agents" / "setup-state.json").write_text(json.dumps(setup_payload), encoding="utf-8")
    (bundle / "index.md").write_text("---\nokf_version: '0.2'\n---\n\n# Root\n", encoding="utf-8")
    (spec_dir / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: demo-flow\ntitle: Demo Flow\nstate: active\nhas_chapters: false\n---\n\n"
        "- [ ] t01 — Implement handler (tasks/t01-handler.md)\n",
        encoding="utf-8",
    )
    (spec_dir / "tasks" / "t01-handler.md").write_text(
        "---\ntype: Task\nid: demo-flow:t01\ntitle: Implement handler\nstate: in_progress\n"
        "claimed_by: coordinator:1\nclaimed_at: 2020-01-01T00:00:00Z\nfiles: [app.py]\ntests: []\n"
        "---\n\n## Objective & Scope Boundary\nHandler.\n## Verification\npytest\n",
        encoding="utf-8",
    )
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], **git_kw)
    subprocess.run(["git", "commit", "-m", "feat(demo-flow:t01): add app handler"], **git_kw)

    sync_uri = (REPO_ROOT / "sidecars" / "studio" / "spec" / "workspace-sync.mjs").as_uri()
    mig_uri = (REPO_ROOT / "sidecars" / "studio" / "spec" / "bundle-migrator.mjs").as_uri()
    close_uri = (REPO_ROOT / "sidecars" / "studio" / "spec" / "spec-closeout.mjs").as_uri()
    js = (
        f"import {{ WorkspaceSync }} from {json.dumps(sync_uri)};"
        f"import {{ WorkspaceBundleMigrator }} from {json.dumps(mig_uri)};"
        f"import {{ SpecCloseout }} from {json.dumps(close_uri)};"
        f"const ws = {json.dumps(str(tmp_path))};"
        "const syncRes = await new WorkspaceSync(ws).run({ flowId: 'demo-flow', local: true });"
        "const audit = new WorkspaceBundleMigrator(ws).audit();"
        "const closeRes = new SpecCloseout(ws).run('demo-flow', { apply: true, keep: true });"
        "process.stdout.write(JSON.stringify({ syncRes, audit, closeRes }) + '\\n');"
    )
    proc = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", js],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["syncRes"]["closed_tasks"][0]["task_id"] == "demo-flow:t01"
    assert out["closeRes"]["ok"] is True
    assert out["closeRes"]["verified"]["by"] == "agent:flow-closeout"
    assert (bundle / "log.md").is_file()
    assert (bundle / "specs" / "index.md").is_file()


@pytest.mark.skipif(NODE_BIN is None, reason="node binary required")
@pytest.mark.parametrize(
    ("mode", "expected_ids", "expected_mode"),
    (
        ("simplify", ["simplify"], "simplify"),
        ("dual", ["conformance", "quality", "simplify"], "dual"),
        ("committee", ["committee-architecture", "committee-correctness", "committee-operations"], "committee"),
        ("single", ["combined"], "single"),
    ),
)
def test_review_roster_modes_and_cards(
    tmp_path: Path,
    mode: str,
    expected_ids: list[str],
    expected_mode: str,
) -> None:
    """Verify ReviewRoster.plan returns explicit cards and subtraction seats across all review modes."""
    assert NODE_BIN is not None
    roster_uri = (REPO_ROOT / "sidecars" / "studio" / "spec" / "review-roster.mjs").as_uri()
    js = (
        f"import {{ ReviewRoster }} from {json.dumps(roster_uri)};"
        f"const plan = ReviewRoster.plan({json.dumps(str(tmp_path))}, {{ mode: {json.dumps(mode)} }});"
        "process.stdout.write(JSON.stringify(plan) + '\\n');"
    )
    proc = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", js],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    plan = json.loads(proc.stdout.strip().splitlines()[-1])
    assert plan["mode"] == expected_mode
    assert [r["id"] for r in plan["reviewers"]] == expected_ids
    assert all(r.get("card") for r in plan["reviewers"])
    if mode in ("simplify", "dual"):
        simplify_seat = next(r for r in plan["reviewers"] if r["id"] == "simplify")
        assert simplify_seat["card"] == "templates/agent/simplify-card.md"
    if mode == "committee":
        ops_seat = next(r for r in plan["reviewers"] if r["id"] == "committee-operations")
        assert "deleted or deferred" in ops_seat["reason"]

    if mode == "simplify":
        cli_plan = _run_flow_cli("review", "plan", "--mode", "simplify", "--root", str(tmp_path))
        assert cli_plan["mode"] == "simplify"
        assert [r["id"] for r in cli_plan["reviewers"]] == ["simplify"]


@pytest.mark.skipif(NODE_BIN is None, reason="node binary required")
def test_flow_dual_review_standalone_simplify_mode(tmp_path: Path, monkeypatch: Any) -> None:
    """Verify flow-dual-review runs standalone subtraction-only simplify reviews with SIMPLIFY_SCHEMA."""
    monkeypatch.setenv("FLOW_RUNTIME_DIR", str(tmp_path / "rt"))
    ws = _seed_valid_multichapter_bundle(tmp_path).parent.parent
    monkeypatch.chdir(ws)

    rev_script = REPO_ROOT / "workflows" / "flow-dual-review" / "workflow.py"
    rev_tree = ast.parse(rev_script.read_text(encoding="utf-8"), str(rev_script))
    rev_code = compile(rev_tree, str(rev_script), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    printed: list[str] = []
    captured: list[tuple[str, dict[str, Any], str]] = []

    async def fake_agent(
        prompt: str,
        *,
        schema: dict[str, Any],
        role: str = "",
        type_name: str = "self",
        workspace: str = "inherit",
        model: str = "inherit",
    ) -> dict[str, Any]:
        captured.append((prompt, schema, role))
        return {
            "target": "HEAD~1..HEAD",
            "goal_preserved": "Keep webhook retry semantics without extra wrapper layer.",
            "verdict": "cuts_found",
            "estimated_net_lines_cut": 18,
            "suppressed": [],
            "cuts": [
                {
                    "id": "CUT-1",
                    "category": "equivalent",
                    "action": "inline",
                    "location": "src/retry.py:12-29",
                    "estimated_net_lines": 18,
                    "proof": "git grep -n -F RetryWrapper returned 1 call site.",
                    "why_unearned": "Single-caller pass-through wrapper adds no state or boundary.",
                    "cost_of_cut": "None.",
                    "replacement": "Call backoff() directly.",
                }
            ],
            "kept": ["src/webhook.py: signature verification"],
        }

    async def fake_with_budget(coro: Any, **_kwargs: Any) -> Any:
        return await coro

    async def fake_parallel(items: list[Any], fn: Callable[[Any], Any]) -> list[Any]:
        return list(await asyncio.gather(*(fn(item) for item in items)))

    ns: dict[str, Any] = {
        "__builtins__": __builtins__,
        "__file__": str(rev_script),
        "args": {
            "git_range": "HEAD~1..HEAD",
            "review_mode": "simplify",
            "goal": "Keep webhook retry semantics without extra wrapper layer.",
            "reviewer_model": "flash",
            "plugin_root": str(REPO_ROOT),
        },
        "agent": fake_agent,
        "with_budget": fake_with_budget,
        "parallel": fake_parallel,
        "phase": lambda _n: None,
        "log": lambda _m: None,
        "tokens_used": lambda: 42,
        "print": lambda t: printed.append(str(t)),
    }

    async def _drive() -> None:
        coro = eval(rev_code, ns, ns)
        if asyncio.iscoroutine(coro):
            await coro

    asyncio.run(_drive())
    out = json.loads(printed[-1])
    assert out["review_mode"] == "simplify"
    assert out["git_status_unchanged"] is True
    assert len(captured) == 1
    prompt_text, schema_arg, role_arg = captured[0]
    assert schema_arg == SIMPLIFY_SCHEMA
    assert "simplify-card.md" in prompt_text
    assert "Keep webhook retry semantics without extra wrapper layer." in prompt_text
    assert "git grep -n -F" in prompt_text
    assert "Simplify" in role_arg
    assert out["reports"][0]["verdict"] == "cuts_found"
    assert out["reports"][0]["estimated_net_lines_cut"] == 18


@pytest.mark.skipif(NODE_BIN is None, reason="node binary required")
def test_spec_closeout_prepends_archive_entry_after_heading(tmp_path: Path) -> None:
    """Verify SpecCloseout prepends newest archive log entry right under the Bundle Log heading."""
    assert NODE_BIN is not None
    git_kw: dict[str, Any] = {"cwd": tmp_path, "check": True, "capture_output": True, "text": True, "encoding": "utf-8"}
    subprocess.run(["git", "init"], **git_kw)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], **git_kw)
    subprocess.run(["git", "config", "user.name", "Dev User"], **git_kw)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], **git_kw)

    bundle = tmp_path / ".agents" / "bundles"
    spec_dir = bundle / "specs" / "alpha-done"
    (spec_dir / "tasks").mkdir(parents=True)
    (tmp_path / ".agents" / "setup-state.json").write_text(
        json.dumps({"setup_status": "complete", "bundle_root": ".agents/bundles"}),
        encoding="utf-8",
    )
    (bundle / "index.md").write_text("---\nokf_version: '0.2'\n---\n\n# Root\n", encoding="utf-8")
    (bundle / "log.md").write_text(
        "# Bundle Log\n\n- 2026-01-01 **archive**: `older-flow` — Older entry (verified at `abc1234`)\n",
        encoding="utf-8",
    )
    (spec_dir / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: alpha-done\ntitle: Alpha Done\nstate: completed\nhas_chapters: false\n---\n\n"
        "- [x] t01 — Done\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "-A"], **git_kw)
    subprocess.run(["git", "commit", "-m", "seed alpha-done"], **git_kw)

    close_uri = (REPO_ROOT / "sidecars" / "studio" / "spec" / "spec-closeout.mjs").as_uri()
    js = (
        f"import {{ SpecCloseout }} from {json.dumps(close_uri)};"
        f"const res = new SpecCloseout({json.dumps(str(tmp_path))}).run('alpha-done', {{ apply: true, keep: true }});"
        "process.stdout.write(JSON.stringify(res) + '\\n');"
    )
    proc = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", js],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert json.loads(proc.stdout.strip().splitlines()[-1])["ok"] is True
    log_text = (bundle / "log.md").read_text(encoding="utf-8")
    alpha_pos = log_text.index("`alpha-done`")
    older_pos = log_text.index("`older-flow`")
    heading_pos = log_text.index("# Bundle Log")
    assert heading_pos < alpha_pos < older_pos


def test_flow_spec_planning_references_simplify_card() -> None:
    """Verify flow-spec-planning passes templates/agent/simplify-card.md into independent spec review."""
    source = (REPO_ROOT / "workflows" / "flow-spec-planning" / "workflow.py").read_text(encoding="utf-8")
    assert "simplify-card.md" in source
    assert "simplify_card_path" in source
