"""Workspace configuration and ratchet baseline I/O for Flow code-health checks."""

import os
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from tools.health.models import FakeEntry, Finding, HealthConfig, RulePack
from tools.health.packs import load_packs
from tools.health.serialization import decode_json, encode_json

__all__ = (
    "DEFAULT_BASELINE_FILENAME",
    "BaselinePathError",
    "load_baseline",
    "load_health_config",
    "resolve_baseline_path",
    "save_baseline",
)

DEFAULT_BASELINE_FILENAME = ".flow-health-baseline.json"


class BaselinePathError(ValueError):
    """A baseline path escapes the workspace."""


def load_health_config(
    workspace: Path,
    *,
    explicit_packs: Iterable[str] = (),
    include_plugin_packs: bool = True,
    allow_ephemeral: bool | None = None,
) -> HealthConfig:
    """Load ``[tool.flow.health]`` or ``.flow-health.toml`` merged with active packs."""
    root = workspace.resolve()
    raw = _read_raw_config(root)

    base = HealthConfig()
    extends_list = _str_tuple(raw.get("extends"), default=base.extends)
    pack_specs = list(extends_list)
    for extra in explicit_packs:
        clean = str(extra).strip()
        if clean and clean not in pack_specs:
            pack_specs.append(clean)

    packs = load_packs(root, pack_specs, include_plugin_packs=include_plugin_packs)
    merged = _merge_packs_and_raw(base, packs, raw)
    if allow_ephemeral is not None:
        return replace(merged, allow_ephemeral=allow_ephemeral)
    return merged


def load_baseline(path: Path) -> set[str]:
    """Load recorded finding fingerprints from a ratchet baseline JSON file."""
    if not path.is_file():
        return set()
    try:
        payload = decode_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if not isinstance(payload, dict):
        return set()
    entries = payload.get("fingerprints")
    if not isinstance(entries, list):
        return set()
    return {str(item).strip() for item in entries if str(item).strip()}


def resolve_baseline_path(workspace: Path, raw: str | Path, *, explicit: bool = False) -> Path:
    """Resolve a baseline path, keeping it inside ``workspace`` after symlink resolution.

    Relative paths resolve against the workspace. An ``explicit`` absolute path outside the workspace is
    accepted; a path that sits inside the workspace but resolves outside it through a symlink, or a
    non-explicit path outside the workspace, raises ``BaselinePathError``.
    """
    root = workspace.resolve()
    anchors = (root, Path(os.path.abspath(workspace)))
    given = Path(raw).expanduser()
    lexical = Path(os.path.abspath(given if given.is_absolute() else root / given))
    resolved = lexical.resolve()
    if resolved.is_relative_to(root):
        return resolved
    if explicit and given.is_absolute() and not any(lexical.is_relative_to(anchor) for anchor in anchors):
        return resolved
    msg = f"Baseline path `{raw}` resolves outside the workspace ({resolved.as_posix()})."
    raise BaselinePathError(msg)


def save_baseline(path: Path, findings: Iterable[Finding]) -> int:
    """Write sorted unique finding fingerprints to ``path`` and return the count."""
    fingerprints = sorted({finding.fingerprint() for finding in findings})
    payload = {
        "version": 1,
        "count": len(fingerprints),
        "fingerprints": fingerprints,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{encode_json(payload, indent=2)}\n", encoding="utf-8", newline="\n")
    return len(fingerprints)


def _read_raw_config(root: Path) -> dict[str, Any]:
    """Read raw TOML configuration table from ``.flow-health.toml`` or ``pyproject.toml``."""
    standalone = root / ".flow-health.toml"
    if standalone.is_file():
        try:
            data = tomllib.loads(standalone.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, tomllib.TOMLDecodeError):
            return {}
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            return {}
        tool_tbl = data.get("tool")
        if isinstance(tool_tbl, dict):
            flow_tbl = tool_tbl.get("flow")
            if isinstance(flow_tbl, dict) and isinstance(flow_tbl.get("health"), dict):
                return dict(flow_tbl["health"])
    return {}


def _merge_packs_and_raw(
    base: HealthConfig,
    packs: tuple[RulePack, ...],
    raw: Mapping[str, Any],
) -> HealthConfig:
    """Merge pack defaults underneath explicit workspace configuration."""
    level_overrides: dict[str, str] = dict(base.level_overrides)
    disabled: set[str] = set(base.disabled_rules)
    enabled: set[str] = set(base.enabled_rules)
    retired: list[str] = list(base.retired_symbols)
    forbidden: dict[str, list[str]] = {k: list(v) for k, v in base.forbidden_imports.items()}
    fakes_map: dict[str, FakeEntry] = {entry.target: entry for entry in base.fakes}
    pack_settings: dict[str, Any] = {}

    for pack in packs:
        level_overrides.update(pack.level_overrides)
        disabled.update(pack.disabled_rules)
        enabled.update(pack.enabled_rules)
        for sym in pack.retired_symbols:
            if sym not in retired:
                retired.append(sym)
        for src_glob, targets in pack.forbidden_imports.items():
            bucket = forbidden.setdefault(src_glob, [])
            for tgt in targets:
                if tgt not in bucket:
                    bucket.append(tgt)
        for fake in pack.fakes:
            fakes_map[fake.target] = fake
        pack_settings.update(pack.settings)

    py_tbl = _subtable(raw, "python")
    tests_tbl = _subtable(raw, "tests")
    sql_tbl = _subtable(raw, "sql")
    js_tbl = _subtable(raw, "js")
    rules_tbl = _subtable(raw, "rules")
    fakes_tbl = _subtable(raw, "fakes")

    for rule_code, raw_level in rules_tbl.items():
        val = str(raw_level).strip().lower()
        if val == "off":
            disabled.add(rule_code)
        elif val in ("required", "scored", "advisory"):
            level_overrides[rule_code] = val
            enabled.add(rule_code)
            disabled.discard(rule_code)

    for sym in _str_tuple(raw.get("retired_symbols")):
        if sym not in retired:
            retired.append(sym)

    raw_forbidden = raw.get("forbidden_imports")
    if isinstance(raw_forbidden, dict):
        for src_glob, targets in raw_forbidden.items():
            bucket = forbidden.setdefault(str(src_glob), [])
            for tgt in _str_tuple(targets):
                if tgt not in bucket:
                    bucket.append(tgt)

    for target_sym, entry_val in fakes_tbl.items():
        if isinstance(entry_val, dict) and entry_val.get("fake"):
            fakes_map[str(target_sym)] = FakeEntry(
                target=str(target_sym),
                fake=str(entry_val["fake"]),
                note=str(entry_val.get("note") or ""),
                language=str(entry_val.get("language") or "python"),
            )
        elif isinstance(entry_val, str) and entry_val.strip():
            fakes_map[str(target_sym)] = FakeEntry(target=str(target_sym), fake=entry_val.strip())

    extra_exclude = _str_tuple(raw.get("exclude"))
    merged_exclude = tuple(dict.fromkeys((*base.exclude, *extra_exclude)))

    raw_min = raw.get("min_score", pack_settings.get("min_score"))
    min_score = int(raw_min) if isinstance(raw_min, (int, float)) and not isinstance(raw_min, bool) else None
    raw_max_conf = tests_tbl.get("max_conftest_files", pack_settings.get("max_conftest_files"))
    max_conftest = (
        int(raw_max_conf) if isinstance(raw_max_conf, (int, float)) and not isinstance(raw_max_conf, bool) else None
    )

    mode = str(raw.get("mode", base.mode)).strip().lower()
    if mode not in ("auto", "default", "mypy"):
        mode = "auto"

    baseline_raw = raw.get("baseline")
    baseline_path = str(baseline_raw).strip() if isinstance(baseline_raw, str) and baseline_raw.strip() else None

    return HealthConfig(
        mode=mode,
        min_score=min_score,
        fail_on_required=bool(raw.get("fail_on_required", base.fail_on_required)),
        baseline_path=baseline_path,
        exclude=merged_exclude,
        extends=_str_tuple(raw.get("extends"), default=base.extends),
        serializer_module=str(raw.get("serializer_module", pack_settings.get("serializer_module", ""))).strip(),
        no_future_annotations=_str_tuple(
            py_tbl.get("no_future_annotations", pack_settings.get("no_future_annotations"))
        ),
        inline_comments=str(py_tbl.get("inline_comments", pack_settings.get("inline_comments", "off"))).strip().lower(),
        nested_imports=str(py_tbl.get("nested_imports", pack_settings.get("nested_imports", "off"))).strip().lower(),
        nested_import_allowlist=_str_tuple(
            py_tbl.get("nested_import_allowlist", pack_settings.get("nested_import_allowlist"))
        ),
        require_module_docstring=bool(
            py_tbl.get("require_module_docstring", pack_settings.get("require_module_docstring", False))
        ),
        require_dunder_all=bool(py_tbl.get("require_dunder_all", pack_settings.get("require_dunder_all", False))),
        require_layout_order=bool(py_tbl.get("require_layout_order", pack_settings.get("require_layout_order", False))),
        require_slots=bool(py_tbl.get("require_slots", pack_settings.get("require_slots", False))),
        require_config_field_docstrings=bool(
            py_tbl.get("require_config_field_docstrings", pack_settings.get("require_config_field_docstrings", False))
        ),
        eager_import_bans=_str_tuple(py_tbl.get("eager_import_bans", pack_settings.get("eager_import_bans"))),
        eager_import_package=str(py_tbl.get("eager_import_package", "")).strip(),
        per_call_awaitable=str(py_tbl.get("per_call_awaitable", pack_settings.get("per_call_awaitable", "off")))
        .strip()
        .lower(),
        per_call_awaitable_exemptions=_str_tuple(
            py_tbl.get("per_call_awaitable_exemptions", pack_settings.get("per_call_awaitable_exemptions"))
        ),
        private_typing_guard=bool(py_tbl.get("private_typing_guard", pack_settings.get("private_typing_guard", False))),
        retired_symbols=tuple(retired),
        forbidden_imports={k: tuple(v) for k, v in forbidden.items()},
        unit_dirs=_str_tuple(tests_tbl.get("unit_dirs"), default=base.unit_dirs),
        integration_dirs=_str_tuple(tests_tbl.get("integration_dirs"), default=base.integration_dirs),
        ban_mock_in_integration=bool(
            tests_tbl.get("ban_mock_in_integration", pack_settings.get("ban_mock_in_integration", False))
        ),
        ban_app_in_unit=bool(tests_tbl.get("ban_app_in_unit", pack_settings.get("ban_app_in_unit", False))),
        max_conftest_files=max_conftest,
        allowed_conftest=_str_tuple(tests_tbl.get("allowed_conftest")),
        ban_correlated_scalar_subquery=bool(
            sql_tbl.get("ban_correlated_scalar_subquery", pack_settings.get("ban_correlated_scalar_subquery", True))
        ),
        ban_json_column_suffix=bool(
            sql_tbl.get("ban_json_column_suffix", pack_settings.get("ban_json_column_suffix", False))
        ),
        ui_design_system=bool(js_tbl.get("ui_design_system", pack_settings.get("ui_design_system", False))),
        rst_in_markdown_docstrings=bool(
            raw.get("rst_in_markdown_docstrings", pack_settings.get("rst_in_markdown_docstrings", False))
        ),
        delegate_tools=_str_tuple(js_tbl.get("delegate", raw.get("delegate")), default=base.delegate_tools),
        level_overrides=level_overrides,
        disabled_rules=frozenset(disabled),
        enabled_rules=frozenset(enabled),
        fakes=tuple(sorted(fakes_map.values(), key=lambda entry: entry.target)),
        loaded_packs=tuple(pack.name for pack in packs),
        allow_ephemeral=bool(raw.get("allow_ephemeral", base.allow_ephemeral)),
        smoothing_k=float(raw.get("smoothing_k", base.smoothing_k)),
        decay_alpha=float(raw.get("decay_alpha", base.decay_alpha)),
    )


def _subtable(raw: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    """Return nested mapping for ``key`` or an empty dict."""
    val = raw.get(key)
    return val if isinstance(val, Mapping) else {}


def _str_tuple(value: Any, *, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Coerce a string or list of strings into a normalized tuple."""
    if value is None:
        return default
    if isinstance(value, str):
        clean = value.strip()
        return (clean,) if clean else ()
    if isinstance(value, (list, tuple, set, frozenset)):
        items = [str(item).strip() for item in value if str(item).strip()]
        return tuple(items)
    return default
