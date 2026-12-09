"""Forecast formatter and final response builder with mandatory compliance guardrail."""

from __future__ import annotations

import html
from typing import Any, Literal, Mapping

from agents.schemas import JudgeVerdict
from forecast_engine.citations import render_citations
from forecast_engine.repository import ForecastRepository
from forecast_engine.risk_controller import RiskController, RiskDecision

MANDATORY_GUARDRAIL = (
    "EDUCATIONAL RESEARCH ONLY. NOT FINANCIAL ADVICE. PAPER TRADING ONLY — "
    "NO REAL MONEY AT RISK. PAST PERFORMANCE IS NOT INDICATIVE OF FUTURE RESULTS."
)


def format_forecast(
    judge_json: Mapping[str, Any] | JudgeVerdict,
    decision: RiskDecision,
) -> str:
    """Format JudgeVerdict + deterministic RiskController decision into human-readable summary."""
    verdict = (
        judge_json
        if isinstance(judge_json, JudgeVerdict)
        else JudgeVerdict.model_validate(judge_json)
    )
    direction = verdict.forecast.direction
    confidence_pct = verdict.forecast.confidence_pct

    if decision.action == "BLOCKED":
        headline = (
            f"Forecast: {direction} ({confidence_pct}%). "
            f"Risk controller BLOCKED execution due to {decision.rule}. "
            "Paper portfolio unchanged."
        )
    else:
        price_str = f"{decision.price:.2f}" if decision.price is not None else "N/A"
        if decision.trade_action == "ENTRY":
            trade_verb = "simulated trade entry"
        elif decision.trade_action == "EXIT":
            trade_verb = "simulated trade exit"
        else:
            trade_verb = f"simulated trade reduction ({decision.position_pct:.2f}% remaining)"

        headline = (
            f"Forecast: {direction} ({confidence_pct}%). "
            f"Risk controller {decision.action}: {trade_verb} for {decision.ticker} "
            f"({decision.position_pct:.2f}% paper capital) at price {price_str} "
            f"[price source: {decision.price_source}, reason={decision.reason}]."
        )

    lines = [
        headline,
        f"Target ({verdict.forecast.horizon_weeks}w): {verdict.forecast.target_description}",
        f"Shock Status: {verdict.shock_status} | Uncertainty: {verdict.uncertainty_note}",
    ]
    if verdict.contradictions:
        conflict_lines = [
            f"- {c.claim} (resolution: {c.resolution})" for c in verdict.contradictions
        ]
        lines.append("Contradictions:\n" + "\n".join(conflict_lines))
    return "\n".join(lines)


def build_response(
    judge_json: Mapping[str, Any] | JudgeVerdict,
    *,
    ticker: str = "RELIANCE.NS",
    sector: str = "Energy",
    proposed_position_pct: float = 5.0,
    current_price: float | None = None,
    price_source: str | None = None,
    drawdown_pct: float | None = None,
    decision: RiskDecision | None = None,
    repo: ForecastRepository | None = None,
    risk_controller: RiskController | None = None,
    database_url: str | None = None,
    output_format: Literal["markdown", "html"] = "markdown",
) -> str:
    """Render verified citations, run RiskController, and return formatted output + guardrail."""
    active_repo = repo or ForecastRepository(database_url=database_url)

    # 1. Verify and render citations FIRST; raises BrokenCitationError on missing/injected card_ids.
    citation_block = render_citations(
        judge_json,
        repo=active_repo,
        output_format=output_format,
    )

    # 2. Evaluate deterministic risk rules (no LLM decides risk).
    active_controller = risk_controller or RiskController(repo=active_repo)
    resolved_decision = decision or active_controller.evaluate_and_execute(
        judge_json,
        ticker=ticker,
        sector=sector,
        proposed_position_pct=proposed_position_pct,
        current_price=current_price,
        price_source=price_source,
        drawdown_pct=drawdown_pct,
    )

    # 3. Format forecast + citations + mandatory guardrail.
    forecast_body = format_forecast(judge_json, resolved_decision)

    if output_format == "html":
        escaped_body = "<br/>".join(html.escape(line) for line in forecast_body.splitlines())
        return (
            f"<div class=\"forecast-response\">"
            f"<p>{escaped_body}</p>"
            f"<h3>Citations</h3>{citation_block}"
            f"<p class=\"guardrail\"><strong>{html.escape(MANDATORY_GUARDRAIL)}</strong></p>"
            f"</div>"
        )

    return (
        f"{forecast_body}\n\n"
        f"Citations:\n{citation_block}\n\n"
        f"{MANDATORY_GUARDRAIL}"
    )
