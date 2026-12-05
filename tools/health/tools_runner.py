"""External language tool discovery, uvx/npx ephemeral runners, and install hints."""

import os
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path

from tools.health.models import Language, ToolStatus

__all__ = (
    "TOOL_SPECS",
    "detect_workspace_languages",
    "find_cargo_manifest",
    "format_install_guide",
    "resolve_tool",
    "run_doctor",
)

IS_WIN = os.name == "nt"

TOOL_SPECS: dict[str, dict[str, str]] = {
    "zuban": {
        "language": "python",
        "kind": "python",
        "package": "zuban",
        "env": "FLOW_ZUBAN_BIN",
        "uv_hint": "uv add --dev zuban  (or: uv tool install zuban)",
        "pip_hint": "pip install zuban",
    },
    "ruff": {
        "language": "python",
        "kind": "python",
        "package": "ruff",
        "env": "FLOW_RUFF_BIN",
        "uv_hint": "uv add --dev ruff  (or: uv tool install ruff)",
        "pip_hint": "pip install ruff",
    },
    "slotscheck": {
        "language": "python",
        "kind": "python",
        "package": "slotscheck",
        "env": "FLOW_SLOTSCHECK_BIN",
        "uv_hint": "uv add --dev slotscheck",
        "pip_hint": "pip install slotscheck",
    },
    "oxlint": {
        "language": "javascript/typescript",
        "kind": "node",
        "package": "oxlint",
        "env": "FLOW_OXLINT_BIN",
        "npm_hint": "npm install -D oxlint  (or: npx --yes oxlint)",
        "bun_hint": "bun add -d oxlint  (or: bunx oxlint)",
    },
    "biome": {
        "language": "javascript/typescript",
        "kind": "node",
        "package": "@biomejs/biome",
        "env": "FLOW_BIOME_BIN",
        "npm_hint": "npm install -D @biomejs/biome  (or: npx --yes @biomejs/biome)",
        "bun_hint": "bun add -d @biomejs/biome  (or: bunx @biomejs/biome)",
    },
    "clippy": {
        "language": "rust",
        "kind": "cargo",
        "package": "clippy",
        "env": "FLOW_CARGO_BIN",
        "hint": "rustup component add clippy",
    },
    "mojo": {
        "language": "mojo",
        "kind": "mojo",
        "package": "mojo",
        "env": "FLOW_MOJO_BIN",
        "hint": "uv add modular  (or: pixi add modular::mojo)",
    },
}


def resolve_tool(
    name: str,
    workspace: Path,
    *,
    explicit_bin: str | None = None,
    allow_ephemeral: bool = True,
    offline: bool = False,
) -> ToolStatus:
    """Resolve an external tool via explicit path, local venv/node_modules, PATH, or uvx/npx."""
    spec = TOOL_SPECS[name]
    lang = spec["language"]
    kind = spec["kind"]
    hint = _build_install_hint(name, workspace)

    if explicit_bin:
        cand = Path(explicit_bin)
        if cand.is_file():
            return ToolStatus(name=name, language=lang, status="explicit", command=(str(cand),), install_hint=hint)
        which_explicit = shutil.which(explicit_bin)
        if which_explicit:
            return ToolStatus(name=name, language=lang, status="explicit", command=(which_explicit,), install_hint=hint)
        return ToolStatus(
            name=name,
            language=lang,
            status="missing",
            install_hint=hint,
            detail=f"Explicit binary not found: {explicit_bin}",
        )

    env_val = os.environ.get(spec["env"], "").strip()
    if env_val:
        resolved_env = env_val if Path(env_val).is_file() else shutil.which(env_val)
        if resolved_env:
            return ToolStatus(name=name, language=lang, status="env", command=(resolved_env,), install_hint=hint)

    if kind == "python":
        local_py = _find_venv_bin(workspace, name)
        if local_py is not None:
            return ToolStatus(name=name, language=lang, status="local", command=(str(local_py),), install_hint=hint)
        global_py = shutil.which(name)
        if global_py:
            return ToolStatus(name=name, language=lang, status="global", command=(global_py,), install_hint=hint)
        uvx_bin = shutil.which("uvx")
        if uvx_bin and allow_ephemeral and not offline:
            return ToolStatus(
                name=name,
                language=lang,
                status="ephemeral-uvx",
                command=(uvx_bin, spec["package"]),
                install_hint=hint,
            )
        reason = "offline mode disables uvx" if offline and uvx_bin else "not installed locally or on PATH"
        return ToolStatus(name=name, language=lang, status="missing", install_hint=hint, detail=reason)

    if kind == "node":
        local_node = _find_node_bin(workspace, name)
        if local_node is not None:
            return ToolStatus(name=name, language=lang, status="local", command=(str(local_node),), install_hint=hint)
        global_node = shutil.which(name)
        if global_node:
            return ToolStatus(name=name, language=lang, status="global", command=(global_node,), install_hint=hint)
        use_bun = (workspace / "bun.lock").is_file() or (workspace / "bun.lockb").is_file()
        bunx_bin = shutil.which("bunx") if use_bun else None
        if bunx_bin and allow_ephemeral and not offline:
            return ToolStatus(
                name=name,
                language=lang,
                status="ephemeral-bunx",
                command=(bunx_bin, spec["package"]),
                install_hint=hint,
            )
        npx_bin = shutil.which("npx")
        if npx_bin and allow_ephemeral and not offline:
            return ToolStatus(
                name=name,
                language=lang,
                status="ephemeral-npx",
                command=(npx_bin, "--yes", spec["package"]),
                install_hint=hint,
            )
        reason = "offline mode disables npx/bunx" if offline and (npx_bin or bunx_bin) else "not installed"
        return ToolStatus(name=name, language=lang, status="missing", install_hint=hint, detail=reason)

    if kind == "cargo":
        cargo_bin = shutil.which("cargo")
        if cargo_bin:
            has_clippy = shutil.which("cargo-clippy") is not None
            if has_clippy:
                return ToolStatus(
                    name=name,
                    language=lang,
                    status="global",
                    command=(cargo_bin, "clippy"),
                    install_hint=hint,
                )
            return ToolStatus(
                name=name,
                language=lang,
                status="missing",
                install_hint=hint,
                detail="cargo found without cargo-clippy component",
            )
        return ToolStatus(name=name, language=lang, status="missing", install_hint=hint, detail="cargo not on PATH")

    if kind == "mojo":
        local_mojo = _find_venv_bin(workspace, "mojo")
        if local_mojo is not None:
            return ToolStatus(name=name, language=lang, status="local", command=(str(local_mojo),), install_hint=hint)
        global_mojo = shutil.which("mojo")
        if global_mojo:
            return ToolStatus(name=name, language=lang, status="global", command=(global_mojo,), install_hint=hint)
        pixi_bin = shutil.which("pixi")
        if pixi_bin and ((workspace / "pixi.toml").is_file() or (workspace / "pyproject.toml").is_file()):
            return ToolStatus(
                name=name,
                language=lang,
                status="ephemeral-pixi",
                command=(pixi_bin, "run", "mojo"),
                install_hint=hint,
            )
        return ToolStatus(name=name, language=lang, status="missing", install_hint=hint, detail="mojo not installed")

    return ToolStatus(name=name, language=lang, status="missing", install_hint=hint)


def find_cargo_manifest(workspace: Path) -> Path | None:
    """Locate the primary ``Cargo.toml`` at root or ``src/rs/Cargo.toml``."""
    for candidate in (workspace / "Cargo.toml", workspace / "src" / "rs" / "Cargo.toml"):
        if candidate.is_file():
            return candidate
    return None


def detect_workspace_languages(workspace: Path) -> tuple[Language, ...]:
    """Detect active source languages in ``workspace`` without descending into ignored trees."""
    detected: set[Language] = set()
    if (workspace / "pyproject.toml").is_file():
        detected.add(Language.PYTHON)
    if (workspace / "package.json").is_file():
        detected.add(Language.JAVASCRIPT)
    if (workspace / "tsconfig.json").is_file():
        detected.add(Language.TYPESCRIPT)
    if find_cargo_manifest(workspace) is not None:
        detected.add(Language.RUST)
    skip = {".git", ".venv", "venv", "node_modules", "dist", "build", "target", "__pycache__", ".agents", "_agents"}
    ext_map: dict[str, Language] = {
        ".py": Language.PYTHON,
        ".pyi": Language.PYTHON,
        ".js": Language.JAVASCRIPT,
        ".mjs": Language.JAVASCRIPT,
        ".cjs": Language.JAVASCRIPT,
        ".jsx": Language.JAVASCRIPT,
        ".ts": Language.TYPESCRIPT,
        ".mts": Language.TYPESCRIPT,
        ".tsx": Language.TYPESCRIPT,
        ".rs": Language.RUST,
        ".mojo": Language.MOJO,
        ".🔥": Language.MOJO,
        ".sql": Language.SQL,
        ".md": Language.MARKDOWN,
    }
    for _dirpath, dirnames, filenames in os.walk(workspace):
        dirnames[:] = [d for d in dirnames if d not in skip]
        for fname in filenames:
            suffix = Path(fname).suffix.lower()
            lang = ext_map.get(suffix)
            if lang is not None:
                detected.add(lang)
        if len(detected) == len(Language):
            break
    return tuple(sorted(detected, key=lambda item: item.value))


def run_doctor(
    workspace: Path,
    *,
    allow_ephemeral: bool = True,
    offline: bool = False,
    probe_zuban: bool = False,
) -> dict[str, object]:
    """Inspect workspace languages and resolution status for every recommended tool."""
    root = workspace.resolve()
    languages = detect_workspace_languages(root)
    statuses: list[ToolStatus] = []
    for tool_name in ("zuban", "ruff", "slotscheck", "oxlint", "biome", "clippy", "mojo"):
        status = resolve_tool(tool_name, root, allow_ephemeral=allow_ephemeral, offline=offline)
        if tool_name == "zuban" and probe_zuban and status.command and status.status in ("local", "global", "explicit"):
            detail = _probe_version(status.command)
            status = ToolStatus(
                name=status.name,
                language=status.language,
                status=status.status,
                command=status.command,
                install_hint=status.install_hint,
                detail=detail,
            )
        statuses.append(status)

    relevant = _relevant_tool_names(languages)
    missing = [st for st in statuses if st.name in relevant and st.status == "missing"]
    return {
        "workspace": root.as_posix(),
        "languages": [lang.value for lang in languages],
        "tools": statuses,
        "missing_for_workspace": [st.name for st in missing],
        "install_guide": format_install_guide(missing),
    }


def format_install_guide(missing: Iterable[ToolStatus]) -> str:
    """Render copy-pasteable install instructions for missing tools."""
    items = list(missing)
    if not items:
        return "All recommended native tools for detected languages are available."
    lines = ["Install optional native tools for full type and linter integration:"]
    for item in items:
        lines.append(f"  - {item.name} ({item.language}): {item.install_hint}")
    return "\n".join(lines)


def _relevant_tool_names(languages: tuple[Language, ...]) -> set[str]:
    """Return tool names relevant to the detected workspace languages."""
    names: set[str] = set()
    if Language.PYTHON in languages:
        names.update({"zuban", "ruff", "slotscheck"})
    if Language.JAVASCRIPT in languages or Language.TYPESCRIPT in languages:
        names.update({"oxlint", "biome"})
    if Language.RUST in languages:
        names.add("clippy")
    if Language.MOJO in languages:
        names.add("mojo")
    return names


def _build_install_hint(name: str, workspace: Path) -> str:
    """Select the clearest install command matching the workspace's package manager."""
    spec = TOOL_SPECS[name]
    kind = spec["kind"]
    if kind == "python":
        has_uv = (workspace / "uv.lock").is_file() or shutil.which("uv") is not None
        return spec["uv_hint"] if has_uv else spec["pip_hint"]
    if kind == "node":
        has_bun = (workspace / "bun.lock").is_file() or (workspace / "bun.lockb").is_file()
        return spec["bun_hint"] if has_bun else spec["npm_hint"]
    return spec["hint"]


def _find_venv_bin(workspace: Path, name: str) -> Path | None:
    """Locate ``name`` inside ``.venv`` or ``venv``."""
    subdir = "Scripts" if IS_WIN else "bin"
    candidates = (f"{name}.exe", f"{name}.cmd", name) if IS_WIN else (name,)
    for venv_name in (".venv", "venv"):
        bin_dir = workspace / venv_name / subdir
        if not bin_dir.is_dir():
            continue
        for fname in candidates:
            full = bin_dir / fname
            if full.is_file():
                return full
    return None


def _find_node_bin(workspace: Path, name: str) -> Path | None:
    """Locate ``name`` inside ``node_modules/.bin`` or common frontend subdirectories."""
    candidates = (f"{name}.cmd", f"{name}.exe", name) if IS_WIN else (name,)
    roots = (workspace, workspace / "src" / "js" / "web", workspace / "web", workspace / "frontend")
    for base in roots:
        bin_dir = base / "node_modules" / ".bin"
        if not bin_dir.is_dir():
            continue
        for fname in candidates:
            full = bin_dir / fname
            if full.is_file():
                return full
    return None


def _probe_version(cmd: tuple[str, ...]) -> str:
    """Return a short ``--version`` line for a resolved binary."""
    try:
        proc = subprocess.run(
            [*cmd, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    output = (proc.stdout or proc.stderr or "").strip()
    return output.splitlines()[0][:120] if output else ""
