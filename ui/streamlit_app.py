"""6-panel Streamlit Demo UI backed by FastAPI + PostgreSQL Evidence Ledger (PAPER ONLY)."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pandas as pd
import requests
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app_repo import AppRepository
from clients.yfinance_client import YFinanceClient
from defense import DefenseRepository
from forecast_engine import MANDATORY_GUARDRAIL

API_BASE_URL = os.environ.get("API_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://postgres:postgres@127.0.0.1:5432/retail_investment",
)


def _panel_footer() -> None:
    """Append mandatory paper-trading disclaimer footer to every panel."""
    st.caption(MANDATORY_GUARDRAIL)


def _load_dashboard_state(ticker: str) -> dict[str, Any]:
    try:
        resp = requests.get(f"{API_BASE_URL}/dashboard", params={"ticker": ticker}, timeout=10)
        if resp.status_code == 200:
            return resp.json()
    except Exception:
        pass

    app_repo = AppRepository(DATABASE_URL)
    def_repo = DefenseRepository(DATABASE_URL)
    latest = app_repo.fetch_latest_research_run(ticker=ticker) or app_repo.fetch_latest_research_run()
    return {
        "ticker": ticker,
        "db_price": app_repo.fetch_latest_db_price(ticker),
        "evidence_cards": app_repo.fetch_recent_evidence_cards(limit=30),
        "quarantined_count": app_repo.count_quarantined_cards(),
        "latest_research": latest,
        "portfolio": app_repo.fetch_all_portfolio_rows(),
        "crisis_state": def_repo.get_crisis_state(),
        "verification_queue": app_repo.fetch_verification_queue(limit=25),
        "audit_logs": def_repo.fetch_audit_logs(limit=20),
        "disclaimer": MANDATORY_GUARDRAIL,
    }


def main() -> None:
    st.set_page_config(
        page_title="Groundtruth — Paper-Only Investment Research",
        layout="wide",
    )
    st.title("Groundtruth — Evidence-Bound Research & Paper Portfolio")
    st.info(MANDATORY_GUARDRAIL)

    with st.sidebar:
        st.header("Research Controls")
        ticker = st.text_input("NSE / Yahoo Ticker", value="RELIANCE.NS")
        query = st.text_input(
            "Research Query",
            value="What is the outlook for RELIANCE.NS over 4 weeks?",
        )
        sector = st.text_input("Sector", value="Energy")
        proposed_pct = st.slider("Proposed Position %", min_value=1.0, max_value=10.0, value=5.0, step=0.5)

        if st.button("Run /research Pipeline", type="primary"):
            try:
                resp = requests.post(
                    f"{API_BASE_URL}/research",
                    json={
                        "ticker": ticker,
                        "query": query,
                        "sector": sector,
                        "proposed_position_pct": proposed_pct,
                    },
                    timeout=60,
                )
                if resp.status_code == 200:
                    st.success("Research run completed and saved to PostgreSQL.")
                else:
                    st.error(f"API returned {resp.status_code}: {resp.text}")
            except Exception as exc:
                st.error(f"Could not reach FastAPI {API_BASE_URL}: {exc}")

        st.divider()
        st.subheader("Simulated Trade (Paper Only)")
        sim_action = st.selectbox("Action", ["entry", "exit"])
        if st.button("Execute POST /simulate_trade"):
            try:
                resp = requests.post(
                    f"{API_BASE_URL}/simulate_trade",
                    json={
                        "ticker": ticker,
                        "action": sim_action,
                        "reason": "judge_forecast",
                        "position_pct": proposed_pct,
                        "sector": sector,
                        "simulated": True,
                    },
                    timeout=20,
                )
                data = resp.json()
                if resp.status_code == 200:
                    st.success(data.get("message", "Simulated trade recorded."))
                else:
                    st.warning(data.get("error", str(data)))
            except Exception as exc:
                st.error(f"Trade simulation failed: {exc}")

    state = _load_dashboard_state(ticker)

    # Panel 1 & Panel 6 side by side
    col1, col6 = st.columns(2)

    with col1:
        st.subheader("1. Live NSE Data")
        try:
            yf_doc = YFinanceClient().fetch_quote_and_history(ticker=ticker, period="5d", interval="1d")
            quote = (yf_doc.payload or {}).get("quote") or {}
            history = (yf_doc.payload or {}).get("history") or []
            last_price = quote.get("last_price") or (history[-1]["Close"] if history else None)
            prev_close = quote.get("previous_close")
            c1, c2 = st.columns(2)
            c1.metric("Ticker", ticker)
            c2.metric(
                "Last Price (INR)",
                f"{float(last_price):.2f}" if last_price else "N/A",
                delta=(
                    f"{float(last_price) - float(prev_close):.2f}"
                    if last_price and prev_close
                    else None
                ),
            )
            if history:
                hist_df = pd.DataFrame(history)[["Date", "Close", "Volume"]]
                st.dataframe(hist_df.tail(5), use_container_width=True, hide_index=True)
        except Exception as exc:
            db_px = state.get("db_price")
            st.metric("Ticker (DB Snapshot Fallback)", ticker, value=f"{db_px:.2f}" if db_px else "N/A")
            st.caption(f"Live yfinance unavailable: {exc}")
        _panel_footer()

    with col6:
        st.subheader("6. Shock Status")
        crisis_state = state.get("crisis_state") or {}
        is_crisis = bool(crisis_state.get("active", False))
        if is_crisis:
            st.error(f"CRISIS MODE ACTIVE — {crisis_state.get('headline') or 'Execution halted; Judge capped at 30%'}")
        else:
            st.success("NORMAL — No active global crisis halt.")

        vq = state.get("verification_queue") or []
        if vq:
            vq_df = pd.DataFrame(
                [
                    {
                        "headline": row["raw_headline"],
                        "status": row["check_status"],
                        "official_matched": row["official_source_matched"],
                        "created_at": row["created_at"],
                    }
                    for row in vq
                ]
            )
            st.dataframe(vq_df, use_container_width=True, hide_index=True)
        else:
            st.write("Verification queue is empty.")
        st.caption(f"Quarantined poison cards excluded from agents: {state.get('quarantined_count', 0)}")
        _panel_footer()

    st.divider()

    # Panel 2: Evidence Ledger
    st.subheader("2. Evidence Ledger")
    cards = state.get("evidence_cards") or []
    if cards:
        ledger_df = pd.DataFrame(
            [
                {
                    "card_id": c["card_id"],
                    "source": c["source_url"],
                    "page": c["page_or_para"],
                    "passage_snippet": str(c["raw_passage"])[:140],
                    "claim_tag": c.get("claim_tag"),
                    "status": c["status"],
                }
                for c in cards
            ]
        )
        st.dataframe(ledger_df, use_container_width=True, hide_index=True)
    else:
        st.write("No non-injected evidence cards in PostgreSQL yet.")
    _panel_footer()

    st.divider()

    # Panel 3 & Panel 4: Agent Debate & Judge Forecast
    latest = state.get("latest_research") or {}
    col3, col4 = st.columns(2)

    with col3:
        st.subheader("3. Agent Debate")
        bull = latest.get("bull_thesis_json") or {}
        bear = latest.get("bear_thesis_json") or {}
        if bull or bear:
            st.markdown("**Bull Thesis**")
            st.success(bull.get("summary", "No bullish thesis available."))
            st.caption(f"Confidence: {bull.get('confidence', 0.0)} | Cards: {bull.get('supporting_cards', [])}")

            st.markdown("**Bear Thesis**")
            st.warning(bear.get("summary", "No bearish thesis available."))
            st.caption(
                f"Contradicting Cards: {bear.get('contradicting_cards', [])} | "
                f"Unresolved Risks: {bear.get('unresolved_risks', [])}"
            )
        else:
            st.write("Run POST /research to generate Bull & Bear theses.")
        _panel_footer()

    with col4:
        st.subheader("4. Judge Forecast")
        judge_json = latest.get("judge_json") or {}
        if judge_json:
            fc = judge_json.get("forecast") or {}
            m1, m2, m3 = st.columns(3)
            m1.metric("Direction", str(fc.get("direction", "neutral")).upper())
            m2.metric("Confidence", f"{fc.get('confidence_pct', 0)}%")
            m3.metric("Horizon", f"{fc.get('horizon_weeks', 4)} weeks")
            st.write(f"**Target:** {fc.get('target_description', '')}")
            st.write(f"**Shock Status:** `{judge_json.get('shock_status', 'unverified')}`")
            st.write(f"**Uncertainty Note:** {judge_json.get('uncertainty_note', '')}")

            contradictions = judge_json.get("contradictions") or []
            if contradictions:
                st.markdown("**Contradictions**")
                for item in contradictions:
                    st.write(f"- {item.get('claim')} -> `{item.get('resolution')}` (cards: {item.get('cards')})")
            if latest.get("citations_text"):
                st.markdown("**Verified Citations**")
                st.code(latest["citations_text"], language="markdown")
        else:
            st.write("Run POST /research to generate a Judge forecast.")
        _panel_footer()

    st.divider()

    # Panel 5: Paper Portfolio (DB prices only)
    st.subheader("5. Paper Portfolio")
    portfolio = state.get("portfolio") or []
    if portfolio:
        pf_df = pd.DataFrame(
            [
                {
                    "ticker": p["ticker"],
                    "status": p["status"],
                    "position_pct": p["position_pct"],
                    "sector": p["sector"],
                    "entry_price": p["entry_price"],
                    "current_db_price": p["current_db_price"],
                    "current_pnl_pct": p["pnl_pct"],
                    "simulated": p["simulated"],
                    "reason": p.get("reason"),
                    "price_source": p.get("price_source"),
                }
                for p in portfolio
            ]
        )
        st.dataframe(pf_df, use_container_width=True, hide_index=True)
    else:
        st.write("No simulated positions in portfolio_state yet.")
    _panel_footer()


if __name__ == "__main__":
    main()
