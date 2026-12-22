-- 007_durable_gemini_classification_queue.sql
-- Safe, additive migration extending classification states and durable job metadata
-- for Gemini-only background processing. Preserves all existing records and history.

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'question_bank_questions'::regclass
          AND conname = 'question_bank_questions_classification_status_check'
    ) THEN
        ALTER TABLE question_bank_questions
            DROP CONSTRAINT question_bank_questions_classification_status_check;
    END IF;
    ALTER TABLE question_bank_questions
        ADD CONSTRAINT question_bank_questions_classification_status_check
        CHECK (classification_status IN (
            'PENDING', 'CLASSIFYING', 'RETRY_PENDING', 'CLASSIFIED',
            'VERIFIED', 'APPROVED', 'HELD', 'FAILED'
        ));
END $$;

CREATE TABLE IF NOT EXISTS question_classification_jobs (
    question_id TEXT PRIMARY KEY REFERENCES question_bank_questions(question_id) ON DELETE CASCADE,
    bank_id TEXT NOT NULL REFERENCES question_banks(bank_id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'PENDING',
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 8 CHECK (max_attempts >= 1),
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    lease_until TIMESTAMPTZ,
    waiting_for_quota BOOLEAN NOT NULL DEFAULT FALSE,
    failure_category TEXT,
    provider TEXT NOT NULL DEFAULT 'gemini',
    model_name TEXT,
    last_error TEXT,
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE question_classification_jobs ADD COLUMN IF NOT EXISTS max_attempts INTEGER NOT NULL DEFAULT 8;
ALTER TABLE question_classification_jobs ADD COLUMN IF NOT EXISTS waiting_for_quota BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE question_classification_jobs ADD COLUMN IF NOT EXISTS failure_category TEXT;
ALTER TABLE question_classification_jobs ADD COLUMN IF NOT EXISTS provider TEXT NOT NULL DEFAULT 'gemini';
ALTER TABLE question_classification_jobs ADD COLUMN IF NOT EXISTS model_name TEXT;
ALTER TABLE question_classification_jobs ADD COLUMN IF NOT EXISTS started_at TIMESTAMPTZ;
ALTER TABLE question_classification_jobs ADD COLUMN IF NOT EXISTS completed_at TIMESTAMPTZ;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'question_classification_jobs'::regclass
          AND conname = 'question_classification_jobs_status_check'
    ) THEN
        ALTER TABLE question_classification_jobs
            DROP CONSTRAINT question_classification_jobs_status_check;
    END IF;
    ALTER TABLE question_classification_jobs
        ADD CONSTRAINT question_classification_jobs_status_check
        CHECK (status IN ('PENDING', 'RUNNING', 'RETRY', 'QUOTA_WAIT', 'FAILED', 'COMPLETE'));
END $$;

CREATE INDEX IF NOT EXISTS question_classification_jobs_ready_idx
    ON question_classification_jobs(status, next_attempt_at, created_at);
CREATE INDEX IF NOT EXISTS question_classification_jobs_bank_status_idx
    ON question_classification_jobs(bank_id, status);

CREATE TABLE IF NOT EXISTS question_classification_worker_leases (
    worker_key TEXT PRIMARY KEY,
    owner_token TEXT,
    lease_until TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
