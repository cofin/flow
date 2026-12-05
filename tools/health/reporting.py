"""Report formatters (text, markdown, JSON, SARIF 2.1.0, self-contained HTML) and merger."""

import html
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from tools.health.catalog import RULES_BY_CODE
from tools.health.models import (
    Dimension,
    DimensionScore,
    Finding,
    FunctionHotspot,
    Language,
    LanguageSummary,
    RuleLevel,
    ScanReport,
    SuppressedFinding,
    ToolStatus,
    TypeCoverage,
)
from tools.health.scoring import compute_composite, health_band
from tools.health.serialization import decode_json, encode_json
from tools.health.tools_runner import format_install_guide

__all__ = (
    "format_html",
    "format_json",
    "format_markdown",
    "format_report",
    "format_sarif",
    "format_text",
    "merge_json_reports",
)


def format_report(
    report: ScanReport,
    fmt: str,
    *,
    show_findings: bool = False,
    show_advisory: bool = False,
    show_suppressed: bool = False,
    explain: bool = False,
    limit: int = 50,
) -> str:
    """Dispatch ``report`` formatting to the requested output mode."""
    kind = fmt.strip().lower()
    if kind == "json":
        return format_json(report)
    if kind == "markdown" or kind == "md":
        return format_markdown(report, show_findings=show_findings, show_advisory=show_advisory, limit=limit)
    if kind == "sarif":
        return format_sarif(report)
    if kind == "html":
        return format_html(report)
    return format_text(
        report,
        show_findings=show_findings,
        show_advisory=show_advisory,
        show_suppressed=show_suppressed,
        explain=explain,
        limit=limit,
    )


def format_text(
    report: ScanReport,
    *,
    show_findings: bool = False,
    show_advisory: bool = False,
    show_suppressed: bool = False,
    explain: bool = False,
    limit: int = 50,
) -> str:
    """Render a scannable plain-text health summary with optional findings and install hints."""
    status_label = "PASS" if report.passed else "FAIL"
    lines = [
        f"Flow Code Health: {report.composite_score}/100 ({report.band}) [{status_label}]",
        (
            f"Files: {report.file_count} ({report.test_file_count} tests) | "
            f"SLOC: {report.sloc} ({report.test_sloc} test) | "
            f"Findings: {report.required_count} required, "
            f"{report.scored_count} scored, {report.advisory_count} advisory"
        ),
    ]
    if report.suppressed_count or report.baseline_filtered_count:
        lines.append(f"Filtered: {report.suppressed_count} inline pragma, {report.baseline_filtered_count} baseline")
    if report.loaded_packs:
        lines.append(f"Packs: {', '.join(report.loaded_packs)}")
    if report.type_coverage.total_slots > 0:
        cov = report.type_coverage
        lines.append(
            f"Type coverage: {cov.typed_pct:.1f}% typed, {cov.any_pct:.1f}% Any, "
            f"{cov.untyped_pct:.1f}% untyped ({cov.total_slots} slots)"
        )

    lines.append("")
    lines.append("Dimensions:")
    for dim_key, ds in report.dimensions.items():
        lines.append(
            f"  {dim_key:<11} {ds.score:>3}/100 ({ds.band:<13}) "
            f"req={ds.required_count} scored={ds.scored_count} adv={ds.advisory_count} "
            f"density={ds.density:.2f} p95={ds.p95_file_density:.2f}"
        )

    if len(report.languages) > 1:
        lines.append("")
        lines.append("Languages:")
        for lang_key, ls in report.languages.items():
            lines.append(
                f"  {lang_key:<11} {ls.composite_score:>3}/100 ({ls.band:<13}) "
                f"files={ls.file_count} sloc={ls.sloc} req={ls.required_count} scored={ls.scored_count}"
            )

    if report.hotspots:
        lines.append("")
        lines.append("Top hotspots:")
        for spot in report.hotspots[:8]:
            lines.append(
                f"  {spot.file_path}:{spot.line} {spot.symbol} "
                f"score_density={spot.smoothed_density:.1f} pts={spot.points:.1f} ({spot.finding_count} findings)"
            )

    if show_findings or not report.passed:
        visible = [f for f in report.findings if show_advisory or f.level != RuleLevel.ADVISORY]
        if visible:
            lines.append("")
            lines.append(f"Findings (showing {min(len(visible), limit)} of {len(visible)}):")
            for finding in visible[:limit]:
                lines.append(
                    f"  [{finding.level.value.upper():<8}] {finding.file_path}:{finding.line} "
                    f"{finding.code} - {finding.message}"
                )
                if explain:
                    spec = RULES_BY_CODE.get(finding.code)
                    hint = finding.fix_hint or (spec.fix_hint if spec else "")
                    if hint:
                        lines.append(f"             fix: {hint}")

    if show_suppressed and report.suppressed:
        lines.append("")
        lines.append(f"Suppressed ({len(report.suppressed)}):")
        for sup in report.suppressed[:limit]:
            lines.append(f"  {sup.file_path}:{sup.line} {sup.code} ({sup.pragma_target}) -- {sup.reason}")

    missing_tools = [t for t in report.tools if t.status == "missing"]
    if missing_tools:
        lines.append("")
        lines.append(format_install_guide(missing_tools))

    if report.fail_reasons:
        lines.append("")
        lines.append("Check failures:")
        for reason in report.fail_reasons:
            lines.append(f"  - {reason}")

    return "\n".join(lines) + "\n"


def format_markdown(
    report: ScanReport,
    *,
    show_findings: bool = False,
    show_advisory: bool = False,
    limit: int = 50,
) -> str:
    """Render a compact Markdown report suitable for pull request summaries."""
    status = "PASS" if report.passed else "FAIL"
    lines = [
        f"## Code Health: {report.composite_score}/100 (`{report.band}`, {status})",
        "",
        "| Dimension | Score | Band | Required | Scored | Advisory | Density | p95 File |",
        "| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for key, ds in report.dimensions.items():
        lines.append(
            f"| `{key}` | {ds.score} | {ds.band} | {ds.required_count} | {ds.scored_count} | "
            f"{ds.advisory_count} | {ds.density:.2f} | {ds.p95_file_density:.2f} |"
        )
    if report.languages:
        lines.extend(
            [
                "",
                "| Language | Score | Files | SLOC | Required | Scored |",
                "| --- | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for key, ls in report.languages.items():
            lines.append(
                f"| `{key}` | {ls.composite_score} | {ls.file_count} | {ls.sloc} | "
                f"{ls.required_count} | {ls.scored_count} |"
            )
    if show_findings or not report.passed:
        visible = [f for f in report.findings if show_advisory or f.level != RuleLevel.ADVISORY]
        if visible:
            lines.extend(["", "### Findings", ""])
            for finding in visible[:limit]:
                lines.append(
                    f"- **{finding.level.value}** `{finding.code}` at "
                    f"`{finding.file_path}:{finding.line}`: {finding.message}"
                )
    return "\n".join(lines) + "\n"


def format_json(report: ScanReport) -> str:
    """Serialize ``ScanReport`` as formatted JSON."""
    return f"{encode_json(report, indent=2)}\n"


def format_sarif(report: ScanReport) -> str:
    """Serialize ``ScanReport`` as SARIF v2.1.0 JSON for code-scanning upload."""
    rules_map: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []
    for finding in report.findings:
        if finding.code not in rules_map:
            spec = RULES_BY_CODE.get(finding.code)
            rules_map[finding.code] = {
                "id": finding.code,
                "shortDescription": {"text": spec.summary if spec else finding.code},
                "help": {"text": spec.fix_hint if spec else finding.fix_hint or finding.message},
                "properties": {"dimension": finding.dimension.value, "weight": finding.weight},
            }
        sarif_level = (
            "error"
            if finding.level == RuleLevel.REQUIRED
            else ("warning" if finding.level == RuleLevel.SCORED else "note")
        )
        results.append(
            {
                "ruleId": finding.code,
                "level": sarif_level,
                "message": {"text": finding.message},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": finding.file_path},
                            "region": {
                                "startLine": max(1, finding.line),
                                "startColumn": max(1, finding.column),
                            },
                        }
                    }
                ],
            }
        )
    sarif = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "flow-health",
                        "informationUri": "https://github.com/cofin/flow",
                        "rules": list(rules_map.values()),
                    }
                },
                "results": results,
            }
        ],
    }
    return f"{encode_json(sarif, indent=2)}\n"


def format_html(report: ScanReport) -> str:
    """Render a self-contained single-file HTML report with zero external CDN assets."""
    dim_cards = []
    for key, ds in report.dimensions.items():
        color = _score_color(ds.score)
        dim_cards.append(
            f'<div class="card"><div class="label">{html.escape(key)}</div>'
            f'<div class="score" style="color:{color}">{ds.score}</div>'
            f'<div class="meta">{html.escape(ds.band)} · req {ds.required_count} · scored {ds.scored_count}</div>'
            f'<div class="bar"><span style="width:{ds.score}%;background:{color}"></span></div></div>'
        )
    lang_rows = "".join(
        f"<tr><td>{html.escape(k)}</td><td>{ls.composite_score}</td><td>{ls.file_count}</td>"
        f"<td>{ls.sloc}</td><td>{ls.required_count}</td><td>{ls.scored_count}</td></tr>"
        for k, ls in report.languages.items()
    )
    hotspot_rows = "".join(
        f"<tr><td>{html.escape(h.file_path)}:{h.line}</td><td>{html.escape(h.symbol)}</td>"
        f"<td>{html.escape(h.language.value)}</td><td>{h.smoothed_density:.1f}</td><td>{h.finding_count}</td></tr>"
        for h in report.hotspots
    )
    finding_rows = "".join(
        f'<tr data-level="{html.escape(f.level.value)}">'
        f'<td><span class="pill {html.escape(f.level.value)}">{html.escape(f.level.value)}</span></td>'
        f"<td><code>{html.escape(f.code)}</code></td>"
        f"<td>{html.escape(f.file_path)}:{f.line}</td>"
        f"<td>{html.escape(f.message)}</td></tr>"
        for f in report.findings[:300]
    )
    empty_hotspots = '<tr><td colspan="5">No hotspots recorded.</td></tr>'
    empty_findings = '<tr><td colspan="4">No findings.</td></tr>'
    hotspot_body = hotspot_rows or empty_hotspots
    finding_body = finding_rows or empty_findings
    filter_script = (
        "<script>"
        "function filterRows(lvl){"
        "document.querySelectorAll('#findings tbody tr[data-level]').forEach(function(r){"
        "r.style.display=(lvl==='all'||r.dataset.level===lvl)?'':'none';"
        "});}"
        "</script>"
    )
    badge_color = "#137333" if report.passed else "#c5221f"
    status_txt = "PASS" if report.passed else "FAIL"
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>Flow Code Health Report</title>"
        "<style>"
        "body{font-family:system-ui,-apple-system,sans-serif;margin:0;padding:24px;"
        "background:#f8f9fa;color:#202124}"
        ".wrap{max-width:1120px;margin:0 auto}"
        ".hero{display:flex;justify-content:space-between;align-items:center;"
        "background:#fff;padding:20px 24px;border-radius:12px;"
        "border:1px solid #dadce0;margin-bottom:20px}"
        ".grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));"
        "gap:12px;margin-bottom:20px}"
        ".card{background:#fff;border:1px solid #dadce0;border-radius:10px;padding:14px}"
        ".label{font-size:12px;text-transform:uppercase;color:#5f6368;letter-spacing:.04em}"
        ".score{font-size:32px;font-weight:700;margin:4px 0}"
        ".meta{font-size:12px;color:#5f6368;margin-bottom:8px}"
        ".bar{height:6px;background:#e8eaed;border-radius:3px;overflow:hidden}"
        ".bar span{display:block;height:100%}"
        "table{width:100%;border-collapse:collapse;background:#fff;"
        "border:1px solid #dadce0;border-radius:10px;overflow:hidden;"
        "margin-bottom:20px;font-size:13px}"
        "th,td{text-align:left;padding:8px 12px;border-bottom:1px solid #e8eaed}"
        "th{background:#f1f3f4;font-weight:600}"
        ".pill{display:inline-block;padding:2px 8px;border-radius:999px;"
        "font-size:11px;font-weight:600}"
        ".pill.required{background:#fce8e6;color:#c5221f}"
        ".pill.scored{background:#fef7e0;color:#b06000}"
        ".pill.advisory{background:#e8f0fe;color:#1967d2}"
        ".filters{margin-bottom:10px;display:flex;gap:8px}"
        "button{border:1px solid #dadce0;background:#fff;border-radius:6px;"
        "padding:5px 10px;cursor:pointer}"
        '</style></head><body><div class="wrap">'
        '<div class="hero"><div><h1 style="margin:0 0 4px">Flow Code Health</h1>'
        f'<div class="meta">{html.escape(report.root)} · {report.file_count} files · '
        f"{report.sloc} SLOC</div></div>"
        '<div style="text-align:right">'
        f'<div style="font-size:38px;font-weight:700;color:{_score_color(report.composite_score)}">'
        f"{report.composite_score}/100</div>"
        f'<span class="pill" style="background:{badge_color};color:#fff">'
        f"{status_txt} · {html.escape(report.band)}</span></div></div>"
        f'<div class="grid">{"".join(dim_cards)}</div>'
        "<h2>Languages</h2><table><thead><tr><th>Language</th><th>Score</th>"
        "<th>Files</th><th>SLOC</th><th>Required</th><th>Scored</th></tr></thead>"
        f"<tbody>{lang_rows}</tbody></table>"
        "<h2>Hotspots</h2><table><thead><tr><th>Location</th><th>Symbol</th>"
        "<th>Language</th><th>Smoothed Density</th><th>Findings</th></tr></thead>"
        f"<tbody>{hotspot_body}</tbody></table>"
        '<h2>Findings</h2><div class="filters">'
        "<button onclick=\"filterRows('all')\">All</button>"
        "<button onclick=\"filterRows('required')\">Required</button>"
        "<button onclick=\"filterRows('scored')\">Scored</button>"
        "<button onclick=\"filterRows('advisory')\">Advisory</button></div>"
        '<table id="findings"><thead><tr><th>Level</th><th>Rule</th>'
        "<th>Location</th><th>Message</th></tr></thead>"
        f"<tbody>{finding_body}</tbody></table>"
        f"{filter_script}"
        "</div></body></html>\n"
    )


def merge_json_reports(paths: Sequence[Path]) -> ScanReport:
    """Re-aggregate one or more saved JSON ``ScanReport`` files for HTML/SARIF rendering."""
    raw_reports: list[dict[str, Any]] = []
    for path in paths:
        data = decode_json(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            raw_reports.append(data)
    if not raw_reports:
        return ScanReport(
            root="",
            composite_score=100,
            band="clean",
            passed=True,
            file_count=0,
            test_file_count=0,
            sloc=0,
            test_sloc=0,
            required_count=0,
            scored_count=0,
            advisory_count=0,
            suppressed_count=0,
            baseline_filtered_count=0,
            dimensions={},
            languages={},
            type_coverage=TypeCoverage(),
            hotspots=(),
            findings=(),
            suppressed=(),
            tools=(),
            loaded_packs=(),
        )

    findings: list[Finding] = []
    suppressed: list[SuppressedFinding] = []
    hotspots: list[FunctionHotspot] = []
    tools: list[ToolStatus] = []
    packs: list[str] = []
    dim_buckets: dict[str, list[DimensionScore]] = {}
    lang_map: dict[str, LanguageSummary] = {}
    typed = any_s = untyped = 0
    files = test_files = sloc = test_sloc = base_filt = 0

    for rep in raw_reports:
        files += int(rep.get("file_count") or 0)
        test_files += int(rep.get("test_file_count") or 0)
        sloc += int(rep.get("sloc") or 0)
        test_sloc += int(rep.get("test_sloc") or 0)
        base_filt += int(rep.get("baseline_filtered_count") or 0)
        cov = rep.get("type_coverage") or {}
        typed += int(cov.get("typed_slots") or 0)
        any_s += int(cov.get("any_slots") or 0)
        untyped += int(cov.get("untyped_slots") or 0)
        for p in rep.get("loaded_packs") or []:
            if str(p) not in packs:
                packs.append(str(p))
        for item in rep.get("findings") or []:
            findings.append(
                Finding(
                    code=str(item["code"]),
                    dimension=Dimension(item["dimension"]),
                    level=RuleLevel(item["level"]),
                    weight=float(item["weight"]),
                    language=Language(item["language"]),
                    file_path=str(item["file_path"]),
                    line=int(item["line"]),
                    message=str(item["message"]),
                    symbol=str(item.get("symbol") or ""),
                    snippet=str(item.get("snippet") or ""),
                    fix_hint=str(item.get("fix_hint") or ""),
                    source=str(item.get("source") or "builtin"),
                    column=int(item.get("column") or 1),
                )
            )
        for item in rep.get("suppressed") or []:
            suppressed.append(
                SuppressedFinding(
                    code=str(item["code"]),
                    file_path=str(item["file_path"]),
                    line=int(item["line"]),
                    reason=str(item["reason"]),
                    pragma_target=str(item["pragma_target"]),
                )
            )
        for item in rep.get("hotspots") or []:
            hotspots.append(
                FunctionHotspot(
                    file_path=str(item["file_path"]),
                    symbol=str(item["symbol"]),
                    line=int(item["line"]),
                    language=Language(item["language"]),
                    sloc=int(item["sloc"]),
                    points=float(item["points"]),
                    smoothed_density=float(item["smoothed_density"]),
                    finding_count=int(item["finding_count"]),
                )
            )
        for item in rep.get("tools") or []:
            tools.append(
                ToolStatus(
                    name=str(item["name"]),
                    language=str(item["language"]),
                    status=str(item["status"]),
                    command=tuple(str(c) for c in (item.get("command") or ())),
                    install_hint=str(item.get("install_hint") or ""),
                    detail=str(item.get("detail") or ""),
                )
            )
        for d_key, ds in (rep.get("dimensions") or {}).items():
            dim_buckets.setdefault(d_key, []).append(
                DimensionScore(
                    dimension=Dimension(ds["dimension"]),
                    score=int(ds["score"]),
                    band=str(ds["band"]),
                    sloc=int(ds["sloc"]),
                    points=float(ds["points"]),
                    density=float(ds["density"]),
                    p95_file_density=float(ds["p95_file_density"]),
                    effective_density=float(ds["effective_density"]),
                    required_count=int(ds["required_count"]),
                    scored_count=int(ds["scored_count"]),
                    advisory_count=int(ds["advisory_count"]),
                )
            )
        for l_key, ls in (rep.get("languages") or {}).items():
            lang_map[l_key] = LanguageSummary(
                language=Language(ls["language"]),
                file_count=int(ls["file_count"]),
                test_file_count=int(ls["test_file_count"]),
                sloc=int(ls["sloc"]),
                test_sloc=int(ls["test_sloc"]),
                composite_score=int(ls["composite_score"]),
                band=str(ls["band"]),
                required_count=int(ls["required_count"]),
                scored_count=int(ls["scored_count"]),
                advisory_count=int(ls["advisory_count"]),
                dimensions={},
                type_coverage=TypeCoverage(),
            )

    merged_dims: dict[str, DimensionScore] = {}
    for d_key, items in dim_buckets.items():
        avg_score = round(sum(i.score for i in items) / len(items))
        merged_dims[d_key] = DimensionScore(
            dimension=Dimension(d_key),
            score=avg_score,
            band=health_band(avg_score),
            sloc=sum(i.sloc for i in items),
            points=round(sum(i.points for i in items), 2),
            density=round(sum(i.density for i in items) / len(items), 2),
            p95_file_density=round(max(i.p95_file_density for i in items), 2),
            effective_density=round(sum(i.effective_density for i in items) / len(items), 2),
            required_count=sum(i.required_count for i in items),
            scored_count=sum(i.scored_count for i in items),
            advisory_count=sum(i.advisory_count for i in items),
        )
    composite = compute_composite(list(merged_dims.values()))
    req = sum(1 for f in findings if f.level == RuleLevel.REQUIRED)
    scored = sum(1 for f in findings if f.level == RuleLevel.SCORED)
    adv = sum(1 for f in findings if f.level == RuleLevel.ADVISORY)
    hotspots.sort(key=lambda h: (-h.smoothed_density, -h.points, h.file_path))
    return ScanReport(
        root=str(raw_reports[0].get("root") or ""),
        composite_score=composite,
        band=health_band(composite),
        passed=all(bool(r.get("passed", True)) for r in raw_reports),
        file_count=files,
        test_file_count=test_files,
        sloc=sloc,
        test_sloc=test_sloc,
        required_count=req,
        scored_count=scored,
        advisory_count=adv,
        suppressed_count=len(suppressed),
        baseline_filtered_count=base_filt,
        dimensions=merged_dims,
        languages=lang_map,
        type_coverage=TypeCoverage(typed_slots=typed, any_slots=any_s, untyped_slots=untyped),
        hotspots=tuple(hotspots[:15]),
        findings=tuple(findings),
        suppressed=tuple(suppressed),
        tools=tuple(tools),
        loaded_packs=tuple(packs),
    )


def _score_color(score: int) -> str:
    """Pick an accessible high-contrast color token for a 0-100 score."""
    if score >= 85:
        return "#137333"
    if score >= 70:
        return "#b06000"
    return "#c5221f"
