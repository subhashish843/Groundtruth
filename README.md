# Groundtruth — Evidence-Bound Research, Risk & Paper-Trading System (PAPER ONLY)

Isolated, evidence-bound retail investment research backbone with PostgreSQL provenance, adversarial prompt-injection defense, structured JSON 4-agent synthesis, deterministic risk controls, FastAPI API, and 6-panel Streamlit Demo UI.

## Architecture

- **`postgres` (`migrations/`)**: `evidence_cards`, `safe_evidence_cards`, `portfolio_state` (`simulated = TRUE` + DB triggers), `verification_queue`, `global_state`, `audit_log`, `research_runs`.
- **`ingestor/` (isolated worker, NO LLM SDKs)**: PDF (`PyMuPDF` + hidden OCG/JS inspection), HTML (`trafilatura`), JSON extractors, SHA-256 hashing, deterministic poison/injection quarantine + `audit_log`.
- **`clients/`**: Free-tier `YFinanceClient`, `NSEClient`, `NewsScraper`, and strict read-only `UpstoxReadOnlyClient`.
- **`agents/`**: Pure Python + Pydantic structured JSON `BullAgent`, `BearAgent`, `RiskAgent`, `JudgeAgent`, and `judge()`.
- **`forecast_engine/`**: Deterministic `render_citations()`, hard-coded `RiskController` rules `a`–`e`, `build_response()`, and mandatory compliance guardrail.
- **`defense/`**: `trigger_crisis()`, `CrossVerifier` (Source A official circular + Source B >= 2 independent news outlets + 5-min unverified fake timeout), and `ingest_and_audit_document()`.
- **`main.py` + `ui/streamlit_app.py`**: FastAPI (`POST /research`, `GET /portfolio`, `POST /simulate_trade`, `GET /explain`, `GET /dashboard`, Guardrail Middleware) and 6-panel Streamlit UI.

## Running Locally Without Docker (Windows)

```powershell
# 1. Start portable PostgreSQL 16 (outside OneDrive)
powershell -ExecutionPolicy Bypass -File scripts\setup_local_postgres.ps1

# 2. Start isolated ingestor process (port 8001)
.\.venv\Scripts\python.exe scripts\run_ingestor_process.py

# 3. Start FastAPI main.py (port 8000) & Streamlit Demo UI (port 8501)
.\.venv\Scripts\python.exe scripts\run_local_app.py
```

## Optional: Docker Compose

`docker-compose.yml` + `Dockerfile.app` + `ingestor/Dockerfile` launch `postgres`, `ingestor`, `app`, and `ui`.

## Running Tests

```powershell
.\.venv\Scripts\pytest.exe -v
```
