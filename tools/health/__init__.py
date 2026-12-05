"""Multi-language code-health scoring and Zuban type-inspection package for Flow."""

from tools.health.catalog import RULES, render_markdown_reference, rule_by_code
from tools.health.models import (
    Dimension,
    DimensionScore,
    Finding,
    FunctionHotspot,
    HealthConfig,
    Language,
    LanguageSummary,
    RuleLevel,
    RuleSpec,
    ScanReport,
    SuppressedFinding,
    ToolStatus,
    TypeCoverage,
)
from tools.health.runner import analyze_file, analyze_source, run_scan
from tools.health.scoring import build_report, compute_dimension_score, health_band

__all__ = (
    "RULES",
    "Dimension",
    "DimensionScore",
    "Finding",
    "FunctionHotspot",
    "HealthConfig",
    "Language",
    "LanguageSummary",
    "RuleLevel",
    "RuleSpec",
    "ScanReport",
    "SuppressedFinding",
    "ToolStatus",
    "TypeCoverage",
    "analyze_file",
    "analyze_source",
    "build_report",
    "compute_dimension_score",
    "health_band",
    "render_markdown_reference",
    "rule_by_code",
    "run_scan",
)
