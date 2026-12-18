CREATE TABLE IF NOT EXISTS blockchain_audit_outbox (
    event_id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN (
        'PAPER_GENERATED',
        'PAPER_ENCRYPTED',
        'PAPER_RELEASED',
        'PAPER_DOWNLOADED',
        'INTEGRITY_VERIFICATION'
    )),
    endpoint TEXT NOT NULL,
    payload JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'SUBMITTED', 'COMMITTED', 'FAILED')),
    fabric_tx_id TEXT,
    block_number TEXT,
    msp_id TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    committed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS blockchain_audit_outbox_paper_idx
    ON blockchain_audit_outbox(paper_id, created_at DESC);

CREATE INDEX IF NOT EXISTS blockchain_audit_outbox_status_idx
    ON blockchain_audit_outbox(status, created_at ASC);
