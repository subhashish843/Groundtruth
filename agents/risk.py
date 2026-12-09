"""RiskAgent: deterministic portfolio exposure and yfinance volatility/drawdown analyzer."""

from __future__ import annotations

import math
from statistics import pstdev
from typing import Literal

from agents.repository import AgentRepository
from agents.schemas import RiskState
from clients.yfinance_client import SourceDocument, YFinanceClient


class RiskAgent:
    """Evaluates portfolio_state concentration and yfinance market volatility."""

    def __init__(
        self,
        repo: AgentRepository,
        yfinance_client: YFinanceClient | None = None,
        *,
        crisis_vol_threshold_pct: float = 45.0,
        crisis_drawdown_threshold_pct: float = 10.0,
        crisis_daily_drop_pct: float = -4.0,
    ) -> None:
        self.repo = repo
        self.yfinance_client = yfinance_client or YFinanceClient()
        self.crisis_vol_threshold_pct = crisis_vol_threshold_pct
        self.crisis_drawdown_threshold_pct = crisis_drawdown_threshold_pct
        self.crisis_daily_drop_pct = crisis_daily_drop_pct

    @staticmethod
    def _compute_market_metrics(market_doc: SourceDocument) -> tuple[float, float, float, float | None]:
        """Compute (annualized_vol_pct, market_drawdown_pct, worst_daily_return_pct, latest_close)."""
        payload = market_doc.payload or {}
        history = payload.get("history") or []
        closes: list[float] = []
        for bar in history:
            close_val = bar.get("Close")
            if close_val is not None:
                val = float(close_val)
                if val > 0:
                    closes.append(val)

        if not closes:
            quote = payload.get("quote") or {}
            last_price = quote.get("last_price")
            return 0.0, 0.0, 0.0, (float(last_price) if last_price else None)

        latest_close = closes[-1]
        peak_close = max(closes)
        market_drawdown_pct = max(0.0, ((peak_close - latest_close) / peak_close) * 100.0) if peak_close > 0 else 0.0

        if len(closes) < 2:
            return 0.0, market_drawdown_pct, 0.0, latest_close

        returns = [(closes[i] - closes[i - 1]) / closes[i - 1] for i in range(1, len(closes)) if closes[i - 1] > 0]
        if not returns:
            return 0.0, market_drawdown_pct, 0.0, latest_close

        daily_vol = pstdev(returns) if len(returns) >= 2 else abs(returns[0])
        annualized_vol_pct = daily_vol * math.sqrt(252.0) * 100.0
        worst_daily_return_pct = min(returns) * 100.0
        return annualized_vol_pct, market_drawdown_pct, worst_daily_return_pct, latest_close

    def run(
        self,
        ticker: str = "RELIANCE.NS",
        *,
        period: str = "1mo",
        market_doc: SourceDocument | None = None,
    ) -> RiskState:
        """Compute RiskState from open portfolio_state rows and yfinance volatility."""
        positions = self.repo.fetch_open_portfolio_positions()
        sector_exposure: dict[str, float] = {}
        total_exposure = 0.0
        for pos in positions:
            sector = str(pos["sector"])
            pct = float(pos["position_pct"])
            sector_exposure[sector] = round(sector_exposure.get(sector, 0.0) + pct, 4)
            total_exposure += pct

        doc = market_doc or self.yfinance_client.fetch_quote_and_history(
            ticker=ticker,
            period=period,
            interval="1d",
        )
        annualized_vol_pct, market_drawdown_pct, worst_daily_return_pct, latest_close = self._compute_market_metrics(doc)

        position_drawdown_pct = 0.0
        if latest_close is not None:
            normalized_target = ticker.strip().upper()
            for pos in positions:
                pos_ticker = str(pos["ticker"]).strip().upper()
                entry_price = float(pos["entry_price"])
                if pos_ticker == normalized_target and entry_price > 0 and latest_close < entry_price:
                    dd = ((entry_price - latest_close) / entry_price) * 100.0
                    position_drawdown_pct = max(position_drawdown_pct, dd)

        drawdown_pct = round(max(market_drawdown_pct, position_drawdown_pct), 2)
        max_sector_exposure = max(sector_exposure.values(), default=0.0)

        crisis_mode_active = bool(
            annualized_vol_pct >= self.crisis_vol_threshold_pct
            or drawdown_pct >= self.crisis_drawdown_threshold_pct
            or worst_daily_return_pct <= self.crisis_daily_drop_pct
        )

        allowed_action: Literal["EXECUTE", "BLOCK", "REDUCE"]
        if crisis_mode_active or total_exposure > 100.0 or max_sector_exposure >= 40.0:
            allowed_action = "BLOCK"
        elif drawdown_pct >= 5.0 or max_sector_exposure >= 30.0 or annualized_vol_pct >= 30.0:
            allowed_action = "REDUCE"
        else:
            allowed_action = "EXECUTE"

        return RiskState(
            sector_exposure_pct=sector_exposure,
            drawdown_pct=drawdown_pct,
            crisis_mode_active=crisis_mode_active,
            allowed_action=allowed_action,
        )
