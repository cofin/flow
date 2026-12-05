"""Declarative TOML rule pack loader and dependency-gated discovery."""

import re
import tomllib
from collections.abc import Sequence
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Any

from tools.health.models import FakeEntry, RulePack
from tools.health.serialization import decode_json

__all__ = (
    "ENTRY_POINT_GROUP",
    "detect_workspace_dependencies",
    "discover_plugin_pack_dirs",
    "load_pack_file",
    "load_packs",
)

ENTRY_POINT_GROUP = "flow.health_packs"
_DEP_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def detect_workspace_dependencies(workspace: Path) -> frozenset[str]:
    """Return normalized dependency names declared in Python, JS, and Rust manifests."""
    deps: set[str] = set()
    pyproject = workspace / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            data = {}
        project = data.get("project")
        if isinstance(project, dict):
            proj_name = project.get("name")
            if isinstance(proj_name, str) and proj_name.strip():
                deps.add(_norm_dep(proj_name))
            for raw_dep in project.get("dependencies") or []:
                _add_pep508(deps, raw_dep)
            opt = project.get("optional-dependencies")
            if isinstance(opt, dict):
                for group_deps in opt.values():
                    for raw_dep in group_deps or []:
                        _add_pep508(deps, raw_dep)
        dep_groups = data.get("dependency-groups")
        if isinstance(dep_groups, dict):
            for group_deps in dep_groups.values():
                for raw_dep in group_deps or []:
                    if isinstance(raw_dep, str):
                        _add_pep508(deps, raw_dep)

    package_json = workspace / "package.json"
    if package_json.is_file():
        try:
            pkg = decode_json(package_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pkg = {}
        if isinstance(pkg, dict):
            for section in ("dependencies", "devDependencies", "peerDependencies"):
                mapping = pkg.get(section)
                if isinstance(mapping, dict):
                    for key in mapping:
                        deps.add(_norm_dep(str(key)))

    for cargo_path in (workspace / "Cargo.toml", workspace / "src" / "rs" / "Cargo.toml"):
        if not cargo_path.is_file():
            continue
        try:
            cargo = tomllib.loads(cargo_path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            cargo = {}
        for section in ("dependencies", "dev-dependencies"):
            mapping = cargo.get(section)
            if isinstance(mapping, dict):
                for key in mapping:
                    deps.add(_norm_dep(str(key)))
        ws_tbl = cargo.get("workspace")
        if isinstance(ws_tbl, dict) and isinstance(ws_tbl.get("dependencies"), dict):
            for key in ws_tbl["dependencies"]:
                deps.add(_norm_dep(str(key)))

    return frozenset(deps)


def discover_plugin_pack_dirs(home: Path | None = None) -> tuple[Path, ...]:
    """Return existing ``packs/`` directories exposed by installed agent plugins."""
    base_home = home if home is not None else Path.home()
    roots = (
        base_home / ".gemini" / "config" / "plugins",
        base_home / ".claude" / "plugins",
        base_home / ".codex" / "plugins",
        base_home / ".cursor" / "plugins",
    )
    found: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        if not root.is_dir():
            continue
        for entry in sorted(root.iterdir(), key=lambda p: p.name):
            packs_dir = entry / "packs"
            if packs_dir.is_dir():
                resolved = packs_dir.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    found.append(packs_dir)
    return tuple(found)


def load_pack_file(path: Path, *, source_label: str | None = None) -> RulePack:
    """Parse one declarative TOML rule pack manifest."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    raw_pack = data.get("pack")
    meta: dict[str, Any] = raw_pack if isinstance(raw_pack, dict) else data
    name = str(meta.get("name") or path.stem).strip()
    detect = tuple(_norm_dep(str(item)) for item in (meta.get("detect_dependencies") or []) if str(item).strip())
    languages = tuple(str(item).strip().lower() for item in (meta.get("languages") or []) if str(item).strip())

    raw_rules = data.get("rules")
    rules_tbl: dict[str, Any] = raw_rules if isinstance(raw_rules, dict) else {}
    level_overrides: dict[str, str] = {}
    disabled: list[str] = []
    enabled: list[str] = []
    for code, raw_level in rules_tbl.items():
        val = str(raw_level).strip().lower()
        if val == "off":
            disabled.append(str(code))
        elif val in ("required", "scored", "advisory"):
            level_overrides[str(code)] = val
            enabled.append(str(code))

    retired = tuple(str(item).strip() for item in (data.get("retired_symbols") or []) if str(item).strip())
    raw_forb = data.get("forbidden_imports")
    forbidden_raw: dict[str, Any] = raw_forb if isinstance(raw_forb, dict) else {}
    forbidden: dict[str, tuple[str, ...]] = {
        str(k): tuple(str(x).strip() for x in (v if isinstance(v, list) else [v]) if str(x).strip())
        for k, v in forbidden_raw.items()
    }

    raw_fakes = data.get("fakes")
    fakes_raw: dict[str, Any] = raw_fakes if isinstance(raw_fakes, dict) else {}
    fakes: list[FakeEntry] = []
    for target, val in fakes_raw.items():
        if isinstance(val, dict) and val.get("fake"):
            fakes.append(
                FakeEntry(
                    target=str(target),
                    fake=str(val["fake"]),
                    note=str(val.get("note") or ""),
                    language=str(val.get("language") or "python"),
                )
            )
        elif isinstance(val, str) and val.strip():
            fakes.append(FakeEntry(target=str(target), fake=val.strip()))

    raw_settings = data.get("settings")
    settings_raw: dict[str, object] = (
        {str(k): v for k, v in raw_settings.items()} if isinstance(raw_settings, dict) else {}
    )
    return RulePack(
        name=name,
        source=source_label or path.as_posix(),
        detect_dependencies=detect,
        languages=languages,
        level_overrides=level_overrides,
        disabled_rules=tuple(sorted(set(disabled))),
        enabled_rules=tuple(sorted(set(enabled))),
        retired_symbols=retired,
        forbidden_imports=forbidden,
        fakes=tuple(fakes),
        settings=settings_raw,
    )


def load_packs(
    workspace: Path,
    specs: Sequence[str],
    *,
    include_plugin_packs: bool = True,
    home: Path | None = None,
) -> tuple[RulePack, ...]:
    """Resolve and load requested and auto-detected declarative rule packs."""
    workspace_deps = detect_workspace_dependencies(workspace)
    loaded: list[RulePack] = []
    seen_names: set[str] = set()
    want_auto = any(str(spec).strip().lower() == "auto" for spec in specs)

    local_packs_dir = workspace / ".flow" / "packs"
    if want_auto and local_packs_dir.is_dir():
        for toml_file in sorted(local_packs_dir.glob("*.toml")):
            pack = _safe_load_pack(toml_file)
            if pack is not None and _pack_matches(pack, workspace_deps, explicit=False):
                _append_unique(loaded, seen_names, pack)

    if want_auto:
        for ep_dir in _discover_entry_point_pack_dirs():
            for toml_file in sorted(ep_dir.glob("*.toml")):
                pack = _safe_load_pack(toml_file)
                if pack is not None and _pack_matches(pack, workspace_deps, explicit=False):
                    _append_unique(loaded, seen_names, pack)

    if want_auto and include_plugin_packs:
        for plugin_dir in discover_plugin_pack_dirs(home=home):
            for toml_file in sorted(plugin_dir.glob("*.toml")):
                pack = _safe_load_pack(toml_file)
                if pack is not None and _pack_matches(pack, workspace_deps, explicit=False):
                    _append_unique(loaded, seen_names, pack)

    for raw_spec in specs:
        spec = str(raw_spec).strip()
        if not spec or spec.lower() == "auto":
            continue
        candidate = Path(spec)
        if not candidate.is_absolute():
            candidate = workspace / spec
        if candidate.is_file():
            pack = _safe_load_pack(candidate)
            if pack is not None:
                _append_unique(loaded, seen_names, pack)
            continue
        if candidate.is_dir():
            for toml_file in sorted(candidate.glob("*.toml")):
                pack = _safe_load_pack(toml_file)
                if pack is not None:
                    _append_unique(loaded, seen_names, pack)
            continue
        by_name = _find_named_pack(spec, workspace, include_plugin_packs=include_plugin_packs, home=home)
        if by_name is not None:
            _append_unique(loaded, seen_names, by_name)

    return tuple(loaded)


def _discover_entry_point_pack_dirs() -> tuple[Path, ...]:
    """Return pack directories registered via ``flow.health_packs`` entry points."""
    dirs: list[Path] = []
    try:
        entries = importlib_metadata.entry_points(group=ENTRY_POINT_GROUP)
    except (OSError, RuntimeError, ValueError, TypeError):
        return ()
    for ep in entries:
        try:
            obj: Any = ep.load()
            raw_path = obj() if callable(obj) else obj
            cand = Path(str(raw_path))
            if cand.is_dir():
                dirs.append(cand)
        except (ImportError, OSError, RuntimeError, ValueError, TypeError, AttributeError):
            continue
    return tuple(dirs)


def _find_named_pack(
    name: str,
    workspace: Path,
    *,
    include_plugin_packs: bool,
    home: Path | None,
) -> RulePack | None:
    """Look up a pack by bare slug or ``plugin/pack`` specifier."""
    slug = name.split("/")[-1].removesuffix(".toml")
    search_dirs: list[Path] = []
    if (workspace / ".flow" / "packs").is_dir():
        search_dirs.append(workspace / ".flow" / "packs")
    search_dirs.extend(_discover_entry_point_pack_dirs())
    if include_plugin_packs:
        search_dirs.extend(discover_plugin_pack_dirs(home=home))
    for pack_dir in search_dirs:
        cand = pack_dir / f"{slug}.toml"
        if cand.is_file():
            return _safe_load_pack(cand)
    return None


def _safe_load_pack(path: Path) -> RulePack | None:
    """Load a pack manifest, returning ``None`` when malformed or unreadable."""
    try:
        return load_pack_file(path)
    except (OSError, tomllib.TOMLDecodeError, ValueError):
        return None


def _pack_matches(pack: RulePack, workspace_deps: frozenset[str], *, explicit: bool) -> bool:
    """Return whether an auto-discovered pack applies to ``workspace_deps``."""
    if explicit or not pack.detect_dependencies:
        return True
    return any(dep in workspace_deps for dep in pack.detect_dependencies)


def _append_unique(target: list[RulePack], seen: set[str], pack: RulePack) -> None:
    """Append ``pack`` if its name has not already been loaded."""
    if pack.name not in seen:
        seen.add(pack.name)
        target.append(pack)


def _add_pep508(deps: set[str], raw_spec: Any) -> None:
    """Extract and add a normalized package name from a PEP 508 dependency string."""
    if not isinstance(raw_spec, str):
        return
    match = _DEP_NAME_RE.match(raw_spec)
    if match:
        deps.add(_norm_dep(match.group(1)))


def _norm_dep(name: str) -> str:
    """Normalize package names across Python, npm, and Cargo."""
    return name.strip().lower().replace("_", "-")
