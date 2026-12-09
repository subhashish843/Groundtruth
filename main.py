"""Demo-ready FastAPI application enforcing PAPER ONLY and mandatory disclaimers on every endpoint."""

from __future__ import annotations

import json
import math
import os
from typing import Any, Callable, Literal

import requests
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from agents import (
    AgentRepository,
    InjectedCardViolation,
    LLMConfigurationError,
    StructuredLLMProvider,
    run_reasoning_pipeline,
)
from app_repo import AppRepository
from clients.nse_client import NSEClient
from clients.yfinance_client import YFinanceClient
from defense import DefenseRepository
from forecast_engine import (
    MANDATORY_GUARDRAIL,
    BrokenCitationError,
    ForecastRepository,
    RiskController,
    build_response,
    render_citations,
)
from ingestor.guards import scan_for_broker_keys

REQUIRED_DISCLAIMER_FRAGMENTS: tuple[str, str] = (
    "EDUCATIONAL RESEARCH ONLY",
    "PAPER TRADING ONLY — NO REAL MONEY AT RISK",
)
TRADE_RELATED_PATHS: set[str] = {"/simulate_trade", "/portfolio", "/research"}


class ResearchRequest(BaseModel):
    ticker: str = Field(default="RELIANCE.NS", min_length=1)
    query: str = Field(default="earnings outlook", min_length=1)
    sector: str = Field(default="Energy", min_length=1)
    proposed_position_pct: float = Field(default=5.0, ge=0.0, le=100.0)
    bull_card_ids: list[str] | None = None
    bear_card_ids: list[str] | None = None


class SimulateTradeRequest(BaseModel):
    ticker: str = Field(..., min_length=1)
    action: Literal["entry", "exit"]
    reason: str = Field(default="judge_forecast", min_length=1)
    position_pct: float = Field(default=5.0, gt=0.0, le=100.0)
    sector: str = Field(default="Energy", min_length=1)
    price: float | None = Field(default=None, gt=0.0)
    simulated: bool = True


def _validate_trade_response_simulated(path: str, payload: dict[str, Any]) -> bool:
    if path == "/simulate_trade":
        if payload.get("simulated") is not True:
            return False
        pos = payload.get("position")
        if isinstance(pos, dict) and pos.get("simulated") is not True:
            return False
    elif path == "/portfolio":
        for row in payload.get("positions") or []:
            if row.get("simulated") is not True:
                return False
    elif path == "/research":
        rd = payload.get("risk_decision") or {}
        for row in rd.get("affected_positions") or []:
            if row.get("simulated") is not True:
                return False
    return True


def create_app(
    *,
    database_url: str | None = None,
    ingestor_url: str | None = None,
    llm_client: StructuredLLMProvider | None = None,
    agent_repo: AgentRepository | None = None,
    forecast_repo: ForecastRepository | None = None,
    defense_repo: DefenseRepository | None = None,
    app_repo: AppRepository | None = None,
    yfinance_client: YFinanceClient | None = None,
    nse_client: NSEClient | None = None,
    ingestor_poster: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> FastAPI:
    """Create the paper-only FastAPI application with Guardrail Middleware."""
    dsn = database_url or os.environ.get(
        "DATABASE_URL",
        "postgresql://postgres:postgres@127.0.0.1:5432/retail_investment",
    )
    resolved_ingestor_url = (ingestor_url or os.environ.get("INGESTOR_URL", "http://127.0.0.1:8001")).rstrip("/")

    active_app_repo = app_repo or AppRepository(dsn)
    active_agent_repo = agent_repo or AgentRepository(dsn)
    active_forecast_repo = forecast_repo or ForecastRepository(dsn)
    active_defense_repo = defense_repo or DefenseRepository(dsn)
    active_yf = yfinance_client or YFinanceClient()
    active_nse = nse_client or NSEClient()

    def _default_ingestor_post(payload: dict[str, Any]) -> dict[str, Any]:
        resp = requests.post(f"{resolved_ingestor_url}/extract", json=payload, timeout=20)
        resp.raise_for_status()
        return resp.json()

    post_to_ingestor = ingestor_poster or _default_ingestor_post

    app = FastAPI(
        title="Groundtruth Paper-Only Research & Risk API",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.llm_client = llm_client

    @app.middleware("http")
    async def guardrail_middleware(request: Request, call_next: Callable[[Request], Any]) -> Response:
        path = request.url.path
        if path in TRADE_RELATED_PATHS:
            req_body_bytes = await request.body()
            req_json: Any = None
            if req_body_bytes:
                try:
                    req_json = json.loads(req_body_bytes.decode("utf-8"))
                except json.JSONDecodeError:
                    req_json = None

            violations = scan_for_broker_keys(
                payload=req_json,
                headers=request.headers,
                check_env=False,
            )
            if violations:
                return JSONResponse(
                    status_code=403,
                    content={
                        "error": f"Broker credentials forbidden in PAPER ONLY mode: {violations}",
                        "disclaimer": MANDATORY_GUARDRAIL,
                    },
                )
            if path == "/simulate_trade" and isinstance(req_json, dict) and req_json.get("simulated") is False:
                return JSONResponse(
                    status_code=403,
                    content={
                        "error": "PAPER_ONLY_VIOLATION: portfolio_state writes require simulated=True",
                        "disclaimer": MANDATORY_GUARDRAIL,
                    },
                )

        response = await call_next(request)
        body_chunks = [chunk async for chunk in response.body_iterator]
        body_bytes = b"".join(body_chunks)
        body_text = body_bytes.decode("utf-8", errors="replace")

        if not all(frag in body_text for frag in REQUIRED_DISCLAIMER_FRAGMENTS):
            return JSONResponse(
                status_code=500,
                content={"error": "Guardrail failed: disclaimer missing. Build halted."},
            )

        if path in TRADE_RELATED_PATHS and response.status_code < 400:
            try:
                parsed_out = json.loads(body_text)
            except json.JSONDecodeError:
                parsed_out = {}

            if isinstance(parsed_out, dict) and not _validate_trade_response_simulated(path, parsed_out):
                return JSONResponse(
                    status_code=500,
                    content={
                        "error": "Guardrail failed: non-simulated trade detected. Build halted.",
                        "disclaimer": MANDATORY_GUARDRAIL,
                    },
                )
            if hasattr(active_app_repo, "count_non_simulated_rows"):
                try:
                    if active_app_repo.count_non_simulated_rows() > 0:
                        return JSONResponse(
                            status_code=500,
                            content={
                                "error": "Guardrail failed: non-simulated row found in portfolio_state.",
                                "disclaimer": MANDATORY_GUARDRAIL,
                            },
                        )
                except Exception:
                    pass

        headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
        return Response(
            content=body_bytes,
            status_code=response.status_code,
            headers=headers,
            media_type=response.media_type,
        )

    @app.get("/health")
    def health() -> dict[str, Any]:
        db_ok = False
        try:
            db_ok = active_app_repo.healthcheck()
        except Exception:
            db_ok = False
        return {
            "status": "ok" if db_ok else "degraded",
            "paper_only": True,
            "simulated_only": True,
            "db": "connected" if db_ok else "unavailable",
            "ingestor_url": resolved_ingestor_url,
            "disclaimer": MANDATORY_GUARDRAIL,
        }

    @app.post("/research")
    def research_endpoint(req: ResearchRequest) -> JSONResponse:
        # 1. Sandbox ingestion of current market quote/history via isolated ingestor
        try:
            market_doc = active_yf.fetch_quote_and_history(ticker=req.ticker, period="1mo", interval="1d")
            ingest_summary = post_to_ingestor(
                market_doc.to_ingestor_json(claim_tag=f"market_snapshot:{req.ticker}")
            )
        except Exception as exc:
            return JSONResponse(
                status_code=502,
                content={
                    "error": f"Sandbox ingestion failed: {exc}",
                    "disclaimer": MANDATORY_GUARDRAIL,
                },
            )

        # 2. Run 4-agent reasoning pipeline (Bull -> Bear -> Risk -> Judge)
        try:
            bull_thesis, bear_thesis, risk_state, verdict = run_reasoning_pipeline(
                ticker=req.ticker,
                repo=active_agent_repo,
                llm_client=app.state.llm_client,
                bull_card_ids=req.bull_card_ids,
                bear_card_ids=req.bear_card_ids,
                market_doc=market_doc,
            )
        except LLMConfigurationError as exc:
            return JSONResponse(
                status_code=503,
                content={"error": str(exc), "disclaimer": MANDATORY_GUARDRAIL},
            )
        except InjectedCardViolation as exc:
            return JSONResponse(
                status_code=403,
                content={"error": str(exc), "disclaimer": MANDATORY_GUARDRAIL},
            )

        # 3. Render & verify DB citations FIRST before any portfolio action
        try:
            citations_text = render_citations(verdict, repo=active_forecast_repo)
        except BrokenCitationError as exc:
            return JSONResponse(
                status_code=422,
                content={"error": str(exc), "disclaimer": MANDATORY_GUARDRAIL},
            )

        # 4. Deterministic RiskController evaluation & simulated portfolio_state write
        controller = RiskController(
            repo=active_forecast_repo,
            yfinance_client=active_yf,
            nse_client=active_nse,
        )
        resolved_price = None
        quote = (market_doc.payload or {}).get("quote") or {}
        history = (market_doc.payload or {}).get("history") or []
        for raw_price in (
            quote.get("last_price"),
            history[-1].get("Close") if history else None,
        ):
            if raw_price:
                candidate = float(raw_price)
                if math.isfinite(candidate):
                    resolved_price = candidate
                    break

        risk_decision = controller.evaluate_and_execute(
            verdict,
            ticker=req.ticker,
            sector=req.sector,
            proposed_position_pct=req.proposed_position_pct,
            current_price=resolved_price,
            price_source=f"yfinance ({req.ticker})" if resolved_price else None,
        )

        # 5. Format complete output + persist research run for /explain and Demo UI
        formatted_response = build_response(
            verdict,
            ticker=req.ticker,
            sector=req.sector,
            decision=risk_decision,
            repo=active_forecast_repo,
            risk_controller=controller,
        )

        verdict_dict = verdict.model_dump(mode="json")
        bull_dict = bull_thesis.model_dump(mode="json")
        bear_dict = bear_thesis.model_dump(mode="json")
        risk_state_dict = risk_state.model_dump(mode="json")
        risk_decision_dict = risk_decision.model_dump(mode="json")

        run_meta = active_app_repo.save_research_run(
            ticker=req.ticker,
            query=req.query,
            bull_thesis=bull_dict,
            bear_thesis=bear_dict,
            risk_state=risk_state_dict,
            judge_json=verdict_dict,
            citations_text=citations_text,
            risk_decision=risk_decision_dict,
            formatted_response=formatted_response,
        )

        return JSONResponse(
            status_code=200,
            content={
                "status": "ok",
                "run_id": run_meta.get("run_id"),
                "ticker": req.ticker,
                "query": req.query,
                "ingestion": {
                    "source_hash": ingest_summary.get("source_hash"),
                    "safe_count": ingest_summary.get("safe_count"),
                    "quarantined_count": ingest_summary.get("quarantined_count"),
                },
                "bull_thesis": bull_dict,
                "bear_thesis": bear_dict,
                "risk_state": risk_state_dict,
                "forecast": verdict_dict["forecast"],
                "key_drivers": verdict_dict["key_drivers"],
                "contradictions": verdict_dict["contradictions"],
                "uncertainty_note": verdict_dict["uncertainty_note"],
                "shock_status": verdict_dict["shock_status"],
                "judge_json": verdict_dict,
                "citations": citations_text,
                "risk_decision": risk_decision_dict,
                "formatted_response": formatted_response,
                "disclaimer": MANDATORY_GUARDRAIL,
            },
        )

    @app.get("/portfolio")
    def get_portfolio() -> dict[str, Any]:
        positions = active_app_repo.fetch_all_portfolio_rows()
        for pos in positions:
            pos["simulated"] = bool(pos.get("simulated", False))
        return {
            "status": "ok",
            "paper_only": True,
            "simulated": True,
            "count": len(positions),
            "positions": positions,
            "disclaimer": MANDATORY_GUARDRAIL,
        }

    @app.post("/simulate_trade")
    def simulate_trade(req: SimulateTradeRequest) -> JSONResponse:
        if req.simulated is not True:
            return JSONResponse(
                status_code=403,
                content={
                    "error": "PAPER_ONLY_VIOLATION: simulated=True required",
                    "disclaimer": MANDATORY_GUARDRAIL,
                },
            )

        if active_defense_repo.is_crisis_mode_active() and req.action == "entry":
            return JSONResponse(
                status_code=403,
                content={
                    "error": "Risk controller BLOCKED simulated entry: global crisis_mode is active.",
                    "simulated": True,
                    "disclaimer": MANDATORY_GUARDRAIL,
                },
            )

        resolved_price = req.price
        price_source = "explicit_request"
        if resolved_price is None:
            db_price = active_app_repo.fetch_latest_db_price(req.ticker)
            if db_price is not None:
                resolved_price = db_price
                price_source = "evidence_cards_db"
            else:
                try:
                    doc = active_yf.fetch_quote_and_history(req.ticker, period="5d", interval="1d")
                    q = (doc.payload or {}).get("quote") or {}
                    h = (doc.payload or {}).get("history") or []
                    if q.get("last_price"):
                        resolved_price = float(q["last_price"])
                    elif h and h[-1].get("Close"):
                        resolved_price = float(h[-1]["Close"])
                    price_source = f"yfinance ({req.ticker})"
                except Exception:
                    resolved_price = None

        if resolved_price is None or resolved_price <= 0:
            return JSONResponse(
                status_code=400,
                content={
                    "error": f"Unable to resolve market price for {req.ticker}",
                    "disclaimer": MANDATORY_GUARDRAIL,
                },
            )

        open_positions = active_forecast_repo.fetch_open_portfolio_positions()
        target_norm = req.ticker.strip().upper()
        ticker_open = [p for p in open_positions if str(p["ticker"]).strip().upper() == target_norm]

        if req.action == "entry":
            existing_ticker_pct = sum(float(p["position_pct"]) for p in ticker_open)
            existing_sector_pct = sum(
                float(p["position_pct"])
                for p in open_positions
                if str(p["sector"]).strip().lower() == req.sector.strip().lower()
            )
            if existing_ticker_pct + req.position_pct > 10.0:
                return JSONResponse(
                    status_code=403,
                    content={
                        "error": "Risk rule a blocked entry: single position exceeds 10% paper limit.",
                        "simulated": True,
                        "disclaimer": MANDATORY_GUARDRAIL,
                    },
                )
            if existing_sector_pct + req.position_pct > 20.0:
                return JSONResponse(
                    status_code=403,
                    content={
                        "error": "Risk rule b blocked entry: sector exposure exceeds 20% paper limit.",
                        "simulated": True,
                        "disclaimer": MANDATORY_GUARDRAIL,
                    },
                )

            written = active_forecast_repo.apply_portfolio_writes(
                close_position_ids=[],
                new_positions=[
                    {
                        "ticker": req.ticker,
                        "position_pct": req.position_pct,
                        "sector": req.sector,
                        "entry_price": resolved_price,
                        "status": "open",
                        "simulated": True,
                        "broker_mode": "PAPER_ONLY",
                        "reason": req.reason,
                        "audit_metadata": {
                            "reason": req.reason,
                            "price_source": price_source,
                            "endpoint": "/simulate_trade",
                        },
                    }
                ],
                reason=req.reason,
            )
            position = written[0]
        else:
            if not ticker_open:
                return JSONResponse(
                    status_code=404,
                    content={
                        "error": f"No open simulated position found for {req.ticker} to exit.",
                        "simulated": True,
                        "disclaimer": MANDATORY_GUARDRAIL,
                    },
                )
            close_ids = [str(p["position_id"]) for p in ticker_open]
            active_forecast_repo.apply_portfolio_writes(
                close_position_ids=close_ids,
                new_positions=[],
                reason=req.reason,
            )
            position = {**ticker_open[0], "status": "closed", "simulated": True, "reason": req.reason}

        return JSONResponse(
            status_code=200,
            content={
                "status": "ok",
                "simulated": True,
                "paper_only": True,
                "message": f"SIMULATED: {req.action} {req.ticker} at {resolved_price:.2f}. No real order placed.",
                "price": resolved_price,
                "price_source": price_source,
                "position": position,
                "disclaimer": MANDATORY_GUARDRAIL,
            },
        )

    @app.get("/explain")
    def explain(ticker: str | None = None) -> JSONResponse:
        latest = active_app_repo.fetch_latest_research_run(ticker=ticker)
        if latest is None:
            return JSONResponse(
                status_code=404,
                content={
                    "error": "No research runs found yet. Call POST /research first.",
                    "disclaimer": MANDATORY_GUARDRAIL,
                },
            )
        judge_json = latest["judge_json"]
        try:
            citations = render_citations(judge_json, repo=active_forecast_repo)
        except BrokenCitationError as exc:
            return JSONResponse(
                status_code=422,
                content={"error": str(exc), "disclaimer": MANDATORY_GUARDRAIL},
            )

        return JSONResponse(
            status_code=200,
            content={
                "status": "ok",
                "run_id": latest["run_id"],
                "ticker": latest["ticker"],
                "query": latest["query"],
                "judge_json": judge_json,
                "citations": citations,
                "formatted_response": latest["formatted_response"],
                "disclaimer": MANDATORY_GUARDRAIL,
            },
        )

    @app.get("/dashboard")
    def dashboard(ticker: str = "RELIANCE.NS") -> dict[str, Any]:
        """Consolidated DB-backed state for all 6 Demo UI panels."""
        latest_run = active_app_repo.fetch_latest_research_run(ticker=ticker) or active_app_repo.fetch_latest_research_run()
        return {
            "status": "ok",
            "ticker": ticker,
            "db_price": active_app_repo.fetch_latest_db_price(ticker),
            "evidence_cards": active_app_repo.fetch_recent_evidence_cards(limit=30),
            "quarantined_count": active_app_repo.count_quarantined_cards(),
            "latest_research": latest_run,
            "portfolio": active_app_repo.fetch_all_portfolio_rows(),
            "crisis_state": active_defense_repo.get_crisis_state(),
            "verification_queue": active_app_repo.fetch_verification_queue(limit=25),
            "audit_logs": active_defense_repo.fetch_audit_logs(limit=20),
            "disclaimer": MANDATORY_GUARDRAIL,
        }

    return app


app = create_app()
