"""Tests for spec closeout, spec mutation locking, task matching, review ranges, and reserved-file migration."""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from tools.validate import REPO_ROOT

NODE_BIN = shutil.which("node")
SPEC_DIR = REPO_ROOT / "sidecars" / "studio" / "spec"
ENGINE_URI = (SPEC_DIR / "spec-engine.mjs").as_uri()
CLOSEOUT_URI = (SPEC_DIR / "spec-closeout.mjs").as_uri()
ROSTER_URI = (SPEC_DIR / "review-roster.mjs").as_uri()
MIGRATOR_URI = (SPEC_DIR / "bundle-migrator.mjs").as_uri()
FLOW_BIN = REPO_ROOT / "bin" / "flow.mjs"

pytestmark = pytest.mark.skipif(NODE_BIN is None, reason="node binary required")


def _node(js: str, *, cwd: Path | None = None) -> Any:
    assert NODE_BIN is not None
    proc = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", js],
        cwd=str(cwd or REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout.strip()


def _init_repo(root: Path) -> None:
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "dev@example.com")
    _git(root, "config", "user.name", "Dev User")
    _git(root, "config", "commit.gpgsign", "false")


def _bundle(root: Path) -> Path:
    bundle = root / ".agents" / "bundles"
    (bundle / "specs").mkdir(parents=True)
    (root / ".agents" / "setup-state.json").write_text(
        json.dumps(
            {
                "setup_status": "complete",
                "bundle_root": ".agents/bundles",
                "okf_version": "0.3",
                "workflow_preferences": {"ignore_policy": "shared"},
            }
        ),
        encoding="utf-8",
    )
    (bundle / "index.md").write_text("---\nokf_version: '0.3'\n---\n\n# Root\n", encoding="utf-8")
    return bundle


def _task(path: Path, task_id: str, title: str, state: str, extra: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntype: Task\nid: {task_id}\ntitle: {title}\nstate: {state}\n{extra}"
        "files: [src/app.py]\ntests: []\n---\n\n## Objective & Scope Boundary\nWork.\n",
        encoding="utf-8",
    )


def _snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        p.relative_to(root).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".git" not in p.relative_to(root).parts
    }


def _chaptered_spec(bundle: Path) -> Path:
    spec_dir = bundle / "specs" / "big-flow"
    (spec_dir / "spec.md").parent.mkdir(parents=True)
    (spec_dir / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: big-flow\ntitle: Big Flow\nstate: active\nstatus: draft\nhas_chapters: true\n"
        "verified_by: human:old\nverified_at: 2026-01-01T00:00:00Z\n---\n\n# Big Flow\n\n"
        "- [ ] [ch01-core](chapters/ch01-core/spec.md) — Core\n"
        "- [-] [ch02-later](chapters/ch02-later/spec.md) — Later\n",
        encoding="utf-8",
    )
    chapters = spec_dir / "chapters"
    (chapters / "ch01-core").mkdir(parents=True)
    (chapters / "ch02-later").mkdir(parents=True)
    (chapters / "index.md").write_text(
        "# Chapters\n\n| Chapter | State |\n| --- | --- |\n"
        "| [ch01-core](ch01-core/spec.md) | active |\n"
        "| [ch02-later](ch02-later/spec.md) | deferred |\n",
        encoding="utf-8",
    )
    (chapters / "ch01-core" / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: big-flow\nchapter_id: ch01-core\nstate: active\n---\n\n"
        "- [x] [t01](tasks/t01-base.md) — Base\n",
        encoding="utf-8",
    )
    _task(chapters / "ch01-core" / "tasks" / "t01-base.md", "big-flow:ch01:t01", "Base", "completed")
    (chapters / "ch02-later" / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: big-flow\nchapter_id: ch02-later\nstate: deferred\n"
        'deferred_by: user\ndeferred_reason: "Follow-up"\n---\n\n'
        "- [ ] [t01](tasks/t01-next.md) — Next\n",
        encoding="utf-8",
    )
    _task(chapters / "ch02-later" / "tasks" / "t01-next.md", "big-flow:ch02:t01", "Next", "pending")
    return spec_dir


def test_closeout_dry_run_writes_nothing_and_apply_completes_chapters(tmp_path: Path) -> None:
    """Closeout reports without writing, then stamps OKF v0.3 `verified` and completes live chapters."""
    bundle = _bundle(tmp_path)
    spec_dir = _chaptered_spec(bundle)
    before = _snapshot(tmp_path)
    listing_before = sorted(str(p) for p in tmp_path.rglob("*"))

    dry = _node(
        f"import {{ SpecCloseout }} from {json.dumps(CLOSEOUT_URI)};"
        f"const res = new SpecCloseout({json.dumps(str(tmp_path))}).run('big-flow', {{ verifiedBy: 'HUMAN:Dev' }});"
        "process.stdout.write(JSON.stringify(res) + '\\n');"
    )
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert dry["updated_files"] == []
    assert dry["chapters_completed"] == ["ch01-core"]
    assert _snapshot(tmp_path) == before
    assert sorted(str(p) for p in tmp_path.rglob("*")) == listing_before

    res = _node(
        f"import {{ SpecCloseout }} from {json.dumps(CLOSEOUT_URI)};"
        f"const res = new SpecCloseout({json.dumps(str(tmp_path))})"
        ".run('big-flow', { apply: true, keep: true, verifiedBy: 'HUMAN:Dev' });"
        "process.stdout.write(JSON.stringify(res) + '\\n');"
    )
    assert res["ok"] is True
    assert res["verified"]["by"] == "human:Dev"
    root = (spec_dir / "spec.md").read_text(encoding="utf-8")
    assert "verified_by" not in root
    assert "verified_at" not in root
    assert "  - by: human:old\n" in root
    assert "  - by: human:Dev\n" in root
    assert root.index("human:old") < root.index("human:Dev")
    assert "\nstate: completed\n" in root
    assert "\nstatus: stable\n" in root
    assert "- [x] [ch01-core](chapters/ch01-core/spec.md)" in root
    assert "- [-] [ch02-later](chapters/ch02-later/spec.md)" in root
    ch01 = (spec_dir / "chapters" / "ch01-core" / "spec.md").read_text(encoding="utf-8")
    ch02 = (spec_dir / "chapters" / "ch02-later" / "spec.md").read_text(encoding="utf-8")
    assert "\nstate: completed\n" in ch01
    assert "\nstate: deferred\n" in ch02
    index = (spec_dir / "chapters" / "index.md").read_text(encoding="utf-8")
    assert "| [ch01-core](ch01-core/spec.md) | completed |" in index
    assert "| [ch02-later](ch02-later/spec.md) | deferred |" in index
    assert ".agents/bundles/specs/big-flow/chapters/index.md" in res["updated_files"]
    assert not list((bundle / "specs").glob(".flow-spec.lock*"))


def test_closeout_cli_defaults_to_agent_verifier(tmp_path: Path) -> None:
    """CLI closeout never stamps the Git identity as `human:` and keeps a task-less spec completed."""
    assert NODE_BIN is not None
    _init_repo(tmp_path)
    bundle = _bundle(tmp_path)
    spec_dir = bundle / "specs" / "done"
    spec_dir.mkdir()
    (spec_dir / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: done\ntitle: Done\nstate: active\nhas_chapters: false\n---\n\n# Done\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [NODE_BIN, str(FLOW_BIN), "spec", "closeout", "done", "--apply", "--keep", "--json", "--root", str(tmp_path)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert json.loads(proc.stdout)["verified"]["by"] == "agent:flow-closeout"
    text = (spec_dir / "spec.md").read_text(encoding="utf-8")
    assert "  - by: agent:flow-closeout\n" in text
    assert "dev@example.com" not in text
    assert "\nstate: completed\n" in text

    norm = _node(
        f"import {{ normalizeVerifier }} from {json.dumps(CLOSEOUT_URI)};"
        "const out = { none: normalizeVerifier(null), blank: normalizeVerifier('  '),"
        " agent: normalizeVerifier('Agent: ci-bot'), human: normalizeVerifier(' human:Dev ') };"
        "try { normalizeVerifier('Human:'); out.empty = 'accepted'; } catch (err) { out.empty = err.message; }"
        "process.stdout.write(JSON.stringify(out) + '\\n');"
    )
    assert norm["none"] == norm["blank"] == "agent:flow-closeout"
    assert norm["agent"] == "agent:ci-bot"
    assert norm["human"] == "human:Dev"
    assert "names no actor id" in norm["empty"]


def _flat_spec(bundle: Path, count: int, *, flow_id: str = "par-flow") -> Path:
    spec_dir = bundle / "specs" / flow_id
    lines = "".join(f"- [ ] t{i:02d} — Task {i} (tasks/t{i:02d}-work.md)\n" for i in range(1, count + 1))
    (spec_dir / "tasks").mkdir(parents=True)
    (spec_dir / "spec.md").write_text(
        f"---\ntype: Spec\nflow_id: {flow_id}\ntitle: Parallel\nstate: planned\nhas_chapters: false\n---\n\n"
        f"# Parallel\n\n## 5. Implementation Plan\n\n{lines}",
        encoding="utf-8",
    )
    for i in range(1, count + 1):
        _task(spec_dir / "tasks" / f"t{i:02d}-work.md", f"{flow_id}:t{i:02d}", f"Task {i}", "pending")
    return spec_dir


def test_parallel_claim_and_complete_lose_no_updates(tmp_path: Path) -> None:
    """Parallel processes claiming and completing tasks in shared spec files serialize on the lockfile."""
    assert NODE_BIN is not None
    bundle = _bundle(tmp_path)
    count = 8
    spec_dir = _flat_spec(bundle, count)
    for task_path in (spec_dir / "tasks").glob("*.md"):
        task_path.write_text(task_path.read_text().replace("src/app.py", f"src/{task_path.stem}.py"), encoding="utf-8")
    inline_dir = bundle / "specs" / "inline-flow"
    inline_dir.mkdir()
    (inline_dir / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: inline-flow\ntitle: Inline\nstate: planned\nhas_chapters: false\n---\n\n"
        "# Inline\n\n" + "".join(f"- [ ] Item {i}\n" for i in range(1, count + 1)),
        encoding="utf-8",
    )
    go = tmp_path / "go"
    worker = (
        "import fs from 'node:fs';"
        f"import {{ SpecEngine }} from {json.dumps(ENGINE_URI)};"
        "const [ws, id, sha, go] = process.argv.slice(1);"
        "const cell = new Int32Array(new SharedArrayBuffer(4));"
        "while (!fs.existsSync(go)) Atomics.wait(cell, 0, 0, 1);"
        "const engine = new SpecEngine({ workspacePath: ws, lockTimeoutMs: 60000 });"
        "for (let round = 0; round < 4; round += 1) {"
        "  engine.claimTasks({ flowId: 'inline-flow', taskIds: [id] });"
        "  engine.completeTasks({ flowId: 'inline-flow', completions: [{ taskId: id, status: 'blocked' }] });"
        "  engine.claimTasks({ flowId: 'par-flow', taskIds: [id], claimedBy: `w-${id}` });"
        "  engine.releaseClaim({ flowId: 'par-flow', taskId: id, claimedBy: `w-${id}` });"
        "}"
        "engine.completeTasks({ flowId: 'inline-flow', completions: [{ taskId: id, commit: sha }] });"
        "engine.claimTasks({ flowId: 'par-flow', taskIds: [id], claimedBy: `w-${id}` });"
        "engine.completeTasks({ flowId: 'par-flow', claimedBy: `w-${id}`, completions: [{ taskId: id, commit:sha }] });"
    )
    procs = [
        subprocess.Popen(
            [NODE_BIN, "--input-type=module", "-e", worker, str(tmp_path), f"t{i:02d}", f"abc{i:04x}", str(go)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for i in range(1, count + 1)
    ]
    time.sleep(0.5)
    go.write_text("go\n", encoding="utf-8")
    for proc in procs:
        _, err = proc.communicate(timeout=120)
        assert proc.returncode == 0, err

    spec_text = (spec_dir / "spec.md").read_text(encoding="utf-8")
    inline_text = (inline_dir / "spec.md").read_text(encoding="utf-8")
    for i in range(1, count + 1):
        assert f"- [x] [abc{i:04x}] t{i:02d} — Task {i}" in spec_text
        assert f"- [x] [abc{i:04x}] Item {i}\n" in inline_text
        worksheet = (spec_dir / "tasks" / f"t{i:02d}-work.md").read_text(encoding="utf-8")
        assert "\nstate: completed\n" in worksheet
        assert "\nclaimed_by: null\n" in worksheet
    assert spec_text.count("(tasks/t01-work.md)") == 1
    assert "\nstate: completed\n" in spec_text
    assert "\nstate: completed\n" in inline_text
    assert not list((bundle / "specs").glob(".flow-spec.lock*"))


def _lock_script(ws: Path, body: str, *, timeout_ms: int = 400, stale_ms: int = 60000) -> Any:
    return _node(
        "import fs from 'node:fs'; import os from 'node:os';"
        f"import {{ SpecEngine }} from {json.dumps(ENGINE_URI)};"
        f"const ws = {json.dumps(str(ws))};"
        f"const lockPath = {json.dumps(str(ws / '.agents' / 'bundles' / 'specs' / '.flow-spec.lock'))};"
        f"const engine = new SpecEngine({{ workspacePath: ws, lockTimeoutMs: {timeout_ms}, lockStaleMs: {stale_ms} }});"
        "const attempt = (fn) => {"
        "  try { return { ok: true, value: fn() }; } catch (err) { return { ok: false, error: err.message }; }"
        "};"
        "const owner = (pid, hostname, acquired_at, token) => JSON.stringify({ pid, hostname, acquired_at, token });"
        "const OLD = '2020-01-01T00:00:00Z';"
        "const NOW = new Date().toISOString();"
        "const age = (p) => fs.utimesSync(p, new Date(OLD), new Date(OLD));"
        f"{body}"
    )


def test_stale_locks_are_recovered_and_fresh_locks_are_kept(tmp_path: Path) -> None:
    """Dead-owner and expired locks are recovered; fresh locks and live `.recover` locks are never removed."""
    assert NODE_BIN is not None
    bundle = _bundle(tmp_path)
    _flat_spec(bundle, 2)
    dead = subprocess.Popen([NODE_BIN, "-e", ""])
    dead.wait()

    out = _lock_script(
        tmp_path,
        f"fs.writeFileSync(lockPath, owner({dead.pid}, os.hostname(), NOW, 'dead'));"
        "const deadPid = attempt(() => engine.claimTasks({ flowId: 'par-flow', taskIds: ['t01'] }).claimed);"
        "const deadGone = !fs.existsSync(lockPath);"
        "fs.writeFileSync(lockPath, owner(1, 'elsewhere', OLD, 'old'));"
        "age(lockPath);"
        "const expired = attempt(() => engine.releaseClaim({ flowId: 'par-flow', taskId: 't01' }).released);"
        "const expiredGone = !fs.existsSync(lockPath);"
        "const fresh = owner(1, 'elsewhere', NOW, 'fresh');"
        "fs.writeFileSync(lockPath, fresh);"
        "const blocked = attempt(() => engine.claimTasks({ flowId: 'par-flow', taskIds: ['t02'] }));"
        "const freshKept = fs.readFileSync(lockPath, 'utf8') === fresh;"
        "fs.writeFileSync(lockPath, owner(1, 'elsewhere', OLD, 'old2'));"
        "age(lockPath);"
        "const recover = owner(process.pid, os.hostname(), NOW, 'peer');"
        "fs.writeFileSync(lockPath + '.recover', recover);"
        "const contended = attempt(() => engine.syncChecklists({ flowId: 'par-flow' }));"
        "const recoverKept = fs.readFileSync(lockPath + '.recover', 'utf8') === recover;"
        "fs.rmSync(lockPath + '.recover'); fs.rmSync(lockPath);"
        "const realWrite = fs.writeSync;"
        "fs.writeSync = () => { throw new Error('disk full'); };"
        "const failedWrite = attempt(() => engine.claimTasks({ flowId: 'par-flow', taskIds: ['t02'] }));"
        "fs.writeSync = realWrite;"
        "const cleanedAfterFailure = !fs.existsSync(lockPath);"
        "process.stdout.write(JSON.stringify({ deadPid, deadGone, expired, expiredGone, blocked, freshKept,"
        " contended, recoverKept, failedWrite, cleanedAfterFailure }) + '\\n');",
    )
    assert out["deadPid"] == {"ok": True, "value": ["par-flow:t01"]}
    assert out["deadGone"] is True
    assert out["expired"] == {"ok": True, "value": True}
    assert out["expiredGone"] is True
    assert out["blocked"]["ok"] is False
    assert "Timed out after 400ms waiting for spec lock" in out["blocked"]["error"]
    assert "pid 1 on elsewhere" in out["blocked"]["error"]
    assert out["freshKept"] is True
    assert out["contended"]["ok"] is False
    assert out["recoverKept"] is True
    assert out["failedWrite"] == {"ok": False, "error": "disk full"}
    assert out["cleanedAfterFailure"] is True
    assert "\nstate: pending\n" in (bundle / "specs" / "par-flow" / "tasks" / "t02-work.md").read_text(encoding="utf-8")


def test_complete_tasks_rejects_unknown_status_before_writing(tmp_path: Path) -> None:
    """`completeTasks` accepts `completed` / `blocked` and throws on anything else without partial writes."""
    bundle = _bundle(tmp_path)
    spec_dir = _flat_spec(bundle, 2)
    before = _snapshot(tmp_path)
    out = _lock_script(
        tmp_path,
        "const bad = attempt(() => engine.completeTasks({ flowId: 'par-flow',"
        " completions: [{ taskId: 't01' }, { taskId: 't02', status: 'done' }] }));"
        "const blocked = engine.completeTasks({ flowId: 'par-flow',"
        " completions: [{ taskId: 't02', status: 'Blocked', blocked_reason: 'waiting' }] });"
        "process.stdout.write(JSON.stringify({ bad, blocked }) + '\\n');",
    )
    assert out["bad"]["ok"] is False
    assert "Unsupported completion status 'done' for task 't02'" in out["bad"]["error"]
    assert "completed, blocked" in out["bad"]["error"]
    assert out["blocked"]["blocked"] == ["par-flow:t02"]
    assert "\nstate: pending\n" in (spec_dir / "tasks" / "t01-work.md").read_text(encoding="utf-8")
    t01 = spec_dir / "tasks" / "t01-work.md"
    assert before[".agents/bundles/specs/par-flow/tasks/t01-work.md"] == (t01.read_bytes(), t01.stat().st_mtime_ns)
    assert "\nstate: blocked\n" in (spec_dir / "tasks" / "t02-work.md").read_text(encoding="utf-8")


def test_skipped_spec_dirs_ignore_archive_and_hidden(tmp_path: Path) -> None:
    """`archive/` and dot-directories under `specs/` are not reported as missing `spec.md`."""
    bundle = _bundle(tmp_path)
    _flat_spec(bundle, 1)
    (bundle / "specs" / "archive" / "old").mkdir(parents=True)
    (bundle / "specs" / ".cache").mkdir()
    (bundle / "specs" / "idea-only").mkdir()
    (bundle / "specs" / "idea-only" / "prd.md").write_text("# Idea\n", encoding="utf-8")
    (bundle / "specs" / "empty").mkdir()
    out = _lock_script(tmp_path, "process.stdout.write(JSON.stringify(engine.skippedSpecDirs()) + '\\n');")
    assert [(d["flow_id"], d["reason"]) for d in out] == [("empty", "no_spec"), ("idea-only", "prd_only")]


def test_task_ids_match_on_exact_boundaries_and_backticks(tmp_path: Path) -> None:
    """`t1` never matches `t10`, and backticked checklist ids sync without duplicate lines."""
    bundle = _bundle(tmp_path)
    spec_dir = bundle / "specs" / "ids"
    (spec_dir / "spec.md").parent.mkdir(parents=True)
    (spec_dir / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: ids\ntitle: Ids\nstate: planned\nhas_chapters: false\n---\n\n# Ids\n\n"
        "## 5. Implementation Plan\n\n"
        "- [ ] `t10` — Beta\n"
        "- [ ] `t1` — Alpha\n",
        encoding="utf-8",
    )
    _task(spec_dir / "tasks" / "t1-alpha.md", "ids:t1", "Alpha", "pending")
    _task(spec_dir / "tasks" / "t10-beta.md", "ids:t10", "Beta", "pending")
    out = _lock_script(
        tmp_path,
        "const res = engine.completeTasks({ flowId: 'ids', completions: [{ taskId: 't1', commit: 'abcdef1' }] });"
        "const byPath = engine.claimTasks({ flowId: 'ids', taskIds: ['tasks/t10-beta.md'] });"
        "const tasks = engine.status('ids').spec.tasks.map((t) => [t.id, t.state]);"
        "process.stdout.write(JSON.stringify({ res, byPath, tasks }) + '\\n');",
    )
    assert out["res"]["completed"] == ["ids:t1"]
    assert out["byPath"]["claimed"] == ["ids:t10"]
    assert sorted(out["tasks"]) == [["ids:t1", "completed"], ["ids:t10", "in_progress"]]
    text = (spec_dir / "spec.md").read_text(encoding="utf-8")
    assert "- [x] [abcdef1] `t1` — Alpha\n" in text
    assert "- [~] `t10` — Beta\n" in text
    assert "tasks/t1-alpha.md" not in text
    assert "tasks/t10-beta.md" not in text


def test_review_roster_rejects_flag_like_ranges(tmp_path: Path) -> None:
    """ReviewRoster trims a valid range and rejects empty, multi-token, control, and `-` ranges."""
    _init_repo(tmp_path)
    (tmp_path / "a.txt").write_text("1\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "one")
    (tmp_path / "a.txt").write_text("2\n", encoding="utf-8")
    _git(tmp_path, "commit", "-q", "-am", "two")
    out = _node(
        f"import {{ ReviewRoster }} from {json.dumps(ROSTER_URI)};"
        f"const ws = {json.dumps(str(tmp_path))};"
        "const ok = ReviewRoster.plan(ws, { range: '  HEAD~1..HEAD\\n', mode: 'dual' });"
        "const bad = {};"
        "for (const r of ['--output=/tmp/pwn', ' -p', '', '   ', 'HEAD~1 HEAD', 'HEAD\\u0000x', 'HEAD\\u001b']) {"
        "  try { ReviewRoster.plan(ws, { range: r }); bad[r] = 'accepted'; } catch (err) { bad[r] = err.message; }"
        "}"
        "process.stdout.write(JSON.stringify({ range: ok.range, files: ok.reviewers[0].paths, bad }) + '\\n');"
    )
    assert out["range"] == "HEAD~1..HEAD"
    assert out["files"] == ["a.txt"]
    assert "must not start with '-'" in out["bad"]["--output=/tmp/pwn"]
    assert "must not start with '-'" in out["bad"][" -p"]
    assert out["bad"][""] == "Review range is empty."
    assert out["bad"]["   "] == "Review range is empty."
    assert "single revision range" in out["bad"]["HEAD~1 HEAD"]
    assert "control characters" in out["bad"]["HEAD\u0000x"]
    assert "control characters" in out["bad"]["HEAD\u001b"]


def test_migrator_strips_empty_frontmatter_on_reserved_files(tmp_path: Path) -> None:
    """Nested `index.md` / `log.md` lose even an empty `---\\n---` block; unclosed frontmatter keeps its body."""
    bundle = _bundle(tmp_path)
    (bundle / "specs" / "index.md").write_text("---\n---\n\n# Specifications\n", encoding="utf-8")
    (bundle / "knowledge").mkdir()
    (bundle / "knowledge" / "log.md").write_text("---\n---\n# Log\n", encoding="utf-8")
    (bundle / "knowledge" / "index.md").write_text("---\ntitle: Unclosed\n\n# Kept\n", encoding="utf-8")
    out = _node(
        f"import {{ WorkspaceBundleMigrator }} from {json.dumps(MIGRATOR_URI)};"
        f"const res = new WorkspaceBundleMigrator({json.dumps(str(tmp_path))}).apply();"
        "process.stdout.write(JSON.stringify(res) + '\\n');"
    )
    assert (bundle / "specs" / "index.md").read_text(encoding="utf-8") == "# Specifications\n"
    assert (bundle / "knowledge" / "log.md").read_text(encoding="utf-8") == "# Log\n"
    assert "# Kept" in (bundle / "knowledge" / "index.md").read_text(encoding="utf-8")
    assert ".agents/bundles/specs/index.md" in out["updated_files"]


@pytest.mark.parametrize("wide_first", [True, False])
def test_ready_plan_fills_slots_across_chapters(tmp_path: Path, *, wide_first: bool) -> None:
    """Prefer three disjoint writers plus an independent chapter over a single broad task."""
    spec = _bundle(tmp_path) / "specs" / "graph"
    chapters = ["ch01-alpha", "ch02-beta"]
    for chapter in chapters:
        folder = spec / "chapters" / chapter
        folder.mkdir(parents=True)
        (folder / "spec.md").write_text("---\ntype: Spec\nstate: planned\n---\n", encoding="utf-8")
    (spec / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: graph\nstate: planned\nhas_chapters: true\ncurrent_chapter: ch01-alpha\n---\n",
        encoding="utf-8",
    )
    paths = ["a.py", "b.py", "c.py"]
    paths.insert(0 if wide_first else 3, "a.py, b.py, c.py")
    for i, files in enumerate([*paths, "d.py"], 1):
        folder = spec / "chapters" / chapters[int(i == 5)] / "tasks"
        folder.mkdir(exist_ok=True)
        (folder / f"t0{i}-work.md").write_text(
            f"---\ntype: Task\nstate: pending\nfiles: [{files}]\nestimated_loc: 120\n---\n", encoding="utf-8"
        )

    def plan(*args: str) -> Any:
        assert NODE_BIN
        return json.loads(
            subprocess.check_output(
                [NODE_BIN, str(FLOW_BIN), "tasks", "plan", "--flow", "graph", "--root", str(tmp_path), "--json", *args],
                text=True,
            )
        )

    result = plan()
    assert {tuple(g["files"]) for g in result["ready_tasks"]} == {("a.py",), ("b.py",), ("c.py",), ("d.py",)}
    assert result["utilization"] == 1
    assert len(plan("--current")["ready_tasks"]) == 3


def test_claim_checks_entire_group_and_rejects_wrong_owner(tmp_path: Path) -> None:
    """Rejected reservations leave all worksheets untouched and cannot steal or release a live claim."""
    spec = _flat_spec(_bundle(tmp_path), 3)
    third = spec / "tasks" / "t03-work.md"
    third.write_text(third.read_text().replace("src/app.py", "other.py"), encoding="utf-8")
    result = _lock_script(
        tmp_path,
        """
        const flowId = 'par-flow';
        const claim = engine.claimTasks({flowId, taskIds:['t01'], claimedBy:'a'});
        const failed = engine.claimTasks({flowId, taskIds:['t02','t03'], claimedBy:'b'});
        const stolen = engine.claimTasks({flowId, taskIds:['t01'], claimedBy:'b'});
        let errors = 0;
        try { engine.releaseClaim({flowId, taskId:'t01', claimedBy:'b'}); } catch { errors++; }
        try { engine.completeTasks({flowId, completions:['t01'], claimedBy:'b'}); } catch { errors++; }
        const states = engine.status(flowId).spec.tasks.map(t=>t.state);
        engine.releaseClaim({flowId, taskId:'t01', claimedBy:'a'});
        const retry = engine.claimTasks({flowId, taskIds:['t02','t03'], claimedBy:'b'});
        console.log(JSON.stringify({claim, failed, stolen, states, errors, retry}));
        """,
    )
    assert result["claim"]["claimed"] == ["par-flow:t01"]
    assert result["failed"]["claimed"] == result["stolen"]["claimed"] == []
    assert result["states"] == ["in_progress", "pending", "pending"]
    assert result["errors"] == 2
    assert result["retry"]["claimed"] == ["par-flow:t02", "par-flow:t03"]


def test_cycle_and_critical_path(tmp_path: Path) -> None:
    """A dependency diamond has one weighted critical path and a cycle prevents dispatch."""
    spec = _flat_spec(_bundle(tmp_path), 4)
    for i, deps in enumerate(["", "t01", "t01", "t02, t03"], 1):
        _task(
            spec / "tasks" / f"t0{i}-work.md",
            f"par-flow:t0{i}",
            "Task",
            "pending",
            f"depends_on: [{deps}]\nestimated_loc: {i * 10}\n",
        )
    script = "console.log(JSON.stringify(engine.buildDag('par-flow')));"
    dag = _lock_script(tmp_path, script)
    assert dag["critical_path"] == ["par-flow:t01", "par-flow:t03", "par-flow:t04"]
    assert list(map(len, dag["forecast"])) == [1, 2, 1]
    _task(spec / "tasks" / "t01-work.md", "par-flow:t01", "Task", "pending", "depends_on: [t04]\n")
    invalid = _lock_script(tmp_path, script)
    assert invalid["ok"] is False
    assert invalid["findings"][0]["code"] == "DEPENDENCY_CYCLE"


def test_chapter_review_requires_commit_coverage_before_unlock(tmp_path: Path) -> None:
    """A drained chapter holds dependent work until its reviewed commit includes the task."""
    assert NODE_BIN
    _init_repo(tmp_path)
    spec = _bundle(tmp_path) / "specs" / "demo"
    (spec / "chapters").mkdir(parents=True)
    (spec / "spec.md").write_text(
        "---\ntype: Spec\nflow_id: demo\nstate: active\nhas_chapters: true\n---\n", encoding="utf-8"
    )
    for chapter, deps in (("ch01-first", ""), ("ch02-next", "ch01-first")):
        folder = spec / "chapters" / chapter
        _task(folder / "tasks" / "t01-work.md", f"demo:{chapter}:t01", "Work", "pending")
        (folder / "spec.md").write_text(
            f"---\ntype: Spec\nstate: planned\ndepends_on_chapters: [{deps}]\n---\n", encoding="utf-8"
        )
    _git(tmp_path, "add", ".agents")
    _git(tmp_path, "commit", "-qm", "plan")
    before = _git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", "src/app.py")
    _git(tmp_path, "commit", "-qm", "implement")
    after = _git(tmp_path, "rev-parse", "HEAD")
    base = [NODE_BIN, str(FLOW_BIN), "--root", str(tmp_path), "--json"]
    done = json.loads(
        subprocess.check_output(
            [*base, "spec", "complete", "demo", "--tasks", "demo:ch01-first:t01", "--commit", after], text=True
        )
    )
    assert done["drained_chapters"] == ["ch01-first"]
    plan = [*base, "tasks", "plan", "demo"]
    assert not json.loads(subprocess.check_output(plan, text=True))["ready_tasks"]
    review = [*base, "spec", "review-chapter", "demo", "--chapter", "ch01-first", "--commit"]
    assert subprocess.run([*review, before], check=False, capture_output=True).returncode != 0
    assert json.loads(subprocess.check_output([*review, after], text=True))["ok"]
    assert json.loads(subprocess.check_output(plan, text=True))["ready_tasks"][0]["chapter_id"] == "ch02-next"
