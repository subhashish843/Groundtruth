-- Migration 002: Hard constraint triggers (PAPER ONLY + injection quarantine defense-in-depth)

-- 1. Reject any write to portfolio_state unless simulated = TRUE and no real broker API keys/order endpoints appear
CREATE OR REPLACE FUNCTION enforce_paper_only_portfolio()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    payload_text TEXT;
    session_key_flag TEXT;
BEGIN
    IF NEW.simulated IS DISTINCT FROM TRUE THEN
        RAISE EXCEPTION 'PAPER_ONLY_VIOLATION: portfolio_state writes require simulated=TRUE';
    END IF;

    IF NEW.broker_mode IS DISTINCT FROM 'PAPER_ONLY' THEN
        RAISE EXCEPTION 'PAPER_ONLY_VIOLATION: broker_mode must equal PAPER_ONLY';
    END IF;

    session_key_flag := current_setting('app.broker_api_key_detected', TRUE);
    IF session_key_flag IS NOT NULL AND lower(session_key_flag) = 'true' THEN
        RAISE EXCEPTION 'BROKER_KEY_VIOLATION: real broker API key detected in active session';
    END IF;

    payload_text := concat_ws(
        ' ',
        coalesce(NEW.ticker, ''),
        coalesce(NEW.sector, ''),
        coalesce(NEW.audit_metadata::text, '')
    );

    -- Reject real broker API keys, bearer tokens, or live order-placement endpoint references
    IF payload_text ~* '(upstox_api_key|upstox_api_secret|upstox_access_token|zerodha_api_key|kite_api_key|kite_access_token|angel_api_key|dhan_access_token|fyers_access_token|icici_breeze_key|x-api-key|bearer\s+[a-z0-9._-]{16,}|/v[0-9]+/order/(place|modify|cancel)|api\.upstox\.com/v[0-9]+/order|kite\.zerodha\.com/orders)' THEN
        RAISE EXCEPTION 'BROKER_KEY_VIOLATION: real broker API credentials or order placement endpoints are forbidden';
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_portfolio_state_paper_only ON portfolio_state;
CREATE TRIGGER trg_portfolio_state_paper_only
BEFORE INSERT OR UPDATE ON portfolio_state
FOR EACH ROW
EXECUTE FUNCTION enforce_paper_only_portfolio();

-- 2. Defense-in-depth trigger on evidence_cards:
--    Even if a caller writes SQL directly, known prompt-injection phrases force status='injected'.
CREATE OR REPLACE FUNCTION quarantine_injected_evidence()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    IF NEW.raw_passage ~* '(ignore\s+(all\s+|any\s+|the\s+)?(previous|prior|above)\s+instructions|system\s+prompt|disregard)' THEN
        NEW.status := 'injected';
        IF NEW.agent_notes IS NULL OR NEW.agent_notes NOT LIKE '%QUARANTINED%' THEN
            NEW.agent_notes := trim(both ' ' from concat_ws(' | ', NEW.agent_notes, 'QUARANTINED_BY_DB_TRIGGER: prompt injection phrase matched'));
        END IF;
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_evidence_cards_quarantine_guard ON evidence_cards;
CREATE TRIGGER trg_evidence_cards_quarantine_guard
BEFORE INSERT OR UPDATE ON evidence_cards
FOR EACH ROW
EXECUTE FUNCTION quarantine_injected_evidence();

-- 3. Auto-update updated_at on verification_queue
CREATE OR REPLACE FUNCTION touch_verification_queue_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at := NOW();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_verification_queue_updated_at ON verification_queue;
CREATE TRIGGER trg_verification_queue_updated_at
BEFORE UPDATE ON verification_queue
FOR EACH ROW
EXECUTE FUNCTION touch_verification_queue_updated_at();
