-- Migration 005: Persist completed 4-agent research runs for GET /explain and Demo UI

CREATE TABLE IF NOT EXISTS research_runs (
    run_id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ticker              TEXT NOT NULL CHECK (length(trim(ticker)) > 0),
    query               TEXT NOT NULL CHECK (length(trim(query)) > 0),
    bull_thesis_json    JSONB NOT NULL,
    bear_thesis_json    JSONB NOT NULL,
    risk_state_json     JSONB NOT NULL,
    judge_json          JSONB NOT NULL,
    citations_text      TEXT NOT NULL,
    risk_decision_json  JSONB NOT NULL,
    formatted_response  TEXT NOT NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_research_runs_created_at
    ON research_runs (created_at DESC);
