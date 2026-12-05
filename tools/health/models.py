"""Value objects and enumerations for Flow code-health analysis and reporting."""

from dataclasses import dataclass, field
from enum import StrEnum

__all__ = (
    "Dimension",
    "DimensionScore",
    "FakeEntry",
    "FileAnalysis",
    "Finding",
    "FunctionHotspot",
    "HealthConfig",
    "HoverInfo",
    "Language",
    "LanguageSummary",
    "RuleLevel",
    "RulePack",
    "RuleSpec",
    "ScanReport",
    "SuppressedFinding",
    "ToolStatus",
    "TypeCoverage",
)


class RuleLevel(StrEnum):
    """Disposition level of a code-health finding."""

    REQUIRED = "required"
    SCORED = "scored"
    ADVISORY = "advisory"


class Dimension(StrEnum):
    """Independent health scoring dimension shared across all languages."""

    BOUNDARIES = "boundaries"
    CRUFT = "cruft"
    TYPING = "typing"
    STRUCTURE = "structure"
    TESTS = "tests"


class Language(StrEnum):
    """Supported source languages for uniform health scoring."""

    PYTHON = "python"
    JAVASCRIPT = "javascript"
    TYPESCRIPT = "typescript"
    RUST = "rust"
    MOJO = "mojo"
    SQL = "sql"
    MARKDOWN = "markdown"


@dataclass(frozen=True, slots=True)
class FakeEntry:
    """Registered official test double or fixture preferred over hand mocking."""

    target: str
    fake: str
    note: str = ""
    language: str = "python"


@dataclass(frozen=True, slots=True)
class RuleSpec:
    """Single-source metadata and self-test fixture contract for one rule."""

    code: str
    dimension: Dimension
    level: RuleLevel
    weight: float
    languages: tuple[Language, ...]
    summary: str
    risk: str
    when_ok: str
    fix_hint: str
    opt_in: bool = False
    verify_hint: str = ""
    sample_filename: str = ""
    sample_bad: str = ""
    sample_good: str = ""


@dataclass(frozen=True, slots=True)
class Finding:
    """One concrete rule finding anchored to a source file and line."""

    code: str
    dimension: Dimension
    level: RuleLevel
    weight: float
    language: Language
    file_path: str
    line: int
    message: str
    symbol: str = ""
    snippet: str = ""
    fix_hint: str = ""
    source: str = "builtin"
    column: int = 1

    def fingerprint(self) -> str:
        """Return a stable relative fingerprint used by baseline ratchets."""
        return f"{self.file_path}|{self.code}|{self.symbol or self.line}"


@dataclass(frozen=True, slots=True)
class SuppressedFinding:
    """Audit record for a finding silenced by an inline ignore pragma."""

    code: str
    file_path: str
    line: int
    reason: str
    pragma_target: str


@dataclass(frozen=True, slots=True)
class TypeCoverage:
    """Orthogonal production type annotation coverage counts."""

    typed_slots: int = 0
    any_slots: int = 0
    untyped_slots: int = 0

    @property
    def total_slots(self) -> int:
        """Return total inspected annotation slots."""
        return self.typed_slots + self.any_slots + self.untyped_slots

    @property
    def typed_pct(self) -> float:
        """Return concrete non-Any annotation percentage."""
        total = self.total_slots
        return round((100.0 * self.typed_slots) / total, 1) if total else 100.0

    @property
    def any_pct(self) -> float:
        """Return explicit Any annotation percentage."""
        total = self.total_slots
        return round((100.0 * self.any_slots) / total, 1) if total else 0.0

    @property
    def untyped_pct(self) -> float:
        """Return unannotated slot percentage."""
        total = self.total_slots
        return round((100.0 * self.untyped_slots) / total, 1) if total else 0.0


@dataclass(frozen=True, slots=True)
class ToolStatus:
    """Resolution and execution status for an external native analyzer tool."""

    name: str
    language: str
    status: str
    command: tuple[str, ...] = ()
    install_hint: str = ""
    detail: str = ""


@dataclass(frozen=True, slots=True)
class FunctionHotspot:
    """Empirical Bayes ranked function hotspot."""

    file_path: str
    symbol: str
    line: int
    language: Language
    sloc: int
    points: float
    smoothed_density: float
    finding_count: int


@dataclass(frozen=True, slots=True)
class DimensionScore:
    """Computed 0-100 score and supporting densities for one dimension."""

    dimension: Dimension
    score: int
    band: str
    sloc: int
    points: float
    density: float
    p95_file_density: float
    effective_density: float
    required_count: int
    scored_count: int
    advisory_count: int


@dataclass(frozen=True, slots=True)
class FileAnalysis:
    """Per-file structural scan output prior to report aggregation."""

    file_path: str
    language: Language
    is_test: bool
    sloc: int
    findings: tuple[Finding, ...] = ()
    suppressed: tuple[SuppressedFinding, ...] = ()
    function_sloc: dict[str, tuple[int, int]] = field(default_factory=dict)
    type_coverage: TypeCoverage = field(default_factory=TypeCoverage)


@dataclass(frozen=True, slots=True)
class LanguageSummary:
    """Uniform health summary scoped to a single detected language."""

    language: Language
    file_count: int
    test_file_count: int
    sloc: int
    test_sloc: int
    composite_score: int
    band: str
    required_count: int
    scored_count: int
    advisory_count: int
    dimensions: dict[str, DimensionScore]
    type_coverage: TypeCoverage


@dataclass(frozen=True, slots=True)
class ScanReport:
    """Complete multi-language code-health scan report."""

    root: str
    composite_score: int
    band: str
    passed: bool
    file_count: int
    test_file_count: int
    sloc: int
    test_sloc: int
    required_count: int
    scored_count: int
    advisory_count: int
    suppressed_count: int
    baseline_filtered_count: int
    dimensions: dict[str, DimensionScore]
    languages: dict[str, LanguageSummary]
    type_coverage: TypeCoverage
    hotspots: tuple[FunctionHotspot, ...]
    findings: tuple[Finding, ...]
    suppressed: tuple[SuppressedFinding, ...]
    tools: tuple[ToolStatus, ...]
    loaded_packs: tuple[str, ...]
    changed_only: bool = False
    min_score: int | None = None
    fail_reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class HoverInfo:
    """Structured hover response parsed from LSP markdown."""

    raw_markdown: str
    header: str
    type_text: str
    doc: str


@dataclass(frozen=True, slots=True)
class RulePack:
    """Declarative rule override and official fake registry loaded from TOML."""

    name: str
    source: str
    detect_dependencies: tuple[str, ...] = ()
    languages: tuple[str, ...] = ()
    level_overrides: dict[str, str] = field(default_factory=dict)
    disabled_rules: tuple[str, ...] = ()
    enabled_rules: tuple[str, ...] = ()
    retired_symbols: tuple[str, ...] = ()
    forbidden_imports: dict[str, tuple[str, ...]] = field(default_factory=dict)
    fakes: tuple[FakeEntry, ...] = ()
    settings: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class HealthConfig:
    """Resolved workspace code-health configuration merged with loaded packs."""

    mode: str = "auto"
    min_score: int | None = None
    fail_on_required: bool = True
    baseline_path: str | None = None
    exclude: tuple[str, ...] = (
        ".git/**",
        ".venv/**",
        "venv/**",
        "node_modules/**",
        "dist/**",
        "build/**",
        "target/**",
        ".mypy_cache/**",
        ".pytest_cache/**",
        ".ruff_cache/**",
        "**/__pycache__/**",
        ".agents/**",
        "_agents/**",
    )
    extends: tuple[str, ...] = ("auto",)
    serializer_module: str = ""
    no_future_annotations: tuple[str, ...] = ()
    inline_comments: str = "off"
    nested_imports: str = "off"
    nested_import_allowlist: tuple[str, ...] = ()
    require_module_docstring: bool = False
    require_dunder_all: bool = False
    require_layout_order: bool = False
    require_slots: bool = False
    require_config_field_docstrings: bool = False
    eager_import_bans: tuple[str, ...] = ()
    eager_import_package: str = ""
    per_call_awaitable: str = "off"
    per_call_awaitable_exemptions: tuple[str, ...] = ()
    private_typing_guard: bool = False
    retired_symbols: tuple[str, ...] = ()
    forbidden_imports: dict[str, tuple[str, ...]] = field(default_factory=dict)
    unit_dirs: tuple[str, ...] = ("tests/unit", "src/tests/unit")
    integration_dirs: tuple[str, ...] = ("tests/integration", "tests/e2e", "src/tests/integration", "src/tests/e2e")
    ban_mock_in_integration: bool = False
    ban_app_in_unit: bool = False
    max_conftest_files: int | None = None
    allowed_conftest: tuple[str, ...] = ()
    ban_correlated_scalar_subquery: bool = True
    ban_json_column_suffix: bool = False
    ui_design_system: bool = False
    rst_in_markdown_docstrings: bool = False
    delegate_tools: tuple[str, ...] = ("ruff", "oxlint", "biome", "clippy")
    level_overrides: dict[str, str] = field(default_factory=dict)
    disabled_rules: frozenset[str] = frozenset()
    enabled_rules: frozenset[str] = frozenset()
    fakes: tuple[FakeEntry, ...] = ()
    loaded_packs: tuple[str, ...] = ()
    allow_ephemeral: bool = True
    smoothing_k: float = 40.0
    decay_alpha: float = 0.18
