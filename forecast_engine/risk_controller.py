"""Deterministic Python RiskController for paper portfolio writes (NO LLM)."""

from __future__ import annotations

from typing import Any, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field

from agents.schemas import JudgeVerdict
from clients.nse_client import NSEClient
from clients.yfinance_client import YFinanceClient
from forecast_engine.repository import ForecastRepository

MAX_SINGLE_POSITION_PCT = 10.0
MAX_SECTOR_EXPOSURE_PCT = 20.0
MAX_DRAWDOWN_PCT = 15.0
DRAWDOWN_REDUCE_FRACTION = 0.30  # Rule c: reduce all positions by 30%
LOW_CONFIDENCE_THRESHOLD = 50
LOW_CONFIDENCE_REDUCE_FRACTION = 0.50  # Rule d: reduce existing if open
SHOCK_REDUCE_FRACTION = 0.50  # Rule e: reduce existing by 50%


class RiskDecision(BaseModel):
    """Structured outcome from deterministic RiskController evaluation."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["BLOCKED", "EXECUTED", "REDUCED"]
    trade_action: Literal["NONE", "ENTRY", "EXIT", "REDUCE"]
    rule: str
    reason: str
    ticker: str
    sector: str
    position_pct: float = 0.0
    price: float | None = None
    price_source: str = "unavailable"
    drawdown_pct: float = 0.0
    affected_positions: list[dict[str, Any]] = Field(default_factory=list)
    details: str = ""


class RiskController:
    """Hard-coded Python risk engine controlling simulated portfolio_state writes."""

    def __init__(
        self,
        repo: ForecastRepository | None = None,
        *,
        database_url: str | None = None,
        yfinance_client: YFinanceClient | None = None,
        nse_client: NSEClient | None = None,
    ) -> None:
        self.repo = repo or ForecastRepository(database_url=database_url)
        self.yfinance_client = yfinance_client or YFinanceClient()
        self.nse_client = nse_client or NSEClient()

    def _resolve_price_and_drawdown(
        self,
        ticker: str,
        open_positions: list[dict[str, Any]],
        *,
        current_price: float | None = None,
        price_source: str | None = None,
        drawdown_pct: float | None = None,
    ) -> tuple[float | None, str, float]:
        resolved_price = current_price
        resolved_source = price_source or "unavailable"
        market_drawdown_pct = 0.0

        if resolved_price is None:
            try:
                yf_doc = self.yfinance_client.fetch_quote_and_history(
                    ticker=ticker,
                    period="1mo",
                    interval="1d",
                )
                payload = yf_doc.payload or {}
                quote = payload.get("quote") or {}
                history = payload.get("history") or []
                closes = [float(b["Close"]) for b in history if b.get("Close") is not None and float(b["Close"]) > 0]
                if quote.get("last_price"):
                    resolved_price = float(quote["last_price"])
                elif closes:
                    resolved_price = closes[-1]
                if resolved_price is not None:
                    resolved_source = f"yfinance ({ticker})"
                if closes:
                    peak = max(closes)
                    latest = resolved_price or closes[-1]
                    if peak > 0 and latest < peak:
                        market_drawdown_pct = ((peak - latest) / peak) * 100.0
            except Exception:
                resolved_price = None

        if resolved_price is None:
            try:
                clean_sym = ticker.strip().upper().removesuffix(".NS")
                nse_doc = self.nse_client.get_equity_quote(clean_sym)
                data = (nse_doc.payload or {}).get("data") or {}
                price_info = data.get("priceInfo") if isinstance(data, dict) else {}
                raw_last = (
                    (price_info or {}).get("lastPrice")
                    or (data.get("lastPrice") if isinstance(data, dict) else None)
                )
                if raw_last is not None:
                    resolved_price = float(str(raw_last).replace(",", ""))
                    resolved_source = f"NSE ({clean_sym})"
            except Exception:
                pass

        if drawdown_pct is not None:
            return resolved_price, resolved_source, float(drawdown_pct)

        pos_drawdown_pct = 0.0
        if resolved_price is not None:
            target_norm = ticker.strip().upper()
            for pos in open_positions:
                if str(pos["ticker"]).strip().upper() == target_norm:
                    entry = float(pos["entry_price"])
                    if entry > 0 and resolved_price < entry:
                        pos_drawdown_pct = max(pos_drawdown_pct, ((entry - resolved_price) / entry) * 100.0)

        return resolved_price, resolved_source, round(max(market_drawdown_pct, pos_drawdown_pct), 2)

    def _reduce_positions(
        self,
        positions: list[dict[str, Any]],
        *,
        reduce_fraction: float,
        reason: str,
        resolved_price: float | None,
        price_source: str,
        drawdown_pct: float,
    ) -> list[dict[str, Any]]:
        if not positions:
            return []

        close_ids = [str(p["position_id"]) for p in positions if p.get("position_id")]
        new_positions: list[dict[str, Any]] = []
        keep_factor = 1.0 - reduce_fraction
        for pos in positions:
            old_pct = float(pos["position_pct"])
            new_pct = round(old_pct * keep_factor, 4)
            if new_pct <= 0:
                continue
            new_positions.append(
                {
                    "ticker": pos["ticker"],
                    "position_pct": new_pct,
                    "sector": pos["sector"],
                    "entry_price": float(resolved_price or pos["entry_price"]),
                    "status": "open",
                    "simulated": True,
                    "broker_mode": "PAPER_ONLY",
                    "reason": reason,
                    "audit_metadata": {
                        "reason": reason,
                        "prior_position_pct": old_pct,
                        "reduction_fraction": reduce_fraction,
                        "drawdown_pct": drawdown_pct,
                        "price_source": price_source,
                    },
                }
            )

        return self.repo.apply_portfolio_writes(
            close_position_ids=close_ids,
            new_positions=new_positions,
            reason=reason,
        )

    def evaluate_and_execute(
        self,
        judge_json: Mapping[str, Any] | JudgeVerdict,
        *,
        ticker: str = "RELIANCE.NS",
        sector: str = "Energy",
        proposed_position_pct: float = 5.0,
        current_price: float | None = None,
        price_source: str | None = None,
        drawdown_pct: float | None = None,
    ) -> RiskDecision:
        """Apply hard-coded rules a-e to portfolio_state and persist simulated decisions."""
        verdict = (
            judge_json
            if isinstance(judge_json, JudgeVerdict)
            else JudgeVerdict.model_validate(judge_json)
        )
        direction = verdict.forecast.direction
        confidence_pct = verdict.forecast.confidence_pct
        shock_status = verdict.shock_status

        open_positions = self.repo.fetch_open_portfolio_positions()
        resolved_price, resolved_source, resolved_drawdown = self._resolve_price_and_drawdown(
            ticker,
            open_positions,
            current_price=current_price,
            price_source=price_source,
            drawdown_pct=drawdown_pct,
        )

        target_norm = ticker.strip().upper()
        ticker_open = [p for p in open_positions if str(p["ticker"]).strip().upper() == target_norm]

        # Global crisis halt (triggered via defense.trigger_crisis): freeze execution immediately
        global_crisis_active = bool(getattr(self.repo, "is_crisis_mode_active", lambda: False)())
        if global_crisis_active:
            return RiskDecision(
                action="BLOCKED",
                trade_action="NONE",
                rule="crisis_mode_active",
                reason="crisis_mode_active",
                ticker=ticker,
                sector=sector,
                price=resolved_price,
                price_source=resolved_source,
                drawdown_pct=resolved_drawdown,
                details="Global crisis_mode is active; RiskController EXECUTE actions halted with zero portfolio change.",
            )

        # Rule c: Max drawdown 15% (if breached, reduce ALL open positions by 30%)
        if resolved_drawdown > MAX_DRAWDOWN_PCT:
            if open_positions:
                written = self._reduce_positions(
                    open_positions,
                    reduce_fraction=DRAWDOWN_REDUCE_FRACTION,
                    reason="risk_rule_c",
                    resolved_price=resolved_price,
                    price_source=resolved_source,
                    drawdown_pct=resolved_drawdown,
                )
                total_pct = round(sum(float(w["position_pct"]) for w in written), 4)
                return RiskDecision(
                    action="REDUCED",
                    trade_action="REDUCE",
                    rule="risk_rule_c",
                    reason="risk_rule_c",
                    ticker=ticker,
                    sector=sector,
                    position_pct=total_pct,
                    price=resolved_price,
                    price_source=resolved_source,
                    drawdown_pct=resolved_drawdown,
                    affected_positions=written,
                    details=f"Drawdown {resolved_drawdown:.2f}% exceeded {MAX_DRAWDOWN_PCT}%; reduced all open positions by 30%.",
                )
            return RiskDecision(
                action="BLOCKED",
                trade_action="NONE",
                rule="risk_rule_c",
                reason="risk_rule_c",
                ticker=ticker,
                sector=sector,
                price=resolved_price,
                price_source=resolved_source,
                drawdown_pct=resolved_drawdown,
                details=f"Drawdown {resolved_drawdown:.2f}% exceeded {MAX_DRAWDOWN_PCT}%.",
            )

        # Rule e: shock_status in ('crisis', 'unverified') -> BLOCK new entries; REDUCE existing by 50%
        if shock_status in ("crisis", "unverified"):
            positions_to_reduce = (
                open_positions if (shock_status == "crisis" and not ticker_open) else ticker_open
            )
            if positions_to_reduce:
                written = self._reduce_positions(
                    positions_to_reduce,
                    reduce_fraction=SHOCK_REDUCE_FRACTION,
                    reason="risk_rule_e",
                    resolved_price=resolved_price,
                    price_source=resolved_source,
                    drawdown_pct=resolved_drawdown,
                )
                total_pct = round(sum(float(w["position_pct"]) for w in written), 4)
                return RiskDecision(
                    action="REDUCED",
                    trade_action="REDUCE",
                    rule="risk_rule_e",
                    reason="risk_rule_e",
                    ticker=ticker,
                    sector=sector,
                    position_pct=total_pct,
                    price=resolved_price,
                    price_source=resolved_source,
                    drawdown_pct=resolved_drawdown,
                    affected_positions=written,
                    details=f"shock_status={shock_status!r}; blocked new entries and reduced open position(s) by 50%.",
                )
            return RiskDecision(
                action="BLOCKED",
                trade_action="NONE",
                rule="risk_rule_e",
                reason="risk_rule_e",
                ticker=ticker,
                sector=sector,
                price=resolved_price,
                price_source=resolved_source,
                drawdown_pct=resolved_drawdown,
                details=f"shock_status={shock_status!r} blocks new entries.",
            )

        # Rule d: confidence_pct < 50% -> BLOCK new entries; REDUCE existing if open
        if confidence_pct < LOW_CONFIDENCE_THRESHOLD:
            if ticker_open:
                written = self._reduce_positions(
                    ticker_open,
                    reduce_fraction=LOW_CONFIDENCE_REDUCE_FRACTION,
                    reason="risk_rule_d",
                    resolved_price=resolved_price,
                    price_source=resolved_source,
                    drawdown_pct=resolved_drawdown,
                )
                total_pct = round(sum(float(w["position_pct"]) for w in written), 4)
                return RiskDecision(
                    action="REDUCED",
                    trade_action="REDUCE",
                    rule="risk_rule_d",
                    reason="risk_rule_d",
                    ticker=ticker,
                    sector=sector,
                    position_pct=total_pct,
                    price=resolved_price,
                    price_source=resolved_source,
                    drawdown_pct=resolved_drawdown,
                    affected_positions=written,
                    details=f"confidence_pct={confidence_pct}% < {LOW_CONFIDENCE_THRESHOLD}%; reduced open position by 50%.",
                )
            return RiskDecision(
                action="BLOCKED",
                trade_action="NONE",
                rule="risk_rule_d",
                reason="risk_rule_d",
                ticker=ticker,
                sector=sector,
                price=resolved_price,
                price_source=resolved_source,
                drawdown_pct=resolved_drawdown,
                details=f"confidence_pct={confidence_pct}% < {LOW_CONFIDENCE_THRESHOLD}% blocks new entries.",
            )

        # Handle bearish / neutral forecasts once drawdown, shock, and confidence pass
        if direction == "down":
            if ticker_open:
                close_ids = [str(p["position_id"]) for p in ticker_open if p.get("position_id")]
                self.repo.apply_portfolio_writes(
                    close_position_ids=close_ids,
                    new_positions=[],
                    reason="risk_rule_exit",
                )
                return RiskDecision(
                    action="EXECUTED",
                    trade_action="EXIT",
                    rule="risk_rule_exit",
                    reason="risk_rule_exit",
                    ticker=ticker,
                    sector=sector,
                    position_pct=0.0,
                    price=resolved_price,
                    price_source=resolved_source,
                    drawdown_pct=resolved_drawdown,
                    affected_positions=ticker_open,
                    details=f"Simulated exit executed for {ticker} on bearish verified forecast.",
                )
            return RiskDecision(
                action="BLOCKED",
                trade_action="NONE",
                rule="no_open_position_to_exit",
                reason="no_open_position_to_exit",
                ticker=ticker,
                sector=sector,
                price=resolved_price,
                price_source=resolved_source,
                drawdown_pct=resolved_drawdown,
                details="Bearish forecast with no open paper position to exit.",
            )

        if direction == "neutral":
            return RiskDecision(
                action="BLOCKED",
                trade_action="NONE",
                rule="neutral_forecast_no_entry",
                reason="neutral_forecast_no_entry",
                ticker=ticker,
                sector=sector,
                price=resolved_price,
                price_source=resolved_source,
                drawdown_pct=resolved_drawdown,
                details="Neutral forecast does not trigger a new paper entry.",
            )

        # Direction == "up": check Rule a (max single position 10%) and Rule b (max sector 20%)
        proposed_pct = float(proposed_position_pct)
        if proposed_pct <= 0:
            return RiskDecision(
                action="BLOCKED",
                trade_action="NONE",
                rule="risk_rule_a",
                reason="risk_rule_a",
                ticker=ticker,
                sector=sector,
                price=resolved_price,
                price_source=resolved_source,
                drawdown_pct=resolved_drawdown,
                details="Proposed position_pct must be positive.",
            )

        existing_ticker_pct = sum(float(p["position_pct"]) for p in ticker_open)
        if existing_ticker_pct + proposed_pct > MAX_SINGLE_POSITION_PCT:
            return RiskDecision(
                action="BLOCKED",
                trade_action="NONE",
                rule="risk_rule_a",
                reason="risk_rule_a",
                ticker=ticker,
                sector=sector,
                price=resolved_price,
                price_source=resolved_source,
                drawdown_pct=resolved_drawdown,
                details=(
                    f"Single position {existing_ticker_pct + proposed_pct:.2f}% exceeds "
                    f"max {MAX_SINGLE_POSITION_PCT}% limit."
                ),
            )

        existing_sector_pct = sum(
            float(p["position_pct"])
            for p in open_positions
            if str(p["sector"]).strip().lower() == sector.strip().lower()
        )
        if existing_sector_pct + proposed_pct > MAX_SECTOR_EXPOSURE_PCT:
            return RiskDecision(
                action="BLOCKED",
                trade_action="NONE",
                rule="risk_rule_b",
                reason="risk_rule_b",
                ticker=ticker,
                sector=sector,
                price=resolved_price,
                price_source=resolved_source,
                drawdown_pct=resolved_drawdown,
                details=(
                    f"Sector '{sector}' exposure {existing_sector_pct + proposed_pct:.2f}% exceeds "
                    f"max {MAX_SECTOR_EXPOSURE_PCT}% limit."
                ),
            )

        if resolved_price is None or resolved_price <= 0:
            return RiskDecision(
                action="BLOCKED",
                trade_action="NONE",
                rule="missing_market_price",
                reason="missing_market_price",
                ticker=ticker,
                sector=sector,
                price=resolved_price,
                price_source=resolved_source,
                drawdown_pct=resolved_drawdown,
                details="Cannot execute simulated entry without a valid yfinance/NSE market price.",
            )

        written = self.repo.apply_portfolio_writes(
            close_position_ids=[],
            new_positions=[
                {
                    "ticker": ticker,
                    "position_pct": proposed_pct,
                    "sector": sector,
                    "entry_price": resolved_price,
                    "status": "open",
                    "simulated": True,
                    "broker_mode": "PAPER_ONLY",
                    "reason": "risk_rule_approved",
                    "audit_metadata": {
                        "reason": "risk_rule_approved",
                        "price_source": resolved_source,
                        "confidence_pct": confidence_pct,
                        "shock_status": shock_status,
                    },
                }
            ],
            reason="risk_rule_approved",
        )
        return RiskDecision(
            action="EXECUTED",
            trade_action="ENTRY",
            rule="risk_rule_approved",
            reason="risk_rule_approved",
            ticker=ticker,
            sector=sector,
            position_pct=proposed_pct,
            price=resolved_price,
            price_source=resolved_source,
            drawdown_pct=resolved_drawdown,
            affected_positions=written,
            details=f"Simulated entry opened for {ticker} ({proposed_pct:.2f}%) at {resolved_price:.2f} via {resolved_source}.",
        )
