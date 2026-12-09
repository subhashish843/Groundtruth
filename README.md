# Groundtruth — Retail Investment Data Backbone & Isolated Ingestion Layer (PAPER ONLY)

Isolated, agent-free, paper-only data backbone and ingestion worker for Indian equities (NSE / yfinance / financial news).

## Architecture

- **PostgreSQL (`postgres`)**: Stores `evidence_cards`, `portfolio_state` (`simulated = TRUE`), and `verification_queue`, protected by PostgreSQL triggers (`migrations/002_hard_constraints.sql`) and `safe_evidence_cards` view.
- **Isolated `ingestor` worker (separate Python process or container, NO LLM SDKs)**:
  - Extracts text + `page_or_para` locators from PDFs (`PyMuPDF` / `pdfplumber`), news HTML (`trafilatura` / `BeautifulSoup`), and NSE/`yfinance` JSON.
  - Computes canonical SHA-256 hashes (`source_hash`).
  - Scans raw & hidden HTML text for prompt-injection instructions (`"ignore previous instructions"`, `"system prompt"`, `"disregard"`, etc.), stores hits with `status = 'injected'`, and **never returns injected passages** to downstream callers/agents.
  - Exposes `POST /extract`, `GET /health`, `GET /evidence`, `POST /portfolio/paper`, and `POST /verification-queue`.
- **Free-tier Source Clients (`clients/`)**:
  - `YFinanceClient` (`RELIANCE.NS` quotes & history)
  - `NSEClient` (`nsetools` / `nsepy` / NSE public JSON + official filing PDF downloads)
  - `NewsScraper` (`requests` + `BeautifulSoup`, stores URL + timestamp + SHA-256)
  - `UpstoxReadOnlyClient` (strictly `GET` on market-data endpoints; order placement & real broker API keys are hard-blocked)

## Running Locally Without Docker (Windows)

```powershell
# 1. Start local PostgreSQL 16/17 (portable cluster in %LOCALAPPDATA%\retail-investment)
powershell -ExecutionPolicy Bypass -File scripts\setup_local_postgres.ps1

# 2. Run migrations + start isolated ingestor in its own Python process (Terminal 1)
.\.venv\Scripts\python.exe scripts\run_ingestor_process.py

# 3. Verify health, live NSE/news/yfinance ingestion, quarantine, and paper-only constraints (Terminal 2)
.\.venv\Scripts\python.exe scripts\prove_ingestion.py
```

## Optional: Docker Compose

`docker-compose.yml` is also included for containerized environments (`docker compose up --build -d`).

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
