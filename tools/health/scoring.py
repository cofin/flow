"""Uniform multi-language scoring algorithm for Flow code-health checks.

Combines three signals:
1. Binary ``required`` contract checks that are never diluted by repository size.
2. Independent 0-100 dimension scores smoothed with an Empirical Bayes prior and
   weighted with the 95th-percentile file density so hotspots cannot hide inside
   large clean trees.
3. Minimum-sensitive composite index (``0.70 * mean + 0.30 * min``) so strength in
   one dimension cannot mask weakness in another.
"""

import math
from collections import defaultdict
from collections.abc import Sequence

from tools.health.models import (
    Dimension,
    DimensionScore,
    FileAnalysis,
    Finding,
    FunctionHotspot,
    HealthConfig,
    Language,
    LanguageSummary,
    RuleLevel,
    ScanReport,
    SuppressedFinding,
    ToolStatus,
    TypeCoverage,
)

__all__ = (
    "build_report",
    "compute_composite",
    "compute_dimension_score",
    "health_band",
    "percentile_95",
    "rank_hotspots",
)

MIN_HOTSPOT_FILE_SLOC = 15
FUNCTION_SMOOTHING_K = 25.0


def health_band(score: int) -> str:
    """Map a 0-100 health score to its plain-English label."""
    if score >= 95:
        return "clean"
    if score >= 85:
        return "healthy"
    if score >= 70:
        return "watch"
    if score >= 50:
        return "degraded"
    return "action-needed"


def percentile_95(values: Sequence[float]) -> float:
    """Return the linear-interpolated 95th percentile of ``values``."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = 0.95 * (len(ordered) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    frac = rank - low
    return ordered[low] + frac * (ordered[high] - ordered[low])


def compute_dimension_score(
    dimension: Dimension,
    total_sloc: int,
    findings: Sequence[Finding],
    file_sloc_map: dict[str, int],
    *,
    smoothing_k: float = 40.0,
    decay_alpha: float = 0.18,
) -> DimensionScore:
    """Compute a smoothed, hotspot-sensitive 0-100 score for one dimension."""
    required_count = 0
    scored_count = 0
    advisory_count = 0
    total_points = 0.0
    points_by_file: dict[str, float] = defaultdict(float)

    for finding in findings:
        if finding.dimension != dimension:
            continue
        if finding.level == RuleLevel.REQUIRED:
            required_count += 1
            total_points += finding.weight
            points_by_file[finding.file_path] += finding.weight
        elif finding.level == RuleLevel.SCORED:
            scored_count += 1
            total_points += finding.weight
            points_by_file[finding.file_path] += finding.weight
        else:
            advisory_count += 1

    denom = max(1.0, float(total_sloc) + smoothing_k)
    density = (100.0 * total_points) / denom

    file_densities: list[float] = []
    for fpath, fsloc in file_sloc_map.items():
        if fsloc < MIN_HOTSPOT_FILE_SLOC and points_by_file.get(fpath, 0.0) == 0.0:
            continue
        f_pts = points_by_file.get(fpath, 0.0)
        file_densities.append((100.0 * f_pts) / max(1.0, float(fsloc) + smoothing_k))

    p95_val = percentile_95(file_densities)
    effective = (0.65 * density) + (0.35 * p95_val) if file_densities else density
    raw_score = 100.0 * math.exp(-decay_alpha * effective)
    bounded = max(0, min(100, round(raw_score)))
    if total_points == 0.0:
        bounded = 100

    return DimensionScore(
        dimension=dimension,
        score=bounded,
        band=health_band(bounded),
        sloc=total_sloc,
        points=round(total_points, 2),
        density=round(density, 2),
        p95_file_density=round(p95_val, 2),
        effective_density=round(effective, 2),
        required_count=required_count,
        scored_count=scored_count,
        advisory_count=advisory_count,
    )


def compute_composite(dimension_scores: Sequence[DimensionScore]) -> int:
    """Compute the minimum-sensitive composite health index on 0..100."""
    if not dimension_scores:
        return 100
    values = [item.score for item in dimension_scores]
    mean_val = sum(values) / len(values)
    min_val = min(values)
    return max(0, min(100, round((0.70 * mean_val) + (0.30 * min_val))))


def rank_hotspots(
    analyses: Sequence[FileAnalysis],
    active_findings: Sequence[Finding],
    *,
    limit: int = 10,
) -> tuple[FunctionHotspot, ...]:
    """Rank top function hotspots using Empirical Bayes shrinkage."""
    if limit <= 0:
        return ()
    fn_meta: dict[tuple[str, str], tuple[int, int, Language]] = {}
    for analysis in analyses:
        for symbol, (start_line, sloc) in analysis.function_sloc.items():
            fn_meta[(analysis.file_path, symbol)] = (start_line, max(1, sloc), analysis.language)

    fn_points: dict[tuple[str, str], float] = defaultdict(float)
    fn_counts: dict[tuple[str, str], int] = defaultdict(int)
    fn_lang: dict[tuple[str, str], Language] = {}
    fn_line: dict[tuple[str, str], int] = {}

    for finding in active_findings:
        if finding.level == RuleLevel.ADVISORY or finding.weight <= 0.0:
            continue
        sym = finding.symbol or "<module>"
        key = (finding.file_path, sym)
        fn_points[key] += finding.weight
        fn_counts[key] += 1
        fn_lang[key] = finding.language
        fn_line[key] = min(fn_line.get(key, finding.line), finding.line)

    hotspots: list[FunctionHotspot] = []
    for (fpath, sym), pts in fn_points.items():
        line_no, sloc, lang = fn_meta.get((fpath, sym), (fn_line[(fpath, sym)], 20, fn_lang[(fpath, sym)]))
        smoothed = (100.0 * pts) / (float(sloc) + FUNCTION_SMOOTHING_K)
        hotspots.append(
            FunctionHotspot(
                file_path=fpath,
                symbol=sym,
                line=line_no,
                language=lang,
                sloc=sloc,
                points=round(pts, 2),
                smoothed_density=round(smoothed, 2),
                finding_count=fn_counts[(fpath, sym)],
            )
        )
    hotspots.sort(key=lambda item: (-item.smoothed_density, -item.points, item.file_path, item.line))
    return tuple(hotspots[:limit])


def build_report(
    root: str,
    analyses: Sequence[FileAnalysis],
    *,
    extra_findings: Sequence[Finding] = (),
    tools: Sequence[ToolStatus] = (),
    config: HealthConfig | None = None,
    baseline_fingerprints: set[str] | None = None,
    changed_only: bool = False,
    top_hotspots: int = 10,
) -> ScanReport:
    """Aggregate per-file analyses and native tool findings into one ``ScanReport``."""
    cfg = config or HealthConfig()
    baseline = baseline_fingerprints or set()

    all_findings: list[Finding] = []
    all_suppressed: list[SuppressedFinding] = []
    for analysis in analyses:
        all_findings.extend(analysis.findings)
        all_suppressed.extend(analysis.suppressed)
    all_findings.extend(extra_findings)

    filtered_findings: list[Finding] = []
    baseline_filtered = 0
    for finding in all_findings:
        if baseline and finding.fingerprint() in baseline:
            baseline_filtered += 1
            continue
        filtered_findings.append(finding)

    filtered_findings.sort(key=lambda f: (_level_rank(f.level), f.file_path, f.line, f.code))

    prod_sloc_map: dict[str, int] = {}
    test_sloc_map: dict[str, int] = {}
    all_sloc_map: dict[str, int] = {}
    total_typed = 0
    total_any = 0
    total_untyped = 0
    by_lang_analyses: dict[Language, list[FileAnalysis]] = defaultdict(list)

    for analysis in analyses:
        by_lang_analyses[analysis.language].append(analysis)
        all_sloc_map[analysis.file_path] = analysis.sloc
        if analysis.is_test:
            test_sloc_map[analysis.file_path] = analysis.sloc
        else:
            prod_sloc_map[analysis.file_path] = analysis.sloc
            total_typed += analysis.type_coverage.typed_slots
            total_any += analysis.type_coverage.any_slots
            total_untyped += analysis.type_coverage.untyped_slots

    prod_sloc = sum(prod_sloc_map.values())
    test_sloc = sum(test_sloc_map.values())
    total_sloc = prod_sloc + test_sloc

    dims = _compute_dimensions_map(
        filtered_findings,
        all_sloc_map,
        test_sloc_map,
        has_tests=bool(test_sloc_map),
        smoothing_k=cfg.smoothing_k,
        decay_alpha=cfg.decay_alpha,
    )
    active_dims = [dims[d.value] for d in Dimension if d.value in dims]
    composite = compute_composite(active_dims)

    by_lang_findings: dict[Language, list[Finding]] = defaultdict(list)
    for finding in filtered_findings:
        by_lang_findings[finding.language].append(finding)

    lang_summaries: dict[str, LanguageSummary] = {}
    for lang in sorted(by_lang_analyses.keys(), key=lambda item: item.value):
        l_analyses = by_lang_analyses[lang]
        l_findings = by_lang_findings.get(lang, [])
        l_all_map = {a.file_path: a.sloc for a in l_analyses}
        l_test_map = {a.file_path: a.sloc for a in l_analyses if a.is_test}
        l_dims = _compute_dimensions_map(
            l_findings,
            l_all_map,
            l_test_map,
            has_tests=bool(l_test_map),
            smoothing_k=cfg.smoothing_k,
            decay_alpha=cfg.decay_alpha,
        )
        l_comp = compute_composite(list(l_dims.values()))
        l_cov = TypeCoverage(
            typed_slots=sum(a.type_coverage.typed_slots for a in l_analyses if not a.is_test),
            any_slots=sum(a.type_coverage.any_slots for a in l_analyses if not a.is_test),
            untyped_slots=sum(a.type_coverage.untyped_slots for a in l_analyses if not a.is_test),
        )
        lang_summaries[lang.value] = LanguageSummary(
            language=lang,
            file_count=len(l_analyses),
            test_file_count=len(l_test_map),
            sloc=sum(l_all_map.values()),
            test_sloc=sum(l_test_map.values()),
            composite_score=l_comp,
            band=health_band(l_comp),
            required_count=sum(1 for f in l_findings if f.level == RuleLevel.REQUIRED),
            scored_count=sum(1 for f in l_findings if f.level == RuleLevel.SCORED),
            advisory_count=sum(1 for f in l_findings if f.level == RuleLevel.ADVISORY),
            dimensions=l_dims,
            type_coverage=l_cov,
        )

    req_total = sum(1 for f in filtered_findings if f.level == RuleLevel.REQUIRED)
    scored_total = sum(1 for f in filtered_findings if f.level == RuleLevel.SCORED)
    adv_total = sum(1 for f in filtered_findings if f.level == RuleLevel.ADVISORY)

    fail_reasons: list[str] = []
    if cfg.fail_on_required and req_total > 0:
        fail_reasons.append(f"{req_total} required contract check(s) failed")
    if cfg.min_score is not None and composite < cfg.min_score:
        fail_reasons.append(f"composite score {composite} is below minimum {cfg.min_score}")

    return ScanReport(
        root=root,
        composite_score=composite,
        band=health_band(composite),
        passed=not fail_reasons,
        file_count=len(analyses),
        test_file_count=len(test_sloc_map),
        sloc=total_sloc,
        test_sloc=test_sloc,
        required_count=req_total,
        scored_count=scored_total,
        advisory_count=adv_total,
        suppressed_count=len(all_suppressed),
        baseline_filtered_count=baseline_filtered,
        dimensions=dims,
        languages=lang_summaries,
        type_coverage=TypeCoverage(
            typed_slots=total_typed,
            any_slots=total_any,
            untyped_slots=total_untyped,
        ),
        hotspots=rank_hotspots(analyses, filtered_findings, limit=top_hotspots),
        findings=tuple(filtered_findings),
        suppressed=tuple(all_suppressed),
        tools=tuple(tools),
        loaded_packs=cfg.loaded_packs,
        changed_only=changed_only,
        min_score=cfg.min_score,
        fail_reasons=tuple(fail_reasons),
    )


def _compute_dimensions_map(
    findings: Sequence[Finding],
    all_sloc_map: dict[str, int],
    test_sloc_map: dict[str, int],
    *,
    has_tests: bool,
    smoothing_k: float,
    decay_alpha: float,
) -> dict[str, DimensionScore]:
    """Compute scores for every applicable dimension."""
    result: dict[str, DimensionScore] = {}
    all_sloc = sum(all_sloc_map.values())
    test_sloc = sum(test_sloc_map.values())
    for dim in (Dimension.BOUNDARIES, Dimension.CRUFT, Dimension.TYPING, Dimension.STRUCTURE):
        result[dim.value] = compute_dimension_score(
            dim,
            all_sloc,
            findings,
            all_sloc_map,
            smoothing_k=smoothing_k,
            decay_alpha=decay_alpha,
        )
    if has_tests or any(f.dimension == Dimension.TESTS for f in findings):
        result[Dimension.TESTS.value] = compute_dimension_score(
            Dimension.TESTS,
            test_sloc or all_sloc,
            findings,
            test_sloc_map or all_sloc_map,
            smoothing_k=smoothing_k,
            decay_alpha=decay_alpha,
        )
    return result


def _level_rank(level: RuleLevel) -> int:
    """Sort rank placing required findings before scored and advisory."""
    if level == RuleLevel.REQUIRED:
        return 0
    if level == RuleLevel.SCORED:
        return 1
    return 2
