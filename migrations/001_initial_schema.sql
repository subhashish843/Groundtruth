-- Migration 001: Initial schema for retail investment data backbone (PAPER ONLY)
-- Creates evidence_cards, portfolio_state, verification_queue, and safe_evidence_cards view.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- 1. Evidence Cards: stores extracted passages with SHA-256 provenance and quarantine status
CREATE TABLE IF NOT EXISTS evidence_cards (
    card_id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_type     TEXT NOT NULL CHECK (length(trim(source_type)) > 0),
    source_url      TEXT NOT NULL CHECK (length(trim(source_url)) > 0),
    source_hash     VARCHAR(64) NOT NULL CHECK (source_hash ~ '^[0-9a-f]{64}$'),
    retrieval_time  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    page_or_para    TEXT NOT NULL CHECK (length(trim(page_or_para)) > 0),
    raw_passage     TEXT NOT NULL CHECK (length(trim(raw_passage)) > 0),
    claim_tag       TEXT,
    status          TEXT NOT NULL DEFAULT 'unverified'
                    CHECK (status IN ('verified', 'contested', 'unverified', 'injected')),
    agent_notes     TEXT
);

CREATE INDEX IF NOT EXISTS idx_evidence_cards_source_hash
    ON evidence_cards (source_hash);

CREATE INDEX IF NOT EXISTS idx_evidence_cards_status
    ON evidence_cards (status);

CREATE INDEX IF NOT EXISTS idx_evidence_cards_retrieval_time
    ON evidence_cards (retrieval_time DESC);

CREATE INDEX IF NOT EXISTS idx_evidence_cards_claim_tag
    ON evidence_cards (claim_tag)
    WHERE claim_tag IS NOT NULL;

-- Safe view for any downstream consumer/agent: NEVER exposes injected passages.
CREATE OR REPLACE VIEW safe_evidence_cards AS
SELECT
    card_id,
    source_type,
    source_url,
    source_hash,
    retrieval_time,
    page_or_para,
    raw_passage,
    claim_tag,
    status,
    agent_notes
FROM evidence_cards
WHERE status <> 'injected';

-- 2. Portfolio State: strictly simulated (PAPER ONLY) positions
CREATE TABLE IF NOT EXISTS portfolio_state (
    position_id     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ticker          TEXT NOT NULL CHECK (length(trim(ticker)) > 0),
    position_pct    NUMERIC(7, 4) NOT NULL CHECK (position_pct >= 0 AND position_pct <= 100),
    sector          TEXT NOT NULL CHECK (length(trim(sector)) > 0),
    entry_price     NUMERIC(14, 4) NOT NULL CHECK (entry_price > 0),
    entry_date      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    status          TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open', 'closed')),
    simulated       BOOLEAN NOT NULL DEFAULT TRUE
                    CHECK (simulated = TRUE),
    broker_mode     TEXT NOT NULL DEFAULT 'PAPER_ONLY'
                    CHECK (broker_mode = 'PAPER_ONLY'),
    audit_metadata  JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_portfolio_state_ticker_status
    ON portfolio_state (ticker, status);

-- 3. Verification Queue: tracks unverified headlines awaiting official-source cross-check
CREATE TABLE IF NOT EXISTS verification_queue (
    event_id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    raw_headline            TEXT NOT NULL CHECK (length(trim(raw_headline)) > 0),
    source_url              TEXT NOT NULL CHECK (length(trim(source_url)) > 0),
    check_status            TEXT NOT NULL DEFAULT 'pending'
                            CHECK (check_status IN ('pending', 'confirmed', 'fake')),
    official_source_matched BOOLEAN NOT NULL DEFAULT FALSE,
    source_hash             VARCHAR(64) CHECK (source_hash IS NULL OR source_hash ~ '^[0-9a-f]{64}$'),
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_verification_queue_status
    ON verification_queue (check_status, official_source_matched);
