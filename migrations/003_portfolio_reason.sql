-- Migration 003: Add explicit reason column to portfolio_state for deterministic RiskController auditability

ALTER TABLE portfolio_state
    ADD COLUMN IF NOT EXISTS reason TEXT;

CREATE INDEX IF NOT EXISTS idx_portfolio_state_reason
    ON portfolio_state (reason)
    WHERE reason IS NOT NULL;
