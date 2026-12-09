-- Migration 004: Global crisis state, audit_log for poison detection, and verification_queue metadata

CREATE TABLE IF NOT EXISTS global_state (
    key         TEXT PRIMARY KEY,
    value_json  JSONB NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO global_state (key, value_json)
VALUES (
    'crisis_mode',
    '{"active": false, "event_id": null, "headline": null, "source_url": null, "triggered_at": null}'::jsonb
)
ON CONFLICT (key) DO NOTHING;

CREATE TABLE IF NOT EXISTS audit_log (
    audit_id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    event           TEXT NOT NULL CHECK (length(trim(event)) > 0),
    file_hash       VARCHAR(64),
    detected_string TEXT,
    action          TEXT NOT NULL CHECK (length(trim(action)) > 0),
    details         JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_audit_log_event_created
    ON audit_log (event, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_audit_log_file_hash
    ON audit_log (file_hash)
    WHERE file_hash IS NOT NULL;

ALTER TABLE verification_queue
    ADD COLUMN IF NOT EXISTS secondary_sources JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS resolution_notes TEXT;
